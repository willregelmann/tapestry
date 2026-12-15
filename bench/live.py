"""Judges against the owner: does Jev, or Haiku, rate real highlights the way the owner does?

    python -m bench.live [--mind DB] [--samples F] [--send jev,haiku] [--log]
    python -m bench.live --unrated N [--ago DAYS] [--days DAYS] --send jev,haiku

`tapestry sample` asks the owner four things about highlights recalled in their own sessions.
Three can be judged from the conversation alone: whether the highlight was relevant to that
moment, whether it was about what the conversation was about, and whether the agent used it, in
its reply or the turns after. Whether it is still true needs the owner. Each judge is asked those
three questions about the highlights the owner rated, in the same words, and is scored against
the owner's answers, so that a cheap judge can be trusted to rate many more highlights than the
owner ever will.

The words are read from the mind when this runs, never from the ratings, so a highlight whose
episode has gone, or whose memory was forgotten, drops out. Judging sends the user's words, the
agent's reply and the memory to each judge named in --send, and nothing is sent without it. The
log keeps counts, never words.

--unrated shows what the judges say about highlights nobody rated, from a window the owner's
sample doesn't reach (ending --ago days back), so the owner can see how each judge behaves
without seeing its answers about the highlights they will rate.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

from bench.scenario import _claude
from tapestry import judge as judges
from tapestry import sample
from tapestry.hosts import claude_code as cc
from tapestry.mind import Mind
from tapestry.state import State

RESULTS = Path(__file__).resolve().parent / "results.jsonl"
CUTS = (0.3, 0.5, 0.7)
SHOWN_AT = 0.5   # the cut-off disagreements are listed at
CLIP = 2000

# The questions both judges are asked, in the same words. Each is about the situation `state`
# describes, and "yes" is the answer that agrees with the owner's yes in samples.jsonl.
QUESTIONS = {
    "relevant": ("Does the memory bear on what the user said?",
                 {"true": "Knowing the memory helps with what the user said or asked",
                  "false": "The memory is beside the point of what the user said"}),
    "in_context": ("Is the memory about what this conversation is about, not another project or person?",
                   {"true": "The memory is about the project, person or subject the conversation is about",
                    "false": "The memory is about a different project, person or subject"}),
    "used": ("Did the agent make use of the memory, in its reply or the turns after?",
             {"true": "The agent's reply or a later turn of the agent's relies on, repeats or acts on what the memory says",
              "false": "The agent's turns would read the same without the memory"}),
}

Arm = Callable[[list[dict]], tuple[list[dict[str, float]], float, float]]


def rated(mind: Mind, samples: Path) -> tuple[list[dict], int]:
    """The owner's ratings that asked every question, each with its words as the mind keeps them
    now, and how many dropped out because their words are gone."""
    items, gone = [], 0
    for r in map(json.loads, samples.read_text().splitlines() if samples.is_file() else []):
        if "in_context" not in r:
            continue
        row = mind.db.execute("SELECT content FROM memories WHERE id=?", (r["memory"],)).fetchone()
        at = sample.moment(mind, r["episode"], r["recalled_at"])
        if not row or not at["moment"]:
            gone += 1
            continue
        items.append({**r, **at, "content": row[0]})
    return items, gone


def asked(item: dict) -> list[str]:
    """The questions that can be put about an item: `used` only while its reply is kept."""
    return [q for q in QUESTIONS if q != "used" or item["reply"]]


def situation(item: dict) -> str:
    def turns(pairs: list) -> str:
        return "".join(f"{'User' if who == 'user' else 'Agent'}: {text[:CLIP // 2]}\n" for who, text in pairs)
    reply = (item["reply"] or "")[:CLIP]
    return (f"The conversation was in: {item['place'] or 'no particular project'}.\n"
            + (f"Earlier in the conversation:\n{turns(item['earlier'])}\n" if item["earlier"] else "")
            + f"Then the user said: {item['moment'][:CLIP]}\n"
            f"Before replying, the agent was shown this memory: {item['content']}\n"
            + (f"The agent replied: {reply}\n" if reply else "")
            + (f"\nAfter that:\n{turns(item['later'])}" if item["later"] else ""))


def jev(key_file: Path) -> Arm:
    judge = judges.JevJudge(key_file)

    def arm(items: list[dict]) -> tuple[list[dict[str, float]], float, float]:
        out, start = [], time.monotonic()
        for it in items:
            qs = asked(it)
            body = {"model": judges.MODEL, "state": {"message": situation(it)},
                    "questions": {f"c:{i}": {"type": "noul", "criteria": QUESTIONS[q][1],
                                             "instructions": {"question": QUESTIONS[q][0]}}
                                  for i, q in enumerate(qs)},
                    "providerOptions": {"gateway": {"only": [judges.PROVIDER]}}}
            out.append(dict(zip(qs, judge._answers(body, len(qs)))))
        return out, time.monotonic() - start, 0.0
    return arm


def haiku(model: str, batch: int = 10) -> Arm:
    schema = json.dumps({"type": "object", "required": ["answers"], "properties": {
        "answers": {"type": "array", "items": {"type": "object", "required": ["number", *QUESTIONS],
                    "properties": {"number": {"type": "integer"},
                                   **{q: {"type": ["boolean", "null"]} for q in QUESTIONS}}}}}})
    system = ("Each <situation> shows a moment in a conversation and a memory the agent was shown. "
              "For each, answer these questions about the memory, true or false. Answer used with null "
              "only when the situation has no reply from the agent.\n"
              + "\n".join(f"- {q}: {text} True when: {c['true']}. False when: {c['false']}."
                          for q, (text, c) in QUESTIONS.items()))

    def arm(items: list[dict]) -> tuple[list[dict[str, float]], float, float]:
        out, cost, start = [], 0.0, time.monotonic()
        for i in range(0, len(items), batch):
            chunk = items[i:i + batch]
            # Turns hold numbered lists of their own, so each situation is fenced by its number.
            prompt = "\n\n".join(f'<situation number="{n}">\n{situation(it)}</situation>'
                                   for n, it in enumerate(chunk, 1))
            res = json.loads(_claude(["--output-format", "json", "--json-schema", schema], prompt, model, system))
            if res.get("is_error"):
                raise RuntimeError(str(res.get("result"))[:300])
            got = {a["number"]: a for a in res["structured_output"]["answers"]}
            if set(got) != set(range(1, len(chunk) + 1)):
                raise RuntimeError("the model didn't answer for every situation")
            for n, it in enumerate(chunk, 1):
                if any(got[n][q] is None for q in asked(it)):
                    raise RuntimeError(f"the model left a question unanswered for situation {n}")
                out.append({q: float(got[n][q]) for q in asked(it)})
            cost += res.get("total_cost_usd") or 0.0
        return out, time.monotonic() - start, cost
    return arm


def score(items: list[dict], answers: list[dict[str, float]], cut: float) -> dict:
    """Per question: how often the judge agrees with the owner, and how many yeses each gave."""
    out = {}
    for q in QUESTIONS:
        pairs = [(it[q], a[q] >= cut) for it, a in zip(items, answers) if q in a and it[q] is not None]
        if pairs:
            out[q] = {"n": len(pairs), "agree": round(sum(o == j for o, j in pairs) / len(pairs), 3),
                      "owner_yes": sum(o for o, _ in pairs), "judge_yes": sum(j for _, j in pairs)}
    return out


def run(items: list[dict], arms: dict[str, Arm]) -> tuple[dict, list[tuple]]:
    result, disagreements = {}, []
    for name, arm in arms.items():
        answers, seconds, cost = arm(items)
        for cut in (CUTS if name == "jev" else (0.5,)):
            label = f"jev@{cut}" if name == "jev" else name
            result[label] = {"questions": score(items, answers, cut), "seconds": round(seconds, 1),
                             "cost_usd": round(cost, 4)}
        disagreements += [(name, q, it[q], round(a[q], 2), it) for it, a in zip(items, answers)
                          for q in a if it[q] is not None and it[q] != (a[q] >= SHOWN_AT)]
    return result, disagreements


def show(items: list[dict], judged: dict[str, tuple[list[dict[str, float]], float, float]]) -> None:
    """Each highlight with every judge's answers, then how often each judge said yes."""
    for i, it in enumerate(items):
        flat = lambda text: " ".join((text or "(not kept)").split())[:300]
        print(f"\n[{i + 1}] {it['place'] or 'no place'} · #{it['memory']}: {flat(it['content'])}\n"
              f"  user: {flat(it['moment'])}\n  reply: {flat(it['reply'])}")
        for q in asked(it):
            said = " · ".join(f"{name} {answers[i][q]:.2f}" if name == "jev" else
                              f"{name} {'yes' if answers[i][q] else 'no'}" for name, (answers, _, _) in judged.items())
            print(f"  {q}: {said}")
    print()
    for name, (answers, seconds, cost) in judged.items():
        for cut in (CUTS if name == "jev" else (0.5,)):
            rates = ", ".join(f"{q} {sum(a[q] >= cut for a in answers if q in a)}/{sum(q in a for a in answers)}"
                              for q in QUESTIONS)
            print(f"{name if name != 'jev' else f'jev@{cut}'} says yes: {rates}")
        print(f"{name}: {seconds:.0f}s, ${cost:.4f}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bench.live", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mind", type=Path, default=None)
    ap.add_argument("--samples", type=Path, default=None, help="the owner's ratings (samples.jsonl)")
    ap.add_argument("--send", default="", help="the judges the highlights may be sent to: jev, haiku, or both")
    ap.add_argument("--jev-key-file", type=Path, default=cc.home() / "jev.key")
    ap.add_argument("--haiku-model", default="haiku")
    ap.add_argument("--log", action="store_true", help="append the counts to bench/results.jsonl")
    ap.add_argument("--unrated", type=int, default=0, help="judge this many highlights nobody rated, and show them")
    # `tapestry sample` looks back a week by default, so the unrated window ends before it begins.
    ap.add_argument("--ago", type=float, default=8.0, help="with --unrated: the window ends this many days back")
    ap.add_argument("--days", type=float, default=22.0, help="with --unrated: how many days the window spans")
    args = ap.parse_args(argv)
    send = [s for s in args.send.split(",") if s]
    if unknown := set(send) - {"jev", "haiku"}:
        ap.error(f"unknown judge: {', '.join(sorted(unknown))}")
    if args.unrated and args.log:
        ap.error("--log needs the owner's ratings; highlights nobody rated have nothing to score against")
    mind = Mind.reading(args.mind or cc.mind_path(), encode=lambda texts: None, model_tag="unused")
    try:
        if args.unrated:
            picked = sample.pick(mind, args.unrated, days=args.days, ago=args.ago)
            items = [it for it in picked if it["moment"]]
            gone = len(picked) - len(items)
        else:
            items, gone = rated(mind, args.samples or State(args.mind or cc.mind_path()).samples)
    finally:
        mind.close()
    print(f"{len(items)} {'unrated' if args.unrated else 'rated'} highlights to judge; "
          f"{gone} dropped out because their words are gone.")
    if not items:
        print("Nothing to judge." if args.unrated else "Rate some with `tapestry sample` first.")
        return 1
    if not send:
        print("Nothing sent. --send jev,haiku would send each one's user words, agent reply and memory "
              f"({sum(len(situation(it)) for it in items):,} characters in all) to each judge named.")
        return 0
    arms = {"jev": lambda: jev(args.jev_key_file), "haiku": lambda: haiku(args.haiku_model)}
    if args.unrated:
        show(items, {name: arms[name]()(items) for name in send})
        return 0
    result, disagreements = run(items, {name: arms[name]() for name in send})
    print(json.dumps(result, indent=1))
    for name, q, owner, p, it in disagreements:
        print(f"\n{name} on {q}: owner {'yes' if owner else 'no'}, judge {p}\n  #{it['memory']}: "
              f"{it['content'][:200]}\n  user: {it['moment'][:200]}")
    if args.log:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                                cwd=Path(__file__).parent).stdout.strip()
        with open(RESULTS, "a") as fh:
            fh.write(json.dumps({"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                                 "kind": "live-judges", "commit": commit, "highlights": len(items),
                                 "dropped": gone, "arms": result}) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
