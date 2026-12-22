"""How a host reaches the mind its sessions are attached to (docs/interfaces/HOOKS.md).

A host turns each of its hooks into one of five calls, and makes them the same way wherever the
mind is. One long-lived process holds a mind, and `There` asks it: a Tapestry server, or the process
that holds a mind kept on this machine (`tapestry.holder`). `Here` is for a host that is itself such
a process, as Hermes is, with the mind open and the model loaded for as long as it runs. None of them
raises because the mind can't be reached. Recall and the tools say so in what they return, and what
was said is kept, on disk until whoever holds the mind can be reached, or reported as lost.

    session_start(where)            what a session starts with
    before_turn(where, prompt)      recall for a prompt
    heard(where, words)             recall for what a tool brought
    turns(where, turns)             add what was said to the session's episode; False when it wasn't kept
    end(where)                      end the episode, and let background work start
    tool(where, name, args)         one tool call

and `send()` delivers anything still held. `prepare()` does ahead of time what the first call would.

What was said is added, and sent, by `later`: `now` when the caller can wait, or the host's own way
of not making a session wait.
"""

from __future__ import annotations

import json
import logging
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator, Union

from tapestry import remote, unrecorded
from tapestry.moment import Shown, Where, start_without, unavailable
from tapestry.state import State

if TYPE_CHECKING:
    from tapestry.mind import Mind
    from tapestry.served import Attached

logger = logging.getLogger(__name__)

Later = Callable[[Callable[[], Any]], Any]


def now(job: Callable[[], Any]) -> Any:
    return job()


class Here:
    """A mind held by this process, opened when it is first needed and used by one caller at a time."""

    def __init__(self, open_mind: Callable[[], Mind], attach: Callable[[Mind], Attached], state: State,
                 later: Later = now) -> None:
        self._open, self._attach, self._later = open_mind, attach, later
        self._mind: Mind | None = None
        self._lock = threading.RLock()
        self.unrecorded = state.unrecorded

    @contextmanager
    def attached(self) -> Iterator[Attached]:
        with self._lock:
            if self._mind is None:
                self._mind = self._open()
            yield self._attach(self._mind)

    def prepare(self) -> None:
        """Open the mind now, so that what stops it is known before a session needs it. Raises."""
        with self.attached():
            pass

    def close(self) -> None:
        with self._lock:
            if self._mind is not None:
                self._mind.close()
                self._mind = None

    def session_start(self, where: Where) -> str:
        try:
            with self.attached() as a:
                return a.session_start(where)
        except Exception as e:
            return start_without(_shut(e))

    def before_turn(self, where: Where, prompt: str) -> Shown:
        try:
            with self.attached() as a:
                return a.before_turn(where, prompt)
        except Exception as e:
            return Shown(unavailable(_shut(e)))

    def heard(self, where: Where, words: list[str]) -> Shown:
        try:
            with self.attached() as a:
                return a.heard(where, words)
        except Exception as e:
            return Shown(unavailable(_shut(e)))

    def tool(self, where: Where, name: str, args: dict | None) -> str:
        try:
            with self.attached() as a:
                return a.tool(where, name, args)
        except Exception as e:
            return json.dumps({"error": f"{_shut(e)}; nothing was searched or saved"})

    def turns(self, where: Where, turns: list[dict]) -> bool:
        return self._write(where, "what was said", lambda a: a.turns(where, turns))

    def end(self, where: Where) -> None:
        self._write(where, "the end of the session", lambda a: a.end(where))

    def send(self) -> None:
        """Nothing is held for a mind on this machine."""

    def _write(self, where: Where, what: str, write: Callable[[Attached], Any]) -> bool:
        if not where.records:
            return True
        def job() -> bool:
            try:
                with self.attached() as a:
                    write(a)
                return True
            except Exception as e:   # it already happened, so the agent is told
                logger.exception("%s couldn't be recorded", what)
                self.unrecorded.add(f"{what} couldn't be recorded ({type(e).__name__}: {e})")
                return False
        return self._later(job) is not False


def _shut(e: Exception) -> str:
    logger.warning("tapestry couldn't open: %s", e, exc_info=True)
    return f"tapestry couldn't open ({type(e).__name__}: {e})"


