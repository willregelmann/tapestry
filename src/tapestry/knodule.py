"""Knodule: a topic published for other minds to mount, the way a skill is installed
(docs/primitives/KNODULE.md).

Rules this module enforces:
- A knodule carries facts, never their history: memories, how quickly each kind of thing
  changes, the associations among them and its topics' descriptions. Loading refuses anything
  else, so evidence, belief, episodes, anyone's words or other topics a memory was filed in
  can't travel inside one.
- Every memory is one fact in words of its own, with an identity it keeps across versions.
- A version says which version it follows and which earlier memories it replaces.
- A knodule's associations join only its own memories, and say which memories are associated, never
  how strongly: strength is one mind's use of a link, so a mounting mind starts each one fresh.
- A knodule is never written to by a mind that mounts it: nothing here changes a file once read.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from tapestry import belief
from tapestry.topic import topic_name

if TYPE_CHECKING:
    from tapestry.mind import Mind

FORMAT = "tapestry-knodule/2"
# How many items each format's associations have. The first gave each the publisher's strength as a
# third, which is read and ignored.
_READS = {"tapestry-knodule/1": 3, FORMAT: 2}
_TOP = {"format", "name", "description", "publisher", "version", "follows", "published_at",
        "topics", "memories", "associations"}
_TOPIC = {"name", "description"}
_MEMORY = {"id", "content", "volatility", "topics", "replaces"}


class Invalid(ValueError):
    """What was given isn't a knodule this version can mount."""


@dataclass(frozen=True)
class Knodule:
    name: str
    description: str
    publisher: str            # who it says published it; nothing here verifies that
    version: int
    follows: int | None       # the version this one follows
    published_at: float
    topics: tuple[dict, ...]  # {"name": under the knodule's own topic ("" for that topic), "description"}
    memories: tuple[dict, ...]  # {"id", "content", "volatility", "topics", "replaces"}
    associations: tuple[tuple[str, str], ...]   # each pair once, in sorted order

    def as_dict(self) -> dict:
        return {"format": FORMAT, "name": self.name, "description": self.description,
                "publisher": self.publisher, "version": self.version, "follows": self.follows,
                "published_at": self.published_at, "topics": [dict(t) for t in self.topics],
                "memories": [dict(m) for m in self.memories],
                "associations": [list(a) for a in self.associations]}

    def dump(self, path: Path | str) -> None:
        Path(path).write_text(json.dumps(self.as_dict(), indent=1, ensure_ascii=False) + "\n")

    @classmethod
    def load(cls, path: Path | str) -> "Knodule":
        try:
            raw = json.loads(Path(path).read_text())
        except (OSError, ValueError) as e:
            raise Invalid(f"{path} can't be read as a knodule ({e})") from e
        return cls.parse(raw)

    @classmethod
    def parse(cls, raw: dict) -> "Knodule":
        try:
            return cls._parse(raw)
        except Invalid:
            raise
        except (ValueError, TypeError, KeyError) as e:
            raise Invalid(f"not a knodule this version can mount ({e})") from e

    @classmethod
    def _parse(cls, raw: dict) -> "Knodule":
        if not isinstance(raw, dict) or raw.get("format") not in _READS:
            raise Invalid(f"not a knodule this version reads (expected format {FORMAT!r})")
        if extra := set(raw) - _TOP:
            raise Invalid(f"a knodule carries facts, never {', '.join(sorted(extra))}")
        name = topic_name(str(raw.get("name") or ""))
        if "/" in name:
            raise Invalid(f"a knodule's name is one word, not {name!r}")
        version, follows = raw.get("version"), raw.get("follows")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise Invalid("a knodule's version is a whole number from 1")
        if follows is not None and (not isinstance(follows, int) or not 1 <= follows < version):
            raise Invalid("a knodule follows an earlier version, or none")
        if not str(raw.get("publisher") or "").strip():
            raise Invalid("a knodule names its publisher")
        topics = []
        for t in raw.get("topics") or []:
            if not isinstance(t, dict) or set(t) - _TOPIC:
                raise Invalid(f"a topic has a name and a description, got {t!r}")
            topics.append({"name": _under(t.get("name") or ""), "description": str(t.get("description") or "")})
        known_topics = {t["name"] for t in topics} | {""}
        memories, ids = [], set()
        for m in raw.get("memories") or []:
            if not isinstance(m, dict) or set(m) - _MEMORY:
                extra = sorted(set(m) - _MEMORY) if isinstance(m, dict) else m
                raise Invalid(f"a memory in a knodule carries only what it says, never {extra}")
            mid, content = str(m.get("id") or ""), str(m.get("content") or "").strip()
            if not mid or mid in ids:
                raise Invalid("every memory in a knodule has an identity of its own")
            if not content:
                raise Invalid(f"memory {mid} says nothing")
            vol = m.get("volatility")
            if vol is not None and vol not in belief.HALF_LIFE:
                raise Invalid(f"memory {mid} has an unknown volatility {vol!r}")
            where = [_under(t) for t in m.get("topics") or []]
            if missing := set(where) - known_topics:
                raise Invalid(f"memory {mid} is filed in {sorted(missing)}, which the knodule doesn't describe")
            ids.add(mid)
            memories.append({"id": mid, "content": content, "volatility": vol, "topics": where or [""],
                             "replaces": [str(r) for r in m.get("replaces") or []]})
        associations = set()
        for a in raw.get("associations") or []:
            if len(a) != _READS[raw["format"]]:
                raise Invalid(f"an association in a {raw['format']} knodule is {_READS[raw['format']]} items, not {a!r}")
            src, dst = a[:2]
            if src not in ids or dst not in ids:
                raise Invalid("a knodule's associations join only its own memories")
            associations.add(tuple(sorted((str(src), str(dst)))))
        return cls(name=name, description=str(raw.get("description") or "").strip(),
                   publisher=str(raw["publisher"]).strip(), version=version, follows=follows,
                   published_at=float(raw.get("published_at") or 0.0), topics=tuple(topics),
                   memories=tuple(memories), associations=tuple(sorted(associations)))


