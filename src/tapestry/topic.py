"""Topic: a named part of a mind, kept out of sight until asked for (docs/primitives/TOPIC.md).

Rules this module enforces:
- A memory filed in no topic is in the general one, which every lookup searches.
- A topic is everything under it too, and never what is above or beside it.
- A topic sits under one that exists.
- A topic's number is never given to another, even after it has gone, so undoing a change can't file
  a memory in a stranger.
- Filing a memory, and taking it out again, are recorded as evidence on that memory.

Once a mind is open, only this module writes these tables, always inside a transaction its caller holds (Mind.transaction).
"""

from __future__ import annotations

import json
import re
import time
from typing import TYPE_CHECKING, Iterable

from tapestry import evidence
from tapestry.memory import CURRENT

if TYPE_CHECKING:
    from tapestry.mind import Mind

TABLES = """
-- A memory in no topic lives in the general topic, which is always searched.
CREATE TABLE IF NOT EXISTS topics (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS memory_topics (
    memory_id INTEGER NOT NULL REFERENCES memories(id),
    topic_id  INTEGER NOT NULL REFERENCES topics(id),
    PRIMARY KEY (memory_id, topic_id)
);
CREATE INDEX IF NOT EXISTS memory_topics_topic ON memory_topics(topic_id);
"""

GENERAL = "general"
# Whether a memory, called `m`, is in the general topic.
IN_GENERAL = "NOT EXISTS (SELECT 1 FROM memory_topics x WHERE x.memory_id = m.id)"


def topic_name(name: str) -> str:
    """A valid topic name, or ValueError. A topic under another is named by the way down to it:
    `atlas/billing` sits under `atlas`."""
    name = name.strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*(/[a-z0-9][a-z0-9._-]*)*", name):
        raise ValueError("topic names are lowercase letters, digits, '.', '_' or '-', with '/' between a "
                         f"topic and the one under it: {name!r}")
    if name.split("/")[0] == GENERAL:
        raise ValueError(f"{GENERAL!r} is the general topic, which every lookup searches; "
                         "file nothing under it to put a memory there, and no topic sits under it")
    return name


def above(name: str) -> str | None:
    """The topic this one sits under, or None at the top."""
    return name.rpartition("/")[0] or None


def within(name: str, topic: str) -> bool:
    """Whether `name` is `topic` or sits anywhere under it. A topic is everything under it too
    (docs/primitives/TOPIC.md), and never what is above or beside it."""
    return name == topic or name.startswith(topic + "/")


# -- the topics --------------------------------------------------------------------------

def id_of(mind: "Mind", name: str) -> int | None:
    row = mind.db.execute("SELECT id FROM topics WHERE name=?", (name,)).fetchone()
    return row[0] if row else None


def at(mind: "Mind", topic_id: int) -> tuple[str, str] | None:
    """The name and description of the topic with this id."""
    return mind.db.execute("SELECT name, description FROM topics WHERE id=?", (topic_id,)).fetchone()


def ids(mind: "Mind") -> dict[str, int]:
    """Every topic's id, by its name."""
    return dict(mind.db.execute("SELECT name, id FROM topics"))


def create(mind: "Mind", name: str, description: str = "", *, again: int | None = None) -> int:
    """A new topic. One put back after it was removed is given its number `again`."""
    over = above(name)
    if over and id_of(mind, over) is None:
        raise ValueError(f"there is no topic {over!r} to put {name!r} under; describe {over!r} first")
    return mind.db.execute("INSERT INTO topics(id, name, description, created_at) VALUES (?,?,?,?)",
                           (_next_id(mind) if again is None else again, name, description, time.time())).lastrowid


def _next_id(mind: "Mind") -> int:
    # A topic is removed only by a change, which is kept for good and names its number.
    changed = mind.db.execute("SELECT 1 FROM sqlite_master WHERE name='changes'").fetchone()
    had = changed and mind.db.execute(
        "SELECT max(json_extract(detail, '$.topic')) FROM changes WHERE act='describe'").fetchone()[0]
    return max(mind.db.execute("SELECT coalesce(max(id), 0) FROM topics").fetchone()[0], had or 0) + 1


def describe(mind: "Mind", topic_id: int, description: str) -> None:
    mind.db.execute("UPDATE topics SET description=? WHERE id=?", (description, topic_id))


