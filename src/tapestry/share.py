"""Share: a topic published from one mind as a knodule, and mounted read-only into others
(docs/capabilities/SHARE.md, docs/primitives/KNODULE.md).

A mounted knodule is a topic of the mind. Its memories are kept in the mind's own store beside
the mind's, each marked with the knodule and the identity it has there, so search, hints, belief,
filing and forgetting treat them like any other; what makes them the knodule's is how a newer
version and removal treat them.

Rules this module enforces:
- Every act here has a plan that says what would change, and nothing is done until it is asked
  for: publishing shows every memory that would go, and mounting a newer version or removing one
  shows what would be forgotten. Saying yes is the caller's job: the user's, through the agent
  or a command.
- A knodule's say-so is evidence from its publisher (source "knodule"), dated by the version that
  last stated it. It never carries the publisher's belief.
- Forgetting a knodule's memory in a mind keeps it out through every later version.
- Removing a knodule, or a version withdrawing a memory, forgets what nothing but the knodule
  supports. A memory the mind has its own evidence for stays, as the mind's own.
- Nothing a mind does reaches the knodule: publishing reads a mind, and mounting reads a file.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from tapestry import change
from tapestry.knodule import Knodule
from tapestry.mind import BORN_STRENGTH, _faded, _pack, topic_name, within

if TYPE_CHECKING:
    from tapestry.mind import Mind

_TABLES = """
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
# Evidence that says a memory is right, as against where it is filed or what replaced it.
_SUPPORT = ("observe", "confirm")
# Associations weaker than this aren't worth publishing: they barely carry recall anywhere.
_LINK_FLOOR = 0.05
_BATCH = 64


def _ready(mind: "Mind") -> None:
    if not mind.db.execute("SELECT 1 FROM sqlite_master WHERE name='knodules'").fetchone():
        mind.db.executescript(_TABLES)


def mounted(mind: "Mind") -> list[dict]:
    """The knodules this mind mounts: name, version, publisher, description and the topic it sits in."""
    if not mind.db.execute("SELECT 1 FROM sqlite_master WHERE name='knodules'").fetchone():
        return []
    return [{"name": n, "version": v, "publisher": p, "description": d, "topic": t,
             "memories": c, "published_at": at}
            for n, v, p, d, t, at, c in mind.db.execute(
                "SELECT k.name, k.version, k.publisher, k.description, t.name, k.published_at,"
                " (SELECT count(*) FROM knodule_memories km JOIN memories m ON m.id = km.memory_id"
                "  WHERE km.knodule = k.name AND m.superseded_by IS NULL)"
                " FROM knodules k JOIN topics t ON t.id = k.topic_id ORDER BY k.name")]


def marked(mind: "Mind", topics: list[dict]) -> list[dict]:
    """These topics, each one a knodule is mounted in saying which, as "name vN"."""
    at = {k["topic"]: f"{k['name']} v{k['version']}" for k in mounted(mind)}
    return [{**t, "knodule": at[t["name"]]} if t["name"] in at else t for t in topics]


def _key(name: str, identity: str) -> str:
    return f"knodule:{name}:{identity}"


def _identity(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:16]


# -- publishing ---------------------------------------------------------------------------

