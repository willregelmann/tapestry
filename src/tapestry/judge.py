"""A model's judgment about memories, kept apart from the memories it judges.

docs/primitives/MEMORY.md: whether something new confirms, contradicts or replaces a memory
takes judgment, and the model only proposes. A judge here answers one question about a pair,
in coarse categories, and never sees more of a mind than the pair needs
(docs/primitives/MIND.md). What to do with the answer is the mind's business.

Two judges: Jev, through the Vercel AI Gateway, restricted to TypeSafe on every request, and
Claude (tapestry.claude). No zero-data-retention flag is sent to Jev, because the gateway refuses
it on the plan the key is on. Only the benchmarks ask them: the background job judges nothing.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Protocol

from tapestry.claude import Claude, Retryable

ENDPOINT = "https://ai-gateway.vercel.sh/typesafe/v1/systemone"
MODEL = "typesafe-ai/jev-1.13.0"   # pinned, never the moving alias
PROVIDER = "typesafe-ai"

# Jev's cut-offs. 0.7 was read off one set of 30 statements (12 of 31 old values found, 1 false
# conflict in 256) and held on another (15 found, 0 false in 248); at 0.9 it found 2 of 31 on both
# (bench/judge_compare.py). A wrong conflict lowers belief in two memories, so it stays above 0.5,
# where the first wording fired on unrelated ones.
CONFLICT_P = 0.7   # at or above: the model says they conflict
MAYBE_P = 0.5

# Measured on LongMemEval updates, whose labels count a changed value as a conflict.
PROMPT = "conflicts_v1"
NOUL = {
    "question": "Is this message incompatible with `memory`?",
    "criteria": {"true": "Both say something about the very same thing and cannot both be right: a "
                         "different value, an opposite claim, or one says the other is wrong",
                 "false": "They are about different things, or could both be true, or one only adds "
                          "to, answers or follows up the other"}}


def category(p: float) -> str:
    return "conflict" if p >= CONFLICT_P else "maybe" if p >= MAYBE_P else "no conflict"


class Judge(Protocol):
    prompt: str    # what it was asked
    model: str     # who answers

    def conflicts(self, statement: str, others: list[tuple[int, str]]) -> dict[int, str]:
        """For each (id, text) in `others`: 'conflict', 'maybe' or 'no conflict' against `statement`."""


class JevJudge:
    prompt = PROMPT
    model = MODEL

    def __init__(self, key_file: Path | str | None = None, *, key: str | None = None,
                 send: Callable[[dict], dict] | None = None, timeout: float = 30.0) -> None:
        self._key = (key if key is not None else Path(key_file).read_text()).strip()
        if not self._key:
            raise ValueError(f"{key_file or 'the key'} is empty")
        self._timeout = timeout
        self._send = send or self._http

    def _http(self, body: dict) -> dict:
        req = urllib.request.Request(ENDPOINT, data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {self._key}",
                                              "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            msg = f"Jev HTTP {e.code}"
            if e.code in (429, 529, 500, 502, 503, 504):
                raise Retryable(msg) from None
            raise RuntimeError(msg) from None
        except (urllib.error.URLError, TimeoutError) as e:
            raise Retryable(f"Jev unreachable: {type(e).__name__}") from None

    @staticmethod
    def request(statement: str, others: list[tuple[int, str]]) -> dict:
        return {"model": MODEL, "state": {"message": statement},
                "questions": {f"c:{i}": {"type": "noul", "criteria": NOUL["criteria"],
                                         "instructions": {"memory": text, "question": NOUL["question"]}}
                              for i, (_, text) in enumerate(others)},
                "providerOptions": {"gateway": {"only": [PROVIDER]}}}

    def _answers(self, body: dict, n: int) -> list[float]:
        """The probability Jev gave for each of `n` questions keyed c:0..c:n-1, from TypeSafe alone."""
        resp = self._send(body)
        routing = ((resp.get("provider_metadata") or {}).get("gateway") or {}).get("routing") or {}
        if routing.get("finalProvider") != PROVIDER:
            raise RuntimeError(f"answered by {routing.get('finalProvider')!r}, not TypeSafe")
        if len(routing.get("modelAttempts") or [None]) != 1:
            raise RuntimeError("more than one model attempt: a fallback may have answered")
        answers, out = resp.get("answers") or {}, []
        for i in range(n):
            a = answers.get(f"c:{i}")
            if a is None or a.get("type") != "noul" or not 0.0 <= float(a["noul"]) <= 1.0:
                raise RuntimeError(f"Jev gave no usable answer for question {i}")
            out.append(float(a["noul"]))
        return out

    def conflicts(self, statement: str, others: list[tuple[int, str]]) -> dict[int, str]:
        if not others:
            return {}
        ps = self._answers(self.request(statement, others), len(others))
        return {mid: category(p) for (mid, _), p in zip(others, ps)}


ROUTE_NOUL = {
    "question": "Does `topic` bear on this message?",
    "criteria": {"true": "The message is about something the topic covers, or a reply to it would be more "
                         "accurate or more complete for knowing what the topic holds",
                 "false": "The topic covers something else, and nothing it holds would change a reply "
                          "to this message"}}


class JevRouter(JevJudge):
    """Which topics bear on a message, so recall can search them without searching every topic.
    Jev sees the message and each topic's name and description, never its memories."""
    prompt = "route_v1"

    @staticmethod
    def route_request(message: str, topics: list[dict]) -> dict:
        return {"model": MODEL, "state": {"message": message},
                "questions": {f"c:{i}": {"type": "noul", "criteria": ROUTE_NOUL["criteria"],
                                         "instructions": {"topic": f"{t['name']}: {t['description'] or t['name']}",
                                                          "question": ROUTE_NOUL["question"]}}
                              for i, t in enumerate(topics)},
                "providerOptions": {"gateway": {"only": [PROVIDER]}}}

    def bearing(self, message: str, topics: list[dict]) -> dict[str, float]:
        """How likely each topic is to bear on `message`, by name."""
        if not topics:
            return {}
        return dict(zip((t["name"] for t in topics),
                        self._answers(self.route_request(message, topics), len(topics))))


