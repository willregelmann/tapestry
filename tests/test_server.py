"""The server and a machine connected to it (PLAN.md stage 6; docs/primitives/KEY.md, HOOKS.md)."""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from machine_signin import SignIn

from tapestry import app, cli, embed, episode, mcp_server, remote, server, signin
from tapestry.hosts import claude_code as cc
from tapestry.mind import Mind
from tests.test_mind import toy_encode


OWNER = 4417
LET_IN = {OWNER, 7}   # the GitHub accounts the server lets in


class FakeGitHub:
    """GitHub, at the edge of the process: a code is the id of the GitHub account it was issued for."""

    def authorize_url(self, state, redirect_uri):
        return f"https://github.example/authorize?state={state}"

    def user(self, code, redirect_uri):
        return int(code), f"user{code}"


@pytest.fixture
def srv(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_SERVER", raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_JUDGE", "")
    # What a hook leaves to a process of its own happens at once, in this one.
    monkeypatch.setattr(cc, "_detached", lambda *argv: cli.main(list(argv)))
    home = tmp_path / "server"
    reg = server.Registry(home)
    owner = reg.open_account(OWNER, "will")
    reg.add_mind(owner["id"], "will")
    reg.add_mind(owner["id"], "ash")
    served_ = server.Server(home, encode=toy_encode, model_tag="toy", background=False)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    web = app.listen(app.create_app(served_, url, FakeGitHub(), LET_IN), "127.0.0.1", port)
    t = threading.Thread(target=web.run, daemon=True)
    t.start()
    while not web.started:
        time.sleep(0.01)
    yield {"url": url, "reg": reg, "app": served_, "home": home, "owner": owner}
    web.should_exit = True
    t.join(10)
    served_.close()


def mind_of(srv, name, account=None):
    return srv["reg"].mind((account or srv["owner"])["id"], name)


def served(srv, name):
    return srv["app"].served(mind_of(srv, name))


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "atlas"
    (r / ".git").mkdir(parents=True)
    return r


def http(srv, method, path, headers=None, body=None):
    """One request, without following redirects. Returns (status, headers, body)."""
    import http.client
    where = urllib.parse.urlsplit(path if path.startswith("http") else srv["url"] + path)
    c = http.client.HTTPConnection(where.netloc, timeout=10)
    c.request(method, where.path + (f"?{where.query}" if where.query else ""), body=body, headers=headers or {})
    r = c.getresponse()
    return r.status, r.headers, r.read()


def set_cookies(headers):
    return {k: v for h in headers.get_all("Set-Cookie") or [] for k, v in signin.cookies(h).items()}


def sign_in(srv, github_id=OWNER):
    """Sign in through GitHub as the page does. Returns (status, the session cookie or None)."""
    _, h, _ = http(srv, "GET", "/signin")
    state = urllib.parse.parse_qs(urllib.parse.urlsplit(h["Location"]).query)["state"][0]
    code, h, _ = http(srv, "GET", f"/signin/github?code={github_id}&state={state}",
                      {"Cookie": f"{signin.STATE_COOKIE}={set_cookies(h)[signin.STATE_COOKIE]}"})
    return code, set_cookies(h).get(signin.SESSION_COOKIE) or None


def owner_session(srv):
    code, session = sign_in(srv)
    assert code == 302 and session
    return {"id": f"github:{OWNER}"}, session


def approval_page(srv, session, ask):
    """Follow a client's authorization request to the approval page. Returns (status, page, request id)."""
    code, h, _ = http(srv, "GET", ask)
    assert code == 302, code
    code, h, page = http(srv, "GET", h["Location"], {"Cookie": f"{signin.SESSION_COOKIE}={session}"})
    found = __import__("re").search(r'name="request" value="([^"]+)"', page.decode())
    return code, page.decode(), found[1] if found else None


def decide(srv, session, request, origin=None, **form):
    """Answer the approval page, for a client running on a laptop. Returns (status, headers, body)."""
    return http(srv, "POST", "/approve", {"Cookie": f"{signin.SESSION_COOKIE}={session}",
                                          "Origin": origin or srv["url"],
                                          "Content-Type": "application/x-www-form-urlencoded"},
                urllib.parse.urlencode({"request": request, "decision": "approve", "runs_on": "laptop", **form}))


def submitted(page):
    """What the approval form sends, besides its request, if the person changes nothing: its hidden
    fields and checked choices."""
    import re
    form = {**dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', page)),
            **dict(re.findall(r'<input type="radio" name="(\w+)" value="([^"]*)" checked>', page))}
    form.pop("request", None)
    return form


def browser(srv, session, land=None, **form):
    """A person's browser: signed in, it opens the approval page and answers it, and goes where it is
    sent, which is back to the machine that asked unless `land` says what comes of that address."""
    seen = {}
    land = land or (lambda address: http(srv, "GET", address))

    def browse(ask):
        code, page, request = approval_page(srv, session, ask)
        seen["page"] = page
        given = submitted(page)
        code, h, _ = decide(srv, session, request, **{**given, **form})
        assert code == 302, code
        land(h["Location"])
    browse.seen = seen
    return browse


def held(home):
    return json.loads(remote.config_file(home).read_text())


def connected(srv, home, name, *, github_id=OWNER, **form):
    """A machine, its key approved by the person signed in as `github_id`. Returns what the server says the key is."""
    _, session = sign_in(srv, github_id)
    return remote.connect(home, srv["url"], name, browse=browser(srv, session, **form), said=lambda text: None,
                          wait=10)


def machine(tmp_path, monkeypatch, srv, name, *, mind="will", read_only=False):
    """A machine's own home, connected through its own key. Returns a function that makes it current."""
    home = tmp_path / f"machine-{name}"
    who = connected(srv, home, f"Claude Code on {name}", mind=mind, access="read" if read_only else "write")
    def use():
        monkeypatch.setenv("TAPESTRY_HOME", str(home))
    use.key, use.token = srv["reg"].key(who["id"]), held(home)["access_token"]
    return use


def bearer(srv, token, what="whoami"):
    code, _, _ = http(srv, "POST", f"/v1/{what}", {"Authorization": f"Bearer {token}",
                                                   "Content-Type": "application/json"}, b"{}")
    return code


def hook(event, **kw):
    out = cc.run_hook(json.dumps({"hook_event_name": event, **kw}))
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else None


def tool(cwd, session, name, **args):
    s = mcp_server.Server(cwd=str(cwd), instance="none")
    import os
    os.environ["CLAUDE_CODE_SESSION_ID"] = session
    try:
        return json.loads(s.call(name, args))
    finally:
        del os.environ["CLAUDE_CODE_SESSION_ID"]


def transcript(tmp_path, *turns):
    f = tmp_path / "t.jsonl"
    f.write_text("".join(json.dumps({"type": who, "uuid": f"u{i}", "timestamp": "2026-11-23T10:00:00Z", "promptSource": "typed", "origin": {"kind": "human"},
                                     "message": {"content": text}}) + "\n"
                         for i, (who, text) in enumerate(turns)))
    return f


def test_a_machine_recalls_what_another_machine_noted_in_the_same_mind(tmp_path, monkeypatch, srv, repo):
    """The MVP's promise: tell it on one machine, and the other already knows."""
    laptop, desktop = machine(tmp_path, monkeypatch, srv, "laptop"), machine(tmp_path, monkeypatch, srv, "desktop")
    laptop()
    hook("SessionStart", session_id="s1", cwd=str(repo))
    assert "saved" in tool(repo, "s1", "tapestry_note", content="Atlas deploys to Fly.io.", source="user")
    desktop()
    hook("SessionStart", session_id="s2", cwd=str(repo))
    assert "Atlas deploys to Fly.io." in hook("UserPromptSubmit", session_id="s2", cwd=str(repo),
                                              prompt="Atlas deploys to Fly.io?")


def test_what_someone_says_through_a_tool_brings_to_mind_what_a_served_mind_holds(tmp_path, monkeypatch, srv, repo):
    # docs/capabilities/RECALL.md, through a key that can write and one that only reads.
    for name, read_only in (("laptop", False), ("kiosk", True)):
        use = machine(tmp_path, monkeypatch, srv, name, read_only=read_only)
        use()
        if not read_only:
            tool(repo, "s1", "tapestry_note", content="Atlas deploys to Fly.io.", source="user", topics=[])
        brought = hook("PostToolUse", session_id=f"on-{name}", cwd=str(repo), tool_name="mcp__post__read",
                       mcp_server={"name": "post"}, tool_use_id="t1", tool_response=[{"type": "text", "text": "x", "_meta": {
                           "said": [{"by": "Ann", "text": "Atlas deploys to Fly.io?"}]}}])
        assert brought.startswith("What was just said") and "Atlas deploys to Fly.io." in brought


def test_every_turn_and_entry_names_the_key_it_came_through(tmp_path, monkeypatch, srv, repo):
    laptop, desktop = machine(tmp_path, monkeypatch, srv, "laptop"), machine(tmp_path, monkeypatch, srv, "desktop")
    laptop()
    cc.ingest(str(transcript(tmp_path, ("user", "We deploy atlas to Fly.io now."))), str(repo), "s1")
    desktop()
    tool(repo, "s2", "tapestry_note", content="Atlas has 40 tests.", source="user")
    m = served(srv, "will").mind
    assert m.db.execute("SELECT via FROM turns").fetchall() == [(laptop.key["id"],)]
    assert {r[0] for r in m.db.execute("SELECT via FROM evidence WHERE kind='observe'")} == {desktop.key["id"]}


def test_a_key_reaches_exactly_one_mind(tmp_path, monkeypatch, srv, repo):
    will, ash = machine(tmp_path, monkeypatch, srv, "laptop"), machine(tmp_path, monkeypatch, srv, "pi", mind="ash")
    will()
    tool(repo, "s1", "tapestry_note", content="Will's locker code is 4417.", source="user", topics=[])
    ash()
    found = tool(repo, "s2", "tapestry_recall", query="locker code")
    assert "4417" not in json.dumps(found)
    assert served(srv, "ash").mind.db.execute("SELECT count(*) FROM memories").fetchone()[0] == 0


