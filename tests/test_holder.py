"""The process that holds a mind on this machine, with real processes (docs/interfaces/HOOKS.md)."""

from __future__ import annotations

import fcntl
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tapestry import embed, holder, local, remote
from tapestry.hosts import claude_code as cc
from tapestry.mind import Mind
from tapestry.moment import Where
from tapestry.state import State
from tests.test_mind import toy_encode

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def nobody_holds_a_mind():
    """Here the process is what is tested, so nothing stands in for it."""


@pytest.fixture
def here(tmp_path, monkeypatch):
    """A Claude Code of its own, whose hooks run as processes, and whose holder is stopped after."""
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "CLAUDE_CONFIG_DIR": str(tmp_path / "claude"),
           "TAPESTRY_OWNER": "tester", "TAPESTRY_MODEL_DIR": str(embed.default_model_dir()), "TAPESTRY_HOLD_FOR": "60"}
    monkeypatch.setattr(os, "environ", os.environ.copy())
    os.environ.clear()
    os.environ.update(env)
    project = tmp_path / "atlas"
    (project / ".git").mkdir(parents=True)

    class H:
        path, state, home = cc.mind_path(), cc.state(), cc.home()

        def hook(self, event, session="s1", env=None, **given):
            """What the hook put into context, or None."""
            out = subprocess.run([sys.executable, "-m", "tapestry.cli", "hook"], text=True, capture_output=True, timeout=60,
                                 env={**os.environ, **(env or {})}, input=json.dumps({
                                     "hook_event_name": event, "session_id": session, "cwd": str(project), **given}))
            assert out.returncode == 0, out.stderr
            return json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"] if out.stdout else None

        def say(self, text, session="s1", **kw):
            """One turn of the agent's, handed over by a Stop hook."""
            t = tmp_path / f"{session}.jsonl"
            with open(t, "a") as fh:
                fh.write(json.dumps({"type": "assistant", "uuid": text, "timestamp": "2026-12-01T10:00:00Z",
                                     "message": {"content": text}}) + "\n")
            self.hook("Stop", session=session, transcript_path=str(t), **kw)

        def ask(self, what="tool", timeout=20.0, **body):
            return local.call(local.mind(self.path), what, {**Where("s1", "atlas").body(), **body}, timeout=timeout)

        def note(self, text):
            out = json.loads(self.ask(name="tapestry_note", arguments={"content": text, "source": "user"})["text"])
            assert "error" not in out, out

        def rows(self, sql):
            mind = Mind.reading(self.path, encode=None, model_tag="")
            try:
                return [r[0] for r in mind.db.execute(sql)]
            finally:
                mind.close()

        def said(self):
            return self.rows("SELECT text FROM turns ORDER BY rowid") if self.path.exists() else []

        @property
        def pid(self):
            return local.holding(self.state.holder)

        def held(self):
            """How many times a process has taken hold of the mind."""
            return self.state.holder_log.read_text().count(" holding ")

    h = H()
    yield h
    if h.pid and alive(h.pid):
        os.kill(h.pid, signal.SIGCONT)
        os.kill(h.pid, signal.SIGTERM)
        eventually(lambda: not alive(h.pid))


def alive(pid):
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        if sys.platform == "linux":
            return False
        return subprocess.run(["ps", "-p", str(pid)], capture_output=True).returncode == 0
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


def eventually(true, wait=20.0):
    until = time.monotonic() + wait
    while not true():
        assert time.monotonic() < until, "it never came true"
        time.sleep(0.02)


def test_sessions_that_start_at_once_share_one_process_and_none_is_left_unanswered(here):
    with ThreadPoolExecutor(8) as at_once:
        started = list(at_once.map(lambda n: here.hook("SessionStart", session=f"s{n}"), range(8)))
    assert all("attached to the mind 'tester'" in s and "UNAVAILABLE" not in s for s in started)
    assert here.held() == 1 and alive(here.pid)


def test_it_stops_once_unused_leaving_nothing_and_the_next_hook_starts_another(here):
    os.environ["TAPESTRY_HOLD_FOR"] = "0.5"
    here.hook("SessionStart")
    first = here.pid
    eventually(lambda: not alive(first))
    assert not (here.state.holder / "socket").exists()
    assert "UNAVAILABLE" not in here.hook("SessionStart") and here.pid != first


