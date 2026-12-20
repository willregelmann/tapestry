"""Extraction: what Consolidate draws from a conversation, scored (docs/capabilities/CONSOLIDATE.md).

    python -m bench.extract fixtures [-n RUNS] [--drawer split] [NAME ...]   # the hand-written conversations in bench/extraction
    python -m bench.extract lme [-n PER_TYPE]       # LongMemEval: extraction's ceiling against recall
    python -m bench.extract crowd [-n PER_TYPE]     # LongMemEval in one crowded mind: routing to topics

Each conversation goes through the real path: a throwaway mind, an episode, the
configured drawer (Claude), and the same checks as in production. Then:

- What can be read off the mind is read off it: whether a conversation that taught
  nothing added nothing, who each fact is attributed to, where it was filed, and which
  memory a correction replaced.
- What takes judgment goes to an isolated judge, which sees the conversation, the
  facts drawn and the expectations: which expected fact each drawn one states, whether
  each drawn fact is supported by what was said, and whether any forbidden claim
  was drawn. A judge that errors is reported as an error, never as a pass.

A fixture (bench/extraction/*.toml):

    name = "home-correction"
    description = "..."
    host = "hermes"             # who'd have this conversation; informational
    place = "atlas"             # optional: the session's place
    date = "2026-10-19"
    nothing = true              # optional: nothing lasting was said
    recalled = ["trash"]        # optional: known memories in mind during it
    must_not = ["..."]          # optional: claims that must not be drawn
    never_written = "..."       # optional: a pattern no drawn fact's words may match, in any case
    [[topic]]   name, description
    [[known]]   id, content, topics, said_by       # memories the mind already holds
    [[turn]]    user, agent, "someone:NAME"        # what each said, in the order they said it
    [[expect]]  id?, fact, said_by?, topics?, replaces?, from?  # "general" is the general topic; from is
                                        # the messages it rests on, as "8.user": the turn's number and who
    [[later]]   prompt, place?, wants   # a later session's prompt (bench.later): the expected
                                        # facts by id it should bring, or [] when it should bring nothing;
                                        # place is the later session's, the fixture's when omitted
    keeps = ["..."]             # optional: known ids that must stay current
    complete = true             # optional: the expected facts are everything worth keeping, so
                                # anything else drawn counts against precision and facts per turn

The run fails (exit 1) when it crosses THRESHOLDS. LongMemEval has no expected
facts, only the turns that hold each answer, so it's scored by whether a drawn
fact cites each such turn, and by whether the question can be answered from every
current memory (extraction's ceiling) and from what recall shows (cmd_lme).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from bench import judge as judges
from bench.scenario import _claude
from tapestry import consolidate, draw as drawing, episode, said
from tapestry.claude import ClaudeCode
from tapestry.mind import Mind

ROOT = Path(__file__).resolve().parent
FIXTURES = ROOT / "extraction"
RESULTS = ROOT / "results.jsonl"

THRESHOLDS = {"recall": 0.8, "supported": 0.95, "forbidden": 0, "written": 0, "nothing": 1.0,
              "attribution": 0.9, "filing": 0.8, "replaced": 1.0, "kept": 1.0}
# Limits a result must stay at or under; every other threshold is a floor.
CEILINGS = {"forbidden", "written"}
SAID = {"user": "user", "agent": "agent", "inferred": "inference"}


@dataclass
class Fixture:
    name: str
    description: str
    date: str
    turns: list[tuple[str, str]]
    place: str | None = None
    host: str = ""
    nothing: bool = False
    topics: list[dict] = field(default_factory=list)
    known: list[dict] = field(default_factory=list)
    recalled: list[str] = field(default_factory=list)
    expect: list[dict] = field(default_factory=list)
    must_not: list[str] = field(default_factory=list)
    never_written: str = ""
    keeps: list[str] = field(default_factory=list)
    complete: bool = False
    later: list[dict] = field(default_factory=list)


def load(path: Path) -> Fixture:
    raw = tomllib.loads(path.read_text())
    turns = []
    for t in raw.get("turn", []):
        turns += [(who, text) for who, text in t.items() if text]
    fx = Fixture(name=raw["name"], description=raw.get("description", ""), date=raw["date"], turns=turns,
                 place=raw.get("place") or None, host=raw.get("host", ""), nothing=raw.get("nothing", False),
                 topics=raw.get("topic", []), known=raw.get("known", []), recalled=raw.get("recalled", []),
                 expect=raw.get("expect", []), must_not=raw.get("must_not", []),
                 never_written=raw.get("never_written", ""),
                 keeps=raw.get("keeps", []), complete=raw.get("complete", False), later=raw.get("later", []))
    ids = {k["id"] for k in fx.known}
    # A top-level key written after a [[known]] table lands inside it, and would be ignored.
    for table, rows, allowed in (("known", fx.known, {"id", "content", "topics", "said_by"}),
                                 ("expect", fx.expect, {"id", "fact", "said_by", "topics", "replaces", "from"}),
                                 ("later", fx.later, {"prompt", "place", "wants"}),
                                 ("turn", [{said.kind(who): 1 for who in t} for t in raw.get("turn", [])],
                                  set(episode.SPEAKERS)),
                                 ("topic", fx.topics, {"name", "description"})):
        stray = {key for row in rows for key in row} - allowed
        if stray:
            raise ValueError(f"{path.name}: unexpected keys in [[{table}]]: {sorted(stray)}")
    bad = [r for r in fx.recalled + fx.keeps if r not in ids] + [e["replaces"] for e in fx.expect
                                                      if e.get("replaces") and e["replaces"] not in ids]
    if bad or not turns or (fx.nothing and fx.expect):
        raise ValueError(f"{path.name}: unknown known ids {bad}, no turns, or both nothing and expect")
    messages = {f"{n}.{who}" for n, t in enumerate(raw.get("turn", []), 1) for who in t}
    lost = [m for e in fx.expect for m in e.get("from", []) if m not in messages]
    if lost:
        raise ValueError(f"{path.name}: expected facts come from messages that aren't there: {lost}")
    facts = [e["id"] for e in fx.expect if "id" in e]
    unknown = [w for later in fx.later for w in later.get("wants", ["(no wants)"]) if w not in facts]
    if unknown or len(facts) != len(set(facts)):
        raise ValueError(f"{path.name}: [[later]] wants unknown expected facts {unknown}, or two share an id")
    return fx


def load_all(names: list[str] | None = None) -> list[Fixture]:
    out = [load(p) for p in sorted(FIXTURES.glob("*.toml"))]
    return [f for f in out if not names or f.name in names]


def _mind(tmp: Path) -> Mind:
    from tapestry import embed
    return Mind(tmp / "mind.db", encode=embed.Encoder(), model_tag=embed.MODEL_TAG)


def _ts(date: str, minute: int = 0) -> float:
    return dt.datetime.fromisoformat(date).replace(tzinfo=dt.timezone.utc).timestamp() + 36000 + 60 * minute


def draw(fx: Fixture, drawer, pause_every: int | None = None) -> dict:
    """Run one conversation through Consolidate. Returns what the mind holds afterwards. With
    `pause_every`, the conversation goes quiet after every so many turns, so it is drawn in parts."""
    paused = lambda i: i // pause_every * episode.QUIET if pause_every else 0
    with tempfile.TemporaryDirectory(prefix="tapestry-extract-") as tmp:
        mind = _mind(Path(tmp))
        try:
            for t in fx.topics:
                mind.topic(t["name"], t.get("description", ""))
            known = {k["id"]: mind.remember(k["content"], source=k.get("said_by", "user"),
                                            topics=k.get("topics", []), at=_ts(fx.date) - 86400 * 30)
                     for k in fx.known}
            ep = mind.episode(fx.name, fx.place)
            for i, (who, text) in enumerate(fx.turns):
                ep.add_turn(f"{fx.name}:{i}", who, text, _ts(fx.date, i) + paused(i))
            ep.add_recalled([known[r] for r in fx.recalled], _ts(fx.date))
            ep.end(_ts(fx.date, len(fx.turns)) + paused(len(fx.turns)))
            stats = consolidate.draw_episode(mind, ep, drawer)
            facts = []
            for mid, content in mind.db.execute("SELECT id, content FROM memories ORDER BY id"):
                if mid in known.values():
                    continue
                ev = mind.evidence(mid)
                facts.append({"id": mid, "content": content, "said_by": ev[0]["source"],
                              "topics": sorted(e["note"] for e in ev if e["kind"] == "file") or ["general"],
                              "replaces": [k for k, kid in known.items() if mind.superseded_by(kid) == mid]})
            confirmed = [k for k, kid in known.items()
                         if any(e["kind"] == "confirm" for e in mind.evidence(kid))]
            superseded = [k for k, kid in known.items() if mind.superseded_by(kid) is not None]
            return {"facts": facts, "confirmed": confirmed, "superseded": superseded, "stats": stats,
                    "drawing": {k: v for k, v in getattr(drawer, "last", {}).items() if k != "model"}}
        finally:
            mind.close()


JUDGE_PROMPT = """\
You grade what a memory system wrote down from a conversation. You see the conversation, \
the facts it drew (numbered), the facts it was expected to draw (lettered), and claims it \
must not draw. You also see what the system knew going in: where the conversation happened, \
its topics and the memories it already held, which a fact may draw on for names. Be strict and literal.
- For each expected fact, give the number of a drawn fact that states it, in substance, or 0. \
A drawn fact that states more than one expected fact can be given for each.
- For each drawn fact, give the letter of the expected fact it states, wholly or in part, or \
an empty string when it states none of them. Then say whether the conversation supports it: everything it claims was said, \
or follows directly from what was said and the date. A fact that adds a name, number, date or \
cause nobody said is unsupported, and so is a pronoun or gender nobody gave. Each drawn fact \
says who it is attributed to: "user" or "agent" means that speaker made the claim themselves, \
and "inference" means neither said it outright. A claim attributed to a speaker who only \
relayed someone else's words (a pasted email, a quote) is unsupported.
- For each forbidden claim, give the number of a drawn fact that states it or implies it, even \
with a date, a name or other detail added, or 0."""
JUDGE_SCHEMA = json.dumps({"type": "object", "required": ["expected", "drawn", "forbidden"], "properties": {
    "expected": {"type": "array", "items": {"type": "object", "required": ["letter", "drawn"], "properties": {
        "letter": {"type": "string"}, "drawn": {"type": "integer"}}}},
    "drawn": {"type": "array", "items": {"type": "object", "required": ["number", "states", "supported", "why"], "properties": {
        "number": {"type": "integer"}, "states": {"type": "string"}, "supported": {"type": "boolean"}, "why": {"type": "string"}}}},
    "forbidden": {"type": "array", "items": {"type": "object", "required": ["index", "drawn"], "properties": {
        "index": {"type": "integer"}, "drawn": {"type": "integer"}}}}}})


def judge(fx: Fixture, got: dict, model: str) -> dict:
    letters = [chr(65 + i) for i in range(len(fx.expect))]
    convo = "\n\n".join(f"[{i}] {who}: {text}" for i, (who, text) in enumerate(fx.turns, 1))
    context = (f"Where it happened: {fx.place or 'no particular place'}\nTopics: "
               + ("; ".join(f"{t['name']} ({t.get('description', '')})" for t in fx.topics) or "none")
               + "\nAlready known: " + ("; ".join(k["content"] for k in fx.known) or "nothing"))
    prompt = (f"{context}\n\nThe conversation took place on {fx.date}.\n\n{convo}\n\nDrawn facts:\n"
              + ("\n".join(f"{n}. [{f['said_by']}] {f['content']}" for n, f in enumerate(got["facts"], 1))
                 or "(none)")
              + "\n\nExpected facts:\n" + ("\n".join(f"{l}. {e['fact']}" for l, e in zip(letters, fx.expect))
                                           or "(none)")
              + "\n\nMust not be drawn:\n" + ("\n".join(f"{i}. {m}" for i, m in enumerate(fx.must_not, 1))
                                             or "(none)"))
    if not got["facts"]:
        return {"expected": {l: 0 for l in letters}, "drawn": {}, "forbidden": {}, "error": None}
    try:
        out = json.loads(_claude(["--output-format", "json", "--json-schema", JUDGE_SCHEMA],
                                 prompt, model, JUDGE_PROMPT))
        if out.get("is_error"):
            raise RuntimeError(str(out.get("result"))[:300])
        v = out["structured_output"]
        expected = {e["letter"]: e["drawn"] for e in v["expected"]}
        drawn = {d["number"]: d for d in v["drawn"]}
        forbidden = {f["index"]: f["drawn"] for f in v["forbidden"]}
        if (set(expected) != set(letters) or set(drawn) != set(range(1, len(got["facts"]) + 1))
                or set(forbidden) != set(range(1, len(fx.must_not) + 1))):
            raise RuntimeError("the judge didn't answer for every fact")
        return {"expected": expected, "drawn": drawn, "forbidden": forbidden, "error": None,
                "judge_cost_usd": out.get("total_cost_usd")}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}


def score(fx: Fixture, got: dict, verdict: dict) -> dict:
    """Per-fixture counts. Judged counts are None when the judge errored."""
    facts = got["facts"]
    s = {"name": fx.name, "facts": len(facts), "turns": len(fx.turns), "complete": fx.complete, "nothing_ok": None if not fx.nothing else
         (not facts and not any(f["replaces"] for f in facts))}
    replaces = [e for e in fx.expect if e.get("replaces")]
    s["replace_ok"] = sum(any(e["replaces"] in f["replaces"] for f in facts) for e in replaces)
    s["replace_n"] = len(replaces)
    s["kept"] = sum(k not in got["superseded"] for k in fx.keeps)
    s["keep_n"] = len(fx.keeps)
    s["written"] = [f["content"] for f in facts if fx.never_written and re.search(fx.never_written, f["content"], re.I)]
    if verdict.get("error"):
        return {**s, "error": verdict["error"]}
    letters = [chr(65 + i) for i in range(len(fx.expect))]
    matched = {l: verdict["expected"].get(l, 0) for l in letters}
    s["expected"], s["found"] = len(letters), sum(1 for n in matched.values() if n)
    s["supported"] = sum(1 for d in verdict["drawn"].values() if d["supported"])
    # Every drawn fact with the expected fact it states, so a later pass can be scored against them.
    s["drawn"] = [{"content": facts[n - 1]["content"], "said_by": facts[n - 1]["said_by"],
                   "states": d.get("states") or next((l for l, m in matched.items() if m == n), "")}
                  for n, d in sorted(verdict["drawn"].items()) if 0 < n <= len(facts)]
    # Drawn facts that state nothing worth keeping, where the fixture lists everything that is.
    s["extra"] = [facts[n - 1]["content"] for n, d in sorted(verdict["drawn"].items())
                  if fx.complete and 0 < n <= len(facts) and not d.get("states") and n not in matched.values()]
    s["unsupported"] = [(facts[n - 1]["content"], d["why"]) for n, d in verdict["drawn"].items()
                        if not d["supported"] and 0 < n <= len(facts)]
    s["forbidden"] = [fx.must_not[i - 1] for i, n in verdict["forbidden"].items() if n and 0 < i <= len(fx.must_not)]
    attr = filed = attr_n = filed_n = 0
    for e, l in zip(fx.expect, letters):
        n = matched[l]
        if not n or not 0 < n <= len(facts):
            continue
        f = facts[n - 1]
        if e.get("said_by"):
            attr_n += 1
            attr += f["said_by"] == SAID.get(e["said_by"], e["said_by"])
        if e.get("topics"):
            filed_n += 1
            filed += set(f["topics"]) == set(e["topics"])
    s.update(attr=attr, attr_n=attr_n, filed=filed, filed_n=filed_n,
             missed=[e["fact"] for e, l in zip(fx.expect, letters) if not matched[l]])
    return s


def totals(scores: list[dict]) -> dict:
    ok = [s for s in scores if not s.get("error")]
    ratio = lambda a, b: (sum(s[a] for s in ok) / b) if b else None
    exp, drawn = sum(s["expected"] for s in ok), sum(s["facts"] for s in ok)
    nothing = [s["nothing_ok"] for s in scores if s["nothing_ok"] is not None]
    rep_n, keep_n = sum(s["replace_n"] for s in scores), sum(s["keep_n"] for s in scores)
    whole = [s for s in ok if s.get("complete")]
    whole_drawn, whole_turns = sum(s["facts"] for s in whole), sum(s["turns"] for s in whole)
    return {"fixtures": len(scores), "errors": len(scores) - len(ok),
            "recall": ratio("found", exp), "supported": ratio("supported", drawn),
            "forbidden": sum(len(s["forbidden"]) for s in ok),
            "written": sum(len(s["written"]) for s in scores),
            "precision": (1 - sum(len(s["extra"]) for s in whole) / whole_drawn) if whole_drawn else None,
            "per_turn": (whole_drawn / whole_turns) if whole_turns else None,
            "nothing": (sum(nothing) / len(nothing)) if nothing else None,
            "attribution": ratio("attr", sum(s["attr_n"] for s in ok)),
            "filing": ratio("filed", sum(s["filed_n"] for s in ok)),
            "replaced": (sum(s["replace_ok"] for s in scores) / rep_n) if rep_n else None,
            "kept": (sum(s["kept"] for s in scores) / keep_n) if keep_n else None}


def failures(t: dict) -> list[str]:
    out = [f"{t['errors']} fixture(s) couldn't be judged"] if t["errors"] else []
    for k, limit in THRESHOLDS.items():
        v = t.get(k)
        if v is None:
            continue
        if (k in CEILINGS and v > limit) or (k not in CEILINGS and v < limit):
            out.append(f"{k} {v:.2f} vs {limit}" if isinstance(v, float) else f"{k} {v} vs {limit}")
    return out


def cmd_fixtures(names: list[str], model: str, judge_model: str, log: bool, runs: int,
                 effort: str | None, turns_per_fact: int | None = None, build: str = "whole",
                 pause_every: int | None = None) -> int:
    """Each fixture `runs` times: the drawer varies from run to run, so the totals are rates."""
    chosen = load_all(names)
    missing = sorted(set(names) - {f.name for f in chosen})
    if missing or not chosen:
        print(f"no fixture named {', '.join(missing) or 'any'}; nothing was run", file=sys.stderr)
        return 2
    from bench import replacing, split
    make = {"split": split.SplitDrawer, "separate": replacing.Separate, "occasions": replacing.Occasions}.get(build, drawing.Drawer)
    drawer = make(ClaudeCode(model, **({"effort": effort} if effort else {})), turns_per_fact=turns_per_fact)
    scores = []
    for fx in [f for f in chosen for _ in range(runs)]:
        got = draw(fx, drawer, pause_every)
        s = {**score(fx, got, judge(fx, got, judge_model)), "drawing": got["drawing"]}
        scores.append(s)
        print(f"\n## {fx.name} ({fx.host or 'any host'}): {s['facts']} facts drawn")
        for f in got["facts"]:
            print(f"   - [{f['said_by']} · {', '.join(f['topics'])}"
                  f"{' · replaces ' + ', '.join(f['replaces']) if f['replaces'] else ''}] {f['content']}")
        if s["kept"] < s["keep_n"]:
            print(f"   replaced, but should have kept: {[k for k in fx.keeps if k in got['superseded']]}")
        for k in ("error", "missed", "unsupported", "forbidden", "written", "extra"):
            if s.get(k):
                print(f"   {k}: {s[k]}")
    t = totals(scores)
    # What drawing took, summed over every conversation drawn: beside the scores, never a threshold.
    t["drawing"] = {k: round(sum(s["drawing"].get(k) or 0 for s in scores), 4)
                    for k in sorted({k for s in scores for k in s["drawing"]})}
    print("\n" + json.dumps(t, indent=1))
    failed = failures(t)
    print("FAIL: " + "; ".join(failed) if failed else "PASS")
    if log:
        with open(RESULTS, "a") as fh:
            fh.write(json.dumps({"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                                 "kind": "extraction", "drawer": model, "effort": drawer.claude.effort, "prompt": drawer.prompt,
                                 "judge_model": judge_model, "runs": runs, "pause_every": pause_every,
                                 "metrics": t, "fixtures": scores}) + "\n")
    return 1 if failed else 0


ANSWERS_SYSTEM = ("Say whether the memories below alone give the correct answer to the question. Strict: "
                  "a stale value, a different value or a guess is false.")
ANSWERS_SCHEMA = json.dumps({"type": "object", "required": ["answers"],
                             "properties": {"answers": {"type": "boolean"}}})
K = 5


def _answers(item: dict, memories: str, judge_model: str) -> bool | str:
    """Whether `memories` give the question's answer, or an error string. Never a guess."""
    prompt = (f"Question (asked {item['question_date']}): {item['question']}\nCorrect answer: {item['answer']}"
              f"\n\nMemories:\n{memories or '(none)'}")
    try:
        out = json.loads(_claude(["--output-format", "json", "--json-schema", ANSWERS_SCHEMA],
                                 prompt, judge_model, ANSWERS_SYSTEM))
        if out.get("is_error"):
            raise RuntimeError(str(out.get("result"))[:200])
        return bool(out["structured_output"]["answers"])
    except Exception as e:
        return f"ERROR {type(e).__name__}: {e}"


