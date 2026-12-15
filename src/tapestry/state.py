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
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from tapestry.served import OpenTopics
from tapestry.unrecorded import Ledger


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
    def samples(self) -> Path:
        """The owner's ratings of what recall highlighted from this mind."""
        return self.folder / "samples.jsonl"

    @contextmanager
    def alone(self, *, wait: bool = True) -> Iterator[bool]:
        """Hold off other background work on this mind. Gives False when some is already going and
        `wait` is off."""
        self.folder.mkdir(parents=True, exist_ok=True)
        with open(self.folder / "jobs.lock", "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            except BlockingIOError:
                yield False
                return
            yield True
