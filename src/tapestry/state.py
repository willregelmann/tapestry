"""What is kept beside a mind's file, outside its store.

Everything here is found from the mind's own path, so whoever reaches a mind, a hook, a command,
a background run or a server, finds the same lock and the same notices for it, and never another
mind's. It stays out of the store because it has to work when the store can't: a mind that won't
open is told about, and a session that only reads still opens topics.

Failures that belong to a machine rather than a mind, such as turns it couldn't send to a server,
are kept by the host.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from tapestry.unrecorded import Ledger


KEPT = 30 * 86400   # what one session left behind is of no use to another, so it is cleared out


class OpenTopics:
    """The topics each session has open beyond its place, kept by session in `folder`
    (docs/primitives/TOPIC.md: opened for one session, never another), and which of them its place
    opened for it, so that one the session closed isn't opened again when it resumes."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def _file(self, session: str) -> Path:
        return self.folder / hashlib.sha256(session.encode()).hexdigest()[:24]

    def get(self, session: str | None, place: str | None) -> list[str]:
        names = [place] if place else []
        return names + [n for n in self._kept(session)["open"] if n not in names]

    def start(self, session: str | None, place: str | None, names: list[str]) -> None:
        """Open what the session's place opens, each once in the session's life."""
        given = self._kept(session)["given"]
        if new := [n for n in names if n not in given]:
            self._write(session, place, list(dict.fromkeys([*self.get(session, place), *new])), given + new)

    def save(self, session: str | None, place: str | None, names: list[str]) -> None:
        self._write(session, place, names, self._kept(session)["given"])

    def _kept(self, session: str | None) -> dict:
        try:
            kept = json.loads(self._file(session).read_text()) if session else []
        except (OSError, ValueError):
            kept = []
        return kept if isinstance(kept, dict) else {"open": kept, "given": []}   # a list: kept before places opened any

    def _write(self, session: str | None, place: str | None, names: list[str], given: list[str]) -> None:
        if not session:
            return
        f = self._file(session)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"open": [n for n in names if n != place], "given": given}))
        old = time.time() - KEPT
        for other in f.parent.iterdir():
            try:
                if other.stat().st_mtime < old:
                    other.unlink()
            except OSError:
                pass


class State:
    def __init__(self, mind: Path | str) -> None:
        # One mind reached through two paths, such as a link to its file, is still one mind.
        path = Path(mind).resolve()
        self.folder = path.with_name(path.name + "-state")

    @property
    def unrecorded(self) -> Ledger:
        """Moments that couldn't be recorded in this mind, waiting to be told."""
        return Ledger(self.folder / "unrecorded.jsonl")

    @property
    def behind(self) -> Ledger:
        """Background work on this mind that failed partway, waiting to be told."""
        return Ledger(self.folder / "behind.jsonl")

    @property
    def open_topics(self) -> OpenTopics:
        return OpenTopics(self.folder / "open")

    @property
    def holder(self) -> Path:
        """Where whoever holds this mind open for others is found, by nobody but its user (tapestry.holder)."""
        return self.folder / "holder"

    @property
    def holder_log(self) -> Path:
        return self.folder / "holder.log"

    @property
    def samples(self) -> Path:
        """The owner's ratings of what recall highlighted from this mind."""
        return self.folder / "samples.jsonl"

    @contextmanager
    def alone(self) -> Iterator[None]:
        """Hold off other background work on this mind, once what is going has finished."""
        with self._held("jobs.lock", wait=True):
            yield

    @contextmanager
    def timing(self) -> Iterator[bool]:
        """Be the one that waits for this mind's conversations to go quiet. Gives False when another is."""
        with self._held("timer.lock", wait=False) as mine:
            yield mine

    @contextmanager
    def _held(self, name: str, *, wait: bool) -> Iterator[bool]:
        self.folder.mkdir(parents=True, exist_ok=True)
        with open(self.folder / name, "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            except BlockingIOError:
                yield False
                return
            yield True