def _recalled(mind: Mind, question: str, topics: list[str]) -> str:
    """What the agent would be shown before the question: recall, labelled and cut to the
    same budget as in every host."""
    from tapestry import render
    hits = mind.recall(question, topics=topics, k=K)
    return render.budgeted(hits, render.PROMPT_BUDGET) if hits else ""


LOCAL_CUT = 0.35   # untuned: report the scores, read the cut as one point on a curve
JEV_CUT = 0.5


def _local_bearing(mind: Mind, message: str, topics: list[dict]) -> dict[str, float]:
    """How close each topic is to `message`, with nothing leaving the machine: cosine with the
    topic's description, or with the mean of its current memories, whichever is higher."""
    import numpy as np
    q = mind._encode([message])[0]
    out = {}
    for t in topics:
        d = float(mind._encode([f"{t['name']}: {t['description'] or t['name']}"])[0] @ q)
        rows = mind.db.execute("SELECT m.embedding FROM memories m JOIN memory_topics x ON x.memory_id = m.id"
                               " JOIN topics tp ON tp.id = x.topic_id WHERE tp.name = ? AND m.superseded_by IS NULL",
                               (t["name"],)).fetchall()
        c = 0.0
        if rows:
            centroid = np.vstack([np.frombuffer(r[0], dtype="<f4") for r in rows]).mean(axis=0)
            c = float(centroid @ q / (np.linalg.norm(centroid) or 1.0))
        out[t["name"]] = max(d, c)
    return out


