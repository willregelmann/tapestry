"""Memory: a fact the mind holds, what became of it, and what it leaves when it's forgotten
(docs/primitives/MEMORY.md).

Rules this module enforces:
- What a memory says is never edited. A newer memory supersedes an older one, and a memory only
  sources said is withdrawn once none says it; either stays in history and is never current.
- The same fact, by its key, is recorded once, and a forgotten one is never recorded again.
- A memory's number is never given to another, even after it has gone.
- Being brought to mind is counted as use, and never as evidence.

Once a mind is open, only this module writes these tables, always inside a transaction its caller holds (Mind.transaction).
"""

from __future__ import annotations

import sqlite3
import time
from typing import TYPE_CHECKING, Iterable

import numpy as np

from tapestry import belief, evidence

if TYPE_CHECKING:
    from tapestry.mind import Mind

TABLES = """
CREATE TABLE IF NOT EXISTS memories (
    id              INTEGER PRIMARY KEY,
    content         TEXT NOT NULL,
    key             TEXT NOT NULL UNIQUE,      -- idempotency key
    created_at      REAL NOT NULL,             -- when it was learned
    superseded_by   INTEGER REFERENCES memories(id),
    withdrawn_at    REAL,                      -- when the last source that said it stopped
    embedding       BLOB,
    embedding_model TEXT,
    volatility      TEXT
);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts
    USING fts5(content, content=memories, content_rowid=id);
CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, content) VALUES (new.id, new.content);
END;
-- What a forgotten memory leaves: that it existed, never what it held. The key stops
-- the same fact being recorded again.
CREATE TABLE IF NOT EXISTS forgotten (
    id  INTEGER PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,
    at  REAL NOT NULL
);
-- How many times recall has brought each memory to an agent, and when it last did, kept after the
-- episodes it happened in have gone (docs/interfaces/VIEWER.md). Use, never evidence.
CREATE TABLE IF NOT EXISTS surfaced (
    memory_id INTEGER PRIMARY KEY REFERENCES memories(id),
    times     INTEGER NOT NULL,
    last_at   REAL NOT NULL
);
-- Content is never edited.
CREATE TRIGGER IF NOT EXISTS memories_no_edit BEFORE UPDATE OF content ON memories
BEGIN SELECT RAISE(ABORT, 'memory content is never edited; supersede it'); END;
"""

# What makes a memory current, for any query that calls the memory `m`.
CURRENT = "m.superseded_by IS NULL AND m.withdrawn_at IS NULL"
_ADD = ("INSERT INTO memories(id, content, key, created_at, embedding, embedding_model, volatility)"
        " VALUES (?,?,?,?,?,?,?)")


def _marks(values: list) -> str:
    return ",".join("?" * len(values))


def check(content: str, volatility: str | None) -> None:
    """Refuse what can't be a memory."""
    if volatility is not None and volatility not in belief.HALF_LIFE:
        raise ValueError(f"unknown volatility {volatility!r}; expected one of {tuple(belief.HALF_LIFE)}")
    if not content or not content.strip():
        raise ValueError("a memory needs content")


def add(mind: "Mind", content: str, *, key: str, at: float, vector: np.ndarray, volatility: str | None) -> int:
    """Hold a new memory. Its first evidence is the caller's to write, in the same transaction."""
    check(content, volatility)
    # Never reuse the id of a forgotten or taken-back memory: "why #N" must not find a stranger.
    mid = mind.db.execute("SELECT max(coalesce((SELECT max(id) FROM memories), 0),"
                          " coalesce((SELECT max(id) FROM forgotten), 0),"
                          " coalesce((SELECT CAST(value AS INTEGER) FROM meta WHERE key='taken_through'), 0))"
                          " + 1").fetchone()[0]
    mind.db.execute(_ADD, (mid, content, key, at, np.asarray(vector, dtype="<f4").tobytes(), mind._model_tag, volatility))
    return mid


def unembedded(mind: "Mind") -> list[tuple[int, str]]:
    """Every memory, current or not, whose embedding isn't one this mind's model made, with what it says."""
    return mind.db.execute("SELECT id, content FROM memories WHERE embedding IS NULL OR embedding_model IS NOT ?"
                           " ORDER BY id", (mind._model_tag,)).fetchall()


def embed(mind: "Mind", vectors: Iterable[tuple[int, np.ndarray]]) -> None:
    """Give these memories the embeddings this mind's model made of them. Nothing else about them changes."""
    mind.db.executemany("UPDATE memories SET embedding=?, embedding_model=? WHERE id=?",
                        [(np.asarray(v, dtype="<f4").tobytes(), mind._model_tag, m) for m, v in vectors])


