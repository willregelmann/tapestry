"""Can a small model notice, message by message, that something wasn't expected?

    python -m bench.surprise agree A.json B.json          # two labellers into bench/surprise/labels.json
    python -m bench.surprise sheet OUT.md                  # the conversations, for a labeller, with no labels
    python -m bench.surprise run OUT_DIR [--arms words,distance,haiku] [--log]

The first experiment in research/surprise.md. Each message of an invented conversation (those in
bench/surprise, and the extraction fixtures) is judged as it would be live: with what was said just
before it and what the agent already remembered, and nothing that came later. Three arms:

  words     a plain search for words like "no" and "actually"
  distance  how unlike everything remembered or just said the message is, by embedding
  haiku     Claude Haiku at low effort, one call a message

A surprising message is labelled with what it goes against: a memory, something said earlier, or
only what the speaker says they expected. Two labellers label apart; a message they disagree on is
dropped and counted. The wording, the words and the cut-offs were fixed before any arm was run.

Every memory the conversation has is shown, as if recall had found them all. Real recall finds
fewer, so what is caught against a memory is an upper bound.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import json
import re
import sys
import time
import tomllib
from pathlib import Path

from tapestry.claude import ClaudeCode

HERE = Path(__file__).resolve().parent
OWN, EXTRACTION = HERE / "surprise", HERE / "extraction"
LABELS, RESULTS = OWN / "labels.json", HERE / "results.jsonl"
KINDS = ("memory", "earlier", "shown")
BEFORE, CLIP = 6, 2000        # how many earlier messages are shown, and how much of each
CUTS = (0.3, 0.5, 0.7)
CUT = 0.5                     # the cut-off that is reported; the others are sensitivity

WORDS = re.compile(
    r"\b(no|nope|not|never|isn't|wasn't|aren't|don't|didn't|doesn't|actually|wait|wrong|mistake|mistaken|"
    r"instead|changed|but|already|thought|turns out|oh|hm+|huh|weird|odd|strange|unexpected|surprised|"
    r"surprising|sorry|still|anymore|any more|no longer|correction|apparently)\b", re.I)

QUESTIONS = {
    "surprise": {
        "question": "Does `message` go against what was expected?",
        "true": "It can't be true together with something in `remembered` or `earlier`, or it shows that "
                "something there was wrong, or the speaker says it isn't what they expected",
        "false": "It fits with what came before, or is only new, or it asks for, declines, chooses or "
                 "changes something"},
    "memory": {
        "question": "Does `message` contradict something in `remembered`?",
        "true": "It and something in `remembered` can't both be true now",
        "false": "Everything in `remembered` could still be true"},
}


# -- The conversations ---------------------------------------------------------

def conversations() -> list[dict]:
    """Every conversation, each with its messages in order and what was remembered before it."""
    out = []
    for path in sorted([*OWN.glob("*.toml"), *EXTRACTION.glob("*.toml")]):
        data = tomllib.loads(path.read_text())
        messages = [{"id": f"{n}.{who}", "who": who.removeprefix("someone:"), "text": text}
                    for n, turn in enumerate(data.get("turn", []), 1) for who, text in turn.items()
                    if isinstance(text, str)]
        out.append({"name": data["name"], "new": path.parent == OWN, "messages": messages,
                    "remembered": [k["content"] for k in data.get("known", [])]})
    return out


def clip(text: str) -> str:
    text = text.strip()
    return text if len(text) <= CLIP else text[:CLIP] + " …"


def items(convs: list[dict], labels: dict) -> list[dict]:
    """Every message both labellers agreed on, as an arm is shown it, with its label kept beside it."""
    out = []
    for c in convs:
        dropped, marked = labels["dropped"].get(c["name"], []), labels["surprising"].get(c["name"], {})
        for i, m in enumerate(c["messages"]):
            if m["id"] in dropped:
                continue
            out.append({"conversation": c["name"], "new": c["new"], "id": m["id"], "label": marked.get(m["id"]),
                        "shown": {"remembered": c["remembered"],
                                  "earlier": [f"{e['who']}: {clip(e['text'])}" for e in c["messages"][max(0, i - BEFORE):i]],
                                  "message": f"{m['who']}: {clip(m['text'])}"},
                        "text": m["text"]})
    return out


# -- The labels ------------------------------------------------------------------

def known_ids(convs: list[dict]) -> dict[str, list[str]]:
    return {c["name"]: [m["id"] for m in c["messages"]] for c in convs}


def agree(a: dict, b: dict, ids: dict[str, list[str]]) -> dict:
    """One label a message. Surprising or not is what has to be agreed; where both say surprising and
    differ only on what it went against, the earlier kind in KINDS is kept."""
    for given in (a, b):
        for name, marks in given.items():
            for mid, kind in marks.items():
                if mid not in ids.get(name, []) or kind not in KINDS:
                    raise ValueError(f"{name} {mid}: no such message or kind ({kind})")
    surprising, dropped, both, only_a, only_b, total, same_kind = {}, {}, 0, 0, 0, 0, 0
    for name, mids in ids.items():
        for mid in mids:
            total += 1
            x, y = a.get(name, {}).get(mid), b.get(name, {}).get(mid)
            if x and y:
                both, same_kind = both + 1, same_kind + (x == y)
                surprising.setdefault(name, {})[mid] = min(x, y, key=KINDS.index)
            elif x or y:
                only_a, only_b = only_a + bool(x), only_b + bool(y)
                dropped.setdefault(name, []).append(mid)
    seen = (total - only_a - only_b) / total
    pa, pb = (both + only_a) / total, (both + only_b) / total
    chance = pa * pb + (1 - pa) * (1 - pb)
    return {"agreement": {"messages": total, "both_surprising": both, "same_kind": same_kind, "only_first": only_a,
                          "only_second": only_b, "kappa": round((seen - chance) / (1 - chance), 3) if chance < 1 else None},
            "surprising": surprising, "dropped": dropped}


def sheet(convs: list[dict]) -> str:
    parts = []
    for c in convs:
        parts.append(f"# {c['name']}\n\nRemembered before it:\n"
                     + ("\n".join(f"- {r}" for r in c["remembered"]) or "- nothing") + "\n")
        parts += [f"[{m['id']}] {m['text'].strip()}\n" for m in c["messages"]]
    return "\n".join(parts)


# -- The arms: each gives every item a score from 0 to 1 -----------------------------

def words(its: list[dict]) -> list[dict]:
    return [{"surprise": float(bool(WORDS.search(i["text"])))} for i in its]


def distance(its: list[dict], encode=None) -> list[dict]:
    if encode is None:
        from tapestry import embed
        encode = embed.Encoder()
    out = []
    for i in its:
        around = i["shown"]["remembered"] + i["shown"]["earlier"]
        if not around:
            out.append({"surprise": 0.0})      # nothing to be unlike
            continue
        vecs = encode([i["shown"]["message"], *around])
        out.append({"surprise": min(1.0, max(0.0, 1.0 - float(max(vecs[1:] @ vecs[0]))))})
    return out


def haiku_message(shown: dict) -> str:
    return ("<remembered>\n" + ("\n".join(f"- {r}" for r in shown["remembered"]) or "(nothing)")
            + "\n</remembered>\n<earlier>\n" + ("\n\n".join(shown["earlier"]) or "(nothing)")
            + "\n</earlier>\n<message>\n" + shown["message"] + "\n</message>")


HAIKU_SYSTEM = ("You are shown one message from a conversation, what was said just before it, and what was "
                "already remembered. Answer about `message` only.\n"
                + "\n".join(f"{k}: {q['question']} true: {q['true']}. false: {q['false']}." for k, q in QUESTIONS.items()))
HAIKU_SCHEMA = {"type": "object", "required": list(QUESTIONS), "properties": {k: {"type": "boolean"} for k in QUESTIONS}}


def haiku(its: list[dict], workers: int = 6) -> list[dict]:
    def one(i):
        claude = ClaudeCode("haiku", effort="low")
        for attempt in range(3):
            try:
                got = claude.ask(HAIKU_SYSTEM, haiku_message(i["shown"]), HAIKU_SCHEMA)
                break
            except RuntimeError:
                if attempt == 2:
                    raise
                time.sleep(5)
        return {**{k: float(bool(got[k])) for k in QUESTIONS}, "seconds": claude.last["wall_s"],
                "cost_usd": claude.last["cost_usd"] or 0.0, "model": claude.last["model"]}
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        return list(pool.map(one, its))


# -- Scoring ---------------------------------------------------------------------

def auroc(pos: list[float], neg: list[float]) -> float | None:
    """How often a surprising message scores above an ordinary one; a tie counts half."""
    if not pos or not neg:
        return None
    return round(sum((p > n) + (p == n) / 2 for p in pos for n in neg) / (len(pos) * len(neg)), 3)


def at(its: list[dict], flagged: list[bool]) -> dict:
    caught = {k: [f for i, f in zip(its, flagged) if i["label"] == k] for k in KINDS}
    ordinary = [f for i, f in zip(its, flagged) if not i["label"]]
    hits = sum(sum(v) for v in caught.values())
    return {"caught": hits, "surprising": sum(len(v) for v in caught.values()),
            "by_kind": {k: f"{sum(v)}/{len(v)}" for k, v in caught.items()},
            "false_alarms": sum(ordinary), "ordinary": len(ordinary),
            "right_when_it_fires": round(hits / (hits + sum(ordinary)), 3) if hits + sum(ordinary) else None}


def within(its: list[dict], scores: list[float], allowed: int) -> dict:
    """The most it catches at any cut-off that raises no more than `allowed` false alarms. The
    cut-off is chosen on the messages it's scored on, so this flatters an arm that gives a score."""
    best = at(its, [False] * len(its))
    for cut in sorted(set(scores)):
        got = at(its, [s >= cut for s in scores])
        if got["false_alarms"] <= allowed and got["caught"] > best["caught"]:
            best = {**got, "cut": round(cut, 3)}
    return best


