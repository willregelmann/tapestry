"""The Tapestry server: one place that serves minds, each owned by one account
(docs/primitives/ACCOUNT.md). Anyone who signs in with GitHub has an account here.

Machines reach a mind here with a token, one per agent per machine, made with
`tapestry server key add` (docs/primitives/KEY.md). The server keeps only a hash of each token.
A key names one mind, and every turn and evidence entry written through it names the key.

Every hook and every tool a session uses is a POST to /v1/<what> with the token as a bearer:

    whoami         the key's agent, machine, mind and access
    session-start  what a session starts with                       {session, place, place_description}
    before-turn    recall for a prompt                              {session, place, prompt}
    turns          add turns to the session's episode               {session, place, turns: [{key, source, text, ts}]}
    end            end the episode, then start background work      {session, place}
    tool           one agent tool call                              {session, place, name, arguments}

Each mind is used by one request at a time, so writes never contend. A read-only key's
requests run with the store refusing writes. Background work runs here, where the mind lives
(docs/interfaces/JOBS.md), one run at a time, after a session ends.

A person reaches their own minds here through the viewer (docs/interfaces/VIEWER.md), at `/`,
signed in with their GitHub account (`tapestry.signin`), and manages them there
(docs/interfaces/COMMANDS.md). A session opens only its account's minds in the viewer, and a key
only what its agent does:

    GET  /signin, /signin/github    sign in with GitHub, which ends in a session cookie
    POST /signout                   end the session
    GET  /api/account               the account's minds, their keys, and its history
    POST /api/minds {name}          create a mind
    POST /api/revoke {key}          revoke one of the account's keys
    GET  /api/status, /api/memories, /api/memory/N, /api/changes, /api/recall   ?mind=NAME
    POST /api/act      {mind, name, arguments}: one of viewer.ACTS, made as the person
"""

from __future__ import annotations

import hashlib
import html
import json
import logging
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlsplit

from tapestry import jobs, served, signin, tools, unrecorded, viewer
from tapestry.mind import Mind

logger = logging.getLogger("tapestry.server")
NAME = __import__("re").compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY, github_id INTEGER NOT NULL UNIQUE, login TEXT NOT NULL, opened_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS minds (
    id TEXT PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id), name TEXT NOT NULL,
    path TEXT NOT NULL, created_at REAL NOT NULL, UNIQUE (account_id, name));
CREATE TABLE IF NOT EXISTS keys (
    n INTEGER PRIMARY KEY, hash TEXT NOT NULL UNIQUE, mind_id TEXT NOT NULL REFERENCES minds(id),
    agent TEXT NOT NULL, machine TEXT NOT NULL, access TEXT NOT NULL CHECK (access IN ('read', 'write')),
    created_at REAL NOT NULL, revoked_at REAL);
CREATE TABLE IF NOT EXISTS sessions (
    hash TEXT PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id),
    started_at REAL NOT NULL, ends_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS history (
    n INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id), at REAL NOT NULL, what TEXT NOT NULL);
