"""Hermes Agent adapter: tapestry as a Hermes MemoryProvider.

Installed as a pip entry point (group ``hermes_agent.memory_providers``), so
Hermes finds it without a plugin directory and without mnemonic's 8KB
admission-token trap. Select it with ``memory.provider: tapestry``.

This module translates Hermes' lifecycle into tapestry moments
(docs/interfaces/HOOKS.md) and contains no memory logic. Hermes quirks
it absorbs so the core never has to:

- Hermes swallows prefetch exceptions, so a failed recall would look like
  "nothing relevant". Every failure here becomes a visible marker instead.
- Hermes' sanitize_context() deletes <memory-context> tags and "[System note:"
  spans from provider output, including inside memory content. The core keeps
  content verbatim; this adapter neutralizes those sequences on the way out.
- Tool schemas use "parameters" (Hermes ignores "input_schema").
- sync_turn must not block, so writes go through a background writer.
- Hermes has no scheduler of its own for Tapestry, so the session-end hook starts
  background jobs the same way Claude Code's does.

Where the mind is, in `$HERMES_HOME/tapestry/mind.db` or on a server this Hermes is connected to
(`tapestry connect URL --hermes`), and what happens when it can't be reached, is `tapestry.reach`'s.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import queue
import re
import sqlite3
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from tapestry import draw, guide, jobs, knodule_files, remote, render, said
from tapestry.mind import Mind
from tapestry.reach import Here, Reach, There
from tapestry.moment import Where
from tapestry.served import Attached
from tapestry.state import State

logger = logging.getLogger(__name__)

try:  # inside Hermes
    from agent.memory_provider import MemoryProvider as _Base
    from agent.memory_provider import RecallStatus, is_trivial_prompt, spawn_context_thread
except Exception:  # standalone tests
    _Base = object
    RecallStatus = None

    def is_trivial_prompt(text):
        return not (text or "").strip() or (text or "").strip().startswith("/")

    def spawn_context_thread(target, *, name, daemon=True, args=(), kwargs=None):
        return threading.Thread(target=target, args=args, kwargs=kwargs or {}, name=name,
                                daemon=daemon)



_FENCE = re.compile(r"<(\s*)(/?)(\s*)memory-context", re.IGNORECASE)
_NOTE = re.compile(r"\[System note:", re.IGNORECASE)


def fence_safe(text: str) -> str:
    """Neutralize what Hermes' sanitizer would delete from memory content.

    Its patterns allow only whitespace between "<" and "memory-context", so a
    backtick breaks every one while the text stays readable. Applied at render
    time, on the only path out to Hermes, never to stored content.
    """
    text = said.unmarked(text)
    return _NOTE.sub("[System-note:", _FENCE.sub(lambda m: f"<`{m.group(2)}memory-context", text))


EncoderFactory = Callable[[], tuple[Callable, str]]

# Hermes spills any memory-prefetch result over hooks.output_spill.max_chars (default 10,000) to
# a file and injects only its first and last 500 characters, so a 10.1k recall lands as ~1k: one
# memory and a pointer nobody opens. On ha-pi that was 63% of recall turns (2026-10-08). Rendering
# to a budget under the cap keeps whole memories in rank order instead. The margin covers
# fence_safe's added characters and the "didn't fit" line.
PREFETCH_BUDGET = render.PROMPT_BUDGET


_ENCODER_LOCK = threading.Lock()
_ENCODER: Optional[tuple[Callable, str]] = None


def _default_encoder() -> tuple[Callable, str]:
    """One encoder per process, shared by every provider.

    Hermes builds a provider per agent, and a gateway builds agents per session,
    cron run and resume. Each ONNX session costs ~30MB resident on aarch64; one
    per provider grew a Raspberry Pi gateway past its RAM in a day. Encoding is
    stateless, so sharing is safe.
    """
    global _ENCODER
    with _ENCODER_LOCK:
        if _ENCODER is None:
            from tapestry import embed
            _ENCODER = (embed.Encoder(), embed.MODEL_TAG)
        return _ENCODER


class _Writer:
    """One thread that adds what was said to a mind on this machine, in the order it was said."""

    def __init__(self) -> None:
        self._jobs: "queue.Queue[Callable[[], Any]]" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    def __call__(self, job: Callable[[], Any]) -> None:
        self._jobs.put(job)
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = spawn_context_thread(self._loop, name="tapestry-writer")
                self._thread.start()

    def settle(self, timeout: float = 30.0) -> bool:
        """Wait until everything given before this call has been done."""
        if self._thread is None or not self._thread.is_alive():
            return True
        done = threading.Event()
        self._jobs.put(done.set)
        return done.wait(timeout)

    def _loop(self) -> None:
        while True:
            self._jobs.get()()


class _Sender:
    """One thread that sends what is held for a server whenever there is something new, and tries
    again a little later when it couldn't be sent."""

    RETRY = 60.0

    def __init__(self) -> None:
        self._send: Callable[[], Any] = lambda: None
        self._wake, self._idle = threading.Event(), threading.Event()
        self._idle.set()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    def __call__(self, send: Callable[[], Any]) -> None:
        with self._lock:
            self._send = send
            if self._thread is None or not self._thread.is_alive():
                self._thread = spawn_context_thread(self._loop, name="tapestry-sender")
                self._thread.start()
            self._idle.clear()
            self._wake.set()

    def settle(self, timeout: float = 10.0) -> bool:
        """Wait until a send has run since the last was asked for."""
        return self._idle.wait(timeout)

    def _loop(self) -> None:
        while True:
            self._wake.wait(self.RETRY)
            with self._lock:
                self._wake.clear()
                send = self._send
            send()
            with self._lock:
                if not self._wake.is_set():
                    self._idle.set()


