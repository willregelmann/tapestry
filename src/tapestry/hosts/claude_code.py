"""Claude Code (and Agent SDK) adapter: its hooks as calls to the one mind its agent's sessions share.

An agent is the configuration directory its Claude Code runs with (docs/interfaces/HOOKS.md), and
its mind, its sign-in and what is kept beside them follow from that directory. A session's place is
the project it runs in, named after the repository's main checkout, whichever worktree the session is in,
and the session opens that topic.
Hooks run as short-lived processes, so this module holds no state between calls, and imports what
takes time to load only where it is used. A mind on this machine is held between them by a process of
its own (`hold`). Where the mind is, and what happens when it can't be reached, is `tapestry.reach`'s.

Moments:
    SessionStart      mounts and opens the knodules the project carries, then standing
                      guidance and recall for the session's place
    UserPromptSubmit  recall for the prompt, as additional context
    Stop / PreCompact / SessionEnd
                      add the transcript's new user and assistant text to the
                      session's episode, in a detached process so the session
                      never waits, and is drawn from once it goes quiet;
                      SessionEnd then ends the episode, which lets background work
                      start at once
    PostToolUse       a write to Claude Code's own memory files is added to the
                      episode as something the agent wrote, and words an MCP tool's
                      result says it carries as whoever said them, after the
                      transcript so far
"""

from __future__ import annotations

import datetime as dt
import functools
import getpass
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import time
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping

from tapestry import local, reach, remote, said, unrecorded
from tapestry.moment import Where, unavailable
from tapestry.reach import There
from tapestry.state import State

if TYPE_CHECKING:
    from tapestry.draw import Drawer
    from tapestry.mind import Mind
    from tapestry.served import Attached

# Where a project keeps the knodules it carries, and names those kept elsewhere (docs/interfaces/HOOKS.md).
KNODULES = Path(".tapestry") / "knodules"
NAMED_KNODULES = Path(".tapestry") / "knodules.toml"

TRIVIAL = re.compile(
    r"^(yes|no|ok|okay|sure|thanks|thank you|y|n|yep|nope|yeah|nah|hi|hey|hello|"
    r"continue|go ahead|do it|proceed|got it|cool|nice|great|done|next|lgtm|k|agreed)"
    r"[\s!?.,:;'\"~)(*]*$", re.IGNORECASE)
# Text Claude Code puts in the user role that the user didn't type.
_HARNESS_TEXT = re.compile(r"^\s*(<(system-reminder|command-name|command-message|command-args|"
                           r"local-command-stdout|local-command-stderr|local-command-caveat|"
                           r"task-notification|user-memory-input|bash-input|bash-stdout|bash-stderr)\b"
                           r"|\[Request interrupted)")
_EVENT = re.compile(r"<event>(.*?)</event>", re.DOTALL)   # what a monitor printed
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
    """The topic for the project containing `cwd`: the folder name of its repository's main
    checkout, lowercased to a valid topic name."""
    if not cwd:
        return None
    path = Path(cwd).resolve()
    if path == Path.home().resolve():
        return None
    for p in (path, *path.parents):
        if (p / ".git").exists():
            return _topic_name(_main_checkout(p).name.removesuffix(".git"))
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


def _main_checkout(root: Path) -> Path:
    """The checkout that the one at `root` is a worktree of, or `root` itself. A worktree's `.git` is a
    file naming its own folder in the repository, and `commondir` there leads to the repository
    (https://git-scm.com/docs/gitrepository-layout). A submodule has no `commondir`: it is a
    repository of its own. One whose worktrees have no main checkout is the repository's folder."""
    try:
        own = root / (root / ".git").read_text().removeprefix("gitdir:").strip()
        shared = (own / (own / "commondir").read_text().strip()).resolve()
    except (OSError, ValueError):
        return root
    return shared.parent if shared.name.startswith(".") else shared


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
    return f"The {proj} project ({_main_checkout(_project_root(cwd))})" if proj else None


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


def open_mind(cwd: str | None = None, *, encode: Any = None) -> Mind:
    from tapestry import embed, served
    from tapestry.mind import Mind
    path = mind_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    mind = Mind(path, encode=encode or embed.Encoder(), model_tag=embed.MODEL_TAG)
    served.ensure_place(mind, project_topic(cwd), place_description(cwd))
    return mind


def _attach(mind: Mind, env: Mapping[str, str]) -> Attached:
    """The mind as a session whose environment is `env` uses it."""
    from tapestry import jobs
    from tapestry.served import Attached
    return Attached(mind, state(), name=f"{owner()!r} ({mind_path()})", draws=lambda: jobs.draws(lambda: drawer(env)),
                    start_jobs=lambda when_quiet: jobs.start(home() / "logs" / "jobs.log", when_quiet=when_quiet, env=env))


