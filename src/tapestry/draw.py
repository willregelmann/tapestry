"""Drawing facts: what Claude is asked when it reads a conversation or a source, and which way this
machine's owner chose to reach it (docs/capabilities/CONSOLIDATE.md, docs/interfaces/JOBS.md).

The model only proposes. What becomes of what it says is fixed in tapestry.consolidate.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import shutil
from pathlib import Path

from tapestry import said
from tapestry.claude import Claude, ClaudeApi, ClaudeCode

DRAW_SYSTEM = """\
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
_SAID_BY = ("user", "agent", "inferred")
_DRAW_SCHEMA = {"type": "object", "required": ["facts"], "properties": {
    "facts": {"type": "array", "items": {"type": "object", "required": ["content", "said_by", "turns", "topics"],
                                         "properties": {
        "content": {"type": "string"},
        "said_by": {"type": "string", "enum": list(_SAID_BY)},
        "turns": {"type": "array", "items": {"type": "integer"}},
        "topics": {"type": "array", "items": {"type": "string"}},
        "volatility": {"type": "string", "enum": ["immutable", "stable", "preference", "project", "transient"]},
        "same_as": {"type": "integer"},
        "replaces": {"type": "integer"},
        "builds_on": {"type": "array", "items": {"type": "integer"}}}}},
    "new_topics": {"type": "array", "items": {"type": "object", "required": ["name", "description"],
                                              "properties": {"name": {"type": "string"},
                                                             "description": {"type": "string"}}}}}}


# A name doesn't say whether someone is he or she, and a drawer told so writes one anyway: told in
# three different ways, Haiku still did (PLAN.md). Asked to take it out of a fact, it does.
_GENDERED = (re.compile(r"\b(?:he|him|his|himself)\b", re.I), re.compile(r"\b(?:she|her|hers|herself)\b", re.I))
_REWORDINGS = 3   # at most: nearly every fact takes one
_REWORD_SYSTEM = """\
You are given numbered facts. Nobody said whether the people in them are he or she. Give each \
fact again under its number without he, him, his, himself, she, her, hers or herself: write the \
person's name again, or they, them and their. Change nothing else."""
_REWORD_SCHEMA = {"type": "object", "required": ["facts"], "properties": {"facts": {"type": "array", "items": {
    "type": "object", "required": ["number", "content"],
    "properties": {"number": {"type": "integer"}, "content": {"type": "string"}}}}}}


# Chosen once, not tuned: on real sessions Haiku without a budget kept 0.94 facts a turn, with it
# 0.27, and on the long fixtures it found every expected fact with precision 0.91 (PLAN.md, B).
TURNS_PER_FACT = 4


