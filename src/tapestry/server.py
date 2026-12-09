"""The Tapestry server: one place that serves each of its owner's minds (PLAN.md stage 6).

Machines reach a mind here with a token, one per agent per machine, which the owner makes with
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

The owner reaches every mind here through the viewer (docs/interfaces/VIEWER.md), at `/`, signed
in with their GitHub account (`tapestry.signin`). A session opens only the viewer, and a key only
what its agent does:

    GET  /signin, /signin/github    sign in with GitHub, which ends in a session cookie
    POST /signout                   end the session
    GET  /api/status, /api/memories, /api/memory/N, /api/changes, /api/recall   ?mind=NAME
    POST /api/act      {mind, name, arguments}: one of viewer.ACTS, made as the owner
"""

from __future__ import annotations

import hashlib
import html
import json
import logging
import secrets
import threading
import time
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


class Registry:
    """The server's minds, keys and the owner's sessions, kept in its home as minds.json, keys.json
    and sessions.json."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self._lock = threading.Lock()

    def _read(self, name: str) -> dict | list:
        try:
            return json.loads((self.home / name).read_text())
        except FileNotFoundError:
            return {} if name == "minds.json" else []

    def _write(self, name: str, value) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        tmp = self.home / f".{name}.tmp"
        tmp.write_text(json.dumps(value, indent=1))
        tmp.chmod(0o600)
        tmp.replace(self.home / name)

    def minds(self) -> dict[str, str]:
        return dict(self._read("minds.json"))

    def add_mind(self, name: str, path: str | None = None) -> Path:
        """A mind for the owner: a new one in the server's home, or a mind file that exists."""
        if not NAME.match(name):
            raise ValueError(f"a mind's name is lowercase letters, digits, '.', '_' or '-', not {name!r}")
        with self._lock:
            minds = self.minds()
            if name in minds:
                raise ValueError(f"there is already a mind called {name!r}")
            where = Path(path).expanduser().resolve() if path else self.home / "minds" / f"{name}.db"
            minds[name] = str(where)
            self._write("minds.json", minds)
        return where

    def add_session(self, owner: dict, lifetime: float) -> str:
        """A session for the owner who just signed in. Its token goes to their browser and is never
        kept here; sessions past their end are dropped as each new one starts."""
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self._lock:
            live = [x for x in self._read("sessions.json") if x["ends_at"] > now]
            self._write("sessions.json", live + [{"hash": _hash(token), "owner": owner["id"],
                                                   "started_at": now, "ends_at": now + lifetime}])
        return token

    def session_for(self, token: str) -> dict | None:
        """The owner a live session belongs to. Read from disk each time, like a key."""
        h, now = _hash(token), time.time()
        s = next((x for x in self._read("sessions.json") if secrets.compare_digest(x["hash"], h)), None)
        return {"id": s["owner"]} if s and s["ends_at"] > now else None

    def end_session(self, token: str) -> None:
        h = _hash(token)
        with self._lock:
            self._write("sessions.json", [x for x in self._read("sessions.json") if x["hash"] != h])

    def keys(self) -> list[dict]:
        return list(self._read("keys.json"))

    def add_key(self, *, mind: str, agent: str, machine: str, read_only: bool = False) -> tuple[dict, str]:
        """A new key, and its token, which is shown this once and never kept."""
        if mind not in self.minds():
            raise ValueError(f"there is no mind called {mind!r}; `tapestry server mind add {mind}` makes one")
        token = "tap_" + secrets.token_urlsafe(32)
        with self._lock:
            keys = self.keys()
            key = {"id": f"k{len(keys) + 1}", "hash": _hash(token), "mind": mind, "agent": agent,
                   "machine": machine, "access": "read" if read_only else "write",
                   "created_at": time.time(), "revoked_at": None}
            self._write("keys.json", keys + [key])
        return key, token

    def revoke(self, key_id: str) -> dict:
        with self._lock:
            keys = self.keys()
            for k in keys:
                if k["id"] == key_id:
                    if not k["revoked_at"]:
                        k["revoked_at"] = time.time()
                        self._write("keys.json", keys)
                    return k
        raise KeyError(f"no key {key_id!r}")

    def key_for(self, token: str) -> dict | None:
        """The live key this token belongs to. Read from disk each time, so a revoke takes effect
        on the next request (docs/primitives/KEY.md)."""
        h = _hash(token)
        return next((k for k in self.keys() if secrets.compare_digest(k["hash"], h) and not k["revoked_at"]), None)