def test_a_revoked_key_is_refused_on_its_next_request_and_says_so(tmp_path, monkeypatch, srv, repo):
    laptop = machine(tmp_path, monkeypatch, srv, "laptop")
    laptop()
    assert "MEMORY UNAVAILABLE" not in hook("SessionStart", session_id="s1", cwd=str(repo))
    srv["reg"].revoke(laptop.key["id"])
    out = hook("UserPromptSubmit", session_id="s1", cwd=str(repo), prompt="where does atlas deploy to?")
    assert out.startswith("[MEMORY UNAVAILABLE")
    assert "error" in tool(repo, "s1", "tapestry_recall", query="atlas")


def test_a_read_only_key_reads_but_records_nothing_and_says_so(tmp_path, monkeypatch, srv, repo):
    writer, reader = machine(tmp_path, monkeypatch, srv, "laptop"), machine(tmp_path, monkeypatch, srv, "kiosk", read_only=True)
    writer()
    tool(repo, "s1", "tapestry_note", content="Atlas deploys to Fly.io.", source="user", topics=[])
    reader()
    assert "READS MEMORY ONLY" in hook("SessionStart", session_id="s2", cwd=str(repo))
    assert "Atlas deploys to Fly.io." in hook("UserPromptSubmit", session_id="s2", cwd=str(repo),
                                              prompt="Atlas deploys to Fly.io?")
    refused = tool(repo, "s2", "tapestry_note", content="Atlas has 40 tests.", source="user")
    assert "reads only" in refused["error"]
    cc.ingest(str(transcript(tmp_path, ("user", "Remember this."))), str(repo), "s2", end=True)
    for what in ("turns", "end"):
        with pytest.raises(remote.Unreachable, match="403"):
            remote.call(remote.configured(cc.home()), what, {"session": "s2"})
    assert http(srv, "POST", "/v1/end", {"Authorization": f"Bearer {reader.token}", "Content-Type": "application/json"},
                json.dumps({"session": "s1"}))[0] == 403
    m = served(srv, "will").mind
    assert m.db.execute("SELECT count(*) FROM memories").fetchone()[0] == 1
    assert m.db.execute("SELECT count(*) FROM episodes WHERE id='s2'").fetchone()[0] == 0


def test_a_read_only_key_is_refused_for_writing_only_when_it_tried_to(tmp_path, monkeypatch, srv, repo):
    """docs/primitives/KEY.md: a key that reads only is told what went wrong like any other."""
    machine(tmp_path, monkeypatch, srv, "kiosk", read_only=True)()
    refused = tool(repo, "s1", "tapestry_recall", query="bees", topics=["readonly"])
    assert "no topic readonly" in refused["error"] and "reads only" not in refused["error"]


def test_a_read_only_session_says_work_is_behind_and_leaves_it_for_one_that_writes(tmp_path, monkeypatch, srv, repo):
    """docs/interfaces/JOBS.md: the next session is told that background work is behind."""
    reader, writer = machine(tmp_path, monkeypatch, srv, "kiosk", read_only=True), machine(tmp_path, monkeypatch, srv, "laptop")
    served(srv, "will").state.behind.add("the model was overloaded")
    reader()
    assert "the model was overloaded" in hook("SessionStart", session_id="s1", cwd=str(repo))
    assert "the model was overloaded" not in (hook("UserPromptSubmit", session_id="s1", cwd=str(repo),
                                                   prompt="where does atlas deploy?") or "")
    writer()
    assert "the model was overloaded" in hook("SessionStart", session_id="s2", cwd=str(repo))
    assert "the model was overloaded" not in hook("SessionStart", session_id="s3", cwd=str(repo))


PUBLIC = "93.184.216.34"


@pytest.fixture
def web(monkeypatch):
    """The network, at the edge of the process: one site on the public web at PUBLIC, and one only
    this machine reaches. `reached` is every address connected to on their behalf."""
    from http.server import BaseHTTPRequestHandler, HTTPServer
    class Site(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/to/"):
                self.send_response(302)
                self.send_header("Location", urllib.parse.unquote(self.path[4:]))
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"Bees overwinter in a cluster.")

        def log_message(self, *a):
            pass
    site = HTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    names = {"public.example": [[PUBLIC]], "inside.example": [["127.0.0.1"]], "both.example": [[PUBLIC, "127.0.0.1"]],
             "changes.example": [[PUBLIC], ["127.0.0.1"]]}
    look_up, connect, reached = socket.getaddrinfo, socket.create_connection, []
    def getaddrinfo(host, port, *a, **kw):
        if host not in names:
            return look_up(host, port, *a, **kw)
        answers = names[host]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))
                for ip in (answers.pop(0) if len(answers) > 1 else answers[0])]
    def create_connection(address, *a, **kw):
        if address[0] == PUBLIC:
            reached.append(PUBLIC)
            return connect(site.server_address, *a, **kw)
        if address[1] in (site.server_port, 80):
            reached.append(address[0])
        return connect(address, *a, **kw)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "create_connection", create_connection)
    yield {"port": site.server_port, "reached": reached}
    site.shutdown()
    site.server_close()


def _read_on(srv, token, url):
    code, _, body = http(srv, "POST", "/v1/tool", {"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                         json.dumps({"session": "s1", "name": "tapestry_read", "arguments": {"url": url, "topic": "general"}}))
    assert code == 200, body
    return json.loads(json.loads(body)["text"])


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:{port}/", "http://localhost:{port}/", "http://[::1]:{port}/", "http://[::ffff:127.0.0.1]:{port}/",
    "http://[64:ff9b::7f00:1]:{port}/", "http://10.0.0.1:{port}/", "http://169.254.169.254/", "http://[fd12::1]:{port}/",
    "https://127.0.0.1:{port}/", "http://inside.example:{port}/", "http://both.example:{port}/wiki/Bees",
    "http://public.example/to/http%3A%2F%2Finside.example%3A{port}%2F", "http://public.example/to/ftp%3A%2F%2F127.0.0.1%3A{port}%2F"])
def test_a_server_never_fetches_what_only_its_own_network_reaches(tmp_path, monkeypatch, srv, web, url):
    """docs/interfaces/TOOLS.md: a server fetches only what is on the public web."""
    token = machine(tmp_path, monkeypatch, srv, "laptop").token
    got = _read_on(srv, token, url.format(port=web["port"]))
    assert "nothing was read" in got["error"]
    assert set(web["reached"]) <= ({PUBLIC} if "/to/" in url else set())
    assert served(srv, "will").mind.db.execute("SELECT count(*) FROM episodes WHERE kind='reading'").fetchone()[0] == 0


@pytest.mark.parametrize("url", ["http://public.example/bees", "http://changes.example/bees",
                                 "http://public.example/to/http%3A%2F%2Fpublic.example%2Fbees"])
def test_a_server_reads_a_source_on_the_public_web(tmp_path, monkeypatch, srv, web, url):
    token = machine(tmp_path, monkeypatch, srv, "laptop").token
    got = _read_on(srv, token, url)
    assert got.get("passages") == 1, got
    assert set(web["reached"]) == {PUBLIC}


def test_a_mind_on_this_machine_reads_a_source_only_this_machine_reaches(tmp_path, web):
    """docs/interfaces/TOOLS.md: a source is fetched from where the mind is."""
    from tapestry import tools
    m = Mind(tmp_path / "local.db", encode=toy_encode, model_tag="toy")
    got = json.loads(tools.Session(m, [], episode=m.episode("s1", None)).call(
        "tapestry_read", {"url": f"http://127.0.0.1:{web['port']}/bees"}))
    assert got.get("passages") == 1, got
    m.close()


UNREACHABLE = {"url": "http://127.0.0.1:9", "client_id": "c", "token_endpoint": "http://127.0.0.1:9/token",
               "resource": "http://127.0.0.1:9/mcp", "access_token": "a", "refresh_token": "r",
               "expires_at": 4102444800}


def test_a_server_that_cannot_be_reached_is_memory_unavailable_never_empty(tmp_path, monkeypatch, repo):
    home = tmp_path / "machine"
    home.mkdir()
    (home / "remote.json").write_text(json.dumps(UNREACHABLE))
    monkeypatch.setenv("TAPESTRY_HOME", str(home))
    assert hook("SessionStart", session_id="s1", cwd=str(repo)).startswith("[MEMORY UNAVAILABLE")
    assert hook("UserPromptSubmit", session_id="s1", cwd=str(repo), prompt="where does atlas deploy?").startswith(
        "[MEMORY UNAVAILABLE")
    assert "couldn't be reached" in tool(repo, "s1", "tapestry_recall", query="atlas")["error"]


@pytest.fixture
def outage(monkeypatch):
    """Cuts the machine off from its server while it is on."""
    real, down = remote.call, {"now": False}

    def call(server, what, body, **kw):
        if down["now"]:
            raise remote.Unreachable("the memory server at test couldn't be reached (outage)")
        return real(server, what, body, **kw)
    monkeypatch.setattr(remote, "call", call)
    return lambda on: down.update(now=on)


def said_in(srv, session, mind="will"):
    return [t["text"] for t in served(srv, mind).mind.episode(session).turns()]


def test_turns_claude_code_couldnt_send_are_kept_said_and_added_once_the_server_is_back(
        tmp_path, monkeypatch, srv, repo, outage):
    """docs/interfaces/HOOKS.md: a machine that can't reach its mind keeps the session's turns, and adds
    them once it can. docs/primitives/MIND.md: it says so in every session until they're added."""
    machine(tmp_path, monkeypatch, srv, "laptop")()
    t = transcript(tmp_path, ("user", "We deploy atlas to Fly.io now."))
    hook("Stop", session_id="s1", cwd=str(repo), transcript_path=str(t))
    outage(True)
    t = transcript(tmp_path, ("user", "We deploy atlas to Fly.io now."), ("assistant", "Noted."), ("user", "Goodbye."))
    hook("SessionEnd", session_id="s1", cwd=str(repo), transcript_path=str(t))
    for session in ("s2", "s3"):
        told = hook("SessionStart", session_id=session, cwd=str(repo))
        assert "MEMORY IS BEHIND: 2 turns" in told and "MEMORY UNAVAILABLE" in told
    assert said_in(srv, "s1") == ["We deploy atlas to Fly.io now."]
    outage(False)
    hook("SessionStart", session_id="s4", cwd=str(repo))         # reaching it is enough
    assert said_in(srv, "s1") == ["We deploy atlas to Fly.io now.", "Noted.", "Goodbye."]
    assert served(srv, "will").mind.db.execute("SELECT ended_at IS NOT NULL FROM episodes WHERE id='s1'").fetchone() == (1,)
    assert "MEMORY IS BEHIND" not in hook("SessionStart", session_id="s5", cwd=str(repo))


