"""Consolidate: the automatic path into memory (docs/capabilities/CONSOLIDATE.md).

A model reads what an episode said and proposes the facts it taught. Deciding what was
taught, and what each fact builds on, is the model's judgment. Everything else is fixed
here, whatever the model says:
- a fact cites the turns it came from, and is attributed to whoever said them;
- it can only build on, repeat or replace memories the model was shown, and someone who is neither
  the user nor the agent replaces only what they alone said before;
- a fact the mind already holds gets the conversation as evidence, never a second copy;
- facts drawn from one moment, the same turns, are linked to each other and to what they build on;
- it only adds; a replacement goes through the same supersession as any other;
- running it twice over the same turns changes nothing.

A reading (a source the agent or the owner chose) is drawn in full, not for its gist: in small
windows so a long source leaves as much for its length as a short one, with no budget. Its facts
are the source's claim, cited by where it is found and when it was read, filed in the topic it
was read for. A source read again is drawn only where its words changed: a fact there can
replace only what the same source said before, and what it no longer says is withdrawn.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from typing import Protocol

from opentelemetry import trace

from tapestry import belief, embed, evidence, said
from tapestry.episode import Episode, passage, waiting
from tapestry.evidence import says
from tapestry.mind import Mind
from tapestry.topic import GENERAL, above, topic_name

WINDOW_CHARS = 48_000   # what one call reads at most
TURN_CHARS = 8_000      # what one turn shows at most, so one long paste can't fill a window
KNOWN = 40              # the most memories a model is shown beside a window
READING_CHARS = 8_000   # what one call reads of a source: measured against 48k in bench.study
KNOWN_PER_PASSAGE = 4   # the memories nearest each passage of a reading that it is shown
SAME = embed.MODEL.cuts.same   # a fact read this close in meaning to one held is that fact, whatever the model said

tracer = trace.get_tracer("tapestry.consolidate")

class Drawer(Protocol):
    prompt: str    # what it was asked
    model: str     # who answers

    def draw(self, *, place: str | None, date: str, topics: list[dict], known: list[tuple[int, str]],
             turns: list[tuple[int, str, str]]) -> dict:
        """The facts these turns taught, said on `date`: {"facts": [...], "new_topics": [...]}. Each fact has
        content, said_by (a speaker as the turns name them, or inferred), turns (the numbers given), topics, and
        optionally volatility, builds_on, same_as and replaces (ids from `known`)."""


def windows(turns: list[dict], limit: int | None = None) -> list[list[dict]]:
    limit = limit or WINDOW_CHARS
    out, cur, size = [], [], 0
    for t in turns:
        n = min(len(t["text"]), TURN_CHARS)
        if cur and size + n > limit:
            out.append(cur)
            cur, size = [], 0
        cur.append(t)
        size += n
    return out + ([cur] if cur else [])


def _shown(text: str) -> str:
    return text if len(text) <= TURN_CHARS else text[:TURN_CHARS] + f" [cut: {len(text)} chars]"


def _known(mind: Mind, ep: Episode, window: list[dict]) -> list[tuple[int, str]]:
    """What the model may say a fact builds on, repeats or replaces: what was in mind during
    these turns, and what the mind holds nearest what anyone but the agent said."""
    ids = ep.recalled_between(window[0]["ts"], window[-1]["ts"])
    every = [t["name"] for t in mind.topics()]
    for t in window:
        if t["source"] != "agent":
            ids += [r.id for r in mind.recall(t["text"][:1000], topics=every, k=3)]
    ids = list(dict.fromkeys(ids))[:KNOWN]
    return [(i, mind.content(i)) for i in ids]


def draw_episode(mind: Mind, ep: Episode, drawer: Drawer) -> dict:
    """Draw facts from every exchange of `ep` that is over and not drawn yet, each read on its own,
    since the model is told one date for all it reads. Returns what was done."""
    if ep.reading:
        return draw_reading(mind, ep, drawer)
    stats = {"facts": 0, "confirmed": 0, "replaced": 0, "dropped": 0, "windows": 0}
    for window in (w for exchange in ep.settled() for w in windows(exchange)):
        known = _known(mind, ep, window)
        known_ids = {i for i, _ in known}
        date = dt.datetime.fromtimestamp(window[0]["ts"], dt.timezone.utc).strftime("%A %Y-%m-%d")
        with tracer.start_as_current_span("draw") as span:
            answer = drawer.draw(place=ep.place, date=date, topics=mind.topics(), known=known,
                                 turns=[(i, t["source"], _shown(t["text"])) for i, t in enumerate(window, 1)])
            span.set_attributes(_spent(drawer))
        described = {}
        for nt in answer.get("new_topics") or []:
            try:
                described[topic_name(nt["name"])] = str(nt.get("description") or "").strip()
            except (KeyError, TypeError, ValueError):
                continue
        existing = {t["name"] for t in mind.topics()}
        born: list[tuple[int, set[str]]] = []
        builds: set[int] = set()
        for fact in answer.get("facts") or []:
            done = _record(mind, ep, drawer, window, fact, known_ids, existing, described, born)
            if done is None:
                stats["dropped"] += 1
                continue
            kind, mid, links = done
            stats[kind] += 1
            builds |= links
        if born:
            mind.strengthen(set(ep.recalled_between(window[0]["ts"], window[-1]["ts"])) | builds,
                            at=window[-1]["ts"])
        ep.mark_drawn(window[-1]["seq"])
        stats["windows"] += 1
    return stats


def _record(mind, ep, drawer, window, fact, known_ids, existing, described, born):
    """One proposed fact, through the checks. None when it can't stand."""
    content = str(fact.get("content") or "").strip()
    cited = [window[i - 1] for i in fact.get("turns") or [] if isinstance(i, int) and 1 <= i <= len(window)]
    if not content or not cited:
        return None
    # Attributed to whoever said it: a claim put in a speaker's mouth that none of its turns
    # has them saying is the model's inference.
    by = fact.get("said_by") if any(t["source"] == fact.get("said_by") for t in cited) else "inference"
    ids = lambda f: {i for i in (fact.get(f) if isinstance(fact.get(f), list) else [fact.get(f)])
                     if isinstance(i, int) and i in known_ids and mind.current(i)}
    same, replaces, builds_on = ids("same_as"), ids("replaces"), ids("builds_on")
    if said.kind(by) == said.SOMEONE:
        # Two people who disagree each keep their claim, and one nobody can name is never known to
        # be the one who spoke before.
        own = {m for m in replaces if said.name(by) and evidence.said_only_by(mind, m, by)}
        replaces, builds_on = own, builds_on | (replaces - own)
    keys = [t["key"] for t in cited]
    at = cited[-1]["ts"]
    if same:
        mid = min(same)
        mind.confirm(mid, source=by, at=at, episode=ep.id, reasoner=drawer.model, drawn_from=keys)
        return "confirmed", mid, {mid} | builds_on
    topics = set()
    for name in fact.get("topics") or []:
        if name == GENERAL:
            continue
        # A topic under another needs that one to be there, or described beside it: a fact is
        # never filed under nothing.
        if name in existing or (name in described and all(a in existing or a in described for a in _above(name))):
            topics.add(name)
    if not topics and GENERAL not in (fact.get("topics") or []) and ep.place:
        topics.add(ep.place)    # unclear where it matters: narrowly, where it was said
    for name in sorted(topics - existing):
        for new in (*reversed(_above(name)), name):
            if new not in existing:
                mind.topic(new, described.get(new) or f"Created while drawing facts from {ep.id}")
                existing.add(new)
    volatility = fact.get("volatility") if fact.get("volatility") in belief.HALF_LIFE else None
    old = min(replaces) if replaces else None
    key = "drawn:" + hashlib.sha256(f"{ep.id}\0{window[-1]['seq']}\0{content}".encode()).hexdigest()
    mid = mind.remember(content, source=by, topics=sorted(topics), at=at, episode=ep.id, key=key,
                        volatility=volatility, supersedes=old, superseded_by_judgment_of="inference",
                        associate=[*(m for m, ks in born if ks & set(keys)), *sorted(builds_on),
                                   *sorted(replaces)],
                        drawn_from=keys, reasoner=drawer.model)
    for other in sorted(replaces):      # one new fact can make several old ones out of date
        if mind.current(other):
            mind.supersede(other, mid, source="inference", at=at, episode=ep.id)
    born.append((mid, set(keys)))
    return ("replaced" if old else "facts"), mid, builds_on


