"""Evidence: who said a memory, and everything that has borne on it since (docs/primitives/EVIDENCE.md).

Rules this module enforces:
- An entry is never edited. Entries go only with the memory they are about, or when a conversation
  is drawn again and what drawing it added is taken back.
- Every entry names a known source, and the key the session that wrote it came through.
- What a model judged of two memories is kept with what it was asked and which model answered.
- What a source said each time it was read is kept, so it's known what it no longer says.

Once a mind is open, only this module writes these tables, always inside a transaction its caller holds (Mind.transaction).
What an entry says about another memory is written and read here alone.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from typing import TYPE_CHECKING, Iterable

if TYPE_CHECKING:
    from tapestry.mind import Mind

TABLES = """
CREATE TABLE IF NOT EXISTS evidence (
    id          INTEGER PRIMARY KEY,
    memory_id   INTEGER NOT NULL REFERENCES memories(id),
    kind        TEXT NOT NULL CHECK (kind IN
                  ('observe','confirm','contradict','supersede','withdraw','file','unfile')),
    source      TEXT NOT NULL,
    reliability REAL,
    strength    REAL NOT NULL DEFAULT 1.0,
    episode     TEXT,
    trigger     TEXT,
    reasoner    TEXT,
    note        TEXT,
    ts          REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS evidence_memory ON evidence(memory_id);
-- What a model was asked about a pair of memories, who answered, and what it said, in coarse
-- categories (docs/primitives/EVIDENCE.md). `judged` marks a memory whose pairs are all done.
CREATE TABLE IF NOT EXISTS judgments (
    memory_id INTEGER NOT NULL REFERENCES memories(id),
    other_id  INTEGER NOT NULL REFERENCES memories(id),
    prompt    TEXT NOT NULL,
    model     TEXT NOT NULL,
    category  TEXT NOT NULL CHECK (category IN ('conflict','maybe','no conflict')),
    at        REAL NOT NULL,
    PRIMARY KEY (memory_id, other_id, prompt)
);
CREATE TABLE IF NOT EXISTS judged (
    memory_id INTEGER PRIMARY KEY REFERENCES memories(id),
    prompt    TEXT NOT NULL,
    at        REAL NOT NULL
);
-- What each source said each time it was read, by its passages' digests, kept after the
-- readings themselves have gone (docs/primitives/EPISODE.md). `source` is its address's digest.
CREATE TABLE IF NOT EXISTS source_readings (
    source   TEXT NOT NULL,
    address  TEXT NOT NULL,
    episode  TEXT,
    at       REAL NOT NULL,
    passages TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS source_readings_source ON source_readings(source, at);
-- Evidence is never rewritten.
CREATE TRIGGER IF NOT EXISTS evidence_no_edit BEFORE UPDATE ON evidence
BEGIN SELECT RAISE(ABORT, 'evidence is never edited'); END;
"""

SOURCES = ("user", "user_confirmed", "tool", "web", "agent", "inference", "host_memory", "knodule")
ECHOES = ("agent", "inference")   # said again after a memory was recalled, these only repeat it
_SAID = ("observe", "confirm")    # entries that say a memory is right, as against where it's filed or what replaced it


def _marks(values: list) -> str:
    return ",".join("?" * len(values))


def add(mind: "Mind", memory_id: int, kind: str, source: str, *, ts: float, episode: str | None = None,
        note: str | None = None, trigger: str | None = None, reasoner: str | None = None) -> None:
    if source not in SOURCES:
        raise ValueError(f"unknown source {source!r}; expected one of {SOURCES}")
    mind.db.execute(
        "INSERT INTO evidence(memory_id, kind, source, episode, note, trigger, reasoner, ts, via)"
        " VALUES (?,?,?,?,?,?,?,?,?)", (memory_id, kind, source, episode, note, trigger, reasoner, ts, mind.via))


def superseded(mind: "Mind", old: int, new: int, source: str, *, ts: float, episode: str | None = None) -> None:
    add(mind, old, "supersede", source, episode=episode, ts=ts, note=_superseded_by(new))


def superseded_like(mind: "Mind", memory_id: int, like: int, new: int) -> None:
    """`new` superseded this memory too, as it did `like`: on the same word, at the same moment."""
    mind.db.execute(
        "INSERT INTO evidence(memory_id, kind, source, reliability, strength, episode, trigger, reasoner, note, ts, via)"
        " SELECT ?, kind, source, reliability, strength, episode, trigger, reasoner, note, ts, via FROM evidence"
        " WHERE memory_id=? AND kind='supersede' AND note=?", (memory_id, like, _superseded_by(new)))


def _superseded_by(memory_id: int) -> str:
    return f"superseded by {memory_id}"


def _conflicts_with(memory_id: int) -> str:
    return f"conflicts with #{memory_id}"


def of(mind: "Mind", memory_id: int) -> list[dict]:
    """A memory's entries, oldest first, as they are shown."""
    cur = mind.db.execute("SELECT kind, source, episode, note, ts FROM evidence WHERE memory_id=? ORDER BY ts, id",
                          (memory_id,))
    return [dict(zip(("kind", "source", "episode", "note", "ts"), r)) for r in cur]


def weighed(mind: "Mind", memory_id: int) -> list[dict]:
    """A memory's entries as belief reads them (tapestry.belief)."""
    rows = mind.db.execute("SELECT id, kind, source, episode, strength, ts, trigger FROM evidence"
                           " WHERE memory_id=?", (memory_id,))
    return [dict(zip(("id", "kind", "source", "episode", "strength", "ts", "trigger"), r)) for r in rows]


def said_by_another(mind: "Mind", memory_ids: list[int], source: str) -> set[int]:
    """Which of these memories something other than `source` has said."""
    return {m for (m,) in mind.db.execute(
        f"SELECT DISTINCT memory_id FROM evidence WHERE memory_id IN ({_marks(memory_ids)})"
        f" AND kind IN {_SAID} AND source != ?", [*memory_ids, source])}


# -- what a model judged -----------------------------------------------------------------

def judge(mind: "Mind", memory_id: int, *, prompt: str, model: str, categories: dict[int, str], at: float) -> None:
    """Keep what a model said about this memory and each neighbour, and mark the memory done. A
    conflict is evidence against both, from the other one's source."""
    for other, category in categories.items():
        mind.db.execute("INSERT OR IGNORE INTO judgments VALUES (?,?,?,?,?,?)",
                        (memory_id, other, prompt, model, category, at))
        if category != "conflict":
            continue
        for a, b in ((memory_id, other), (other, memory_id)):
            source = mind.db.execute("SELECT source FROM evidence WHERE memory_id=? AND kind='observe'",
                                     (b,)).fetchone()[0]
            add(mind, a, "contradict", source, ts=at, note=_conflicts_with(b), trigger=f"judge:{prompt}", reasoner=model)
    mind.db.execute("INSERT OR REPLACE INTO judged VALUES (?,?,?)", (memory_id, prompt, at))


def compared(mind: "Mind", memory_id: int, prompt: str) -> set[int]:
    """The memories a model has been asked to compare with this one, under this prompt."""
    return {m for (m,) in mind.db.execute(
        "SELECT CASE WHEN memory_id = ?1 THEN other_id ELSE memory_id END FROM judgments"
        " WHERE prompt = ?2 AND (memory_id = ?1 OR other_id = ?1)", (memory_id, prompt))}


def in_conflict(mind: "Mind", memory_id: int) -> list[int]:
    """The memories a model found in conflict with this one, current or not."""
    ids = [int(re.fullmatch(r"conflicts with #(\d+)", note).group(1)) for (note,) in mind.db.execute(
        "SELECT note FROM evidence WHERE memory_id=? AND kind='contradict' AND trigger LIKE 'judge:%'", (memory_id,))]
    return list(dict.fromkeys(ids))


# -- what sources say --------------------------------------------------------------------

def source_of(address: str) -> str:
    """The digest a source is known by, whichever reading of it this is."""
    return hashlib.sha256(address.encode()).hexdigest()[:16]


def says(address: str, passages: Iterable[str]) -> str:
    """How evidence a source gave names which of its passages said it."""
    return f"says:{source_of(address)}:{','.join(sorted(set(passages)))}"


def read(mind: "Mind", address: str, passages: Iterable[str], *, at: float, episode: str | None) -> None:
    """Keep what a source said when it was read, by its passages. None means it is gone."""
    mind.db.execute("INSERT INTO source_readings VALUES (?,?,?,?,?)",
                    (source_of(address), address, episode, at, " ".join(sorted(set(passages)))))


def said_now(mind: "Mind", address: str) -> set[str] | None:
    """The passages a source said when it was last read, or None if it never was."""
    return _said_now(mind, source_of(address))


def _said_now(mind: "Mind", source: str) -> set[str] | None:
    row = mind.db.execute("SELECT passages FROM source_readings WHERE source=? ORDER BY at DESC, rowid DESC"
                          " LIMIT 1", (source,)).fetchone()
    return None if row is None else set(row[0].split())


def said_from(mind: "Mind", address: str, passages: Iterable[str]) -> list[int]:
    """The memories this source gave from any of these passages, current or not."""
    want = set(passages)
    rows = mind.db.execute("SELECT DISTINCT memory_id, trigger FROM evidence WHERE kind IN ('observe','confirm')"
                           " AND trigger LIKE ? ORDER BY memory_id", (f"says:{source_of(address)}:%",))
    return list(dict.fromkeys(m for m, trigger in rows if want & set(trigger.split(":", 2)[2].split(","))))


def unsaid(mind: "Mind", address: str) -> list[int]:
    """The memories this source gave that nothing says any more, current or not."""
    given = mind.db.execute("SELECT DISTINCT memory_id FROM evidence WHERE trigger LIKE ? ORDER BY memory_id",
                            (f"says:{source_of(address)}:%",)).fetchall()
    return [m for (m,) in given if not _still_said(mind, m)]


def _still_said(mind: "Mind", memory_id: int) -> bool:
    """Whether anything that said this memory still does: a source in its latest reading, or
    anyone or anything that isn't a source read again, which never takes back what it said."""
    for source, trigger in mind.db.execute(
            "SELECT source, trigger FROM evidence WHERE memory_id=? AND kind IN ('observe','confirm')",
            (memory_id,)):
        if source != "web" or not (trigger or "").startswith("says:"):
            return True
        _, src, ds = trigger.split(":", 2)
        now = _said_now(mind, src)
        if now is None or now & set(ds.split(",")):
            return True
    return False


# -- what drawing a conversation added, and taking it back -------------------------------

def drawn_in(mind: "Mind", episodes: list[str]) -> list[int]:
    """The memories a model drew from these episodes."""
    return [m for (m,) in mind.db.execute(
        f"SELECT DISTINCT memory_id FROM evidence WHERE kind='observe' AND episode IN ({_marks(episodes)})"
        " AND reasoner IS NOT NULL ORDER BY memory_id", episodes)]


def withdrawn_in(mind: "Mind", episodes: list[str]) -> list[int]:
    """The memories that reading these episodes withdrew."""
    return [m for (m,) in mind.db.execute(
        f"SELECT DISTINCT memory_id FROM evidence WHERE kind='withdraw' AND episode IN ({_marks(episodes)})", episodes)]


def confirmed_in(mind: "Mind", episodes: list[str], *, besides: list[int]) -> int:
    """How many times drawing these episodes confirmed a memory not among `besides`."""
    return mind.db.execute(
        f"SELECT count(*) FROM evidence WHERE kind='confirm' AND episode IN ({_marks(episodes)})"
        f" AND reasoner IS NOT NULL AND memory_id NOT IN ({_marks(besides)})", [*episodes, *besides]).fetchone()[0]


def take_back(mind: "Mind", episodes: list[str]) -> None:
    """Take back what drawing these episodes added to memories drawn or noted elsewhere."""
    marks = _marks(episodes)
    mind.db.execute(f"DELETE FROM evidence WHERE kind='confirm' AND episode IN ({marks}) AND reasoner IS NOT NULL", episodes)
    mind.db.execute(f"DELETE FROM evidence WHERE kind='withdraw' AND episode IN ({marks})", episodes)
    mind.db.execute(f"DELETE FROM source_readings WHERE episode IN ({marks})", episodes)


def withdrawn(mind: "Mind", memory_id: int) -> bool:
    return mind.db.execute("SELECT 1 FROM evidence WHERE memory_id=? AND kind='withdraw'", (memory_id,)).fetchone() is not None


def forget(mind: "Mind", gone: list[int]) -> None:
    """Every entry about these memories, and every entry another memory has because of them."""
    marks = _marks(gone)
    mind.db.execute(f"DELETE FROM evidence WHERE kind='supersede' AND note IN ({marks})", [_superseded_by(g) for g in gone])
    # A conflict a model found with a memory that goes, goes with it, and so does what it did to
    # the other one's belief.
    mind.db.execute(f"DELETE FROM evidence WHERE kind='contradict' AND trigger LIKE 'judge:%' AND note IN ({marks})",
                    [_conflicts_with(g) for g in gone])
    mind.db.execute(f"DELETE FROM judgments WHERE memory_id IN ({marks}) OR other_id IN ({marks})", [*gone, *gone])
    mind.db.execute(f"DELETE FROM judged WHERE memory_id IN ({marks})", gone)
    mind.db.execute(f"DELETE FROM evidence WHERE memory_id IN ({marks})", gone)


# -- minds written by older versions -----------------------------------------------------

def allow_withdrawal(db: sqlite3.Connection) -> None:
    """Let evidence say a memory was withdrawn, in a mind from before it could. A CHECK can't be
    altered in place, so the table is rebuilt with its rows; what hangs off it, TABLES makes again."""
    sql = db.execute("SELECT sql FROM sqlite_master WHERE name='evidence' AND type='table'").fetchone()
    if sql is None or "'withdraw'" in sql[0]:
        return
    cols = [c[1] for c in db.execute("PRAGMA table_info(evidence)")]
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DROP TRIGGER IF EXISTS evidence_no_edit")
        db.execute("ALTER TABLE evidence RENAME TO evidence_before_withdrawal")
        db.execute(sql[0].replace("'supersede',", "'supersede','withdraw',").replace(
            "CREATE TABLE evidence", "CREATE TABLE IF NOT EXISTS evidence", 1))
        db.execute(f"INSERT INTO evidence({','.join(cols)}) SELECT {','.join(cols)} FROM evidence_before_withdrawal")
        db.execute("DROP TABLE evidence_before_withdrawal")


def name_keys(db: sqlite3.Connection) -> None:
    """The key a session reached the mind through (docs/primitives/KEY.md), on every entry."""
    if "via" not in {c[1] for c in db.execute("PRAGMA table_info(evidence)")}:
        db.execute("ALTER TABLE evidence ADD COLUMN via TEXT")