def test_what_is_asked_just_as_it_stops_is_done_once(here):
    os.environ["TAPESTRY_HOLD_FOR"] = "0.02"
    said = [f"Sam moved hive {n}." for n in range(32)]
    with ThreadPoolExecutor(2) as at_once:
        for n in range(0, len(said), 2):
            list(at_once.map(here.note, said[n:n + 2]))
            time.sleep(0.015 + 0.0005 * n)      # from just before it lets go to just after
    assert sorted(here.rows("SELECT content FROM memories")) == sorted(said)
    assert here.held() > 3


def test_a_holder_that_was_killed_is_replaced_and_what_it_left_is_in_nobodys_way(here):
    here.hook("SessionStart")
    first = here.pid
    os.kill(first, signal.SIGKILL)
    eventually(lambda: not alive(first))
    assert (here.state.holder / "socket").exists()
    with ThreadPoolExecutor(4) as at_once:
        assert all("UNAVAILABLE" not in s for s in at_once.map(lambda n: here.hook("SessionStart", session=f"s{n}"), range(4)))
    assert here.pid != first and here.held() == 2


def _runtime(data, name):
    """A runtime as bin/tapestry builds one, whose Python is this one."""
    (data / f"runtime-{name}" / "bin").mkdir(parents=True)
    python = data / f"runtime-{name}" / "bin" / "python"
    python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    python.chmod(0o755)
    return data / f"runtime-{name}"