def cited(ep: Episode, at: float) -> str:
    """How evidence names a source that was read, once the reading itself may have gone."""
    when = dt.datetime.fromtimestamp(at, dt.timezone.utc).strftime("%Y-%m-%d")
    return f"read from {ep.address} ({ep.title}), {when}"


def draw_reading(mind: Mind, ep: Episode, drawer) -> dict:
    """Draw what a source says that is worth knowing later about what it was read for
    (docs/capabilities/CONSOLIDATE.md), from the passages whose words changed since the source was
    last read, then record what the source says now. Returns what was done. A reading someone else
    is drawing, such as a subagent in its session, is left to them."""
    stats = {"facts": 0, "confirmed": 0, "replaced": 0, "dropped": 0, "windows": 0, "unchanged": 0,
             "withdrawn": 0}
    if not hasattr(drawer, "read"):
        raise RuntimeError(f"the chosen drawer can't read sources, so {ep.address} waits unread")
    holder = f"job:{drawer.model}"
    if not ep.claim(holder):
        return stats
    try:
        stats["unchanged"] = _plan(mind, ep)["unchanged"]
        while (shown := next_window(mind, ep)) is not None:
            with tracer.start_as_current_span("read") as span:
                facts = drawer.read(**shown.asked)
                span.set_attributes(_spent(drawer))
            done = record_window(mind, ep, shown, facts, reasoner=drawer.model)
            ep.mark_drawn(shown.through)    # whatever was refused: the job has nobody to ask again
            for k in ("facts", "confirmed", "replaced", "dropped", "windows"):
                stats[k] += done[k]
            ep.claim(holder)    # renewed, so a long source isn't taken from the job halfway
        stats["withdrawn"] = finish_reading(mind, ep)
    finally:
        ep.release(holder)
    return stats


