"""Claude Code (and Agent SDK) adapter: hook handlers over one mind per user.

Claude Code has no agent identity, so the mind belongs to the user
(docs/interfaces/HOOKS.md). A session's place is the project it runs in, named
after the repository's root folder, and the session opens that topic. Hooks run
as short-lived processes, so this module holds no state between calls. The one
piece of session state, extra topics the agent opened, is kept beside the mind
(`tapestry.state`).

Moments:
    SessionStart      standing guidance, and recall for the session's place
    UserPromptSubmit  recall for the prompt, as additional context
    Stop / PreCompact / SessionEnd
                      add the transcript's new user and assistant text to the
                      session's episode, in a detached process so the session
                      never waits; SessionEnd also ends the episode and starts
                      background jobs
    PostToolUse       a write to Claude Code's own memory files is added to the
                      episode as something the agent wrote, after the transcript
                      so far, and facts are drawn from it like anything else
"""

from __future__ import annotations

import datetime as dt
import getpass
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Iterator

from tapestry import jobs, judge, remote, served, unrecorded
from tapestry.mind import Mind
from tapestry.state import State

TRIVIAL = re.compile(
    r"^(yes|no|ok|okay|sure|thanks|thank you|y|n|yep|nope|yeah|nah|hi|hey|hello|"
    r"continue|go ahead|do it|proceed|got it|cool|nice|great|done|next|lgtm|k|agreed)"
    r"[\s!?.,:;'\"~)(*]*$", re.IGNORECASE)
# Text Claude Code puts in the user role that the user didn't type.
_HARNESS_TEXT = re.compile(r"^\s*(<(system-reminder|command-name|command-message|command-args|"
                           r"local-command-stdout|local-command-stderr|local-command-caveat|"
                           r"task-notification|user-memory-input|bash-input|bash-stdout|bash-stderr)\b"
                           r"|\[Request interrupted)")
# What a session asks of its mind before its first turn (docs/capabilities/RECALL.md).
_FRONTMATTER = re.compile(r"\A---\s*\n.*?\n---\s*(\n|\Z)", re.DOTALL)
PLACE_QUERY = served.PLACE_QUERY


def home() -> Path:
    return Path(os.environ.get("TAPESTRY_HOME") or Path.home() / ".tapestry")


def owner() -> str:
    return os.environ.get("TAPESTRY_OWNER") or getpass.getuser()


def mind_path() -> Path:
    return home() / "minds" / f"{owner()}.db"


def state() -> State:
    """What is kept beside the mind on this machine."""
    return State(mind_path())


def ledger() -> unrecorded.Ledger:
    """Moments this host couldn't record, waiting to be shown to the agent. They are kept beside the
    mind they are missing from, or beside this machine's key when that mind is on a server."""
    return unrecorded.Ledger(home() / "state" / "unrecorded.jsonl") if server() else state().unrecorded


def project_topic(cwd: str | None) -> str | None:
    """The topic for the project containing `cwd`: its git root's folder name,
    lowercased to a valid topic name."""
    if not cwd:
        return None
    path = Path(cwd).resolve()
    if path == Path.home().resolve():
        return None
    for p in (path, *path.parents):
        if (p / ".git").exists():
            return _topic_name(p.name)
        if p == Path.home():
            break
    return _topic_name(path.name)


def _topic_name(folder: str) -> str | None:
    name = re.sub(r"[^a-z0-9._-]+", "-", folder.lower()).strip("-._")
    return name if name and name != "general" else None


def _project_root(cwd: str) -> Path:
    path = Path(cwd).resolve()
    for p in (path, *path.parents):
        if (p / ".git").exists():
            return p
    return path


STATE_KEPT = 30 * 86400   # what one session left behind is of no use to another, so it is cleared out


def _kept(folder: str, name: str) -> Path:
    """Where one session's or one running Claude Code's state is kept, by a name that is safe as a file's."""
    return home() / "state" / folder / hashlib.sha256(name.encode()).hexdigest()[:24]


def _keep(f: Path, text: str) -> None:
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    old = time.time() - STATE_KEPT
    for other in f.parent.iterdir():
        try:
            if other.stat().st_mtime < old:
                other.unlink()
        except OSError:
            pass


def open_topics(cwd: str | None, session: str | None = None) -> list[str]:
    """The project's topic, plus any the agent opened in this session. Topics are opened for a
    session (docs/primitives/TOPIC.md), so nothing opened in one is open in another, whether in
    the same folder or attached to another mind."""
    return state().open_topics.get(session, project_topic(cwd))


def save_open_topics(cwd: str | None, session: str | None, names: list[str]) -> None:
    state().open_topics.save(session, project_topic(cwd), names)


