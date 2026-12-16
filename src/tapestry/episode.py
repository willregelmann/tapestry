"""An episode: something a mind met, as it happened, kept for a while (docs/primitives/EPISODE.md).

A conversation is one session's turns, word for word. A reading is a source the agent chose,
as it read when it was read: its passages are its turns, said by the source.

Rules this module enforces:
- An episode is never a memory. Its turns live apart from memories, and recall never reads them.
- A reading's words are the source's, never the user's or the agent's, and it is asked for in a
  session; it waits to be drawn until that session has ended.
- A turn is added once and never edited. A turn that has gone, expired or forgotten, is
  never added again.
- An episode goes only after it has ended, every turn has had its facts drawn, and its
  time is up.
- The words a forgotten memory came from leave every episode.

Once a mind is open, only this module writes these tables.
"""

from __future__ import annotations

import hashlib
import sqlite3
import time
from typing import TYPE_CHECKING, Iterable

from tapestry.memory import CURRENT

if TYPE_CHECKING:
    from tapestry.mind import Mind

TABLES = """
-- Episodes (docs/primitives/EPISODE.md): a session's conversation, word for word, kept for a
-- while. `drawn_through` is the last turn facts have been drawn from.
CREATE TABLE IF NOT EXISTS episodes (
    id            TEXT PRIMARY KEY,
    place         TEXT,
    started_at    REAL NOT NULL,
    ended_at      REAL,
    drawn_through INTEGER NOT NULL DEFAULT 0,
    kind          TEXT NOT NULL DEFAULT 'conversation',
    address       TEXT,
    title         TEXT,
    topic         TEXT,
    session       TEXT
);
CREATE TABLE IF NOT EXISTS turns (
    seq     INTEGER PRIMARY KEY AUTOINCREMENT,
    episode TEXT NOT NULL REFERENCES episodes(id),
    key     TEXT NOT NULL UNIQUE,
    source  TEXT NOT NULL,
    text    TEXT NOT NULL,
    ts      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS turns_episode ON turns(episode, seq);
-- Which memories were recalled into an episode, and when.
CREATE TABLE IF NOT EXISTS recalled (
    episode   TEXT NOT NULL REFERENCES episodes(id),
    memory_id INTEGER NOT NULL REFERENCES memories(id),
    ts        REAL NOT NULL,
    PRIMARY KEY (episode, memory_id, ts)
);
-- The turns a memory was drawn from, so forgetting it can take their words.
CREATE TABLE IF NOT EXISTS drawn_from (
    memory_id INTEGER NOT NULL REFERENCES memories(id),
    turn_key  TEXT NOT NULL,
    PRIMARY KEY (memory_id, turn_key)
);
-- Turns that were added once and have gone, expired or forgotten: only their keys, so
-- a transcript read again doesn't bring them back.
CREATE TABLE IF NOT EXISTS spent_turns (key TEXT PRIMARY KEY);
CREATE TRIGGER IF NOT EXISTS turns_no_edit BEFORE UPDATE ON turns
BEGIN SELECT RAISE(ABORT, 'an episode is never edited'); END;
"""

KEEP = 30 * 86400          # how long an episode is kept once it ends: a tuning decision
IDLE = 30 * 60             # an episode untouched this long has ended, said so or not
SPEAKERS = ("user", "agent")
SOURCE = "source"          # who says a reading's passages
_COLUMNS = "id, place, kind, address, title, topic, session"


