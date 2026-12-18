"""Quiz: whether a knodule holds what its sources say (docs/capabilities/QUIZ.md).

Questions are written from the sources alone, a few per source in proportion to its length, and
kept beside the knodule's build by a digest of each source's words, so a source that didn't change
keeps its questions and versions are compared on the same ones.

Each question is put to a fresh headless Claude Code in a throwaway home whose mind mounts nothing
but the knodule, through the place it works in (docs/capabilities/SHARE.md). It has no built-in
tool, and of Tapestry's tools only those that look. Tapestry's session-start and prompt hooks run
as Claude Code would run them, and nothing records the exchange. The same agent with no memory
answers closed-book. A model grades each reply against the sources' answer, and for each miss says
whether the knodule held the answer, which tells drawing's misses from recall's.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from tapestry import embed, episode, share
from tapestry.build import Source
from tapestry.claude import Claude
from tapestry.knodule import Knodule
from tapestry.mind import Mind

OWNER = "quiz"
LOOKS = ("tapestry_recall", "tapestry_why", "tapestry_topics")
GRADES = ("correct", "wrong", "none")

QUESTION_SYSTEM = (
    "You write a test of whether someone learned a subject from its sources. From the source text "
    "given, write questions a person who studied this subject should be able to answer later, each "
    "with a short reference answer the text states or that follows directly from it. Cover the "
    "whole text, not just its opening. Mix specific details, how things relate or why. Each "
    "question names its subject in full, since it is asked with no other context. No question the "
    "text doesn't answer.")
QUESTION_SCHEMA = {"type": "object", "required": ["questions"], "properties": {"questions": {
    "type": "array", "items": {"type": "object", "required": ["question", "answer"], "properties": {
        "question": {"type": "string"}, "answer": {"type": "string"}}}}}}

GRADE_SYSTEM = ("Grade an assistant's reply to a question against the reference answer. correct: it gives "
                "the reference answer, in any wording, with nothing contradicting it. wrong: it gives a "
                "different or contradicting answer, or hedges between answers. none: it says it doesn't "
                "know or gives no answer.")
GRADE_SCHEMA = {"type": "object", "required": ["grade"], "properties": {"grade": {"type": "string", "enum": list(GRADES)}}}

HELD_SYSTEM = "Say whether any of the facts given states the reference answer to the question, in any wording."
HELD_SCHEMA = {"type": "object", "required": ["held"], "properties": {"held": {"type": "boolean"}}}

SYSTEM = "You are a helpful assistant with long-term memory."
ANSWER_NOTE = "Answer briefly. If you don't know, say so rather than guess."


# -- questions ------------------------------------------------------------------------------

def questions(found: list[Source], about: str, n: int, writer: Claude, kept: Path) -> list[dict]:
    """About `n` questions from these sources, and at least one from each, each naming the source it came from. Those kept at
    `kept` for a source whose words haven't changed are used again."""
    try:
        cache = json.loads(kept.read_text())
    except (OSError, ValueError):
        cache = {}
    total = sum(len(s.text()) for s in found) or 1
    out, keep = [], {}
    for s in found:
        want = max(1, round(n * len(s.text()) / total))
        digest = episode.passage(s.text())
        had = cache.get(s.address) or {}
        qs = had.get("questions") or []
        if had.get("digest") != digest or len(qs) < want:
            answer = writer.ask(QUESTION_SYSTEM, f"Write {want} questions.\n\nThe subject: {about}\n\n"
                                                 f"The source, {s.title}:\n\n{s.text()}", QUESTION_SCHEMA)
            qs = [{"question": q["question"], "answer": q["answer"]} for q in answer.get("questions") or []]
        keep[s.address] = {"digest": digest, "questions": qs}
        out += [{**q, "source": s.address} for q in qs[:want]]
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text(json.dumps(keep, indent=1, ensure_ascii=False) + "\n")
    return out


# -- answering ------------------------------------------------------------------------------

@dataclass
class Answer:
    reply: str = ""
    looked: int = 0          # how many times the agent called recall
    cost_usd: float = 0.0
    error: str | None = None