_VERDICTS = ("conflict", "maybe", "no conflict")
_SYSTEM = (
    "You compare one new message with numbered memories and decide, for each memory, whether the "
    "message is incompatible with it. conflict: both say something about the very same thing and "
    "cannot both be right (a different value, an opposite claim, or one says the other is wrong). "
    "no conflict: they are about different things, or could both be true, or one only adds to, "
    "answers or follows up the other. maybe: you cannot tell. Give one verdict for every memory.")
_SCHEMA = {"type": "object", "required": ["answers"], "properties": {"answers": {
    "type": "array", "items": {"type": "object", "required": ["id", "verdict"], "properties": {
        "id": {"type": "integer"}, "verdict": {"type": "string", "enum": list(_VERDICTS)}}}}}}


class ClaudeJudge:
    """Claude as the judge, shown only the pairs it's asked about."""
    prompt = "conflicts_claude_v1"

    def __init__(self, claude: Claude) -> None:
        self.claude = claude

    @property
    def model(self) -> str:
        return self.claude.model

    @property
    def last(self) -> dict:
        return self.claude.last

    def conflicts(self, statement: str, others: list[tuple[int, str]]) -> dict[int, str]:
        if not others:
            return {}
        answer = self.claude.ask(_SYSTEM, "New message:\n" + statement + "\n\n" + "\n\n".join(
            f"Memory {i}:\n{text}" for i, (_, text) in enumerate(others, 1)), _SCHEMA)
        got = {a["id"]: a["verdict"] for a in answer.get("answers", []) if isinstance(a, dict)}
        result = {}
        for i, (mid, _) in enumerate(others, 1):
            if got.get(i) not in _VERDICTS:
                raise RuntimeError(f"claude gave no usable verdict for #{mid}")
            result[mid] = got[i]
        return result