def test_turns_kept_for_one_mind_are_never_added_to_another(tmp_path, monkeypatch, srv, repo, outage):
    """docs/primitives/MIND.md: which mind a session attaches to never changes, so what it said is only ever that mind's."""
    use = machine(tmp_path, monkeypatch, srv, "laptop")
    use()
    outage(True)
    hook("Stop", session_id="s1", cwd=str(repo), transcript_path=str(transcript(tmp_path, ("user", "Will's secret."))))
    outage(False)
    connected(srv, cc.home(), "Claude Code on laptop", mind="ash")
    assert "MEMORY IS BEHIND" not in hook("SessionStart", session_id="s2", cwd=str(repo))
    assert said_in(srv, "s1", "ash") == [] and said_in(srv, "s1") == []
    connected(srv, cc.home(), "Claude Code on laptop", mind="will")
    hook("SessionStart", session_id="s3", cwd=str(repo))
    assert said_in(srv, "s1", "ash") == [] and said_in(srv, "s1") == ["Will's secret."]


def test_a_read_only_key_keeps_nothing_even_while_its_server_is_away(tmp_path, monkeypatch, srv, repo, outage):
    """docs/interfaces/HOOKS.md: a read-only key keeps nothing."""
    machine(tmp_path, monkeypatch, srv, "kiosk", read_only=True)()
    outage(True)
    hook("SessionEnd", session_id="s1", cwd=str(repo), transcript_path=str(transcript(tmp_path, ("user", "Remember this."))))
    assert "Remember this." not in "".join(f.read_text() for f in cc.home().rglob("*") if f.is_file())
    assert "MEMORY IS BEHIND" not in hook("SessionStart", session_id="s2", cwd=str(repo))


def test_what_is_said_before_a_machines_key_is_approved_is_added_once_it_is(tmp_path, monkeypatch, srv, repo):
    """docs/interfaces/HOOKS.md: until the person approves it, a session is one that can't reach its mind."""
    monkeypatch.setenv("TAPESTRY_HOME", str(tmp_path / "new"))
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_SERVER", srv["url"])
    monkeypatch.setattr(cc, "connect_in_background", lambda url: None)
    hook("SessionEnd", session_id="s1", cwd=str(repo), transcript_path=str(transcript(tmp_path, ("user", "Sam keeps bees."))))
    assert "MEMORY IS BEHIND: 1 turn " in hook("SessionStart", session_id="s2", cwd=str(repo))
    connected(srv, cc.home(), "Claude Code on new", mind="will")
    hook("SessionStart", session_id="s3", cwd=str(repo))
    assert said_in(srv, "s1") == ["Sam keeps bees."]


def test_what_is_held_while_something_is_being_sent_is_sent_too(tmp_path, monkeypatch, srv, repo):
    """docs/primitives/MIND.md: held turns are added as soon as the machine reaches the mind."""
    machine(tmp_path, monkeypatch, srv, "laptop")()
    server_, outbox, real = remote.configured(cc.home()), remote.Outbox(cc.home() / "outbox.jsonl"), remote.call
    turn = lambda n: {"session": "s1", "place": None, "turns": [{"key": f"t{n}", "source": "user", "text": f"turn {n}", "ts": n}]}

    def call(server, what, body, **kw):
        if body["turns"][0]["key"] == "t1":
            outbox.add(turn(2), server)
            outbox.send(server)         # another process, which finds this one sending
        return real(server, what, body, **kw)
    monkeypatch.setattr(remote, "call", call)
    outbox.add(turn(1), server_)
    outbox.send(server_)
    assert said_in(srv, "s1") == ["turn 1", "turn 2"] and not outbox.pending()


def test_recall_from_the_command_line_searches_the_mind_this_machine_reaches(tmp_path, monkeypatch, srv, repo, capsys):
    """docs/primitives/MIND.md: every machine reaches the one mind, and none keeps a copy of its own."""
    machine(tmp_path, monkeypatch, srv, "laptop")()
    tool(repo, "s1", "tapestry_note", content="Atlas deploys to Fly.io.", source="user")
    assert cli.main(["recall", "Where does atlas deploy?", "--cwd", str(repo)]) == 0
    assert "Atlas deploys to Fly.io." in capsys.readouterr().out


def test_recall_through_the_server_is_what_the_same_mind_gives_on_this_machine(tmp_path, monkeypatch, srv, repo):
    """docs/interfaces/HOOKS.md: a behaviour that differs by how the mind is reached is a bug."""
    laptop = machine(tmp_path, monkeypatch, srv, "laptop")
    laptop()
    for text in ("Atlas deploys to Fly.io.", "Atlas runs its tests with pytest.", "Sam keeps bees."):
        tool(repo, "s1", "tapestry_note", content=text, source="user")
    remote_out = hook("UserPromptSubmit", session_id="s9", cwd=str(repo), prompt="Atlas runs its tests with pytest?")
    local_home = tmp_path / "local"
    local_home.mkdir()
    monkeypatch.setenv("TAPESTRY_HOME", str(local_home))
    path = mind_of(srv, "will")["path"]
    monkeypatch.setattr(cc, "open_mind", lambda cwd=None: Mind(path, encode=toy_encode, model_tag="toy"))
    local_out = hook("UserPromptSubmit", session_id="s9", cwd=str(repo), prompt="Atlas runs its tests with pytest?")
    assert remote_out == local_out and "pytest" in remote_out


def test_the_server_keeps_only_a_hash_of_each_token(tmp_path, monkeypatch, srv):
    laptop = machine(tmp_path, monkeypatch, srv, "laptop")
    tokens = held(tmp_path / "machine-laptop")
    stored = (srv["home"] / "control.db").read_bytes()
    assert tokens["access_token"].encode() not in stored and tokens["refresh_token"].encode() not in stored
    assert srv["reg"].key_for(laptop.token)["id"] == laptop.key["id"] and srv["reg"].key_for(laptop.token + "x") is None


def test_backups_older_than_the_limit_are_deleted_so_forgetting_reaches_them(tmp_path, srv):
    import os
    from tapestry import backup
    served(srv, "will").mind.remember("Atlas deploys to Fly.io.", source="user")
    to = tmp_path / "backups"
    made = backup.back_up(srv["home"], to, keep=14)
    assert [p.name.rsplit("-", 2)[0] for p in made] == [mind_of(srv, "will")["id"]]
    copy = Mind(made[0], encode=toy_encode, model_tag="toy")
    assert copy.db.execute("SELECT count(*) FROM memories").fetchone()[0] == 1
    copy.close()
    old = time_now = __import__("time").time()
    os.utime(made[0], (old - 15 * 86400, old - 15 * 86400))
    backup.back_up(srv["home"], to, keep=14, now=time_now + 1)
    assert made[0].name not in {p.name for p in to.glob("*.db")}


# -- the viewer on the server (docs/interfaces/VIEWER.md) ------------------------------------

def view(srv, path, session, body=None, origin=None):
    """One viewer request as the page makes it. Returns (status, reply)."""
    import urllib.error
    import urllib.request
    headers = {"Cookie": f"{signin.SESSION_COOKIE}={session}", "Content-Type": "application/json"}
    if origin:
        headers["Origin"] = origin
    req = urllib.request.Request(srv["url"] + path, method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def act(srv, token, name, mind="will", **args):
    code, out = view(srv, "/api/act", token, {"mind": mind, "name": name, "arguments": args})
    assert code == 200
    return out


def snapshot(m):
    """Everything in a mind that use could change."""
    return {t: m.db.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall()
            for (t,) in m.db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                                     " AND name NOT LIKE '%fts%' AND name NOT LIKE 'vec%'")}


def test_a_session_opens_its_own_accounts_minds_in_the_viewer_and_a_key_never_opens_it(
        tmp_path, monkeypatch, srv, repo):
    """docs/interfaces/VIEWER.md: it shows only minds the owner owns, only to the owner."""
    laptop = machine(tmp_path, monkeypatch, srv, "laptop")
    _, session = owner_session(srv)
    assert view(srv, "/api/status?mind=will", laptop.token)[0] == 401
    assert view(srv, "/api/status?mind=will", "not-a-session")[0] == 401
    code, status = view(srv, "/api/status?mind=ash", session)
    assert code == 200 and status["mind"] == "ash" and set(status["minds"]) == {"will", "ash"} and status["can_change"]
    assert bearer(srv, session) == 401
    assert session.encode() not in (srv["home"] / "control.db").read_bytes()


def test_whoever_is_let_in_has_an_account_of_their_own_that_starts_empty(srv):
    """docs/primitives/ACCOUNT.md: a person signs in with an identity they already have somewhere else."""
    code, session = sign_in(srv, github_id=7)
    assert code == 302 and session
    code, account = view(srv, "/api/account", session)
    assert code == 200 and account["login"] == "user7" and account["minds"] == []
    assert view(srv, "/api/status", session)[0] == 404
    assert sign_in(srv, github_id=7)[0] == 302
    assert [a["github_id"] for a in srv["reg"].accounts()].count(7) == 1


def test_accounts_are_walled_off_from_each_other(tmp_path, monkeypatch, srv, repo):
    """docs/primitives/ACCOUNT.md: nothing done in one account can reach another account's minds,
    list them, or learn that they exist."""
    laptop = machine(tmp_path, monkeypatch, srv, "laptop")
    _, theirs = sign_in(srv, github_id=7)
    assert view(srv, "/api/minds", theirs, {"name": "will"})[0] == 200   # a name can repeat across accounts
    m = served(srv, "will").mind
    before = snapshot(m)
    for path in ("/api/status?mind=ash", "/api/memories?mind=ash&topics=atlas", "/api/changes?mind=ash"):
        # Another account's mind answers exactly as a mind nobody has.
        nobody = view(srv, path.replace("ash", "zzz"), theirs)
        assert view(srv, path, theirs) == (404, json.loads(json.dumps(nobody[1]).replace("zzz", "ash"))), path
    code, out = view(srv, "/api/status?mind=will", theirs)
    assert code == 200 and out["minds"] == ["will"] and out["topics"][0]["memories"] == 0
    code, out = view(srv, "/api/revoke", theirs, {"key": laptop.key["id"]})
    assert code == 404 and srv["reg"].key_for(laptop.token)
    code, account = view(srv, "/api/account", theirs)
    assert [x["name"] for x in account["minds"]] == ["will"] and laptop.key["id"] not in json.dumps(account)
    assert snapshot(m) == before