class Episode:
    def __init__(self, mind: "Mind", id: str, place: str | None, kind: str = "conversation",
                 address: str | None = None, title: str | None = None, topic: str | None = None,
                 session: str | None = None) -> None:
        self.mind, self.id, self.place, self.kind = mind, id, place, kind
        self.address, self.title, self.topic, self.session = address, title, topic, session

    @classmethod
    def _load(cls, mind: "Mind", episode_id: str) -> "Episode":
        row = mind.db.execute(f"SELECT {_COLUMNS} FROM episodes WHERE id=?", (episode_id,)).fetchone()
        return cls(mind, *row)

    @property
    def reading(self) -> bool:
        return self.kind == "reading"

    @classmethod
    def read(cls, mind: "Mind", session_id: str | None, *, address: str, title: str, topic: str | None,
             passages: list[tuple[str, str]], place: str | None = None, at: float | None = None) -> "Episode":
        """A source read now, asked for by the agent in a session or by the owner with none: its
        passages, said by the source, and closed at once. Asking for the same source twice in one
        session gives the one reading. Each time the owner asks is a reading of its own, and words
        that haven't changed since the source was last read are never drawn again."""
        if not passages:
            raise ValueError(f"nothing was read from {address}")
        at = time.time() if at is None else at
        texts = [f"{heading}\n{text}" if heading else text for heading, text in passages]
        asked = session_id or f"owner\0{at!r}"
        rid = "reading:" + hashlib.sha256(f"{asked}\0{address}".encode()).hexdigest()[:24]
        db = mind.db
        with mind.transaction():
            fresh = db.execute(
                "INSERT OR IGNORE INTO episodes(id, place, started_at, ended_at, kind, address, title, topic, session)"
                " VALUES (?,?,?,?,'reading',?,?,?,?)", (rid, place, at, at, address, title, topic, session_id)).rowcount
            if fresh:
                db.executemany("INSERT OR IGNORE INTO turns(episode, key, source, text, ts, via) VALUES (?,?,?,?,?,?)",
                               [(rid, f"{rid}:{n}", SOURCE, text, at, mind.via) for n, text in enumerate(texts, 1)])
        return cls._load(mind, rid)

    @classmethod
    def begin(cls, mind: "Mind", session_id: str, place: str | None = None) -> "Episode":
        """The episode of this session, begun now if it's new. A place given later fills one
        that wasn't known, and never moves an episode from the place it happened in."""
        if not session_id:
            raise ValueError("an episode belongs to a session, and this one has no id")
        mind.db.execute("INSERT OR IGNORE INTO episodes(id, place, started_at) VALUES (?,?,?)",
                        (session_id, place, time.time()))
        if place:
            mind.db.execute("UPDATE episodes SET place=? WHERE id=? AND place IS NULL", (place, session_id))
        return cls._load(mind, session_id)

    def add_turn(self, key: str, source: str, text: str, ts: float | None = None) -> bool:
        """Add what one speaker said. Returns False when this turn was already added, or has gone."""
        if self.reading:
            raise ValueError("a reading is read once and never added to")
        if source not in SPEAKERS:
            raise ValueError(f"a turn is said by {SPEAKERS}, not {source!r}")
        if not text or not text.strip():
            return False
        db = self.mind.db
        if db.execute("SELECT 1 FROM spent_turns WHERE key=?", (key,)).fetchone():
            return False
        return db.execute("INSERT OR IGNORE INTO turns(episode, key, source, text, ts, via) VALUES (?,?,?,?,?,?)",
                          (self.id, key, source, text, time.time() if ts is None else ts,
                           self.mind.via)).rowcount == 1

    def add_recalled(self, memory_ids: Iterable[int], ts: float | None = None) -> None:
        """Record which memories were in mind at this moment, and count each as brought to an agent.
        Recording the same moment twice records and counts it once."""
        ts = time.time() if ts is None else ts
        new = [m for m in dict.fromkeys(memory_ids) if self.mind.db.execute(
            "INSERT OR IGNORE INTO recalled VALUES (?,?,?)", (self.id, m, ts)).rowcount]
        self.mind.surface(new, at=ts)

    def end(self, at: float | None = None) -> None:
        self.mind.db.execute("UPDATE episodes SET ended_at=? WHERE id=?",
                             (time.time() if at is None else at, self.id))

    def turns(self, after: int = 0) -> list[dict]:
        cur = self.mind.db.execute("SELECT seq, key, source, text, ts FROM turns WHERE episode=? AND seq>?"
                                   " ORDER BY seq", (self.id, after))
        return [dict(zip(("seq", "key", "source", "text", "ts"), r)) for r in cur]

    @property
    def drawn_through(self) -> int:
        return self.mind.db.execute("SELECT drawn_through FROM episodes WHERE id=?", (self.id,)).fetchone()[0]

    def mark_drawn(self, through: int) -> None:
        """Facts have been drawn from every turn up to `through`."""
        self.mind.db.execute("UPDATE episodes SET drawn_through=max(drawn_through, ?) WHERE id=?",
                             (through, self.id))

    def recalled_between(self, start: float, end: float) -> list[int]:
        """The current memories that were in mind from `start` to `end`."""
        return [r[0] for r in self.mind.db.execute(
            "SELECT DISTINCT r.memory_id FROM recalled r JOIN memories m ON m.id = r.memory_id"
            f" WHERE r.episode=? AND r.ts BETWEEN ? AND ? AND {CURRENT}",
            (self.id, start, end))]

    def noted_this_moment(self) -> list[int]:
        """Memories noted in this session since its last recorded turn: the same moment."""
        last = self.mind.db.execute("SELECT max(ts) FROM turns WHERE episode=?", (self.id,)).fetchone()[0]
        return [r[0] for r in self.mind.db.execute(
            "SELECT memory_id FROM evidence WHERE kind='observe' AND episode=? AND ts>?",
            (self.id, last if last is not None else float("-inf")))]


