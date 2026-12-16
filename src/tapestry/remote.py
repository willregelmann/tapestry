"""Reaching a mind on a Tapestry server (PLAN.md stage 6).

A machine connected to a server keeps the server's address and what its key gave it, an access
token and a refresh token, in `remote.json` beside its own state, readable by its owner alone
(docs/primitives/KEY.md: the host holds a key, never the model). Everything the hooks and tools
would do to a mind on this machine is sent there instead, and the server does it with the same code.

Connecting is OAuth's authorization-code flow for a native app (RFC 8252): this machine registers
itself as a client, opens the server's approval page in the browser, and takes the code back on a
loopback address, with PKCE. An access token that has run out, or is refused, is renewed with the
refresh token, which the server replaces each time; renewing never asks the person again.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable

SCOPE = "tapestry"
SOFTWARE_ID = "tapestry"
WAIT = 15 * 60          # as long as the server keeps a request waiting for approval


class Unreachable(Exception):
    """The server couldn't be reached, or refused this machine's key. Nothing was done."""


KNOWN = ("mind_id", "access")   # what the server said this machine's key is, kept beside it


def config_file(home: Path) -> Path:
    return home / "remote.json"


def configured(home: Path) -> dict | None:
    """The server this machine reaches its mind on, or None when the mind is on this machine."""
    try:
        c = json.loads(config_file(home).read_text())
        if not c.get("refresh_token"):
            return None
        return {"url": c["url"].rstrip("/"), "home": str(home), **{k: c[k] for k in KNOWN if k in c}}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _write(home: Path, held: dict) -> None:
    f = config_file(home)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fh:
        json.dump(held, fh)
    tmp.replace(f)


def _lock(home: Path):
    import fcntl
    home.mkdir(parents=True, exist_ok=True)
    fh = open(home / "remote.json.lock", "a")
    fcntl.flock(fh, fcntl.LOCK_EX)
    return fh


def _post_form(url: str, form: dict, *, timeout: float = 20.0) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(form).encode(), method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded",
                                          "Accept": "application/json"})
    return _send(req, url, timeout)


def _send(req: urllib.request.Request, where: str, timeout: float) -> dict:
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            said = json.loads(e.read() or b"{}")
            why = said.get("error_description") or said.get("error") or e.reason
        except ValueError:
            why = e.reason
        raise Unreachable(f"the memory server refused the request ({e.code}: {why})") from e
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise Unreachable(f"the memory server at {where} couldn't be reached "
                          f"({type(e).__name__}: {getattr(e, 'reason', e)})") from e


def _access(home: Path, *, renew: bool = False, timeout: float = 20.0) -> str:
    """An access token that hasn't run out, renewed when it has (or when `renew` says the server
    refused it). Renewing is done by one process at a time, and a process that waited uses what
    the one before it got, since a spent refresh token soon stops working."""
    held = json.loads(config_file(home).read_text())
    if not renew and held.get("expires_at", 0) > time.time() + 30:
        return held["access_token"]
    stale = held["access_token"]
    lock = _lock(home)
    try:
        held = json.loads(config_file(home).read_text())
        if held["access_token"] != stale and held.get("expires_at", 0) > time.time() + 30:
            return held["access_token"]
        got = _post_form(held["token_endpoint"], {"grant_type": "refresh_token", "refresh_token": held["refresh_token"],
                                                   "client_id": held["client_id"], "resource": held["resource"]},
                         timeout=timeout)
        held.update(access_token=got["access_token"], refresh_token=got.get("refresh_token", held["refresh_token"]),
                    expires_at=time.time() + int(got.get("expires_in", 3600)))
        _write(home, held)
        return held["access_token"]
    finally:
        lock.close()


def connect(home: Path, url: str, name: str, *, browse: Callable[[str], object] = webbrowser.open,
            said: Callable[[str], object] = print, wait: float = WAIT) -> dict:
    """Ask the server for a key for this machine, named `name`, and keep what it gives once the
    person approves it in the browser. Returns what the server says the key is."""
    import fcntl
    url = url.rstrip("/")
    home.mkdir(parents=True, exist_ok=True)
    waiting = open(home / "connecting.lock", "a")
    try:
        fcntl.flock(waiting, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        waiting.close()
        raise Unreachable("this machine is already waiting for its key to be approved") from None
    try:
        return _connect(home, url, name, browse, said, wait)
    finally:
        waiting.close()


def _connect(home: Path, url: str, name: str, browse: Callable[[str], object], said: Callable[[str], object],
             wait: float) -> dict:
    meta = _send(urllib.request.Request(f"{url}/.well-known/oauth-authorization-server"), url, 20.0)
    got: dict = {}
    arrived = threading.Event()

    class Back(BaseHTTPRequestHandler):
        def do_GET(self):
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
            if urllib.parse.urlsplit(self.path).path != "/callback" or arrived.is_set():
                self.send_response(404)
                self.end_headers()
                return
            got.update(q)
            arrived.set()
            page = (b"<!doctype html><title>Tapestry</title><p>This machine has its answer. You can close this tab.</p>")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, *args):
            pass

    loopback = HTTPServer(("127.0.0.1", 0), Back)
    threading.Thread(target=loopback.serve_forever, daemon=True).start()
    try:
        redirect = f"http://127.0.0.1:{loopback.server_address[1]}/callback"
        req = urllib.request.Request(meta["registration_endpoint"], method="POST", headers={
            "Content-Type": "application/json"}, data=json.dumps({
                "redirect_uris": [redirect], "client_name": name, "software_id": SOFTWARE_ID,
                "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
                "token_endpoint_auth_method": "none", "scope": SCOPE}).encode())
        client = _send(req, url, 20.0)
        verifier, state = secrets.token_urlsafe(48), secrets.token_urlsafe(16)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        resource = f"{url}/mcp"
        ask = meta["authorization_endpoint"] + "?" + urllib.parse.urlencode({
            "response_type": "code", "client_id": client["client_id"], "redirect_uri": redirect, "scope": SCOPE,
            "code_challenge": challenge, "code_challenge_method": "S256", "state": state, "resource": resource})
        said(f"Approve this machine in your browser. If no page opened, go to:\n  {ask}")
        browse(ask)
        if not arrived.wait(wait):
            raise Unreachable("nobody approved this machine in time; nothing was connected")
    finally:
        loopback.shutdown()
        loopback.server_close()
    if got.get("state") != state:
        raise Unreachable("the answer that came back wasn't for this request; nothing was connected")
    if "code" not in got:
        raise Unreachable(f"the key wasn't approved ({got.get('error', 'no answer')}); nothing was connected")
    tokens = _post_form(meta["token_endpoint"], {
        "grant_type": "authorization_code", "code": got["code"], "redirect_uri": redirect,
        "client_id": client["client_id"], "code_verifier": verifier, "resource": resource})
    lock = _lock(home)
    try:
        _write(home, {"url": url, "client_id": client["client_id"], "token_endpoint": meta["token_endpoint"],
                      "resource": resource, "access_token": tokens["access_token"],
                      "refresh_token": tokens["refresh_token"],
                      "expires_at": time.time() + int(tokens.get("expires_in", 3600))})
    finally:
        lock.close()
    return _learn({"url": url, "home": str(home)})


def _learn(server: dict) -> dict:
    """Ask the server what this machine's key is, and keep what it says beside the key, so it is
    still known when the server can't be reached."""
    who = call(server, "whoami", {})
    home = Path(server["home"])
    lock = _lock(home)
    try:
        held = json.loads(config_file(home).read_text())
        _write(home, {**held, **{k: who[k] for k in KNOWN if k in who}})
    finally:
        lock.close()
    return who


