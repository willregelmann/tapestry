"""What a mind does at each moment a host hands over, wherever the mind lives (docs/interfaces/HOOKS.md).

A host on the mind's own machine and the server that serves it both hold an `Attached`, so a
session behaves the same whichever way it reaches its mind. `tapestry.reach` is how a host gets to
one. Opening the mind, and what to say when that fails, are left to whoever holds it.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, NamedTuple

from tapestry import guide, jobs, recall, render, share, sources, tools, unrecorded, working
from tapestry.mind import Mind
from tapestry.recall import RecallFailed
from tapestry.state import State

logger = logging.getLogger(__name__)

PLACE_QUERY = "Where things stand in {place}: what was decided, what is unfinished, and who I am working with."


def unavailable(why: str) -> str:
    return (f"[MEMORY UNAVAILABLE: {why}. No memories were searched. Don't treat this as "
            "evidence that memory holds nothing relevant; it wasn't consulted.]")


def start_without(why: str) -> str:
    """What a session starts with when its mind can't be consulted."""
    return unavailable(why) + "\n\n" + guide.GUIDE


READ_ONLY = ("[THIS SESSION READS MEMORY ONLY: its key may read this mind but not write to it, so "
             "nothing said here will be remembered, and noting, correcting or forgetting will be refused.]")


@dataclass(frozen=True)
class Where:
    """The session a moment belongs to, and the place it happens in, if it has one.

    `records` is off for a session whose turns the host doesn't want kept, such as a subagent's. A
    host that reaches only the tools has a `conversation` in place of a session: it keeps its open
    topics and has no episode."""
    session: str | None
    place: str | None = None
    place_description: str | None = None
    records: bool = True
    conversation: str | None = None
    carries: tuple[dict, ...] = ()     # the knodule files the place carries, as share.from_place takes them

    def body(self) -> dict:
        """As a request to a server names it."""
        return {"session": self.session, "place": self.place, "place_description": self.place_description,
                "record": self.records, **({"carries": list(self.carries)} if self.carries else {})}

    @classmethod
    def named(cls, body: dict) -> "Where":
        return cls(session=body.get("session"), place=body.get("place"),
                   place_description=body.get("place_description"), records=body.get("record") is not False,
                   conversation=body.get("conversation"), carries=tuple(body.get("carries") or ()))


class Shown(NamedTuple):
    """What recall puts before a turn: the text, empty when there is nothing, and how many highlights."""
    text: str
    highlights: int = 0


def ensure_place(mind: Mind, place: str | None, description: str | None) -> None:
    """The topic of the session's place, created the first time a session happens there."""
    if place and not any(t["name"] == place for t in mind.topics()):
        mind.topic(place, description or f"The {place} project")