# What should exist once per mind per process: the way to it, with its one connection, and its one
# background thread. Hermes builds a provider per agent, and the gateway builds agents per session,
# per cron run and again on resume after cache eviction, which drops the old agent without calling
# shutdown(). When each provider owned its own connections, writer thread and encoder, those piled up
# for the life of the process: on ha-pi the gateway went from ~400MB to past 1.4GB RSS plus full swap
# in 14 hours and the Pi hung. Shared, a provider costs a few small objects, however many Hermes
# creates or forgets.
_REACHED: Dict[tuple, tuple[Reach, "_Writer | _Sender"]] = {}
_REACHED_LOCK = threading.Lock()


def _reached(home: Path, encoder_factory: EncoderFactory) -> tuple[Reach, "_Writer | _Sender"]:
    """The way to this Hermes' mind, kept in `home` or on the server `home` holds a key to."""
    server = remote.configured(home)
    db = home / "mind.db"
    key = (str(home.resolve()), server["url"] if server else encoder_factory)
    with _REACHED_LOCK:
        if key not in _REACHED:
            if server:
                later: _Writer | _Sender = _Sender()
                way: Reach = There(server, home, later=later)
            else:
                state = State(db)
                def open_mind() -> Mind:
                    home.mkdir(parents=True, exist_ok=True)
                    encode, tag = encoder_factory()
                    return Mind(db, encode=encode, model_tag=tag)
                later = _Writer()
                way = Here(open_mind, lambda mind: Attached(
                    mind, state, name=f"at {db}", draws=lambda: jobs.draws(_drawer),
                    start_jobs=lambda when_quiet: jobs.start(
                        state.folder / "jobs.log", "--mind", str(db), when_quiet=when_quiet)), state, later=later)
            _REACHED[key] = way, later
        return _REACHED[key]


TOOLS = knodule_files.SCHEMAS


def _config_home() -> Path:
    """Where `tapestry draw-with` keeps the owner's choice of model when no Claude Code configuration
    directory is named."""
    return Path(os.environ.get("TAPESTRY_HOME") or Path.home() / ".tapestry")


def _drawer() -> draw.Drawer | None:
    return draw.drawer(draw.choice(_config_home()))


