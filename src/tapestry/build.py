"""Building a knodule from sources the owner chooses (docs/interfaces/COMMANDS.md, Build).

The knodule is a topic of a mind kept for it alone, so it holds only what its sources say
(docs/capabilities/SHARE.md). Building again reads each source again: what didn't change keeps its
memories and their identities, a changed passage is drawn again and supersedes what it said before,
and a source no longer among them is gone, so what only it said is withdrawn. The knodule then
follows the version it was built from.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from tapestry import consolidate, episode, share, sources
from tapestry.knodule import Knodule
from tapestry.mind import Mind


@dataclass(frozen=True)
class Source:
    """A file read as a source, by the address it is known by."""
    address: str
    title: str
    sections: tuple[tuple[str, str], ...]

    @classmethod
    def markdown(cls, path: Path, address: str) -> "Source":
        """Raises sources.Unreadable, OSError or UnicodeDecodeError when it can't be read."""
        page = sources.markdown(path.read_text(encoding="utf-8"), path.name)
        return cls(address, page["title"], tuple(page["sections"]))

    def text(self) -> str:
        return "\n\n".join(f"{h}\n{t}" if h else t for h, t in self.sections)


@dataclass
class Read:
    """What reading the sources again did, before anything was drawn."""
    read: list[str]        # addresses whose words changed, or that are new
    unchanged: int
    gone: dict[str, int]   # address -> memories only it said, which are no longer current


def read(mind: Mind, name: str, found: list[Source], description: str | None) -> Read:
    """Read the sources into the knodule's topic, and say that every source read before and not
    among them now is gone."""
    if description is None and name not in {t["name"] for t in mind.topics()}:
        raise ValueError(f"the first build of {name!r} needs a description of what it holds")
    mind.topic(name, description)
    known = {a for (a,) in mind.db.execute("SELECT DISTINCT address FROM source_readings")}
    done = Read([], 0, {})
    for s in found:
        if mind.said_now(s.address) == {episode.passage(t) for t in _texts(s)}:
            done.unchanged += 1
            continue
        episode.Episode.read(mind, None, address=s.address, title=s.title, topic=name, passages=list(s.sections))
        done.read.append(s.address)
    for address in sorted(known - {s.address for s in found}):
        if mind.said_now(address):
            done.gone[address] = len(mind.source_says(address, []))
    return done


def _texts(s: Source) -> list[str]:
    return [f"{h}\n{t}" if h else t for h, t in s.sections]


def draw(open_mind: Callable[[], Mind], drawer, *, workers: int = 4,
         said: Callable[[str], object] = lambda line: None) -> dict:
    """Draw every reading that is waiting, several at once, each on a connection of its own.
    Returns the totals. Raises when one can't be drawn, after the rest are."""
    with closing(open_mind()) as mind:
        waiting = [e.id for e in episode.waiting(mind)]

    def one(eid: str) -> dict:
        with closing(open_mind()) as m:
            ep = episode.Episode._load(m, eid)
            return {"address": ep.address, **consolidate.draw_episode(m, ep, drawer)}

    totals: dict[str, float] = {"sources": 0}
    failed = []
    with ThreadPoolExecutor(max(1, workers)) as pool:
        futures = [pool.submit(one, eid) for eid in waiting]
        for n, f in enumerate(futures, 1):
            try:
                stats = f.result()
            except Exception as e:
                failed.append(f"{type(e).__name__}: {e}")
                said(f"[{n}/{len(waiting)}] failed: {type(e).__name__}: {e}")
                continue
            totals["sources"] += 1
            for k, v in stats.items():
                if isinstance(v, (int, float)):
                    totals[k] = totals.get(k, 0) + v
            said(f"[{n}/{len(waiting)}] {stats['address']}: "
                 + ", ".join(f"{k} {v}" for k, v in stats.items() if k != "address" and v))
    if failed:
        raise RuntimeError(f"{len(failed)} of {len(waiting)} sources couldn't be drawn ({failed[0]}); "
                           "building again draws them")
    return totals


def publishing(mind: Mind, name: str, *, publisher: str, out: Path) -> tuple[Knodule, int]:
    """The knodule the topic would make, following the version at `out` when there is one."""
    follows = Knodule.load(out) if out.exists() else None
    return share.publishing(mind, name, publisher=publisher, name=name, follows=follows)
