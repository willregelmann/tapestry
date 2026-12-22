"""The vectors of a mind's current memories, kept between recalls by a process that stays up.

A memory's content is never edited and its number is never given to another (docs/primitives/MEMORY.md),
so the vector one model made of it never changes. What changes is which memories are current, and who
may see them. Recall reads that from the mind every time, so a change made by any process or connection
is seen by the next recall without anyone announcing it, and only vectors are kept here, never text.

Rules this module enforces:
- Nothing forgotten in this process is kept, whichever connection forgot it. What another process
  forgot goes at the next recall, or within twice KEPT_FOR without one.
- Nothing read inside a transaction that could still be dropped is kept: the number of a memory that
  was never committed can be given to another.
- All the minds a process has open keep at most KEPT_BYTES between them, the least recently used going first.
"""

from __future__ import annotations

import json
import threading
import time
import weakref
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from tapestry.mind import Mind

KEPT_BYTES = 256 * 2**20   # about 170,000 memories
KEPT_FOR = 600.0           # seconds without a recall
_BATCH = 512

_NONE = np.empty(0, dtype=np.int64)
_lock = threading.Lock()   # over _open, and over what every Kept in it holds
# By the file itself, for as long as a mind has it open: a path or an inode can be another mind's later.
_open: "weakref.WeakValueDictionary[tuple[int, int], Kept]" = weakref.WeakValueDictionary()
_sweeper: threading.Timer | None = None


class Kept:
    """What is kept of one mind's file, shared by every connection this process has to it."""

    def __init__(self) -> None:
        self.forgettings = 0   # how many times something was forgotten here
        self._used = 0.0
        self._empty()

    def _empty(self) -> None:
        self._tag: str | None = None
        self._ids, self._rows = _NONE, None

    @property
    def bytes(self) -> int:
        return 0 if self._rows is None else self._rows.nbytes

    def forget(self) -> None:
        """Keep nothing read before now, once a forgetting has been committed."""
        with _lock:
            self.forgettings += 1
            self._empty()

    def take(self, mind: "Mind", wanted: np.ndarray, current: np.ndarray, *, since: int | None) -> np.ndarray:
        """The vectors of `wanted`, as rows. `current` is every current memory, and both are in order
        of number. `since` is what `forgettings` was before the caller began to read, or None when
        nothing it reads may be kept."""
        if since is None:
            return _load(mind, wanted)
        with _lock:
            ids, rows = (self._ids, self._rows) if self._tag == mind._model_tag else (_NONE, None)
        still = np.isin(ids, current)
        new = np.setdiff1d(wanted, ids, assume_unique=True)
        if new.size or not still.all():
            loaded = _load(mind, new) if new.size else rows[:0]
            if still.any():
                merged = np.union1d(ids[still], new)
                into = np.empty((len(merged), loaded.shape[1]), dtype="<f4")
                into[np.searchsorted(merged, new)] = loaded
                into[np.searchsorted(merged, ids[still])] = rows[still]
                ids, rows = merged, into
            else:
                ids, rows = new, loaded
        self._keep(mind._model_tag, ids, rows, since)
        return rows if len(wanted) == len(ids) else rows[np.searchsorted(ids, wanted)]

    def _keep(self, tag: str, ids: np.ndarray, rows: np.ndarray | None, since: int) -> None:
        global _sweeper
        with _lock:
            if self.forgettings != since:
                return
            self._tag, self._ids, self._rows, self._used = tag, ids, rows, time.monotonic()
            for k in sorted(_open.values(), key=lambda k: k._used):
                if sum(o.bytes for o in _open.values()) <= KEPT_BYTES:
                    break
                k._empty()
            if _sweeper is None and self.bytes:
                _sweep_later()


def of(path: Path) -> Kept:
    """What is kept of the mind in this file, which the caller has open."""
    at = path.stat()
    with _lock:
        kept = _open.get((at.st_dev, at.st_ino))
        if kept is None:
            kept = _open[at.st_dev, at.st_ino] = Kept()
        return kept


def _load(mind: "Mind", ids: np.ndarray) -> np.ndarray:
    rows, at = np.empty((0, 0), dtype="<f4"), 0
    found = mind.db.execute("SELECT embedding FROM memories WHERE id IN (SELECT value FROM json_each(?)) ORDER BY id",
                            (json.dumps(ids.tolist()),))
    # A batch at a time, so a large mind isn't held twice while it's read.
    while batch := [e for (e,) in found.fetchmany(_BATCH)]:
        if len({len(e) for e in batch}) > 1:
            raise ValueError("the memories' embeddings aren't all of one size")
        some = np.frombuffer(b"".join(batch), dtype="<f4").reshape(len(batch), -1)
        if not at:
            rows = np.empty((len(ids), some.shape[1]), dtype="<f4")
        rows[at:at + len(some)] = some
        at += len(some)
    if at != len(ids):
        raise LookupError(f"{len(ids) - at} memories went while they were being read")
    return rows


def _sweep_later() -> None:
    global _sweeper
    _sweeper = threading.Timer(KEPT_FOR, _sweep)
    _sweeper.daemon = True
    _sweeper.start()


def _sweep() -> None:
    """Let go of what no recall has used for KEPT_FOR, and look again while anything is kept."""
    global _sweeper
    with _lock:
        _sweeper = None
        for k in list(_open.values()):
            if time.monotonic() - k._used >= KEPT_FOR:
                k._empty()
        if any(k.bytes for k in _open.values()):
            _sweep_later()
