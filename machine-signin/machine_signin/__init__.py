"""Signs a program on this machine in to a server with OAuth, and keeps it signed in.

    signin = SignIn(Path("~/.example/signin.json").expanduser())
    signin.connect("https://example.com", name="Example on my laptop", wait=900)
    signin.token()          an access token that works now, to send as a bearer
    signin.post(path, {})   one JSON request as whoever this machine is signed in as
    signin.who(path)        who that is, asked at an address where the server says
    signin.known            what is kept of that, and the server's address, without asking
    signin.disconnect()     withdraws the approval, and lets go of the sign-in

Everything a sign-in is made of is in the one file the caller names, readable by its owner alone,
so each file is a separate sign-in. Every process that uses the same file shares it.

Signing in is OAuth's authorization-code flow for a native app (RFC 8252). The program registers
itself as a client (RFC 7591), a person approves it on the server's page in a browser, and the
answer comes back to a loopback address, with PKCE (RFC 7636). A person whose browser is on another
machine pastes the address it ended at instead. Renewing never asks the person again.
"""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import secrets
import select
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, TextIO

__all__ = ["SignIn", "SignInError", "NotSignedIn", "Refused", "Unreachable"]

TIMEOUT = 20.0    # seconds for one request
EARLY = 30        # seconds before its end that an access token is renewed
LOOK_EVERY = 0.1  # seconds between looks at whether the browser has come back

OURS = ("url", "client_id", "token_endpoint", "resource", "access_token", "refresh_token", "expires_at")


class SignInError(Exception):
    """Something a sign-in couldn't do, in words for the person."""


class NotSignedIn(SignInError):
    """This machine has no sign-in, or the server no longer accepts it. A person has to approve it again."""


class Refused(SignInError):
    """The server answered, and said no."""

    def __init__(self, text: str, status: int) -> None:
        super().__init__(text)
        self.status = status


class Unreachable(SignInError):
    """The server couldn't be reached, or couldn't answer."""