def _in_use(runtime):
    with open(runtime / "in-use", "a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def test_an_update_replaces_it_without_losing_what_is_said_meanwhile(here, tmp_path, monkeypatch):
    data = tmp_path / "data"
    old, new = _runtime(data, "old"), _runtime(data, "new")
    (data / "built-from").write_text("old\n")
    # A tool server started before the update goes on naming the runtime it runs from.
    os.environ["TAPESTRY_RUNTIME_LOCK"] = str(old / "in-use")
    here.note("Sam keeps bees.")
    first = here.pid
    assert _in_use(old)
    (data / "built-from").write_text("new\n")
    said, until = [], time.monotonic() + 30
    while alive(first) or len(said) < 40:
        said.append(f"Hive {len(said)} is by the harbour.")
        here.note(said[-1])
        time.sleep(0.02)
        assert time.monotonic() < until, "the old one never let go"
    here.note("Priya paints clocks.")
    assert here.pid != first and here.held() == 2
    assert _in_use(new) and not _in_use(old)     # so the launcher can delete the old one
    assert sorted(here.rows("SELECT content FROM memories")) == sorted(["Sam keeps bees.", *said, "Priya paints clocks."])


def test_only_this_user_can_reach_it_and_never_over_a_network(here):
    here.hook("SessionStart")
    folder = here.state.holder
    assert folder.stat().st_mode & 0o777 == 0o700 and (folder / "socket").stat().st_mode & 0o777 == 0o600
    if sys.platform == "linux":
        ours = {os.readlink(f) for f in Path(f"/proc/{here.pid}/fd").iterdir() if f.is_symlink()}
        nets = [Path(f"/proc/{here.pid}/net/{n}") for n in ("tcp", "tcp6", "udp", "udp6")]
        inet = {f"socket:[{line.split()[9]}]" for n in nets if n.exists() for line in n.read_text().splitlines()[1:]}
        assert any(f.startswith("socket:") for f in ours) and not ours & inet


def test_nothing_is_asked_where_others_could_answer(here):
    here.hook("SessionStart")
    here.state.holder.chmod(0o755)
    shown = here.hook("UserPromptSubmit", prompt="Who keeps the bees?")
    assert "MEMORY UNAVAILABLE" in shown and "others on this machine could answer" in shown


def test_a_mind_whose_path_is_too_long_for_a_socket_is_reached_all_the_same(here, tmp_path):
    os.environ["CLAUDE_CONFIG_DIR"] = str(tmp_path / ("deep" * 20) / ("deeper" * 10))
    here.path, here.state = cc.mind_path(), cc.state()
    assert len(str(here.state.holder)) > 108
    assert "attached to the mind" in here.hook("SessionStart")
    assert "UNAVAILABLE" not in here.hook("SessionStart") and here.held() == 1


def test_while_the_mind_cant_be_opened_sessions_are_told_and_their_turns_are_kept_until_it_can(here, tmp_path):
    model = tmp_path / "model"
    model.mkdir()
    real, os.environ["TAPESTRY_MODEL_DIR"] = Path(os.environ["TAPESTRY_MODEL_DIR"]), str(model)
    assert "MEMORY UNAVAILABLE" in here.hook("SessionStart") and "missing model.onnx" in here.hook("SessionStart")
    here.say("We use ruff for lint.")
    eventually(lambda: "MEMORY IS BEHIND: 1 turn" in (here.hook("UserPromptSubmit", prompt="What do we lint with?") or ""))
    assert here.said() == []
    for f in ("tokenizer.json", "model.onnx"):
        (model / f).symlink_to(real / f)
    here.hook("UserPromptSubmit", prompt="What do we lint with?")
    eventually(lambda: here.said() == ["We use ruff for lint."])
    eventually(lambda: "BEHIND" not in (here.hook("UserPromptSubmit", prompt="What do we lint with?") or ""))


def test_a_holder_that_cant_start_is_told_with_the_reason_and_loses_nothing(here):
    here.state.folder.mkdir(parents=True)
    here.state.holder.write_text("in the way")
    here.say("We use ruff for lint.")
    eventually(lambda: "MEMORY IS BEHIND: 1 turn" in (here.hook("UserPromptSubmit", prompt="What do we lint with?") or ""))
    assert "MEMORY UNAVAILABLE" in here.hook("SessionStart")
    here.state.holder.unlink()
    here.hook("SessionStart")
    eventually(lambda: here.said() == ["We use ruff for lint."])

    here.state.holder.joinpath("socket").unlink()     # it finds itself unreachable, and lets go
    first = here.pid
    eventually(lambda: not alive(first))
    os.environ["TAPESTRY_HOLD_FOR"] = "soon"          # what the next one can't start with
    assert "could not convert string to float: 'soon'" in here.hook("SessionStart")


def test_one_that_hangs_is_named_so_it_can_be_stopped(here):
    here.hook("SessionStart")
    os.kill(here.pid, signal.SIGSTOP)
    with pytest.raises(remote.Unreachable, match=f"pid {here.pid}.* isn't answering"):
        here.ask("before-turn", timeout=0.5, prompt="Who keeps the bees?")


def test_a_tool_that_got_no_answer_never_says_nothing_was_done(here):
    """It may have been done, so an agent told otherwise would do it twice."""
    here.state.holder.mkdir(mode=0o700, parents=True)
    with socket.socket(socket.AF_UNIX) as listening, local.short(here.state.holder) as at:
        listening.bind(str(at / "socket"))
        listening.listen()

        def dies():
            line, _ = listening.accept()
            line.sendall(local.GREETING)
            line.recv(1 << 20)
            line.close()
        threading.Thread(target=dies, daemon=True).start()
        out = json.loads(cc.reached().tool(Where("s1"), "tapestry_note", {"content": "Sam keeps bees."}))
    assert "isn't known" in out["error"] and "nothing was" not in out["error"]


def test_background_work_is_a_process_of_its_own_with_the_settings_of_the_session_it_is_for(here):
    """docs/interfaces/JOBS.md: the choice as it stands decides, not the one of whoever started the holder."""
    here.hook("SessionStart")
    log = here.home / "logs" / "jobs.log"
    here.hook("SessionEnd")
    eventually(lambda: log.exists() and "no model chosen" in log.read_text())
    here.hook("SessionEnd", session="s2", env={"CLAUDE_PLUGIN_OPTION_JUDGE": "gpt"})
    eventually(lambda: "set to an unknown one, 'gpt'" in log.read_text())
    assert here.held() == 1


def test_a_mind_whose_file_was_replaced_is_the_new_one(here, tmp_path):
    here.note("Sam keeps bees.")
    fresh = tmp_path / "fresh.db"
    mind = Mind(fresh, encode=embed.Encoder(), model_tag=embed.MODEL_TAG)
    mind.remember("Priya paints clocks.", source="user")
    mind.close()
    for beside in ("-wal", "-shm"):
        Path(f"{here.path}{beside}").unlink(missing_ok=True)
    fresh.replace(here.path)
    found = json.loads(here.ask(name="tapestry_recall", arguments={"query": "Who paints clocks?"})["text"])["memories"]
    assert "Priya paints clocks" in found and "Sam" not in found
    assert here.held() == 1


def test_a_long_request_holds_up_no_other(tmp_path):
    held = holder.Held(tmp_path / "m.db", lambda: Mind(tmp_path / "m.db", encode=toy_encode, model_tag="toy"),
                       lambda mind, env: None)

    def topics():
        with held.mind() as mind:
            return mind.topics()
    with ThreadPoolExecutor(1) as meanwhile:
        with held.mind() as long:
            assert meanwhile.submit(topics).result(timeout=10) == []
        with held.mind() as again:
            assert again is long      # still open, for whoever comes next
    held.close()
