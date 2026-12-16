"""Association: how strongly one memory brings another to mind (docs/primitives/ASSOCIATION.md).

Rules this module enforces:
- An association has no direction and no label: it is kept both ways, with nothing but a strength.
- It starts halfway, use moves it toward 1, and disuse halves it over HALF_LIFE. It is never severed
  by fading.
- What flows into any one memory is bounded, so popularity alone can't pull it into every recall.
- One to or from a superseded memory acts as one to or from the memory current in its place.
- It leads only to memories the lookup can already see.

It is born only with a fact, or by hand as a recorded change (tapestry.change). Once a mind is open, only this module writes
this table, always inside a transaction its caller holds (Mind.transaction).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Iterable

from tapestry import belief, memory

if TYPE_CHECKING:
    from tapestry.mind import Mind

TABLES = """
CREATE TABLE IF NOT EXISTS associations (
    src          INTEGER NOT NULL REFERENCES memories(id),
    dst          INTEGER NOT NULL REFERENCES memories(id),
    strength     REAL NOT NULL CHECK (strength BETWEEN 0 AND 1),
    last_used_at REAL NOT NULL,
    PRIMARY KEY (src, dst)
);
"""

# Untuned.
BORN_STRENGTH = 0.5
STRENGTHEN = 0.2
WEAKEN = 0.5        # weakening by hand halves a strength, as half a year unused would
HALF_LIFE = 180 * belief.DAY
FOLLOW = 0.25       # recall follows one only at this strength or more
INFLOW_CAP = 2.0    # past this, the strength flowing into one memory is scaled down


def faded(strength: float, last_used: float, now: float) -> float:
    """An association weakens without use, and is never severed."""
    return strength * 2 ** (-max(0.0, now - last_used) / HALF_LIFE)


def stronger(strength: float) -> float:
    return strength + STRENGTHEN * (1 - strength)


def link(mind: "Mind", pairs: Iterable[tuple[int, int]], *, at: float) -> None:
    """Associate each pair, leaving any already associated as it is."""
    mind.db.executemany("INSERT OR IGNORE INTO associations VALUES (?,?,?,?)",
                        [(a, b, BORN_STRENGTH, at) for x, y in pairs for a, b in ((x, y), (y, x))])


def strengthen(mind: "Mind", in_mind: list[int], *, at: float) -> int:
    """Strengthen what associates these memories with each other. Returns how many were."""
    marks = ",".join("?" * len(in_mind))
    rows = mind.db.execute(f"SELECT src, dst, strength, last_used_at FROM associations"
                           f" WHERE src IN ({marks}) AND dst IN ({marks})", [*in_mind, *in_mind]).fetchall()
    for src, dst, s, used in rows:
        mind.db.execute("UPDATE associations SET strength=?, last_used_at=? WHERE src=? AND dst=?",
                        (stronger(faded(s, used, at)), at, src, dst))
    return len(rows)


def of(mind: "Mind", memory_id: int, now: float) -> dict[int, float]:
    """What this memory is associated with, and how strongly now, before any bound on what flows in."""
    return {dst: faded(s, used, now) for dst, s, used in mind.db.execute(
        "SELECT dst, strength, last_used_at FROM associations WHERE src=?", (memory_id,))}


def between(mind: "Mind", src: int, dst: int) -> tuple[float, float] | None:
    """One way of an association: its strength when it was last used, and when that was."""
    return mind.db.execute("SELECT strength, last_used_at FROM associations WHERE src=? AND dst=?",
                           (src, dst)).fetchone()


def put(mind: "Mind", src: int, dst: int, to: tuple[float, float] | None) -> None:
    """Set one way of an association as a change says it was or is to be, or take it away."""
    mind.db.execute("DELETE FROM associations WHERE src=? AND dst=?", (src, dst))
    if to is not None:
        mind.db.execute("INSERT INTO associations VALUES (?,?,?,?)", (src, dst, *to))


def brought_to_mind(mind: "Mind", found: list[int], seen: Iterable[int], now: float, *, limit: int) -> dict:
    """What the associations of `found` lead to among the memories this lookup can see, strongest
    first, each with its strength and which of `found` led there. Strength from memories it can't
    see is never counted, so a topic that isn't searched leaves no trace here either."""
    if not found:
        return {}
    seen = set(seen)
    current, before = memory.replacements(mind)
    here = lambda m: current.get(m, m)
    ends = sorted({p for m in found for p in [m, *before.get(m, ())]})
    marks = ",".join("?" * len(ends))
    rows = mind.db.execute(
        f"SELECT src, dst, strength, last_used_at FROM associations WHERE src IN ({marks})", ends).fetchall()
    targets = {here(d) for _, d, _, _ in rows} & seen
    into = sorted({p for m in targets for p in [m, *before.get(m, ())]})
    if into:
        rows += mind.db.execute(
            f"SELECT src, dst, strength, last_used_at FROM associations"
            f" WHERE dst IN ({','.join('?' * len(into))})", into).fetchall()
    # Where an old memory and its replacement both lead to the same place, that is one link.
    links: dict[tuple[int, int], float] = {}
    for src, dst, s, used in rows:
        src, dst = here(src), here(dst)
        if src == dst or src not in seen or dst not in seen:
            continue
        links[src, dst] = max(links.get((src, dst), 0.0), faded(s, used, now))
    inflow: dict[int, float] = {}
    for (_, dst), s in links.items():
        inflow[dst] = inflow.get(dst, 0.0) + s
    reached: dict[int, tuple[float, str, int]] = {}
    for (src, dst), s in links.items():
        if src not in found or dst in found:
            continue
        s = s * min(1.0, INFLOW_CAP / inflow[dst])
        if s >= FOLLOW and (dst not in reached or reached[dst][0] < s):
            reached[dst] = (s, "association", src)
    return dict(sorted(reached.items(), key=lambda kv: -kv[1][0])[:limit])


def forget(mind: "Mind", gone: list[int]) -> None:
    marks = ",".join("?" * len(gone))
    mind.db.execute(f"DELETE FROM associations WHERE src IN ({marks}) OR dst IN ({marks})", [*gone, *gone])