def disconnect(home: Path) -> bool:
    try:
        config_file(home).unlink()
        return True
    except FileNotFoundError:
        return False


def call(server: dict, what: str, body: dict, *, timeout: float = 20.0) -> dict:
    """POST one request. Raises Unreachable when it couldn't be made or was refused."""
    if "home" not in server:
        raise Unreachable(server.get("why") or "this machine has no key to the memory server")
    home = Path(server["home"])
    try:
        token = _access(home, timeout=timeout)
    except (OSError, ValueError, KeyError) as e:
        raise Unreachable(f"this machine's key couldn't be read ({type(e).__name__}: {e})") from e
    def send(token: str) -> dict:
        return _send(urllib.request.Request(
            f"{server['url']}/v1/{what}", data=json.dumps(body).encode(), method="POST",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"}), server["url"], timeout)
    try:
        return send(token)
    except Unreachable as e:
        if not (isinstance(e.__cause__, urllib.error.HTTPError) and e.__cause__.code == 401):
            raise
    try:
        token = _access(home, renew=True, timeout=timeout)
    except Unreachable as e:
        raise Unreachable(f"the memory server refused this machine's key: it was revoked, or the person"
                          f" never approved it ({e})") from e
    return send(token)


# -- turns this machine holds until the server can be reached --------------------------------

BATCH = 200


class Outbox:
    """Turns, and ends of sessions, that this machine holds until it reaches the mind they belong to
    (docs/primitives/MIND.md: a mind is behind only while a machine holds turns it couldn't add).

    Kept in a file of one JSON line each, so they outlive the process and a restart. Each line says
    which mind it is for, so one held for a mind is never sent to another this machine is connected to
    later. Adding is an append under a short lock, so it never waits on the network; one sender at a
    time, in any process, sends them in order and drops each once the server has it. A turn sent twice
    is added once, since the server keys turns.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._why = path.with_name(path.name + ".why")   # why the last send stopped, for every process to say

    def _flock(self, suffix: str, *, wait: bool = True):
        import fcntl
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path.with_name(self.path.name + suffix), "a")
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            fh.close()
            return None
        return fh

    def add(self, item: dict, server: dict) -> None:
        to = {k: server[k] for k in ("url", "mind_id") if k in server}
        lock = self._flock(".lock")
        try:
            # What was said is private, so only the owner of this machine's account can read it.
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a") as fh:
                fh.write(json.dumps({**item, "to": to}) + "\n")
        finally:
            lock.close()

    def _lines(self, server: dict | None) -> list[str]:
        """The lines held for this server's mind, oldest first, or every line. A line matches on
        what was known when it was held: before a key is approved, only the server's address is."""
        try:
            lines = [line for line in self.path.read_text().splitlines() if line.strip()]
        except FileNotFoundError:
            return []
        return [line for line in lines if server is None or all(
            server.get(k, v) == v for k, v in (json.loads(line).get("to") or {}).items())]

    def pending(self, server: dict | None = None) -> list[dict]:
        return [json.loads(line) for line in self._lines(server)]

    def waiting(self, server: dict | None = None) -> int:
        """How many turns are waiting."""
        return sum(len(i.get("turns") or []) for i in self.pending(server))

    def behind(self, server: dict) -> tuple[int, str | None]:
        """How many turns a send couldn't deliver, and why. Turns merely on their way aren't behind."""
        try:
            return self.waiting(server), self._why.read_text()
        except FileNotFoundError:
            return 0, None

    def _drop(self, sent: list[str]) -> None:
        gone = set(sent)
        tmp = self.path.with_name(self.path.name + ".tmp")
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fh:
            fh.write("".join(line + "\n" for line in self._lines(None) if line not in gone))
        tmp.replace(self.path)

    def send(self, server: dict, *, timeout: float = 60.0) -> None:
        """Send what is held for this server's mind, in order, until it has it all or can't be
        reached. Returns at once when another sender is at it, which sends what was just added too."""
        sender = self._flock(".send", wait=False)
        if sender is None:
            return
        try:
            while True:
                lock = self._flock(".lock")
                try:
                    if not (lines := self._lines(server)):
                        self._why.unlink(missing_ok=True)
                        sender.close()   # while nothing can be added, so nothing added is left for nobody
                        return
                finally:
                    lock.close()
                try:
                    if "access" not in server:
                        server = {**server, **_learn(server)}
                        continue
                    sent = lines if server["access"] == "read" else self._deliver(server, lines, timeout)
                except Exception as e:
                    self._why.write_text(str(e) if isinstance(e, Unreachable) else f"{type(e).__name__}: {e}")
                    raise
                lock = self._flock(".lock")
                try:
                    self._drop(sent)
                finally:
                    lock.close()
        except Unreachable:
            pass
        finally:
            sender.close()

    @staticmethod
    def _deliver(server: dict, lines: list[str], timeout: float) -> list[str]:
        """Send the first of these, with the turns of the same session that follow it, up to a batch.
        Returns the lines the server now has."""
        first, *rest = [json.loads(line) for line in lines]
        where = {k: v for k, v in first.items() if k not in ("to", "turns", "end")}
        if first.get("end"):
            call(server, "end", where, timeout=timeout)
            return lines[:1]
        turns, n = list(first["turns"]), 1
        for item in rest:
            if item.get("end") or item["session"] != first["session"] or len(turns) + len(item["turns"]) > BATCH:
                break
            turns, n = turns + item["turns"], n + 1
        call(server, "turns", {**where, "turns": turns}, timeout=timeout)
        return lines[:n]


def behind_notice(waiting: int, why: str | None) -> str:
    if not waiting:
        return ""
    return (f"[MEMORY IS BEHIND: {waiting} {'turn' if waiting == 1 else 'turns'} from this machine haven't reached "
            f"the memory server yet{f' ({why})' if why else ''}. They are kept here and added as soon as it can be "
            "reached; until then, recall doesn't know what was said in them.]")
