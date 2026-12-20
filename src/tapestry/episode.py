"""An episode: something a mind met, as it happened, kept for a while (docs/primitives/EPISODE.md).

A conversation is one session's turns, word for word. A reading is a source the agent chose,
as it read when it was read: its passages are its turns, said by the source.

Rules this module enforces:
- An episode is never a memory. Its turns live apart from memories, and recall never reads them.
- A reading's words are the source's, never the user's or the agent's.
- A turn is added once and never edited. A turn that has gone, expired or forgotten, is
  never added again.
- A conversation is drawn an exchange at a time, never from the exchange still in progress.
- A turn goes only after its facts were drawn and its time is up, and an episode with its last
  turn.
- The words a forgotten memory came from leave every episode.

Once a mind is open, only this module writes these tables.
"""

from __future__ import annotations

import hashlib
import sqlite3
import time
from typing import TYPE_CHECKING, Iterable

from tapestry import belief, said
from tapestry.memory import CURRENT

if TYPE_CHECKING:
    from tapestry.mind import Mind

TABLES = """
-- Episodes (docs/primitives/EPISODE.md): a session's conversation, word for word, kept for a
-- while. `drawn_through` is the last turn facts have been drawn from. A reading `held` for the owner's
-- review isn't drawn until it is committed, and one with a `claim` that hasn't run out is being drawn
-- by whoever holds it: a subagent in its session, or the background job.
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
    session       TEXT,
    held          INTEGER NOT NULL DEFAULT 0,
    claim         TEXT,
    claimed_until REAL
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

KEEP = 30 * 86400          # how long what was said is kept: a tuning decision
QUIET = 30 * 60            # a pause this long ends an exchange, said so or not
LONGEST = belief.EXCHANGE   # an exchange ends after this long without one, so a busy one is drawn too
SPEAKERS = ("user", "agent", said.SOMEONE)
SOURCE = "source"          # who says a reading's passages
CLAIM = 10 * 60            # how long a claim on a reading lasts without being renewed: a tuning decision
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
             passages: list[tuple[str, str]], place: str | None = None, at: float | None = None,
             held: bool = False) -> "Episode":
        """A source read now, asked for by the agent in a session or by the owner with none: its
        passages, said by the source, and closed at once. Asking for the same source twice in one
        session gives the one reading. Each time the owner asks is a reading of its own, and words
        that haven't changed since the source was last read are never drawn again. A reading `held`
        for the owner's review is drawn by nothing until it is committed."""
        if not passages:
            raise ValueError(f"nothing was read from {address}")
        at = time.time() if at is None else at
        texts = [f"{heading}\n{text}" if heading else text for heading, text in passages]
        asked = session_id or f"owner\0{at!r}"
        rid = "reading:" + hashlib.sha256(f"{asked}\0{address}".encode()).hexdigest()[:24]
        db = mind.db
        with mind.transaction():
            fresh = db.execute(
                "INSERT OR IGNORE INTO episodes(id, place, started_at, ended_at, kind, address, title, topic, session, held)"
                " VALUES (?,?,?,?,'reading',?,?,?,?,?)",
                (rid, place, at, at, address, title, topic, session_id, int(held))).rowcount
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
        if said.kind(source) not in SPEAKERS:
            raise ValueError(f"a turn is said by {SPEAKERS}, not {source!r}")
        if not text or not text.strip():
            return False
        db = self.mind.db
        if db.execute("SELECT 1 FROM spent_turns WHERE key=?", (key,)).fetchone():
            return False
        with self.mind.transaction():
            new = db.execute("INSERT OR IGNORE INTO turns(episode, key, source, text, ts, via) VALUES (?,?,?,?,?,?)",
                             (self.id, key, source, text, time.time() if ts is None else ts,
                              self.mind.via)).rowcount == 1
            if new:    # a conversation that ended and was taken up again is open again
                db.execute("UPDATE episodes SET ended_at=NULL WHERE id=?", (self.id,))
        return new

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

    def settled(self, *, now: float | None = None) -> list[list[dict]]:
        """The exchanges that are over and not drawn yet, oldest first. A closed episode's are all
        over; an open one's last is over once it has been quiet for a while."""
        now = time.time() if now is None else now
        over = exchanges(self.turns(after=self.drawn_through))
        closed = self.mind.db.execute("SELECT ended_at FROM episodes WHERE id=?", (self.id,)).fetchone()[0] is not None
        if over and not closed and max(t["ts"] for t in over[-1]) > now - QUIET:
            over.pop()
        return over

    @property
    def drawn_through(self) -> int:
        return self.mind.db.execute("SELECT drawn_through FROM episodes WHERE id=?", (self.id,)).fetchone()[0]

    def mark_drawn(self, through: int) -> None:
        """Facts have been drawn from every turn up to `through`."""
        self.mind.db.execute("UPDATE episodes SET drawn_through=max(drawn_through, ?) WHERE id=?",
                             (through, self.id))

    # -- a reading held, committed and claimed (docs/primitives/EPISODE.md) ---------------------

    @property
    def held(self) -> bool:
        """Whether this reading waits for the owner's review before anything draws it."""
        return bool(self.mind.db.execute("SELECT held FROM episodes WHERE id=?", (self.id,)).fetchone()[0])

    def commit(self) -> None:
        """The owner kept this reading: it can be drawn."""
        self.mind.db.execute("UPDATE episodes SET held=0 WHERE id=?", (self.id,))

    def discard(self) -> None:
        """The owner turned this reading down before anything was drawn from it: it goes, words and
        all, and the source can be read again later as if it never had been."""
        if not self.held:
            raise ValueError(f"{self.address} was committed, so it can't be discarded")
        with self.mind.transaction():
            self.mind.db.execute("DELETE FROM turns WHERE episode=?", (self.id,))
            self.mind.db.execute("DELETE FROM episodes WHERE id=?", (self.id,))

    def claim(self, holder: str, *, now: float | None = None, lasts: float = CLAIM) -> bool:
        """Claim this reading for `holder` to draw, or renew the claim it holds. False when it is held for
        review, or someone else's claim hasn't run out."""
        now = time.time() if now is None else now
        return self.mind.db.execute(
            "UPDATE episodes SET claim=?, claimed_until=? WHERE id=? AND held=0"
            " AND (claim IS NULL OR claim=? OR claimed_until <= ?)",
            (holder, now + lasts, self.id, holder, now)).rowcount == 1

    def release(self, holder: str) -> None:
        """Let go of a claim `holder` has on this reading."""
        self.mind.db.execute("UPDATE episodes SET claim=NULL, claimed_until=NULL WHERE id=? AND claim=?",
                             (self.id, holder))

    def claimed_by(self, *, now: float | None = None) -> str | None:
        """Who is drawing this reading now, or None."""
        now = time.time() if now is None else now
        row = self.mind.db.execute("SELECT claim FROM episodes WHERE id=? AND claimed_until > ?",
                                   (self.id, now)).fetchone()
        return row[0] if row else None

    def recalled(self) -> list[int]:
        """Every memory that has been in mind in this session."""
        return [r[0] for r in self.mind.db.execute("SELECT DISTINCT memory_id FROM recalled WHERE episode=?", (self.id,))]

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


