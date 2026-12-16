"""Claude Code (and Agent SDK) adapter: its hooks as calls to the one mind its agent's sessions share.

An agent is the configuration directory its Claude Code runs with (docs/interfaces/HOOKS.md), and
its mind, its sign-in and what is kept beside them follow from that directory. A session's place is
the project it runs in, named after the repository's root folder, and the session opens that topic.
Hooks run as short-lived processes, so this module holds no state between calls. Where the mind is,
and what happens when it can't be reached, is `tapestry.reach`'s.

Moments:
    SessionStart      standing guidance, and recall for the session's place
    UserPromptSubmit  recall for the prompt, as additional context
    Stop / PreCompact / SessionEnd
                      add the transcript's new user and assistant text to the
                      session's episode, in a detached process so the session
                      never waits, and is drawn from once it goes quiet;
                      SessionEnd then ends the episode, which lets background work
                      start at once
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
from contextlib import closing
from pathlib import Path
from typing import Any, Iterator

from tapestry import draw, jobs, reach, remote, served, unrecorded
from tapestry.mind import Mind
from tapestry.reach import Here, There
from tapestry.served import Attached, Where, unavailable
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
_FRONTMATTER = re.compile(r"\A---\s*\n.*?\n---\s*(\n|\Z)", re.DOTALL)


def config_dir() -> Path:
    """The configuration directory this Claude Code runs with, which names the agent."""
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def home() -> Path:
    """Where the agent's mind, its sign-in and what is kept beside them are: where Claude Code puts its
    own `.claude.json`, in the directory CLAUDE_CONFIG_DIR names, or in the user's home."""
    return Path(os.environ.get("TAPESTRY_HOME")
                or Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home()) / ".tapestry")


def owner() -> str:
    return os.environ.get("TAPESTRY_OWNER") or getpass.getuser()


def mind_path() -> Path:
    return home() / "minds" / f"{owner()}.db"


def state() -> State:
    """What is kept beside the mind on this machine."""
    return State(mind_path())


def ledger() -> unrecorded.Ledger:
    """Moments this host couldn't record, waiting to be shown to the agent."""
    return reached().unrecorded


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


def server() -> dict | None:
    """The server this machine reaches its mind on, or None when the mind is on this machine. A
    server chosen in the plugin's settings that this machine holds no key for yet is one it can't
    reach until the person approves it (docs/interfaces/HOOKS.md)."""
    if srv := remote.configured(home()):
        return srv
    url = _plugin_option("server").rstrip("/")
    return {"url": url, "why": f"this machine isn't approved on {url} yet: a page to approve it opens in the browser"
                               f" when a session starts (or run `tapestry connect {url}`, with `--no-browser` when"
                               " the browser is on another machine)"} if url else None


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


def _attach(mind: Mind) -> Attached:
    return Attached(mind, state(), name=f"{owner()!r} ({mind_path()})", draws=lambda: jobs.draws(drawer),
                    start_jobs=_start_jobs)


def reached(*, in_background: bool = False) -> reach.Reach:
    """This machine's way to the mind its sessions are attached to. What is held for a server is sent
    by a process of its own, unless this one is already in the background."""
    if srv := server():
        return There(srv, home(), later=reach.now if in_background else lambda send: _detached("send"))
    return Here(open_mind, _attach, state())


def where(cwd: str | None, session: str | None) -> Where:
    return Where(session=session, place=project_topic(cwd), place_description=place_description(cwd))


def _where(inp: dict) -> Where:
    return where(inp.get("cwd"), inp.get("session_id"))


def _context(event: str, text: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


def _detached(*argv: str) -> None:
    """Run one tapestry command in a process of its own, so the session never waits for it."""
    log = home() / "logs" / "ingest.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a") as fh:
        subprocess.Popen([sys.executable, "-m", "tapestry.cli", *argv],
                         stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, start_new_session=True)


# -- hook handlers -------------------------------------------------------------

def on_session_start(inp: dict) -> dict:
    srv = server()
    if srv and "home" not in srv:
        connect_in_background(srv["url"])
    with closing(reached()) as mind:
        return _context("SessionStart", mind.session_start(_where(inp)))