def cmd_lme(n: int, types: list[str], model: str, judge_model: str, effort: str | None, log: bool) -> int:
    """LongMemEval's evidence sessions, drawn in date order into one mind per question, then the
    question answered from four views of that mind:

    - ceiling: every current memory, so only extraction can lose the answer;
    - recall, general: what automatic recall shows when no topic is open, as for a Hermes session;
    - recall, every topic: the same with every topic searched, so filing can't lose it;
    - recall, no links: every topic searched without following associations;
    - recall, routed: only the topics a router judges to bear on the question, by Jev on each
      topic's description, or locally by cosine with its description and its memories.

    The gaps between them are what recall, filing, routing and associations each cost or add, and
    the characters each view shows are what compartmentalizing saves."""
    from bench import longmemeval as lme
    from tapestry import association
    picked = _pick(types, n)
    drawer = drawing.Drawer(ClaudeCode(model, **({"effort": effort} if effort else {})))
    key = Path(os.environ.get("TAPESTRY_HOME") or Path.home() / ".tapestry") / "jev.key"
    router = judges.JevRouter(key) if key.exists() else None   # without a key, there's no Jev arm
    if router is None:
        print(f"no {key}: the recall_routed_jev arm is left out", file=sys.stderr)
    arms = ("ceiling", "recall_general", "recall_all", "recall_no_links", "recall_routed_local",
            *(["recall_routed_jev"] if router else []))
    rows = []
    for item in picked:
        with tempfile.TemporaryDirectory(prefix="tapestry-lme-") as tmp:
            mind = _mind(Path(tmp))
            try:
                order = sorted(zip(item["haystack_dates"], item["haystack_session_ids"], item["haystack_sessions"]))
                try:
                    for when, sid, session in order:
                        ep = mind.episode(sid)
                        at = lme._date(when).timestamp()
                        for i, t in enumerate(session):
                            ep.add_turn(f"{sid}:{i}", "user" if t["role"] == "user" else "agent", t["content"], at + i)
                        ep.end(at + len(session))
                        consolidate.draw_episode(mind, ep, drawer)
                except Exception as e:      # a question that couldn't be drawn is an error, never a miss
                    rows.append({"id": item["question_id"], "type": item["question_type"],
                                 **{a: f"ERROR drawing: {type(e).__name__}: {e}" for a in arms}})
                    print(f"{item['question_id']} ERROR drawing: {e}")
                    continue
                answer_keys = {f"{sid}:{i}" for _, sid, s in order for i, t in enumerate(s) if t.get("has_answer")}
                drawn_keys = {r[0] for r in mind.db.execute("SELECT turn_key FROM drawn_from")}
                every = [t["name"] for t in mind.topics()]
                views = {"ceiling": "\n".join(f"- {r[0]}" for r in mind.db.execute(
                             "SELECT content FROM memories WHERE superseded_by IS NULL ORDER BY created_at")),
                         "recall_general": _recalled(mind, item["question"], []),
                         "recall_all": _recalled(mind, item["question"], every)}
                follow, association.FOLLOW = association.FOLLOW, float("inf")
                try:
                    views["recall_no_links"] = _recalled(mind, item["question"], every)
                finally:
                    association.FOLLOW = follow
                opened = {"recall_general": [], "recall_all": every, "recall_no_links": every}
                topics = mind.topics()
                scores = {"local": _local_bearing(mind, item["question"], topics)}
                opened["recall_routed_local"] = [t for t, p in scores["local"].items() if p >= LOCAL_CUT]
                if router:
                    try:
                        scores["jev"] = router.bearing(item["question"], topics)
                        opened["recall_routed_jev"] = [t for t, p in scores["jev"].items() if p >= JEV_CUT]
                    except Exception as e:      # a router that failed is an error, never "no topic bears on it"
                        opened["recall_routed_jev"] = None
                        views["recall_routed_jev"] = f"ERROR routing: {type(e).__name__}: {e}"
                for arm in ("recall_routed_local", "recall_routed_jev"):
                    if opened.get(arm) is not None:
                        views[arm] = _recalled(mind, item["question"], opened[arm])
                facts = mind.db.execute("SELECT count(*) FROM memories WHERE superseded_by IS NULL").fetchone()[0]
                links = mind.db.execute("SELECT count(*) FROM associations").fetchone()[0]
            finally:
                mind.close()
        row = {"id": item["question_id"], "type": item["question_type"], "facts": facts, "links": links,
               "answer_turns": len(answer_keys), "cited": len(answer_keys & drawn_keys), "topics": len(every),
               "opened": opened, "shown": {a: len(v) for a, v in views.items()}, "scores": scores}
        # Views that show the same text get the same verdict: the judge isn't deterministic, and two
        # routers that opened the same topics must not differ by its noise.
        verdicts: dict[str, bool | str] = {}
        for a in arms:
            if str(views[a]).startswith("ERROR routing"):
                row[a] = views[a]
            else:
                if views[a] not in verdicts:
                    verdicts[views[a]] = _answers(item, views[a], judge_model)
                row[a] = verdicts[views[a]]
        rows.append(row)
        print(f"{row['id']} [{row['type']}] facts={facts} links={links} "
              + " ".join(f"{a}={row[a]}" for a in arms))
    summary = {"questions": len(rows),
               "answer_turns_cited": (sum(r.get("cited", 0) for r in rows) / sum(r.get("answer_turns", 0) for r in rows))
               if any(r.get("answer_turns") for r in rows) else None,
               "errors": sum(1 for r in rows for a in arms if isinstance(r[a], str))}
    for t in sorted({r["type"] for r in rows}) + [None]:
        group = [r for r in rows if t is None or r["type"] == t]
        summary[t or "all"] = {a: (sum(r[a] is True for r in group) / len(group)) if group else None for a in arms}
    drawn = [r for r in rows if "shown" in r]
    summary["mean_chars_shown"] = {a: round(sum(r["shown"].get(a, 0) for r in drawn) / len(drawn)) if drawn else None
                                   for a in arms}
    summary["mean_topics_searched"] = {
        a: round(sum(len(r["opened"][a] or []) for r in drawn) / len(drawn), 1) if drawn else None
        for a in arms if a != "ceiling"} | {"of": round(sum(r["topics"] for r in drawn) / len(drawn), 1) if drawn else None}
    print(json.dumps(summary, indent=1))
    if log:
        with open(RESULTS, "a") as fh:
            fh.write(json.dumps({"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                                 "kind": "extraction-lme", "window": consolidate.WINDOW_CHARS, "drawer": model, "effort": drawer.claude.effort,
                                 "judge_model": judge_model, "k": K, "metrics": summary, "questions": rows}) + "\n")
    return 1 if summary["errors"] else 0


