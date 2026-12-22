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
- One recall sees the mind as it is at one moment, reads each vector once and encodes each moment once.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Iterable, Iterator

import numpy as np

from tapestry import association, belief, knodule
from tapestry import topic as topic_
from tapestry.memory import CURRENT

if TYPE_CHECKING:
    from tapestry.mind import Mind

# Match bands, carried over from mnemonic's measured corpus (BANDS.md) until
# Stage 0's harness says otherwise. They describe topical match, never truth.
MATCH_WITHHOLD = 0.15
MATCH_OK = 0.45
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
# for one to be hinted at. Measured on the crowded LongMemEval mind: the answer's facts are
# among the top ten at or above 0.35 for 29 of 30 questions, beside about five others.
DEPTH = 10
HINT_FLOOR = 0.35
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


class _Sight:
    """The mind as one recall sees it: every current memory, by number, whether the topics searched
    show it, and whether it has a vector that can be compared."""

    def __init__(self, mind: "Mind", topics: Iterable[str], since: int | None) -> None:
        self._mind, self._since = mind, since
        self.where, self.params = topic_.visible(mind, topics)
        rows = mind.db.execute(
            f"SELECT m.id, {self.where}, m.embedding IS NULL OR m.embedding_model IS NOT ?"
            f" FROM memories m WHERE {CURRENT} ORDER BY m.id", (*self.params, mind._model_tag)).fetchall()
        table = np.array(rows, dtype=np.int64).reshape(-1, 3)
        self.ids, self.shown, self._lacks = table[:, 0], table[:, 1] == 1, table[:, 2] == 1
        self._have, self._rows = np.zeros(len(table), dtype=bool), np.empty((0, 0), dtype="<f4")

    def read(self, which: np.ndarray) -> None:
        """Read the vectors of these memories, for everything this recall goes on to compare."""
        try:
            self._rows = self._mind.vectors.take(self._mind, self.ids[which], self.ids, since=self._since)
        except Exception as e:
            raise RecallFailed(f"{type(e).__name__}: {e}") from e
        self._have = which

    def read_all(self) -> None:
        self.read(~self._lacks)

    def lacking(self) -> list[int]:
        """The memories whose vector is missing or another model's, which can't be compared."""
        return self.ids[self._lacks].tolist()

    def refuse(self, lacking: int) -> None:
        if lacking:
            raise RecallFailed(f"{lacking} memories lack a {self._mind._model_tag} embedding; run backfill first")

    def cosines(self, which: np.ndarray, moment: np.ndarray) -> np.ndarray:
        """How well each of these memories matches. The others take no part in it."""
        self.refuse(int((which & self._lacks).sum()))
        if (which & ~self._have).any():
            self.read(which)
        return (self._rows if (which == self._have).all() else self._rows[which[self._have]]) @ moment


@contextmanager
def _seeing(mind: "Mind", topics: Iterable[str]) -> Iterator[_Sight]:
    """The mind at one moment, for as long as one recall reads it."""
    # Before the reading begins, so a forgetting that lands during it is noticed.
    since = None if mind.db.in_transaction else mind.vectors.forgettings
    try:
        with mind.snapshot():
            yield _Sight(mind, topics, since)
    except sqlite3.Error as e:
        raise RecallFailed(f"{type(e).__name__}: {e}") from e


class _Moment:
    """What recall is asked about, encoded when first needed and only once."""

    def __init__(self, mind: "Mind", text: str) -> None:
        self._mind, self.text = mind, text
        self._vector: np.ndarray | None = None

    @property
    def vector(self) -> np.ndarray:
        if self._vector is None:
            self._vector = self._mind._encode([self.text])[0]
        return self._vector


def search(mind: "Mind", query: str, *, topics: Iterable[str] = (), k: int = 5) -> list[Recalled]:
    """What the mind holds that bears on `query`, best first, then what those bring to mind.

    Candidates are current (not superseded) memories in the general topic or in any
    of `topics`; nothing else is compared, so nothing else can influence the result.
    Semantic and keyword rankings are fused by reciprocal rank; keyword can admit a
    memory the semantic floor withheld, but never changes its cosine, so the label
    stays honest. Associations from what was found are then followed, only to
    memories this lookup can see (docs/primitives/ASSOCIATION.md).
    """
    if not query.strip():
        return []
    with _seeing(mind, topics) as sight:
        return _search(mind, sight, _Moment(mind, query), k)