def publishing(mind: "Mind", topic: str, *, publisher: str, name: str | None = None,
               follows: Knodule | None = None, now: float | None = None) -> tuple[Knodule, int]:
    """The knodule publishing `topic` would make, without making it, and how many of its memories
    were left out because they came from another knodule. Every memory in it is in the result, so
    the owner can see all that would go before anything does."""
    topic = topic_name(topic)
    described = {t["name"]: t["description"] for t in mind.topics()}
    if topic not in described:
        raise ValueError(f"no topic {topic!r}")
    if not publisher.strip():
        raise ValueError("a knodule names its publisher")
    name = topic_name(name or topic.replace("/", "-"))
    if "/" in name:
        raise ValueError(f"a knodule's name is one word, not {name!r}")
    if follows is not None and follows.name != name:
        raise ValueError(f"this would be {name!r}, which doesn't follow {follows.name!r}")
    now = time.time() if now is None else now
    rows = mind.memories([topic])
    others = set()
    if mind.db.execute("SELECT 1 FROM sqlite_master WHERE name='knodule_memories'").fetchone():
        others = {m for (m,) in mind.db.execute("SELECT memory_id FROM knodule_memories")}
    keys = dict(mind.db.execute("SELECT id, key FROM memories"))
    held = [m for m in rows if m["id"] not in others]
    ident = {m["id"]: _identity(keys[m["id"]]) for m in held}
    replaces: dict[int, list[str]] = {}
    if follows is not None:
        published = {i for i in (m["id"] for m in follows.memories)}
        everywhere = {_identity(k): mid for mid, k in keys.items()}
        current, _ = mind._replacements()
        for old in published - set(ident.values()):
            was = everywhere.get(old)
            now_is = current.get(was) if was is not None else None
            if now_is in ident:
                replaces.setdefault(now_is, []).append(old)
    rel = lambda t: "" if t == topic else t[len(topic) + 1:]
    memories = tuple({"id": ident[m["id"]], "content": m["content"], "volatility": m["volatility"],
                      "topics": sorted({rel(t) for t in m["topics"] if within(t, topic)}),
                      "replaces": sorted(replaces.get(m["id"], []))} for m in held)
    topics = tuple({"name": rel(t), "description": d} for t, d in sorted(described.items()) if within(t, topic))
    links = []
    for mid in ident:
        for dst, s in mind.associations(mid, now).items():
            if dst in ident and s >= _LINK_FLOOR:
                links.append((ident[mid], ident[dst], round(s, 3)))
    return Knodule(name=name, description=described[topic], publisher=publisher.strip(),
                   version=follows.version + 1 if follows else 1,
                   follows=follows.version if follows else None, published_at=now, topics=topics,
                   memories=memories, associations=tuple(sorted(links))), len(rows) - len(held)


# -- mounting -----------------------------------------------------------------------------

@dataclass
class Mounting:
    """What mounting a knodule would do. Nothing in it has happened yet."""
    name: str
    version: int
    publisher: str
    topic: str
    was: int | None                   # the version mounted now, if any
    new: list[dict] = field(default_factory=list)          # memories it would add
    repeated: list[int] = field(default_factory=list)      # memories it says again, which it confirms
    replaced: dict[int, str] = field(default_factory=dict)  # memory -> the identity that replaces it
    forgotten: list[int] = field(default_factory=list)     # withdrawn, and supported by nothing else
    kept: list[int] = field(default_factory=list)          # withdrawn, but the mind has its own evidence
    adopted: dict[str, int] = field(default_factory=dict)  # kept as the mind's own when it was last removed
    skipped: int = 0                  # memories this mind forgot, which stay forgotten

    @property
    def nothing(self) -> bool:
        return self.was == self.version


def _held(mind: "Mind", name: str) -> dict[str, int]:
    return {i: m for i, m in mind.db.execute(
        "SELECT identity, memory_id FROM knodule_memories WHERE knodule=?", (name,))}


def _only_the_knodule(mind: "Mind", ids: list[int]) -> tuple[list[int], list[int]]:
    """Of these memories, those nothing but a knodule supports, and those the mind has its own
    evidence for."""
    own = {m for (m,) in mind.db.execute(
        f"SELECT DISTINCT memory_id FROM evidence WHERE memory_id IN ({','.join('?' * len(ids))})"
        f" AND kind IN {_SUPPORT} AND source != 'knodule'", ids)} if ids else set()
    return [m for m in ids if m not in own], [m for m in ids if m in own]