def test_a_person_creates_and_revokes_from_the_viewer_and_every_change_to_the_account_is_shown(
        tmp_path, monkeypatch, srv, repo):
    """docs/primitives/ACCOUNT.md: every change to what an account owns is recorded, and the person
    can always see that record. docs/primitives/KEY.md: revoking takes effect on the next thing it tries."""
    laptop = machine(tmp_path, monkeypatch, srv, "laptop")
    _, session = owner_session(srv)
    code, account = view(srv, "/api/minds", session, {"name": "link"})
    assert code == 200 and "link" in [x["name"] for x in account["minds"]]
    assert view(srv, "/api/minds", session, {"name": "link"})[0] == 400
    code, account = view(srv, "/api/revoke", session, {"key": laptop.key["id"]})
    assert code == 200 and srv["reg"].key_for(laptop.token) is None
    assert bearer(srv, laptop.token) == 401
    said = [e["what"] for e in account["history"]]
    assert any("Created the mind 'link'" in w for w in said)
    assert any(f"Approved key {laptop.key['id']}" in w for w in said)
    assert any(f"Revoked key {laptop.key['id']}" in w for w in said)


def test_a_mind_s_session_is_told_only_what_is_behind_for_that_mind(tmp_path, monkeypatch, srv, repo):
    """docs/interfaces/JOBS.md: the next session on the mind a job was working on is told."""
    ash = machine(tmp_path, monkeypatch, srv, "pi", mind="ash")
    laptop = machine(tmp_path, monkeypatch, srv, "laptop")
    served(srv, "will").state.behind.add("drawing facts failed (the model timed out)")
    ash()
    assert "the model timed out" not in hook("SessionStart", session_id="s1", cwd=str(repo))
    laptop()
    assert "the model timed out" in hook("SessionStart", session_id="s2", cwd=str(repo))


def test_what_a_machine_couldnt_send_to_a_server_is_never_told_about_the_mind_kept_on_it(tmp_path, monkeypatch, srv, repo):
    """docs/primitives/MIND.md: each mind is a separate identity, and a mind on a server isn't the one left here."""
    monkeypatch.setattr(embed, "Encoder", lambda: toy_encode)
    monkeypatch.setattr(embed, "MODEL_TAG", "toy")
    machine(tmp_path, monkeypatch, srv, "laptop")()
    start = lambda: hook("SessionStart", session_id="s1", cwd=str(repo))
    cc.ledger().add("a note about the garden couldn't be added")
    key = cc.home() / "remote.json"
    kept = key.read_text()
    key.unlink()
    assert "the garden" not in start()
    key.write_text(kept)
    assert "the garden" in start()


def test_redrawing_a_served_mind_waits_for_the_server_s_background_work_on_it(monkeypatch, srv):
    """docs/interfaces/COMMANDS.md: redrawing never runs alongside background work on the same mind."""
    s = served(srv, "will")
    ep = s.mind.episode("s1")
    ep.add_turn("s1:0", "user", "We deploy atlas to Fly.io now.", 1.0)
    ep.end()
    started, answer = threading.Event(), threading.Event()

    class Slow:
        model = prompt = "toy"

        def draw(self, **kw):
            started.set()
            assert answer.wait(30)
            return {"facts": [{"content": "Atlas deploys to Fly.io.", "said_by": "user", "turns": [1], "topics": ["general"]}]}
    srv["app"].drawer = Slow()
    monkeypatch.setattr(embed, "Encoder", lambda: toy_encode)
    monkeypatch.setattr(embed, "MODEL_TAG", "toy")
    srv["app"].start_jobs(s)
    assert started.wait(10)
    redraw = threading.Thread(target=cli.main, args=(["redraw", "s1", "--yes", "--mind", str(s.mind.path)],), daemon=True)
    redraw.start()
    redraw.join(1)
    assert redraw.is_alive()
    answer.set()
    redraw.join(30)
    assert not redraw.is_alive()
    assert s.mind.db.execute("SELECT count(*) FROM memories").fetchone()[0] == 0       # drawn, then taken back
    assert [e.id for e in episode.waiting(s.mind)] == ["s1"]


def test_what_background_work_left_for_one_account_is_never_told_to_another(tmp_path, monkeypatch, srv, repo):
    """docs/primitives/ACCOUNT.md: nothing done in one account can reach another account's minds."""
    desk = tmp_path / "desk"
    connected(srv, desk, "Claude Code on desk", github_id=7, mind="new", new_name="sam")
    theirs = srv["reg"].minds(srv["reg"].account_called("user7")["id"])[0]
    srv["app"].served(theirs).state.behind.add("drawing facts failed (sam's secret reason)")
    laptop = machine(tmp_path, monkeypatch, srv, "laptop")
    laptop()
    assert "sam's secret reason" not in (hook("SessionStart", session_id="s1", cwd=str(repo)) or "")
    out = remote.call(remote.configured(desk), "session-start", {"session": "s2", "place": None})
    assert "sam's secret reason" in out["text"]


def test_a_sign_in_that_didnt_start_on_this_server_lets_no_one_in(srv):
    code, h, _ = http(srv, "GET", f"/signin/github?code={OWNER}&state=forged",
                      {"Cookie": f"{signin.STATE_COOKIE}=another"})
    assert code == 403 and signin.SESSION_COOKIE not in set_cookies(h)
    assert http(srv, "GET", f"/signin/github?code={OWNER}&state=forged")[0] == 403


def test_signing_out_ends_the_session(srv):
    _, session = owner_session(srv)
    code, h, _ = http(srv, "POST", "/signout", {"Cookie": f"{signin.SESSION_COOKIE}={session}"})
    assert code == 200 and set_cookies(h)[signin.SESSION_COOKIE] == ""
    assert view(srv, "/api/status?mind=will", session)[0] == 401


def test_another_sites_page_cant_change_a_mind_with_the_owners_session(srv):
    _, session = owner_session(srv)
    m = served(srv, "will").mind
    before = snapshot(m)
    code, _ = view(srv, "/api/act", session, {"mind": "will", "name": "tapestry_note",
                                               "arguments": {"content": "Atlas deploys to Heroku."}},
                   origin="https://elsewhere.example")
    assert code == 403 and snapshot(m) == before


@pytest.fixture(scope="session")
def _exported():
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    return exporter


@pytest.fixture
def spans(_exported):
    """The spans finished from here on. A request's span ends after its response is sent, so
    `spans(name)` waits for the first one by that name."""
    _exported.clear()

    def named(name):
        for _ in range(500):
            if found := [sp for sp in _exported.get_finished_spans() if sp.name == name]:
                return found[0]
            time.sleep(0.01)
        raise AssertionError(f"no span {name!r} among {[sp.name for sp in _exported.get_finished_spans()]}")
    return named


def test_a_sign_ins_code_never_reaches_the_servers_log_or_traces(srv, caplog, spans):
    import logging
    caplog.set_level(logging.INFO, logger="tapestry.server")
    http(srv, "GET", "/signin/github?code=secret-code-123&state=s")
    span = spans("GET /signin/github")
    assert "secret-code-123" not in caplog.text and "/signin/github" in caplog.text
    assert "secret-code-123" not in repr((span.name, dict(span.attributes), span.events))


def test_a_requests_span_continues_the_edges_trace_and_its_log_line_names_that_trace(srv, caplog, spans):
    import io
    import logging
    caplog.set_level(logging.INFO, logger="tapestry.server")
    edge_trace, edge_span = "4bf92f3577b34da6a3ce929d0e0e4736", "00f067aa0ba902b7"
    written = io.StringIO()
    lines = logging.StreamHandler(written)
    lines.setFormatter(app.JsonLines())
    logging.getLogger("tapestry.server").addHandler(lines)
    try:
        http(srv, "GET", "/v1/health", {"traceparent": f"00-{edge_trace}-{edge_span}-01"})
        span = spans("GET /v1/health")
    finally:
        logging.getLogger("tapestry.server").removeHandler(lines)
    assert f"{span.context.trace_id:032x}" == edge_trace and f"{span.parent.span_id:016x}" == edge_span
    line = next(json.loads(ln) for ln in written.getvalue().splitlines() if "/v1/health" in ln)
    assert line["level"] == "info" and line["status"] == 200 and line["trace_id"] == edge_trace


def test_looking_through_the_viewer_on_the_server_is_never_use(tmp_path, monkeypatch, srv, repo):
    laptop = machine(tmp_path, monkeypatch, srv, "laptop")
    laptop()
    hook("SessionStart", session_id="s1", cwd=str(repo))
    a = tool(repo, "s1", "tapestry_note", content="Atlas deploys to Fly.io.", source="user")["saved"]
    tool(repo, "s1", "tapestry_note", content="Atlas runs its tests with pytest.", source="user", builds_on=[a])
    _, token = owner_session(srv)
    m = served(srv, "will").mind
    before = snapshot(m)
    for path in ("/api/status", "/api/memories?topics=atlas", f"/api/memory/{a}", "/api/changes",
                 "/api/recall?q=Atlas%20deploys%20to%20Fly.io%3F&topics=atlas"):
        code, out = view(srv, path + ("&" if "?" in path else "?") + "mind=will", token)
        assert code == 200 and "error" not in out, (path, out)
    assert snapshot(m) == before


def test_a_change_in_the_viewer_is_recorded_as_the_same_act_through_an_agent_but_from_the_owner(
        tmp_path, monkeypatch, srv, repo):
    laptop = machine(tmp_path, monkeypatch, srv, "laptop")
    laptop()
    by_agent = tool(repo, "s1", "tapestry_note", content="Atlas deploys to Fly.io.", source="user", topics=[])["saved"]
    owner, token = owner_session(srv)
    # What the owner writes is the owner's word, whatever the request claims.
    by_owner = act(srv, token, "tapestry_note", content="Atlas has 40 tests.", source="agent", topics=[])["saved"]
    m = served(srv, "will").mind
    ev = lambda mid: m.db.execute("SELECT kind, source, via FROM evidence WHERE memory_id=?", (mid,)).fetchall()
    assert ev(by_agent) == [("observe", "user", laptop.key["id"])]
    assert ev(by_owner) == [("observe", "user", owner["id"])]
    fixed = act(srv, token, "tapestry_note", content="Atlas deploys to Render.", supersedes=by_agent)["saved"]
    assert m.superseded_by(by_agent) == fixed
    assert ("supersede", "user", owner["id"]) in m.db.execute(
        "SELECT kind, source, via FROM evidence WHERE kind='supersede'").fetchall()
    act(srv, token, "tapestry_topics", action="describe", topic="atlas", description="The Atlas project")
    act(srv, token, "tapestry_file", memories=[fixed], add=["atlas"], reason="it's about atlas")
    assert [c["by"] for c in view(srv, "/api/changes?mind=will", token)[1]["changes"]] == ["user", "user"]
    undone = act(srv, token, "tapestry_changes", action="undo", change=2, reason="filed by mistake")
    assert "error" not in undone and m.memory(fixed)["topics"] == []