class TapestryProvider(_Base):
    """Tapestry for Hermes: one mind per Hermes profile."""

    def __init__(self, encoder_factory: EncoderFactory | None = None) -> None:
        self._encoder_factory = encoder_factory or _default_encoder
        self._home: Optional[Path] = None
        self._mind: Optional[Reach] = None
        self._later: "_Writer | _Sender | None" = None
        self._session_id = ""
        self._write_mode = True
        self._unavailable = ""
        self._last_count = 0
        self._notes: list[tuple[str, str]] = []  # (session, note) written since the last turn

    def _where(self, session_id: str = "") -> Where:
        # A Hermes session has no place, so its hints are about the mind as a whole.
        return Where(session=session_id or self._session_id or None, records=self._write_mode)

    # -- identity -----------------------------------------------------------

    @property
    def name(self) -> str:
        return "tapestry"

    def _hermes_home(self) -> Path:
        return Path(self._home or os.environ.get("HERMES_HOME") or Path.home() / ".hermes")

    def is_available(self) -> bool:
        """Dependencies and model files present, and no corrupt mind to open. A Hermes connected
        to a server needs neither: whether it can be reached is said in each session."""
        if remote.configured(self._hermes_home() / "tapestry"):
            return True
        try:
            import numpy  # noqa: F401
            import onnxruntime  # noqa: F401
            import tokenizers  # noqa: F401
        except ImportError as e:
            self._unavailable = f"missing dependency {e.name}; pip install tapestry into Hermes' venv"
            return False
        if self._encoder_factory is _default_encoder:
            from tapestry import embed
            d = embed.default_model_dir()
            for f in ("model.onnx", "tokenizer.json"):
                if not (d / f).is_file():
                    self._unavailable = f"missing {f} in {d}; set TAPESTRY_MODEL_DIR"
                    return False
        db = self._hermes_home() / "tapestry" / "mind.db"
        if db.is_file():
            try:
                probe = sqlite3.connect(str(db))
                try:
                    ok = probe.execute("PRAGMA quick_check").fetchone()[0]
                finally:
                    probe.close()
                if ok != "ok":
                    self._unavailable = f"{db} failed its integrity check: {ok}"
                    return False
            except Exception as e:
                self._unavailable = f"{db} could not be opened: {e}"
                return False
        return True

    def unavailable_reason(self) -> str:
        return self._unavailable

    # -- lifecycle ----------------------------------------------------------

    def initialize(self, session_id: str, **kwargs) -> None:
        self._session_id = session_id or ""
        self._home = Path(kwargs.get("hermes_home") or self._hermes_home())
        # Only the primary agent writes; subagents, cron and flush contexts read.
        self._write_mode = kwargs.get("agent_context", "primary") == "primary"
        self._mind, self._later = _reached(self._home / "tapestry", self._encoder_factory)
        try:
            self._mind.prepare()
        except Exception as e:
            logger.warning("tapestry initialize failed (surfacing on every recall): %s", e)
            try:
                with open(self._home / "tapestry-initfail.log", "a") as fh:
                    fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} pid={os.getpid()}\n"
                             f"{traceback.format_exc()}\n")
            except Exception:
                pass

    def shutdown(self) -> None:
        """Make this provider's writes durable, then let go of the mind.

        The way to it stays open: it is shared with every other provider on the same mind in this
        process, and is reclaimed when the process ends.
        """
        if self._later is not None and self._write_mode and not self._later.settle():
            logger.warning("tapestry shutdown: what was said hadn't all been added or sent in time")
        self._mind = self._later = None

    def system_prompt_block(self) -> str:
        return fence_safe(self._mind.session_start(self._where())) if self._mind else guide.GUIDE

    # -- recall -------------------------------------------------------------

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        self._last_count = 0
        if is_trivial_prompt(query) or self._mind is None:
            return ""
        shown = self._mind.before_turn(self._where(session_id), said.heard(query, "user"))
        self._last_count = shown.highlights
        return fence_safe(shown.text)

    def recall_status(self):
        if RecallStatus is None or not self._last_count:
            return None
        return RecallStatus(provider_label="tapestry", count=self._last_count)

    # -- remember -----------------------------------------------------------

    def sync_turn(self, user_content: str, assistant_content: str, *, session_id: str = "",
                  messages: Optional[List[Dict[str, Any]]] = None,
                  turn_author: Optional[Dict[str, Any]] = None) -> None:
        """Add both sides of a turn to the session's episode, never as memories: facts are
        drawn from the episode later (docs/primitives/EPISODE.md). A Hermes session has no
        place (docs/interfaces/HOOKS.md)."""
        sid, now = session_id or self._session_id, time.time()
        if not sid or self._mind is None:
            return
        author = turn_author or {}
        prompt = said.marked(user_content or "", said.someone(author.get("name")) if author.get("is_bot") else "user",
                             key=f"hermes:{sid}:{now!r}:user")
        self._add(now + 2e-3, {sid: [
            *({**t, "ts": now} for t in prompt),
            {"key": f"hermes:{sid}:{now!r}:agent", "source": "agent", "text": assistant_content or "", "ts": now + 1e-3}]})

    def _add(self, at: float, turns: Dict[str, list[dict]]) -> None:
        """Add turns to their sessions' episodes, then the notes Hermes' memory took since the last
        ones, each after the turn it came from."""
        notes, self._notes = self._notes, []
        for i, (sid, note) in enumerate(notes):
            turns.setdefault(sid, []).append(
                {"key": "hermes-memory:" + hashlib.sha256(f"{sid}\0{note}".encode()).hexdigest(),
                 "source": "agent", "text": note, "ts": at + i * 1e-4})
        for sid, new in turns.items():
            self._mind.turns(self._where(sid), new)

    def on_session_end(self, messages: Optional[List[Dict[str, Any]]] = None, **kwargs) -> None:
        """Add what is left and end the episode, which lets background work start."""
        if self._mind is None or not self._session_id:
            return
        self._add(time.time(), {})
        self._mind.end(self._where())
        self._later.settle()

    def on_memory_write(self, action: str, target: str, content: str,
                        metadata: Optional[Dict[str, Any]] = None) -> None:
        """Hermes' built-in memory is the agent's own notebook: what it writes there is
        something the agent wrote, drawn from like anything else it said
        (docs/interfaces/HOOKS.md)."""
        sid = (metadata or {}).get("session_id") or self._session_id
        if action in ("add", "replace") and content and content.strip() and sid:
            self._notes.append((sid, content.strip()))

    # -- tools --------------------------------------------------------------

    def get_tool_schemas(self) -> List[Dict[str, Any]]:
        return TOOLS

    def handle_tool_call(self, tool_name: str, args: Dict[str, Any], **kwargs) -> str:
        if self._mind is None:
            return json.dumps({"error": "tapestry isn't running; nothing was searched or saved"})
        where = self._where()
        return fence_safe(knodule_files.call(lambda name, args: self._mind.tool(where, name, args), tool_name, args))
