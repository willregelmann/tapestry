"""Sign-in: a person signs in with GitHub, and approves an agent that asked for a key to one of their
minds (docs/interfaces/SIGN_IN.md, docs/primitives/ACCOUNT.md, docs/primitives/KEY.md).

The server is the OAuth authorization server its clients use: the SDK serves the OAuth endpoints
(`/authorize`, `/token`, `/register`, `/revoke` and the metadata), and `Approvals` is the provider
behind them. A client's authorization request waits as a request here and sends the person to
`/approve`. They sign in with GitHub if they aren't already, which starts a session in the viewer
too, say which mind it reaches, what the key may do and where the client runs if it didn't say, and
approve or decline. Approving makes the key, and the client gets a code for its tokens. Codes and
tokens are kept only as hashes.
"""

from __future__ import annotations

import base64
import html
import json
import logging
import secrets
import time
import urllib.error
import urllib.request
from http.cookies import SimpleCookie
from typing import Callable, Container, Protocol
from urllib.parse import urlencode, urlsplit

import anyio.to_thread
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from tapestry import episode
from tapestry.server import Registry

logger = logging.getLogger("tapestry.server")

SCOPE = "tapestry"
SOFTWARE_ID = "tapestry"           # what Tapestry's own adapters register as: they send conversations
SESSION_COOKIE = "__Host-tapestry-session"
STATE_COOKIE = "__Host-tapestry-state"
SESSION_LIFETIME = 30 * 86400
STATE_LIFETIME = 10 * 60
REQUEST_LIFETIME = 15 * 60
CODE_LIFETIME = 5 * 60
ACCESS_LIFETIME = 60 * 60
LONGEST_RUNS_ON = 60


class Refused(Exception):
    """A sign-in that didn't let anyone in, and why, in words the person can act on."""


class GitHub(Protocol):
    def authorize_url(self, state: str, redirect_uri: str) -> str: ...

    def user(self, code: str, redirect_uri: str) -> tuple[int, str]:
        """The id and login of the GitHub account the code was issued for. Raises Refused when
        GitHub won't say."""


class GitHubApp:
    """A GitHub OAuth App. It asks for no scopes: the token is used once, to read who signed in."""

    def __init__(self, client_id: str, client_secret: str) -> None:
        self.client_id, self.client_secret = client_id, client_secret

    def authorize_url(self, state: str, redirect_uri: str) -> str:
        query = urlencode({"client_id": self.client_id, "redirect_uri": redirect_uri, "state": state, "scope": ""})
        return f"https://github.com/login/oauth/authorize?{query}"

    def user(self, code: str, redirect_uri: str) -> tuple[int, str]:
        form = urlencode({"client_id": self.client_id, "client_secret": self.client_secret,
                          "code": code, "redirect_uri": redirect_uri}).encode()
        token = _json(urllib.request.Request("https://github.com/login/oauth/access_token", data=form,
                                             headers={"Accept": "application/json"})).get("access_token")
        if not token:
            raise Refused("GitHub didn't accept the sign-in. Sign in again.")
        who = _json(urllib.request.Request("https://api.github.com/user", headers={
            "Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}"}))
        if not isinstance(who.get("id"), int) or not who.get("login"):
            raise Refused("GitHub didn't say who signed in. Sign in again.")
        return who["id"], who["login"]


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


# -- the OAuth authorization server ------------------------------------------------------

