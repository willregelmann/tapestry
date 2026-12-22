"""Recall: what a mind holds that bears on a moment (docs/capabilities/RECALL.md).

search() is the deliberate path: everything found, best first, and what that brings to mind. The
automatic path shows highlights and hints, never everything found. Highlights are the few memories
that clearly bear on the moment, shown in full. Hints say where more may be: further matches in the
topics searched, and unopened topics that hold something bearing on it, named but never opened.
Context is the agent's to spend, so it follows a hint with tapestry_recall when it decides to.

Rules this module enforces:
- It sees the general topic plus the topics it's given, and a topic it isn't given affects nothing,
  associations into it included.
- A recall that can't search says so. It raises; it never returns an empty list that looks like
  "nothing relevant".
- It only reads. Being recalled is never evidence.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Iterable

import numpy as np

from tapestry import association, belief, embed, knodule
from tapestry import topic as topic_
from tapestry.memory import CURRENT
from tapestry.topic import within

if TYPE_CHECKING:
    from tapestry.mind import Mind

# Match bands, carried over from mnemonic's measured corpus (BANDS.md) until
# Stage 0's harness says otherwise. They describe topical match, never truth, and
# are the embedding model's own, as HINT_FLOOR is (embed.Cuts).
MATCH_WITHHOLD = embed.MODEL.cuts.withhold
MATCH_OK = embed.MODEL.cuts.ok
RRF_K = 60
# Weight of the keyword ranking in fusion (semantic is 1.0). Measured on the
# Stage 0 harness: on short facts keyword ranking only hurts (basic MRR .93 at
# 0, .75 at 1), while on long LongMemEval sessions it helps (multi-session
# hit@1 .70 at 0, .90 at 0.5 and 1; temporal .30 vs .60). 0.5 keeps the long-
# session gains and loses less on facts. Small samples: revisit with more data.
KEYWORD_WEIGHT = 0.5

HIGHLIGHTS = 3
HEARD = 5            # how many of the things a tool brought are looked for: the last ones
# How many results recall looks through for further matches to hint at, and the least cosine
# for one to be hinted at. Measured on the crowded LongMemEval mind with MiniLM: the answer's facts
# are among the top ten at or above 0.35 for 29 of 30 questions, beside about five others.
DEPTH = 10
HINT_FLOOR = embed.MODEL.cuts.hint
# Unopened topics hinted at, best first. A topic is hinted when one of its memories matches the
# moment past HINT_FLOOR, as a further match would be. Measured on later prompts (bench.later):
# it led to 81-83% of wanted facts against 64-68% for hints judged from topic descriptions,
# with half as many topics hinted.
TOPIC_HINTS = 3

_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    "a an and are as at be been being by can did do does for from had has have "
    "how i if in is it its me my no not of on or our out so than that the their "
    "them then there these they this those to too was we were what when where "
    "which while who why will with would you your about please".split())


class RecallFailed(RuntimeError):
    """Recall couldn't search. Never to be reported as 'nothing found'."""


def not_embedded(mind: "Mind", lacking: int) -> RecallFailed:
    """Why memories another model embedded can't be compared, and what to do about it."""
    return RecallFailed(f"{lacking} memories lack a {mind._model_tag} embedding, so nothing can be compared"
                        " with them. On the machine that keeps this mind, run `tapestry reembed`, with --mind"
                        " FILE for a mind other than Claude Code's")


@dataclass(frozen=True)
class Recalled:
    id: int
    content: str
    topics: tuple[str, ...]   # empty: the general topic
    score: float           # fused rank score; only its order means anything
    cosine: float          # topical similarity to the query
    via: str               # "semantic", "keyword", "both" or "association"
    created_at: float
    belief: belief.Belief | None = None   # how much it is believed; a different question from match
    brought_by: int | None = None         # the memory whose association brought it to mind
    knodule: str | None = None            # the knodule it came from, as "name vN"

    @property
    def match(self) -> str:
        if self.via == "keyword" and self.cosine < MATCH_WITHHOLD:
            return "keyword only"
        if self.cosine >= MATCH_OK:
            return "ok"
        return "LOW"