def known(mind: "Mind", key: str) -> int | None:
    """The memory recorded with this key, whether it's held or was forgotten."""
    row = (mind.db.execute("SELECT id FROM memories WHERE key=?", (key,)).fetchone()
           or mind.db.execute("SELECT id FROM forgotten WHERE key=?", (key,)).fetchone())
    return row[0] if row else None


def held(mind: "Mind", key: str) -> int | None:
    """The memory held with this key."""
    row = mind.db.execute("SELECT id FROM memories WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def exists(mind: "Mind", memory_id: int) -> bool:
    return mind.db.execute("SELECT 1 FROM memories WHERE id=?", (memory_id,)).fetchone() is not None


def was_forgotten(mind: "Mind", memory_id: int) -> bool:
    return mind.db.execute("SELECT 1 FROM forgotten WHERE id=?", (memory_id,)).fetchone() is not None


def _of(mind: "Mind", memory_id: int, what: str):
    row = mind.db.execute(f"SELECT {what} FROM memories m WHERE m.id=?", (memory_id,)).fetchone()
    if row is None:
        raise KeyError(f"no memory {memory_id}")
    return row[0]


def content(mind: "Mind", memory_id: int) -> str:
    return _of(mind, memory_id, "m.content")


def volatility(mind: "Mind", memory_id: int) -> str | None:
    return _of(mind, memory_id, "m.volatility")


def current(mind: "Mind", memory_id: int) -> bool:
    return bool(_of(mind, memory_id, CURRENT))


class NotCurrent(ValueError):
    """Only a current memory can be superseded, or have anything outside the mind bear on it."""


def must_be_current(mind: "Mind", memory_id: int) -> None:
    by = superseded_by(mind, memory_id)
    if by is not None:
        raise NotCurrent(f"#{memory_id} was already superseded by #{by}, so #{by} is the one to confirm or correct")
    if not current(mind, memory_id):
        raise NotCurrent(f"#{memory_id} was withdrawn: no source says it any more")


def superseded_by(mind: "Mind", memory_id: int) -> int | None:
    return _of(mind, memory_id, "m.superseded_by")


def listed(mind: "Mind", where: str, params: list) -> list[dict]:
    """Each memory, called `m`, that `where` picks out, oldest first, as it is shown."""
    cur = mind.db.execute(
        "SELECT m.id, m.content, m.created_at, m.superseded_by, m.withdrawn_at, m.volatility,"
        " (SELECT group_concat(t.name, char(31)) FROM memory_topics x JOIN topics t ON t.id = x.topic_id"
        "  WHERE x.memory_id = m.id), coalesce(s.times, 0), s.last_at"
        f" FROM memories m LEFT JOIN surfaced s ON s.memory_id = m.id WHERE {where} ORDER BY m.created_at, m.id",
        params)
    return [{"id": i, "content": c, "created_at": at, "superseded_by": by, "withdrawn_at": w, "volatility": v,
             "topics": sorted(t.split(chr(31))) if t else [], "surfaced": n, "surfaced_at": last}
            for i, c, at, by, w, v, t, n, last in cur]


# -- what becomes of one -----------------------------------------------------------------

def supersede(mind: "Mind", old: int, new: int, *, source: str, at: float, episode: str | None = None) -> None:
    """`new` is current in place of `old`, on the word of `source`."""
    must_be_current(mind, old)
    mind.db.execute("UPDATE memories SET superseded_by=? WHERE id=?", (new, old))
    evidence.superseded(mind, old, new, source, ts=at, episode=episode)


def withdraw(mind: "Mind", memory_id: int, *, source: str, at: float, note: str, episode: str | None = None,
             trigger: str | None = None) -> None:
    """No source that said this memory says it any more, on the word of `source`."""
    mind.db.execute("UPDATE memories SET withdrawn_at=? WHERE id=?", (at, memory_id))
    evidence.add(mind, memory_id, "withdraw", source, episode=episode, ts=at, note=note, trigger=trigger)


def said_again(mind: "Mind", memory_id: int, *, source: str, at: float, note: str, trigger: str) -> None:
    """A source that withdrew this memory says it again, so it is no longer withdrawn."""
    mind.db.execute("UPDATE memories SET withdrawn_at=NULL WHERE id=?", (memory_id,))
    evidence.add(mind, memory_id, "confirm", source, ts=at, note=note, trigger=trigger)


def unwithdraw(mind: "Mind", memory_ids: Iterable[int]) -> None:
    """Of these, those no evidence says were withdrawn any more are not."""
    for m in memory_ids:
        if not evidence.withdrawn(mind, m):
            mind.db.execute("UPDATE memories SET withdrawn_at=NULL WHERE id=?", (m,))


def replaced_by(mind: "Mind", memory_ids: list[int]) -> list[int]:
    """The memories these replaced."""
    return [m for (m,) in mind.db.execute(
        f"SELECT id FROM memories WHERE superseded_by IN ({_marks(memory_ids)}) ORDER BY id", memory_ids)]


def current_without(mind: "Mind", gone: Iterable[int], *, withdrawn: Iterable[int] = ()) -> list[int]:
    """What would be current again if `gone` went, and what they had `withdrawn` no longer were."""
    gone, withdrawn = set(gone), set(withdrawn)
    return [m for m in sorted({*replaced_by(mind, list(gone)), *withdrawn} - gone)
            if _past(mind, m, gone)[1] is None
            and (m in withdrawn or mind.db.execute("SELECT withdrawn_at FROM memories WHERE id=?", (m,)).fetchone()[0] is None)]


def _past(mind: "Mind", memory_id: int, gone: set[int]) -> tuple[int, int | None]:
    """The last in this memory's line of replacements before the first that isn't in `gone`, and
    that one, or None when the line ends with them."""
    last, after = memory_id, superseded_by(mind, memory_id)
    while after in gone:
        last, after = after, superseded_by(mind, after)
    return last, after


def hand_on(mind: "Mind", gone: list[int]) -> None:
    """Whatever a memory about to go had replaced passes to what replaced that memory in turn, on the
    same word, and is superseded by nothing when nothing did."""
    going = set(gone)
    for m in replaced_by(mind, gone):
        if m not in going:
            last, after = _past(mind, m, going)
            mind.db.execute("UPDATE memories SET superseded_by=? WHERE id=?", (after, m))
            if after is not None:
                evidence.superseded_like(mind, m, last, after)


def replacements(mind: "Mind") -> tuple[dict[int, int], dict[int, list[int]]]:
    """Each superseded memory's current replacement, and each memory's predecessors."""
    nxt = dict(mind.db.execute("SELECT id, superseded_by FROM memories WHERE superseded_by IS NOT NULL"))
    now: dict[int, int] = {}
    for m in nxt:
        c, hops = m, 0
        while c in nxt and hops <= len(nxt):
            c, hops = nxt[c], hops + 1
        now[m] = c
    before: dict[int, list[int]] = {}
    for m, c in now.items():
        before.setdefault(c, []).append(m)
    return now, before


def surface(mind: "Mind", memory_ids: Iterable[int], *, at: float) -> None:
    """Count once more that recall brought each of these to an agent."""
    mind.db.executemany("INSERT INTO surfaced VALUES (?, 1, ?) ON CONFLICT(memory_id)"
                        " DO UPDATE SET times = times + 1, last_at = max(last_at, excluded.last_at)",
                        [(m, at) for m in memory_ids])


def forget(mind: "Mind", gone: list[int], *, for_good: bool) -> None:
    """Take these memories out, last, once nothing hangs off them. `for_good` remembers that each
    was forgotten, never what it said, so it's never recorded again; otherwise only that its number
    was used."""
    marks = _marks(gone)
    rows = mind.db.execute(f"SELECT id, content, key FROM memories WHERE id IN ({marks})", gone).fetchall()
    mind.db.execute(f"DELETE FROM surfaced WHERE memory_id IN ({marks})", gone)
    mind.db.executemany("INSERT INTO memories_fts(memories_fts, rowid, content) VALUES('delete', ?, ?)",
                        [(mid, said) for mid, said, _ in rows])
    mind.db.execute(f"DELETE FROM memories WHERE id IN ({marks})", gone)
    if for_good:
        now = time.time()
        mind.db.executemany("INSERT INTO forgotten(id, key, at) VALUES (?,?,?)", [(mid, key, now) for mid, _, key in rows])
    else:
        mind.db.execute("INSERT INTO meta VALUES ('taken_through', ?) ON CONFLICT(key) DO UPDATE SET"
                        " value = max(CAST(value AS INTEGER), excluded.value)", (str(max(gone)),))


def scrub(mind: "Mind") -> None:
    """The index keeps a deleted memory's words until its segments are merged, so merge them."""
    mind.db.execute("INSERT INTO memories_fts(memories_fts) VALUES('optimize')")


# -- minds written by older versions -----------------------------------------------------

def allow_withdrawal(db: sqlite3.Connection) -> None:
    if "withdrawn_at" not in {c[1] for c in db.execute("PRAGMA table_info(memories)")}:
        db.execute("ALTER TABLE memories ADD COLUMN withdrawn_at REAL")


def count_surfaced(db: sqlite3.Connection) -> None:
    """What a mind from before the count can still tell: the moments its kept episodes recorded."""
    db.execute("INSERT INTO surfaced SELECT memory_id, count(*), max(ts) FROM recalled GROUP BY memory_id")
