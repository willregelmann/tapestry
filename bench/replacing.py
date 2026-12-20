"""Asked on its own, does a model find more of the old memories a conversation made out of date?

    python -m bench.replacing sheet OUT.md               # the conversations and old memories, for a labeller
    python -m bench.replacing agree A.json B.json        # two labellers into bench/replacing/labels.json
    python -m bench.replacing run OUT_DIR [-n RUNS] [--drawer one-call|separate|occasions] [--log]
    python -m bench.replacing lme OUT_DIR [-n QUESTIONS] [--drawer one-call|separate|occasions] [--log]

Drawing asks one call to write facts, file them, and say which old memory each replaces (`one-call`,
what Tapestry does). bench.moments found that it often writes the new fact and leaves the old one
standing. Here a second, short question follows the drawing: is each old memory still true? Every arm
is scored on the same drawing, so they differ only in what was asked afterwards:

  drawer            what the drawing itself replaced
  facts             the question, asked of the old memories and the facts just drawn
  conversation      the question, asked with the conversation in view too
  drawer+facts, drawer+conversation    either of them

Old memories are those each conversation already had and eight more (bench/replacing/near.json), most of
them close to what is talked about and still true. Two labellers say apart which are out of date by the
end; a memory they disagree on, or either can't tell, is left out and counted. Only memories the drawer
was shown can be replaced, as in production, and the same rule on whose claim may replace whose holds
(docs/capabilities/CONSOLIDATE.md). Wording, arms and scores were fixed before any arm was run.

`separate` is a whole drawer made that way: the question on the facts alone, and nothing about replacing
in the drawing's own prompt. It is scored as the one arm `drawer`. Not adopted (PLAN.md). Results logged
on 2026-12-20 call it `built`.

`lme` draws LongMemEval's knowledge updates, which nobody here wrote, into one crowded mind, and has a
judge say of every replacement whether the old memory really went out of date, and of every question
whether a memory with an out-of-date answer is still current. The first 40 questions were used to find
what was wrong with `separate`, so `occasions`, written from what they showed, is checked on the 32 after
them (`--skip 40`). Fixed before that run (2026-12-20): for a model, `occasions` is worth adopting only if,
over two runs of those, it makes more right replacements than `one-call` and no more wrong ones, in all
and within one person's memories. It did not (PLAN.md).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import json
import random
import sys
import tempfile
from pathlib import Path

from bench import extract, surprise
from bench.scenario import _claude
from tapestry import consolidate, draw as drawing, embed, evidence, said
from tapestry.claude import ClaudeCode
from tapestry.mind import Mind

HERE = Path(__file__).resolve().parent / "replacing"
NEAR, LABELS = HERE / "near.json", HERE / "labels.json"
SAYS = ("outdated", "still", "unclear")
STEPS = ("facts", "conversation")
ARMS = ("drawer", "facts", "conversation", "drawer+facts", "drawer+conversation")
TRIES = 3

SYSTEM = """\
A conversation has just been written down as facts. You are given them by number, and what was \
remembered before the conversation by id. For each remembered memory, say whether it is still true now. \
It is not when a fact gives a new value for the same thing, or can't be true along with it. It still is \
when a fact only adds to it, repeats it, or is about something else. For one that is no longer true, give \
the number of the fact that says what is true instead, or 0 when none does."""
SCHEMA = {"type": "object", "required": ["memories"], "properties": {"memories": {"type": "array", "items": {
    "type": "object", "required": ["id", "still_true", "instead"], "properties": {
        "id": {"type": "integer"}, "still_true": {"type": "boolean"}, "instead": {"type": "integer"}}}}}}


def still_message(date: str, facts: list[str], known: list[tuple[int, str]]) -> str:
    """What the question is asked of."""
    return "\n\n".join([
        *([f"The conversation took place on {date}."] if date else []),
        "Facts written down from it:\n" + "\n".join(f"{n}. {text}" for n, text in enumerate(facts, 1)),
        "Remembered before it:\n" + "\n".join(f"#{i}: {text}" for i, text in known)])

OCCASIONS = SYSTEM.replace(" For one that is no longer true,", " What happened or was planned for one occasion stays "
                           "true, whatever happens on another. For one that is no longer true,")

PAIR_SYSTEM = """\
An old memory is being retired, and a newer one put in its place. Say whether the newer one tells what \
is now true about the thing the old one said. It doesn't when it is about something else."""
PAIR_SCHEMA = json.dumps({"type": "object", "required": ["tells"], "properties": {"tells": {"type": "boolean"}}})


