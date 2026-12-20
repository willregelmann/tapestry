"""Who said what: naming whoever a turn or a piece of evidence came from, and the one convention by
which a tool's result, or text put before the agent, says whose words it carries
(docs/interfaces/SAID.md).

Someone who is neither the user nor the agent is the source "someone:NAME", or "someone" alone when
it isn't known who. The name is part of the source, so two people are two sources wherever sources
are compared, and nobody can be given a name that makes them the user.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from typing import Any

SOMEONE = "someone"
NAME_CHARS = 80
_MARK = re.compile(r'<said((?:\s+\w+(?:="[^"]*")?)*)\s*>(.*?)</said>', re.DOTALL)
_ATTRIBUTE = re.compile(r'(\w+)(?:="([^"]*)")?')


def someone(name: Any = None) -> str:
    """The source for someone else's words."""
    name = " ".join(str(name or "").split())[:NAME_CHARS]
    return f"{SOMEONE}:{name}" if name else SOMEONE


def kind(source: str) -> str:
    """What sort of source this is, whoever it names."""
    return SOMEONE if source.startswith(f"{SOMEONE}:") else source


def name(source: str) -> str | None:
    """Who a source names, when it is someone and it's known who."""
    return source[len(SOMEONE) + 1:] if source.startswith(f"{SOMEONE}:") else None


class Unclear(ValueError):
    """A tool result carries words without saying, in the agreed form, whose they are."""


def _turn(source: str, text: str, given: Any, otherwise: str) -> dict:
    """One thing someone said. Its `id`, where it was given one, is the same wherever it is handed
    over, so it is one turn however often and by whichever way it comes. The speaker and the words
    are part of what it is known by: an id used twice for different words hides neither."""
    text = text.strip()
    if given is None:
        return {"key": otherwise, "source": source, "text": text}
    told = "\0".join((str(given), source, text))
    return {"key": "said:" + hashlib.sha256(told.encode()).hexdigest(), "source": source, "text": text}


def carried(result: Any, *, call: str) -> list[dict]:
    """The turns a tool's result says it carries: {"key", "source", "text"} each, none when it says
    nothing. `call` is the call it answers."""
    if isinstance(result, str):
        # Claude Code hands a hook structured content in place of the blocks, as JSON text.
        try:
            result = json.loads(result)
        except ValueError:
            return []
    holders = [result] if isinstance(result, dict) else \
        [b.get("_meta") for b in result if isinstance(b, dict)] if isinstance(result, list) else []
    entries = [e for h in holders if isinstance(h, dict) and isinstance(h.get("said"), list) for e in h["said"]]
    out = []
    for i, e in enumerate(entries):
        by, own = (e.get("by"), e.get("self") is True) if isinstance(e, dict) else (None, False)
        named = isinstance(by, str) and bool(by.strip())
        if named == own or not isinstance(e.get("text"), str):
            raise Unclear("words were handed over without saying whose they are; each needs text and either by or self")
        out.append(_turn("agent" if own else someone(by), e["text"], e.get("id"), f"said:{call}:{i}"))
    return out


def marked(text: str, source: str | None, *, key: str) -> list[dict]:
    """Text put before the agent as the turns in it, in order: {"key", "source", "text"} each. What
    is marked was said by whoever the mark names. The rest was said by `source`, or is nobody's
    words and left out when that is None. `key` is the text's own."""
    parts, at = [], 0
    for m in _MARK.finditer(text):
        of = {k: html.unescape(v) for k, v in _ATTRIBUTE.findall(m[1])}
        # A mark that doesn't settle who spoke still says it wasn't whoever sent the text.
        who = "agent" if "self" in of and "by" not in of else someone(of.get("by") if "self" not in of else None)
        parts += [(source, text[at:m.start()], None), (who, html.unescape(m[2]), of.get("id"))]
        at = m.end()
    parts = [p for p in [*parts, (source, text[at:], None)] if p[0] and p[1].strip()]
    # Minds already hold what was sent under the text's own key, which the first part must keep.
    return [_turn(who, words, given, f"{key}:{i}" if i else key) for i, (who, words, given) in enumerate(parts)]


def heard(text: str, source: str | None) -> str:
    """What was said in text put before the agent, for recall to look for: the words, without the marks
    and, when `source` is None, without what a program wrote around them. Text that holds nobody's words
    is all there is to go by, and comes back whole."""
    return "\n".join(t["text"] for t in marked(text, source, key="")) or text


def unmarked(text: str) -> str:
    """Text with any mark in it made plain, for what Tapestry itself puts before the agent: a memory
    shown again is nobody saying it again."""
    return re.sub(r"<(/?said\b)", r"&lt;\1", text)