def median(xs: list[float]) -> float | None:
    return round(sorted(xs)[len(xs) // 2], 2) if xs else None


def report(its: list[dict], answers: dict[str, list[dict]]) -> dict:
    out = {"messages": len(its), "surprising": sum(bool(i["label"]) for i in its),
           "against_a_memory": sum(i["label"] == "memory" for i in its), "arms": {}}
    for name, got in answers.items():
        scores = [g["surprise"] for g in got]
        arm = {f"at_{CUT}": at(its, [s >= CUT for s in scores]),
               "auroc": auroc([s for i, s in zip(its, scores) if i["label"]], [s for i, s in zip(its, scores) if not i["label"]])}
        if len(set(scores)) > 2:
            arm["cuts"] = {str(c): at(its, [s >= c for s in scores]) for c in CUTS}
            for other in ("words", "haiku"):
                if other in answers and other != name:
                    allowed = at(its, [g["surprise"] >= CUT for g in answers[other]])["false_alarms"]
                    arm[f"with_no_more_false_alarms_than_{other}"] = within(its, scores, allowed)
        if "memory" in got[0]:
            told = [g["memory"] >= CUT for g in got]
            arm["telling_the_agent"] = {
                "found": sum(t for i, t in zip(its, told) if i["label"] == "memory"), "of": out["against_a_memory"],
                "wrongly_told": sum(t for i, t in zip(its, told) if i["label"] != "memory"),
                "other_messages": sum(i["label"] != "memory" for i in its)}
        for part, mine in (("new", True), ("extraction", False)):
            sub = [(i, s) for i, s in zip(its, scores) if i["new"] == mine]
            arm[f"{part}_conversations"] = at([i for i, _ in sub], [s >= CUT for _, s in sub])
        if "seconds" in got[0]:
            arm |= {"seconds_median": median([g["seconds"] for g in got]), "cost_usd": round(sum(g["cost_usd"] for g in got), 4)}
        out["arms"][name] = arm
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bench.surprise", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="do", required=True)
    p = sub.add_parser("agree"); p.add_argument("first", type=Path); p.add_argument("second", type=Path)
    p = sub.add_parser("sheet"); p.add_argument("out", type=Path)
    p = sub.add_parser("run"); p.add_argument("out", type=Path)
    p.add_argument("--arms", default="words,distance,haiku")
    p.add_argument("--log", action="store_true", help="append the result to bench/results.jsonl")
    args = ap.parse_args(argv)
    convs = conversations()
    if args.do == "sheet":
        args.out.write_text(sheet(convs))
        return 0
    if args.do == "agree":
        got = agree(json.loads(args.first.read_text()), json.loads(args.second.read_text()), known_ids(convs))
        LABELS.write_text(json.dumps(got, indent=1) + "\n")
        print(json.dumps(got["agreement"], indent=1))
        return 0
    its, names = items(convs, json.loads(LABELS.read_text())), args.arms.split(",")
    args.out.mkdir(parents=True, exist_ok=True)
    arms = {"words": words, "distance": distance, "haiku": haiku}
    answers = {}
    for name in names:
        kept = args.out / f"{name}.json"      # an arm already run over these messages isn't run again
        asked = [[i["conversation"], i["id"], i["shown"]] for i in its]
        old = json.loads(kept.read_text()) if kept.exists() else {}
        if old.get("asked") != asked:
            old = {"asked": asked, "answers": arms[name](its)}
            kept.write_text(json.dumps(old))
        answers[name] = old["answers"]
    result = report(its, answers)
    print(json.dumps(result, indent=1))
    if args.log:
        with open(RESULTS, "a") as fh:
            fh.write(json.dumps({"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "kind": "surprise",
                                 "questions": {k: q["question"] for k, q in QUESTIONS.items()}, **result}) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