class Separate(drawing.Drawer):
    """Drawing that says nothing of replacing in its own prompt, and asks about it by itself afterwards."""
    prompt, question = f"{drawing.Drawer.prompt}+separate", SYSTEM
    _REPLACES = drawing.DRAW_SYSTEM[drawing.DRAW_SYSTEM.index("- replaces:"):drawing.DRAW_SYSTEM.index("- builds_on:")]
    system = drawing.DRAW_SYSTEM.replace(_REPLACES, "").replace("Give nothing else for it then.\n", """\
Give nothing else for it then. A new \
value for something known is a fact of its own: state what is true now, plainly, never as a \
conflict with or a change from the known memory.
""")

    def _ask(self, system, message, schema):
        if system == self.system:
            fact = schema["properties"]["facts"]["items"]
            fact = {**fact, "properties": {k: v for k, v in fact["properties"].items() if k != "replaces"}}
            schema = {**schema, "properties": {**schema["properties"], "facts": {**schema["properties"]["facts"], "items": fact}}}
        return super()._ask(system, message, schema)

    def draw(self, *, place, date, topics, known, turns):
        answer = super().draw(place=place, date=date, topics=topics, known=known, turns=turns)
        return {**answer, "facts": self._replacing(date, answer["facts"], known)}

    def _replacing(self, date: str, facts: list[dict], known: list[tuple[int, str]]) -> list[dict]:
        """The facts, each with the known memories it says are no longer true."""
        held = {i for i, _ in known}
        new = [n for n, f in enumerate(facts) if f.get("same_as") not in held and str(f.get("content") or "").strip()]
        if not new or not held:
            return facts
        answer = self._ask(self.question, still_message(date, [facts[n]["content"] for n in new], known), SCHEMA)
        if not isinstance(answer.get("memories"), list):
            raise RuntimeError("Claude didn't say which memories are still true")
        replaces: dict[int, list[int]] = {}
        for m in answer["memories"]:
            if not m["still_true"] and 1 <= m["instead"] <= len(new):
                replaces.setdefault(new[m["instead"] - 1], []).append(m["id"])
        return [{**f, "replaces": replaces[n]} if n in replaces else f for n, f in enumerate(facts)]


class Occasions(Separate):
    """The same, with the question also saying that one occasion doesn't undo another."""
    prompt, question = f"{drawing.Drawer.prompt}+separate+occasions", OCCASIONS


DRAWERS = {"one-call": drawing.Drawer, "separate": Separate, "occasions": Occasions}


# -- The conversations and their old memories ---------------------------------------------

def fixtures() -> dict[str, extract.Fixture]:
    near, out = json.loads(NEAR.read_text()), {}
    for path in sorted([*surprise.OWN.glob("*.toml"), *surprise.EXTRACTION.glob("*.toml")]):
        fx = extract.load(path)
        if fx.known:
            fx.known = fx.known + near[fx.name]
            random.Random(fx.name).shuffle(fx.known)      # so where one sits says nothing
            out[fx.name] = fx
    return out


def sheet(fxs: dict[str, extract.Fixture]) -> str:
    parts = []
    for name, fx in fxs.items():
        parts.append(f"# {name}\n\nThe conversation, on {fx.date}:\n")
        parts += [f"{who}: {text.strip()}\n" for who, text in fx.turns]
        parts.append("Remembered before it:\n" + "\n".join(f"- m{i}: {k['content']}" for i, k in enumerate(fx.known, 1)) + "\n")
    return "\n".join(parts)


def agree(a: dict, b: dict, fxs: dict[str, extract.Fixture]) -> dict:
    """What both say of each memory, by its id: outdated or still true. The rest is left out, and counted."""
    labels, left, both = {}, {}, 0
    for name, fx in fxs.items():
        for i, k in enumerate(fx.known, 1):
            x, y = a[name][f"m{i}"], b[name][f"m{i}"]
            if x not in SAYS or y not in SAYS:
                raise ValueError(f"{name} m{i}: {x!r}, {y!r}")
            both += x == y
            if x == y and x != "unclear":
                labels.setdefault(name, {})[k["id"]] = x
            else:
                left.setdefault(name, {})[k["id"]] = [x, y]
    said_ = [v for d in labels.values() for v in d.values()]
    return {"agreement": {"memories": sum(len(f.known) for f in fxs.values()), "same": both,
                          "outdated": said_.count("outdated"), "still": said_.count("still"),
                          "left_out": sum(map(len, left.values()))}, "labels": labels, "left_out": left}