def _under(name: str) -> str:
    """A topic's name under the knodule's own topic: "" for that topic itself."""
    name = name.strip().strip("/")
    return topic_name(name) if name else ""


# -- the knodules a mind mounts ----------------------------------------------------------
#
# Which knodules a mind mounts, where, and which of its memories came from each, under the identity
# each has there. Once a mind is open, only this module writes these tables. They are kept out of the mind's own schema,
# so a mind that has never mounted one is still one the viewer can read without changing it.

TABLES = """
CREATE TABLE IF NOT EXISTS knodules (
    name         TEXT PRIMARY KEY,
    version      INTEGER NOT NULL,
    publisher    TEXT NOT NULL,
    description  TEXT NOT NULL,
    published_at REAL NOT NULL,
    topic_id     INTEGER NOT NULL REFERENCES topics(id),
    mounted_at   REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS knodule_memories (
    memory_id INTEGER PRIMARY KEY REFERENCES memories(id),
    knodule   TEXT NOT NULL REFERENCES knodules(name),
    identity  TEXT NOT NULL,
    UNIQUE (knodule, identity)
);
"""


def _exists(mind: "Mind") -> bool:
    return mind.db.execute("SELECT 1 FROM sqlite_master WHERE name='knodules'").fetchone() is not None


def ready(mind: "Mind") -> None:
    """Make the tables, outside any transaction: a script would end one that is open."""
    if not _exists(mind):
        mind.db.executescript(TABLES)


def mounted_in(mind: "Mind", topic_id: int) -> str | None:
    """The name of the knodule mounted in exactly this topic."""
    row = _exists(mind) and mind.db.execute("SELECT name FROM knodules WHERE topic_id=?", (topic_id,)).fetchone()
    return row[0] if row else None


def put(mind: "Mind", k: Knodule, topic_id: int, at: float) -> None:
    """This version of the knodule is mounted, in the topic it was first mounted in."""
    mind.db.execute(
        "INSERT INTO knodules VALUES (?,?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET version=excluded.version,"
        " publisher=excluded.publisher, description=excluded.description, published_at=excluded.published_at",
        (k.name, k.version, k.publisher, k.description, k.published_at, topic_id, at))


def remove(mind: "Mind", name: str) -> None:
    mind.db.execute("DELETE FROM knodule_memories WHERE knodule=?", (name,))
    mind.db.execute("DELETE FROM knodules WHERE name=?", (name,))


def gave(mind: "Mind", name: str, identity: str, memory_id: int) -> None:
    mind.db.execute("INSERT INTO knodule_memories VALUES (?,?,?)", (memory_id, name, identity))


def given(mind: "Mind", name: str) -> dict[str, int]:
    """The memories a mounted knodule gave, by the identity each has in it."""
    return dict(mind.db.execute("SELECT identity, memory_id FROM knodule_memories WHERE knodule=?", (name,)))


def came_from(mind: "Mind", memory_ids: list[int]) -> dict[int, str]:
    """Which knodule each of these memories is mounted from, as "name vN"
    (docs/capabilities/SHARE.md: a knodule's memories always say which knodule they came from)."""
    if not memory_ids or not _exists(mind):
        return {}
    return {mid: f"{name} v{version}" for mid, name, version in mind.db.execute(
        f"SELECT km.memory_id, k.name, k.version FROM knodule_memories km JOIN knodules k ON k.name = km.knodule"
        f" WHERE km.memory_id IN ({','.join('?' * len(memory_ids))})", memory_ids)}


def forget(mind: "Mind", memory_ids: list[int]) -> None:
    """These memories are no longer any knodule's: they are going, or are the mind's own now."""
    if memory_ids and _exists(mind):
        mind.db.execute(f"DELETE FROM knodule_memories WHERE memory_id IN ({','.join('?' * len(memory_ids))})", memory_ids)