def _plan(mind: Mind, ep: Episode) -> dict:
    """Where the drawing of a reading stands: what the source says now, what it said before that it no
    longer says in the same words, and the passages still to be drawn whose words changed."""
    now = {t["key"]: passage(t["text"]) for t in ep.turns()}
    before = mind.said_now(ep.address) or set()
    said_before = [(i, mind.content(i)) for i in mind.said_by(ep.address, before - set(now.values()))][:KNOWN]
    waiting_turns = ep.turns(after=ep.drawn_through)
    fresh = [t for t in waiting_turns if now[t["key"]] not in before]
    return {"now": now, "said_before": said_before, "fresh": fresh, "unchanged": len(waiting_turns) - len(fresh)}


class Shown:
    """One window of a reading, and everything its drawer is shown beside it."""

    def __init__(self, ep: Episode, window: list[dict], about: str, known: list[tuple[int, str]],
                 said_before: list[tuple[int, str]], topics: list[str], now: dict[str, str]) -> None:
        self.window, self.topics, self.now = window, topics, now
        self.replaceable = {i for i, _ in said_before}
        self.known_ids = {i for i, _ in known} | self.replaceable
        self.at = window[0]["ts"]
        self.asked = {"about": about, "title": ep.title or ep.address, "known": known, "before": said_before,
                      "date": dt.datetime.fromtimestamp(self.at, dt.timezone.utc).strftime("%Y-%m-%d"),
                      "passages": [(i, _shown(t["text"])) for i, t in enumerate(window, 1)]}

    @property
    def through(self) -> int:
        """The last turn of the window: what names it."""
        return self.window[-1]["seq"]


def next_window(mind: Mind, ep: Episode) -> Shown | None:
    """The first window of a reading still to be drawn, with what its drawer is shown, or None once
    every passage whose words changed has been drawn. Asked again before that window is recorded, it
    gives the same window."""
    plan = _plan(mind, ep)
    ahead = windows(plan["fresh"], READING_CHARS)
    if not ahead:
        return None
    topics = [ep.topic] if ep.topic and ep.topic != GENERAL else []
    described = {t["name"]: t["description"] for t in mind.topics()}
    about = described.get(ep.topic) or ep.topic or ep.title or "what the source is about"
    replaceable = {i for i, _ in plan["said_before"]}
    ids: list[int] = []
    for t in ahead[0]:
        ids += [r.id for r in mind.recall(f"{ep.title}\n{t['text']}"[:1000], topics=topics, k=KNOWN_PER_PASSAGE)]
    known = [(i, mind.content(i)) for i in list(dict.fromkeys(ids))[:KNOWN] if i not in replaceable]
    return Shown(ep, ahead[0], about, known, plan["said_before"], topics, plan["now"])


def _numbers(given) -> list[int]:
    """The passages or memories a drawer named, as one number or a list. A subagent's host may not hold
    it to the schema, so a number written as text ("6", "#12") is the number it says."""
    out = []
    for i in given if isinstance(given, list) else [given]:
        if isinstance(i, str) and re.fullmatch(r"#?[0-9]{1,18}", i.strip()):
            i = int(i.strip().lstrip("#"))
        if isinstance(i, int) and not isinstance(i, bool):
            out.append(i)
    return out