# -- Drawing, and asking ---------------------------------------------------------------

class Watched:
    """A drawer, remembering which old memories it was shown, and how many at a time."""

    def __init__(self, drawer) -> None:
        self._drawer, self.shown, self.counts = drawer, {}, []

    def __getattr__(self, name):
        return getattr(self._drawer, name)

    def draw(self, **asked):
        self.shown.update(dict(asked["known"]))
        self.counts.append(len(asked["known"]))
        return self._drawer.draw(**asked)


def draw(fx: extract.Fixture, drawer, encode) -> dict:
    """The conversation drawn as in production: the facts it left, the old memories the drawer was shown
    and those it replaced, and, for each fact, the old memories it isn't allowed to replace."""
    watched = Watched(drawer)
    with tempfile.TemporaryDirectory(prefix="tapestry-replacing-") as tmp:
        mind = Mind(Path(tmp) / "mind.db", encode=encode, model_tag=embed.MODEL_TAG)
        try:
            for t in fx.topics:
                mind.topic(t["name"], t.get("description", ""))
            ids = {mind.remember(k["content"], source=k.get("said_by", "user"), topics=k.get("topics", []),
                                 at=extract._ts(fx.date) - 86400 * 30): k["id"] for k in fx.known}
            ep = mind.episode(fx.name, fx.place)
            for i, (who, text) in enumerate(fx.turns):
                ep.add_turn(f"{fx.name}:{i}", who, text, extract._ts(fx.date, i))
            ep.add_recalled([m for m, k in ids.items() if k in fx.recalled], extract._ts(fx.date))
            ep.end(extract._ts(fx.date, len(fx.turns)))
            consolidate.draw_episode(mind, ep, watched)
            shown = {ids[m]: text for m, text in watched.shown.items() if m in ids}
            facts, barred = [], []
            for mid, content in mind.db.execute("SELECT id, content FROM memories ORDER BY id").fetchall():
                if mid in ids:
                    continue
                facts.append(content)
                by = mind.evidence(mid)[0]["source"]
                if said.kind(by) == said.SOMEONE:
                    barred += [[ids[m], len(facts)] for m in ids
                               if not (said.name(by) and evidence.said_only_by(mind, m, by))]
            number = {f: n for n, f in enumerate(facts, 1)}
            replaced = {k: number[mind.content(new)] for m, k in ids.items() if (new := mind.superseded_by(m)) is not None}
            return {"facts": facts, "shown": shown, "barred": barred, "drawer": replaced,
                    "draw_cost_usd": drawer.last.get("cost_usd")}
        finally:
            mind.close()


def message(fx: extract.Fixture, got: dict, step: str) -> tuple[str, list[str]]:
    """What the question is asked of, and the old memories in the order they're numbered."""
    keys = list(got["shown"])
    asked = still_message(fx.date, got["facts"], [(i, got["shown"][k]) for i, k in enumerate(keys, 1)])
    talk = "The conversation:\n" + "\n\n".join(f"{said.name(who) or who}: {text}" for who, text in fx.turns) + "\n\n"
    return (talk if step == "conversation" else "") + asked, keys


def ask(fx: extract.Fixture, got: dict, step: str, claude) -> dict:
    """The old memories this step would replace, each with the number of the fact that would replace it."""
    if not got["facts"] or not got["shown"]:
        return {"replaced": {}, "untrue_with_nothing_instead": [], "cost_usd": 0.0, "wall_s": 0.0}
    text, keys = message(fx, got, step)
    answer = claude.ask(SYSTEM, text, SCHEMA)
    replaced, bare = {}, []
    for m in answer["memories"]:
        if m["still_true"] or not 1 <= m["id"] <= len(keys):
            continue
        key = keys[m["id"] - 1]
        if not 1 <= m["instead"] <= len(got["facts"]):
            bare.append(key)
        elif [key, m["instead"]] not in got["barred"]:
            replaced[key] = m["instead"]
    return {"replaced": replaced, "untrue_with_nothing_instead": bare, "unanswered": len(keys) - len({m["id"] for m in answer["memories"]}),
            "cost_usd": claude.last.get("cost_usd") or 0.0, "wall_s": claude.last.get("wall_s") or 0.0}