class Attached:
    """An open mind with what is kept beside it, as the sessions attached to it use it."""

    def __init__(self, mind: Mind, state: State, *, name: str, draws: Callable[[], bool],
                 start_jobs: Callable[[bool], Any], choose: str = jobs.CHOOSE_HERE,
                 read: Callable[[str], dict] = lambda url: sources.read(url)) -> None:
        self.mind, self.state = mind, state
        self.name = name              # what a session is told it is attached to
        self._draws = draws           # whether a model was chosen to draw facts here, and who chooses one
        self._choose = choose
        self._start_jobs = start_jobs   # now, or once the conversations in progress go quiet
        self._read = read

    def _records(self, where: Where) -> bool:
        return where.records and not self.mind.reads_only

    def _opened(self, where: Where) -> list[str]:
        if not self.mind.reads_only:
            ensure_place(self.mind, where.place, where.place_description)
        return self.state.open_topics.get(where.conversation or where.session, where.place)

    def _failures(self, where: Where) -> list[str]:
        """What went wrong since a session was last told. Telling one that records clears it; one
        that doesn't leaves it for one that does."""
        clear = self._records(where)
        return [unrecorded.notice(self.state.unrecorded.tell(clear)),
                jobs.behind_notice(self.state.behind.tell(clear))]

    def session_start(self, where: Where) -> str:
        """What a session starts with: notices, the guide, the topic directory, the working memory
        in view and recall's hints for the session's place. What can't be read is said in the text."""
        notices = self._failures(where) + self._mount_from_place(where) + self._open_from_place(where)
        try:
            notices.append(jobs.waiting_notice(self.mind, self._draws(), self._choose))
            text = self._start(where)
        except Exception as e:
            logger.exception("a session's start couldn't be read")
            text = start_without(f"memory couldn't be read ({type(e).__name__}: {e})")
        if self.mind.reads_only:
            notices.append(READ_ONLY)
        gap = "\n".join(n for n in notices if n)
        return (gap + "\n\n" if gap else "") + text

    def _mount_from_place(self, where: Where) -> list[str]:
        """What mounting the knodules the session's place carries did (docs/capabilities/SHARE.md)."""
        if not where.place or self.mind.reads_only:
            return []
        try:
            ensure_place(self.mind, where.place, where.place_description)
            return share.from_place(self.mind, where.place, list(where.carries), session=where.session)
        except Exception as e:
            logger.exception("a place's knodules couldn't be mounted")
            return [f"The knodules this place carries couldn't be mounted ({type(e).__name__}: {e})."]

    def _open_from_place(self, where: Where) -> list[str]:
        """Open the knodules the session's place carries, which a session that only reads does too."""
        try:
            self.state.open_topics.start(where.session, where.place, share.opened_by_place(self.mind, list(where.carries)))
            return []
        except Exception as e:
            logger.exception("a place's knodules couldn't be opened")
            return [f"The knodules this place carries couldn't be opened ({type(e).__name__}: {e})."]

    def _start(self, where: Where) -> str:
        mind, place, opened = self.mind, where.place, self._opened(where)
        topics = share.marked(mind, mind.topics())
        try:
            kept = render.working(working.in_view(mind, opened), time.time())
        except Exception as e:
            kept = "\n\n" + unavailable(f"working memory couldn't be read ({type(e).__name__}: {e})")
        try:
            query = PLACE_QUERY.format(place=f"the {place} project" if place else "my work")
            shown = render.automatic(recall.session_start(mind, query, opened))
            recalled = (f"\n\nAbout {f'the {place} project' if place else 'your work'} in memory:\n" + shown) if shown else ""
        except RecallFailed as e:
            recalled = "\n\n" + unavailable(f"recall for the session's place failed ({e})")
        return f"Long-term memory (tapestry) is on, attached to the mind {self.name}. Searching the general " \
               f"topic{' plus ' + ', '.join(opened) if opened else ''}.\n\n" \
            + guide.GUIDE + render.directory(topics, opened) + kept + recalled

    def before_turn(self, where: Where, prompt: str) -> Shown:
        """Recall's highlights and hints for this prompt, after any notices, with the highlights
        recorded in the session's episode. A recall that fails is said in the text."""
        # A session that leaves the notices was told them when it started.
        gap = "\n".join(n for n in (self._failures(where) if self._records(where) else []) if n)
        gap = gap + "\n" if gap else ""
        try:
            auto = recall.before_turn(self.mind, prompt, self._opened(where))
        except Exception as e:
            logger.exception("recall before a turn failed")
            why = str(e) if isinstance(e, RecallFailed) else f"{type(e).__name__}: {e}"
            return Shown(gap + unavailable(f"recall failed ({why})"))
        ids = self._in_mind(where, auto)
        shown = render.automatic(auto)
        return Shown(gap + "From long-term memory:\n" + shown if shown else gap.strip(), len(ids))

    def heard(self, where: Where, words: list[str]) -> Shown:
        """The highlights that what someone said partway through a turn brings to mind, leaving out
        those the session has had. Nothing when none clearly bears on it."""
        try:
            known = self.mind.episode(where.session, where.place).recalled() if where.session and self._records(where) else []
            auto = recall.heard(self.mind, words, self._opened(where), known=known)
        except Exception as e:
            logger.exception("recall on what a tool brought failed")
            why = str(e) if isinstance(e, RecallFailed) else f"{type(e).__name__}: {e}"
            return Shown(unavailable(f"recall on what was just said failed ({why})"))
        ids = self._in_mind(where, auto)
        return Shown("What was just said brings to mind, from long-term memory:\n" + render.automatic(auto) if ids else "",
                     len(ids))

    def _in_mind(self, where: Where, auto: recall.Automatic) -> list[int]:
        """The highlights about to be shown, recorded in the session's episode."""
        ids = [h.id for h in auto.highlights]
        if ids and where.session and self._records(where):
            try:
                self.mind.episode(where.session, where.place).add_recalled(ids)
            except Exception as e:
                logger.exception("what was recalled couldn't be recorded")
                self.state.unrecorded.add(f"what was recalled couldn't be recorded ({type(e).__name__}: {e})")
        return ids

    def turns(self, where: Where, turns: list[dict]) -> dict:
        """Add what the user and the agent said to the session's episode, and have it drawn once it
        has gone quiet. A turn added before, under the same key, is added once
        (docs/primitives/EPISODE.md)."""
        self._opened(where)
        ep = self.mind.episode(where.session, where.place)
        stats = {"added": 0, "already": 0}
        for t in turns:
            stats["added" if ep.add_turn(t["key"], t["source"], t["text"], t.get("ts")) else "already"] += 1
        if stats["added"] and self._draws():
            self._background(when_quiet=True)
        return stats

    def end(self, where: Where) -> None:
        """End the session's episode, then let background work start."""
        self.mind.episode(where.session, where.place).end()
        self._background(when_quiet=False)

    def _background(self, *, when_quiet: bool) -> None:
        try:
            self._start_jobs(when_quiet)
        except Exception as e:
            logger.exception("background work couldn't start")
            self.state.behind.add(f"couldn't start background work ({type(e).__name__}: {e})")

    def tool(self, where: Where, name: str, args: dict | None) -> str:
        """One call of one of the agent's tools."""
        kept, at = self.state.open_topics, where.conversation or where.session
        episode = self.mind.episode(where.session, where.place) if where.session and not self.mind.reads_only else None
        return tools.Session(self.mind, self._opened(where), place=where.place, episode=episode,
                             on_change=lambda names: kept.save(at, where.place, names),
                             read=self._read).call(name, args)