def hold() -> int:
    """Hold this machine's mind open for the hooks and tools of every session (`tapestry.holder`)."""
    from tapestry import holder

    @functools.cache
    def encoder():
        from tapestry import embed
        return embed.Encoder()
    return holder.hold(mind_path(), lambda: open_mind(encode=encoder()), _attach)


def reached(*, in_background: bool = False) -> There:
    """This machine's way to the mind its sessions are attached to. What is held for it is sent by a
    process of its own, unless this one is already in the background."""
    later = reach.now if in_background else lambda send: _detached("send")
    if srv := server():
        return There(srv, home(), later=later)
    return There(local.mind(mind_path()), home(), later=later, missed=state().unrecorded)


def carried(cwd: str | None) -> list[dict]:
    """The knodules the project containing `cwd` carries, in files of its own or named in a repository
    elsewhere, read here, as share.from_place takes them."""
    if not project_topic(cwd):
        return []
    from tapestry import knodule_git
    root = _project_root(cwd)
    files = []
    for f in sorted((root / KNODULES).glob("*.json")):
        try:
            files.append({"path": str(f.relative_to(root)), "knodule": json.loads(f.read_text())})
        except (OSError, ValueError) as e:
            files.append({"path": str(f.relative_to(root)), "error": f"it can't be read ({e})"})
    return files + knodule_git.carried(root / NAMED_KNODULES, home() / "knodules")


def where(cwd: str | None, session: str | None) -> Where:
    return Where(session=session, place=project_topic(cwd), place_description=place_description(cwd))


def _where(inp: dict) -> Where:
    return where(inp.get("cwd"), inp.get("session_id"))