def arms(row: dict) -> dict[str, dict[str, int]]:
    """What each arm would replace. Where the drawer and the question both replace one, the drawer's stands."""
    own = row["drawer"]
    if not row["steps"]:
        return {"drawer": own}
    steps = {s: row["steps"][s]["replaced"] for s in STEPS}
    return {"drawer": own, **steps, **{f"drawer+{s}": {**steps[s], **own} for s in STEPS}}


# -- Scoring --------------------------------------------------------------------------

def tells(old: str, new: str, model: str) -> bool:
    for attempt in range(TRIES):
        out = json.loads(_claude(["--output-format", "json", "--json-schema", PAIR_SCHEMA],
                                 f"The old memory: {old}\n\nThe newer one: {new}", model, PAIR_SYSTEM))
        if not out.get("is_error") and out.get("structured_output"):
            return bool(out["structured_output"]["tells"])
    raise RuntimeError(f"the judge didn't answer: {str(out)[:200]}")


def pairs(rows: list[dict], labels: dict) -> list[tuple[str, str]]:
    """Every old memory that is out of date and what some arm would put in its place, each pair once."""
    return sorted({(r["shown"][k], r["facts"][n - 1]) for r in rows for got in arms(r).values()
                   for k, n in got.items() if labels.get(r["name"], {}).get(k) == "outdated"})


def count(rows: list[dict], labels: dict, told: dict[tuple[str, str], bool], arm: str) -> dict:
    c = {"outdated": 0, "shown": 0, "replaced": 0, "by_the_right_fact": 0, "still": 0, "wrongly": 0, "unlabelled": 0}
    for r in rows:
        mine, got = labels.get(r["name"], {}), arms(r)[arm]
        for k, label in mine.items():
            c[label] += 1
            if label == "outdated":
                c["shown"] += k in r["shown"]
                if k in got:
                    c["replaced"] += 1
                    c["by_the_right_fact"] += told[(r["shown"][k], r["facts"][got[k] - 1])]
            else:
                c["wrongly"] += k in got
        c["unlabelled"] += sum(k not in mine for k in got)
    return c


def gap(rows: list[dict], labels: dict, told: dict, arm: str, of: str, out_of: str, times: int = 4000) -> dict:
    """An arm's rate less the drawer's on the same drawings, with a 95% interval from drawing the
    conversations again."""
    names = sorted({r["name"] for r in rows})
    per = {a: {n: count([r for r in rows if r["name"] == n], labels, told, a) for n in names} for a in (arm, "drawer")}

    def rate(a, chosen):
        total = sum(per[a][n][out_of] for n in chosen)
        return sum(per[a][n][of] for n in chosen) / total if total else None
    rng, seen = random.Random(0), []
    for _ in range(times):
        chosen = rng.choices(names, k=len(names))
        if (x := rate(arm, chosen)) is not None:
            seen.append(x - rate("drawer", chosen))
    seen.sort()
    return {"by": round(rate(arm, names) - rate("drawer", names), 3), "low": round(seen[int(len(seen) * .025)], 3),
            "high": round(seen[int(len(seen) * .975)], 3)}


def report(rows: list[dict], labels: dict, told: dict) -> dict:
    ok = [r for r in rows if not r.get("error")]
    out = {"conversations": len({r["name"] for r in rows}), "drawings": len(ok), "errors": len(rows) - len(ok), "arms": {}}
    steps = [s for s in STEPS if ok and s in ok[0]["steps"]]
    for arm in ARMS if steps else ARMS[:1]:
        out["arms"][arm] = count(ok, labels, told, arm)
        if arm != "drawer":
            out["arms"][arm]["more_found"] = gap(ok, labels, told, arm, "by_the_right_fact", "outdated")
            out["arms"][arm]["more_wrong"] = gap(ok, labels, told, arm, "wrongly", "still")
    out["drawing_cost_usd"] = round(sum(r["draw_cost_usd"] or 0 for r in ok), 4)
    out["steps"] = {s: {"cost_usd": round(sum(r["steps"][s]["cost_usd"] for r in ok), 4),
                        "seconds_median": surprise.median([r["steps"][s]["wall_s"] for r in ok]),
                        "unanswered": sum(r["steps"][s].get("unanswered", 0) for r in ok),
                        "untrue_with_nothing_instead": sum(len(r["steps"][s]["untrue_with_nothing_instead"]) for r in ok)} for s in steps}
    return out


# -- LongMemEval ----------------------------------------------------------------------