def mounting(mind: "Mind", k: Knodule, *, topic: str | None = None) -> Mounting:
    """What mounting `k` would do, without doing it."""
    _ready(mind)
    row = mind.db.execute("SELECT k.version, t.name FROM knodules k JOIN topics t ON t.id = k.topic_id"
                          " WHERE k.name=?", (k.name,)).fetchone()
    if row is None:
        where = topic_name(topic or k.name)
        if taken := mind.db.execute("SELECT k.name FROM knodules k JOIN topics t ON t.id = k.topic_id"
                                    " WHERE t.name=?", (where,)).fetchone():
            raise ValueError(f"the knodule {taken[0]!r} is mounted in {where!r} already")
        plan = Mounting(k.name, k.version, k.publisher, where, None)
    else:
        if topic and topic_name(topic) != row[1]:
            raise ValueError(f"{k.name!r} is mounted in {row[1]!r}; a newer version goes where it is")
        if k.version < row[0]:
            raise ValueError(f"{k.name} v{row[0]} is mounted; v{k.version} is older")
        plan = Mounting(k.name, k.version, k.publisher, row[1], row[0])
        if plan.nothing:
            return plan
    held = _held(mind, k.name)
    current = {i for i, m in held.items() if mind.superseded_by(m) is None}
    incoming = {m["id"] for m in k.memories}
    for m in k.memories:
        if m["id"] in held:
            if m["id"] in current:
                plan.repeated.append(held[m["id"]])
        elif mine := mind.db.execute("SELECT id FROM memories WHERE key=?", (_key(k.name, m["id"]),)).fetchone():
            plan.adopted[m["id"]] = mine[0]
        elif mind.recorded(_key(k.name, m["id"])):
            plan.skipped += 1
        else:
            plan.new.append(m)
        for old in m["replaces"]:
            if old in held and old not in incoming and m["id"] not in held:
                plan.replaced[held[old]] = m["id"]
    gone = [m for i, m in held.items() if i not in incoming and m not in plan.replaced]
    plan.forgotten, plan.kept = _only_the_knodule(mind, gone)
    return plan


