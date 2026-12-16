"""A mind: one owner's memories, episodes, associations and evidence, in one SQLite file
(docs/primitives/MIND.md).

Each primitive keeps its own tables, in a module of its own name, and once a mind is open nothing
else writes them.
This module opens the file, and combines the primitives in one transaction where one act touches
several: remembering, superseding, hearing a source out, forgetting and taking back what was drawn.
Recall (docs/capabilities/RECALL.md) reads across them.

Rules this module enforces:
- Every memory is born with evidence naming its source, and linked to what it was born with.
- An act either happens whole or not at all.
- Recall sees the general topic plus the topics it's given, and a topic it isn't given affects
  nothing, associations into it included.
- Forgetting is complete: every primitive lets go of what it holds about the memory, the words it
  came from included, and nothing left behind says what it held.
- A mind opened for reading (Mind.reading) refuses every write, in the store itself, and
  is never upgraded to be read (docs/interfaces/VIEWER.md).
- A recall that can't search says so. It raises; it never returns an empty
  list that looks like "nothing relevant".
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Iterator

import numpy as np

from tapestry import association, belief, change, evidence, knodule, memory
from tapestry import episode as episode_, topic as topic_   # plain, they'd be hidden by parameters of the same name
from tapestry.memory import CURRENT
from tapestry.topic import GENERAL, above, topic_name, within

Encode = Callable[[list[str]], np.ndarray]

SCHEMA_VERSION = 5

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

_SCHEMA = "".join(("""
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
""", topic_.TABLES, memory.TABLES, association.TABLES, evidence.TABLES, episode_.TABLES, """
-- Runtimes from before topics and episodes refuse any file with this name in it. Without
-- it they would quietly recreate their old tables here and file turns as memories again.
CREATE VIEW IF NOT EXISTS scopes AS SELECT 1 WHERE 0;
"""))

_TABLES = frozenset(re.findall(r"CREATE (?:VIRTUAL )?TABLE IF NOT EXISTS (\w+)", _SCHEMA))

_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    "a an and are as at be been being by can did do does for from had has have "
    "how i if in is it its me my no not of on or our out so than that the their "
    "them then there these they this those to too was we were what when where "
    "which while who why will with would you your about please".split())


class Unreadable(RuntimeError):
    """A mind that can't be shown as it is without changing it, so it isn't opened at all."""


class RecallFailed(RuntimeError):
    """Recall couldn't search. Never to be reported as 'nothing found'."""


@dataclass(frozen=True)
class Forgotten:
    ids: list[int]        # the memory forgotten
    restored: list[int] = field(default_factory=list)  # superseded by a forgotten memory, current again


@dataclass(frozen=True)
class Redrawn:
    episodes: list[str]   # the conversations to draw again
    taken: list[int]      # the memories drawn from them, which go
    restored: list[int] = field(default_factory=list)  # superseded by one of those or withdrawn by them, current again
    confirmations: int = 0  # times drawing them confirmed a memory drawn or noted elsewhere


@dataclass(frozen=True)
class Recalled:
    id: int
    content: str
    topics: tuple[str, ...]   # empty: the general topic
    score: float           # fused rank score; only its order means anything
    cosine: float          # topical similarity to the query
    via: str               # "semantic", "keyword", "both", "conflict" or "association"
    created_at: float
    belief: belief.Belief | None = None   # how much it is believed; a different question from match
    conflicts: tuple[int, ...] = ()       # current memories a model found in conflict with it
    brought_by: int | None = None         # the memory whose association brought it to mind
    knodule: str | None = None            # the knodule it came from, as "name vN"

    @property
    def match(self) -> str:
        if self.via == "keyword" and self.cosine < MATCH_WITHHOLD:
            return "keyword only"
        if self.cosine >= MATCH_OK:
            return "ok"
        return "LOW"