def record_window(mind: Mind, ep: Episode, shown: Shown, facts: list[dict], *, reasoner: str) -> dict:
    """What a drawer proposed for one window of a reading, through the checks: each fact cites passages
    of the window, is the source's claim, filed in the topic the reading was read for, and builds on,
    repeats or replaces only memories its drawer was shown, replacing only what the same source said
    before. Whoever drew it, the same checks. Returns what was done, with why each fact refused was,
    by its place in the list. The caller marks the window drawn."""
    facts = facts if isinstance(facts, list) else [facts]
    stats = {"facts": 0, "confirmed": 0, "replaced": 0, "dropped": 0, "windows": 1, "proposed": len(facts),
             "refused": []}
    window, topics, at, replaceable = shown.window, shown.topics, shown.at, set(shown.replaceable)
    born: list[tuple[int, set[str]]] = []
    for n, fact in enumerate(facts, 1):
        fact = fact if isinstance(fact, dict) else {}
        content = str(fact.get("content") or "").strip()
        from_ = [window[i - 1] for i in _numbers(fact.get("passages")) if 1 <= i <= len(window)]
        if not content or not from_:
            stats["dropped"] += 1
            stats["refused"].append({"fact": n, "why": "it has no content" if not content else
                                     f"its passages name none of the passages shown, which are numbered 1 to {len(window)}"})
            continue
        keys = [t["key"] for t in from_]
        said = says(ep.address, (shown.now[k] for k in keys))
        pick = lambda f, among: {i for i in _numbers(fact.get(f)) if i in among and mind.current(i)}
        same, builds_on = pick("same_as", shown.known_ids), pick("builds_on", shown.known_ids)
        old = min(pick("replaces", replaceable), default=None)
        if not same and old is None:
            # The model is shown only some of what the mind holds, so it can't be what
            # decides that a fact is new.
            near = mind.recall(content, topics=topics, k=1, a_fact=True)
            if near and near[0].cosine >= SAME:
                same = {near[0].id}
        if same:
            mind.confirm(min(same), source="web", at=at, episode=ep.id, reasoner=reasoner,
                         drawn_from=keys, cites=cited(ep, at), says_as=said)
            stats["confirmed"] += 1
            continue
        volatility = fact.get("volatility") if fact.get("volatility") in belief.HALF_LIFE else None
        key = "read:" + hashlib.sha256(f"{ep.address}\0{ep.id}\0{content}".encode()).hexdigest()
        mid = mind.remember(content, source="web", topics=topics, at=at, episode=ep.id, key=key,
                            volatility=volatility, reasoner=reasoner, drawn_from=keys,
                            cites=cited(ep, at), says_as=said, supersedes=old,
                            associate=[*(m for m, ks in born if ks & set(keys)), *sorted(builds_on),
                                       *([old] if old is not None else [])])
        replaceable.discard(old)
        born.append((mid, set(keys)))
        stats["replaced" if old is not None else "facts"] += 1
    return stats


def finish_reading(mind: Mind, ep: Episode) -> int:
    """Once every passage whose words changed has been drawn: record what the source says now, withdraw
    what only it said and no longer says, and mark the whole reading drawn. Returns how many were
    withdrawn."""
    turns = ep.turns()
    if not turns:
        return 0
    withdrawn = mind.source_says(ep.address, (passage(t["text"]) for t in turns), at=turns[0]["ts"], episode=ep.id)
    ep.mark_drawn(turns[-1]["seq"])
    return len(withdrawn)


def _spent(drawer: Drawer) -> dict:
    """What the drawer says its last call used, for that call's span."""
    last = getattr(drawer, "last", None) or {}
    return {k: v for k in ("model", "input_tokens", "output_tokens", "cost_usd") if (v := last.get(k)) is not None}


def _above(name: str) -> list[str]:
    """Every topic `name` sits under, nearest first."""
    out = []
    while (name := above(name)):
        out.append(name)
    return out


def consolidate(mind: Mind, drawer: Drawer, *, limit: int = 10) -> dict:
    """Draw facts from up to `limit` episodes holding something said that is over and not drawn yet."""
    total = {"episodes": 0}
    for ep in waiting(mind)[:limit]:
        for k, v in draw_episode(mind, ep, drawer).items():
            total[k] = total.get(k, 0) + v
        total["episodes"] += 1
    return total