SERVER_OPTION = "CLAUDE_PLUGIN_OPTION_SERVER"


def server() -> dict | None:
    """The server this machine reaches its mind on, or None when the mind is on this machine. A
    server chosen in the plugin's settings that this machine holds no key for yet is one it can't
    reach until the person approves it (docs/interfaces/HOOKS.md)."""
    if srv := remote.configured(home()):
        return srv
    url = (os.environ.get(SERVER_OPTION) or _plugin_option("server")).strip().rstrip("/")
    return {"url": url, "why": f"this machine isn't approved on {url} yet: a page to approve it opens in the browser"
                               f" when a session starts (or run `tapestry connect {url}`)"} if url else None


def connect_in_background(url: str) -> None:
    """Start asking the server for a key, in a process of its own that opens the approval page
    and waits for the person. Only one waits at a time (`remote.connect`)."""
    subprocess.Popen([sys.executable, "-m", "tapestry.cli", "connect", url, "--quiet"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def place_description(cwd: str | None) -> str | None:
    proj = project_topic(cwd)
    return f"The {proj} project ({_project_root(cwd)})" if proj else None


def note_session(instance: str | None, session: str | None) -> None:
    """Record which session a running Claude Code is in now. Its tool server is started once
    and outlives a cleared or resumed session, so this is how it learns of the one it serves."""
    if instance and session:
        f = _kept("instances", instance)
        try:
            if f.read_text() == session:
                return
        except OSError:
            pass
        _keep(f, session)


def session_of(instance: str | None) -> str | None:
    """The session the hooks last saw a running Claude Code in, if they have seen it."""
    try:
        return (_kept("instances", instance).read_text().strip() or None) if instance else None
    except OSError:
        return None


def open_mind(cwd: str | None = None) -> Mind:
    from tapestry import embed
    path = mind_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    mind = Mind(path, encode=embed.Encoder(), model_tag=embed.MODEL_TAG)
    served.ensure_place(mind, project_topic(cwd), place_description(cwd))
    return mind


def _episode(mind: Mind, inp: dict):
    sid = inp.get("session_id")
    return mind.episode(sid, project_topic(inp.get("cwd"))) if sid else None


unavailable = served.unavailable


def _where(inp: dict) -> dict:
    """What the server needs to know of a session: which it is, and the place it happens in."""
    cwd = inp.get("cwd")
    return {"session": inp.get("session_id"), "place": project_topic(cwd),
            "place_description": place_description(cwd)}


def _context(event: str, text: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


# -- hook handlers -------------------------------------------------------------

def on_session_start(inp: dict) -> dict:
    cwd, session = inp.get("cwd"), inp.get("session_id")
    gaps = [unrecorded.notice(ledger().take())]
    srv = server()
    if srv:
        if "home" not in srv:
            connect_in_background(srv["url"])
        try:
            text = remote.call(srv, "session-start", _where(inp), timeout=25)["text"]
        except remote.Unreachable as e:
            return _context("SessionStart", unavailable(str(e)))
        gap = "\n".join(n for n in gaps if n)
        return _context("SessionStart", (gap + "\n\n" if gap else "") + text)
    opened = open_topics(cwd, session)
    try:
        mind = open_mind(cwd)
        try:
            text = served.session_start(
                mind, place=project_topic(cwd), opened=opened,
                attached=f"{owner()!r} ({mind_path()})",
                notices=[*gaps, jobs.behind_notice(state().behind.take()), jobs.waiting_notice(mind, jobs.draws(home()))])
        finally:
            mind.close()
    except Exception as e:
        return _context("SessionStart", unavailable(f"tapestry couldn't open ({type(e).__name__}: {e})"))
    return _context("SessionStart", text)


def on_prompt(inp: dict) -> dict | None:
    prompt = (inp.get("prompt") or "").strip()
    if not prompt or prompt.startswith("/") or TRIVIAL.match(prompt):
        return None
    gaps = [unrecorded.notice(ledger().take())]
    srv = server()
    if srv:
        try:
            text = remote.call(srv, "before-turn", {**_where(inp), "prompt": prompt}, timeout=20).get("text")
        except remote.Unreachable as e:
            gap = "\n".join(n for n in gaps if n)
            return _context("UserPromptSubmit", (gap + "\n" if gap else "") + unavailable(str(e)))
        gap = "\n".join(n for n in gaps if n)
        text = "\n".join(t for t in (gap, text) if t)
        return _context("UserPromptSubmit", text) if text else None
    gaps.append(jobs.behind_notice(state().behind.take()))
    try:
        mind = open_mind(inp.get("cwd"))
    except Exception as e:
        gap = "\n".join(n for n in gaps if n)
        return _context("UserPromptSubmit", (gap + "\n" if gap else "")
                        + unavailable(f"tapestry couldn't open ({type(e).__name__}: {e})"))
    try:
        text = served.before_turn(mind, session=inp.get("session_id"), place=project_topic(inp.get("cwd")),
                                  prompt=prompt, opened=open_topics(inp.get("cwd"), inp.get("session_id")),
                                  notices=gaps)
    finally:
        mind.close()
    return _context("UserPromptSubmit", text) if text else None


def on_transcript(inp: dict) -> None:
    """Stop, PreCompact, SessionEnd: add to the episode in the background; never block the session."""
    if inp.get("transcript_path") and not (server() and inp.get("hook_event_name") == "SessionEnd"):
        _detached("ingest", inp)
    return None


def _detached(what: str, inp: dict) -> None:
    """Run `tapestry ingest` (or, for a served mind at session end, ingest then end) in its own process."""
    path = inp.get("transcript_path") or ""
    log = home() / "logs" / "ingest.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a") as fh:
            subprocess.Popen([sys.executable, "-m", "tapestry.cli", "ingest", path,
                              "--cwd", inp.get("cwd") or "", "--session", inp.get("session_id") or "",
                              *(["--end"] if what == "end" else [])],
                             stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, start_new_session=True)
    except Exception as e:
        ledger().add(f"couldn't start recording {path} ({type(e).__name__}: {e})")


def on_session_end(inp: dict) -> None:
    """Record what is left, end the episode, then let background work start now that this
    session is over. Turns still being recorded are drawn by a later run."""
    on_transcript(inp)
    srv = server()
    if srv:
        # The server starts its own background work once the episode has ended. The
        # transcript is still being sent, so ending waits for that in the same process.
        _detached("end", inp)
        return None
    try:
        mind = open_mind(inp.get("cwd"))
        try:
            ep = _episode(mind, inp)
            if ep:
                ep.end()
        finally:
            mind.close()
    except Exception as e:
        state().behind.add(f"couldn't end the episode ({type(e).__name__}: {e})")
    try:
        _follow_current_setting()
        jobs.start(home() / "logs" / "jobs.log")
    except Exception as e:
        state().behind.add(f"couldn't start background work ({type(e).__name__}: {e})")
    return None


def _plugin_option(option: str) -> str:
    """One of the plugin's settings as it stands now in Claude Code's own settings, or "" when unset.
    The tool server, unlike a hook, isn't handed the settings, so this is how both see the same."""
    path = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "settings.json"
    try:
        configs = json.loads(path.read_text()).get("pluginConfigs") or {}
    except (OSError, ValueError, AttributeError):
        return ""
    for name, config in configs.items():
        if name.split("@")[0] == "tapestry" and isinstance(config, dict):
            chosen = (config.get("options") or {}).get(option)
            return chosen if isinstance(chosen, str) else ""
    return ""


def _follow_current_setting() -> None:
    """A hook carries the plugin settings its session started with, and the owner may have changed
    them since, to pause drawing say. Background work follows the setting as it is now, read from
    Claude Code's own settings, so a session left open from before can't act on an old choice."""
    if chosen := _plugin_option("judge"):
        os.environ[judge.PLUGIN_JUDGE] = chosen


def _is_host_memory(file_path: str) -> bool:
    p = Path(file_path)
    projects = Path.home() / ".claude" / "projects"
    return (p.suffix == ".md" and p.name != "MEMORY.md" and p.parent.name == "memory"
            and projects in p.parents)


def _note_body(content: str) -> str:
    """A memory file without its frontmatter: the name and metadata are Claude Code's
    bookkeeping, not something the agent said."""
    m = _FRONTMATTER.match(content)
    return content[m.end():].strip() if m else content.strip()


def on_tool_use(inp: dict) -> None:
    """A write to Claude Code's own memory files: the agent's notebook, added to the
    episode as something the agent wrote (docs/interfaces/HOOKS.md)."""
    fp = (inp.get("tool_input") or {}).get("file_path") or ""
    if not fp or not _is_host_memory(fp):
        return None
    try:
        body = _note_body(Path(fp).read_text())
    except OSError as e:
        ledger().add(f"couldn't read the memory file {fp} ({type(e).__name__}: {e})")
        return None
    if not body:
        return None
    session = inp.get("session_id")
    if not session:
        ledger().add(f"a write to {fp} had no session, so it couldn't be added to an episode")
        return None
    note = {"key": "cc-memory:" + hashlib.sha256(f"{session}\0{fp}\0{body}".encode()).hexdigest(),
            "source": "agent", "text": body, "ts": time.time()}
    srv = server()
    if srv:
        turns = (_transcript_turns(inp["transcript_path"]) if inp.get("transcript_path") else []) + [note]
        try:
            remote.call(srv, "turns", {**_where(inp), "turns": turns})
        except remote.Unreachable as e:
            ledger().add(f"a write to Claude Code's memory couldn't be added to the episode ({e})")
        return None
    mind = open_mind(inp.get("cwd"))
    try:
        ep = mind.episode(session, project_topic(inp.get("cwd")))
        if inp.get("transcript_path"):
            _add_transcript(ep, inp["transcript_path"])
        ep.add_turn("cc-memory:" + hashlib.sha256(f"{session}\0{fp}\0{body}".encode()).hexdigest(),
                    "agent", body)
    finally:
        mind.close()
    return None


HANDLERS = {
    "SessionStart": on_session_start,
    "UserPromptSubmit": on_prompt,
    "Stop": on_transcript,
    "PreCompact": on_transcript,
    "SessionEnd": on_session_end,
    "PostToolUse": on_tool_use,
}


def run_hook(stdin: str) -> str:
    """Handle one hook call. Returns what to print. Never raises into Claude Code."""
    try:
        inp = json.loads(stdin or "{}")
        note_session(os.environ.get("CLAUDE_PID"), inp.get("session_id"))
        out = HANDLERS.get(inp.get("hook_event_name", ""), lambda _: None)(inp)
        return json.dumps(out) if out else ""
    except Exception as e:
        event = "UserPromptSubmit"
        try:
            event = json.loads(stdin).get("hook_event_name") or event
        except Exception:
            pass
        if event in ("SessionStart", "UserPromptSubmit"):
            return json.dumps(_context(event, unavailable(f"{type(e).__name__}: {e}")))
        print(f"tapestry {event} hook failed: {type(e).__name__}: {e}", file=sys.stderr)
        return ""


# -- transcript ingestion -------------------------------------------------------

def _texts(content: Any) -> list[str]:
    if isinstance(content, str):
        return [content]
    out = []
    for block in content or []:
        if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
            out.append(block["text"])
    return out


def transcript_entries(path: str) -> Iterator[tuple[str, str, str, float]]:
    """(uuid, source, text, timestamp) for what the user typed and the assistant wrote.

    Subagent (sidechain) entries, tool traffic, meta entries, compaction summaries and
    text the harness injected into the user role are skipped: none of it is the user or
    the agent speaking. A summary sits in the user role but was written by a model, and
    the turns it summarizes are still in the transcript above it.
    """
    with open(path) as fh:
        for line in fh:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            kind = e.get("type")
            if (kind not in ("user", "assistant") or e.get("isSidechain") or e.get("isMeta")
                    or e.get("isCompactSummary")):
                continue
            text = "\n".join(t for t in _texts((e.get("message") or {}).get("content"))
                             if not _HARNESS_TEXT.match(t)).strip()
            if not text:
                continue
            try:
                ts = dt.datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).timestamp()
            except (KeyError, ValueError):
                ts = None
            yield e.get("uuid") or hashlib.sha256(line.encode()).hexdigest(), \
                ("user" if kind == "user" else "agent"), text, ts


def ingest(path: str, cwd: str | None, session: str | None, end: bool = False) -> dict:
    """Add what the user and the agent said to the session's episode. Never a memory:
    facts are drawn from the episode later (docs/primitives/EPISODE.md)."""
    if not session:
        raise ValueError(f"no session id for {path}; an episode belongs to a session")
    srv = server()
    if srv:
        where = {"session": session, "place": project_topic(cwd), "place_description": place_description(cwd)}
        turns = _transcript_turns(path) if path else []
        stats = {"added": 0, "already": 0}
        for i in range(0, max(len(turns), 1), 200):
            got = remote.call(srv, "turns", {**where, "turns": turns[i:i + 200]}, timeout=60)
            stats = {k: stats[k] + got.get(k, 0) for k in stats}
        if end:
            remote.call(srv, "end", where)
        return stats
    mind = open_mind(cwd)
    try:
        return _add_transcript(mind.episode(session, project_topic(cwd)), path)
    finally:
        mind.close()


def _transcript_turns(path: str) -> list[dict]:
    return [{"key": f"cc:{uuid}", "source": source, "text": text, "ts": ts}
            for uuid, source, text, ts in transcript_entries(path)]


def _add_transcript(ep, path: str) -> dict:
    stats = {"added": 0, "already": 0}
    for uuid, source, text, ts in transcript_entries(path):
        stats["added" if ep.add_turn(f"cc:{uuid}", source, text, ts) else "already"] += 1
    return stats