def passage(text: str) -> str:
    """The digest one passage of a source is known by, so a later reading can tell whether its words
    changed (docs/primitives/EPISODE.md)."""
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def words_of(mind: "Mind", memory_id: int) -> list[dict]:
    """The words a memory was drawn from, in the episodes that still keep them: where it came
    from, never something remembered (docs/primitives/EPISODE.md)."""
    cur = mind.db.execute("SELECT t.episode, t.source, t.text, t.ts FROM drawn_from d JOIN turns t ON t.key = d.turn_key"
                          " WHERE d.memory_id=? ORDER BY t.seq", (memory_id,))
    return [dict(zip(("episode", "source", "text", "ts"), r)) for r in cur]


def waiting(mind: "Mind", *, now: float | None = None, idle: float = IDLE) -> list[Episode]:
    """Episodes that have ended, said so or not, with turns no facts have been drawn from. A
    reading waits until the session that asked for it has ended too."""
    now = time.time() if now is None else now
    ended = ("(e.ended_at IS NOT NULL OR (SELECT max(ts) FROM turns t WHERE t.episode = e.id) < :idle)")
    rows = mind.db.execute(
        f"SELECT {', '.join('e.' + c.strip() for c in _COLUMNS.split(','))} FROM episodes e"
        " WHERE EXISTS (SELECT 1 FROM turns t WHERE t.episode = e.id AND t.seq > e.drawn_through)"
        f" AND {ended} AND (e.kind != 'reading' OR NOT EXISTS (SELECT 1 FROM episodes s WHERE s.id = e.session"
        "   AND s.ended_at IS NULL AND (SELECT max(ts) FROM turns t WHERE t.episode = s.id) >= :idle))"
        " ORDER BY e.started_at", {"idle": now - idle}).fetchall()
    return [Episode(mind, *r) for r in rows]


def expire(mind: "Mind", *, now: float | None = None, keep: float = KEEP, idle: float = IDLE) -> int:
    """Let episodes whose time is up go entirely. Never one with turns still to be drawn.
    Returns how many went."""
    now = time.time() if now is None else now
    gone = [r[0] for r in mind.db.execute(
        "SELECT e.id FROM episodes e WHERE"
        " NOT EXISTS (SELECT 1 FROM turns t WHERE t.episode = e.id AND t.seq > e.drawn_through)"
        " AND coalesce(e.ended_at, (SELECT max(ts) + ? FROM turns t WHERE t.episode = e.id), e.started_at + ?)"
        " < ?", (idle, idle, now - keep))]
    if not gone:
        return 0
    with mind.transaction():
        for eid in gone:
            mind.db.execute("INSERT OR IGNORE INTO spent_turns SELECT key FROM turns WHERE episode=?", (eid,))
            mind.db.execute("DELETE FROM drawn_from WHERE turn_key IN (SELECT key FROM turns WHERE episode=?)",
                            (eid,))
            mind.db.execute("DELETE FROM turns WHERE episode=?", (eid,))
            mind.db.execute("DELETE FROM recalled WHERE episode=?", (eid,))
            mind.db.execute("DELETE FROM episodes WHERE id=?", (eid,))
    mind.scrub()
    return len(gone)


