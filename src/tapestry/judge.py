"""A model's judgment about memories, kept apart from the memories it judges.

docs/primitives/MEMORY.md: whether something new confirms, contradicts or replaces a memory
takes judgment, and the model only proposes. A judge here answers one question about a pair,
in coarse categories, and never sees more of a mind than the pair needs
(docs/primitives/MIND.md). What to do with the answer is the mind's business.

Two judges: Jev, through the Vercel AI Gateway, restricted to TypeSafe on every request, and
Claude through `claude -p`. The owner has agreed to memories going to Jev. No zero-data-retention
flag is sent, because the gateway refuses it on the plan the key is on. Only Claude can also draw
facts from a conversation (tapestry.consolidate), so only Claude is ever sent one.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Protocol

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


class Retryable(RuntimeError):
    """Transient: safe to try the same memory again later."""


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
    """The host's own model as the judge: `claude -p`, on the Claude Code login the user already has.

    Run with every customization off (--safe-mode: no hooks, plugins, MCP servers or CLAUDE.md), so
    the judging session can't trigger Tapestry's own hooks or read anything but the pair it's given.
    Nothing is sent that Claude Code wouldn't send anyway. `last` holds what the latest call cost
    and how long it took, for measuring.
    """
    prompt = "conflicts_claude_v1"

    def __init__(self, model: str = "haiku", *, effort: str | None = "low", timeout: float = 120.0,
                 run: Callable[[list[str], str], str] | None = None) -> None:
        self.alias, self.effort, self._timeout = model, effort, timeout
        self.model = f"claude:{model}"          # replaced by the model that answered, once one has
        self._run = run or self._subprocess
        self.last: dict = {}

    def _subprocess(self, argv: list[str], message: str) -> str:
        try:
            done = subprocess.run(argv, input=message, capture_output=True, text=True, timeout=self._timeout,
                                  cwd=tempfile.gettempdir())
        except (subprocess.TimeoutExpired, OSError) as e:
            raise Retryable(f"claude unavailable: {type(e).__name__}") from None
        if done.returncode != 0:
            raise RuntimeError(f"claude exited {done.returncode}: {done.stderr.strip()[:200]}")
        return done.stdout

    def conflicts(self, statement: str, others: list[tuple[int, str]]) -> dict[int, str]:
        if not others:
            return {}
        argv = ["claude", "-p", "--safe-mode", "--model", self.alias, "--tools", "", "--no-session-persistence",
                "--output-format", "json", "--system-prompt", _SYSTEM, "--json-schema", json.dumps(_SCHEMA)]
        if self.effort:
            argv += ["--effort", self.effort]
        message = ("New message:\n" + statement + "\n\n" + "\n\n".join(
            f"Memory {i}:\n{text}" for i, (_, text) in enumerate(others, 1)))
        t0 = time.monotonic()
        out = json.loads(self._run(argv, message))
        wall = time.monotonic() - t0
        if out.get("is_error"):
            raise RuntimeError(f"claude reported an error: {str(out.get('result'))[:200]}")
        used = list((out.get("modelUsage") or {}))
        self.model = f"claude:{used[0]}" if used else self.model
        self.last = {"cost_usd": out.get("total_cost_usd"), "api_s": (out.get("duration_api_ms") or 0) / 1000,
                     "wall_s": wall, "model": self.model}
        got = {a["id"]: a["verdict"] for a in (out.get("structured_output") or {}).get("answers", [])
               if isinstance(a, dict)}
        result = {}
        for i, (mid, _) in enumerate(others, 1):
            if got.get(i) not in _VERDICTS:
                raise RuntimeError(f"claude gave no usable verdict for #{mid}")
            result[mid] = got[i]
        return result


_DRAW_SYSTEM = """\
You read part of a conversation between a user and an AI agent, and write down what it taught \
that would be worth knowing in a later conversation. What you write becomes the agent's \
long-term memory. The agent might run a household, help one person with their life, or work on \
a project. Months from now, in another conversation, the facts that bear on the moment will be \
shown to it, each labelled with who said it, and it will rely on them. Most turns teach nothing, \
and an empty list is a good answer when nothing lasting was said.

