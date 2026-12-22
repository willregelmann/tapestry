"""The Tapestry server: one place that serves minds, each owned by one account
(docs/primitives/ACCOUNT.md). Whoever it lets sign in with GitHub has an account here.

An agent on a machine reaches a mind here through a key, which exists only once the account's
person approves it at sign-in (docs/primitives/KEY.md, docs/interfaces/SIGN_IN.md). The server is
the OAuth authorization server its clients use (`tapestry.signin`): a key is one approval, and the
access and refresh tokens a client holds for it are kept here only as hashes. A key names one mind,
and every turn and evidence entry written through it names the key.

Every hook and every tool a session uses is a POST to /v1/<what> with an access token as a bearer:

    whoami         the key's name, mind and access
    session-start  what a session starts with                       {session, place, place_description}
    before-turn    recall for a prompt                              {session, place, prompt}
    heard          recall for what a tool brought                   {session, place, words}
    turns          add turns to the session's episode               {session, place, turns: [{key, source, text, ts}]}
    end            end the episode, then start background work      {session, place}
    tool           one agent tool call                              {session, place, name, arguments}

Each mind is used by one request at a time, so writes never contend. A read-only key's
requests are given the mind opened for reading, whose store refuses writes. Background work runs
here, where the mind lives (docs/interfaces/JOBS.md), one run at a time, when a session ends or goes
quiet.

Any MCP host can reach the same tools at /mcp with an access token (`tapestry.app`), and gets
the tools only: nothing from its conversations reaches an episode.

A person reaches their own minds here through the viewer (docs/interfaces/VIEWER.md), at `/`,
signed in with their GitHub account, and manages them there (docs/interfaces/COMMANDS.md). A session
opens only its account's minds in the viewer, and a key only what its agent does:

    GET  /signin, /signin/github    sign in with GitHub, which ends in a session cookie
    GET  /approve?request=…         approve a client that asked for a key (POST to decide)
    POST /signout                   end the session
    GET  /api/account               the account's minds, their keys, and its history
    POST /api/minds {name}          create a mind
    POST /api/revoke {key}          revoke one of the account's keys
    GET  /api/status, /api/memories, /api/memory/N, /api/changes, /api/recall   ?mind=NAME
    POST /api/act      {mind, name, arguments}: one of viewer.ACTS, made as the person
"""

from __future__ import annotations

import contextvars
import fcntl
import hashlib
import json
import logging
import os
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, TYPE_CHECKING, Callable

from opentelemetry import trace

from tapestry import jobs, served, sources, tools, viewer
from tapestry.mind import Mind
from tapestry.state import State

if TYPE_CHECKING:
    from tapestry.at_rest import DataKey, MasterKey

logger = logging.getLogger("tapestry.server")
tracer = trace.get_tracer("tapestry.server")
NAME = __import__("re").compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
# How long a refresh token works after its first use. A client can be stopped after the server spends
# its token and before it keeps the new one, and the spent one is then all it has.
SPENT_WORKS_FOR = 2 * 60
CHOOSE = "Whoever runs this server chooses one for every mind on it, by setting ANTHROPIC_API_KEY."


def master_key(home: Path) -> MasterKey | None:
    """The master key this process was started with, taken out of its environment so that nothing it
    starts is handed it, or None for a server that encrypts nothing. Raises at_rest.WontOpen for one
    that can't be used (tapestry.at_rest)."""
    named = {n: v for n, v in os.environ.items() if n.startswith(("TAPESTRY_MASTER_KEY", "TAPESTRY_OLD_MASTER_KEY"))}
    if not named:
        return None
    from tapestry.at_rest import MasterKey
    for n in named:
        del os.environ[n]
    return MasterKey.from_env(named, home)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY, github_id INTEGER NOT NULL UNIQUE, login TEXT NOT NULL, opened_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS minds (
    id TEXT PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id), name TEXT NOT NULL,
    path TEXT NOT NULL, created_at REAL NOT NULL,
    -- The encryption key of the mind's file, wrapped by the server's master key (tapestry.at_rest), or
    -- NULL for a file that isn't encrypted; `encrypting` while the file is being replaced.
    data_key TEXT, encrypting INTEGER NOT NULL DEFAULT 0, UNIQUE (account_id, name));