"""


class Registry:
    """Who holds accounts on this server, and what each owns: its minds, the keys to them, and its
    people's sessions in the viewer (docs/primitives/ACCOUNT.md, KEY.md). Kept in control.db in the
    server's home, apart from the minds. A mind is found by its id; its name is a label, unique
    only within its account."""

    def __init__(self, home: Path) -> None:
        self.home = home
        home.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.home / "control.db", timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _record(db, account_id: int, what: str) -> None:
        db.execute("INSERT INTO history (account_id, at, what) VALUES (?, ?, ?)", (account_id, time.time(), what))

    # -- accounts ---------------------------------------------------------------

    @staticmethod
    def _account(row) -> dict | None:
        return dict(row) | {"via": f"github:{row['github_id']}"} if row else None

    def open_account(self, github_id: int, login: str) -> dict:
        """The account of whoever signed in with this GitHub account, opened the first time."""
        with self._db() as db:
            row = db.execute("SELECT * FROM accounts WHERE github_id=?", (github_id,)).fetchone()
            if row is None:
                n = db.execute("INSERT INTO accounts (github_id, login, opened_at) VALUES (?, ?, ?)",
                               (github_id, login, time.time())).lastrowid
                self._record(db, n, f"Opened this account, signed in with GitHub as {login}")
            elif row["login"] != login:
                db.execute("UPDATE accounts SET login=? WHERE id=?", (login, row["id"]))
            return self._account(db.execute("SELECT * FROM accounts WHERE github_id=?", (github_id,)).fetchone())

    def accounts(self) -> list[dict]:
        with self._db() as db:
            return [self._account(r) for r in db.execute("SELECT * FROM accounts ORDER BY id")]

    def account_called(self, login: str) -> dict:
        with self._db() as db:
            row = db.execute("SELECT * FROM accounts WHERE login=?", (login,)).fetchone()
        if row is None:
            raise LookupError(f"no account signed in as {login!r} here yet; they sign in once to open it")
        return self._account(row)

    def history(self, account_id: int) -> list[dict]:
        with self._db() as db:
            return [dict(r) for r in db.execute(
                "SELECT at, what FROM history WHERE account_id=? ORDER BY n DESC", (account_id,))]

    # -- minds ------------------------------------------------------------------

    def minds(self, account_id: int | None = None) -> list[dict]:
        """One account's minds, or every mind here when none is named."""
        with self._db() as db:
            rows = db.execute("SELECT * FROM minds ORDER BY account_id, name") if account_id is None else \
                db.execute("SELECT * FROM minds WHERE account_id=? ORDER BY name", (account_id,))
            return [dict(r) for r in rows]

    def mind(self, account_id: int, name: str) -> dict:
        with self._db() as db:
            row = db.execute("SELECT * FROM minds WHERE account_id=? AND name=?", (account_id, name)).fetchone()
        if row is None:
            raise LookupError(f"there is no mind called {name!r} here")
        return dict(row)

    def add_mind(self, account_id: int, name: str, path: str | None = None) -> dict:
        """A mind for the account: a new one in the server's home, or a mind file brought in."""
        if not NAME.match(name):
            raise ValueError(f"a mind's name is lowercase letters, digits, '.', '_' or '-', not {name!r}")
        mind_id = "m_" + secrets.token_hex(8)
        where = Path(path).expanduser().resolve() if path else self.home / "minds" / f"{mind_id}.db"
        with self._db() as db:
            try:
                db.execute("INSERT INTO minds (id, account_id, name, path, created_at) VALUES (?, ?, ?, ?, ?)",
                           (mind_id, account_id, name, str(where), time.time()))
            except sqlite3.IntegrityError:
                raise ValueError(f"there is already a mind called {name!r}") from None
            self._record(db, account_id, f"Brought in the mind {name!r}" if path else f"Created the mind {name!r}")
        return self.mind(account_id, name)

    # -- keys -------------------------------------------------------------------

    @staticmethod
    def _key(row) -> dict | None:
        if row is None:
            return None
        k = dict(row)
        return {"id": f"k{k.pop('n')}", **{x: k[x] for x in ("mind_id", "agent", "machine", "access",
                                                              "created_at", "revoked_at")},
                "mind": k["name"], "account_id": k["account_id"], "path": k["path"], "hash": k["hash"]}

    _KEYS = ("SELECT keys.*, minds.name, minds.account_id, minds.path FROM keys"
             " JOIN minds ON minds.id = keys.mind_id")

    def keys(self, account_id: int | None = None) -> list[dict]:
        with self._db() as db:
            rows = db.execute(self._KEYS + " ORDER BY keys.n") if account_id is None else \
                db.execute(self._KEYS + " WHERE minds.account_id=? ORDER BY keys.n", (account_id,))
            return [self._key(r) for r in rows]

    def add_key(self, mind: dict, *, agent: str, machine: str, read_only: bool = False) -> tuple[dict, str]:
        """A new key to one mind, and its token, which is shown this once and never kept."""
        token = "tap_" + secrets.token_urlsafe(32)
        access = "read" if read_only else "write"
        with self._db() as db:
            n = db.execute("INSERT INTO keys (hash, mind_id, agent, machine, access, created_at)"
                           " VALUES (?, ?, ?, ?, ?, ?)",
                           (_hash(token), mind["id"], agent, machine, access, time.time())).lastrowid
            self._record(db, mind["account_id"],
                         f"Approved key k{n}: {agent} on {machine} may {access} {mind['name']!r}")
            return self._key(db.execute(self._KEYS + " WHERE keys.n=?", (n,)).fetchone()), token

    def revoke(self, key_id: str, account_id: int | None = None) -> dict:
        """Revoke a key: one of this account's, or any here when no account is named."""
        key = next((k for k in self.keys(account_id) if k["id"] == key_id), None)
        if key is None:
            raise KeyError(f"no key {key_id!r}")
        if not key["revoked_at"]:
            with self._db() as db:
                db.execute("UPDATE keys SET revoked_at=? WHERE n=?", (time.time(), int(key_id[1:])))
                self._record(db, key["account_id"], f"Revoked key {key_id} ({key['agent']} on {key['machine']}"
                                                    f" to {key['mind']!r})")
        return next(k for k in self.keys(account_id) if k["id"] == key_id)

    def key_for(self, token: str) -> dict | None:
        """The live key this token belongs to. Read each time, so a revoke takes effect on the
        next request (docs/primitives/KEY.md)."""
        with self._db() as db:
            k = self._key(db.execute(self._KEYS + " WHERE keys.hash=?", (_hash(token),)).fetchone())
        return k if k and not k["revoked_at"] else None

    # -- sessions in the viewer ---------------------------------------------------

    def add_session(self, account: dict, lifetime: float) -> str:
        """A session for the person who just signed in. Its token goes to their browser and is
        never kept here; sessions past their end are dropped as each new one starts."""
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self._db() as db:
            db.execute("DELETE FROM sessions WHERE ends_at <= ?", (now,))
            db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?)", (_hash(token), account["id"], now, now + lifetime))
        return token

    def session_for(self, token: str) -> dict | None:
        """The account a live session belongs to."""
        with self._db() as db:
            row = db.execute("SELECT accounts.* FROM sessions JOIN accounts ON accounts.id = sessions.account_id"
                             " WHERE sessions.hash=? AND sessions.ends_at > ?", (_hash(token), time.time())).fetchone()
        return self._account(row)

    def end_session(self, token: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM sessions WHERE hash=?", (_hash(token),))


@dataclass
class Served:
    """One mind as this server holds it: one connection, used by one request at a time."""
    id: str
    name: str
    account_id: int
    mind: Mind
    lock: threading.Lock = field(default_factory=threading.Lock)


class Server:
    def __init__(self, home: Path, *, encode: Callable | None = None, model_tag: str | None = None,
                 background: bool = True, signin: signin.SignIn | None = None) -> None:
        self.home = home
        self.signin = signin
        self.registry = Registry(home)
        self._encode, self._model_tag = encode, model_tag
        self._minds: dict[str, Served] = {}
        self._lock = threading.Lock()
        self.background = background
        self._jobs: dict[str, threading.Thread] = {}   # one run at a time for each mind
        self._viewers: dict[str, viewer.Viewer] = {}

    def account_home(self, account_id: int) -> Path:
        """Where one account's own state lives: the model its person chose to draw with, what
        background work left behind, and the topics its sessions opened. Kept apart for each
        account, so nothing one account's work says reaches another's sessions."""
        return self.home / "accounts" / str(account_id)

    def behind(self, account_id: int) -> unrecorded.Ledger:
        return unrecorded.Ledger(self.account_home(account_id) / "state" / "behind.jsonl")

    def open_topics(self, account_id: int) -> served.OpenTopics:
        return served.OpenTopics(self.account_home(account_id) / "state" / "open")

    def _encoder(self):
        if self._encode is None:
            from tapestry import embed
            self._encode, self._model_tag = embed.Encoder(), embed.MODEL_TAG
        return self._encode, self._model_tag

    def _open(self, row: dict) -> Mind:
        path = Path(row["path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        encode, tag = self._encoder()
        return Mind(path, encode=encode, model_tag=tag)

    def served(self, row: dict) -> Served:
        with self._lock:
            if row["id"] not in self._minds:
                self._minds[row["id"]] = Served(row["id"], row["name"], row["account_id"], self._open(row))
            return self._minds[row["id"]]

    def close(self) -> None:
        with self._lock:
            for s in self._minds.values():
                s.mind.close()
            for v in self._viewers.values():
                v.mind.close()
            self._minds.clear()
            self._viewers.clear()

    # -- the viewer -------------------------------------------------------------

    def viewer(self, name: str | None, account: dict) -> viewer.Viewer:
        """The viewer of one of the account's minds (the first, when none is named). It reads
        through a connection of its own that the store keeps from writing, so looking is never use;
        what the person changes goes through the agent's tools on the mind as served, as them."""
        minds = self.registry.minds(account["id"])
        if not minds:
            raise LookupError("you have no minds here yet")
        row = next((m for m in minds if m["name"] == name), None) if name else minds[0]
        if row is None:
            raise LookupError(f"there is no mind called {name!r} here")
        names = [m["name"] for m in minds]
        s = self.served(row)   # opened, and brought up to date, before anything reads it
        with self._lock:
            if row["id"] in self._viewers:
                v = self._viewers[row["id"]]
                v.minds, v.name = names, row["name"]
                return v
            encode, tag = self._encoder()
            reading = Mind.reading(s.mind.path, encode=encode, model_tag=tag)
        def act(tool: str, args: dict) -> dict:
            with s.lock:
                s.mind.via = account["via"]
                try:
                    every = [t["name"] for t in s.mind.topics()]
                    return json.loads(tools.Session(s.mind, every, by="user").call(tool, args))
                finally:
                    s.mind.via = None
        home = self.account_home(account["id"])
        def notices(m: Mind) -> list[str]:
            return [n for n in (jobs.behind_notice(self.behind(account["id"]).peek()),
                                jobs.waiting_notice(m, home)) if n]
        v = viewer.Viewer(reading, name=row["name"], notices=notices, act=act, minds=names)
        with self._lock:
            if row["id"] in self._viewers:
                reading.close()
            return self._viewers.setdefault(row["id"], v)

    def account_view(self, account: dict) -> dict:
        """What the person's account holds: its minds, the keys to each, and every change to
        either, newest first (docs/interfaces/COMMANDS.md)."""
        keys = self.registry.keys(account["id"])
        return {"login": account["login"],
                "minds": [{"name": m["name"],
                           "keys": [{k: key[k] for k in ("id", "agent", "machine", "access", "created_at",
                                                         "revoked_at")}
                                    for key in keys if key["mind_id"] == m["id"]]}
                          for m in self.registry.minds(account["id"])],
                "history": self.registry.history(account["id"])}

    def view(self, session: str | None, method: str, path: str, q: dict, body: dict) -> tuple[int, dict]:
        account = self.registry.session_for(session) if session else None
        if account is None:
            return 401, {"error": "sign in with GitHub"}
        try:
            if path == "/api/account" and method == "GET":
                return 200, self.account_view(account)
            if path == "/api/minds" and method == "POST":
                self.registry.add_mind(account["id"], str(body.get("name") or ""))
                return 200, self.account_view(account)
            if path == "/api/revoke" and method == "POST":
                self.registry.revoke(str(body.get("key") or ""), account["id"])
                return 200, self.account_view(account)
            v = self.viewer(q.get("mind") or body.get("mind"), account)
        except (LookupError, ValueError) as e:
            return 404 if isinstance(e, LookupError) else 400, {"error": f"{e.args[0]}; nothing was changed"
                                                                if method == "POST" else e.args[0]}
        if method == "POST":
            if path != "/api/act":
                return 404, {"error": "nothing here"}
            return 200, v.act(str(body.get("name") or ""), body.get("arguments") or {})
        code, out = viewer.get(v, path, q)
        return int(code), out

    # -- requests -------------------------------------------------------------

    def handle(self, token: str | None, what: str, body: dict) -> tuple[int, dict]:
        key = self.registry.key_for(token) if token else None
        if key is None:
            return 401, {"error": "this token isn't a live key on this server"}
        if what == "whoami":
            return 200, {k: key[k] for k in ("id", "mind", "agent", "machine", "access")}
        handler = getattr(self, "_" + what.replace("-", "_"), None)
        if handler is None:
            return 404, {"error": f"no such request: {what}"}
        writes = key["access"] == "write"
        if not writes and what in ("turns", "end"):
            return 403, {"error": "this key reads only; nothing was recorded"}
        s = self.served({"id": key["mind_id"], "name": key["mind"], "account_id": key["account_id"],
                         "path": key["path"]})
        with s.lock:
            s.mind.via = key["id"]
            if not writes:
                s.mind.db.execute("PRAGMA query_only=ON")
            try:
                return 200, handler(s, key, body, writes)
            finally:
                s.mind.via = None
                if not writes:
                    s.mind.db.execute("PRAGMA query_only=OFF")

    def _session_start(self, s: Served, key: dict, body: dict, writes: bool) -> dict:
        session, place = body.get("session"), body.get("place")
        if writes:
            served.ensure_place(s.mind, place, body.get("place_description"))
        text = served.session_start(
            s.mind, place=place, opened=self.open_topics(s.account_id).get(session, place),
            attached=f"{s.name!r} on a Tapestry server, through key {key['id']}"
                     f" ({key['agent']} on {key['machine']})",
            notices=[jobs.behind_notice(self.behind(s.account_id).take()),
                     jobs.waiting_notice(s.mind, self.account_home(s.account_id))],
            read_only=not writes)
        return {"text": text}

    def _before_turn(self, s: Served, key: dict, body: dict, writes: bool) -> dict:
        session, place = body.get("session"), body.get("place")
        shown: list[int] = []
        def record(ids: list[int]) -> None:
            shown.extend(ids)
            if writes and body.get("record") is not False:
                s.mind.episode(session, place).add_recalled(ids)
        text = served.before_turn(s.mind, session=session, place=place, prompt=body.get("prompt") or "",
                                  opened=self.open_topics(s.account_id).get(session, place),
                                  notices=[jobs.behind_notice(self.behind(s.account_id).take())], record=record)
        return {"text": text, "highlights": len(shown)}

    def _turns(self, s: Served, key: dict, body: dict, writes: bool) -> dict:
        if not body.get("session"):
            raise ValueError("an episode belongs to a session, and this request names none")
        return served.add_turns(s.mind, session=body["session"], place=body.get("place"),
                                turns=list(body.get("turns") or []))

    def _end(self, s: Served, key: dict, body: dict, writes: bool) -> dict:
        served.end(s.mind, session=body["session"], place=body.get("place"))
        if self.background:
            self.start_jobs(s)
        return {"ended": body["session"]}

    def _tool(self, s: Served, key: dict, body: dict, writes: bool) -> dict:
        session, place = body.get("session"), body.get("place")
        opened = self.open_topics(s.account_id)
        sess = tools.Session(s.mind, opened.get(session, place), place=place,
                             episode=s.mind.episode(session, place) if (session and writes) else None,
                             on_change=lambda names: opened.save(session, place, names))
        text = sess.call(body.get("name") or "", body.get("arguments") or {})
        if not writes and '"error"' in text and "readonly" in text:
            text = json.dumps({"error": "this key reads only; nothing was changed"})
        return {"text": text}

    # -- background work --------------------------------------------------------

    def start_jobs(self, s: Served) -> None:
        """One background run for this mind, unless one is already going for it. Another
        mind's run never holds it up. It draws with the model the mind's account chose."""
        if (t := self._jobs.get(s.id)) and t.is_alive():
            return
        def run():
            out = jobs.run(self.account_home(s.account_id), lambda: self._open({"path": s.mind.path}),
                           self.behind(s.account_id),
                           lock=self.home / "jobs" / f"{s.id}.lock")
            logger.info("background work on %s: %s", s.id, out)
        self._jobs[s.id] = threading.Thread(target=run, name=f"tapestry-jobs-{s.id}", daemon=True)
        self._jobs[s.id].start()


def http_server(app: Server, host: str = "127.0.0.1", port: int = 8650) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        # The request line's query is left out: a sign-in's code and state travel in it.
        def log_request(self, code="-", size="-"):
            logger.info("%s %s %s", self.command, urlsplit(self.path).path, code)

        def log_message(self, fmt, *args):
            logger.info("%s %s", self.address_string(), fmt % args)

        def _reply(self, code: int, body: dict | bytes, kind: str = "application/json",
                   extra: list[tuple[str, str]] = ()) -> None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            for k, v in [*viewer.headers().items(), *extra]:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _token(self) -> str | None:
            auth = self.headers.get("Authorization") or ""
            return auth[7:] if auth.startswith("Bearer ") else None

        def _session(self) -> str | None:
            return signin.cookies(self.headers.get("Cookie")).get(signin.SESSION_COOKIE)

        def _signin(self, path: str, q: dict) -> None:
            if app.signin is None:
                return self._reply(503, {"error": "sign-in isn't set up on this server: it needs TAPESTRY_BASE_URL,"
                                         " TAPESTRY_GITHUB_CLIENT_ID and TAPESTRY_GITHUB_CLIENT_SECRET"})
            if path == "/signin":
                where, state = app.signin.start()
                return self._reply(302, b"", "text/plain", [("Location", where), ("Set-Cookie", state)])
            gone = ("Set-Cookie", signin.cookie(signin.STATE_COOKIE, "", 0))
            try:
                who = app.signin.finish(q.get("code", ""), q.get("state", ""),
                                          signin.cookies(self.headers.get("Cookie")).get(signin.STATE_COOKIE))
            except signin.Refused as e:
                logger.info("sign-in refused: %s", e)
                page = (f"<!doctype html><title>Tapestry</title><p>{html.escape(str(e))}</p>"
                        f'<p><a href="/signin">Sign in with GitHub</a></p>').encode()
                return self._reply(403, page, "text/html; charset=utf-8", [gone])
            session = app.registry.add_session(app.registry.open_account(*who), signin.SESSION_LIFETIME)
            self._reply(302, b"", "text/plain", [("Location", "/"), gone,
                        ("Set-Cookie", signin.cookie(signin.SESSION_COOKIE, session, signin.SESSION_LIFETIME))])

        def _view(self, method: str, body: dict) -> None:
            url = urlsplit(self.path)
            q = {k: v[-1] for k, v in parse_qs(url.query).items()}
            try:
                code, out = app.view(self._session(), method, url.path, q, body)
            except Exception as e:
                logger.exception("viewer request %s failed", url.path)
                code, out = 500, {"error": f"the mind couldn't be read ({type(e).__name__}: {e}); nothing was changed"}
            self._reply(code, out)

        def do_GET(self):
            url = urlsplit(self.path)
            path = url.path
            if path == "/v1/health":
                return self._reply(200, {"ok": True})
            if path in ("/signin", "/signin/github"):
                return self._signin(path, {k: v[-1] for k, v in parse_qs(url.query).items()})
            if path == "/":
                return self._reply(200, viewer.page(), "text/html; charset=utf-8")
            if path.startswith("/api/"):
                return self._view("GET", {})
            self._reply(404, {"error": "not found"})

        def do_POST(self):
            path = urlsplit(self.path).path
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("a request's body is a JSON object")
            except ValueError as e:
                return self._reply(400, {"error": f"{e}; nothing was changed"})
            if path == "/signout" or path.startswith("/api/"):
                if app.signin and not app.signin.same_site(self.headers.get("Origin")):
                    return self._reply(403, {"error": "only this server's own pages change a mind; nothing was changed"})
            if path == "/signout":
                if session := self._session():
                    app.registry.end_session(session)
                return self._reply(200, {"signed_out": True}, extra=[
                    ("Set-Cookie", signin.cookie(signin.SESSION_COOKIE, "", 0))])
            if path.startswith("/api/"):
                return self._view("POST", body)
            if not path.startswith("/v1/"):
                return self._reply(404, {"error": "not found"})
            try:
                code, out = app.handle(self._token(), path[4:], body)
            except Exception as e:
                logger.exception("request %s failed", self.path)
                code, out = 500, {"error": f"{type(e).__name__}: {e}; nothing was changed"}
            self._reply(code, out)

    return ThreadingHTTPServer((host, port), Handler)
