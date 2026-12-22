"""What crosses between a host and whatever holds its mind, at each moment the host hands over
(docs/interfaces/HOOKS.md), and what a session is told when its mind can't be reached.

A hook is a process of its own that runs before every prompt, so this imports nothing that takes
time to load: what does the work is `tapestry.served`, where the mind is held.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import NamedTuple

from tapestry import guide


def unavailable(why: str) -> str:
    return (f"[MEMORY UNAVAILABLE: {why}. No memories were searched. Don't treat this as "
            "evidence that memory holds nothing relevant; it wasn't consulted.]")


def start_without(why: str) -> str:
    """What a session starts with when its mind can't be consulted."""
    return unavailable(why) + "\n\n" + guide.GUIDE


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
        """As a request names it."""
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