CREATE TABLE IF NOT EXISTS oauth_clients (
    client_id TEXT PRIMARY KEY, info TEXT NOT NULL, registered_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS oauth_requests (
    id TEXT PRIMARY KEY, client_id TEXT NOT NULL REFERENCES oauth_clients(client_id),
    params TEXT NOT NULL, expires_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS keys (
    n INTEGER PRIMARY KEY, client_id TEXT NOT NULL REFERENCES oauth_clients(client_id),
    mind_id TEXT NOT NULL REFERENCES minds(id), name TEXT NOT NULL,
    access TEXT NOT NULL CHECK (access IN ('read', 'write')), created_at REAL NOT NULL, revoked_at REAL);
-- Codes and tokens are kept only as hashes. A refresh token has no end of its own: it lasts as
-- long as its key (docs/primitives/KEY.md) until it is used, and then for SPENT_WORKS_FOR.
CREATE TABLE IF NOT EXISTS oauth_codes (
    hash TEXT PRIMARY KEY, key_n INTEGER NOT NULL REFERENCES keys(n), params TEXT NOT NULL,
    expires_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS oauth_tokens (
    hash TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK (kind IN ('access', 'refresh')),
    key_n INTEGER NOT NULL REFERENCES keys(n), scopes TEXT NOT NULL, resource TEXT,
    expires_at REAL, used_at REAL);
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
    only within its account.

    With a master key, each new mind's file is encrypted with a data key of its own, kept here wrapped
    (tapestry.at_rest). The wrapped key is never part of what a mind or a key is shown as."""

    def __init__(self, home: Path, master: MasterKey | None = None) -> None:
        self.home, self.master = home, master
        home.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript(SCHEMA)
            have = {c["name"] for c in db.execute("PRAGMA table_info(minds)")}
            for col, decl in (("data_key", "TEXT"), ("encrypting", "INTEGER NOT NULL DEFAULT 0")):
                if col not in have:   # a server from before minds were encrypted
                    db.execute(f"ALTER TABLE minds ADD COLUMN {col} {decl}")

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.home / "control.db", timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA secure_delete=ON")   # a wrapped key that was replaced isn't left in the file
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

    @staticmethod
    def _mind(row) -> dict:
        m = dict(row)
        wrapped, encrypting = m.pop("data_key"), m.pop("encrypting")
        return m | {"encrypted": wrapped is not None and not encrypting}

    def minds(self, account_id: int | None = None) -> list[dict]:
        """One account's minds, or every mind here when none is named."""
        with self._db() as db:
            rows = db.execute("SELECT * FROM minds ORDER BY account_id, name") if account_id is None else \
                db.execute("SELECT * FROM minds WHERE account_id=? ORDER BY name", (account_id,))
            return [self._mind(r) for r in rows]

    def mind(self, account_id: int, name: str) -> dict:
        with self._db() as db:
            row = db.execute("SELECT * FROM minds WHERE account_id=? AND name=?", (account_id, name)).fetchone()
        if row is None:
            raise LookupError(f"there is no mind called {name!r} here")
        return self._mind(row)

    def add_mind(self, account_id: int, name: str, path: str | None = None) -> dict:
        """A mind for the account: a new one in the server's home, or a mind file brought in. That file
        is served where it is, or, with a master key, an encrypted copy of it in the server's home is."""
        with self._db() as db:
            self._make_file(self._new_mind(db, account_id, name, path), path)
        return self.mind(account_id, name)

    def _new_mind(self, db, account_id: int, name: str, path: str | None = None):
        if not NAME.match(name):
            raise ValueError(f"a mind's name is lowercase letters, digits, '.', '_' or '-', not {name!r}")
        mind_id = "m_" + secrets.token_hex(8)
        data_key = self._new_data_key(db)
        where = Path(path).expanduser().resolve() if path and not data_key else self.home / "minds" / f"{mind_id}.db"
        try:
            db.execute("INSERT INTO minds (id, account_id, name, path, created_at, data_key) VALUES (?, ?, ?, ?, ?, ?)",
                       (mind_id, account_id, name, str(where), time.time(), data_key))
        except sqlite3.IntegrityError:
            raise ValueError(f"there is already a mind called {name!r}") from None
        self._record(db, account_id, f"Brought in the mind {name!r}" if path else f"Created the mind {name!r}")
        return db.execute("SELECT * FROM minds WHERE id=?", (mind_id,)).fetchone()

    # -- minds encrypted at rest (tapestry.at_rest) ----------------------------------

    def _new_data_key(self, db) -> str | None:
        """A new mind's data key, wrapped, or None on a server that encrypts none. A master key that
        doesn't open what is already here never wraps another."""
        self._check(db)
        if self.master is None:
            return None
        from tapestry.at_rest import DataKey
        return self.master.wrap(DataKey.new())

    def _make_file(self, row, source: str | None = None) -> None:
        """An encrypted mind's file, made with its row and last of all, so that one missing later is
        known to be lost and is never made again empty. A plain mind's is made when it's first opened."""
        if row["data_key"] is None:
            return
        from tapestry import at_rest
        path, key = Path(row["path"]), self.master.unwrap(row["data_key"])
        path.parent.mkdir(parents=True, exist_ok=True)
        if source:
            at_rest.bring_in(Path(source).expanduser(), path, key)
        else:
            at_rest.connect(path, key, new=True).close()

    def data_key(self, mind_id: str) -> DataKey | None:
        """What opens a mind's file, or None for one that isn't encrypted. Raises at_rest.WontOpen when
        it is encrypted and can't be opened here."""
        with self._db() as db:
            row = db.execute("SELECT name, data_key, encrypting FROM minds WHERE id=?", (mind_id,)).fetchone()
        return self._unwrapped(row) if row and row["data_key"] is not None else None

    def _unwrapped(self, row) -> DataKey:
        from tapestry.at_rest import WontOpen
        if row["encrypting"]:
            raise WontOpen(f"encrypting the mind {row['name']!r} was interrupted; nothing is lost, and "
                           "`tapestry server mind encrypt` finishes it")
        if self.master is None:
            raise WontOpen(f"the mind {row['name']!r} is encrypted, and there is no master key here to open it with: "
                           "set TAPESTRY_MASTER_KEY or TAPESTRY_MASTER_KEY_FILE")
        try:
            return self.master.unwrap(row["data_key"])
        except WontOpen as e:
            raise WontOpen(f"the mind {row['name']!r} can't be opened: {e}") from None

    def _check(self, db) -> None:
        for row in db.execute("SELECT name, data_key, 0 AS encrypting FROM minds WHERE data_key IS NOT NULL"):
            self._unwrapped(row)

    def check(self) -> None:
        """Raise at_rest.WontOpen unless the master key here opens the data key of every encrypted mind."""
        with self._db() as db:
            self._check(db)

    def hold(self, *, alone: bool = False) -> IO:
        """Hold the minds' files open for use until what this returns is closed: with others who use
        them, or `alone` to replace one, which is refused while a server or a backup is running."""
        lock = open(self.home / "in-use.lock", "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB if alone else fcntl.LOCK_SH)
        except BlockingIOError:
            lock.close()
            raise RuntimeError(f"a server or a backup is using the minds in {self.home}: stop it first") from None
        return lock

    def encrypt(self, mind_id: str) -> bool:
        """Encrypt a mind's file where it is. False when it already was. Its data key is kept before the
        file is touched, and stays marked until the file is known to be encrypted, so an interruption
        never leaves a file whose key is gone, and running this again finishes it."""
        from tapestry import at_rest
        with self.hold(alone=True), self._db() as db:
            row = db.execute("SELECT * FROM minds WHERE id=?", (mind_id,)).fetchone()
            if row["data_key"] is not None and not row["encrypting"]:
                return False
            if self.master is None:
                raise at_rest.WontOpen("there is no master key here: set TAPESTRY_MASTER_KEY or TAPESTRY_MASTER_KEY_FILE")
            wrapped, path = row["data_key"] or self._new_data_key(db), Path(row["path"])
            db.execute("UPDATE minds SET data_key=?, encrypting=1 WHERE id=?", (wrapped, mind_id))
            db.commit()
            key = self.master.unwrap(wrapped)
            try:
                if path.exists():
                    at_rest.encrypt(path, key)
                elif State(path).folder.exists():
                    raise at_rest.WontOpen(f"the mind {row['name']!r} has been used, and there is no file at {path}")
                else:   # made and never opened, so there is nothing in it yet
                    self._make_file(dict(row) | {"data_key": wrapped})
            except Exception:
                there = path.exists() and path.stat().st_size
                if at_rest.is_plain(path) if there else row["data_key"] is None:   # no file uses this data key
                    db.execute("UPDATE minds SET data_key=NULL, encrypting=0 WHERE id=?", (mind_id,))
                    db.commit()
                raise
            db.execute("UPDATE minds SET encrypting=0 WHERE id=?", (mind_id,))
            self._record(db, row["account_id"], f"Encrypted the file of the mind {row['name']!r}")
            return True

    def rewrap(self) -> int:
        """Wrap every data key with the new master key instead of the old: all of them, or none. The
        files aren't touched. Returns how many there were."""
        with self._db() as db:
            rows = db.execute("SELECT id, data_key FROM minds WHERE data_key IS NOT NULL").fetchall()
            db.executemany("UPDATE minds SET data_key=? WHERE id=?",
                           [(self.master.rewrap(r["data_key"]), r["id"]) for r in rows])
            return len(rows)

    # -- keys -------------------------------------------------------------------

    @staticmethod
    def _key(row) -> dict | None:
        if row is None:
            return None
        k = dict(row)
        return {"id": f"k{k['n']}", **{x: k[x] for x in ("mind_id", "name", "access", "client_id",
                                                          "created_at", "revoked_at")},
                "mind": k["mind_name"], "account_id": k["account_id"], "path": k["path"]}

    _KEYS = ("SELECT keys.*, minds.name AS mind_name, minds.account_id, minds.path FROM keys"
             " JOIN minds ON minds.id = keys.mind_id")

    def keys(self, account_id: int | None = None) -> list[dict]:
        with self._db() as db:
            rows = db.execute(self._KEYS + " ORDER BY keys.n") if account_id is None else \
                db.execute(self._KEYS + " WHERE minds.account_id=? ORDER BY keys.n", (account_id,))
            return [self._key(r) for r in rows]

    def key(self, key_id: str) -> dict | None:
        """A live key by its id. Read each time, so a revoke takes effect on the next request."""
        with self._db() as db:
            k = self._key(db.execute(self._KEYS + " WHERE keys.n=?", (int(key_id.lstrip("k") or 0),)).fetchone())
        return k if k and not k["revoked_at"] else None

    def revoke(self, key_id: str, account_id: int | None = None) -> dict:
        """Revoke a key: one of this account's, or any here when no account is named. Every token
        it was given stops working with it."""
        key = next((k for k in self.keys(account_id) if k["id"] == key_id), None)
        if key is None:
            raise KeyError(f"no key {key_id!r}")
        if not key["revoked_at"]:
            with self._db() as db:
                db.execute("UPDATE keys SET revoked_at=? WHERE n=?", (time.time(), int(key_id[1:])))
                self._record(db, key["account_id"], f"Revoked key {key_id} ({key['name']} to {key['mind']!r})")
        return next(k for k in self.keys(account_id) if k["id"] == key_id)

    def key_for(self, token: str) -> dict | None:
        """The live key an access token was given for (docs/primitives/KEY.md)."""
        found = self.token(token, "access")
        return found["key"] if found else None

    # -- clients asking for a key (docs/interfaces/SIGN_IN.md) -----------------------

    def add_client(self, client_id: str, info: str) -> None:
        with self._db() as db:
            db.execute("INSERT INTO oauth_clients VALUES (?, ?, ?)", (client_id, info, time.time()))

    def client(self, client_id: str) -> str | None:
        with self._db() as db:
            row = db.execute("SELECT info FROM oauth_clients WHERE client_id=?", (client_id,)).fetchone()
        return row[0] if row else None

    def add_request(self, client_id: str, params: str, lifetime: float) -> str:
        """A client's request for a key, waiting for the person to approve it. It lapses unless
        approved in time; lapsed requests are dropped as each new one comes."""
        request = secrets.token_urlsafe(24)
        now = time.time()
        with self._db() as db:
            db.execute("DELETE FROM oauth_requests WHERE expires_at <= ?", (now,))
            db.execute("INSERT INTO oauth_requests VALUES (?, ?, ?, ?)", (request, client_id, params, now + lifetime))
        return request

    def request(self, request: str) -> tuple[str, str] | None:
        """The client and parameters of a request still waiting, or None once it has lapsed."""
        with self._db() as db:
            row = db.execute("SELECT client_id, params FROM oauth_requests WHERE id=? AND expires_at > ?",
                             (request, time.time())).fetchone()
        return (row[0], row[1]) if row else None

    def decline(self, request: str) -> str | None:
        """Drop a request. Returns its parameters, or None if it had already gone."""
        with self._db() as db:
            row = db.execute("SELECT params FROM oauth_requests WHERE id=?", (request,)).fetchone()
            db.execute("DELETE FROM oauth_requests WHERE id=?", (request,))
        return row[0] if row else None

    def approve(self, request: str, account: dict, *, name: str, code: str, code_lifetime: float,
                mind: str | None = None, new_mind: str | None = None, read_only: bool = False) -> tuple[dict, str]:
        """The account's person approves a request: the only way a key comes to exist. The key
        reaches one of their minds, or a new one, made here, as the approval makes the key, and
        the code its client exchanges for it is kept with it. Returns the key and the request's
        parameters. Raises LookupError when the request has lapsed and ValueError when the mind
        can't be had; whatever fails, nothing is made."""
        access = "read" if read_only else "write"
        with self._db() as db:
            row = db.execute("SELECT client_id, params FROM oauth_requests WHERE id=? AND expires_at > ?",
                             (request, time.time())).fetchone()
            if row is None:
                raise LookupError("that request has lapsed: start again from the agent's machine")
            if new_mind is not None:
                target = self._new_mind(db, account["id"], new_mind)
            else:
                target = db.execute("SELECT * FROM minds WHERE account_id=? AND name=?",
                                    (account["id"], mind or "")).fetchone()
                if target is None:
                    raise ValueError("choose one of your minds, or a new one")
            db.execute("DELETE FROM oauth_requests WHERE id=?", (request,))
            n = db.execute("INSERT INTO keys (client_id, mind_id, name, access, created_at) VALUES (?, ?, ?, ?, ?)",
                           (row["client_id"], target["id"], name, access, time.time())).lastrowid
            db.execute("INSERT INTO oauth_codes VALUES (?, ?, ?, ?)",
                       (_hash(code), n, row["params"], time.time() + code_lifetime))
            self._record(db, account["id"], f"Approved key k{n}: {name} may {access} {target['name']!r}")
            if new_mind is not None:
                self._make_file(target)
            return self._key(db.execute(self._KEYS + " WHERE keys.n=?", (n,)).fetchone()), row["params"]

    # -- what a client holds for its key --------------------------------------------

    def code(self, code: str) -> tuple[dict, str, float] | None:
        """The live key, parameters and end of a code not yet used."""
        with self._db() as db:
            row = db.execute("SELECT key_n, params, expires_at FROM oauth_codes WHERE hash=? AND expires_at > ?",
                             (_hash(code), time.time())).fetchone()
        key = self.key(f"k{row[0]}") if row else None
        return (key, row[1], row[2]) if key else None

    def use_code(self, code: str) -> bool:
        """A code is used once: True for the one use that takes it."""
        with self._db() as db:
            return db.execute("DELETE FROM oauth_codes WHERE hash=?", (_hash(code),)).rowcount == 1

    def issue(self, key: dict, scopes: list[str], resource: str | None, lifetime: float) -> tuple[str, str]:
        """A new access token, lasting `lifetime`, and a refresh token that lasts as long as the key."""
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with self._db() as db:
            n, scope = int(key["id"][1:]), " ".join(scopes)
            db.executemany("INSERT INTO oauth_tokens (hash, kind, key_n, scopes, resource, expires_at)"
                           " VALUES (?, ?, ?, ?, ?, ?)",
                           [(_hash(access), "access", n, scope, resource, time.time() + lifetime),
                            (_hash(refresh), "refresh", n, scope, resource, None)])
        return access, refresh

    def token(self, token: str, kind: str) -> dict | None:
        """A token that still works, with its live key, scopes, resource and end. A refresh token
        works until it has been used, and for SPENT_WORKS_FOR after its first use."""
        now = time.time()
        with self._db() as db:
            row = db.execute("SELECT * FROM oauth_tokens WHERE hash=? AND kind=?"
                             " AND (used_at IS NULL OR used_at > ?) AND (expires_at IS NULL OR expires_at > ?)",
                             (_hash(token), kind, now - SPENT_WORKS_FOR, now)).fetchone()
        key = self.key(f"k{row['key_n']}") if row else None
        return {"key": key, "scopes": row["scopes"].split(), "resource": row["resource"],
                "expires_at": row["expires_at"]} if key else None

    def use_refresh(self, token: str) -> None:
        """Spend a refresh token. Using it again never gives it longer."""
        with self._db() as db:
            db.execute("UPDATE oauth_tokens SET used_at=? WHERE hash=? AND kind='refresh' AND used_at IS NULL",
                       (time.time(), _hash(token)))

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


def _before_turn(a: served.Attached, where: served.Where, body: dict) -> dict:
    text, highlights = a.before_turn(where, body.get("prompt") or "")
    trace.get_current_span().set_attribute("tapestry.highlights", highlights)
    return {"text": text or None, "highlights": highlights}


def _heard(a: served.Attached, where: served.Where, body: dict) -> dict:
    text, highlights = a.heard(where, [str(w) for w in body.get("words") or []])
    trace.get_current_span().set_attribute("tapestry.highlights", highlights)
    return {"text": text or None, "highlights": highlights}


def _tool(a: served.Attached, where: served.Where, body: dict) -> dict:
    trace.get_current_span().set_attribute("tapestry.tool", body.get("name") or "")
    return {"text": a.tool(where, body.get("name") or "", body.get("arguments") or {})}


def _end(a: served.Attached, where: served.Where, body: dict) -> dict:
    a.end(where)
    return {"ended": where.session}


# What a session may ask of its mind, by the name each request gives it.
MOMENTS = {"session-start": lambda a, where, body: {"text": a.session_start(where)},
           "before-turn": _before_turn, "heard": _heard,
           "turns": lambda a, where, body: a.turns(where, list(body.get("turns") or [])),
           "end": _end, "tool": _tool}


@dataclass
class Served:
    """One mind as this server holds it, used by one request at a time: `mind` for what may write
    to it, and `reading`, opened when first needed, for what may not."""
    id: str
    name: str
    account_id: int
    mind: Mind
    state: State
    reading: Mind | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


class Server:
    def __init__(self, home: Path, *, encode: Callable | None = None, model_tag: str | None = None,
                 background: bool = True, drawer=None, master: MasterKey | None = None) -> None:
        self.home = home
        self.registry = Registry(home, master)
        self._using = self.registry.hold()
        try:
            self.registry.check()   # a server that can't open a mind it holds says so before anyone asks
        except Exception:
            self._using.close()
            raise
        self._encode, self._model_tag = encode, model_tag
        self._minds: dict[str, Served] = {}
        self._lock = threading.Lock()
        self.background = background
        self.drawer = drawer   # what draws facts for every mind here, chosen by whoever runs it; None draws nothing
        self._jobs: dict[str, threading.Thread] = {}   # the last started for each mind
        self._viewers: dict[str, viewer.Viewer] = {}

    def _encoder(self):
        if self._encode is None:
            from tapestry import embed
            self._encode, self._model_tag = embed.Encoder(), embed.MODEL_TAG
        return self._encode, self._model_tag

    def _open(self, row: dict) -> Mind:
        path = Path(row["path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        encode, tag = self._encoder()
        return Mind(path, encode=encode, model_tag=tag, data_key=self.registry.data_key(row["id"]))

    def _open_reading(self, s: Served) -> Mind:
        encode, tag = self._encoder()
        return Mind.reading(s.mind.path, encode=encode, model_tag=tag, data_key=self.registry.data_key(s.id))

    def served(self, row: dict) -> Served:
        with self._lock:
            if row["id"] not in self._minds:
                self._minds[row["id"]] = Served(row["id"], row["name"], row["account_id"], self._open(row),
                                                State(row["path"]))
            return self._minds[row["id"]]

    def close(self) -> None:
        with self._lock:
            for s in self._minds.values():
                s.mind.close()
                if s.reading:
                    s.reading.close()
            for v in self._viewers.values():
                v.mind.close()
            self._minds.clear()
            self._viewers.clear()
            self._using.close()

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
            reading = self._open_reading(s)
        def act(tool: str, args: dict) -> dict:
            with s.lock:
                s.mind.via = account["via"]
                try:
                    every = [t["name"] for t in s.mind.topics()]
                    return json.loads(tools.Session(s.mind, every, by="user").call(tool, args))
                finally:
                    s.mind.via = None
        def notices(m: Mind) -> list[str]:
            return [n for n in (jobs.behind_notice(s.state.behind.peek()),
                                jobs.waiting_notice(m, self.drawer is not None, CHOOSE)) if n]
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
                           "keys": [{k: key[k] for k in ("id", "name", "access", "created_at", "revoked_at")}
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
        return self.handle_key(key, what, body)

    def handle_key(self, key: dict, what: str, body: dict) -> tuple[int, dict]:
        """One request through a live key, to the one mind it reaches, as one span."""
        with tracer.start_as_current_span(what, attributes={
                "tapestry.mind": key["mind_id"], "tapestry.key": key["id"], "tapestry.access": key["access"]}) as span:
            code, out = self._answer(key, what, body)
            span.set_attribute("tapestry.status", code)
            return code, out

    def _answer(self, key: dict, what: str, body: dict) -> tuple[int, dict]:
        if what == "whoami":
            return 200, {k: key[k] for k in ("id", "mind_id", "mind", "name", "access")}
        if what not in MOMENTS:
            return 404, {"error": f"no such request: {what}"}
        if what in ("turns", "end") and not body.get("session"):
            raise ValueError("an episode belongs to a session, and this request names none")
        s = self.served({"id": key["mind_id"], "name": key["mind"], "account_id": key["account_id"],
                         "path": key["path"]})
        with s.lock:
            if key["access"] == "write":
                mind = s.mind
            else:
                mind = s.reading = s.reading or self._open_reading(s)
            mind.via = key["id"]
            attached = served.Attached(
                mind, s.state, name=f"{s.name!r} on a Tapestry server, through key {key['id']} ({key['name']})",
                draws=lambda: self.drawer is not None, choose=CHOOSE, read=sources.read_public,
                start_jobs=lambda when_quiet: self.start_jobs(s, when_quiet=when_quiet) if self.background else None)
            try:
                return 200, MOMENTS[what](attached, served.Where.named(body), body)
            except mind.db.OperationalError as e:
                if not mind.refused(e):
                    raise
                return 403, {"error": "this key reads only; nothing was recorded"}
            finally:
                mind.via = None

    # -- background work --------------------------------------------------------

    def start_jobs(self, s: Served, *, when_quiet: bool = False) -> None:
        """Background work on this mind, now or once the conversations in progress on it go quiet.
        Another mind's never holds it up. It draws with the server's drawer, and its span sits in
        the trace of the request that started it."""
        open_mind, choose = (lambda: self._open({"id": s.id, "path": s.mind.path})), (lambda: self.drawer)
        say = lambda out: logger.info("background work on %s: %s", s.id, out)
        def run():
            if when_quiet:
                jobs.when_quiet(s.mind.path, open_mind, choose, open_reading=lambda: self._open_reading(s), say=say)
            else:
                say(jobs.run(s.state, open_mind, choose))
        self._jobs[s.id] = threading.Thread(target=contextvars.copy_context().run, args=(run,),
                                            name=f"tapestry-jobs-{s.id}", daemon=True)
        self._jobs[s.id].start()