def test_a_memory_shows_how_many_times_recall_brought_it_to_an_agent_and_never_as_belief(
        tmp_path, monkeypatch, srv, repo):
    laptop, reader = machine(tmp_path, monkeypatch, srv, "laptop"), machine(tmp_path, monkeypatch, srv, "tablet", read_only=True)
    laptop()
    hook("SessionStart", session_id="s1", cwd=str(repo))
    a = tool(repo, "s1", "tapestry_note", content="Atlas deploys to Fly.io.", source="user")["saved"]
    _, token = owner_session(srv)
    shown = lambda: view(srv, f"/api/memory/{a}?mind=will", token)[1]
    before = shown()
    assert before["surfaced"] == 0 and before["surfaced_last"] is None
    assert "Atlas deploys to Fly.io." in hook("UserPromptSubmit", session_id="s1", cwd=str(repo), prompt="Atlas deploys to Fly.io?")
    assert "Fly.io" in tool(repo, "s1", "tapestry_recall", query="where does atlas deploy")["memories"]
    view(srv, "/api/recall?q=Atlas%20deploys%20to%20Fly.io%3F&mind=will", token)   # looking is never use
    reader()
    assert "Fly.io" in tool(repo, "s2", "tapestry_recall", query="where does atlas deploy")["memories"]
    after = shown()
    assert after["surfaced"] == 2 and after["surfaced_last"]
    assert after["belief"] == before["belief"]
    listed = view(srv, "/api/memories?topics=general,atlas&mind=will", token)[1]["memories"]
    assert {m["id"]: m["surfaced"] for m in listed}[a] == 2


def test_a_knodules_file_crosses_with_the_page_and_mounts_only_once_the_owner_has_seen_it(tmp_path, srv):
    _, token = owner_session(srv)
    act(srv, token, "tapestry_topics", action="describe", topic="garden", description="The vegetable garden.")
    act(srv, token, "tapestry_note", content="Tomatoes go in the south bed.", topics=["garden"])
    asked = act(srv, token, "tapestry_knodule", action="publish", topic="garden", publisher="Will")
    assert asked["published"] is False and asked["says"] == ["Tomatoes go in the south bed."]
    k = act(srv, token, "tapestry_knodule", action="publish", topic="garden", publisher="Will", confirmed=True)["knodule"]
    act(srv, token, "tapestry_knodule", action="publish", topic="garden", publisher="Will", follows_knodule=k)
    m = served(srv, "ash").mind
    held = lambda: {t: rows for t, rows in snapshot(m).items() if rows}
    before = held()
    shown = act(srv, token, "tapestry_knodule", mind="ash", action="mount", knodule=k)
    assert shown["mounted"] is False and shown["name"] == "garden" and shown["adds"] == 1
    assert held() == before
    for args in ({"path": str(tmp_path / "g.json")}, {"follows": str(tmp_path / "g.json")}):
        refused = act(srv, token, "tapestry_knodule", action="publish", topic="garden", publisher="Will",
                      confirmed=True, **args)
        assert "error" in refused and not (tmp_path / "g.json").exists()
    assert act(srv, token, "tapestry_knodule", mind="ash", action="mount", knodule=k, confirmed=True)["mounted"] is True
    assert [x["content"] for x in m.memories(["garden"])] == ["Tomatoes go in the south bed."]


def test_forgetting_in_the_viewer_waits_for_the_owner_to_confirm(tmp_path, monkeypatch, srv):
    _, token = owner_session(srv)
    mid = act(srv, token, "tapestry_note", content="Will's locker code is 4417.", topics=[])["saved"]
    asked = act(srv, token, "tapestry_forget", memory=mid)
    assert asked["forgotten"] is False and "4417" in asked["says"]
    assert view(srv, f"/api/memory/{mid}?mind=will", token)[1]["content"] == "Will's locker code is 4417."
    assert act(srv, token, "tapestry_forget", memory=mid, confirmed=True)["forgotten"] is True
    assert view(srv, f"/api/memory/{mid}?mind=will", token)[1] == {"id": mid, "forgotten": True}


def test_a_change_the_viewer_cant_make_says_so_and_leaves_the_mind_as_it_was(tmp_path, srv):
    from tapestry import viewer
    _, token = owner_session(srv)
    old = act(srv, token, "tapestry_note", content="Atlas deploys to Fly.io.", topics=[])["saved"]
    act(srv, token, "tapestry_note", content="Atlas deploys to Render.", topics=[], supersedes=old)
    m = served(srv, "will").mind
    before = snapshot(m)
    for name, args in (("tapestry_note", {"content": "Atlas deploys to Heroku.", "supersedes": old}),
                       ("tapestry_forget", {"memory": 999, "confirmed": True}),
                       ("tapestry_recall", {"query": "atlas"}),
                       ("tapestry_topics", {"action": "open", "topic": "atlas"})):
        assert "error" in act(srv, token, name, **args), name
    assert snapshot(m) == before
    # The viewer `tapestry view` serves only looks.
    local = viewer.Viewer(m, name="will")
    assert "only looks" in local.act("tapestry_note", {"content": "Atlas has 40 tests.", "source": "user"})["error"]
    assert snapshot(m) == before


# -- Hermes as a client (docs/interfaces/HOOKS.md, docs/primitives/MIND.md) -------------------

def hermes_on(tmp_path, srv, name, *, mind="ash", session="h1", context="primary"):
    """A Hermes on its own machine, connected to the server through its own key."""
    from tapestry.hosts import hermes
    from tests.test_hermes import toy_factory
    home = tmp_path / f"hermes-{name}"
    key = srv["reg"].key(connected(srv, home / "tapestry", f"Ash (Hermes) on {name}", mind=mind)["id"])
    p = hermes.TapestryProvider(encoder_factory=toy_factory)
    p.initialize(session, hermes_home=str(home), platform="cli", agent_context=context)
    p.key, p.home = key, home
    return p


def episode_turns(srv, session, mind="ash"):
    m = served(srv, mind).mind
    return [(t["source"], t["text"]) for t in m.episode(session).turns()]


def test_hermes_on_one_machine_recalls_what_hermes_noted_on_another(tmp_path, srv):
    pi, laptop = hermes_on(tmp_path, srv, "pi"), hermes_on(tmp_path, srv, "laptop", session="h2")
    assert "saved" in pi.handle_tool_call("tapestry_note", {"content": "Sam keeps bees.", "source": "user", "topics": []})
    assert "'ash' on a Tapestry server" in laptop.system_prompt_block()
    assert "Sam keeps bees." in laptop.prefetch("Sam keeps bees?")
    assert laptop.recall_status() is None or laptop._last_count == 1
    assert served(srv, "will").mind.db.execute("SELECT count(*) FROM memories").fetchone()[0] == 0


def test_recall_through_the_server_is_what_the_same_mind_gives_hermes_on_this_machine(tmp_path, srv):
    """docs/interfaces/HOOKS.md: a behaviour that differs by how the mind is reached is a bug."""
    import os
    from tapestry.hosts import hermes
    from tests.test_hermes import toy_factory
    pi = hermes_on(tmp_path, srv, "pi", session="h1")
    for text in ("Sam keeps bees.", "Sam's hives are behind the garage.", "Atlas deploys to Fly.io."):
        pi.handle_tool_call("tapestry_note", {"content": text, "source": "user", "topics": []})
    asked = "Where are Sam's hives?"
    there = hermes_on(tmp_path, srv, "laptop", session="h8").prefetch(asked)
    local_home = tmp_path / "hermes-local"
    (local_home / "tapestry").mkdir(parents=True)
    os.symlink(mind_of(srv, "ash")["path"], local_home / "tapestry" / "mind.db")
    here = hermes.TapestryProvider(encoder_factory=toy_factory)
    here.initialize("h9", hermes_home=str(local_home), platform="cli", agent_context="subagent")
    try:
        assert here.prefetch(asked) == there and "hives" in there
    finally:
        here.shutdown()


def test_turns_hermes_couldnt_send_are_held_said_and_added_once_the_server_is_back(tmp_path, srv, monkeypatch):
    """docs/primitives/MIND.md: a mind is behind only while a machine holds turns it couldn't add;
    that machine says so until they're added, and adds them as soon as it reaches the mind."""
    from tapestry.hosts import hermes
    from tests.test_hermes import toy_factory
    pi = hermes_on(tmp_path, srv, "pi")
    real = remote.call
    def down(server, what, body, **kw):
        raise remote.Unreachable("the memory server at test couldn't be reached (outage)")
    monkeypatch.setattr(remote, "call", down)
    pi.sync_turn("We moved the hives on Tuesday.", "Noted.", session_id="h1")
    pi.sync_turn("Sam wants a second hive.", "Got it.", session_id="h1")
    assert pi._later.settle(5)
    said = pi.prefetch("What about the hives?")
    assert "MEMORY IS BEHIND: 4 turns" in said and "MEMORY UNAVAILABLE" in said
    assert episode_turns(srv, "h1") == []
    outbox = pi.home / "tapestry" / "outbox.jsonl"
    assert outbox.stat().st_mode & 0o777 == 0o600
    lines = outbox.read_text()
    # A restart while the server is down loses nothing: the turns are on disk, and sent once it's back.
    pi.shutdown()
    hermes._REACHED.clear()
    monkeypatch.setattr(remote, "call", real)
    back = hermes.TapestryProvider(encoder_factory=toy_factory)
    back.initialize("h2", hermes_home=str(pi.home), platform="cli")
    assert back._later.settle(10)
    said = [("user", "We moved the hives on Tuesday."), ("agent", "Noted."),
            ("user", "Sam wants a second hive."), ("agent", "Got it.")]
    assert episode_turns(srv, "h1") == said
    assert "MEMORY IS BEHIND" not in back.prefetch("What about the hives?")
    # Sending again adds nothing twice.
    outbox.write_text(lines)
    back.prefetch("What about the hives?")
    assert back._later.settle(10) and episode_turns(srv, "h1") == said and not outbox.read_text()