class SignIn:
    """One machine's sign-in to one server, kept in `file`."""

    def __init__(self, file: Path) -> None:
        self.file = Path(file)

    @property
    def known(self) -> dict | None:
        """The server this machine is signed in to, as `url`, with what it last said to `who`. None
        when this machine isn't signed in. The server isn't asked."""
        held = self._held()
        return {"url": held["url"], **{k: v for k, v in held.items() if k not in OURS}} if held else None

    def connect(self, server: str, *, name: str, wait: float, scope: str | None = None, resource: str | None = None,
                software_id: str | None = None, browse: Callable[[str], object] = webbrowser.open,
                pasted: TextIO | None = None, say: Callable[[str], object] = print) -> None:
        """Ask the server to let this machine in as `name`, and keep what it gives once a person
        approves, within `wait` seconds. `browse` opens the approval page. `pasted` is where a person
        whose browser is on another machine pastes the address it ended at, such as `sys.stdin`."""
        server = server.rstrip("/")
        with self._alone("connecting", wait=False):
            about = _about(server)
            with _Loopback() as loopback:
                client = _post_json(about["registration_endpoint"], _given({
                    "redirect_uris": [loopback.address], "client_name": name, "software_id": software_id,
                    "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
                    "token_endpoint_auth_method": "none", "scope": scope}))
                verifier = secrets.token_urlsafe(48)
                challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
                ask = about["authorization_endpoint"] + "?" + urllib.parse.urlencode(_given({
                    "response_type": "code", "client_id": client["client_id"], "redirect_uri": loopback.address,
                    "scope": scope, "code_challenge": challenge, "code_challenge_method": "S256",
                    "state": loopback.state, "resource": resource}))
                say(f"Approve this machine in a browser. If no page opened, go to:\n  {ask}"
                    + ("\nIf that browser is on another machine, the page it ends at won't load. Paste that page's"
                       " address here." if pasted else ""))
                browse(ask)
                answer = loopback.wait(wait, pasted, say)
            if "code" not in answer:
                raise SignInError(f"it wasn't approved ({answer.get('error', 'no reason given')}); nothing was connected")
            got = _post_form(about["token_endpoint"], {
                "grant_type": "authorization_code", "code": answer["code"], "redirect_uri": loopback.address,
                "client_id": client["client_id"], "code_verifier": verifier, "resource": resource})
            if "refresh_token" not in got:
                raise SignInError("the server gave no refresh token, so it couldn't stay signed in; nothing was connected")
            with self._alone("lock"):
                self._keep({"url": server, "client_id": client["client_id"], "token_endpoint": about["token_endpoint"],
                            "resource": resource}, got)

    def token(self, *, refused: str | None = None, timeout: float = TIMEOUT) -> str:
        """An access token that works now, renewed when it has run out. Pass one the server just
        refused as `refused` to get another."""
        return self._working(refused, timeout)["access_token"]

    def post(self, path: str, body: dict, *, timeout: float = TIMEOUT) -> dict:
        """One request to the server as whoever this machine is signed in as, JSON both ways."""
        def send(held: dict) -> dict:
            return _post_json(held["url"] + path, body, token=held["access_token"], timeout=timeout)
        held = self._working(None, timeout)
        try:
            return send(held)
        except Refused as e:
            if e.status != 401:
                raise
        return send(self._working(held["access_token"], timeout))

    def who(self, path: str, *, timeout: float = TIMEOUT) -> dict:
        """Who this machine is signed in as, asked at `path`, an address of the server's that answers
        that. The answer is kept in `known`."""
        said = self.post(path, {}, timeout=timeout)
        with self._alone("lock"):
            if held := self._held():
                self._write({**{k: v for k, v in said.items() if k not in OURS},
                             **{k: held[k] for k in OURS}})
        return said

    def disconnect(self, *, timeout: float = TIMEOUT) -> None:
        """Withdraw the approval on the server, and let go of the sign-in. When the approval couldn't
        be withdrawn this machine still lets go, and then raises why."""
        with self._alone("lock"):
            try:
                # A server answers alike for a token it withdrew and one it doesn't know (RFC 7009), so
                # only a token that works shows that the approval was withdrawn.
                held = self._current(None, timeout)
                revoke = _about(held["url"], timeout).get("revocation_endpoint")
                if not revoke:
                    raise SignInError("the server has no way for a machine to withdraw its approval")
                # A client without a secret may send it empty (RFC 6749, 2.3.1), and the MCP SDK's
                # servers refuse a revocation that leaves it out.
                _post_form(revoke, {"token": held["refresh_token"], "token_type_hint": "refresh_token",
                                    "client_id": held["client_id"], "client_secret": ""}, timeout=timeout)
            finally:
                self.file.unlink(missing_ok=True)

    # -- the file ---------------------------------------------------------------------

    def _held(self) -> dict | None:
        try:
            held = json.loads(self.file.read_text())
            return held if all(k in held for k in OURS) else None
        except (OSError, ValueError, TypeError):
            return None

    def _write(self, held: dict) -> None:
        new = self.file.with_name(self.file.name + ".tmp")
        with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fh:
            json.dump(held, fh)
        new.replace(self.file)

    def _keep(self, held: dict, got: dict) -> dict:
        """Keep the tokens a server gave. One that gives no new refresh token means the old one to last."""
        held = {**held, "access_token": got["access_token"],
                "refresh_token": got.get("refresh_token") or held["refresh_token"],
                "expires_at": time.time() + int(got.get("expires_in", 3600))}
        self._write(held)
        return held

    def _working(self, refused: str | None, timeout: float) -> dict:
        with self._alone("lock"):
            return self._current(refused, timeout)

    def _current(self, refused: str | None, timeout: float) -> dict:
        """The sign-in with an access token that works, renewed if need be. Called with the lock held:
        a server replaces the refresh token as it is used, so one process renews and the others take
        what it got."""
        held = self._held()
        if held is None:
            raise NotSignedIn("this machine isn't signed in")
        if held["access_token"] != refused and held["expires_at"] > time.time() + EARLY:
            return held
        try:
            got = _post_form(held["token_endpoint"], {
                "grant_type": "refresh_token", "refresh_token": held["refresh_token"],
                "client_id": held["client_id"], "resource": held["resource"]}, timeout=timeout)
        except Refused as e:
            if e.status not in (400, 401):   # what a token endpoint answers a grant it doesn't accept (RFC 6749, 5.2)
                raise
            raise NotSignedIn(f"the server no longer accepts this machine's sign-in: it was withdrawn, or has "
                              f"lapsed ({e})") from e
        return self._keep(held, got)

    @contextmanager
    def _alone(self, what: str, *, wait: bool = True):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        with open(self.file.with_name(f"{self.file.name}.{what}"), "a") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            except BlockingIOError:
                raise SignInError("this machine is already waiting to be approved") from None
            yield