class Mind:
    """One owner's mind. Usable from any thread, but not concurrently: callers
    that share one serialize access (SQLite WAL lets separate Minds on the same
    file read while another writes)."""

    # The key a session reached this mind through (docs/primitives/KEY.md): set by whatever serves
    # the mind for the length of one request, and written on every entry and turn.
    via: str | None = None
    reads_only: bool = False   # opened with `reading`: the store refuses every write

    def __init__(self, path: Path | str, *, encode: Encode, model_tag: str) -> None:
        self.path = Path(path)
        self._encode = encode
        self._model_tag = model_tag
        self.db = sqlite3.connect(str(self.path), isolation_level=None,
                                  check_same_thread=False, timeout=30)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        # Deleted pages are zeroed, so a forgotten memory isn't left readable in the file.
        self.db.execute("PRAGMA secure_delete=ON")
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE name='scopes' AND type='table'").fetchone():
            raise RuntimeError(f"{self.path} uses the pre-namespace development schema (v1); "
                               "it can't be opened by this version")
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE name='namespaces' AND type='table'").fetchone():
            from tapestry import migrate
            migrate.to_topics_and_episodes(self)
        older = self.db.execute("SELECT 1 FROM sqlite_master WHERE name='memories'").fetchone() is not None
        uncounted = older and not self.db.execute("SELECT 1 FROM sqlite_master WHERE name='surfaced'").fetchone()
        if older:
            memory.allow_withdrawal(self.db)
            evidence.allow_withdrawal(self.db)
        self.db.executescript(_SCHEMA)
        if uncounted:
            memory.count_surfaced(self.db)
        self.db.execute("INSERT OR IGNORE INTO meta VALUES ('schema_version', ?)",
                        (str(SCHEMA_VERSION),))
        self.db.execute("UPDATE meta SET value=? WHERE key='schema_version' AND CAST(value AS INTEGER) < ?",
                        (str(SCHEMA_VERSION), SCHEMA_VERSION))
        evidence.name_keys(self.db)
        episode_.upgrade(self.db)

    @classmethod
    def reading(cls, path: Path | str, *, encode: Encode, model_tag: str) -> "Mind":
        """A mind opened only to be looked at (docs/interfaces/VIEWER.md).

        The store itself refuses every write, so nothing done through it can change the
        mind. A mind written by another version would have to be upgraded to be read, and
        a missing one created, so either is refused rather than opened.
        """
        path = Path(path)
        if not path.is_file():
            raise Unreadable(f"there is no mind at {path}")
        self = cls.__new__(cls)
        self.path, self._encode, self._model_tag, self.reads_only = path, encode, model_tag, True
        self.db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, isolation_level=None,
                                  check_same_thread=False, timeout=30)
        self.db.execute("PRAGMA query_only=ON")
        try:
            row = self.db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        except sqlite3.DatabaseError as e:
            self.db.close()
            raise Unreadable(f"{path} can't be read as a mind ({e})") from e
        have = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master")}
        if row is None or int(row[0]) != SCHEMA_VERSION or not _TABLES <= have:
            self.db.close()
            newer = row is not None and int(row[0]) > SCHEMA_VERSION
            raise Unreadable(f"{path} was written by {'a newer' if newer else 'an older'} version of tapestry"
                             f" (schema {row[0] if row else 'unknown'}, this one reads {SCHEMA_VERSION}). "
                             + ("Look at it with the newer version." if newer else
                                "Start a session with this version once to bring it up to date, then look again."))
        return self

    def refused(self, error: Exception) -> bool:
        """Whether `error` is the store refusing a write because this mind was opened for reading."""
        return (self.reads_only and isinstance(error, sqlite3.OperationalError)
                and error.sqlite_errorcode & 0xFF == sqlite3.SQLITE_READONLY)   # the low byte is the kind of error

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """What is written inside is all kept, or none of it. Joins a transaction already open, whose
        holder then keeps or drops the whole, so an error in here must reach that holder."""
        if self.db.in_transaction:
            yield
            return
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            yield

    def episode(self, session_id: str, place: str | None = None) -> episode_.Episode:
        """The episode of this session, begun if it's new (docs/primitives/EPISODE.md)."""
        return episode_.Episode.begin(self, session_id, place)

    # -- topics -------------------------------------------------------------

    def topic(self, name: str, description: str | None = None) -> int:
        """The id of a topic, creating it if it's new. A description, when
        given, replaces the old one: it describes the topic, not a memory."""
        name = topic_name(name)
        with self.transaction():
            tid = topic_.id_of(self, name)
            if tid is None:
                return topic_.create(self, name, (description or "").strip())
            if description is not None:
                topic_.describe(self, tid, description.strip())
            return tid

    def moving(self, name: str, to: str) -> dict:
        """What moving the topic `name` to `to` would do, without doing it: the topics renamed, how
        many memories they hold, whether `to` exists already and takes them in, and whether
        conversations have happened in a place by the old name, which will no longer open it."""
        name, to = topic_name(name), topic_name(to)
        names = topic_.ids(self)
        if name not in names:
            raise ValueError(f"no topic {name!r}")
        if within(to, name):
            raise ValueError(f"{to!r} is {name!r} or under it; a topic can't move into itself")
        under = sorted(n for n in names if within(n, name))
        merge = to in names
        if merge and len(under) > 1:
            raise ValueError(f"{to!r} exists and {name!r} has topics under it; move those first")
        if not merge and above(to) and above(to) not in names:
            raise ValueError(f"there is no topic {above(to)!r} to put {to!r} under; describe {above(to)!r} first")
        return {"renamed": {n: to + n[len(name):] for n in under}, "into_existing": merge,
                "memories": len(self.memories([name], superseded=True)),
                "a_place_by_that_name": episode_.happened_in(self, name)}

    def topics(self) -> list[dict]:
        """Every topic with its description and how many current memories it holds, counting
        those in the topics under it once each. Never its contents."""
        return topic_.listed(self)

    def topics_under(self, topic: str | None = None) -> list[dict]:
        """The topics directly under `topic`, or those at the top: each as topics() gives it, with
        how many topics sit directly under it in turn."""
        every = self.topics()
        return [{**t, "under": sum(above(c["name"]) == t["name"] for c in every)}
                for t in every if above(t["name"]) == topic]

    def bearing(self, query: str, opened: Iterable[str], *, floor: float, limit: int) -> list[str]:
        """Unopened topics holding a current memory that matches `query` at `floor` or more, best
        first. Only names leave here: which memory matched, and what it says, are never returned,
        and a memory any opened topic shows is no reason to hint (docs/primitives/TOPIC.md)."""
        opened = set(opened)
        rows = self.db.execute(
            "SELECT m.id, t.name, m.embedding, m.embedding_model FROM memories m"
            " JOIN memory_topics x ON x.memory_id = m.id JOIN topics t ON t.id = x.topic_id"
            f" WHERE {CURRENT}").fetchall()
        if not rows:
            return []
        if any(r[3] != self._model_tag or r[2] is None for r in rows):
            raise RecallFailed(f"some memories lack a {self._model_tag} embedding; run backfill before recalling")
        shown = {mid for mid, name, _, _ in rows if any(within(name, o) for o in opened)}
        hidden = [(name, emb) for mid, name, emb, _ in rows if mid not in shown]
        if not hidden:
            return []
        try:
            qv = self._encode([query])[0]
        except Exception as e:  # docs/capabilities/RECALL.md: recall that fails says it failed
            raise RecallFailed(f"the query couldn't be encoded ({type(e).__name__}: {e})") from e
        scores = np.vstack([np.frombuffer(e, dtype="<f4") for _, e in hidden]) @ qv
        best: dict[str, float] = {}
        for (name, _), c in zip(hidden, scores):
            best[name] = max(best.get(name, -1.0), float(c))
        ranked = sorted(((c, n) for n, c in best.items() if c >= floor), reverse=True)
        return [n for _, n in ranked[:limit]]

    def general_size(self) -> int:
        """How many current memories live in the general topic."""
        return self.db.execute(f"SELECT count(*) FROM memories m WHERE {CURRENT} AND {topic_.IN_GENERAL}").fetchone()[0]

    def memories(self, topics: Iterable[str], *, superseded: bool = False) -> list[dict]:
        """The memories filed in any of `topics` or under them, where GENERAL names the general
        topic itself, oldest first. Superseded and withdrawn ones only when asked for, and always
        marked."""
        names = list(dict.fromkeys(topics))
        named = topic_.under(self, [n for n in names if n != GENERAL])
        where = [topic_.IN_GENERAL] if GENERAL in names else []
        if named:
            where.append(topic_.inside(named))
        if not where:
            return []
        return memory.listed(self, f"({' OR '.join(where)})" + ("" if superseded else f" AND {CURRENT}"), named)

    def memory(self, memory_id: int) -> dict:
        """What a memory says, where it's filed and whether it's current. KeyError if unknown."""
        rows = memory.listed(self, "m.id = ?", [memory_id])
        if not rows:
            raise KeyError(f"no memory {memory_id}")
        return rows[0]

    def surface(self, memory_ids: Iterable[int], *, at: float | None = None) -> None:
        """Count once more that recall brought each of these memories to an agent. It is use, never
        evidence (docs/primitives/MEMORY.md), so nothing but the viewer reads it. A request that may
        not write, such as one through a read-only key, leaves nothing, this count included."""
        ids = list(dict.fromkeys(memory_ids))
        if not ids or self.reads_only:
            return
        with self.transaction():
            memory.surface(self, ids, at=time.time() if at is None else at)

    def file(self, memory_id: int, topic: str, *, source: str,
             at: float | None = None) -> None:
        """Add a memory to a topic, recorded as evidence."""
        tid = self.topic(topic)
        with self.transaction():
            topic_.file(self, memory_id, tid, source=source, at=time.time() if at is None else at)

    def unfile(self, memory_id: int, topic: str, *, source: str) -> None:
        """Take a memory out of a topic, recorded as evidence."""
        tid = topic_.id_of(self, topic)
        if tid is not None:
            with self.transaction():
                topic_.unfile(self, memory_id, tid, source=source, at=time.time())

    # -- remember -----------------------------------------------------------

    def remember(self, content: str, *, source: str, topics: Iterable[str] = (),
                 at: float | None = None, episode: str | None = None,
                 key: str | None = None, supersedes: int | None = None,
                 superseded_by_judgment_of: str | None = None,
                 volatility: str | None = None, associate: Iterable[int] = (),
                 drawn_from: Iterable[str] = (), reasoner: str | None = None,
                 cites: str | None = None, says_as: str | None = None) -> int:
        """Record a memory with its first evidence. Returns its id.

        `topics` files it; none means the general topic. Idempotent: the same
        `key` (by default, topics + content + time learned) returns the existing
        memory and adds nothing.

        `associate` is every memory the new one is linked to as it's born: the others
        from the same moment, and the ones it builds on or corrects. Deciding which it
        builds on is the writer's judgment; linking is fixed (docs/primitives/ASSOCIATION.md).
        `drawn_from` names the episode turns it was drawn from. `cites` names a source that was
        read, where it is found and when, so the evidence still says so once the episode has gone
        (docs/primitives/EVIDENCE.md), and `says_as` which of its passages said it (says()).

        Deciding that a new memory replaces `supersedes` is a judgment, and the
        supersede evidence names whoever made it (`superseded_by_judgment_of`),
        which isn't always the new memory's source: the user says "it's blue
        now", the agent decides that replaces "it's pink" (docs/primitives/MEMORY.md).
        """
        names = sorted({topic_name(t) for t in topics})
        memory.check(content, volatility)
        if source not in evidence.SOURCES:
            raise ValueError(f"unknown source {source!r}; expected one of {evidence.SOURCES}")
        at = time.time() if at is None else at
        key = key or hashlib.sha256(f"{','.join(names)}\0{content}\0{at}".encode()).hexdigest()
        existing = memory.known(self, key)
        if existing is not None:
            return existing
        vector = self._encode([content])[0]
        topic_ids = [self.topic(n) for n in names]
        with self.transaction():
            mid = memory.add(self, content, key=key, at=at, vector=vector, volatility=volatility)
            evidence.add(self, mid, "observe", source, episode=episode, ts=at, reasoner=reasoner, note=cites,
                         trigger=says_as)
            for tid in topic_ids:
                topic_.file(self, mid, tid, source=source, at=at, episode=episode)
            links = dict.fromkeys(associate)
            for other in links:
                if not memory.exists(self, other):
                    raise KeyError(f"no memory {other} to associate with")
            association.link(self, [(mid, other) for other in links if other != mid], at=at)
            episode_.drew(self, mid, drawn_from)
            if supersedes is not None:
                memory.supersede(self, supersedes, mid, source=superseded_by_judgment_of or source, at=at, episode=episode)
        return mid

    def strengthen(self, in_mind: Iterable[int], *, at: float | None = None) -> int:
        """Strengthen the associations among memories that were in mind together at a moment
        that taught something new. Makes none: an association is only ever born with a fact.
        Returns how many were strengthened."""
        ids = sorted(set(in_mind))
        if len(ids) < 2:
            return 0
        with self.transaction():
            return association.strengthen(self, ids, at=time.time() if at is None else at)

    def associations(self, memory_id: int, now: float | None = None) -> dict[int, float]:
        """The memories this one is associated with, and how strongly now, before any bound on
        what flows into one memory."""
        return association.of(self, memory_id, time.time() if now is None else now)

    def supersede(self, old: int, new: int, *, source: str, at: float | None = None) -> None:
        with self.transaction():
            memory.supersede(self, old, new, source=source, at=time.time() if at is None else at)

    def evidence(self, memory_id: int) -> list[dict]:
        return evidence.of(self, memory_id)

    def confirm(self, memory_id: int, *, source: str, at: float | None = None,
                episode: str | None = None, reasoner: str | None = None,
                drawn_from: Iterable[str] = (), cites: str | None = None, says_as: str | None = None) -> None:
        """Record that something outside the mind confirmed a memory (docs/primitives/EVIDENCE.md).
        `drawn_from` names the episode turns that said it again, `cites` a source read, and
        `says_as` which of its passages said it."""
        self._outside_evidence("confirm", memory_id, source, at, episode, reasoner, drawn_from, cites, says_as)

    def contradict(self, memory_id: int, *, source: str, at: float | None = None,
                   episode: str | None = None) -> None:
        """Record that something outside the mind contradicted a memory. A correction that
        says what is true instead is a new memory that supersedes this one."""
        self._outside_evidence("contradict", memory_id, source, at, episode, None, ())

    def _outside_evidence(self, kind: str, memory_id: int, source: str, at, episode, reasoner,
                          drawn_from: Iterable[str], cites: str | None = None, says_as: str | None = None) -> None:
        if not self.current(memory_id):
            why = "superseded" if self.superseded_by(memory_id) is not None else "withdrawn"
            raise ValueError(f"memory {memory_id} was {why}; it is no longer being checked")
        # docs/primitives/MEMORY.md: repeating a memory is never evidence for it. The agent
        # saying again what was recalled into its conversation is that memory echoed back.
        if (kind == "confirm" and source in evidence.ECHOES and episode is not None
                and episode_.was_recalled(self, episode, memory_id)):
            return
        with self.transaction():
            evidence.add(self, memory_id, kind, source, ts=time.time() if at is None else at,
                         episode=episode, reasoner=reasoner, note=cites, trigger=says_as)
            episode_.drew(self, memory_id, drawn_from)

    def belief(self, memory_id: int, now: float | None = None) -> belief.Belief:
        """How much this memory is believed at `now`, read from its evidence alone."""
        fades = memory.volatility(self, memory_id)
        return belief.read(evidence.weighed(self, memory_id), fades, time.time() if now is None else now)

    def content(self, memory_id: int) -> str:
        """What a memory says, so the owner can be told what is about to be forgotten."""
        return memory.content(self, memory_id)

    def recorded(self, key: str) -> bool:
        """Whether a fact with this key was already recorded, even if it was since forgotten."""
        return memory.known(self, key) is not None

    def was_forgotten(self, memory_id: int) -> bool:
        return memory.was_forgotten(self, memory_id)

    # -- forget -------------------------------------------------------------

    def forgetting(self, memory_id: int) -> Forgotten:
        """What forgetting this memory would take, without taking it."""
        if not memory.exists(self, memory_id):
            raise KeyError(f"no memory {memory_id}")
        return Forgotten(ids=[memory_id], restored=memory.replaced_by(self, [memory_id]))

    def forget(self, memory_id: int) -> Forgotten:
        """Forget a memory completely, on its owner's request (docs/primitives/MEMORY.md).

        Its evidence, associations, topic filings, index entries and the turns it was drawn
        from go with it. A memory it had superseded is current again, since the correction
        no longer exists.
        """
        plan = self.forgetting(memory_id)
        with self.transaction():
            self.let_go(plan.ids, words=True)
        self.scrub()
        return plan

    def drawn_conversations(self) -> list[str]:
        """Every kept conversation that something has been drawn from, oldest first."""
        return episode_.drawn(self)

    def redrawing(self, episodes: Iterable[str]) -> Redrawn:
        """What drawing these conversations again would take back, without taking it."""
        eps = list(dict.fromkeys(episodes))
        for e in eps:
            episode_.can_be_drawn_again(self, e)
        taken = evidence.drawn_in(self, eps)
        restored = memory.replaced_by(self, taken) + [
            m for m in evidence.withdrawn_in(self, eps) if memory.superseded_by(self, m) is None]
        return Redrawn(eps, taken, [r for r in restored if r not in taken],
                       evidence.confirmed_in(self, eps, besides=taken))

    def redraw(self, episodes: Iterable[str]) -> Redrawn:
        """Take back what drawing these conversations gave, on the owner's request, so they wait
        to be drawn again as if they never had been (docs/primitives/MEMORY.md, EPISODE.md).

        The memories drawn from them go, with everything forgetting takes but their words; a
        memory one of them superseded is current again; and drawing's confirmations of other
        memories go too. Their turns stay, and nothing is remembered as forgotten, so drawing
        them again can give the same facts back."""
        plan = self.redrawing(episodes)
        with self.transaction():
            withdrawn = evidence.withdrawn_in(self, plan.episodes)
            evidence.take_back(self, plan.episodes)
            episode_.take_back(self, plan.episodes)
            memory.unwithdraw(self, withdrawn)
            self.let_go(plan.taken, words=False)
        self.scrub()
        return plan

    def let_go(self, gone: list[int], *, words: bool) -> None:
        """Take memories out with everything that hangs off them, inside the caller's transaction,
        after which the caller scrubs. With `words`, the turns they were drawn from go too and they
        are remembered as forgotten. What they had replaced is current again."""
        if not gone:
            return
        evidence.forget(self, gone)
        association.forget(self, gone)
        topic_.forget(self, gone)
        episode_.forget(self, gone, words=words)
        knodule.forget(self, gone)
        change.forget(self, gone)
        memory.forget(self, gone, for_good=words)

    def scrub(self) -> None:
        """Make deleted words unreadable on disk. The write-ahead log keeps old pages until it is
        checkpointed."""
        memory.scrub(self)
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    # -- judging ------------------------------------------------------------

    def to_judge(self, limit: int = 50) -> list[int]:
        """Current memories no model has compared with their neighbours yet, oldest first."""
        return [r[0] for r in self.db.execute(
            f"SELECT m.id FROM memories m WHERE {CURRENT}"
            " AND m.id NOT IN (SELECT memory_id FROM judged) ORDER BY m.id LIMIT ?", (limit,))]

    def neighbours(self, memory_id: int, *, prompt: str, k: int = 10,
                   min_cosine: float = 0.30) -> list[tuple[int, str]]:
        """The current memories nearest this one that haven't been compared with it yet, as (id, content)."""
        mine = self.db.execute("SELECT embedding, embedding_model FROM memories WHERE id=?",
                               (memory_id,)).fetchone()
        if mine is None:
            raise KeyError(f"no memory {memory_id}")
        done = evidence.compared(self, memory_id, prompt) | {memory_id}
        rows = [r for r in self.db.execute(
            f"SELECT m.id, m.content, m.embedding, m.embedding_model FROM memories m WHERE {CURRENT}") if r[0] not in done]
        if mine[0] is None or mine[1] != self._model_tag or any(r[2] is None or r[3] != self._model_tag for r in rows):
            raise RecallFailed(f"memories lack a {self._model_tag} embedding; run backfill before judging")
        if not rows:
            return []
        cos = np.vstack([np.frombuffer(r[2], dtype="<f4") for r in rows]) @ np.frombuffer(mine[0], dtype="<f4")
        best = [i for i in np.argsort(-cos) if cos[i] >= min_cosine][:k]
        return [(rows[i][0], rows[i][1]) for i in best]

    def record_judgments(self, memory_id: int, *, prompt: str, model: str,
                         categories: dict[int, str], at: float | None = None) -> None:
        """Keep what a model said about this memory and each neighbour, and mark the memory done.

        A conflict is evidence against both memories, from the other one's source, naming the model
        and the prompt: neither is superseded, because which one is right takes more than the
        model's say-so. Both stay current, and recall shows them together."""
        with self.transaction():
            evidence.judge(self, memory_id, prompt=prompt, model=model, categories=categories,
                           at=time.time() if at is None else at)

    def conflicts(self, memory_id: int) -> list[int]:
        """The memories found in conflict with this one, which are still current.

        A model's conflict judgment no longer counts (belief.JUDGED_CONFLICT), and it is the
        only way a conflict is found, so for now this is always empty."""
        if belief.JUDGED_CONFLICT:
            return []
        return [m for m in evidence.in_conflict(self, memory_id) if memory.exists(self, m) and self.current(m)]

    def superseded_by(self, memory_id: int) -> int | None:
        """The memory that replaced this one, or None if it is current. KeyError if unknown."""
        return memory.superseded_by(self, memory_id)

    def current(self, memory_id: int) -> bool:
        """Whether a memory is current: neither superseded nor withdrawn. KeyError if unknown."""
        return memory.current(self, memory_id)

    # -- sources ------------------------------------------------------------

    def said_now(self, address: str) -> set[str] | None:
        """The passages a source said when it was last read, or None if it never was."""
        return evidence.said_now(self, address)

    def said_by(self, address: str, passages: Iterable[str]) -> list[int]:
        """The current memories this source gave from any of these passages."""
        return [m for m in evidence.said_from(self, address, passages) if self.current(m)]

    def source_says(self, address: str, passages: Iterable[str], *, at: float | None = None,
                    episode: str | None = None) -> list[int]:
        """Record what a source says as of this reading, by its passages, and withdraw every memory
        only sources said that none of them says any more (docs/primitives/MEMORY.md). No passages
        means the source is gone. Returns the memories withdrawn."""
        at, now = time.time() if at is None else at, set(passages)
        with self.transaction():
            evidence.read(self, address, now, at=at, episode=episode)
            gone = [m for m in evidence.unsaid(self, address) if self.current(m)]
            for m in gone:
                memory.withdraw(self, m, at=at, episode=episode,
                                note=f"no longer said by {address}" if now else f"{address} is gone")
        return gone

    def supersedes(self, memory_id: int) -> list[int]:
        """The memories this one replaced."""
        return memory.replaced_by(self, [memory_id])

    def visible(self, memory_id: int, topics: Iterable[str] = ()) -> bool:
        """Whether recall over these topics (plus the general one) could return this memory."""
        pred, params = topic_.visible(self, topics)
        return self.db.execute(f"SELECT 1 FROM memories m WHERE m.id=? AND {pred}",
                               (memory_id, *params)).fetchone() is not None

    # -- recall -------------------------------------------------------------

    def recall(self, query: str, *, topics: Iterable[str] = (), k: int = 5) -> list[Recalled]:
        """What the mind holds that bears on `query`, best first, then what those bring to mind.

        Candidates are current (not superseded) memories in the general topic or in any
        of `topics`; nothing else is read, so nothing else can influence the result.
        Semantic and keyword rankings are fused by reciprocal rank; keyword can admit a
        memory the semantic floor withheld, but never changes its cosine, so the label
        stays honest. Associations from what was found are then followed, only to
        memories this lookup can see (docs/primitives/ASSOCIATION.md).
        """
        if not query.strip():
            return []
        now = time.time()
        visible, params = topic_.visible(self, topics)
        try:
            rows = self.db.execute(
                f"SELECT m.id, m.content, m.created_at, m.embedding, m.embedding_model,"
                f" (SELECT group_concat(t.name, char(31)) FROM memory_topics x"
                f"  JOIN topics t ON t.id = x.topic_id WHERE x.memory_id = m.id)"
                f" FROM memories m WHERE {CURRENT} AND {visible}",
                params).fetchall()
            if not rows:
                return []
            stale = [r for r in rows if r[4] != self._model_tag or r[3] is None]
            if stale:
                raise RecallFailed(f"{len(stale)} memories lack a {self._model_tag} embedding; "
                                   "run backfill before recalling")
            qv = self._encode([query])[0]
            M = np.vstack([np.frombuffer(r[3], dtype="<f4") for r in rows])
            cos = M @ qv
        except RecallFailed:
            raise
        except Exception as e:
            raise RecallFailed(f"{type(e).__name__}: {e}") from e

        order = np.argsort(-cos)
        sem_rank = {rows[i][0]: rank for rank, i in enumerate(order)
                    if cos[i] >= MATCH_WITHHOLD}
        kw_rank = {mid: rank for rank, mid in
                   enumerate(self._keyword(query, visible, params, k * 4))}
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
                self, list(shown), by_id, now, limit=max(1, k // 2)).items():
            shown.setdefault(mid, (0.0, "association", by))
        # A conflict is shown whole: when a result has a conflicting partner this lookup can see,
        # the partner comes with it, so one never silently wins (docs/capabilities/RECALL.md).
        partners = {mid: [p for p in self.conflicts(mid) if p in by_id] for mid in shown}
        for ps in list(partners.values()):
            for p in ps:
                if p not in shown:
                    shown[p] = (0.0, "conflict", None)
                    partners[p] = [q for q in self.conflicts(p) if q in by_id]
        came_from = knodule.came_from(self, list(shown))
        out = []
        for mid, (s, via, by) in shown.items():
            r, c = by_id[mid]
            out.append(Recalled(id=mid, content=r[1],
                                topics=tuple(sorted(r[5].split(chr(31)))) if r[5] else (),
                                score=s, cosine=c, via=via, created_at=r[2],
                                belief=self.belief(mid, now), conflicts=tuple(partners[mid]),
                                brought_by=by, knodule=came_from.get(mid)))
        return out

    def _keyword(self, query: str, visible: str, params: list, limit: int) -> list[int]:
        terms = [t for t in _WORD.findall(query.lower()) if t not in _STOP and len(t) > 1]
        if not terms:
            return []
        return [r[0] for r in self.db.execute(
            f"SELECT m.id FROM memories_fts f JOIN memories m ON m.id = f.rowid"
            f" WHERE memories_fts MATCH ? AND {CURRENT} AND {visible}"
            f" ORDER BY f.rank LIMIT ?",
            (" OR ".join(f'"{t}"' for t in terms), *params, limit))]

    def close(self) -> None:
        self.db.close()
