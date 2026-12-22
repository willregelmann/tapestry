"""What keeping a mind encrypted costs a server (tapestry.at_rest): the same mind, plain and encrypted.

    python -m bench.at_rest [--memories 1000 5000] [--prompts 40] [--rounds 5] [--log]

The memories are made up and their vectors are random, since only time is measured. Embedding the
prompt is left out: it is the same either way. The two minds take turns, so a busy machine slows both.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import random
import statistics
import tempfile
import time
from contextlib import closing
from pathlib import Path

import numpy as np

from tapestry import at_rest
from tapestry.mind import Mind

RESULTS = Path(__file__).parent / "results.jsonl"
DIM = 384
WORDS = ("atlas deploy garden rent bees vermont quarterly budget train thursday clinic invoice kitchen paint "
         "school cello review branch release server backup lease insurance recipe allergy flight passport").split()


def encode(texts: list[str]) -> np.ndarray:
    seeds = [int.from_bytes(hashlib.sha256(t.encode()).digest()[:8], "big") for t in texts]
    out = np.stack([np.random.default_rng(s).standard_normal(DIM).astype(np.float32) for s in seeds])
    return out / np.linalg.norm(out, axis=1, keepdims=True)


def timed(work) -> float:
    started = time.perf_counter()
    work()
    return (time.perf_counter() - started) * 1000


def measure(folder: Path, memories: int, prompts: int, rounds: int) -> dict:
    rng = random.Random(83)
    say = lambda n: " ".join(rng.choices(WORDS, k=n))
    path = folder / f"plain-{memories}.db"
    with closing(Mind(path, encode=encode, model_tag="random")) as mind, mind.transaction():
        for i in range(memories):
            mind.remember(f"Fact {i}: {say(12)}.", source="user", at=1.7e9 + i)
    secret, key = folder / f"encrypted-{memories}.db", at_rest.DataKey.new()
    encrypting = timed(lambda: at_rest.bring_in(path, secret, key))
    kinds = {"plain": (path, None), "encrypted": (secret, key)}
    took = {kind: {what: [] for what in ("open", "first_recall", "recall", "note")} for kind in kinds}
    asked = [say(6) for _ in range(prompts)]
    for r in range(rounds):
        for kind, (file, data_key) in kinds.items():
            t, opened = took[kind], []
            t["open"].append(timed(lambda: opened.append(Mind(file, encode=encode, model_tag="random", data_key=data_key))))
            with closing(opened[0]) as mind:
                t["first_recall"].append(timed(lambda: mind.recall(asked[0])))
                t["recall"] += [timed(lambda: mind.recall(p)) for p in asked[1:]]
                t["note"] += [timed(lambda: mind.remember(f"Later {r}-{i}: {say(12)}.", source="user")) for i in range(10)]
    return {"memories": memories, "file_mb": round(path.stat().st_size / 1e6, 1), "encrypting_ms": round(encrypting),
            **{kind: {what: {"median_ms": round(statistics.median(ms), 2), "most_ms": round(max(ms), 2)}
                      for what, ms in t.items()} for kind, t in took.items()}}


def main() -> None:
    ap = argparse.ArgumentParser(prog="bench.at_rest", description=__doc__.split("\n")[0])
    ap.add_argument("--memories", type=int, nargs="+", default=[1000, 5000])
    ap.add_argument("--prompts", type=int, default=40)
    ap.add_argument("--rounds", type=int, default=5)
    ap.add_argument("--log", action="store_true", help="append the result to bench/results.jsonl")
    a = ap.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        for n in a.memories:
            out = {"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "kind": "at-rest",
                   "prompts": a.prompts, "rounds": a.rounds, **measure(Path(folder), n, a.prompts, a.rounds)}
            print(json.dumps(out))
            if a.log:
                with open(RESULTS, "a") as f:
                    f.write(json.dumps(out) + "\n")


if __name__ == "__main__":
    main()