# Reading a source (docs/capabilities/CONSOLIDATE.md): drawn in full, never for its gist, so there is
# no budget; and the source said it, so who said it and where it is filed aren't asked. A source
# read again is shown what it said before where its words changed, and only that can be replaced.
# learn_v1, measured in bench.study, had no replaces.
READ_PROMPT = "learn_v2"
READ_SYSTEM = """\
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
# One fact drawn from a reading, whoever draws it: the tapestry_draw tool asks a subagent for the same.
READ_FACT = {"type": "object", "required": ["content", "passages"], "properties": {
    "content": {"type": "string"},
    "passages": {"type": "array", "items": {"type": "integer"}},
    "volatility": {"type": "string", "enum": ["immutable", "stable", "project", "transient"]},
    "same_as": {"type": "integer"},
    "replaces": {"type": "integer"},
    "builds_on": {"type": "array", "items": {"type": "integer"}}}}
_READ_SCHEMA = {"type": "object", "required": ["facts"], "properties": {"facts": {"type": "array", "items": READ_FACT}}}


def _read_message(about, title, date, known, before, passages) -> str:
    """What a drawer is shown of one window of a reading."""
    return "\n\n".join([
        f"The subject being learned: {about}", f"The page: {title}, read on {date}.",
        "Known memories:\n" + ("\n".join(f"#{i}: {text}" for i, text in known) or "(none)"),
        *(["What the page said before, where its words have since changed:\n"
           + "\n".join(f"#{i}: {text}" for i, text in before)] if before else []),
        "The page:\n" + "\n\n".join(f"[{i}] {text}" for i, text in passages)])


# What a subagent drawing a reading in its session is given (docs/capabilities/CONSOLIDATE.md): the same
# instructions and the same window a drawer in the background job is shown, so the two can't drift.
READ_ANSWER = ("Answer by calling tapestry_draw again with the reading, the claim and the window it gave, "
               "and facts: a list of {content, passages, volatility?, same_as?, replaces?, builds_on?}, as "
               "the instructions say. An empty list is a good answer when the passages say nothing worth "
               "keeping.")


def read_window(about, title, date, known, before, passages) -> dict:
    """One window of a reading, as a subagent drawing it in its session is shown it."""
    return {"instructions": READ_SYSTEM, "text": _read_message(about, title, date, known, before, passages),
            "answer": READ_ANSWER}


def _called(turns: list[tuple[int, str, str]]) -> dict[str, str]:
    """Whoever a fact from these turns can be attributed to, by what a drawer calls them: {name: source}.
    No two share a name, whatever the case, so nobody is taken for the user by being named "User"."""
    called = {name: name for name in _SAID_BY}
    for who in dict.fromkeys(who for _, who, _ in turns if who not in _SAID_BY):
        name = said.name(who) or who
        taken = {c.casefold() for c in called}
        numbered = (f"{name} ({n})" for n in itertools.count(2))
        called[next(c for c in itertools.chain([name], numbered) if c.casefold() not in taken)] = who
    return called


def _draw_message(place, date, topics, known, turns, budget, others=()) -> str:
    """What a drawer is shown of one window of a conversation. `others` are the speakers in it
    besides the user and the agent."""
    return "\n\n".join([
        f"The place: {place or 'none'}",
        f"The conversation took place on {date}." if date else "Each turn is marked with when it was said.",
        "Topics:\n" + ("\n".join(f"- {t['name']}: {t['description'] or 'no description'}" for t in topics)
                       or "(none yet)"),
        "Known memories:\n" + ("\n".join(f"#{i}: {text}" for i, text in known) or "(none)"),
        *([f"Others speak in it besides the user and the agent: {', '.join(others)}. What one of them says is "
           "their claim, so said_by is their name, exactly as it is here."] if others else []),
        "The conversation:\n" + "\n\n".join(f"[{i}] {who}: {text}" for i, who, text in turns),
        *([f"Write at most {budget} facts: the ones most worth knowing later. Fewer is fine."] if budget else [])])


class Drawer:
    """Claude, reached either way, drawing facts."""
    prompt = "draw_claude_v2"
    system = DRAW_SYSTEM

    def __init__(self, claude: Claude, *, turns_per_fact: int | None = TURNS_PER_FACT) -> None:
        self.claude = claude
        self._took: list[dict] = []
        # A budget, as people keep the gist of a conversation and not a record of it: at most one
        # fact for every `turns_per_fact` turns read, and always room for one. None draws without one.
        self.turns_per_fact = turns_per_fact
        if turns_per_fact:
            self.prompt = f"{self.prompt}+budget/{turns_per_fact}"

    @property
    def model(self) -> str:
        return self.claude.model

    @property
    def last(self) -> dict:
        """What the latest drawing or reading took, over everything it asked."""
        return {k: sum(t.get(k) or 0 for t in self._took) if isinstance(v, (int, float)) else v
                for t in self._took for k, v in t.items()}

    def _ask(self, system: str, message: str, schema: dict) -> dict:
        answer = self.claude.ask(system, message, schema)
        self._took.append(self.claude.last)
        return answer

    def counted(self, turns: list[tuple[int, str, str]]) -> int:
        """How many of the turns read the budget counts."""
        return len(turns)

    def budget(self, turns: list[tuple[int, str, str]]) -> int | None:
        return 1 + self.counted(turns) // self.turns_per_fact if self.turns_per_fact else None

    def draw(self, *, place: str | None, date: str, topics: list[dict], known: list[tuple[int, str]],
             turns: list[tuple[int, str, str]]) -> dict:
        budget, called = self.budget(turns), _called(turns)
        names = {source: name for name, source in called.items()}
        self._took = []
        answer = self._ask(
            self.system,
            _draw_message(place, date, topics, known, [(i, names[who], text) for i, who, text in turns], budget,
                          [name for name in called if name not in _SAID_BY]),
            _at_most(_spoken_by(_DRAW_SCHEMA, list(called)), budget))
        facts = [{**f, "said_by": called.get(f.get("said_by"))} for f in _facts(answer)[:budget]]
        return {**answer, "facts": self._without_guessed_pronouns(facts, {i: text for i, _, text in turns})}

    def _without_guessed_pronouns(self, facts: list[dict], turns: dict[int, str]) -> list[dict]:
        """The facts with no he or she that none of the turns a fact came from has. One that still has
        one when the asking stops is kept as it is: losing the fact would be worse."""
        def guessed(fact: dict) -> bool:
            said_there = " ".join(turns.get(i, "") for i in fact.get("turns") or [])
            return any(p.search(str(fact.get("content") or "")) and not p.search(said_there) for p in _GENDERED)
        for _ in range(_REWORDINGS):
            asked = {n: f["content"] for n, f in enumerate(facts, 1) if guessed(f)}
            if not asked:
                break
            again = {f["number"]: f["content"] for f in _facts(self._ask(
                _REWORD_SYSTEM, "\n".join(f"{n}. {content}" for n, content in asked.items()), _REWORD_SCHEMA))}
            facts = [{**f, "content": again[n]} if n in asked and again.get(n) else f for n, f in enumerate(facts, 1)]
        return facts

    def read(self, *, about: str, title: str, date: str, known: list[tuple[int, str]],
             passages: list[tuple[int, str]], before: list[tuple[int, str]] = ()) -> list[dict]:
        """What these passages of a source say that is worth knowing later: every such fact,
        each citing the passages it came from."""
        self._took = []
        return _facts(self._ask(READ_SYSTEM, _read_message(about, title, date, known, before, passages),
                                      _READ_SCHEMA))


def _spoken_by(schema: dict, names: list[str]) -> dict:
    """The schema with these as whom a fact can be attributed to."""
    fact = schema["properties"]["facts"]["items"]
    by = {**fact["properties"]["said_by"], "enum": names}
    facts = {**schema["properties"]["facts"], "items": {**fact, "properties": {**fact["properties"], "said_by": by}}}
    return {**schema, "properties": {**schema["properties"], "facts": facts}}


def _at_most(schema: dict, budget: int | None) -> dict:
    if budget is None:
        return schema
    facts = {**schema["properties"]["facts"], "maxItems": budget}
    return {**schema, "properties": {**schema["properties"], "facts": facts}}


def _facts(answer: dict) -> list[dict]:
    if not isinstance(answer.get("facts"), list):
        raise RuntimeError("Claude gave no list of facts")
    return answer["facts"]


# -- which way the owner chose --------------------------------------------------------------

CHOICES = ("claude", "claude-api", "none")

DISCLOSURE = {
    "claude": ("Each conversation, once it goes quiet or ends, is sent to Claude (Haiku) through the Claude Code login "
               "you already use, with the memories nearest it, to draw the lasting facts it taught. It is the same "
               "service your conversations go to. Nothing else is sent."),
    "claude-api": ("Each conversation, once it goes quiet or ends, is sent to Claude (Haiku) through the Claude API with "
                   "this machine's own key (ANTHROPIC_API_KEY), with the memories nearest it, to draw the "
                   "lasting facts it taught. It's billed to that key. Nothing else is sent."),
    "none": ("Nothing is ever sent anywhere. Conversations wait, unread, and no facts are drawn from "
             "them in the background; only what the agent notes is remembered."),
}


class Unavailable(RuntimeError):
    """The owner chose a model this machine can't run. Reported, never quietly swapped for another."""