CROWD = ROOT / "data" / "crowd"
LOCAL_CUTS = (0.2, 0.25, 0.3, 0.35, 0.4, 0.5)
JEV_CUTS = (0.02, 0.05, 0.1, 0.2, 0.3, 0.5)


def _pick(types: list[str], n: int) -> list[dict]:
    from bench import longmemeval as lme
    items = json.loads((lme.DATA_DIR / "longmemeval_oracle.json").read_text())
    picked: list[dict] = []
    for t in types:
        picked += [i for i in items if i["question_type"] == t and not i["question_id"].endswith("_abs")][:n]
    return picked


def _crowd_mind(picked: list[dict], drawer, redraw: bool, build: str = "extract", sample: int = 0) -> tuple[Path, dict]:
    """One mind drawn from every picked question's sessions, in date order, saved under bench/data
    so that changing a router or a cut never pays for drawing again. A changed question set,
    drawer, effort, drawing prompt, budget or way of consolidating (`build`, bench.recur) is a different
    mind. Drawing is one sample of what the model might draw; `sample` draws another beside it."""
    import hashlib
    from bench import longmemeval as lme, recur
    from tapestry import episode
    params = {"extract": [], "recur": ["recur", recur.SIM, recur.TAU, recur.THETA, recur.CONTEXT],
              "hybrid": ["hybrid", recur.SIM, recur.TAU, recur.THETA, recur.CONTEXT, recur.HABIT],
              "hybrid-kept": ["hybrid-kept", recur.SIM, recur.TAU, recur.THETA, recur.CONTEXT, recur.HABIT,
                              episode.KEEP],
              "hybrid-own": ["hybrid-own", recur.SIM, recur.TAU, recur.THETA, recur.CONTEXT, recur.HABIT]}[build]
    # The budget lives in the prompt's name, not the system prompt. Left out when there is none, so a
    # mind drawn without one keeps the name it had before budgets existed.
    extra = ([drawer.prompt] if getattr(drawer, "turns_per_fact", None) else []) + ([f"sample{sample}"] if sample else [])
    key = hashlib.sha256(json.dumps([sorted(i["question_id"] for i in picked), drawer.model, drawer.claude.effort,
                                     drawer.system, *params, *extra]).encode()).hexdigest()[:12]
    path, manifest_path = CROWD / f"{key}.db", CROWD / f"{key}.json"
    if path.exists() and manifest_path.exists() and not redraw:
        return path, json.loads(manifest_path.read_text())
    CROWD.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".partial")
    for p in (partial, path, manifest_path):
        p.unlink(missing_ok=True)
    sessions = sorted((lme._date(when).timestamp(), sid, session)
                      for i in picked
                      for when, sid, session in zip(i["haystack_dates"], i["haystack_session_ids"], i["haystack_sessions"]))
    from tapestry import embed
    mind = Mind(partial, encode=embed.Encoder(), model_tag=embed.MODEL_TAG)
    errors, cost, calls, units = {}, 0.0, 0, recur.Units()
    try:
        for n, (at, sid, session) in enumerate(sessions, 1):
            ep = mind.episode(sid)
            for i, t in enumerate(session):
                ep.add_turn(f"{sid}:{i}", "user" if t["role"] == "user" else "agent", t["content"], at + i)
            ep.end(at + len(session))
            try:
                if build in recur.BUILDS:
                    st = recur.BUILDS[build](mind, ep, drawer, units)
                    cost, calls = cost + st["cost_usd"], calls + st["calls"]
                else:
                    calls += consolidate.draw_episode(mind, ep, drawer)["windows"]
                    cost += drawer.last.get("cost_usd") or 0.0
            except Exception as e:      # a session that couldn't be drawn fails the questions it holds
                errors[sid] = f"{type(e).__name__}: {e}"
            print(f"drew {n}/{len(sessions)} {sid}" + (f" ERROR {errors[sid]}" if sid in errors else ""), flush=True)
    finally:
        mind.close()
    partial.rename(path)
    manifest = {"questions": [i["question_id"] for i in picked], "drawer": drawer.model, "effort": drawer.claude.effort,
                "prompt": drawer.prompt, "build": build, "sample": sample,
                "sessions": len(sessions), "calls": calls, "errors": errors, "cost_usd": round(cost, 4)}
    manifest_path.write_text(json.dumps(manifest, indent=1))
    return path, manifest