# -- the words memories came from --------------------------------------------------------

def drew(mind: "Mind", memory_id: int, turn_keys: Iterable[str]) -> None:
    """Keep which turns a memory was drawn from, or said again in."""
    mind.db.executemany("INSERT OR IGNORE INTO drawn_from VALUES (?,?)", [(memory_id, k) for k in turn_keys])


def was_recalled(mind: "Mind", episode: str, memory_id: int) -> bool:
    """Whether recall brought this memory into this episode."""
    return mind.db.execute("SELECT 1 FROM recalled WHERE episode=? AND memory_id=?",
                           (episode, memory_id)).fetchone() is not None


def happened_in(mind: "Mind", place: str) -> bool:
    """Whether any kept episode happened in this place."""
    return mind.db.execute("SELECT 1 FROM episodes WHERE place=? LIMIT 1", (place,)).fetchone() is not None


def drawn(mind: "Mind") -> list[str]:
    """Every kept episode that something has been drawn from, oldest first."""
    return [e for (e,) in mind.db.execute(
        "SELECT e.id FROM episodes e WHERE EXISTS (SELECT 1 FROM turns t WHERE t.episode = e.id)"
        " AND (e.drawn_through > 0 OR EXISTS (SELECT 1 FROM evidence v WHERE v.episode = e.id"
        " AND v.reasoner IS NOT NULL)) ORDER BY e.started_at")]


def can_be_drawn_again(mind: "Mind", episode: str) -> None:
    """Refuse an episode that isn't there or whose words have gone."""
    if mind.db.execute("SELECT 1 FROM episodes WHERE id=?", (episode,)).fetchone() is None:
        raise KeyError(f"no conversation {episode}")
    if mind.db.execute("SELECT 1 FROM turns WHERE episode=?", (episode,)).fetchone() is None:
        raise ValueError(f"the words of conversation {episode} are gone, so it can't be drawn again")


def take_back(mind: "Mind", episodes: list[str]) -> None:
    """Leave these episodes as if nothing had been drawn from them. Their words stay."""
    marks = ",".join("?" * len(episodes))
    mind.db.execute(f"DELETE FROM drawn_from WHERE turn_key IN (SELECT key FROM turns WHERE episode IN ({marks}))", episodes)
    mind.db.execute(f"UPDATE episodes SET drawn_through=0 WHERE id IN ({marks})", episodes)


def forget(mind: "Mind", gone: list[int], *, words: bool) -> None:
    """Let go of what ties these memories to episodes. With `words`, the turns they were drawn from
    go too, and other memories drawn from the same turns no longer point at words that are gone."""
    marks = ",".join("?" * len(gone))
    keys = mind.db.execute(f"SELECT turn_key FROM drawn_from WHERE memory_id IN ({marks})", gone).fetchall() if words else []
    mind.db.execute(f"DELETE FROM recalled WHERE memory_id IN ({marks})", gone)
    mind.db.execute(f"DELETE FROM drawn_from WHERE memory_id IN ({marks})", gone)
    mind.db.executemany("DELETE FROM turns WHERE key=?", keys)
    mind.db.executemany("DELETE FROM drawn_from WHERE turn_key=?", keys)
    mind.db.executemany("INSERT OR IGNORE INTO spent_turns VALUES (?)", keys)


# -- minds written by older versions -----------------------------------------------------

def upgrade(db: sqlite3.Connection) -> None:
    """The key each turn came through (docs/primitives/KEY.md), and what makes an episode a reading:
    where its source is found, what it is called, the topic it was read for and the session that asked."""
    for table, cols in (("turns", (("via", "TEXT"),)),
                        ("episodes", (("kind", "TEXT NOT NULL DEFAULT 'conversation'"), ("address", "TEXT"),
                                      ("title", "TEXT"), ("topic", "TEXT"), ("session", "TEXT")))):
        have = {c[1] for c in db.execute(f"PRAGMA table_info({table})")}
        for col, decl in cols:
            if col not in have:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
