"""Does noticing surprise change what is drawn from a conversation, and for the better?

    python -m bench.moments marks HAIKU.json             # what Haiku marked (bench.surprise run) into bench/surprise/marks.json
    python -m bench.moments run OUT_DIR [-n RUNS] [--arms quiet,around,...] [--log]

The third experiment in research/surprise.md, and a test of the rule that nothing is drawn from an
exchange still in progress (docs/interfaces/JOBS.md). The same conversations, through the same drawer
and the same checks as in production, differing only in when the drawer is called and what it reads:

  quiet      the whole exchange, once it goes quiet: what Tapestry does
  around     each surprising moment, once it settles, while the exchange goes on; then the whole
             exchange once it goes quiet
  parts      everything up to the point where each moment settles, and the rest at the end: every
             message is read once
  ended      the exchange ends just before each surprising moment, which opens the next one
  elsewhere  like around, with as many moments as long, put anywhere: is it surprise that helps,
             or only another look?

The moments are what Haiku really marked in the first experiment, false alarms and misses included. A
moment opens at a mark, takes in every mark that comes before it settles, and settles after SETTLE
messages with no mark. One still unsettled when the conversation stops is left to the quiet drawing.
SETTLE, the arms and the scores were fixed before any arm was run.

What is scored is what the mind holds at the end: a memory that a later drawing replaced is counted
as `replaced_early`, and not held against the arm. Only conversations with a moment that settled are
used: in any other, `quiet`, `around`, `parts` and `elsewhere` are the same drawing.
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
from tapestry import consolidate, draw as drawing, embed, episode
from tapestry.claude import ClaudeCode
from tapestry.mind import Mind

MARKS = surprise.OWN / "marks.json"
ARMS = ("quiet", "around", "parts", "ended", "elsewhere")
SETTLE = 4        # messages without a mark before a moment is over, and how many before it are read with it
TRIES = 3


# -- Where the moments are ---------------------------------------------------------

def moments(marks: list[int], total: int) -> list[tuple[int, int, bool]]:
    """Marked messages gathered into moments: the first mark, the last, and whether it settled before
    the conversation of `total` messages stopped."""
    out: list[list[int]] = []
    for i in sorted(marks):
        if out and i - out[-1][1] <= SETTLE:
            out[-1][1] = i
        else:
            out.append([i, i])
    return [(a, b, b + SETTLE < total - 1) for a, b in out]


def looks(arm: str, marks: list[int], total: int, seed: str = "") -> list[tuple[int, int, bool]]:
    """What the drawer reads, in order: (first message, last message, whether these are now drawn and
    never read again). The last look always reaches the end."""
    found = moments(marks, total)
    settled = [(a, b) for a, b, over in found if over]
    if arm == "elsewhere":
        rng = random.Random(f"{seed}:{total}:{marks}")
        settled = sorted((a, a + b - first) for first, b in settled
                         for a in [rng.randrange(0, total - 1 - SETTLE - (b - first))])
    if arm == "quiet":
        cuts = []
    elif arm in ("around", "elsewhere"):
        return [(max(0, a - SETTLE), b + SETTLE, False) for a, b in settled] + [(0, total - 1, True)]
    elif arm == "parts":
        cuts = [b + SETTLE + 1 for _, b in settled]
    elif arm == "ended":
        cuts = [a for a, _, _ in found if a > 0]
    else:
        raise ValueError(f"no arm {arm!r}")
    edges = [0, *cuts, total]
    return [(a, b - 1, True) for a, b in zip(edges, edges[1:])]


# -- Drawing ------------------------------------------------------------------------

class Looking:
    """An episode, as a drawing sees it that reads only these turns of it."""

    def __init__(self, ep: episode.Episode, turns: list[dict], drawn: bool) -> None:
        self._ep, self._turns, self._drawn = ep, turns, drawn

    def __getattr__(self, name):
        return getattr(self._ep, name)

    def settled(self):
        return [self._turns]

    def mark_drawn(self, through: int) -> None:
        if self._drawn:
            self._ep.mark_drawn(through)


def draw(fx: extract.Fixture, reads: list[tuple[int, int, bool]], drawer, encode) -> dict:
    """The conversation drawn by these looks, each made before anything after it has been said.
    Returns what the mind holds at the end, as bench.extract.score takes it."""
    with tempfile.TemporaryDirectory(prefix="tapestry-moments-") as tmp:
        mind = Mind(Path(tmp) / "mind.db", encode=encode, model_tag=embed.MODEL_TAG)
        try:
            for t in fx.topics:
                mind.topic(t["name"], t.get("description", ""))
            known = {k["id"]: mind.remember(k["content"], source=k.get("said_by", "user"),
                                            topics=k.get("topics", []), at=extract._ts(fx.date) - 86400 * 30) for k in fx.known}
            ep = mind.episode(fx.name, fx.place)
            said, spent = 0, []
            for first, last, drawn in reads:
                for i in range(said, last + 1):
                    who, text = fx.turns[i]
                    ep.add_turn(f"{fx.name}:{i}", who, text, extract._ts(fx.date, i))
                    # In mind all through it, so a look at the middle is told of them too.
                    ep.add_recalled([known[r] for r in fx.recalled], extract._ts(fx.date, i))
                said = max(said, last + 1)
                consolidate.draw_episode(mind, Looking(ep, ep.turns()[first:last + 1], drawn), drawer)
                spent.append(drawer.last)
            if ep.drawn_through != ep.turns()[-1]["seq"]:
                raise RuntimeError(f"{fx.name}: the looks left turns undrawn")

            def now(mid: int) -> int:
                while (newer := mind.superseded_by(mid)) is not None:
                    mid = newer
                return mid
            ids = [i for i, in mind.db.execute("SELECT id FROM memories ORDER BY id") if i not in known.values()]
            facts = []
            for mid in ids:
                if mind.superseded_by(mid) is not None:
                    continue
                ev = mind.evidence(mid)
                facts.append({"id": mid, "content": mind.content(mid), "said_by": ev[0]["source"],
                              "topics": sorted(e["note"] for e in ev if e["kind"] == "file") or ["general"],
                              "replaces": [k for k, kid in known.items() if kid != mid and now(kid) == mid]})
            return {"facts": facts, "superseded": [k for k, kid in known.items() if now(kid) != kid],
                    "replaced_early": [mind.content(i) for i in ids if mind.superseded_by(i) is not None],
                    "looks": len(reads), "cost_usd": sum(s.get("cost_usd") or 0 for s in spent)}
        finally:
            mind.close()


# -- Scoring -----------------------------------------------------------------------

def surprising(fx: extract.Fixture, labelled: dict[str, str]) -> list[str]:
    """The expected facts that rest on a message labelled surprising, by the judge's letters."""
    return [chr(65 + i) for i, e in enumerate(fx.expect) if set(e.get("from", [])) & set(labelled)]