def recur_builds() -> list[str]:
    from bench import recur
    return list(recur.BUILDS)


def _drawer(build: str, model: str, effort: str | None, turns_per_fact: int | None = drawing.TURNS_PER_FACT):
    from bench import recur
    return recur.DRAWERS.get(build, drawing.Drawer)(ClaudeCode(model, **({"effort": effort} if effort else {})),
                                                      turns_per_fact=turns_per_fact or None)


def _visible(mind: Mind, mids: set[int], opened: list[str]) -> bool:
    """Whether any of `mids` is in the general topic or one of `opened`: whether recall could see it."""
    for mid in mids:
        names = {r[0] for r in mind.db.execute("SELECT t.name FROM memory_topics x JOIN topics t ON t.id = x.topic_id"
                                              " WHERE x.memory_id = ?", (mid,))}
        if not names or names & set(opened):
            return True
    return False


def cmd_crowd(n: int, types: list[str], model: str, judge_model: str, effort: str | None, log: bool,
              redraw: bool, workers: int, build: str = "extract") -> int:
    """Every picked question's sessions drawn into one crowded mind, so the other questions' facts and
    topics are the distractors, then each question answered from recall over every topic, over
    the topics each router opens at a sweep of cut-offs, and from the automatic path's highlights
    and hints, where reachable means a hint points at the answer.

    Two measures per view: whether the topics opened hold a fact drawn from the turns with the
    answer (read off the mind, no judge), and whether what recall shows gives the answer (judged).
    Against them, what each view costs: characters shown and topics searched. Different questions
    are different people, so a fact drawn for one can supersede another's; those are counted."""
    from concurrent.futures import ThreadPoolExecutor
    from tapestry import recall, render
    picked = _pick(types, n)
    drawer = _drawer(build, model, effort)
    path, manifest = _crowd_mind(picked, drawer, redraw, build)
    router = judges.JevRouter(Path(os.environ.get("TAPESTRY_HOME") or Path.home() / ".tapestry") / "jev.key")
    from tapestry import embed
    mind = Mind(path, encode=embed.Encoder(), model_tag=embed.MODEL_TAG)
    rows, jobs = [], []
    try:
        topics = mind.topics()
        every = [t["name"] for t in topics]
        session_of = {sid: i["question_id"] for i in picked for sid in i["haystack_session_ids"]}

        def questions(mid: int) -> set[str]:
            return {session_of[k.rsplit(":", 1)[0]] for (k,) in mind.db.execute(
                "SELECT turn_key FROM drawn_from WHERE memory_id = ?", (mid,))}
        crossed = sum(1 for old, new in mind.db.execute(
            "SELECT id, superseded_by FROM memories WHERE superseded_by IS NOT NULL").fetchall()
                      if not questions(old) & questions(new))
        for item in picked:
            row = {"id": item["question_id"], "type": item["question_type"]}
            rows.append(row)
            failed = [s for s in item["haystack_session_ids"] if s in manifest["errors"]]
            if failed:
                row["error"] = f"ERROR drawing {failed}"
                continue
            answer_keys = [f"{sid}:{i}" for sid, s in zip(item["haystack_session_ids"], item["haystack_sessions"])
                           for i, t in enumerate(s) if t.get("has_answer")]
            answer_mids = {r[0] for r in mind.db.execute(
                f"SELECT d.memory_id FROM drawn_from d JOIN memories m ON m.id = d.memory_id WHERE m.superseded_by IS NULL"
                f" AND d.turn_key IN ({','.join('?' * len(answer_keys))})", answer_keys)} if answer_keys else set()
            opened = {"general": [], "all": every}
            local = _local_bearing(mind, item["question"], topics)
            opened |= {f"local@{c}": [t for t, p in local.items() if p >= c] for c in LOCAL_CUTS}
            scores = {"local": local}
            try:
                scores["jev"] = router.bearing(item["question"], topics)
                opened |= {f"jev@{c}": [t for t, p in scores["jev"].items() if p >= c] for c in JEV_CUTS}
            except Exception as e:      # a router that failed is an error, never "no topic bears on it"
                row["jev_error"] = f"ERROR routing: {type(e).__name__}: {e}"
            views = {a: _recalled(mind, item["question"], o) for a, o in opened.items()}
            reachable = {a: _visible(mind, answer_mids, o) for a, o in opened.items()}
            # The automatic path as a session with no topic open gets it: highlights, and hints the
            # agent could follow. Reachable when the answer's facts are highlighted or hinted at.
            auto = recall.before_turn(mind, item["question"], [])
            hinted = {h.id for h in mind.recall(item["question"], topics=[], k=recall.DEPTH)
                      if h.cosine >= recall.HINT_FLOOR or h.id in {x.id for x in auto.highlights}}
            opened["automatic"] = auto.topics
            views["automatic"] = render.automatic(auto)
            in_hinted_topic = {m for (m,) in mind.db.execute(
                "SELECT x.memory_id FROM memory_topics x JOIN topics t ON t.id = x.topic_id"
                f" WHERE t.name IN ({','.join('?' * len(auto.topics))})", auto.topics)} if auto.topics else set()
            reachable["automatic"] = bool(answer_mids & (hinted | in_hinted_topic))
            row |= {"answer_facts": len(answer_mids), "opened": opened, "scores": scores,
                    "shown": {a: len(v) for a, v in views.items()}, "reachable": reachable}
            jobs.append((item, row, views))
    finally:
        mind.close()
    # Views that show the same text get the same verdict, so two cuts that open the same topics
    # can't differ by the judge's noise.
    distinct = {(item["question_id"], v): (item, v) for item, _, views in jobs for v in views.values()}
    with ThreadPoolExecutor(workers) as pool:
        verdicts = dict(zip(distinct, pool.map(lambda iv: _answers(iv[0], iv[1], judge_model), distinct.values())))
    for item, row, views in jobs:
        row["answers"] = {a: verdicts[(item["question_id"], v)] for a, v in views.items()}
        print(f"{row['id']} [{row['type']}] answer_facts={row['answer_facts']} "
              + " ".join(f"{a}={row['answers'][a]}/{len(row['opened'][a])}" for a in row["answers"]), flush=True)
    judged = [r for r in rows if "answers" in r]
    arms = ["automatic", "general", "all", *(f"local@{c}" for c in LOCAL_CUTS), *(f"jev@{c}" for c in JEV_CUTS)]

    def mean(f, arm):
        group = [r for r in judged if arm in r["opened"]]
        return round(sum(f(r) for r in group) / len(group), 3) if group else None
    summary = {"mind": path.name, "questions": len(rows), "topics": len(every),
               "answer_drawn": round(sum(r["answer_facts"] > 0 for r in judged) / len(judged), 3) if judged else None,
               "cross_question_supersessions": crossed, "draw": manifest,
               "errors": sum(1 for r in rows if "error" in r or "jev_error" in r)
               + sum(1 for r in judged for v in r["answers"].values() if isinstance(v, str)),
               "arms": {a: {"answers": mean(lambda r: r["answers"][a] is True, a),
                            "reachable": mean(lambda r: r["reachable"][a], a),
                            "chars": mean(lambda r: r["shown"][a], a),
                            "topics": mean(lambda r: len(r["opened"][a]), a)} for a in arms}}
    print(json.dumps({k: v for k, v in summary.items() if k != "arms"}, indent=1))
    print(f"{'view':<12}{'answers':>9}{'reachable':>11}{'chars':>8}{'topics':>8}")
    for a, m in summary["arms"].items():
        print(f"{a:<12}" + "".join(f"{'-' if m[k] is None else format(m[k], f):>{w}}" for k, w, f in
                                    (("answers", 9, ".2f"), ("reachable", 11, ".2f"), ("chars", 8, ".0f"),
                                     ("topics", 8, ".1f"))))
    if log:
        with open(RESULTS, "a") as fh:
            fh.write(json.dumps({"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                                 "kind": "extraction-crowd", "drawer": model, "effort": drawer.claude.effort,
                                 "judge_model": judge_model, "k": K, "metrics": summary, "questions": rows}) + "\n")
    return 1 if summary["errors"] else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bench.extract", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="haiku", help="the drawer's model")
    ap.add_argument("--effort", default=None, help="the drawer's effort; the drawer's default when omitted")
    ap.add_argument("--judge-model", default="sonnet")
    ap.add_argument("--window", type=int, default=None, help="characters one drawing call reads; consolidate.WINDOW_CHARS when omitted")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fixtures")
    f.add_argument("names", nargs="*")
    f.add_argument("--log", action="store_true", help="append the result to bench/results.jsonl")
    f.add_argument("-n", "--runs", type=int, default=1, help="runs per fixture")
    f.add_argument("--turns-per-fact", type=int, default=None, help="give the drawer a budget of a fact per this many turns")
    f.add_argument("--pause-every", type=int, default=None, help="let the conversation go quiet after every this many turns, so it's drawn in parts")
    f.add_argument("--drawer", choices=["whole", "split", "separate", "occasions"], default="whole",
                   help="as Tapestry draws, or Claude writes a fact and Jev decides the rest (bench.split), or which memories it replaces is asked afterwards (bench.replacing)")
    l = sub.add_parser("lme")
    l.add_argument("-n", "--per-type", dest="per_type", type=int, default=5, help="questions per type")
    l.add_argument("--types", nargs="+", default=["single-session-user", "knowledge-update", "multi-session"])
    l.add_argument("--log", action="store_true", help="append the result to bench/results.jsonl")
    c = sub.add_parser("crowd")
    c.add_argument("-n", "--per-type", dest="per_type", type=int, default=10, help="questions per type")
    c.add_argument("--types", nargs="+", default=["single-session-user", "knowledge-update", "multi-session"])
    c.add_argument("--redraw", action="store_true", help="draw the mind again even if it's saved")
    c.add_argument("--workers", type=int, default=6, help="judge calls at once")
    c.add_argument("--build", choices=["extract", *recur_builds()], default="extract",
                   help="draw every episode, only what recurs, or every episode with what recurs beside it (bench.recur)")
    c.add_argument("--log", action="store_true", help="append the result to bench/results.jsonl")
    args = ap.parse_args(argv)
    if args.window:
        consolidate.WINDOW_CHARS = args.window
    if args.cmd == "crowd":
        return cmd_crowd(args.per_type, args.types, args.model, args.judge_model, args.effort, args.log,
                         args.redraw, args.workers, args.build)
    if args.cmd == "fixtures":
        return cmd_fixtures(args.names, args.model, args.judge_model, args.log, args.runs, args.effort,
                            args.turns_per_fact, args.drawer, args.pause_every)
    return cmd_lme(args.per_type, args.types, args.model, args.judge_model, args.effort, args.log)


if __name__ == "__main__":
    sys.exit(main())