def mount(mind: "Mind", k: Knodule, plan: Mounting, *, by: str = "agent", session: str | None = None,
          now: float | None = None) -> Mounting:
    """Do what `plan` says. The plan must be the one mounting() just gave for this knodule."""
    if plan.nothing:
        return plan
    now = time.time() if now is None else now
    # The topic it sits in and those under it, as changes, so the user can see where it went.
    for t in sorted(k.topics, key=lambda t: t["name"].count("/") if t["name"] else -1):
        full = plan.topic if not t["name"] else f"{plan.topic}/{t['name']}"
        if not mind.db.execute("SELECT 1 FROM topics WHERE name=?", (full,)).fetchone():
            change.describe(mind, full, t["description"] or f"From the knodule {k.name}.",
                            reason=f"mounting the knodule {k.name}", session=session, by=by, now=now)
    if not mind.db.execute("SELECT 1 FROM topics WHERE name=?", (plan.topic,)).fetchone():
        change.describe(mind, plan.topic, k.description, reason=f"mounting the knodule {k.name}",
                        session=session, by=by, now=now)
    vectors = []
    for i in range(0, len(plan.new), _BATCH):
        vectors.extend(mind._encode([m["content"] for m in plan.new[i:i + _BATCH]]))
    said = f"knodule:{k.name}@{k.version}"
    note = f"{k.name} v{k.version}, published by {k.publisher} (as the knodule says)"
    tids = {name: tid for tid, name in mind.db.execute("SELECT id, name FROM topics")}
    with mind.db:
        mind.db.execute("BEGIN IMMEDIATE")
        mind.db.execute(
            "INSERT INTO knodules VALUES (?,?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET version=excluded.version,"
            " publisher=excluded.publisher, description=excluded.description, published_at=excluded.published_at",
            (k.name, k.version, k.publisher, k.description, k.published_at, tids[plan.topic], now))
        ids = _held(mind, k.name)
        for m, vec in zip(plan.new, vectors):
            mid = mind._next_id()
            mind.db.execute(
                "INSERT INTO memories(id, content, key, created_at, embedding, embedding_model, volatility)"
                " VALUES (?,?,?,?,?,?,?)", (mid, m["content"], _key(k.name, m["id"]), now, _pack(vec),
                                            mind._model_tag, m["volatility"]))
            mind.db.execute("INSERT INTO knodule_memories VALUES (?,?,?)", (mid, k.name, m["id"]))
            mind._evidence(mid, "observe", "knodule", ts=k.published_at, trigger=said, note=note)
            for t in m["topics"]:
                full = plan.topic if not t else f"{plan.topic}/{t}"
                mind._file(mid, tids[full], full, "knodule", now, None)
            ids[m["id"]] = mid
        for identity, mid in plan.adopted.items():
            mind.db.execute("INSERT INTO knodule_memories VALUES (?,?,?)", (mid, k.name, identity))
            ids[identity] = mid
            if mind.superseded_by(mid) is None:
                plan.repeated.append(mid)
        for mid in plan.repeated:
            mind._evidence(mid, "confirm", "knodule", ts=k.published_at, trigger=said, note=note)
        for old, identity in plan.replaced.items():
            new = ids[identity]
            if mind.superseded_by(old) is None:
                mind._supersede(old, new, "knodule", k.published_at, None)
            mind.db.executemany("INSERT OR IGNORE INTO associations VALUES (?,?,?,?)",
                                [(new, old, BORN_STRENGTH, now), (old, new, BORN_STRENGTH, now)])
        for src, dst, s in k.associations:
            if src in ids and dst in ids:
                mind.db.execute("INSERT OR IGNORE INTO associations VALUES (?,?,?,?)", (ids[src], ids[dst], s, now))
        _let_go(mind, plan.forgotten, plan.kept)
    mind.scrub()
    return plan


def _let_go(mind: "Mind", forgotten: list[int], kept: list[int]) -> None:
    """Forget what nothing but the knodule supports, and keep the rest as the mind's own, inside
    the caller's transaction. Nothing is remembered as forgotten, so mounting it again brings it back."""
    if forgotten:
        restored = [r[0] for r in mind.db.execute(
            f"SELECT id FROM memories WHERE superseded_by IN ({','.join('?' * len(forgotten))})", forgotten)]
        mind._take(forgotten, [r for r in restored if r not in forgotten], words=False)
        mind._took(forgotten)
    mind.db.executemany("DELETE FROM knodule_memories WHERE memory_id=?", [(m,) for m in kept])


# -- removing -----------------------------------------------------------------------------

@dataclass
class Removing:
    name: str
    topic: str
    forgotten: list[int]   # supported by nothing but the knodule
    kept: list[int]        # the mind has its own evidence for these, so they stay as its own


def removing(mind: "Mind", name: str) -> Removing:
    """What removing a knodule would forget and keep, without doing it."""
    _ready(mind)
    row = mind.db.execute("SELECT t.name FROM knodules k JOIN topics t ON t.id = k.topic_id WHERE k.name=?",
                          (name,)).fetchone()
    if row is None:
        raise KeyError(f"no knodule {name!r} is mounted")
    forgotten, kept = _only_the_knodule(mind, sorted(_held(mind, name).values()))
    return Removing(name, row[0], forgotten, kept)


def remove(mind: "Mind", plan: Removing) -> Removing:
    with mind.db:
        mind.db.execute("BEGIN IMMEDIATE")
        _let_go(mind, plan.forgotten, plan.kept)
        mind.db.execute("DELETE FROM knodule_memories WHERE knodule=?", (plan.name,))
        mind.db.execute("DELETE FROM knodules WHERE name=?", (plan.name,))
    mind.scrub()
    return plan