OUT_SYSTEM = """\
Two memories about a user, written down at different times. Say whether the later one shows that the \
older one is no longer true: it gives a newer or corrected value for the very same thing, or the two \
can't both be true now. It doesn't when they are about different things, or when the later one only adds \
to or repeats the older."""
OUT_SCHEMA = json.dumps({"type": "object", "required": ["no_longer_true"], "properties": {"no_longer_true": {"type": "boolean"}}})
STALE_SYSTEM = """\
You are given a question, its correct answer now, and numbered memories an agent takes to be true now. \
Give the numbers of those that, read alone, would give a different, out-of-date answer to the question. \
One that says plainly it was true at an earlier time, or doesn't bear on the question, is not one."""
STALE_SCHEMA = json.dumps({"type": "object", "required": ["stale"], "properties": {"stale": {"type": "array", "items": {"type": "integer"}}}})


def _judged(system: str, schema: str, prompt: str, model: str) -> dict:
    for _ in range(TRIES):
        out = json.loads(_claude(["--output-format", "json", "--json-schema", schema], prompt, model, system))
        if not out.get("is_error") and out.get("structured_output"):
            return out["structured_output"]
    raise RuntimeError(f"the judge didn't answer: {str(out)[:200]}")


def cmd_lme(args) -> int:
    """Each question's sessions are one person's, and the crowded mind takes them all for one user's, so
    a memory of one can replace another's: right on what the mind was told, and counted apart."""
    picked = extract._pick(["knowledge-update"], args.skip + args.questions)[args.skip:]
    drawer = Watched(DRAWERS[args.drawer](ClaudeCode(args.model)))
    path, manifest = extract._crowd_mind(picked, drawer, False, sample=args.sample)
    if drawer.counts:      # drawn now, and not read back from an earlier run
        manifest["shown"] = {"mean": round(sum(drawer.counts) / len(drawer.counts), 1), "most": max(drawer.counts)}
        path.with_suffix(".json").write_text(json.dumps(manifest, indent=1))
    mind = Mind(path, encode=embed.Encoder(), model_tag=embed.MODEL_TAG)
    try:
        session_of = {sid: i["question_id"] for i in picked for sid in i["haystack_session_ids"]}
        of = {}
        for mid, key in mind.db.execute("SELECT memory_id, turn_key FROM drawn_from"):
            of.setdefault(mid, set()).add(session_of[key.rsplit(":", 1)[0]])
        replaced = [(old, new, mind.content(old), mind.content(new)) for old, new in mind.db.execute(
            "SELECT id, superseded_by FROM memories WHERE superseded_by IS NOT NULL ORDER BY id").fetchall()]
        every = [t["name"] for t in mind.topics()]
        total = mind.db.execute("SELECT count(*) FROM memories").fetchone()[0]
        current = {i["question_id"]: [mind.content(m) for m in sorted(of) if i["question_id"] in of[m] and mind.current(m)] for i in picked}
        recalled = {i["question_id"]: extract._recalled(mind, i["question"], every) for i in picked}
    finally:
        mind.close()
    with concurrent.futures.ThreadPoolExecutor(args.workers) as pool:
        right = list(pool.map(lambda r: _judged(OUT_SYSTEM, OUT_SCHEMA, f"The older memory: {r[2]}\n\nThe later one: {r[3]}",
                                                args.judge_model)["no_longer_true"], replaced))
        stale = list(pool.map(lambda i: _judged(STALE_SYSTEM, STALE_SCHEMA, f"The question: {i['question']}\nThe correct answer now: {i['answer']}\n\n"
                                                "Memories:\n" + "\n".join(f"{n}. {c}" for n, c in enumerate(current[i["question_id"]], 1)),
                                                args.judge_model)["stale"] if current[i["question_id"]] else [], picked))
        answers = list(pool.map(lambda i: extract._answers(i, recalled[i["question_id"]], args.judge_model), picked))
    across = [not (of.get(o, set()) & of.get(n, set())) for o, n, *_ in replaced]
    result = {"questions": len(picked), "skipped": args.skip, "memories": total, "draw": {k: v for k, v in manifest.items() if k != "questions"},
              "replaced": len(replaced), "replaced_rightly": sum(right), "replaced_across_people": sum(across),
              "wrong_within_one_person": sum(not ok and not x for ok, x in zip(right, across)),
              "questions_with_a_stale_memory": sum(bool(x) for x in stale), "stale_memories": sum(map(len, stale)),
              "answered_from_recall": sum(a is True for a in answers), "errors": len(manifest["errors"]) + sum(isinstance(a, str) for a in answers)}
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / f"lme-{args.model}-{args.drawer}-{args.skip}-{args.sample}.json").write_text(json.dumps({**result, "replacements": [
        {"old": o, "new": n, "right": ok, "across_people": x} for (_, _, o, n), ok, x in zip(replaced, right, across)], "stale": {
        i["question_id"]: {"question": i["question"], "answer": i["answer"], "stale": [current[i["question_id"]][n - 1] for n in x if 0 < n <= len(current[i["question_id"]])]}
        for i, x in zip(picked, stale) if x}}, indent=1))
    print(json.dumps(result, indent=1))
    if args.log:
        with open(surprise.RESULTS, "a") as fh:
            fh.write(json.dumps({"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "kind": "replacing-lme",
                                 "drawer": args.model, "build": args.drawer, "judge_model": args.judge_model, **result}) + "\n")
    return 1 if result["errors"] else 0