@dataclass
class Served:
    """One mind as this server holds it: one connection, used by one request at a time."""
    name: str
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
        self.behind = unrecorded.Ledger(home / "state" / "behind.jsonl")
        self.open = served.OpenTopics(home / "state" / "open")
        self._jobs: dict[str, threading.Thread] = {}   # one run at a time for each mind
        self._viewers: dict[tuple[str, str], viewer.Viewer] = {}

    def _encoder(self):
        if self._encode is None:
            from tapestry import embed
            self._encode, self._model_tag = embed.Encoder(), embed.MODEL_TAG
        return self._encode, self._model_tag

    def _open(self, name: str) -> Mind:
        path = Path(self.registry.minds()[name])
        path.parent.mkdir(parents=True, exist_ok=True)
        encode, tag = self._encoder()
        return Mind(path, encode=encode, model_tag=tag)

    def served(self, name: str) -> Served:
        with self._lock:
            if name not in self._minds:
                self._minds[name] = Served(name, self._open(name))
            return self._minds[name]

    def close(self) -> None:
        with self._lock:
            for s in self._minds.values():
                s.mind.close()
            for v in self._viewers.values():
                v.mind.close()
            self._minds.clear()
            self._viewers.clear()

    # -- the viewer -------------------------------------------------------------

    def viewer(self, name: str | None, owner: dict) -> viewer.Viewer:
        """The viewer of one of the owner's minds (the first, when none is named). It reads through
        a connection of its own that the store keeps from writing, so looking is never use; what
        the owner changes goes through the agent's tools on the mind as served, as the owner."""
        minds = list(self.registry.minds())
        if not minds:
            raise LookupError("this server holds no minds yet; `tapestry server mind add NAME` makes one")
        name = name or minds[0]
        if name not in minds:
            raise LookupError(f"there is no mind called {name!r} here")
        s = self.served(name)   # opened, and brought up to date, before anything reads it
        with self._lock:
            if (name, owner["id"]) in self._viewers:
                v = self._viewers[name, owner["id"]]
                v.minds = minds
                return v
            encode, tag = self._encoder()
            reading = Mind.reading(s.mind.path, encode=encode, model_tag=tag)
        def act(tool: str, args: dict) -> dict:
            with s.lock:
                s.mind.via = owner["id"]
                try:
                    every = [t["name"] for t in s.mind.topics()]
                    return json.loads(tools.Session(s.mind, every, by="user").call(tool, args))
                finally:
                    s.mind.via = None
        def notices(m: Mind) -> list[str]:
            return [n for n in (jobs.behind_notice(self.behind.peek()), jobs.waiting_notice(m, self.home)) if n]
        v = viewer.Viewer(reading, name=name, notices=notices, act=act, minds=minds)
        with self._lock:
            if (name, owner["id"]) in self._viewers:
                reading.close()
            return self._viewers.setdefault((name, owner["id"]), v)

    def view(self, session: str | None, method: str, path: str, q: dict, body: dict) -> tuple[int, dict]:
        owner = self.registry.session_for(session) if session else None
        if owner is None:
            return 401, {"error": "sign in with GitHub"}
        try:
            v = self.viewer(q.get("mind") or body.get("mind"), owner)
        except LookupError as e:
            return 404, {"error": str(e)}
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
        s = self.served(key["mind"])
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
            s.mind, place=place, opened=self.open.get(session, place),
            attached=f"{s.name!r} on a Tapestry server, through key {key['id']}"
                     f" ({key['agent']} on {key['machine']})",
            notices=[jobs.behind_notice(self.behind.take()), jobs.waiting_notice(s.mind, self.home)],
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
                                  opened=self.open.get(session, place),
                                  notices=[jobs.behind_notice(self.behind.take())], record=record)
        return {"text": text, "highlights": len(shown)}

    def _turns(self, s: Served, key: dict, body: dict, writes: bool) -> dict:
        if not body.get("session"):
            raise ValueError("an episode belongs to a session, and this request names none")
        return served.add_turns(s.mind, session=body["session"], place=body.get("place"),
                                turns=list(body.get("turns") or []))

    def _end(self, s: Served, key: dict, body: dict, writes: bool) -> dict:
        served.end(s.mind, session=body["session"], place=body.get("place"))
        if self.background:
            self.start_jobs(s.name)
        return {"ended": body["session"]}

    def _tool(self, s: Served, key: dict, body: dict, writes: bool) -> dict:
        session, place = body.get("session"), body.get("place")
        sess = tools.Session(s.mind, self.open.get(session, place), place=place,
                             episode=s.mind.episode(session, place) if (session and writes) else None,
                             on_change=lambda names: self.open.save(session, place, names))
        text = sess.call(body.get("name") or "", body.get("arguments") or {})
        if not writes and '"error"' in text and "readonly" in text:
            text = json.dumps({"error": "this key reads only; nothing was changed"})
        return {"text": text}

    # -- background work --------------------------------------------------------

    def start_jobs(self, name: str) -> None:
        """One background run for this mind, unless one is already going for it. Another
        mind's run never holds it up."""
        if (t := self._jobs.get(name)) and t.is_alive():
            return
        def run():
            out = jobs.run(self.home, lambda: self._open(name), self.behind,
                           lock=self.home / "jobs" / f"{name}.lock")
            logger.info("background work on %s: %s", name, out)
        self._jobs[name] = threading.Thread(target=run, name=f"tapestry-jobs-{name}", daemon=True)
        self._jobs[name].start()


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
                                         " TAPESTRY_GITHUB_CLIENT_ID, TAPESTRY_GITHUB_CLIENT_SECRET and"
                                         " TAPESTRY_OWNER_GITHUB_ID"})
            if path == "/signin":
                where, state = app.signin.start()
                return self._reply(302, b"", "text/plain", [("Location", where), ("Set-Cookie", state)])
            gone = ("Set-Cookie", signin.cookie(signin.STATE_COOKIE, "", 0))
            try:
                owner = app.signin.finish(q.get("code", ""), q.get("state", ""),
                                          signin.cookies(self.headers.get("Cookie")).get(signin.STATE_COOKIE))
            except signin.Refused as e:
                logger.info("sign-in refused: %s", e)
                page = (f"<!doctype html><title>Tapestry</title><p>{html.escape(str(e))}</p>"
                        f'<p><a href="/signin">Sign in with GitHub</a></p>').encode()
                return self._reply(403, page, "text/html; charset=utf-8", [gone])
            session = app.registry.add_session(owner, signin.SESSION_LIFETIME)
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
