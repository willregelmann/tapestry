"""The owner signs in to the viewer on a server with their GitHub account
(docs/primitives/ACCOUNT.md: a person signs in with an identity they already have somewhere else).

/signin sends the browser to GitHub with a random state, which also goes in a short-lived cookie.
GitHub sends it back to /signin/github with a code and that state; the code says which GitHub
account signed in, and only the account the server was set up for is let in. Signing in starts a
session: a random token in a cookie, kept on the server only as a hash (`Registry.add_session`), so
it lasts across restarts and ends when the owner signs out.
"""

from __future__ import annotations

import json
import secrets
import urllib.error
import urllib.request
from dataclasses import dataclass
from http.cookies import SimpleCookie
from typing import Protocol
from urllib.parse import urlencode, urlsplit

SESSION_COOKIE = "__Host-tapestry-session"
STATE_COOKIE = "__Host-tapestry-state"
SESSION_LIFETIME = 30 * 86400
STATE_LIFETIME = 10 * 60


class Refused(Exception):
    """A sign-in that didn't let anyone in, and why, in words the person can act on."""


class GitHub(Protocol):
    def authorize_url(self, state: str, redirect_uri: str) -> str: ...

    def user(self, code: str, redirect_uri: str) -> int:
        """The id of the GitHub account the code was issued for. Raises Refused when GitHub won't say."""


class GitHubApp:
    """A GitHub OAuth App. It asks for no scopes: the token is used once, to read who signed in."""

    def __init__(self, client_id: str, client_secret: str) -> None:
        self.client_id, self.client_secret = client_id, client_secret

    def authorize_url(self, state: str, redirect_uri: str) -> str:
        query = urlencode({"client_id": self.client_id, "redirect_uri": redirect_uri, "state": state, "scope": ""})
        return f"https://github.com/login/oauth/authorize?{query}"

    def user(self, code: str, redirect_uri: str) -> int:
        form = urlencode({"client_id": self.client_id, "client_secret": self.client_secret,
                          "code": code, "redirect_uri": redirect_uri}).encode()
        token = _json(urllib.request.Request("https://github.com/login/oauth/access_token", data=form,
                                             headers={"Accept": "application/json"})).get("access_token")
        if not token:
            raise Refused("GitHub didn't accept the sign-in. Sign in again.")
        who = _json(urllib.request.Request("https://api.github.com/user", headers={
            "Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}"}))
        if not isinstance(who.get("id"), int):
            raise Refused("GitHub didn't say who signed in. Sign in again.")
        return who["id"]


def _json(req: urllib.request.Request) -> dict:
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())
    except (urllib.error.URLError, ValueError) as e:
        raise Refused(f"GitHub couldn't be reached ({e}). Sign in again.") from e


def cookie(name: str, value: str, max_age: int) -> str:
    """A Set-Cookie value only this site's pages send, never to scripts, and only over HTTPS.
    SameSite=Lax keeps another site's form from sending it with a change."""
    return f"{name}={value}; Path=/; Max-Age={max_age}; Secure; HttpOnly; SameSite=Lax"


def cookies(header: str | None) -> dict[str, str]:
    jar = SimpleCookie()
    try:
        jar.load(header or "")
    except Exception:
        return {}
    return {k: m.value for k, m in jar.items()}


@dataclass
class SignIn:
    github: GitHub
    owner_github_id: int
    base_url: str

    @property
    def redirect_uri(self) -> str:
        return self.base_url.rstrip("/") + "/signin/github"

    def same_site(self, origin: str | None) -> bool:
        """Whether a request's Origin, when it has one, is this server's own pages."""
        if not origin:
            return True
        ours = urlsplit(self.base_url)
        return origin.rstrip("/") == f"{ours.scheme}://{ours.netloc}"

    def start(self) -> tuple[str, str]:
        """Where to send the browser, and the state cookie that has to come back with it."""
        state = secrets.token_urlsafe(24)
        return self.github.authorize_url(state, self.redirect_uri), cookie(STATE_COOKIE, state, STATE_LIFETIME)

    def finish(self, code: str, state: str, expected: str | None) -> dict:
        """The owner who signed in. Raises Refused for any sign-in that isn't the owner's own."""
        if not code or not state or not expected or not secrets.compare_digest(state, expected):
            raise Refused("This sign-in didn't start here, or took too long. Sign in again.")
        who = self.github.user(code, self.redirect_uri)
        if who != self.owner_github_id:
            raise Refused("That GitHub account doesn't own the minds on this server.")
        return {"id": f"github:{who}"}