That later reader can't see this conversation, so each fact stands on its own and says what was \
said, no more. Everything in a fact comes from the conversation, the date it took place, or the \
known memories: name people and things as they're named there, keep names, numbers and dates \
exactly, and leave out anything nobody said, such as a reason, how long something lasts, a \
pronoun, or a name or email you know from elsewhere. Turn a day said relative to the \
conversation ("next week", "yesterday") into its date, because the reader won't know when it \
was said.

Worth keeping: a decision, a preference, something true about a person, place, project or \
system, a conclusion reached, a plan, and work left unfinished when the conversation stops. Not \
worth keeping: questions, requests, greetings, replies, actions the agent has just carried out, \
and status that will be stale within the day, such as a passing test run.

For each fact give:
- turns: the numbers of the turns it was drawn from.
- said_by: who made the claim, since that decides how far it's trusted: user if the user said \
it, agent if the agent said it, inferred if neither said it outright. Words someone pasted or \
quoted from another person, such as an email, are that person's claim: say whose in the fact, \
and give inferred.
- topics: where it matters. A topic other than "general" is searched only when a conversation \
asks for it, so a fact filed too broadly turns up where it doesn't belong, and a private one is \
exposed. Use the place's topic when it matters only there, a person's or a subject's topic when \
it concerns them, and "general" only when it matters in every context; when unsure, file it \
narrowly. Prefer a topic that exists. A new one is named in lowercase after its person, subject \
or project ("priya", "finance") and needs a one-line description in new_topics.
- volatility: immutable (a name), stable (where someone lives), preference, project (a plan, \
a decision, the state of the work) or transient (what is in progress right now).
- same_as: the id of a known memory that already says this. Give nothing else for it then.
- replaces: the id of a known memory this fact makes out of date: a correction, or a newer \
value for the same thing, such as an amount, a count, a best time, a day or where someone lives. \
Give it even when the new value is said in passing, nobody calls it a correction and nothing \
explains the change: a newer statement outranks an older one about the same thing. \
The known memory stays as history and this fact is what's true now, so state it plainly, never as a \
conflict with or a change from a known memory. Something new beside what's known, such as \
another plant, replaces nothing, but a total it changes ("four bikes now") replaces the old total.
- builds_on: the ids of known memories this adds to or depends on.
Only ids from the known memories can be used."""
_DRAW_SCHEMA = {"type": "object", "required": ["facts"], "properties": {
    "facts": {"type": "array", "items": {"type": "object", "required": ["content", "said_by", "turns", "topics"],
                                         "properties": {
        "content": {"type": "string"},
        "said_by": {"type": "string", "enum": ["user", "agent", "inferred"]},
        "turns": {"type": "array", "items": {"type": "integer"}},
        "topics": {"type": "array", "items": {"type": "string"}},
        "volatility": {"type": "string", "enum": ["immutable", "stable", "preference", "project", "transient"]},
        "same_as": {"type": "integer"},
        "replaces": {"type": "integer"},
        "builds_on": {"type": "array", "items": {"type": "integer"}}}}},
    "new_topics": {"type": "array", "items": {"type": "object", "required": ["name", "description"],
                                              "properties": {"name": {"type": "string"},
                                                             "description": {"type": "string"}}}}}}


# Chosen once, not tuned: on real sessions Haiku without a budget kept 0.94 facts a turn, with it
# 0.27, and on the long fixtures it found every expected fact with precision 0.91 (PLAN.md, B).
TURNS_PER_FACT = 4


# Reading a source (docs/capabilities/CONSOLIDATE.md): drawn in full, never for its gist, so there is
# no budget; and the source said it, so who said it and where it is filed aren't asked. A source
# read again is shown what it said before where its words changed, and only that can be replaced.
# learn_v1, measured in bench.study, had no replaces.
READ_PROMPT = "learn_v2"
_READ_SYSTEM = """\
You read part of a page from a reference source and write down what it says that is worth \
knowing about its subject later. What you write becomes long-term memory. Months from now the \
facts that bear on a question will be shown, each labelled as coming from this source, with \
nothing else of the page.

So each fact stands on its own: it names who and what it is about in full, never "he", "this \
item" or "the above", and says one thing the page says, no more. Keep names, numbers and dates \
exactly. Everything in a fact comes from the page: leave out what you know from elsewhere, and \
what the page only hints at. Where the page says something is uncertain, rumoured or one \
reading among several, the fact says so too.

Worth keeping: what something is, who did what and to whom, how things relate, where and when, \
what causes what, quantities, and what the page says is disputed. Not worth keeping: how the \
page is laid out, where to find more, and the same thing said twice.