def rename(mind: "Mind", names: dict[int, str]) -> None:
    # Through names no topic can have, so that swapping two never collides halfway.
    for tid in names:
        mind.db.execute("UPDATE topics SET name=? WHERE id=?", (f"\0{tid}", tid))
    for tid, name in names.items():
        mind.db.execute("UPDATE topics SET name=? WHERE id=?", (name, tid))


def remove(mind: "Mind", topic_id: int) -> None:
    """Take an empty topic away."""
    mind.db.execute("DELETE FROM topics WHERE id=?", (topic_id,))


def listed(mind: "Mind") -> list[dict]:
    """Every topic with its description and how many current memories it holds, counting
    those in the topics under it once each. Never its contents."""
    named = mind.db.execute("SELECT name, description FROM topics ORDER BY name").fetchall()
    inside: dict[str, set[int]] = {}
    for name, mid in mind.db.execute("SELECT t.name, m.id FROM topics t JOIN memory_topics mt ON mt.topic_id = t.id"
                                     f" JOIN memories m ON m.id = mt.memory_id AND {CURRENT}"):
        inside.setdefault(name, set()).add(mid)
    return [{"name": n, "description": d,
             "memories": len(set().union(*(held for f, held in inside.items() if within(f, n))))}
            for n, d in named]


# -- what is filed in them ---------------------------------------------------------------

def file(mind: "Mind", memory_id: int, topic_id: int, *, source: str, at: float, episode: str | None = None) -> None:
    if mind.db.execute("INSERT OR IGNORE INTO memory_topics VALUES (?, ?)", (memory_id, topic_id)).rowcount:
        evidence.add(mind, memory_id, "file", source, episode=episode, ts=at, note=_name(mind, topic_id))


def unfile(mind: "Mind", memory_id: int, topic_id: int, *, source: str, at: float) -> None:
    if mind.db.execute("DELETE FROM memory_topics WHERE memory_id=? AND topic_id=?", (memory_id, topic_id)).rowcount:
        evidence.add(mind, memory_id, "unfile", source, ts=at, note=_name(mind, topic_id))


def _name(mind: "Mind", topic_id: int) -> str:
    return mind.db.execute("SELECT name FROM topics WHERE id=?", (topic_id,)).fetchone()[0]


def of(mind: "Mind", memory_id: int) -> set[int]:
    """The topics a memory is filed in."""
    return {t for (t,) in mind.db.execute("SELECT topic_id FROM memory_topics WHERE memory_id=?", (memory_id,))}


def names_of(mind: "Mind", memory_ids: list[int]) -> dict[int, list[str]]:
    """The names of the topics each of these memories is filed in, leaving out any in the general topic."""
    names: dict[int, list[str]] = {}
    for mid, name in mind.db.execute(
            "SELECT x.memory_id, t.name FROM memory_topics x JOIN topics t ON t.id = x.topic_id"
            " WHERE x.memory_id IN (SELECT value FROM json_each(?))", (json.dumps(memory_ids),)):
        names.setdefault(mid, []).append(name)
    return names


def filed(mind: "Mind", topic_id: int) -> list[int]:
    """The memories filed in exactly this topic, current or not."""
    return [m for (m,) in mind.db.execute("SELECT memory_id FROM memory_topics WHERE topic_id=?", (topic_id,))]


def forget(mind: "Mind", gone: list[int]) -> None:
    mind.db.execute(f"DELETE FROM memory_topics WHERE memory_id IN ({','.join('?' * len(gone))})", gone)


# -- what a lookup over some of them can see ---------------------------------------------

def under(mind: "Mind", topics: Iterable[str]) -> list[int]:
    """The ids of these topics and of every topic under them."""
    names = list(dict.fromkeys(topics))
    return [i for n, i in ids(mind).items() if any(within(n, t) for t in names)] if names else []


def inside(topic_ids: list[int]) -> str:
    """Whether a memory, called `m`, is filed in any of these. The ids are the query's parameters."""
    return ("EXISTS (SELECT 1 FROM memory_topics x WHERE x.memory_id = m.id"
            f" AND x.topic_id IN ({','.join('?' * len(topic_ids))}))")


def visible(mind: "Mind", topics: Iterable[str]) -> tuple[str, list]:
    """Whether a memory, called `m`, is in the general topic, or in any of these or what is under them."""
    found = under(mind, topics)
    return (f"({IN_GENERAL} OR {inside(found)})", found) if found else (IN_GENERAL, [])
