"""Starting the viewer in the background, as /tapestry:view does (docs/interfaces/VIEWER.md)."""

import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

from tapestry.mind import Mind
from tests.test_mind import toy_encode


def _view(*args):
    return subprocess.run([sys.executable, "-m", "tapestry.cli", "view", "--detach", "--no-browser", *args],
                          capture_output=True, text=True, timeout=60)


def _get(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_a_viewer_started_in_the_background_says_where_it_is_and_stops_once_unused(tmp_path):
    path = tmp_path / "m.db"
    m = Mind(path, encode=toy_encode, model_tag="toy")
    m.remember("Sam keeps bees.", source="user")
    m.close()
    started = _view("--mind", str(path), "--idle", "3")
    assert started.returncode == 0, started.stdout + started.stderr
    url = re.search(r"http://127\.0\.0\.1:\d+/\?t=\S+", started.stdout).group(0)
    status, body = _get(url.replace("/?", "/api/memories?topics=general&"))
    assert status == 200 and json.loads(body)["memories"][0]["content"] == "Sam keeps bees."
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            _get(url.replace("/?", "/api/nothing?"))   # a request that is refused still counts as use
        except (urllib.error.URLError, ConnectionError):
            break
        time.sleep(4)                                  # longer than the idle limit, so it goes
    else:
        raise AssertionError("the viewer kept running after it was no longer used")


def test_a_viewer_that_cant_start_in_the_background_says_why(tmp_path):
    started = _view("--mind", str(tmp_path / "missing.db"))
    assert started.returncode == 1 and "there is no mind at" in started.stdout
    assert not (tmp_path / "missing.db").exists()


# -- a mind on a server -----------------------------------------------------------------------------

SERVER = "https://memory.example"


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """A machine that still holds a mind of its own, whatever server it is connected to."""
    home = tmp_path / "home"
    monkeypatch.setenv("TAPESTRY_HOME", str(home))
    monkeypatch.setenv("TAPESTRY_OWNER", "tester")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_SERVER", raising=False)
    (home / "minds").mkdir(parents=True)
    Mind(home / "minds" / "tester.db", encode=toy_encode, model_tag="toy").close()
    return home


def _connected(home):
    (home / "remote.json").write_text(json.dumps({
        "url": SERVER, "mind": "sam & co", "mind_id": "m_1", "access": "write", "client_id": "c",
        "token_endpoint": f"{SERVER}/token", "resource": f"{SERVER}/mcp", "access_token": "a", "refresh_token": "r",
        "expires_at": 4102444800}))


def test_the_viewer_of_a_mind_on_a_server_is_the_servers_and_never_shows_one_left_here(machine):
    _connected(machine)
    shown = _view()
    assert shown.returncode == 0 and f"{SERVER}/?mind=sam+%26+co" in shown.stdout
    assert "127.0.0.1" not in shown.stdout


def test_a_mind_on_this_machine_can_still_be_viewed_by_name_when_connected_to_a_server(machine):
    _connected(machine)
    shown = _view("--mind", str(machine / "minds" / "tester.db"), "--idle", "1")
    assert "http://127.0.0.1" in shown.stdout and SERVER not in shown.stdout


def test_a_server_that_hasnt_approved_this_machine_is_said_and_no_other_mind_is_shown(machine, monkeypatch):
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_SERVER", SERVER)
    shown = _view()
    assert shown.returncode == 1 and "isn't approved" in shown.stdout and "127.0.0.1" not in shown.stdout


def test_a_mind_on_this_machine_is_viewed_here_when_there_is_no_server(machine):
    assert "http://127.0.0.1" in _view("--idle", "1").stdout
