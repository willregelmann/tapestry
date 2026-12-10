"""How recalled memories are shown to an agent, the same in every host.
How the agent should read them is in tapestry.guide.

Match and belief are separate labels with separate vocabularies, so neither
can be read as the other (docs/capabilities/RECALL.md). Match is how well a
memory fits the moment; belief is how much it is believed, and why.
"""

from __future__ import annotations

import datetime as dt
import time

from tapestry import belief
from tapestry.mind import Recalled
from tapestry.recall import Automatic

# The most characters of recall put in front of the agent before a turn, in every host.
PROMPT_BUDGET = 9_000


def learned(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%b %Y")


def line(r: Recalled, *, with_id: bool = True) -> str:
    ident = f"#{r.id} · " if with_id else ""
    topics = f"{', '.join(r.topics)} · " if r.topics else ""
    b = r.belief
    belief_label = (f"belief: {b.word} ({min(b.p, 0.99):.2f}), {belief.why(b, time.time())}" if b
                    else "belief: unknown")
    conflict = f" · CONFLICTS with {', '.join(f'#{c}' for c in r.conflicts)}" if r.conflicts else ""
    # Reached through an association, not matched to the moment, and it says which memory brought it.
    match = (f"brought to mind by #{r.brought_by}" if with_id else "brought to mind by another memory") \
        if r.brought_by is not None else f"match: {r.match}"
    knodule = f" · from knodule {r.knodule}" if r.knodule else ""
    return (f"[{ident}{topics}{match} · cos {r.cosine:.2f} · {belief_label}{conflict}{knodule}"
            f" · learned {learned(r.created_at)}] {r.content}")


def block(results: list[Recalled], *, with_id: bool = True) -> str:
    return "\n".join(line(r, with_id=with_id) for r in results)


def fitting(results: list[Recalled], budget: int) -> int:
    """How many of `results`, from the best match down, budgeted() shows: the best always, cut if
    it has to be, then each one while it fits."""
    used = 0
    for i, r in enumerate(results):
        used += len(line(r)) + (1 if i else 0)
        if used > budget:
            return max(i, 1)
    return len(results)


def budgeted(results: list[Recalled], budget: int, *, via_tool: bool = True) -> str:
    """block() cut to `budget` characters in rank order, never mid-memory except the first.

    Results are kept from the best match down until one doesn't fit; that one and every
    weaker one are left out, so a weaker memory is never shown in place of a stronger one
    (docs/capabilities/RECALL.md). If the best match alone is over budget it is cut and
    says so, rather than leaving the block empty. A line at the end counts what was left out.
    `via_tool` says whether the reader can fetch the rest with tapestry_recall; a tool's own
    output can't point at itself.
    """
    whole = "; tapestry_recall shows it whole" if via_tool else ""
    rest = "tapestry_recall shows them" if via_tool else "a narrower query shows them"
    n = fitting(results, budget)
    shown = [line(r) for r in results[:n]]
    if shown and len(shown[0]) > budget:
        note = f" [cut: {len(results[0].content)} chars{whole}]"
        shown[0] = shown[0][:max(0, budget - len(note))] + note
    left = len(results) - n
    if left:
        shown.append(f"({left} more {'memory' if left == 1 else 'memories'} matched but "
                     f"didn't fit; {rest})")
    return "\n".join(shown)


def automatic(a: Automatic, budget: int = PROMPT_BUDGET) -> str:
    """Highlights in full, then hints at where more may be, or nothing when there's neither."""
    hints = []
    if a.more:
        where = ", ".join(t or "the general topic" for t in a.more)
        n = sum(a.more.values())
        hints.append(f"{n} {'more ' if a.highlights else ''}{'memory matches' if n == 1 else 'memories match'} in {where}")
    if a.topics:
        hints.append(f"unopened topics that may bear on this: {', '.join(a.topics)}")
    hint = f"Hints: {'; '.join(hints)}." if hints else ""
    body = budgeted(a.highlights, budget - len(hint) - 1) if a.highlights else ""
    return "\n".join(p for p in (body, hint) if p)


def ago(ts: float, now: float) -> str:
    s = max(0.0, now - ts)
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if s >= size:
            n = int(s // size)
            return f"{n} {unit}{'' if n == 1 else 's'} ago"
    return "just now"


def working_line(w: dict, now: float) -> str:
    """One working memory as it's shown everywhere: its handle, where it sits, how long ago it
    was last written and when it ends (docs/primitives/WORKING_MEMORY.md)."""
    end = (f" · ends {dt.datetime.fromtimestamp(w['until']).astimezone().strftime('%Y-%m-%d %H:%M')}"
           if w["until"] is not None else "")
    return f"[w{w['id']} · {w['topic']} · written {ago(w['written_at'], now)}{end}] {w['content']}"


def working(rows: list[dict], now: float) -> str:
    """The working memory in view at the start of a session, or nothing when there is none."""
    if not rows:
        return ""
    return ("\n\nWorking memory, kept in view by you or an earlier session until rewritten or removed "
            "(tapestry_working):\n" + "\n".join(working_line(w, now) for w in rows))


def directory(topics: list[dict], open_: list[str]) -> str:
    """The topics worth the agent's context at the start of a session: those at the top that hold
    something, and those that are open, wherever they sit. Names and descriptions, never contents.
    A topic under another is counted on the one above it and listed by the topics tool, and so is
    a topic that holds nothing, since it can't answer anything."""
    top = [t for t in topics if "/" not in t["name"]]
    listed = [t for t in topics if t["name"] in open_ or (t in top and t["memories"])]
    if not listed:
        return ""

    def row(t: dict) -> str:
        under = sum(c["name"].startswith(t["name"] + "/") for c in topics)
        held = f"{t['memories']} memories" + (f", {under} topic{'' if under == 1 else 's'} under it" if under else "")
        mounted = f" (knodule {t['knodule']})" if t.get("knodule") else ""
        return (f"- {t['name']}{' (open)' if t['name'] in open_ else ''}{mounted}: "
                f"{t['description'] or 'no description'} ({held})")
    empty = sum(1 for t in top if t not in listed)
    rest = (f"\n{empty} more {'topic holds' if empty == 1 else 'topics hold'} nothing yet; "
            "tapestry_topics lists them.") if empty else ""
    return ("\n\nMemory topics. Only the general topic and open ones are searched "
            "automatically; name others in tapestry_recall to search them too. Searching a topic "
            "searches the topics under it; tapestry_topics lists those:\n"
            + "\n".join(row(t) for t in listed) + rest)