class Approvals:
    """The provider behind the SDK's OAuth endpoints (its OAuthAuthorizationServerProvider). A token
    names the key it was given for as its subject, and lives only as long as that key."""

    def __init__(self, registry: Registry, base_url: str, resource: str) -> None:
        self.registry, self.base_url, self.resource = registry, base_url, resource

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        info = self.registry.client(client_id)
        return OAuthClientInformationFull.model_validate_json(info) if info else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        self.registry.add_client(client_info.client_id, client_info.model_dump_json())

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        request = self.registry.add_request(client.client_id, params.model_dump_json(), REQUEST_LIFETIME)
        return f"{self.base_url}/approve?{urlencode({'request': request})}"

    async def load_authorization_code(self, client: OAuthClientInformationFull,
                                      authorization_code: str) -> AuthorizationCode | None:
        found = self.registry.code(authorization_code)
        if found is None or found[0]["client_id"] != client.client_id:
            return None
        key, raw, ends = found
        params = AuthorizationParams.model_validate_json(raw)
        return AuthorizationCode(
            code=authorization_code, scopes=params.scopes or [SCOPE], expires_at=ends, client_id=client.client_id,
            code_challenge=params.code_challenge, redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource or self.resource, subject=key["id"])

    async def exchange_authorization_code(self, client: OAuthClientInformationFull,
                                          authorization_code: AuthorizationCode) -> OAuthToken:
        key = self.registry.key(authorization_code.subject or "")
        if key is None or not self.registry.use_code(authorization_code.code):
            raise TokenError("invalid_grant", "that code has already been used")
        return self._issue(key, authorization_code.scopes, authorization_code.resource)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        found = self.registry.token(refresh_token, "refresh")
        if found is None or found["key"]["client_id"] != client.client_id:
            return None
        return RefreshToken(token=refresh_token, client_id=client.client_id, scopes=found["scopes"],
                            expires_at=None, resource=found["resource"], subject=found["key"]["id"])

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken,
                                     scopes: list[str]) -> OAuthToken:
        key = self.registry.key(refresh_token.subject or "")
        if key is None:
            raise TokenError("invalid_grant", "that key has been revoked")
        self.registry.use_refresh(refresh_token.token)
        return self._issue(key, scopes or refresh_token.scopes, refresh_token.resource)

    async def load_access_token(self, token: str) -> AccessToken | None:
        found = self.registry.token(token, "access")
        if found is None:
            return None
        return AccessToken(token=token, client_id=found["key"]["client_id"], scopes=found["scopes"],
                           expires_at=int(found["expires_at"]), resource=found["resource"],
                           subject=found["key"]["id"])

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        """A client giving up its token gives up its key, so the person's list of keys stays true."""
        if (key := self.registry.key(token.subject or "")) is not None:
            self.registry.revoke(key["id"])

    def _issue(self, key: dict, scopes: list[str], resource: str | None) -> OAuthToken:
        access, refresh = self.registry.issue(key, scopes, resource or self.resource, ACCESS_LIFETIME)
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=ACCESS_LIFETIME,
                          scope=" ".join(scopes), refresh_token=refresh)


# -- the pages a person sees ---------------------------------------------------------------