# -- Running ---------------------------------------------------------------------------

def one(fx: extract.Fixture, run: int, model: str, encode, build: str) -> dict:
    error = None
    for _ in range(TRIES):
        try:
            got = draw(fx, DRAWERS[build](ClaudeCode(model)), encode)
            return {"name": fx.name, "run": run, **got,
                    "steps": {s: ask(fx, got, s, ClaudeCode(model)) for s in STEPS} if build == "one-call" else {}}
        except RuntimeError as e:
            error = str(e)
    return {"name": fx.name, "run": run, "error": error}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bench.replacing", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="do", required=True)
    p = sub.add_parser("sheet"); p.add_argument("out", type=Path)
    p = sub.add_parser("agree"); p.add_argument("first", type=Path); p.add_argument("second", type=Path)
    for name in ("run", "lme"):
        p = sub.add_parser(name); p.add_argument("out", type=Path)
        if name == "run":
            p.add_argument("-n", "--runs", type=int, default=3)
            p.add_argument("--names", default="")
        else:
            p.add_argument("-n", "--questions", type=int, default=40)
            p.add_argument("--skip", type=int, default=0, help="leave out this many questions from the start")
            p.add_argument("--sample", type=int, default=0, help="which drawing of the same sessions this is")
        p.add_argument("--drawer", choices=list(DRAWERS), default="one-call")
        p.add_argument("--model", default="haiku"); p.add_argument("--judge-model", default="sonnet")
        p.add_argument("--workers", type=int, default=8)
        p.add_argument("--log", action="store_true", help="append the result to bench/results.jsonl")
    args = ap.parse_args(argv)
    if args.do == "lme":
        return cmd_lme(args)
    fxs = fixtures()
    if args.do == "sheet":
        args.out.write_text(sheet(fxs))
        return 0
    if args.do == "agree":
        got = agree(json.loads(args.first.read_text()), json.loads(args.second.read_text()), fxs)
        LABELS.write_text(json.dumps(got, indent=1) + "\n")
        print(json.dumps({"agreement": got["agreement"], "left_out": got["left_out"]}, indent=1))
        return 0
    labels, encode = json.loads(LABELS.read_text())["labels"], embed.Encoder()
    args.out.mkdir(parents=True, exist_ok=True)

    def kept(job):      # one already done isn't done again, so a run that stopped can go on
        name, run = job
        path = args.out / f"{name}.{run}.json"
        if path.exists() and not (old := json.loads(path.read_text())).get("error"):
            return old
        row = one(fxs[name], run, args.model, encode, args.drawer)
        path.write_text(json.dumps(row, indent=1))
        print(name, run, row.get("error") or "done", file=sys.stderr, flush=True)
        return row
    with concurrent.futures.ThreadPoolExecutor(args.workers) as pool:
        rows = list(pool.map(kept, [(n, r) for r in range(args.runs) for n in (args.names.split(",") if args.names else fxs)]))
        asked = pairs([r for r in rows if not r.get("error")], labels)
        told = dict(zip(asked, pool.map(lambda p: tells(*p, args.judge_model), asked)))
    (args.out / "pairs.jsonl").write_text("".join(json.dumps([*p, t]) + "\n" for p, t in told.items()))
    result = report(rows, labels, told)
    print(json.dumps(result, indent=1))
    if args.log:
        with open(surprise.RESULTS, "a") as fh:
            fh.write(json.dumps({"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "kind": "replacing",
                                 "drawer": args.model, "prompt": DRAWERS[args.drawer](ClaudeCode(args.model)).prompt, "asked": getattr(DRAWERS[args.drawer], "question", SYSTEM),
                                 "judge_model": args.judge_model, "runs": args.runs, **result}) + "\n")
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