def _context(event: str, text: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": said.unmarked(text)}}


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
        return _context("SessionStart", mind.session_start(replace(_where(inp), carries=tuple(carried(inp.get("cwd"))))))


def on_prompt(inp: dict) -> dict | None:
    prompt = (inp.get("prompt") or "").strip()
    if not prompt or prompt.startswith("/"):
        return None
    # The hook isn't told who sent the prompt, only given it.
    prompt = said.heard(_printed(prompt), None if _HARNESS_TEXT.match(prompt) else "user")
    if TRIVIAL.match(prompt):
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


def _plugin_option(option: str, env: Mapping[str, str] | None = None) -> str:
    """One of the plugin's settings as it stands now, or "" when unset. Claude Code hands a hook the
    settings its session started with, and other processes none, so what its user settings say now
    comes first: a session left open can't act on a choice the owner has since changed. `env` is the
    environment of the session it is asked for, when that isn't this process's. The format is
    https://code.claude.com/docs/en/settings-reference#pluginconfigs."""
    try:
        configs = json.loads((config_dir() / "settings.json").read_text())["pluginConfigs"]
        chosen = next(c["options"][option] for plugin, c in configs.items() if plugin.split("@")[0] == "tapestry")
    except (OSError, ValueError, LookupError, TypeError, AttributeError, StopIteration):
        chosen = (os.environ if env is None else env).get(f"CLAUDE_PLUGIN_OPTION_{option.upper()}", "")
    return str(chosen).strip()


NO_CHOICE = "auto"   # a plugin setting with options has to have a value, and this one means nobody chose


def chosen_in_settings(env: Mapping[str, str] | None = None) -> str | None:
    """The model the plugin's settings say to draw with, or None when they leave it open."""
    chosen = _plugin_option("judge", env)
    return None if chosen in ("", NO_CHOICE) else chosen


def drawer(env: Mapping[str, str] | None = None) -> Drawer | None:
    """What draws facts for this Claude Code's mind: what the plugin's settings say, or else what
    `tapestry draw-with` chose, which is for everyone else."""
    from tapestry import draw
    return draw.drawer(chosen_in_settings(env) or draw.choice(home()))


def _is_host_memory(file_path: str) -> bool:
    p = Path(file_path)
    return (p.suffix == ".md" and p.name != "MEMORY.md" and p.parent.name == "memory"
            and config_dir() / "projects" in p.parents)


def _note_body(content: str) -> str:
    """A memory file without its frontmatter: the name and metadata are Claude Code's
    bookkeeping, not something the agent said."""
    m = _FRONTMATTER.match(content)
    return content[m.end():].strip() if m else content.strip()


def _written(inp: dict) -> list[dict]:
    """What a write to Claude Code's own memory files said: the agent's notebook, so something the
    agent wrote."""
    fp = (inp.get("tool_input") or {}).get("file_path") or ""
    if not fp or not _is_host_memory(fp):
        return []
    try:
        body = _note_body(Path(fp).read_text())
    except OSError as e:
        ledger().add(f"couldn't read the memory file {fp} ({type(e).__name__}: {e})")
        return []
    key = "cc-memory:" + hashlib.sha256(f"{inp.get('session_id')}\0{fp}\0{body}".encode()).hexdigest()
    return [{"key": key, "source": "agent", "text": body}] if body else []


def _carried(inp: dict) -> list[dict]:
    """The words a tool from an MCP server says its result carries (docs/interfaces/SAID.md)."""
    if not inp.get("mcp_server"):
        return []
    try:
        return said.carried(inp.get("tool_response"), call=str(inp.get("tool_use_id")))
    except said.Unclear as e:
        ledger().add(f"{inp.get('tool_name')}: {e}; they weren't recorded")
        return []


def on_tool_use(inp: dict) -> dict | None:
    """What was said through a tool, added to the episode after what the transcript holds so far, and
    what others said in it recalled on (docs/interfaces/HOOKS.md)."""
    carried = _carried(inp)
    new = [*_written(inp), *carried]
    if not new:
        return None
    if not inp.get("session_id"):
        ledger().add(f"what was said through {inp.get('tool_name')} had no session, so it couldn't be added to an episode")
        return None
    now = time.time()
    with closing(reached()) as mind:
        _add(mind, _where(inp), inp.get("transcript_path"), *({**t, "ts": now} for t in new))
        # The agent's own words are in its context, and came from what it had in mind.
        words = [t["text"] for t in carried if t["source"] != "agent" and not TRIVIAL.match(t["text"])]
        text = mind.heard(_where(inp), words).text if words else ""
    return _context("PostToolUse", text) if text else None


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


def _printed(text: str) -> str:
    """A prompt with what a monitor printed as it printed it: Claude Code escapes that before it puts it
    in the notification."""
    return _EVENT.sub(lambda m: html.unescape(m[1]), text)


def _put_before(e: dict, key: str) -> list[dict]:
    """What an entry put before the agent, as the turns in it. The user role says nothing about who
    spoke: a program, another session and Claude Code itself prompt in it too. Only a prompt known
    to come from the user's own hand is the user's, and one from nobody known is someone's. What
    Claude Code or a hook wrote is nobody's words, though it can hold marked ones."""
    put = e.get("attachment") or {**e, "prompt": (e.get("message") or {}).get("content")}
    if put.get("type") == "hook_additional_context":
        return said.marked("\n".join(put.get("content") or []), None, key=key)
    if put.get("type") not in ("user", "queued_command"):
        return []
    origin, texts = put.get("origin") or {}, _texts(put.get("prompt"))
    if origin.get("kind") == "peer":
        # Claude Code wraps another session's message in instructions of its own.
        return said.marked(str(origin.get("body") or ""), said.someone(origin.get("name")), key=key)
    if put.get("promptSource") == "system" or origin.get("kind") == "task-notification":
        return said.marked(_printed("\n".join(texts)), None, key=key)
    if put.get("isMeta"):
        return []
    return said.marked("\n".join(t for t in texts if not _HARNESS_TEXT.match(t)),
                       "user" if origin.get("kind") == "human" else said.SOMEONE, key=key)


def transcript_turns(path: str) -> list[dict]:
    """What was said to the agent and what it wrote, oldest first, each once.

    Subagent (sidechain) entries, tool traffic and compaction summaries are skipped: none of it is
    anyone speaking here. A summary sits in the user role but was written by a model, and the turns
    it summarizes are still in the transcript above it. A prompt that reached the agent while it was
    working is an attachment, not a user entry.
    """
    turns: dict[str, dict] = {}
    with open(path) as fh:
        for line in fh:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("isSidechain") or e.get("isCompactSummary"):
                continue
            key = f"cc:{e.get('uuid') or hashlib.sha256(line.encode()).hexdigest()}"
            if e.get("type") == "assistant":
                text = "\n".join(_texts((e.get("message") or {}).get("content"))).strip()
                new = [{"key": key, "source": "agent", "text": text}] if text else []
            elif e.get("type") in ("user", "attachment"):
                new = _put_before(e, key)
            else:
                continue
            try:
                ts = dt.datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).timestamp()
            except (KeyError, ValueError):
                ts = None
            for t in new:
                turns.setdefault(t["key"], {**t, "ts": ts})
    return list(turns.values())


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
    turns = transcript_turns(path) if path else []
    read = _kept("read", at.session)
    last = read.read_text() if read.is_file() else None
    new = turns[next((i + 1 for i, t in enumerate(turns) if t["key"] == last), 0):]
    if (new or notes) and mind.turns(at, [*new, *notes]) and new:
        _keep(read, new[-1]["key"])
    return len(new)