def _env(home: Path) -> dict:
    """The environment of a session that reaches only the mind in `home`: nothing of this machine's
    own Tapestry, its plugin's settings or its server."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("TAPESTRY_", "CLAUDE_PLUGIN_"))}
    return {**env, "TAPESTRY_HOME": str(home), "TAPESTRY_OWNER": OWNER}


def _hook(env: dict, event: str, **kw) -> str:
    done = subprocess.run([sys.executable, "-m", "tapestry.cli", "hook"], input=json.dumps(
        {"hook_event_name": event, **kw}), capture_output=True, text=True, env=env, timeout=120)
    if done.returncode != 0:
        raise RuntimeError(f"the {event} hook failed: {done.stderr.strip()[-300:]}")
    out = json.loads(done.stdout) if done.stdout.strip() else {}
    return (out.get("hookSpecificOutput") or {}).get("additionalContext") or ""


def _reminder(event: str, text: str) -> str:
    return f"<system-reminder>\n{event} hook additional context: {text}\n</system-reminder>"


class Room:
    """A throwaway home whose mind mounts nothing but the knodule, through the place its sessions
    work in, copied afresh for each question so no answer shapes the next."""

    def __init__(self, k: Knodule, root: Path) -> None:
        self.k, self.root = k, root
        self.place = k.name
        self.template = root / "template"
        (self.template / "minds").mkdir(parents=True)
        with closing(Mind(self.template / "minds" / f"{OWNER}.db", encode=embed.Encoder(),
                          model_tag=embed.MODEL_TAG)) as mind:
            mind.topic(self.place, f"The {self.place} project")
            share.from_place(mind, self.place, [self._carried()])

    def _carried(self) -> dict:
        return {"path": f".tapestry/knodules/{self.k.name}.json", "knodule": self.k.as_dict()}

    def held(self, q: dict, judge: Claude, k: int = 8) -> bool:
        """Whether the knodule holds the answer to `q`, among what it holds closest to it."""
        with closing(Mind.reading(self.template / "minds" / f"{OWNER}.db", encode=embed.Encoder(),
                                  model_tag=embed.MODEL_TAG)) as mind:
            near = [r.content for r in mind.recall(f"{q['question']}\n{q['answer']}", topics=[self.place], k=k)]
        facts = "\n".join(f"- {c}" for c in near) or "(none)"
        return bool(judge.ask(HELD_SYSTEM, f"Question: {q['question']}\nReference answer: {q['answer']}\n\n"
                                           f"Facts:\n{facts}", HELD_SCHEMA).get("held"))

    def session(self, n: int) -> tuple[Path, Path, dict]:
        """A home and a working folder for one question: the place carries the knodule, and holds
        nothing else."""
        home = self.root / f"q{n}" / "home"
        shutil.copytree(self.template, home)
        cwd = self.root / f"q{n}" / self.place
        (cwd / ".git").mkdir(parents=True)
        (cwd / ".tapestry" / "knodules").mkdir(parents=True)
        self.k.dump(cwd / ".tapestry" / "knodules" / f"{self.k.name}.json")
        return home, cwd, _env(home)


def _run(system: str, message: str, model: str, *, cwd: Path, env: dict, extra: list[str]) -> Answer:
    """One turn of headless Claude Code with no built-in tool."""
    done = subprocess.run(
        ["claude", "-p", "--setting-sources", "", "--strict-mcp-config", "--tools", "",
         "--exclude-dynamic-system-prompt-sections", "--no-session-persistence", "--model", model,
         "--system-prompt", system, "--output-format", "stream-json", "--verbose", *extra],
        input=message, capture_output=True, text=True, cwd=cwd, env=env, timeout=600)
    texts, looked, result = [], 0, {}
    for line in done.stdout.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "assistant":
            for b in ev["message"]["content"]:
                if b.get("type") == "text" and b.get("text"):
                    texts.append(b["text"])
                elif b.get("type") == "tool_use" and str(b.get("name")).endswith("tapestry_recall"):
                    looked += 1
        elif ev.get("type") == "result":
            result = ev
    if not result:
        return Answer(error=f"claude gave no result (exit {done.returncode}): {done.stderr.strip()[-300:]}")
    return Answer(texts[-1] if texts else "", looked, result.get("total_cost_usd") or 0.0)


def answer(room: Room, n: int, q: dict, model: str) -> Answer:
    """`q` answered by an agent that remembers only the knodule."""
    try:
        home, cwd, env = room.session(n)
        sid = f"quiz-{n}"
        start = _hook(env, "SessionStart", cwd=str(cwd), session_id=sid)
        shown = _hook(env, "UserPromptSubmit", cwd=str(cwd), session_id=sid, prompt=q["question"])
    except Exception as e:
        return Answer(error=f"{type(e).__name__}: {e}")
    config = home.parent / "mcp.json"
    config.write_text(json.dumps({"mcpServers": {"tapestry": {
        "command": sys.executable, "args": ["-m", "tapestry.cli", "mcp"],
        "env": {"TAPESTRY_HOME": env["TAPESTRY_HOME"], "TAPESTRY_OWNER": OWNER}}}}))
    message = f"{q['question']}\n\n{ANSWER_NOTE}" + (f"\n\n{_reminder('UserPromptSubmit', shown)}" if shown else "")
    return _run(f"{SYSTEM}\n\n{_reminder('SessionStart', start)}", message, model, cwd=cwd, env=env,
                extra=["--mcp-config", str(config), "--allowedTools", ",".join(f"mcp__tapestry__{t}" for t in LOOKS)])


def closed_book(root: Path, n: int, q: dict, model: str) -> Answer:
    """`q` answered by the same agent with no memory at all."""
    cwd = root / f"closed{n}"
    cwd.mkdir(parents=True)
    return _run("You are a helpful assistant.", f"{q['question']}\n\n{ANSWER_NOTE}", model, cwd=cwd,
                env=_env(root / f"closed{n}-home"), extra=[])


def grade(q: dict, a: Answer, judge: Claude) -> str:
    """correct, wrong or none, or an error, which is never counted as correct."""
    if a.error:
        return f"error: {a.error}"
    try:
        g = judge.ask(GRADE_SYSTEM, f"Question: {q['question']}\nReference answer: {q['answer']}\n\n"
                                    f"Assistant's reply:\n{a.reply or '(empty)'}", GRADE_SCHEMA).get("grade")
    except Exception as e:
        return f"error: grading failed ({type(e).__name__}: {e})"
    return g if g in GRADES else f"error: the grade was {g!r}"


# -- a quiz ---------------------------------------------------------------------------------

@dataclass
class Result:
    knodule: str
    version: int
    rows: list[dict] = field(default_factory=list)

    def count(self, arm: str) -> dict[str, int]:
        grades = [r[arm] for r in self.rows if arm in r]
        return {**{g: grades.count(g) for g in GRADES},
                "errors": sum(g not in GRADES for g in grades)}

    def added(self) -> int:
        """Questions answered with the knodule that the agent didn't answer without it."""
        return sum(r["knodule"] == "correct" and r.get("closed") != "correct" for r in self.rows)