def on_prompt(inp: dict) -> dict | None:
    prompt = (inp.get("prompt") or "").strip()
    if not prompt or prompt.startswith("/") or TRIVIAL.match(prompt):
        return None
    with closing(reached()) as mind:
        text = mind.before_turn(_where(inp), prompt).text
    return _context("UserPromptSubmit", text) if text else None


def on_transcript(inp: dict) -> None:
    """Stop and PreCompact: add what is new in the transcript, without the session waiting."""
    if inp.get("transcript_path"):
        _ingest_in_background(inp)


def on_session_end(inp: dict) -> None:
    """Add what is left, then end the episode. One process does both, in that order."""
    if inp.get("session_id"):
        _ingest_in_background(inp, "--end")


def _ingest_in_background(inp: dict, *extra: str) -> None:
    path = inp.get("transcript_path") or ""
    try:
        _detached("ingest", path, "--cwd", inp.get("cwd") or "", "--session", inp.get("session_id") or "", *extra)
    except Exception as e:
        ledger().add(f"couldn't start recording {path} ({type(e).__name__}: {e})")


def _plugin_option(option: str) -> str:
    """One of the plugin's settings as it stands now, or "" when unset. Claude Code hands a hook the
    settings its session started with, and other processes none, so what its user settings say now
    comes first: a session left open can't act on a choice the owner has since changed. The format is
    https://code.claude.com/docs/en/settings-reference#pluginconfigs."""
    try:
        configs = json.loads((config_dir() / "settings.json").read_text())["pluginConfigs"]
        chosen = next(c["options"][option] for plugin, c in configs.items() if plugin.split("@")[0] == "tapestry")
    except (OSError, ValueError, LookupError, TypeError, AttributeError, StopIteration):
        chosen = os.environ.get(f"CLAUDE_PLUGIN_OPTION_{option.upper()}", "")
    return str(chosen).strip()


def _start_jobs(when_quiet: bool) -> None:
    jobs.start(home() / "logs" / "jobs.log", when_quiet=when_quiet)


NO_CHOICE = "auto"   # a plugin setting with options has to have a value, and this one means nobody chose


def chosen_in_settings() -> str | None:
    """The model the plugin's settings say to draw with, or None when they leave it open."""
    chosen = _plugin_option("judge")
    return None if chosen in ("", NO_CHOICE) else chosen


def drawer() -> draw.Drawer | None:
    """What draws facts for this Claude Code's mind: what the plugin's settings say, or else what
    `tapestry draw-with` chose, which is for everyone else."""
    return draw.drawer(chosen_in_settings() or draw.choice(home()))


def _is_host_memory(file_path: str) -> bool:
    p = Path(file_path)
    return (p.suffix == ".md" and p.name != "MEMORY.md" and p.parent.name == "memory"
            and config_dir() / "projects" in p.parents)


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
    with closing(reached()) as mind:
        _add(mind, _where(inp), inp.get("transcript_path"), note)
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


def ingest(path: str, cwd: str | None, session: str | None, end: bool = False) -> int:
    """Add what the user and the agent said since the transcript was last read to the session's
    episode, and end it when the session is over. Never a memory: facts are drawn from the episode
    later (docs/primitives/EPISODE.md). Returns how many turns were new."""
    if not session:
        raise ValueError(f"no session id for {path}; an episode belongs to a session")
    with closing(reached(in_background=True)) as mind:
        try:
            return _add(mind, where(cwd, session), path)
        finally:
            if end:
                mind.end(where(cwd, session))


def _add(mind: reach.Reach, at: Where, path: str | None, *notes: dict) -> int:
    """Add the part of the transcript not yet read, then any notes. How far it was read moves on only
    once the turns are kept, so what couldn't be is read again next time."""
    turns = [{"key": f"cc:{uuid}", "source": source, "text": text, "ts": ts}
             for uuid, source, text, ts in (transcript_entries(path) if path else [])]
    read = _kept("read", at.session)
    last = read.read_text() if read.is_file() else None
    new = turns[next((i + 1 for i, t in enumerate(turns) if t["key"] == last), 0):]
    if (new or notes) and mind.turns(at, [*new, *notes]) and new:
        _keep(read, new[-1]["key"])
    return len(new)