def _search(mind: "Mind", sight: _Sight, moment: _Moment, k: int) -> list[Recalled]:
    if not moment.text.strip() or not sight.shown.any():
        return []
    now = time.time()
    try:
        cos = sight.cosines(sight.shown, moment.vector)
    except RecallFailed:
        raise
    except Exception as e:
        raise RecallFailed(f"{type(e).__name__}: {e}") from e

    ids = sight.ids[sight.shown].tolist()
    order = np.argsort(-cos)
    sem_rank = {ids[i]: rank for rank, i in enumerate(order[:np.count_nonzero(cos >= MATCH_WITHHOLD)].tolist())}
    kw_rank = {mid: rank for rank, mid in
               enumerate(_keyword(mind, moment.text, sight.where, sight.params, k * 4))}
    cosine = dict(zip(ids, cos.tolist()))
    fused = {}
    for mid in set(sem_rank) | set(kw_rank):
        s = ((1 / (RRF_K + 1 + sem_rank[mid]) if mid in sem_rank else 0.0)
             + (KEYWORD_WEIGHT / (RRF_K + 1 + kw_rank[mid]) if mid in kw_rank else 0.0))
        via = ("both" if mid in sem_rank and mid in kw_rank
               else "semantic" if mid in sem_rank else "keyword")
        fused[mid] = (s, via, None)
    best = sorted(fused.items(), key=lambda kv: (-kv[1][0], -cosine[kv[0]]))[:k]
    shown = dict(best)
    for mid, (_, _, by) in association.brought_to_mind(
            mind, list(shown), ids, now, limit=max(1, k // 2)).items():
        shown.setdefault(mid, (0.0, "association", by))
    came_from = knodule.came_from(mind, list(shown))
    filed = topic_.names_of(mind, list(shown))
    said = {mid: (content, at) for mid, content, at in mind.db.execute(
        "SELECT id, content, created_at FROM memories WHERE id IN (SELECT value FROM json_each(?))",
        (json.dumps(list(shown)),))}
    return [Recalled(id=mid, content=said[mid][0], topics=tuple(sorted(filed.get(mid, ()))),
                     score=s, cosine=cosine[mid], via=via, created_at=said[mid][1],
                     belief=mind.belief(mid, now), brought_by=by, knodule=came_from.get(mid))
            for mid, (s, via, by) in shown.items()]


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
    return _automatic(mind, moment, topics, lambda hits: _clear(hits)[:HIGHLIGHTS])


def _clear(hits: list[Recalled]) -> list[Recalled]:
    return [h for h in hits if h.brought_by is None and h.match == "ok"]


def heard(mind: "Mind", words: list[str], topics: list[str], *, known: Iterable[int] = ()) -> Automatic:
    """What someone said partway through a turn brings to mind: clear matches only, for each of them on
    its own, leaving out those in mind already. No hints, which are for a moment with nothing under way."""
    best: dict[int, Recalled] = {}
    moments = [_Moment(mind, w) for w in words[-HEARD:] if w.strip()]
    if not moments:
        return Automatic([])
    with _seeing(mind, topics) as sight:
        for moment in moments:
            for h in _clear(_search(mind, sight, moment, DEPTH)):
                if h.id not in best or h.cosine > best[h.id].cosine:
                    best[h.id] = h
    new = [h for h in best.values() if h.id not in set(known)]
    return Automatic(sorted(new, key=lambda h: -h.cosine)[:HIGHLIGHTS])


def session_start(mind: "Mind", place_query: str, topics: list[str]) -> Automatic:
    """Nothing has been asked at a session start, so nothing can clearly bear on the moment: no
    highlights, only hints at where memory holds something about the session's place."""
    return _automatic(mind, place_query, topics, lambda hits: [])


def _automatic(mind: "Mind", text: str, topics: list[str],
               highlight: Callable[[list[Recalled]], list[Recalled]]) -> Automatic:
    """What `highlight` picks from what the moment finds, and hints at the rest."""
    moment = _Moment(mind, text)
    with _seeing(mind, topics) as sight:
        sight.read_all()
        hits = _search(mind, sight, moment, DEPTH)
        hinted = _bearing(mind, sight, moment, HINT_FLOOR, TOPIC_HINTS)
    highlights = highlight(hits)
    shown = {h.id for h in highlights}
    more: dict[str, int] = {}
    for h in hits:
        if h.id not in shown and (h.cosine >= HINT_FLOOR or h.brought_by in shown):
            for t in h.topics or ("",):
                more[t] = more.get(t, 0) + 1
    return Automatic(highlights, more, hinted)


def bearing(mind: "Mind", query: str, opened: Iterable[str], *, floor: float = HINT_FLOOR,
            limit: int = TOPIC_HINTS) -> list[str]:
    """Unopened topics holding a current memory that matches `query` at `floor` or more, best
    first. Only names leave here: which memory matched, and what it says, are never returned,
    and a memory any opened topic shows is no reason to hint (docs/primitives/TOPIC.md)."""
    with _seeing(mind, opened) as sight:
        return _bearing(mind, sight, _Moment(mind, query), floor, limit)


def _bearing(mind: "Mind", sight: _Sight, moment: _Moment, floor: float, limit: int) -> list[str]:
    sight.refuse(sum(map(len, topic_.names_of(mind, sight.lacking()).values())))   # anything filed that can't be compared
    # What the opened topics don't show is filed, for what is filed nowhere is in the general topic.
    hidden = ~sight.shown
    if not hidden.any():
        return []
    try:
        cos = sight.cosines(hidden, moment.vector).astype(float)
    except RecallFailed:
        raise
    except Exception as e:  # docs/capabilities/RECALL.md: recall that fails says it failed
        raise RecallFailed(f"the query couldn't be encoded ({type(e).__name__}: {e})") from e
    near = cos >= floor
    match = dict(zip(sight.ids[hidden][near].tolist(), cos[near].tolist()))
    best: dict[str, float] = {}
    for mid, names in topic_.names_of(mind, list(match)).items():
        for name in names:
            best[name] = max(best.get(name, -1.0), match[mid])
    ranked = sorted(((c, n) for n, c in best.items()), reverse=True)
    return [n for _, n in ranked[:limit]]