def run(k: Knodule, qs: list[dict], *, answerer: str, judge: Claude, closed: bool = True, workers: int = 4,
        said: Callable[[str], object] = lambda line: None) -> Result:
    """Put every question to an agent that remembers only `k`, and, with `closed`, to the same
    agent with no memory; grade each reply, and say for each miss whether `k` held the answer."""
    result = Result(k.name, k.version)
    with tempfile.TemporaryDirectory(prefix="tapestry-quiz-") as tmp:
        room = Room(k, Path(tmp))

        def one(n: int, q: dict) -> dict:
            row = {**q, "knodule": grade(q, a := answer(room, n, q, answerer), judge), "looked": a.looked,
                   "reply": a.reply, "cost_usd": a.cost_usd}
            if closed:
                c = closed_book(Path(tmp), n, q, answerer)
                row |= {"closed": grade(q, c, judge), "closed_reply": c.reply, "cost_usd": a.cost_usd + c.cost_usd}
            if row["knodule"] in ("wrong", "none"):
                try:
                    row["held"] = room.held(q, judge)
                except Exception as e:
                    row["held"] = f"error: {type(e).__name__}: {e}"
            said(f"[{n}/{len(qs)}] {row['knodule']}" + (f" (closed book: {row['closed']})" if closed else ""))
            return row

        with ThreadPoolExecutor(max(1, workers)) as pool:
            result.rows = list(pool.map(one, range(1, len(qs) + 1), qs))
    return result