def _config(home: Path) -> Path:
    return home / "config.json"


def choice(home: Path) -> str | None:
    """What the owner chose for the minds on this machine, or None when they haven't."""
    try:
        text = _config(home).read_text()
    except FileNotFoundError:
        return None
    try:
        return json.loads(text).get("judge")
    except (ValueError, AttributeError):
        raise Unavailable(f"{_config(home)} can't be read") from None


def choose(home: Path, which: str) -> str:
    """Record the owner's choice. Returns where conversations go, to be shown to them."""
    if which not in CHOICES:
        raise ValueError(f"unknown model {which!r}; expected one of {CHOICES}")
    home.mkdir(parents=True, exist_ok=True)
    try:
        config = json.loads(_config(home).read_text())
    except (FileNotFoundError, ValueError):
        config = {}
    tmp = _config(home).with_suffix(".tmp")
    tmp.write_text(json.dumps({**config, "judge": which}, indent=1) + "\n")
    tmp.replace(_config(home))
    return DISCLOSURE[which]


def unavailable(which: str) -> str | None:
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
    return None


def drawer(which: str | None) -> Drawer | None:
    """What draws facts when the owner chose `which`, or None when that was none, or nothing.
    Raises Unavailable when it can't run here."""
    if which in (None, "none"):
        return None
    if which not in CHOICES:
        raise Unavailable(f"the model to draw with is set to an unknown one, {which!r}; expected one of {CHOICES}")
    if why := unavailable(which):
        raise Unavailable(f"the model is set to {which}, but {why}")
    return Drawer(ClaudeApi() if which == "claude-api" else ClaudeCode())