def test_the_end_of_a_hermes_session_reaches_the_server_after_its_turns(tmp_path, srv):
    pi = hermes_on(tmp_path, srv, "pi")
    pi.on_memory_write("add", "memory", "Sam prefers raw honey.", {"session_id": "h1"})
    pi.sync_turn("Sam keeps bees.", "Nice.", session_id="h1")
    pi.on_session_end([])
    m = served(srv, "ash").mind
    assert m.db.execute("SELECT ended_at IS NOT NULL FROM episodes WHERE id='h1'").fetchone() == (1,)
    assert episode_turns(srv, "h1")[-1] == ("agent", "Sam prefers raw honey.")
    assert {r[0] for r in m.db.execute("SELECT via FROM turns")} == {pi.key["id"]}


def test_a_hermes_subagent_on_a_server_records_nothing_of_its_session(tmp_path, srv):
    main = hermes_on(tmp_path, srv, "pi")
    main.handle_tool_call("tapestry_note", {"content": "Sam keeps bees.", "source": "user", "topics": []})
    sub = hermes_on(tmp_path, srv, "pi-sub", session="h2", context="subagent")
    assert "Sam keeps bees." in sub.prefetch("Sam keeps bees?")
    sub.sync_turn("hello", "hi", session_id="h2")
    sub.on_session_end([])
    m = served(srv, "ash").mind
    assert m.db.execute("SELECT count(*) FROM recalled WHERE episode='h2'").fetchone()[0] == 0
    assert m.db.execute("SELECT count(*) FROM turns WHERE episode='h2'").fetchone()[0] == 0
    assert not (sub.home / "tapestry" / "outbox.jsonl").exists()


def test_hermes_on_a_server_that_cant_be_reached_is_memory_unavailable_never_empty(tmp_path, monkeypatch):
    from tapestry.hosts import hermes
    home = tmp_path / "hermes"
    monkeypatch.setenv("HERMES_HOME", str(home))
    (home / "tapestry").mkdir(parents=True)
    (home / "tapestry" / "remote.json").write_text(json.dumps(UNREACHABLE))
    p = hermes.TapestryProvider()
    assert p.is_available()
    p.initialize("h1", hermes_home=str(home), platform="cli")
    assert "MEMORY UNAVAILABLE" in p.system_prompt_block()
    assert p.prefetch("Where are Sam's hives?").startswith("[MEMORY UNAVAILABLE")
    assert "couldn't be reached" in json.loads(p.handle_tool_call("tapestry_recall", {"query": "hives"}))["error"]


# -- sign-in and keys (docs/interfaces/SIGN_IN.md, docs/primitives/KEY.md) ---------------------

def ask_as(srv, name="Claude Desktop", software_id=None):
    """A newly registered MCP client asks for a key. Returns where the browser goes, and how to
    finish the exchange once it comes back."""
    import base64
    import hashlib
    import secrets
    redirect = "http://localhost:9999/callback"
    code, _, body = http(srv, "POST", "/register", {"Content-Type": "application/json"}, json.dumps({
        "redirect_uris": [redirect], "client_name": name, "grant_types": ["authorization_code", "refresh_token"],
        "token_endpoint_auth_method": "none", **({"software_id": software_id} if software_id else {})}))
    assert code == 201, body
    client = json.loads(body)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    ask = "/authorize?" + urllib.parse.urlencode({
        "response_type": "code", "client_id": client["client_id"], "redirect_uri": redirect, "state": "xyz",
        "code_challenge": challenge, "code_challenge_method": "S256", "scope": "tapestry",
        "resource": f"{srv['url']}/mcp"})

    def exchange(location):
        got = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)
        code, _, body = http(srv, "POST", "/token", {"Content-Type": "application/x-www-form-urlencoded"},
                             urllib.parse.urlencode({"grant_type": "authorization_code", "code": got["code"][0],
                                                     "redirect_uri": redirect, "client_id": client["client_id"],
                                                     "code_verifier": verifier, "resource": f"{srv['url']}/mcp"}))
        assert code == 200, body
        return json.loads(body)
    return ask, exchange


def test_a_key_comes_to_exist_only_when_the_accounts_person_approves_it(srv):
    _, session = owner_session(srv)
    before = srv["reg"].keys()
    ask, _ = ask_as(srv)
    _, _, request = approval_page(srv, session, ask)
    code, _, _ = http(srv, "POST", "/approve", {"Origin": srv["url"], "Content-Type": "application/x-www-form-urlencoded"},
                      urllib.parse.urlencode({"request": request, "decision": "approve", "mind": "will"}))
    assert code == 401
    code, h, _ = decide(srv, session, request, decision="decline", mind="will")
    back = urllib.parse.parse_qs(urllib.parse.urlsplit(h["Location"]).query)
    assert code == 302 and back["error"] == ["access_denied"] and "code" not in back
    assert srv["reg"].keys() == before


def test_an_approval_that_cant_be_completed_makes_no_key_and_gives_the_host_nothing(srv):
    _, session = owner_session(srv)
    before = srv["reg"].keys()
    ask, _ = ask_as(srv)
    _, _, request = approval_page(srv, session, ask)
    with sqlite3.connect(srv["home"] / "control.db") as db:
        db.execute("DROP TABLE oauth_codes")   # the code the host would exchange can't be kept
    code, h, _ = decide(srv, session, request, decision="approve", mind="will")
    assert code >= 400 and "Location" not in h
    assert srv["reg"].keys() == before
    assert "will" in [m["name"] for m in srv["reg"].minds(srv["owner"]["id"])]


def test_approving_a_key_for_a_new_mind_creates_that_mind_in_their_account(tmp_path, srv):
    who = connected(srv, tmp_path / "laptop", "Claude Code on laptop", mind="new", new_name="link")
    assert who["mind"] == "link" and "link" in [m["name"] for m in srv["reg"].minds(srv["owner"]["id"])]
    said = [e["what"] for e in srv["reg"].history(srv["owner"]["id"])]
    assert any("Created the mind 'link'" in w for w in said) and any(f"Approved key {who['id']}" in w for w in said)


def chosen(page):
    """The minds the approval page offers, and whether it has chosen each for the person."""
    import re
    return {value: "checked" in rest for value, rest in re.findall(r'name="mind" value="([^"]*)"([^>]*)>', page)}


def test_the_person_always_says_which_mind_however_few_they_own(srv):
    """docs/interfaces/SIGN_IN.md: none is chosen until they choose it."""
    _, session = sign_in(srv, github_id=7)
    for owned in ([], ["kestrel"], ["kestrel", "rook"]):
        ask, _ = ask_as(srv)
        _, page, request = approval_page(srv, session, ask)
        assert chosen(page) == {**{name: False for name in owned}, "new": False}
        code, h, _ = decide(srv, session, request, **submitted(page))
        assert code == 200 and "Location" not in h
        assert len(srv["reg"].keys()) == len(owned)
        decide(srv, session, request, mind="new", new_name="rook" if owned else "kestrel")


def test_two_keys_can_always_be_told_apart_by_where_they_run(srv):
    """docs/primitives/KEY.md: the person says whichever of the agent and machine the request leaves out."""
    _, session = owner_session(srv)
    ask, _ = ask_as(srv, "Claude Desktop")
    _, _, request = approval_page(srv, session, ask)
    code, h, _ = decide(srv, session, request, mind="will", runs_on=" ")
    assert code == 200 and "Location" not in h and srv["reg"].keys() == []
    decide(srv, session, request, mind="will", runs_on="the kitchen pi")
    ask, _ = ask_as(srv, "Claude Code on desk", software_id="tapestry")
    _, _, request = approval_page(srv, session, ask)
    decide(srv, session, request, mind="will", runs_on="")
    assert [k["name"] for k in srv["reg"].keys()] == ["Claude Desktop on the kitchen pi", "Claude Code on desk"]


def test_only_people_the_server_lets_in_can_sign_in(srv):
    """docs/interfaces/SIGN_IN.md: anyone else is told so, and no account is opened for them."""
    before = srv["reg"].accounts()
    code, session = sign_in(srv, github_id=666)
    assert code == 403 and session is None
    assert srv["reg"].accounts() == before


def test_the_approval_never_promises_more_is_remembered_than_the_host_can_send(srv):
    _, session = owner_session(srv)
    sends = lambda page: __import__("re").search(r'data-sends="(\w+)"', page)[1]
    assert sends(approval_page(srv, session, ask_as(srv, "Claude Code on laptop", software_id="tapestry")[0])[1]) \
        == "conversations"
    assert sends(approval_page(srv, session, ask_as(srv, "Claude Desktop")[0])[1]) == "tools"


def test_the_approval_says_whether_what_is_sent_goes_on_to_a_model(srv):
    """docs/interfaces/SIGN_IN.md: the approval says what will be sent, and whether it goes on to a model."""
    _, session = owner_session(srv)
    drawn = lambda: __import__("re").search(r'data-drawn="(\w+)"', approval_page(srv, session, ask_as(srv)[0])[1])[1]
    assert drawn() == "none"
    srv["app"].drawer = Drawer()
    assert drawn() == "claude"


def test_what_the_host_is_given_goes_to_the_host_alone(tmp_path, monkeypatch, srv, repo):
    """docs/interfaces/SIGN_IN.md and docs/primitives/KEY.md: the host holds a key, never the model."""
    _, session = owner_session(srv)
    ask, exchange = ask_as(srv)
    _, page, request = approval_page(srv, session, ask)
    code, h, answer = decide(srv, session, request, mind="will")
    tokens = exchange(h["Location"])
    code_given = urllib.parse.parse_qs(urllib.parse.urlsplit(h["Location"]).query)["code"][0]
    for secret in (code_given, tokens["access_token"], tokens["refresh_token"]):
        assert secret not in page and secret.encode() not in answer
    laptop = machine(tmp_path, monkeypatch, srv, "laptop")
    laptop()
    kept = held(tmp_path / "machine-laptop")
    shown = hook("SessionStart", session_id="s1", cwd=str(repo)) + json.dumps(tool(repo, "s1", "tapestry_recall", query="x"))
    assert kept["access_token"] not in shown and kept["refresh_token"] not in shown
    assert remote.config_file(tmp_path / "machine-laptop").stat().st_mode & 0o777 == 0o600