def tally(fx: extract.Fixture, got: dict, verdict: dict, labelled: dict[str, str]) -> dict:
    s = extract.score(fx, got, verdict)
    if s.get("error"):
        return {"error": s["error"]}
    about = surprising(fx, labelled)
    states = [d["states"] for d in s["drawn"] if d["states"]]
    return {"expected": s["expected"], "found": s["found"], "about": len(about),
            "about_found": sum(bool(verdict["expected"][l]) for l in about),
            "facts": s["facts"], "supported": s["supported"], "repeats": len(states) - len(set(states)),
            "forbidden": len(s["forbidden"]), "must_not": len(fx.must_not),
            "replace_ok": s["replace_ok"], "replace_n": s["replace_n"], "kept": s["kept"], "keep_n": s["keep_n"],
            "replaced_early": len(got["replaced_early"]), "looks": got["looks"], "cost_usd": got["cost_usd"],
            "missed": s["missed"], "stated": s["forbidden"], "unsupported": s["unsupported"]}


# What an arm is compared on: how many of what there was, and whether more is better.
RATES = {"recall": ("found", "expected"), "recall_about_surprise": ("about_found", "about"),
         "supported": ("supported", "facts"), "forbidden": ("forbidden", "must_not"),
         "replaced": ("replace_ok", "replace_n"), "kept": ("kept", "keep_n")}


def rate(rows: list[dict], of: str) -> float | None:
    a, b = RATES[of]
    total = sum(r[b] for r in rows)
    return sum(r[a] for r in rows) / total if total else None


def apart(mine: dict[str, list[dict]], theirs: dict[str, list[dict]], of: str, times: int = 4000) -> dict | None:
    """How far one arm is from another on the conversations both were scored on, with a 95% interval
    from drawing the conversations again: they are what varies, not the runs of each."""
    names = sorted(set(mine) & set(theirs))
    gap = lambda chosen: [rate([r for n in chosen for r in side[n]], of) for side in (mine, theirs)]
    a, b = gap(names) if names else (None, None)
    if a is None or b is None:
        return None
    rng, seen = random.Random(0), []
    for _ in range(times):
        x, y = gap(rng.choices(names, k=len(names)))
        if x is not None and y is not None:
            seen.append(x - y)
    seen.sort()
    return {"by": round(a - b, 3), "low": round(seen[int(len(seen) * .025)], 3), "high": round(seen[int(len(seen) * .975)], 3)}