def vectors(mind: "Mind", embeddings: list[tuple[bytes | None, str | None]]) -> np.ndarray:
    """These memories' embeddings as rows, each given with the model that made it. One made by
    another model, or missing, can't be compared, so nothing is."""
    lacking = sum(emb is None or tag != mind._model_tag for emb, tag in embeddings)
    if lacking:
        raise not_embedded(mind, lacking)
    return np.vstack([np.frombuffer(emb, dtype="<f4") for emb, _ in embeddings])


def search(mind: "Mind", query: str, *, topics: Iterable[str] = (), k: int = 5,
           a_fact: bool = False) -> list[Recalled]:
    """What the mind holds that bears on `query`, best first, then what those bring to mind.

    Candidates are current (not superseded) memories in the general topic or in any
    of `topics`; nothing else is read, so nothing else can influence the result.
    Semantic and keyword rankings are fused by reciprocal rank; keyword can admit a
    memory the semantic floor withheld, but never changes its cosine, so the label
    stays honest. Associations from what was found are then followed, only to
    memories this lookup can see (docs/primitives/ASSOCIATION.md). With `a_fact`,
    `query` is itself a fact, and its cosines are those between two memories.
    """
    if not query.strip():
        return []
    now = time.time()
    visible, params = topic_.visible(mind, topics)
    try:
        rows = mind.db.execute(
            f"SELECT m.id, m.content, m.created_at, m.embedding, m.embedding_model,"
            f" (SELECT group_concat(t.name, char(31)) FROM memory_topics x"
            f"  JOIN topics t ON t.id = x.topic_id WHERE x.memory_id = m.id)"
            f" FROM memories m WHERE {CURRENT} AND {visible}",
            params).fetchall()
        if not rows:
            return []
        M = vectors(mind, [(r[3], r[4]) for r in rows])
        cos = M @ (mind._encode([query])[0] if a_fact else mind._as_moment(query))
    except RecallFailed:
        raise
    except Exception as e:
        raise RecallFailed(f"{type(e).__name__}: {e}") from e

    order = np.argsort(-cos)
    sem_rank = {rows[i][0]: rank for rank, i in enumerate(order)
                if cos[i] >= MATCH_WITHHOLD}
    kw_rank = {mid: rank for rank, mid in
               enumerate(_keyword(mind, query, visible, params, k * 4))}
    by_id = {r[0]: (r, float(c)) for r, c in zip(rows, cos)}
    fused = {}
    for mid in set(sem_rank) | set(kw_rank):
        if mid not in by_id:
            continue
        s = ((1 / (RRF_K + 1 + sem_rank[mid]) if mid in sem_rank else 0.0)
             + (KEYWORD_WEIGHT / (RRF_K + 1 + kw_rank[mid]) if mid in kw_rank else 0.0))
        via = ("both" if mid in sem_rank and mid in kw_rank
               else "semantic" if mid in sem_rank else "keyword")
        fused[mid] = (s, via, None)
    best = sorted(fused.items(), key=lambda kv: (-kv[1][0], -by_id[kv[0]][1]))[:k]
    shown = dict(best)
    for mid, (_, _, by) in association.brought_to_mind(
            mind, list(shown), by_id, now, limit=max(1, k // 2)).items():
        shown.setdefault(mid, (0.0, "association", by))
    came_from = knodule.came_from(mind, list(shown))
    out = []
    for mid, (s, via, by) in shown.items():
        r, c = by_id[mid]
        out.append(Recalled(id=mid, content=r[1],
                            topics=tuple(sorted(r[5].split(chr(31)))) if r[5] else (),
                            score=s, cosine=c, via=via, created_at=r[2],
                            belief=mind.belief(mid, now), brought_by=by,
                            knodule=came_from.get(mid)))
    return out


def _keyword(mind: "Mind", query: str, visible: str, params: list, limit: int) -> list[int]:
    terms = [t for t in _WORD.findall(query.lower()) if t not in _STOP and len(t) > 1]
    if not terms:
        return []
    return [r[0] for r in mind.db.execute(
        f"SELECT m.id FROM memories_fts f JOIN memories m ON m.id = f.rowid"
        f" WHERE memories_fts MATCH ? AND {CURRENT} AND {visible}"
        f" ORDER BY f.rank LIMIT ?",
        (" OR ".join(f'"{t}"' for t in terms), *params, limit))]


# -- the automatic path -------------------------------------------------------------------

@dataclass(frozen=True)
class Automatic:
    highlights: list[Recalled]
    more: dict[str, int] = field(default_factory=dict)   # searched topic ("" for general) -> further matches
    topics: list[str] = field(default_factory=list)      # unopened topics that may bear on the moment


def before_turn(mind: "Mind", moment: str, topics: list[str]) -> Automatic:
    """Highlights are clear matches only; a moment nothing clearly matches gets none."""
    hits = search(mind, moment, topics=topics, k=DEPTH)
    return _automatic(mind, moment, topics, hits, _clear(hits)[:HIGHLIGHTS])


def _clear(hits: list[Recalled]) -> list[Recalled]:
    return [h for h in hits if h.brought_by is None and h.match == "ok"]


def heard(mind: "Mind", words: list[str], topics: list[str], *, known: Iterable[int] = ()) -> Automatic:
    """What someone said partway through a turn brings to mind: clear matches only, for each of them on
    its own, leaving out those in mind already. No hints, which are for a moment with nothing under way."""
    best: dict[int, Recalled] = {}
    for moment in words[-HEARD:]:
        for h in _clear(search(mind, moment, topics=topics, k=DEPTH)):
            if h.id not in best or h.cosine > best[h.id].cosine:
                best[h.id] = h
    new = [h for h in best.values() if h.id not in set(known)]
    return Automatic(sorted(new, key=lambda h: -h.cosine)[:HIGHLIGHTS])


def session_start(mind: "Mind", place_query: str, topics: list[str]) -> Automatic:
    """Nothing has been asked at a session start, so nothing can clearly bear on the moment: no
    highlights, only hints at where memory holds something about the session's place."""
    hits = search(mind, place_query, topics=topics, k=DEPTH)
    return _automatic(mind, place_query, topics, hits, [])


def _automatic(mind: "Mind", moment: str, topics: list[str], hits: list[Recalled],
               highlights: list[Recalled]) -> Automatic:
    shown = {h.id for h in highlights}
    more: dict[str, int] = {}
    for h in hits:
        if h.id not in shown and (h.cosine >= HINT_FLOOR or h.brought_by in shown):
            for t in h.topics or ("",):
                more[t] = more.get(t, 0) + 1
    return Automatic(highlights, more, bearing(mind, moment, topics))


def bearing(mind: "Mind", query: str, opened: Iterable[str], *, floor: float = HINT_FLOOR,
            limit: int = TOPIC_HINTS) -> list[str]:
    """Unopened topics holding a current memory that matches `query` at `floor` or more, best
    first. Only names leave here: which memory matched, and what it says, are never returned,
    and a memory any opened topic shows is no reason to hint (docs/primitives/TOPIC.md)."""
    opened = set(opened)
    rows = mind.db.execute(
        "SELECT m.id, t.name, m.embedding, m.embedding_model FROM memories m"
        " JOIN memory_topics x ON x.memory_id = m.id JOIN topics t ON t.id = x.topic_id"
        f" WHERE {CURRENT}").fetchall()
    if not rows:
        return []
    M = vectors(mind, [(r[2], r[3]) for r in rows])
    shown = {mid for mid, name, _, _ in rows if any(within(name, o) for o in opened)}
    hidden = [i for i, r in enumerate(rows) if r[0] not in shown]
    if not hidden:
        return []
    try:
        qv = mind._as_moment(query)
    except Exception as e:  # docs/capabilities/RECALL.md: recall that fails says it failed
        raise RecallFailed(f"the query couldn't be encoded ({type(e).__name__}: {e})") from e
    best: dict[str, float] = {}
    for i, c in zip(hidden, M[hidden] @ qv):
        name = rows[i][1]
        best[name] = max(best.get(name, -1.0), float(c))
    ranked = sorted(((c, n) for n, c in best.items() if c >= floor), reverse=True)
    return [n for _, n in ranked[:limit]]