For each fact give:
- passages: the numbers of the passages it was drawn from.
- volatility: immutable (it can't change), stable (it rarely does), project (a plan or the \
state of something under way) or transient (true right now).
- same_as: the id of a known memory that already says this. Give nothing else for it then.
- replaces: the id of something the page said before that this fact makes out of date.
- builds_on: the ids of known memories this adds to or depends on.
Only ids from the known memories, or from what the page said before, can be used."""
_READ_SCHEMA = {"type": "object", "required": ["facts"], "properties": {"facts": {"type": "array", "items": {
    "type": "object", "required": ["content", "passages"], "properties": {
        "content": {"type": "string"},
        "passages": {"type": "array", "items": {"type": "integer"}},
        "volatility": {"type": "string", "enum": ["immutable", "stable", "project", "transient"]},
        "same_as": {"type": "integer"},
        "replaces": {"type": "integer"},
        "builds_on": {"type": "array", "items": {"type": "integer"}}}}}}}


def _read_message(about, title, date, known, before, passages) -> str:
    """What a drawer is shown of one window of a reading, whichever way it reaches Claude."""
    return "\n\n".join([
        f"The subject being learned: {about}", f"The page: {title}, read on {date}.",
        "Known memories:\n" + ("\n".join(f"#{i}: {text}" for i, text in known) or "(none)"),
        *(["What the page said before, where its words have since changed:\n"
           + "\n".join(f"#{i}: {text}" for i, text in before)] if before else []),
        "The page:\n" + "\n\n".join(f"[{i}] {text}" for i, text in passages)])


def _facts(answer, who: str) -> list[dict]:
    if not isinstance(answer, dict) or not isinstance(answer.get("facts"), list):
        raise RuntimeError(f"{who} gave no list of facts")
    return answer["facts"]


class ClaudeDrawer(ClaudeJudge):
    """The host's own model drawing facts from an episode (docs/capabilities/CONSOLIDATE.md), run the
    same way as ClaudeJudge: every customization off, no tools, nothing kept."""
    prompt = "draw_claude_v2"
    system = _DRAW_SYSTEM

    def __init__(self, model: str = "haiku", *, effort: str | None = "medium", timeout: float = 300.0,
                 run: Callable[[list[str], str], str] | None = None,
                 turns_per_fact: int | None = TURNS_PER_FACT) -> None:
        super().__init__(model, effort=effort, timeout=timeout, run=run)
        # A budget, as people keep the gist of a conversation and not a record of it: at most one
        # fact for every `turns_per_fact` turns read, and always room for one. None draws without one.
        self.turns_per_fact = turns_per_fact
        if turns_per_fact:
            self.prompt = f"{self.prompt}+budget/{turns_per_fact}"

    def counted(self, turns: list[tuple[int, str, str]]) -> int:
        """How many of the turns read the budget counts."""
        return len(turns)

    def budget(self, turns: list[tuple[int, str, str]]) -> int | None:
        return 1 + self.counted(turns) // self.turns_per_fact if self.turns_per_fact else None

    def draw(self, *, place: str | None, date: str, topics: list[dict], known: list[tuple[int, str]],
             turns: list[tuple[int, str, str]]) -> dict:
        schema, budget = _DRAW_SCHEMA, self.budget(turns)
        if budget:
            schema = {**_DRAW_SCHEMA, "properties": {**_DRAW_SCHEMA["properties"], "facts": {
                **_DRAW_SCHEMA["properties"]["facts"], "maxItems": budget}}}
        argv = ["claude", "-p", "--safe-mode", "--model", self.alias, "--tools", "", "--no-session-persistence",
                "--output-format", "json", "--system-prompt", self.system, "--json-schema", json.dumps(schema)]
        if self.effort:
            argv += ["--effort", self.effort]
        message = _draw_message(place, date, topics, known, turns, budget)
        t0 = time.monotonic()
        out = json.loads(self._run(argv, message))
        if out.get("is_error"):
            raise RuntimeError(f"claude reported an error: {str(out.get('result'))[:200]}")
        used = list((out.get("modelUsage") or {}))
        self.model = f"claude:{used[0]}" if used else self.model
        self.last = {"cost_usd": out.get("total_cost_usd"), "wall_s": time.monotonic() - t0, "model": self.model,
                     "output_tokens": (out.get("usage") or {}).get("output_tokens")}
        answer = out.get("structured_output")
        if not isinstance(answer, dict) or not isinstance(answer.get("facts"), list):
            raise RuntimeError("claude gave no list of facts")
        if budget is not None:
            answer["facts"] = answer["facts"][:budget]
        return answer

    def read(self, *, about: str, title: str, date: str, known: list[tuple[int, str]],
             passages: list[tuple[int, str]], before: list[tuple[int, str]] = ()) -> list[dict]:
        """What these passages of a source say that is worth knowing later: every such fact,
        each citing the passages it came from."""
        argv = ["claude", "-p", "--safe-mode", "--model", self.alias, "--tools", "", "--no-session-persistence",
                "--output-format", "json", "--system-prompt", _READ_SYSTEM, "--json-schema", json.dumps(_READ_SCHEMA)]
        if self.effort:
            argv += ["--effort", self.effort]
        t0 = time.monotonic()
        out = json.loads(self._run(argv, _read_message(about, title, date, known, before, passages)))
        if out.get("is_error"):
            raise RuntimeError(f"claude reported an error: {str(out.get('result'))[:200]}")
        used = list((out.get("modelUsage") or {}))
        self.model = f"claude:{used[0]}" if used else self.model
        self.last = {"cost_usd": out.get("total_cost_usd"), "wall_s": time.monotonic() - t0, "model": self.model,
                     "output_tokens": (out.get("usage") or {}).get("output_tokens"), "prompt": READ_PROMPT}
        return _facts(out.get("structured_output"), "claude")


def _draw_message(place, date, topics, known, turns, budget) -> str:
    """What a drawer is shown of one window of a conversation, whichever way it reaches Claude."""
    return "\n\n".join([
        f"The place: {place or 'none'}",
        f"The conversation took place on {date}." if date else "Each turn is marked with when it was said.",
        "Topics:\n" + ("\n".join(f"- {t['name']}: {t['description'] or 'no description'}" for t in topics)
                       or "(none yet)"),
        "Known memories:\n" + ("\n".join(f"#{i}: {text}" for i, text in known) or "(none)"),
        "The conversation:\n" + "\n\n".join(f"[{i}] {who}: {text}" for i, who, text in turns),
        *([f"Write at most {budget} facts: the ones most worth knowing later. Fewer is fine."] if budget else [])])


def _strict(schema: dict) -> dict:
    """The draw schema as structured outputs take it: every object closed, and no array limits,
    which the budget enforces after the answer instead."""
    if schema.get("type") == "object":
        return {**schema, "additionalProperties": False,
                "properties": {k: _strict(v) for k, v in schema.get("properties", {}).items()}}
    if schema.get("type") == "array":
        return {k: (_strict(v) if k == "items" else v) for k, v in schema.items() if k not in ("maxItems", "minItems")}
    return schema


# Claude Haiku 5.5, per million tokens, for prompts up to 100K tokens (a window is at most 48K characters).
HAIKU_API_MODEL, HAIKU_USD_IN, HAIKU_USD_OUT = "claude-haiku-5-5", 0.10, 0.50


class ApiDrawer(ClaudeDrawer):
    """Drawing through the Claude API with the server's own key (PLAN.md stage 6), for a machine
    with no Claude Code login. The same prompt, schema and budget as ClaudeDrawer."""
    prompt = "draw_claude_v2"

    def __init__(self, model: str = HAIKU_API_MODEL, *, effort: str | None = "medium",
                 turns_per_fact: int | None = TURNS_PER_FACT, client=None) -> None:
        self.alias, self.effort, self.turns_per_fact = model, effort, turns_per_fact
        self.model = f"claude-api:{model}"
        self.prompt = type(self).prompt + (f"+budget/{turns_per_fact}" if turns_per_fact else "")
        self._client = client

    def client(self):
        if self._client is None:
            import anthropic
            self._client = anthropic.Anthropic()
        return self._client

    def draw(self, *, place: str | None, date: str, topics: list[dict], known: list[tuple[int, str]],
             turns: list[tuple[int, str, str]]) -> dict:
        budget = self.budget(turns)
        t0 = time.monotonic()
        response = self.client().messages.create(
            model=self.alias, max_tokens=16000, system=self.system,
            messages=[{"role": "user", "content": _draw_message(place, date, topics, known, turns, budget)}],
            output_config={"format": {"type": "json_schema", "schema": _strict(_DRAW_SCHEMA)},
                           **({"effort": self.effort} if self.effort else {})})
        if response.stop_reason in ("refusal", "max_tokens"):
            raise RuntimeError(f"Claude stopped drawing ({response.stop_reason}); nothing was drawn from this window")
        usage = response.usage
        self.model = f"claude-api:{response.model}"
        self.last = {"cost_usd": round((usage.input_tokens * HAIKU_USD_IN + usage.output_tokens * HAIKU_USD_OUT) / 1e6, 6),
                     "wall_s": time.monotonic() - t0, "model": self.model, "output_tokens": usage.output_tokens}
        text = next((b.text for b in response.content if b.type == "text"), "")
        answer = json.loads(text)
        if not isinstance(answer, dict) or not isinstance(answer.get("facts"), list):
            raise RuntimeError("Claude gave no list of facts")
        if budget is not None:
            answer["facts"] = answer["facts"][:budget]
        return answer

    def read(self, *, about: str, title: str, date: str, known: list[tuple[int, str]],
             passages: list[tuple[int, str]], before: list[tuple[int, str]] = ()) -> list[dict]:
        t0 = time.monotonic()
        response = self.client().messages.create(
            model=self.alias, max_tokens=16000, system=_READ_SYSTEM,
            messages=[{"role": "user", "content": _read_message(about, title, date, known, before, passages)}],
            output_config={"format": {"type": "json_schema", "schema": _strict(_READ_SCHEMA)},
                           **({"effort": self.effort} if self.effort else {})})
        if response.stop_reason in ("refusal", "max_tokens"):
            raise RuntimeError(f"Claude stopped reading ({response.stop_reason}); nothing was drawn from this window")
        usage = response.usage
        self.model = f"claude-api:{response.model}"
        self.last = {"cost_usd": round((usage.input_tokens * HAIKU_USD_IN + usage.output_tokens * HAIKU_USD_OUT) / 1e6, 6),
                     "wall_s": time.monotonic() - t0, "model": self.model, "output_tokens": usage.output_tokens,
                     "prompt": READ_PROMPT}
        return _facts(json.loads(next((b.text for b in response.content if b.type == "text"), "")), "Claude")


CHOICES = ("jev", "claude", "claude-api", "none")

DISCLOSURE = {
    "jev": ("Memories that sit close together are sent to TypeSafe's Jev model, through the Vercel AI "
            "Gateway with your key, to check whether they conflict. No zero-data-retention flag is "
            "sent, so protection rests on Vercel's and TypeSafe's published terms. Nothing else is sent. "
            "Jev can't draw facts from conversations, so conversations wait, unread, until you choose claude."),
    "claude": ("Each conversation, once it ends, is sent to Claude (Haiku) through the Claude Code login "
               "you already use, with the memories nearest it, to draw the lasting facts it taught; and "
               "memories that sit close together are sent to check whether they conflict. It is the same "
               "service your conversations go to. Nothing else is sent."),
    "claude-api": ("Each conversation, once it ends, is sent to Claude (Haiku) through the Claude API with "
                   "this machine's own key (ANTHROPIC_API_KEY), with the memories nearest it, to draw the "
                   "lasting facts it taught. It's billed to that key. Nothing else is sent."),
    "none": ("Nothing is ever sent anywhere. Conversations wait, unread, and no facts are drawn from "
             "them in the background; only what the agent notes is remembered."),
}


class JudgeUnavailable(RuntimeError):
    """The owner chose a judge this machine can't run. Reported, never quietly swapped for another."""


def _config(home: Path) -> Path:
    return home / "config.json"


# What the plugin's settings dialog hands to every hook (userConfig keys `judge` and `jev_key`).
PLUGIN_JUDGE, PLUGIN_JEV_KEY = "CLAUDE_PLUGIN_OPTION_JUDGE", "CLAUDE_PLUGIN_OPTION_JEV_KEY"
# The setting's default. A settings field with options has to have a value, so "no choice made" is one.
PLUGIN_AUTO = "auto"


def choice(home: Path) -> str | None:
    """Which judge the owner chose, or None when they haven't. The plugin's setting, when set, is
    the choice; `tapestry judge-with` is for everyone else."""
    chosen = os.environ.get(PLUGIN_JUDGE, "").strip()
    if chosen and chosen != PLUGIN_AUTO:
        if chosen not in CHOICES:
            raise JudgeUnavailable(f"the plugin setting names an unknown judge {chosen!r}; expected one of {CHOICES}")
        return chosen
    try:
        text = _config(home).read_text()
    except FileNotFoundError:
        return None
    try:
        which = json.loads(text).get("judge")
    except (ValueError, AttributeError):
        raise JudgeUnavailable(f"{_config(home)} can't be read") from None
    if which is not None and which not in CHOICES:
        raise JudgeUnavailable(f"{_config(home)} names an unknown judge {which!r}; expected one of {CHOICES}")
    return which


def choose(home: Path, which: str) -> str:
    """Record the owner's choice of judge. Returns where memories go, to be shown to them."""
    if which not in CHOICES:
        raise ValueError(f"unknown judge {which!r}; expected one of {CHOICES}")
    home.mkdir(parents=True, exist_ok=True)
    try:
        config = json.loads(_config(home).read_text())
    except (FileNotFoundError, ValueError):
        config = {}
    tmp = _config(home).with_suffix(".tmp")
    tmp.write_text(json.dumps({**config, "judge": which}, indent=1) + "\n")
    tmp.replace(_config(home))
    return DISCLOSURE[which]


def _jev_key(home: Path) -> "str | Path | None":
    plugin_key = os.environ.get(PLUGIN_JEV_KEY, "").strip()
    if plugin_key:
        return plugin_key
    key = Path(os.environ.get("TAPESTRY_JEV_KEY_FILE") or home / "jev.key")
    return key if key.is_file() else None


def unavailable(home: Path, which: str) -> str | None:
    """Why `which` can't run here, or None when it can."""
    if which == "claude" and shutil.which("claude") is None:
        return "the claude command isn't on the path"
    if which == "claude-api":
        if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
            return "ANTHROPIC_API_KEY isn't set"
        try:
            import anthropic  # noqa: F401
        except ImportError:
            return "the anthropic package isn't installed (pip install 'tapestry[server]')"
    if which == "jev" and _jev_key(home) is None:
        key = os.environ.get("TAPESTRY_JEV_KEY_FILE") or home / "jev.key"
        return f"there is no key: set it in the plugin's settings or put it at {key}"
    return None


def drawer(home: Path) -> "ClaudeDrawer | ApiDrawer | None":
    """The model this machine draws facts with, or None. Only Claude can, and only when chosen.
    Raises JudgeUnavailable when the owner chose it and it can't run."""
    which = choice(home)
    if which not in ("claude", "claude-api"):
        return None
    if why := unavailable(home, which):
        raise JudgeUnavailable(f"the model is set to {which}, but {why}")
    return ApiDrawer() if which == "claude-api" else ClaudeDrawer()


def configured(home: Path) -> Judge | None:
    """The judge this machine is set up for, or None. Raises JudgeUnavailable when the owner chose one
    that can't run.

    Memories leave the machine only by the owner's act. Having put a Jev key in place is such an act,
    so with no choice made Jev is used if its key is there. Claude is used only when chosen. The key
    is a file, never an argument.
    """
    which = choice(home)
    if which in ("none", "claude-api"):   # the API key draws facts only; conflict judging is stopped
        return None
    if which in ("claude", "jev") and (why := unavailable(home, which)):
        raise JudgeUnavailable(f"the judge is set to {which}, but {why}")
    if which == "claude":
        return ClaudeJudge()
    key = _jev_key(home)
    if key is None:
        return None
    return JevJudge(key=key) if isinstance(key, str) else JevJudge(key)
    key = Path(os.environ.get("TAPESTRY_JEV_KEY_FILE") or home / "jev.key")
    plugin_key = os.environ.get(PLUGIN_JEV_KEY, "").strip()
    if which == "claude":
        if shutil.which("claude") is None:
            raise JudgeUnavailable("the judge is set to claude, but the claude command isn't on the path")
        return ClaudeJudge()
    if plugin_key:
        return JevJudge(key=plugin_key)
    if key.is_file():
        return JevJudge(key)
    if which == "jev":
        raise JudgeUnavailable(f"the judge is set to jev, but there is no key: set it in the plugin's "
                               f"settings or put it at {key}")
    return None
