"""How long recall takes on minds of several sizes, apart from the embedding model (docs/capabilities/RECALL.md).

    python -m bench.speed [--sizes 3000,10000] [--of LABEL] [--log]

Each mind is made up and kept in a temporary folder: two thirds of its memories filed over 20 topics,
with one opened. A stand-in encoder gives every text a random direction near a common one, so about
one memory in twelve clears the match floor, and its time isn't in the figures. `first` is a prompt in a
process that has just opened the mind, as a hook that runs once is; `later` is one after others, with a
turn written to the mind in between, as in a server; `heard` is three things said at once.
Milliseconds, the median of REPEATS.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

from bench import extract
from tapestry import evidence, memory, recall
from tapestry.mind import Mind

SIZES = "3000,10000,50000,100000"
DIM, TOPICS, NEAR, REPEATS = 384, 20, 0.3, 7
PROMPT = "what did we decide about thing 5 that week"


def _directions(n: int, seed: int) -> np.ndarray:
    v = np.random.default_rng(seed).standard_normal((n, DIM), dtype=np.float32)
    v /= np.linalg.norm(v, axis=1, keepdims=True)
    v[:, 0] += NEAR
    return v / np.linalg.norm(v, axis=1, keepdims=True)


def encode(texts: list[str]) -> np.ndarray:
    return np.vstack([_directions(1, int(hashlib.sha256(t.encode()).hexdigest()[:8], 16)) for t in texts])


def build(path: Path, n: int) -> None:
    mind = Mind(path, encode=encode, model_tag="made-up")
    with mind.transaction():
        topics = [mind.topic(f"topic-{t}", "Made up.") for t in range(TOPICS)]
        for i, v in enumerate(_directions(n, 0)):
            m = memory.add(mind, f"Fact {i}: thing {i % 97} was decided in week {i % 53}, and this says why.",
                           key=str(i), at=1.7e9 + i, vector=v, volatility=None)
            evidence.add(mind, m, "observe", "user", ts=1.7e9 + i)
            if i % 3:
                mind.db.execute("INSERT INTO memory_topics VALUES (?, ?)", (m, topics[i % TOPICS]))
    mind.close()


def _ms(ask, before=lambda i: None) -> float:
    took = []
    for i in range(REPEATS):
        before(i)
        start = time.perf_counter()
        ask()
        took.append((time.perf_counter() - start) * 1000)
    return round(statistics.median(took), 1)


def measure(path: Path) -> dict:
    opened = ["topic-1"]
    minds: list[Mind] = []

    def reopen(_):
        while minds:
            minds.pop().close()
        minds.append(Mind(path, encode=encode, model_tag="made-up"))

    first = _ms(lambda: recall.before_turn(minds[0], PROMPT, opened), reopen)
    mind = minds[0]
    said = lambda i: mind.episode("s").add_turn(f"{time.time()}", "user", f"Turn {i}.", None)
    out = {"first": first,
           "later": _ms(lambda: recall.before_turn(mind, PROMPT, opened), said),
           "search": _ms(lambda: recall.search(mind, PROMPT, topics=opened), said),
           "heard": _ms(lambda: recall.heard(mind, [f"{PROMPT} {i}" for i in range(3)], opened), said)}
    mind.close()
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bench.speed", description=__doc__.split("\n")[0])
    ap.add_argument("--sizes", default=SIZES)
    ap.add_argument("--of", default="", help="what is measured, such as before or after a change, for the log")
    ap.add_argument("--log", action="store_true", help="append the result to bench/results.jsonl")
    args = ap.parse_args(argv)
    result = {"of": args.of, "ms": {}}
    with tempfile.TemporaryDirectory(prefix="tapestry-speed-") as tmp:
        for n in map(int, args.sizes.split(",")):
            build(Path(tmp) / f"{n}.db", n)
            result["ms"][n] = measure(Path(tmp) / f"{n}.db")
            print(n, json.dumps(result["ms"][n]), flush=True)
    if args.log:
        with open(extract.RESULTS, "a") as fh:
            fh.write(json.dumps({"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                                 "kind": "speed", **result}) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