def test_a_request_lapses_unless_approved_in_time(srv):
    import sqlite3
    _, session = owner_session(srv)
    ask, _ = ask_as(srv)
    _, _, request = approval_page(srv, session, ask)
    with sqlite3.connect(srv["home"] / "control.db") as db:
        db.execute("UPDATE oauth_requests SET expires_at = 0")
    code, h, _ = decide(srv, session, request, mind="will")
    assert code == 400 and "Location" not in h and srv["reg"].keys() == []
    assert http(srv, "GET", f"/approve?request={request}", {"Cookie": f"{signin.SESSION_COOKIE}={session}"})[0] == 400


def test_another_sites_page_cant_approve_or_decline_for_the_person(srv):
    _, session = owner_session(srv)
    ask, _ = ask_as(srv)
    _, _, request = approval_page(srv, session, ask)
    for decision in ("approve", "decline"):
        code, h, _ = decide(srv, session, request, origin="https://elsewhere.example", decision=decision, mind="will")
        assert code == 403 and "Location" not in h
    assert srv["reg"].keys() == [] and srv["reg"].request(request)


def test_the_approval_shows_and_reaches_only_the_signed_in_persons_minds(srv):
    _, theirs = sign_in(srv, github_id=7)
    ask, _ = ask_as(srv)
    _, page, request = approval_page(srv, theirs, ask)
    assert 'value="ash"' not in page and 'value="will"' not in page
    code, h, again = decide(srv, theirs, request, mind="ash")
    assert code == 200 and "Location" not in h and srv["reg"].keys() == []


def test_an_agent_renews_its_key_without_the_person_and_only_until_it_is_revoked(tmp_path, monkeypatch, srv, repo):
    import sqlite3
    laptop = machine(tmp_path, monkeypatch, srv, "laptop")
    laptop()
    first = held(tmp_path / "machine-laptop")
    with sqlite3.connect(srv["home"] / "control.db") as db:
        db.execute("UPDATE oauth_tokens SET expires_at = 0 WHERE kind = 'access'")
    assert "MEMORY UNAVAILABLE" not in hook("SessionStart", session_id="s1", cwd=str(repo))
    renewed = held(tmp_path / "machine-laptop")
    assert renewed["refresh_token"] != first["refresh_token"] and srv["reg"].key_for(renewed["access_token"])
    srv["reg"].revoke(laptop.key["id"])
    with sqlite3.connect(srv["home"] / "control.db") as db:
        db.execute("UPDATE oauth_tokens SET expires_at = 0 WHERE kind = 'access'")
    assert hook("SessionStart", session_id="s2", cwd=str(repo)).startswith("[MEMORY UNAVAILABLE")


@pytest.fixture
def lost_renewal(tmp_path, srv):
    """A machine stopped after the server renewed its key and before it kept what it was given. Returns
    a function that renews again with what the machine still holds, and says how the server answered."""
    home = tmp_path / "machine"
    key = connected(srv, home, "Claude Code on laptop", mind="will")["id"]
    before = held(home)

    def renew():
        return http(srv, "POST", "/token", {"Content-Type": "application/x-www-form-urlencoded"},
                    urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": before["refresh_token"],
                                            "client_id": before["client_id"]}))
    assert renew()[0] == 200
    renew.key = key
    return renew


def test_a_renewal_a_machine_never_kept_can_be_made_again_for_a_short_time(srv, lost_renewal, monkeypatch):
    """docs/primitives/KEY.md: an agent running when nobody is there never needs the owner to approve it again."""
    now = time.time
    monkeypatch.setattr(time, "time", lambda: now() + 60)
    code, _, body = lost_renewal()
    assert code == 200 and bearer(srv, json.loads(body)["access_token"]) == 200
    monkeypatch.setattr(time, "time", lambda: now() + 150)   # counted from the first use, not the last
    assert lost_renewal()[0] == 400


def test_revoking_a_key_ends_a_spent_refresh_token_at_once(srv, lost_renewal):
    """docs/primitives/KEY.md: revoking a key takes effect on the next thing it tries."""
    srv["reg"].revoke(lost_renewal.key)
    assert lost_renewal()[0] == 400


def test_processes_that_find_a_key_run_out_together_renew_it_once(tmp_path, srv):
    """docs/primitives/KEY.md: an agent running when nobody is there never needs the owner to approve it again."""
    home = tmp_path / "machine"
    connected(srv, home, "Claude Code on laptop", mind="will")
    f = remote.config_file(home)
    f.write_text(json.dumps({**held(home), "expires_at": 0}))
    with ThreadPoolExecutor(4) as pool:
        tokens = set(pool.map(lambda _: SignIn(f).token(), range(4)))
    assert tokens == {held(home)["access_token"]} and bearer(srv, *tokens) == 200


def test_a_person_whose_browser_is_on_another_machine_pastes_back_where_it_ended(tmp_path, srv):
    """docs/interfaces/SIGN_IN.md: the browser can be on another machine than the agent."""
    _, session = owner_session(srv)
    out, into = os.pipe()
    said = []

    def land(address):
        os.write(into, b"http://127.0.0.1:1/callback?code=stolen&state=another\n" + address.encode() + b"\n")
        os.close(into)
    with os.fdopen(out) as pasted:
        who = remote.connect(tmp_path / "pi", srv["url"], "Claude Code on pi", pasted=pasted, said=said.append, wait=10,
                             browse=browser(srv, session, land=land, mind="ash"))
    assert who["mind"] == "ash" and remote.call(remote.configured(tmp_path / "pi"), "whoami", {}) == who
    assert "isn't the address" in said[-1]


def test_an_answer_to_another_request_never_connects_a_machine_or_stops_it_waiting(tmp_path, srv):
    """docs/interfaces/SIGN_IN.md: what the host is given is its own."""
    _, session = owner_session(srv)

    def land(address):
        forged = address.replace("state=", "state=x").replace("code=", "code=x")
        assert http(srv, "GET", forged)[0] == 404 and http(srv, "GET", address)[0] == 200
    who = remote.connect(tmp_path / "pi", srv["url"], "Claude Code on pi", said=lambda text: None, wait=10,
                         browse=browser(srv, session, land=land, mind="ash"))
    assert who["mind"] == "ash"


def test_two_agents_on_one_machine_ask_for_keys_that_can_be_told_apart(tmp_path, monkeypatch, srv):
    """docs/primitives/KEY.md: two keys can always be told apart."""
    import webbrowser
    _, session = owner_session(srv)
    monkeypatch.setattr(webbrowser, "open", browser(srv, session, mind="ash"))
    monkeypatch.delenv("TAPESTRY_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    for own in (".claude-ash", ".claude-wren"):
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / own))
        assert cli.main(["connect", srv["url"]]) == 0
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / ".hermes"))
    assert cli.main(["connect", srv["url"], "--hermes"]) == 0
    assert [k["name"].split(" on ")[0] for k in srv["reg"].keys()] == [
        "Claude Code (~/.claude-ash)", "Claude Code (~/.claude-wren)", "Hermes (~/.hermes)"]


def test_disconnecting_a_machine_revokes_its_key(tmp_path, monkeypatch, srv):
    """docs/interfaces/COMMANDS.md."""
    laptop = machine(tmp_path, monkeypatch, srv, "laptop")
    laptop()
    assert cli.main(["disconnect"]) == 0
    assert srv["reg"].key(laptop.key["id"]) is None and remote.configured(cc.home()) is None


def test_disconnecting_when_the_server_cant_be_told_says_the_key_still_stands(tmp_path, monkeypatch, capsys):
    """docs/interfaces/COMMANDS.md."""
    monkeypatch.setenv("TAPESTRY_HOME", str(tmp_path))
    remote.config_file(tmp_path).write_text(json.dumps(UNREACHABLE))
    assert cli.main(["disconnect"]) == 1
    said = capsys.readouterr().err
    assert "still stands" in said and f"sign in at {UNREACHABLE['url']}" in said
    assert remote.configured(tmp_path) is None


def test_the_sign_in_client_needs_nothing_but_the_standard_library():
    client = Path(__file__).parent.parent / "machine-signin"
    subprocess.run([sys.executable, "-I", "-S", "-c", f"import sys; sys.path.insert(0, {str(client)!r});"
                    " import machine_signin"], check=True)


def test_a_host_with_no_key_sends_the_person_to_sign_in_itself(tmp_path, monkeypatch, srv, repo):
    """docs/interfaces/HOOKS.md: connecting a host needs no command, and until the person approves,
    the session is one that can't reach its mind."""
    home = tmp_path / "new-machine"
    monkeypatch.setenv("TAPESTRY_HOME", str(home))
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_SERVER", srv["url"])
    asked = []
    monkeypatch.setattr(cc, "connect_in_background", asked.append)
    assert hook("SessionStart", session_id="s1", cwd=str(repo)).startswith("[MEMORY UNAVAILABLE")
    assert asked == [srv["url"]]
    assert hook("UserPromptSubmit", session_id="s1", cwd=str(repo), prompt="where does atlas deploy?").startswith(
        "[MEMORY UNAVAILABLE")
    assert not (home / "minds").exists()
    connected(srv, home, "Claude Code on new-machine", mind="will")
    assert "MEMORY UNAVAILABLE" not in hook("SessionStart", session_id="s2", cwd=str(repo))
    assert asked == [srv["url"]]


def test_any_mcp_host_reaches_the_tools_through_sign_in(srv):
    """docs/interfaces/HOOKS.md: any MCP host can connect to the tools directly, without hooks."""
    import anyio
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client
    _, session = owner_session(srv)
    ask, exchange = ask_as(srv)
    _, _, request = approval_page(srv, session, ask)
    _, h, _ = decide(srv, session, request, mind="ash")
    token = exchange(h["Location"])["access_token"]
    key = srv["reg"].key_for(token)

    async def use():
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http_, \
                Client(streamable_http_client(f"{srv['url']}/mcp", http_client=http_)) as client:
            names = {t.name for t in (await client.list_tools()).tools}
            saved = await client.call_tool("tapestry_note", {"content": "Sam keeps bees.", "source": "user", "topics": []})
            await client.call_tool("tapestry_recall", {"query": "Sam keeps bees?"})
            return names, json.loads(saved.content[0].text)
    names, saved = anyio.run(use)
    assert "tapestry_recall" in names and "saved" in saved
    ash = served(srv, "ash").mind
    assert ash.db.execute("SELECT via FROM evidence WHERE memory_id=?", (saved["saved"],)).fetchall() == [(key["id"],)]
    assert ash.db.execute("SELECT count(*) FROM episodes").fetchone()[0] == 0
    assert ash.db.execute("SELECT count(*) FROM recalled").fetchone()[0] == 0
    assert served(srv, "will").mind.db.execute("SELECT count(*) FROM memories").fetchone()[0] == 0
    assert http(srv, "POST", "/mcp", {"Content-Type": "application/json"}, b"{}")[0] == 401