def exchanges(turns: list[dict]) -> list[list[dict]]:
    """Turns parted into exchanges: what was said without a long pause, and over no more than a day."""
    out: list[list[dict]] = []
    last = 0.0
    for t in turns:
        if not out or t["ts"] - last >= QUIET or t["ts"] - out[-1][0]["ts"] >= LONGEST:
            out.append([])
            last = t["ts"]
        out[-1].append(t)
        last = max(last, t["ts"])
    return out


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


def waiting(mind: "Mind", *, now: float | None = None) -> list[Episode]:
    """Episodes holding something said that is over and that no facts have been drawn from: never a
    reading held for review, or one someone else is drawing."""
    rows = mind.db.execute(
        f"SELECT {_COLUMNS} FROM episodes e WHERE e.held = 0 AND (e.claim IS NULL OR e.claimed_until <= ?)"
        " AND EXISTS (SELECT 1 FROM turns t WHERE t.episode = e.id AND t.seq > e.drawn_through) ORDER BY started_at",
        (time.time() if now is None else now,)).fetchall()
    return [ep for ep in (Episode(mind, *r) for r in rows) if ep.settled(now=now)]


def next_quiet(mind: "Mind", *, now: float | None = None) -> float | None:
    """When the first of the exchanges in progress will be over if nothing more is said in it, or
    None when there are none."""
    now = time.time() if now is None else now
    return mind.db.execute(
        "SELECT min(last) + :quiet FROM (SELECT max(t.ts) AS last FROM turns t JOIN episodes e ON e.id = t.episode"
        " WHERE e.ended_at IS NULL AND t.seq > e.drawn_through GROUP BY e.id HAVING last > :now - :quiet)",
        {"quiet": QUIET, "now": now}).fetchone()[0]


def expire(mind: "Mind", *, now: float | None = None, keep: float = KEEP) -> int:
    """Let turns whose time is up go entirely, never one still to be drawn, and each episode with
    its last turn. Returns how many turns went."""
    old = (time.time() if now is None else now) - keep
    db = mind.db
    with mind.transaction():
        gone = db.execute("SELECT t.key FROM turns t JOIN episodes e ON e.id = t.episode"
                          " WHERE t.ts < ? AND t.seq <= e.drawn_through", (old,)).fetchall()
        db.executemany("INSERT OR IGNORE INTO spent_turns VALUES (?)", gone)
        db.executemany("DELETE FROM drawn_from WHERE turn_key=?", gone)
        db.executemany("DELETE FROM turns WHERE key=?", gone)
        # What was in mind is kept for as long as any turn it could have been in mind for.
        db.execute("DELETE FROM recalled WHERE ts < ? AND NOT EXISTS"
                   " (SELECT 1 FROM turns t WHERE t.episode = recalled.episode AND t.ts <= recalled.ts)", (old,))
        db.execute("DELETE FROM episodes WHERE coalesce(ended_at, started_at) < ?"
                   " AND NOT EXISTS (SELECT 1 FROM turns t WHERE t.episode = episodes.id)"
                   " AND NOT EXISTS (SELECT 1 FROM recalled r WHERE r.episode = episodes.id)", (old,))
    if gone:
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
    where its source is found, what it is called, the topic it was read for and the session that asked,
    whether it is held for review, and who is drawing it."""
    for table, cols in (("turns", (("via", "TEXT"),)),
                        ("episodes", (("kind", "TEXT NOT NULL DEFAULT 'conversation'"), ("address", "TEXT"),
                                      ("title", "TEXT"), ("topic", "TEXT"), ("session", "TEXT"),
                                      ("held", "INTEGER NOT NULL DEFAULT 0"), ("claim", "TEXT"),
                                      ("claimed_until", "REAL")))):
        have = {c[1] for c in db.execute(f"PRAGMA table_info({table})")}
        for col, decl in cols:
            if col not in have:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