class _Loopback:
    """Where the browser comes back to on this machine, and how its answer is known to be to this request."""

    def __init__(self) -> None:
        self.state = secrets.token_urlsafe(16)
        self._answers: list[dict] = []
        take = self._take

        class Back(BaseHTTPRequestHandler):
            def do_GET(self):
                ours = take(self.path)
                page = (b"<!doctype html><title>Sign-in</title><p>" + (
                    b"This machine has its answer. You can close this tab." if ours else
                    b"This isn't the answer this machine is waiting for.") + b"</p>")
                self.send_response(200 if ours else 404)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)

            def log_message(self, *args):
                pass

        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Back)
        self.address = f"http://127.0.0.1:{self._http.server_address[1]}/callback"

    def __enter__(self) -> "_Loopback":
        threading.Thread(target=self._http.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc) -> None:
        self._http.shutdown()
        self._http.server_close()

    def _take(self, address: str) -> bool:
        """Take the answer from the address a browser ended at, if it is the answer to this request."""
        answer = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(address.strip()).query))
        ours = secrets.compare_digest(answer.get("state", "").encode(), self.state.encode())
        if ours:
            self._answers.append(answer)
        return ours

    def wait(self, seconds: float, pasted: TextIO | None, say: Callable[[str], object]) -> dict:
        """The answer, however it arrives first: at the loopback address, or pasted."""
        reading, ends = [pasted] if pasted else [], time.monotonic() + seconds
        while not self._answers:
            if time.monotonic() > ends:
                raise SignInError("nobody approved this machine in time; nothing was connected")
            for stream in select.select(reading, [], [], LOOK_EVERY)[0]:
                line = stream.readline()
                if not line:
                    reading.remove(stream)
                elif not self._take(line):
                    say("That isn't the address this sign-in ends at. Paste the whole address from the browser.")
        return self._answers[0]


# -- requests ---------------------------------------------------------------------------

def _about(server: str, timeout: float = TIMEOUT) -> dict:
    """What the server says of its own sign-in (RFC 8414)."""
    return _send(urllib.request.Request(f"{server}/.well-known/oauth-authorization-server"), timeout)


def _given(fields: dict) -> dict:
    """The fields that have a value: OAuth has an absent field, and no null."""
    return {k: v for k, v in fields.items() if v is not None}


def _post_form(address: str, fields: dict, *, timeout: float = TIMEOUT) -> dict:
    return _send(urllib.request.Request(address, data=urllib.parse.urlencode(_given(fields)).encode(), method="POST", headers={
        "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}), timeout)


def _post_json(address: str, body: dict, *, token: str | None = None, timeout: float = TIMEOUT) -> dict:
    headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})}
    return _send(urllib.request.Request(address, method="POST", headers=headers,
                                        data=json.dumps(body).encode()), timeout)


def _send(request: urllib.request.Request, timeout: float) -> dict:
    where = "{0.scheme}://{0.netloc}".format(urllib.parse.urlsplit(request.full_url))
    try:
        with urllib.request.urlopen(request, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            said = json.loads(e.read() or b"{}")
            why = said.get("error_description") or said.get("error") or e.reason
        except (ValueError, AttributeError):
            why = e.reason
        if e.code >= 500:
            raise Unreachable(f"the server at {where} couldn't answer ({e.code}: {why})") from e
        raise Refused(f"the server at {where} refused the request ({e.code}: {why})", e.code) from e
    except (OSError, ValueError) as e:
        raise Unreachable(f"the server at {where} couldn't be reached "
                          f"({type(e).__name__}: {getattr(e, 'reason', e)})") from e