class Pages:
    """Sign in with GitHub, which starts a session in the viewer, and approve a client's request."""

    def __init__(self, registry: Registry, github: GitHub, allowed: Container[int], base_url: str,
                 draws: Callable[[], bool]) -> None:
        self.registry, self.github, self.base_url = registry, github, base_url.rstrip("/")
        self.allowed = allowed   # the ids of the GitHub accounts that may sign in
        self.draws = draws   # whether the server draws facts from conversations, as it stands now

    @property
    def _callback(self) -> str:
        return f"{self.base_url}/signin/github"

    def same_site(self, origin: str | None) -> bool:
        """Whether a request's Origin, when it has one, is this server's own pages."""
        if not origin:
            return True
        ours = urlsplit(self.base_url)
        return origin.rstrip("/") == f"{ours.scheme}://{ours.netloc}"

    def account(self, request: Request) -> dict | None:
        token = cookies(request.headers.get("cookie")).get(SESSION_COOKIE)
        return self.registry.session_for(token) if token else None

    async def start(self, request: Request) -> Response:
        """Send the browser to GitHub. Where it returns to afterwards rides in the state cookie,
        and only ever names a page here."""
        after = request.query_params.get("next") or "/"
        if not after.startswith("/") or after.startswith("//"):
            after = "/"
        state = secrets.token_urlsafe(24)
        carried = state + "." + base64.urlsafe_b64encode(after.encode()).decode().rstrip("=")
        response = RedirectResponse(self.github.authorize_url(state, self._callback), status_code=302)
        response.headers.append("set-cookie", cookie(STATE_COOKIE, carried, STATE_LIFETIME))
        return response

    async def github_returned(self, request: Request) -> Response:
        carried = cookies(request.headers.get("cookie")).get(STATE_COOKIE) or ""
        expected, _, after = carried.partition(".")
        code, state = request.query_params.get("code", ""), request.query_params.get("state", "")
        try:
            if not code or not state or not expected or not secrets.compare_digest(state, expected):
                raise Refused("This sign-in didn't start here, or took too long. Sign in again.")
            github_id, login = await anyio.to_thread.run_sync(self.github.user, code, self._callback)
            if github_id not in self.allowed:
                raise Refused(f"The GitHub account {login} isn't one this server lets in. Ask whoever runs it.")
        except Refused as e:
            response = _failed(str(e), status=403, again="/signin")
            response.headers.append("set-cookie", cookie(STATE_COOKIE, "", 0))
            return response
        session = self.registry.add_session(self.registry.open_account(github_id, login), SESSION_LIFETIME)
        where = base64.urlsafe_b64decode(after + "=" * (-len(after) % 4)).decode() if after else "/"
        response = RedirectResponse(where if where.startswith("/") and not where.startswith("//") else "/",
                                    status_code=302)
        response.headers.append("set-cookie", cookie(STATE_COOKIE, "", 0))
        response.headers.append("set-cookie", cookie(SESSION_COOKIE, session, SESSION_LIFETIME))
        return response

    async def sign_out(self, request: Request) -> Response:
        if not self.same_site(request.headers.get("origin")):
            return JSONResponse({"error": "only this server's own pages can sign out"}, status_code=403)
        if token := cookies(request.headers.get("cookie")).get(SESSION_COOKIE):
            self.registry.end_session(token)
        response = JSONResponse({"signed_out": True})
        response.headers.append("set-cookie", cookie(SESSION_COOKIE, "", 0))
        return response

    async def approval(self, request: Request) -> Response:
        pending = request.query_params.get("request", "")
        account = self.account(request)
        if account is None:
            return RedirectResponse(f"/signin?{urlencode({'next': f'/approve?request={pending}'})}", status_code=302)
        found = self.registry.request(pending)
        if found is None:
            return _failed("That request has lapsed. Start again from the agent's machine.")
        return self._page(pending, OAuthClientInformationFull.model_validate_json(self.registry.client(found[0])),
                          account)

    async def decide(self, request: Request) -> Response:
        if not self.same_site(request.headers.get("origin")):
            return _failed("Only this server's own page can approve a key.", status=403)
        account = self.account(request)
        if account is None:
            return _failed("Sign in first.", status=401, again="/signin")
        form = await request.form()
        pending = str(form.get("request", ""))
        found = self.registry.request(pending)
        if found is None:
            return _failed("That request has lapsed. Start again from the agent's machine.")
        client = OAuthClientInformationFull.model_validate_json(self.registry.client(found[0]))
        if form.get("decision") != "approve":
            raw = self.registry.decline(pending)
            params = AuthorizationParams.model_validate_json(raw) if raw else None
            return RedirectResponse(construct_redirect_uri(str(params.redirect_uri), error="access_denied",
                                                           state=params.state), status_code=302) \
                if params else _failed("Nothing was approved.")
        choice = str(form.get("mind", ""))
        name = _client_name(client)
        if not _names_its_machine(client):
            where = str(form.get("runs_on", "")).strip()[:LONGEST_RUNS_ON]
            if not where:
                return self._page(pending, client, account, error="say where it is running")
            name = f"{name} on {where}"
        code = secrets.token_urlsafe(32)
        try:
            _, raw = self.registry.approve(
                pending, account, name=name, code=code, code_lifetime=CODE_LIFETIME,
                mind=None if choice == "new" else choice,
                new_mind=str(form.get("new_name", "")).strip() if choice == "new" else None,
                read_only=form.get("access") == "read")
        except LookupError as e:
            return _failed(str(e.args[0]))
        except ValueError as e:
            return self._page(pending, client, account, error=str(e.args[0]))
        params = AuthorizationParams.model_validate_json(raw)
        return RedirectResponse(construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state),
                                status_code=302)

    def _page(self, pending: str, client: OAuthClientInformationFull, account: dict, error: str = "") -> Response:
        name = html.escape(_client_name(client))
        minds = self.registry.minds(account["id"])
        choose = "".join(
            f'<label class="choice"><input type="radio" name="mind" value="{html.escape(m["name"])}" required> '
            f'<b>{html.escape(m["name"])}</b></label>' for m in minds)
        choose += ('<label class="choice"><input type="radio" name="mind" value="new" required> A new mind named '
                   '<input name="new_name" placeholder="ash" pattern="[a-z0-9][a-z0-9._\\-]{0,63}" '
                   'aria-label="New mind name"></label>')
        where = "" if _names_its_machine(client) else (
            f'<p><label>Where is this running? <input name="runs_on" maxlength="{LONGEST_RUNS_ON}" required '
            'placeholder="work laptop"></label><br>It tells this key apart from others with the same name.</p>')
        days = int(episode.KEEP // 86400)
        kept, at_rest = self._kept(minds)
        if client.software_id == SOFTWARE_ID:
            sends = ("conversations", f"""<p>From that machine, this server receives what you, the agent and others say in
each conversation, and what the agent writes to its own memory files. Of a tool's output, only the words it marks
as said by someone are sent. Conversations are kept here for {days} days so lasting facts can be drawn from them, then let go.</p>""")
        else:
            sends = ("tools", """<p>It gets Tapestry's tools. What it notes through them is remembered. Its
conversations aren't sent here, so nothing from them is remembered on its own.</p>""")
        drawn = ("Each conversation, once it goes quiet or ends, is sent to Claude (Sonnet) through the Claude API, with the "
                 "memories nearest it, to draw the lasting facts it taught." if self.draws() else
                 "Nothing is drawn from conversations here: this server has no model to draw them with.")
        body = f"""
<h1>Approve {name}</h1>
<p>Signed in as <b>{html.escape(account["login"])}</b>. {name} asks for a key to one of your minds.</p>
<div class="sends" data-sends="{sends[0]}">{sends[1]}
<p data-encrypted="{kept}">{at_rest}</p>
<p data-drawn="{"claude" if self.draws() else "none"}">{drawn}</p></div>
{f'<p class="error">{html.escape(error)}</p>' if error else ''}
<form method="post" action="/approve">
  <input type="hidden" name="request" value="{html.escape(pending)}">
  <fieldset><legend>Which mind it reaches</legend>{choose}</fieldset>
  {where}
  <fieldset><legend>What the key may do</legend>
    <label class="choice"><input type="radio" name="access" value="write" checked> Read and write</label>
    <label class="choice"><input type="radio" name="access" value="read"> Read only: nothing it says is remembered</label>
  </fieldset>
  <p class="quiet">The key goes to the program on that machine, and never appears on this page.</p>
  <button name="decision" value="approve">Approve</button>
  <button name="decision" value="decline" class="quiet" formnovalidate>Decline</button>
</form>"""
        return HTMLResponse(_page("Approve a key", body))

    def _kept(self, minds: list[dict]) -> tuple[str, str]:
        """How this server keeps the minds the page offers, as it stands now: all encrypted, some, or none."""
        if self.registry.master is None:
            return "none", "Minds on this server aren't encrypted, and whoever runs it can read them."
        plain = [f"<b>{html.escape(m['name'])}</b>" for m in minds if not m["encrypted"]]
        yet = f", except {', '.join(plain)}, which {'isn' if len(plain) == 1 else 'aren'}'t encrypted yet" if plain else ""
        return "some" if plain else "all", (
            f"Minds on this server are kept encrypted on its disk{yet}. That protects a copy of a mind's "
            "file, not the mind from this server: it opens the file to use it, so whoever runs it can still read it.")


def _names_its_machine(client: OAuthClientInformationFull) -> bool:
    """Tapestry's own adapters register a name that says where they run. Any other host gives only its own."""
    return client.software_id == SOFTWARE_ID


def _client_name(client: OAuthClientInformationFull) -> str:
    return (client.client_name or "An MCP client").strip()[:120]


def _failed(reason: str, *, status: int = 400, again: str = "") -> Response:
    logger.info("sign-in not completed: %s", reason)
    link = f'<p><a href="{again}">Sign in with GitHub</a></p>' if again else ""
    body = f"<h1>That didn't go through</h1><p>{html.escape(reason)}</p><p>Nothing was given to any agent.</p>{link}"
    return HTMLResponse(_page("Sign-in", body), status_code=status)


def _page(title: str, body: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · Tapestry</title>
<style>
:root{{color-scheme:light dark;--ink:light-dark(#1b1a17,#e9e6df);--bg:light-dark(#fbfaf7,#141311);--accent:light-dark(#7a3e1d,#e0a07a);--bad:light-dark(#b3261e,#ff8a80);--rule:light-dark(#dcd8cf,#34312c)}}
body{{margin:0;background:var(--bg);color:var(--ink);font:17px/1.6 Georgia,serif}}
main{{max-width:36em;margin:0 auto;padding:48px 20px}}
h1{{font-size:32px;line-height:1.15;margin:0 0 16px}}
fieldset{{border:1px solid var(--rule);border-radius:8px;padding:12px 16px;margin:20px 0}}
.choice{{display:block;padding:8px 0}}
input[name=new_name],input[name=runs_on]{{font:inherit;font-size:16px;padding:4px 8px;width:10em}}
button{{font:inherit;padding:10px 20px;border-radius:6px;border:1px solid var(--accent);background:var(--accent);color:var(--bg);min-height:44px}}
button.quiet{{background:none;color:var(--accent);margin-left:8px}}
p.quiet{{font-size:15px;opacity:.8}}
.error{{color:var(--bad)}}
</style></head><body><main>{body}</main></body></html>"""