class There:
    """A mind held by another process: a Tapestry server, or the one that holds a mind kept on this
    machine (`local.mind`). What was said goes through this machine's outbox, so it outlives an
    outage, and is sent again once the mind can be reached."""

    def __init__(self, server: dict, home: Path, later: Later = now, *,
                 missed: unrecorded.Ledger | None = None) -> None:
        self._given, self._home, self._later = server, home, later
        self.outbox = remote.Outbox(home / "outbox.jsonl")
        # Beside the key, because these moments are missing from the mind it reaches. For a mind kept
        # on this machine that is beside the mind (`State.unrecorded`).
        self.unrecorded = missed or unrecorded.Ledger(home / "state" / "unrecorded.jsonl")

    @property
    def server(self) -> dict:
        """The server, and what is known of this machine's key to it. Read each time, because the key
        can be approved or replaced by another process, and turns may only go to the mind they're for."""
        if "path" in self._given:
            return self._given
        return remote.configured(self._home) or self._given

    def prepare(self) -> None:
        """Start sending anything still held from before."""
        if self.outbox.pending(self.server):
            self._later(self.send)

    def close(self) -> None:
        """Nothing is kept open for a server."""

    def _ask(self, what: str, body: dict, *, timeout: float = 20.0) -> dict:
        out = remote.call(self.server, what, body, timeout=timeout)
        self.prepare()
        return out

    def _failures(self, where: Where) -> str:
        said = (unrecorded.notice(self.unrecorded.tell(where.records)),
                remote.behind_notice(*self.outbox.behind(self.server)))
        return "\n".join(n for n in said if n)

    def session_start(self, where: Where) -> str:
        gap = self._failures(where)
        try:
            text = self._ask("session-start", where.body(), timeout=25)["text"]
        except remote.Unreachable as e:
            text = start_without(str(e))
        return (gap + "\n\n" if gap else "") + text

    def before_turn(self, where: Where, prompt: str) -> Shown:
        gap = self._failures(where)
        try:
            out = self._ask("before-turn", {**where.body(), "prompt": prompt})
            text, highlights = out.get("text") or "", int(out.get("highlights") or 0)
        except remote.Unreachable as e:
            text, highlights = unavailable(str(e)), 0
        return Shown("\n".join(t for t in (gap, text) if t), highlights)

    def heard(self, where: Where, words: list[str]) -> Shown:
        try:
            out = self._ask("heard", {**where.body(), "words": words})
            return Shown(out.get("text") or "", int(out.get("highlights") or 0))
        except remote.Unreachable as e:
            return Shown(unavailable(str(e)))

    def tool(self, where: Where, name: str, args: dict | None) -> str:
        try:
            return self._ask("tool", {**where.body(), "name": name, "arguments": args or {}})["text"]
        except remote.Unsure as e:
            return json.dumps({"error": f"{e}, so whether this was done isn't known. Look before trying it again"})
        except remote.Unreachable as e:
            return json.dumps({"error": f"{e}; nothing was searched or saved"})

    def turns(self, where: Where, turns: list[dict]) -> bool:
        return self._hold(where, "what was said",
                          [{"turns": turns[i:i + remote.BATCH]} for i in range(0, len(turns), remote.BATCH)])

    def end(self, where: Where) -> None:
        self._hold(where, "the end of the session", [{"end": True}])

    def _hold(self, where: Where, what: str, items: list[dict]) -> bool:
        if not where.records or self.server.get("access") == "read":
            return True
        try:
            for item in items:
                self.outbox.add({**where.body(), **item}, self.server)
        except Exception as e:
            logger.exception("%s couldn't be kept to send", what)
            self.unrecorded.add(f"{what} couldn't be kept to send ({type(e).__name__}: {e})")
            return False
        self._later(self.send)
        return True

    def send(self) -> None:
        """Send what this machine holds for the mind. What can't be sent stays held, and says why."""
        try:
            self.outbox.send(self.server)
        except Exception:
            logger.exception("what is held for the server couldn't be sent")


Reach = Union[Here, There]
