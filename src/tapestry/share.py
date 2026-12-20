"""Share: a topic published from one mind as a knodule, and mounted read-only into others
(docs/capabilities/SHARE.md, docs/primitives/KNODULE.md).

A mounted knodule is a topic of the mind. Its memories are kept in the mind's own store beside
the mind's, each marked with the knodule and the identity it has there, so search, hints, belief,
filing and forgetting treat them like any other; what makes them the knodule's is how a newer
version and removal treat them.

Rules this module enforces:
- Every act here has a plan that says what would change, and nothing is done until it is asked
  for: publishing shows every memory that would go, mounting shows what it would add, replace and
  withdraw, and removing shows what would be forgotten. Saying yes is the caller's job: the user's,
  through the agent or a command, or the place's, whose knodules its sessions mount.
- A knodule's say-so is evidence from its publisher (source "knodule"), dated by the version that
  last stated it. It never carries the publisher's belief.
- Forgetting a knodule's memory in a mind keeps it out through every later version.
- A newer version withdraws what it no longer holds and nothing else supports, as a source read
  again does, and says again what it holds that an earlier one withdrew. Removing a knodule forgets
  what nothing but the knodule supports. Either way, a memory the mind has its own evidence for
  stays, as the mind's own.
- A place's knodules are mounted under the place's topic, and a place never removes one.
- Nothing a mind does reaches the knodule: publishing reads a mind, and mounting reads a file.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from tapestry import association, change, evidence, knodule, memory, topic as topic_
from tapestry.knodule import Invalid, Knodule
from tapestry.memory import CURRENT
from tapestry.topic import topic_name, within

if TYPE_CHECKING:
    from tapestry.mind import Mind

_BATCH = 64


def mounted(mind: "Mind") -> list[dict]:
    """The knodules this mind mounts: name, version, publisher, description and the topic it sits in."""
    if not mind.db.execute("SELECT 1 FROM sqlite_master WHERE name='knodules'").fetchone():
        return []
    return [{"name": n, "version": v, "publisher": p, "description": d, "topic": t,
             "memories": c, "published_at": at}
            for n, v, p, d, t, at, c in mind.db.execute(
                "SELECT k.name, k.version, k.publisher, k.description, t.name, k.published_at,"
                " (SELECT count(*) FROM knodule_memories km JOIN memories m ON m.id = km.memory_id"
                f"  WHERE km.knodule = k.name AND {CURRENT})"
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
    others = set(knodule.came_from(mind, [m["id"] for m in rows]))
    keys = dict(mind.db.execute("SELECT id, key FROM memories"))
    held = [m for m in rows if m["id"] not in others]
    ident = {m["id"]: _identity(keys[m["id"]]) for m in held}
    replaces: dict[int, list[str]] = {}
    if follows is not None:
        published = {i for i in (m["id"] for m in follows.memories)}
        everywhere = {_identity(k): mid for mid, k in keys.items()}
        current, _ = memory.replacements(mind)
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
    links = {tuple(sorted((ident[mid], ident[other]))) for mid in ident
             for other in mind.associations(mid, now) if other in ident}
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
    withdrawn: list[int] = field(default_factory=list)     # no longer held, and supported by nothing else
    kept: list[int] = field(default_factory=list)          # no longer held, but the mind has its own evidence
    said_again: list[int] = field(default_factory=list)    # an earlier version withdrew these, and this holds them
    adopted: dict[str, int] = field(default_factory=dict)  # kept as the mind's own when it was last removed
    skipped: int = 0                  # memories this mind forgot, which stay forgotten

    @property
    def nothing(self) -> bool:
        return self.was == self.version


def _only_the_knodule(mind: "Mind", ids: list[int]) -> tuple[list[int], list[int]]:
    """Of these memories, those nothing but a knodule supports, and those the mind has its own
    evidence for."""
    own = evidence.said_by_another(mind, ids, "knodule")
    return [m for m in ids if m not in own], [m for m in ids if m in own]


def mounting(mind: "Mind", k: Knodule, *, topic: str | None = None) -> Mounting:
    """What mounting `k` would do, without doing it."""
    knodule.ready(mind)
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
    held = knodule.given(mind, k.name)
    current = {i for i, m in held.items() if mind.current(m)}
    incoming = {m["id"] for m in k.memories}
    for m in k.memories:
        if m["id"] in held:
            if m["id"] in current:
                plan.repeated.append(held[m["id"]])
            elif mind.superseded_by(held[m["id"]]) is None:
                plan.said_again.append(held[m["id"]])
        elif mine := memory.held(mind, _key(k.name, m["id"])):
            plan.adopted[m["id"]] = mine
        elif mind.recorded(_key(k.name, m["id"])):
            plan.skipped += 1
        else:
            plan.new.append(m)
        for old in m["replaces"]:
            if old in held and old not in incoming and m["id"] not in held:
                plan.replaced[held[old]] = m["id"]
    gone = [m for i, m in held.items() if i not in incoming and i in current and m not in plan.replaced]
    plan.withdrawn, plan.kept = _only_the_knodule(mind, gone)
    return plan


def mount(mind: "Mind", k: Knodule, plan: Mounting, *, by: str = "agent", session: str | None = None,
          now: float | None = None) -> Mounting:
    """Do what `plan` says. The plan must be the one mounting() just gave for this knodule."""
    if plan.nothing:
        return plan
    now = time.time() if now is None else now
    vectors = []
    for i in range(0, len(plan.new), _BATCH):
        vectors.extend(mind._encode([m["content"] for m in plan.new[i:i + _BATCH]]))
    said = f"knodule:{k.name}@{k.version}"
    note = f"{k.name} v{k.version}, published by {k.publisher} (as the knodule says)"
    with mind.transaction():
        # The topic it sits in and those under it, as changes, so the user can see where it went.
        for t in sorted(k.topics, key=lambda t: t["name"].count("/") if t["name"] else -1):
            full = plan.topic if not t["name"] else f"{plan.topic}/{t['name']}"
            if topic_.id_of(mind, full) is None:
                change.describe(mind, full, t["description"] or f"From the knodule {k.name}.",
                                reason=f"mounting the knodule {k.name}", session=session, by=by, now=now)
        if topic_.id_of(mind, plan.topic) is None:
            change.describe(mind, plan.topic, k.description, reason=f"mounting the knodule {k.name}",
                            session=session, by=by, now=now)
        tids = topic_.ids(mind)
        knodule.put(mind, k, tids[plan.topic], now)
        ids = knodule.given(mind, k.name)
        for m, vector in zip(plan.new, vectors):
            mid = memory.add(mind, m["content"], key=_key(k.name, m["id"]), at=now, vector=vector,
                             volatility=m["volatility"])
            knodule.gave(mind, k.name, m["id"], mid)
            evidence.add(mind, mid, "observe", "knodule", ts=k.published_at, trigger=said, note=note)
            for t in m["topics"]:
                topic_.file(mind, mid, tids[plan.topic if not t else f"{plan.topic}/{t}"], source="knodule", at=now)
            ids[m["id"]] = mid
        for identity, mid in plan.adopted.items():
            knodule.gave(mind, k.name, identity, mid)
            ids[identity] = mid
            if mind.current(mid):
                plan.repeated.append(mid)
        for mid in plan.said_again:
            memory.said_again(mind, mid, source="knodule", at=k.published_at, trigger=said, note=note)
        for mid in plan.repeated:
            evidence.add(mind, mid, "confirm", "knodule", ts=k.published_at, trigger=said, note=note)
        for old, identity in plan.replaced.items():
            if mind.current(old):
                memory.supersede(mind, old, ids[identity], source="knodule", at=k.published_at)
            association.link(mind, [(ids[identity], old)], at=now)
        association.link(mind, [(ids[a], ids[b]) for a, b in k.associations if a in ids and b in ids], at=now)
        for mid in plan.withdrawn:
            memory.withdraw(mind, mid, source="knodule", at=k.published_at, trigger=said,
                            note=f"no longer held by {k.name} v{k.version}")
        knodule.forget(mind, plan.kept)
    return plan


# -- a place's knodules -------------------------------------------------------------------

def from_place(mind: "Mind", place: str, carried: list[dict], *, session: str | None = None,
               now: float | None = None) -> list[str]:
    """Mount each knodule a place carries that the mind doesn't hold yet, under the place's topic,
    and each newer version of one it holds, where it is. Each of `carried` is a file the place
    carries, as the session's side read it: {"path", "knodule"}, or {"path", "error"} when it
    couldn't. One the place names rather than holds also has the "name" it is called there, and says
    it is "behind", and why, when only the copy read last could be had. Returns what the session is
    told: what was mounted, what couldn't be, where the mind holds a newer version than the place
    carries, and what is mounted under the place's topic that the place no longer carries."""
    told, carries = [], set()
    for c in carried:
        if c.get("name"):
            carries.add(c["name"])
        if c.get("behind"):
            told.append(f"The knodule {c.get('path')} couldn't be looked up ({c['behind']}), so this place carries "
                        "the copy read last.")
        try:
            if c.get("error"):
                raise Invalid(c["error"])
            k = Knodule.parse(c.get("knodule"))
            if c.get("name", k.name) != k.name:
                raise Invalid(f"what is there is the knodule {k.name!r}")
            carries.add(k.name)
            mounted_now = {m["name"]: m["version"] for m in mounted(mind)}
            if k.name in mounted_now and k.version <= mounted_now[k.name]:
                if k.version < mounted_now[k.name]:
                    told.append(f"This place carries {k.name} v{k.version}, but v{mounted_now[k.name]} is mounted"
                                " already, and stays.")
                continue
            plan = mounting(mind, k, topic=None if k.name in mounted_now else f"{place}/{k.name}")
            mount(mind, k, plan, by="place", session=session, now=now)
        except (Invalid, ValueError) as e:
            told.append(f"The knodule {c.get('path')} in this place couldn't be mounted ({e}); nothing was mounted from it.")
            continue
        told.append(f"Mounted {k.name} v{k.version} from this place in {plan.topic}, published by {k.publisher}"
                    f" (as it says; not verified): {len(plan.new)} memories added, "
                    f"{len(plan.repeated) + len(plan.adopted) + len(plan.said_again)} confirmed, "
                    f"{len(plan.replaced)} replaced and {len(plan.withdrawn)} withdrawn.")
    for m in mounted(mind):
        if m["topic"] == f"{place}/{m['name']}" and m["name"] not in carries:
            told.append(f"{m['name']} v{m['version']} is mounted in {m['topic']}, but this place no longer carries"
                        " it. It stays until the user asks to remove it.")
    return told