def report(rows: list[dict]) -> dict:
    ok = [r for r in rows if not r.get("error")]
    by = {arm: {} for arm in dict.fromkeys(r["arm"] for r in rows)}
    for r in ok:
        by[r["arm"]].setdefault(r["name"], []).append(r)
    out = {"conversations": len({r["name"] for r in rows}), "errors": len(rows) - len(ok), "arms": {}, "against": {}}
    for arm, named in by.items():
        mine = [r for rs in named.values() for r in rs]
        total = lambda k: sum(r[k] for r in mine)
        out["arms"][arm] = {"scored": len(mine), **{k: None if (v := rate(mine, k)) is None else round(v, 3) for k in RATES},
                            **{k: total(k) for k in ("forbidden", "facts", "repeats", "replaced_early", "looks") if k != "forbidden"},
                            "forbidden_count": total("forbidden"), "cost_usd": round(total("cost_usd"), 4)}
    for other in ("quiet", "elsewhere"):
        for arm in by:
            if other in by and arm != other:
                out["against"][f"{arm} - {other}"] = {k: apart(by[arm], by[other], k) for k in RATES}
    return out


# -- Running -----------------------------------------------------------------------

def fixtures() -> dict[str, tuple[extract.Fixture, list[str]]]:
    """Every conversation, with the ids of its messages in order."""
    paths = {p.stem: p for d in (surprise.OWN, surprise.EXTRACTION) for p in d.glob("*.toml")}
    return {c["name"]: (extract.load(paths[c["name"]]), [m["id"] for m in c["messages"]]) for c in surprise.conversations()}


def one(job: dict, fx, ids, marks, labelled, model, judge_model, encode) -> dict:
    reads = looks(job["arm"], [ids.index(m) for m in marks], len(ids), f"{fx.name}:{job['run']}")
    error = None
    for _ in range(TRIES):
        try:
            got = draw(fx, reads, drawing.Drawer(ClaudeCode(model)), encode)
            break
        except RuntimeError as e:
            error = f"drawing: {e}"
    else:
        return {**job, "error": error}
    for _ in range(TRIES):      # the judge isn't told which arm it reads
        s = tally(fx, got, extract.judge(fx, got, judge_model), labelled)
        if not s.get("error"):
            break
    return {**job, "reads": reads, "drawn": [f["content"] for f in got["facts"]], "early": got["replaced_early"], **s}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bench.moments", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="do", required=True)
    p = sub.add_parser("marks"); p.add_argument("haiku", type=Path)
    p = sub.add_parser("run"); p.add_argument("out", type=Path)
    p.add_argument("-n", "--runs", type=int, default=3)
    p.add_argument("--arms", default=",".join(ARMS))
    p.add_argument("--names", default="", help="only these conversations")
    p.add_argument("--model", default="haiku"); p.add_argument("--judge-model", default="sonnet")
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--log", action="store_true", help="append the result to bench/results.jsonl")
    args = ap.parse_args(argv)
    if args.do == "marks":
        kept, marks = json.loads(args.haiku.read_text()), {}
        for (name, mid, _), got in zip(kept["asked"], kept["answers"]):
            if got["surprise"] >= surprise.CUT:
                marks.setdefault(name, []).append(mid)
        MARKS.write_text(json.dumps(marks, indent=1) + "\n")
        return 0
    marks, labels, every = json.loads(MARKS.read_text()), json.loads(surprise.LABELS.read_text()), fixtures()
    names = args.names.split(",") if args.names else [
        n for n in sorted(marks) if any(over for *_, over in moments([every[n][1].index(i) for i in marks[n]], len(every[n][1])))]
    jobs = [{"name": n, "arm": a, "run": r} for r in range(args.runs) for n in names for a in args.arms.split(",")]
    args.out.mkdir(parents=True, exist_ok=True)
    encode = embed.Encoder()

    def kept(job):      # one already done isn't done again, so a run that stopped can go on
        path = args.out / f"{job['name']}.{job['arm']}.{job['run']}.json"
        if path.exists() and not (old := json.loads(path.read_text())).get("error"):
            return old
        fx, ids = every[job["name"]]
        row = one(job, fx, ids, marks[job["name"]], labels["surprising"].get(job["name"], {}), args.model, args.judge_model, encode)
        path.write_text(json.dumps(row, indent=1))
        print(job["name"], job["arm"], job["run"], row.get("error") or f"{row['found']}/{row['expected']}", file=sys.stderr, flush=True)
        return row
    with concurrent.futures.ThreadPoolExecutor(args.workers) as pool:
        rows = list(pool.map(kept, jobs))
    result = report(rows)
    print(json.dumps(result, indent=1))
    if args.log:
        with open(surprise.RESULTS, "a") as fh:
            fh.write(json.dumps({"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "kind": "moments",
                                 "drawer": args.model, "prompt": drawing.Drawer(ClaudeCode(args.model)).prompt,
                                 "judge_model": args.judge_model, "runs": args.runs, "settle": SETTLE, **result}) + "\n")
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