def _through_hooks(srv, token, name, args):
    code, _, body = http(srv, "POST", "/v1/tool", {"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                         json.dumps({"session": "s1", "name": name, "arguments": args}))
    assert code == 200, body
    return json.loads(json.loads(body)["text"])


def _through_mcp(srv, token, name, args):
    import anyio
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    async def use():
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http_, \
                Client(streamable_http_client(f"{srv['url']}/mcp", http_client=http_)) as client:
            return json.loads((await client.call_tool(name, args)).content[0].text)
    return anyio.run(use)


@pytest.mark.parametrize("through", [_through_hooks, _through_mcp])
@pytest.mark.parametrize("read_only", [False, True])
def test_a_key_never_has_the_server_read_or_write_a_file(tmp_path, monkeypatch, srv, through, read_only):
    """docs/capabilities/SHARE.md: a knodule's file stays with whoever asks."""
    will = served(srv, "will").mind
    will.topic("garden", "The vegetable garden.")
    will.remember("Tomatoes go in the south bed.", source="user", topics=["garden"])
    token = machine(tmp_path, monkeypatch, srv, "laptop", read_only=read_only).token
    publish = {"action": "publish", "topic": "garden", "publisher": "Will", "confirmed": True}
    k = through(srv, token, "tapestry_knodule", publish)["knodule"]
    there, new = tmp_path / "there.json", tmp_path / "new.json"
    there.write_text(json.dumps({**k, "name": "herbs"}))
    before = there.read_bytes()
    for args in ({**publish, "path": str(new)}, {**publish, "path": str(there)}, {**publish, "follows": str(there)},
                 {"action": "mount", "path": str(there), "confirmed": True}):
        assert "error" in through(srv, token, "tapestry_knodule", args), args
    assert not new.exists() and there.read_bytes() == before
    assert "herbs" not in [t["name"] for t in will.topics()]


@pytest.mark.parametrize("on_a_server", [False, True])
@pytest.mark.parametrize("host", ["claude_code", "hermes"])
def test_an_agent_publishes_and_mounts_knodules_by_path_on_its_own_machine(
        tmp_path, monkeypatch, srv, repo, host, on_a_server):
    """docs/interfaces/TOOLS.md: the tools are the same in every host, wherever the mind is."""
    from tapestry.hosts import hermes
    from tests.test_hermes import toy_factory
    if host == "claude_code":
        if on_a_server:
            machine(tmp_path, monkeypatch, srv, "laptop")()
        else:
            monkeypatch.setenv("TAPESTRY_HOME", str(tmp_path / "local"))
            monkeypatch.setattr(cc, "open_mind", lambda cwd=None: Mind(tmp_path / "local.db", encode=toy_encode, model_tag="toy"))
        s = mcp_server.Server(cwd=str(repo), instance="none")
        def call(named, /, **args):
            out = s.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": named, "arguments": args}})
            return json.loads(out["result"]["content"][0]["text"])
        offered = s.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        takes = {t["name"]: set(t["inputSchema"]["properties"]) for t in offered}
    else:
        if on_a_server:
            p = hermes_on(tmp_path, srv, "pi")
        else:
            p = hermes.TapestryProvider(encoder_factory=toy_factory)
            p.initialize("h1", hermes_home=str(tmp_path / "hermes"), platform="cli")
        call = lambda named, /, **args: json.loads(p.handle_tool_call(named, args))
        takes = {t["name"]: set(t["parameters"]["properties"]) for t in p.get_tool_schemas()}
    assert {"path", "follows"} <= takes["tapestry_knodule"]
    call("tapestry_topics", action="describe", topic="garden", description="The vegetable garden.")
    call("tapestry_note", content="Tomatoes go in the south bed.", source="user", topics=["garden"])
    publish = {"action": "publish", "topic": "garden", "publisher": "Will", "name": "beds"}
    v1, v2 = tmp_path / "v1.json", tmp_path / "v2.json"
    assert call("tapestry_knodule", **publish, path=str(v1))["published"] is False and not v1.exists()
    assert call("tapestry_knodule", **publish, path=str(v1), confirmed=True)["path"] == str(v1)
    assert call("tapestry_knodule", **publish, path=str(v2), follows=str(v1), confirmed=True)["version"] == 2
    assert json.loads(v2.read_text())["follows"] == 1
    assert call("tapestry_knodule", action="mount", path=str(v1), confirmed=True)["mounted"] is True
    assert [k["name"] for k in call("tapestry_knodule")["knodules"]] == ["beds"]
    missing = str(tmp_path / "nowhere" / "k.json")
    for args in ({"action": "mount", "path": missing}, {**publish, "path": missing, "confirmed": True}):
        assert "error" in call("tapestry_knodule", **args)
    if host == "hermes":
        p.shutdown()


def _waiting(srv, name):
    s = served(srv, name)
    with s.lock:
        ep = s.mind.episode("s1", "atlas")
        ep.add_turn("t1", "user", "We use ruff for lint.")
        ep.end()
    return s


class Drawer:
    model = "fake"

    def draw(self, *, place, date, topics, known, turns):
        return {"facts": [{"content": text, "said_by": "user", "turns": [i], "topics": ["general"]}
                          for i, who, text in turns if who == "user"]}


def test_every_mind_on_the_server_is_drawn_with_the_model_whoever_runs_it_chose(srv):
    """docs/interfaces/JOBS.md: jobs run where the mind lives, with the model chosen there: by whoever
    runs the server, for every mind on it."""
    _, theirs = sign_in(srv, github_id=7)
    assert view(srv, "/api/minds", theirs, {"name": "notes"})[0] == 200
    theirs_row = srv["reg"].mind(srv["reg"].account_called("user7")["id"], "notes")
    srv["app"].drawer = Drawer()
    for s in (_waiting(srv, "will"), _waiting({**srv, "owner": {"id": theirs_row["account_id"]}}, "notes")):
        srv["app"].start_jobs(s)
        srv["app"]._jobs[s.id].join(30)
        assert [m["content"] for m in s.mind.memories(["general"])] == ["We use ruff for lint."]


def test_a_mind_on_a_server_is_drawn_from_while_its_conversation_goes_on(tmp_path, monkeypatch, srv):
    """docs/interfaces/JOBS.md: turns posted by any client, with no end ever posted, are drawn once quiet."""
    monkeypatch.setattr(episode, "QUIET", 0.2)
    srv["app"].drawer, srv["app"].background = Drawer(), True
    s = served(srv, "will")
    key = machine(tmp_path, monkeypatch, srv, "laptop").key
    code, out = srv["app"].handle_key(key, "turns", {"session": "s1", "turns": [
        {"key": "t1", "source": "user", "text": "We use ruff for lint.", "ts": time.time()}]})
    assert (code, out["added"]) == (200, 1)
    srv["app"]._jobs[s.id].join(30)
    assert [m["content"] for m in s.mind.memories(["general"])] == ["We use ruff for lint."]


def test_a_background_run_is_traced_under_the_request_that_started_it(srv, spans):
    from opentelemetry import trace
    srv["app"].drawer = Drawer()
    s = _waiting(srv, "will")
    with trace.get_tracer("test").start_as_current_span("end") as request:
        srv["app"].start_jobs(s)
    srv["app"]._jobs[s.id].join(30)
    run = spans("background work")
    assert run.parent.span_id == request.get_span_context().span_id
    assert spans("draw").parent.span_id == run.context.span_id


def test_background_work_that_fails_is_an_error_in_its_trace(srv, spans):
    from opentelemetry.trace import StatusCode

    class Failing(Drawer):
        def draw(self, **kw):
            raise RuntimeError("the API is down")
    srv["app"].drawer = Failing()
    s = _waiting(srv, "will")
    srv["app"].start_jobs(s)
    srv["app"]._jobs[s.id].join(30)
    run = spans("background work")
    assert run.status.status_code is StatusCode.ERROR and "the API is down" in run.status.description


def test_a_served_mind_with_conversations_waiting_says_who_chooses_a_model_for_the_server(srv):
    """docs/interfaces/JOBS.md: with no model chosen, the next session is told what is waiting and
    who chooses one."""
    _, session = owner_session(srv)
    _waiting(srv, "will")
    said = " ".join(view(srv, "/api/status?mind=will", session)[1]["notices"])
    assert "1 conversation is waiting" in said and "ANTHROPIC_API_KEY" in said and "draw-with" not in said
    srv["app"].drawer = Drawer()
    assert "waiting" not in " ".join(view(srv, "/api/status?mind=will", session)[1]["notices"])


def test_a_place_carries_its_knodules_to_a_served_mind_from_the_sessions_machine(tmp_path, monkeypatch, srv, repo):
    """docs/capabilities/SHARE.md: a knodule's file is read on the side of the session whose place carries it."""
    from tapestry import share
    from tapestry.knodule import FORMAT
    machine(tmp_path, monkeypatch, srv, "laptop")()
    (repo / ".tapestry" / "knodules").mkdir(parents=True)
    (repo / ".tapestry" / "knodules" / "style.json").write_text(json.dumps({
        "format": FORMAT, "name": "style", "description": "How atlas code is written.", "publisher": "the atlas team",
        "version": 1, "follows": None, "published_at": 1_000.0, "topics": [{"name": "", "description": "Style."}],
        "memories": [{"id": "a1", "content": "Atlas code uses tabs for indentation.", "volatility": None,
                      "topics": [""], "replaces": []}], "associations": []}))
    assert "Mounted style v1 from this place in atlas/style" in hook("SessionStart", session_id="s1", cwd=str(repo))
    assert [(k["name"], k["topic"]) for k in share.mounted(served(srv, "will").mind)] == [("style", "atlas/style")]