def opened_by_place(mind: "Mind", carried: list[dict]) -> list[str]:
    """The topics the knodules a place carries are mounted in, wherever each is, which a session
    there starts with open. One that couldn't be read this time is still carried."""
    names = {c.get("name") or (c["knodule"].get("name") if isinstance(c.get("knodule"), dict) else None)
             for c in carried}
    return [m["topic"] for m in mounted(mind) if m["name"] in names]


# -- removing -----------------------------------------------------------------------------

@dataclass
class Removing:
    name: str
    topic: str
    forgotten: list[int]   # supported by nothing but the knodule
    kept: list[int]        # the mind has its own evidence for these, so they stay as its own


def removing(mind: "Mind", name: str) -> Removing:
    """What removing a knodule would forget and keep, without doing it."""
    knodule.ready(mind)
    row = mind.db.execute("SELECT t.name FROM knodules k JOIN topics t ON t.id = k.topic_id WHERE k.name=?",
                          (name,)).fetchone()
    if row is None:
        raise KeyError(f"no knodule {name!r} is mounted")
    forgotten, kept = _only_the_knodule(mind, sorted(knodule.given(mind, name).values()))
    return Removing(name, row[0], forgotten, kept)


def remove(mind: "Mind", plan: Removing) -> Removing:
    with mind.transaction():
        # Nothing is remembered as forgotten, so mounting the knodule again brings these back.
        mind.let_go(plan.forgotten, words=False)
        knodule.forget(mind, plan.kept)
        knodule.remove(mind, plan.name)
    mind.scrub()
    return plan
