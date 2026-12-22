"""Encoders: other embedding models in place of the one in use (tapestry.embed.MODEL).

    python -m bench.encoders [--models DIR] fetch NAME...            # download, checking each file's sha256
    python -m bench.encoders [--log] calibrate [NAME...]             # each model's cut-offs, by one method
    python -m bench.encoders [--log] [--threads N] cost NAME         # size, memory and time, on an idle machine
    python -m bench.encoders with NAME later|run [ARGS...]           # that benchmark, run with the model in use

Each candidate is a tapestry.embed.Model, its pooling, prefixes and longest input (up to CHUNK) taken
from its model card. Files go to DIR/NAME, outside the repository, and are only ever read as weights
and a vocabulary. `with` puts its model in use before anything reads the cut-offs, for that process.

**How cut-offs are set.** Two models' cosines aren't on one scale, so a cut-off can't be carried over.
What can be is how strict it is: the share of pairs with nothing to do with each other that clear it.
Each of MiniLM's cut-offs is turned into that share on the calibration pairs, and each other model gets
the cosine the same share of the same pairs clears. A model then does better only by telling related
from unrelated better, never by being let through more often. The pairs are LongMemEval's: moments are
questions and the first thing said in a conversation, facts are what people say about themselves in
one sentence. No question or conversation that `bench.run --longmemeval` (10 per type) or the crowded
mind behind `bench.later` uses is among them, nor any fixture. Pairs from one question's conversations
are left out between a moment and a fact, where they may well be related.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import platform
import re
import sys
import time
from pathlib import Path

import numpy as np

from tapestry import embed
from tapestry.embed import Cuts, Model

ROOT = Path(__file__).resolve().parent
RESULTS = ROOT / "results.jsonl"
MODELS = Path(os.environ.get("TAPESTRY_BENCH_MODELS") or Path.home() / ".cache" / "tapestry-bench-models")
MINILM = embed.MODEL
_HF = "https://huggingface.co/"
_LEAF = _HF + "MongoDB/mdbr-leaf-ir/resolve/4262131b32c3182bd06e67e92ae69d7bd66e0c5c/"
_HS = _HF + "hindsight-ai/hs-embed-1/resolve/241c31fa81801ed1fedc5370a008b89d8ccba025/"
_GEMMA = _HF + "onnx-community/embeddinggemma-2-ONNX/resolve/daa72c51243991dfcaf9f9137d2c573d8f7790c0/"
# The longest input of any candidate, whose card may allow more. Two of these take 8,192 tokens, but one
# text that long held 10 GB while it was encoded, and what's before a prompt can be a pasted log.
CHUNK = 512
UNSET = Cuts(*[float("nan")] * 6)

CANDIDATES: dict[str, Model] = {
    "minilm": MINILM,
    # MongoDB, 2025-08, Apache 2.0. MiniLM's own shape and size, distilled for retrieval, English.
    "leaf-ir": Model(
        tag="mdbr-leaf-ir-int8@8c08cb4ecc00",
        files={"model.onnx": (_LEAF + "onnx/model_quantized.onnx",
                              "8c08cb4ecc00bad721b117a85738c537ceb9b85b3eedc52d9c6906fddaa55718"),
               "model_quantized.onnx_data": (_LEAF + "onnx/model_quantized.onnx_data",
                                             "e77ea96a124230e23e5bac8e26c3ffe5410154973d8635673fa0220b06c13f8b"),
               "tokenizer.json": (_LEAF + "tokenizer.json",
                                  "da0e79933b9ed51798a3ae27893d3c5fa4a201126cef75586296df9b4d2c62a0")},
        dim=768, chunk=512, output="sentence_embedding",
        query="Represent this sentence for searching relevant passages: ", cuts=Cuts(withhold=0.326, hint=0.433, ok=0.477, resembles=0.894, related=0.958, same=0.984)),
    # Hindsight AI, 2026-10, MIT. Made for an agent's memory; 13M parameters run for each token, and a
    # vocabulary of eight languages that is most of its size. Tokens' mean, no prefixes.
    "hs-embed": Model(
        tag="hs-embed-1@ad880bb19889",
        files={"model.onnx": (_HS + "onnx/model.onnx",
                              "ad880bb19889113774d139ca02c20d4eeda936ebefb3e0d647492b20968ce432"),
               "tokenizer.json": (_HS + "tokenizer.json",
                                  "f34b44a6dc8a0eef651bfa10e8325057530152606a69d9c3b6ae02efb1558f0a")},
        dim=384, chunk=CHUNK, cuts=Cuts(withhold=0.278, hint=0.433, ok=0.509, resembles=0.609, related=0.796, same=0.926)),
    # Google, 2026-09, Apache 2.0. The text part alone, 270M parameters: the most a small machine could carry.
    # At 4 bits: the int8 export takes five times as long for a moment on an x86 machine without VNNI.
    "gemma2": Model(
        tag="embeddinggemma-2-q4@f9eeba97acdd",
        files={"model.onnx": (_GEMMA + "onnx/model_q4.onnx",
                              "f9eeba97acddf139b8ee2ddf04bc30dceafa88de93fadf74d7644e0d61a477a9"),
               "model_q4.onnx_data": (_GEMMA + "onnx/model_q4.onnx_data",
                                      "c3975f2d1ab7a1878ae31a7d7a9b7804a827aff3800b60dfceafce21cac3df49"),
               "tokenizer.json": (_GEMMA + "tokenizer.json",
                                  "4d777ef5bdc1aa36227abdfb77c3e49e7b9c892d16e1b6bda41c393504828be4")},
        dim=768, chunk=CHUNK, output="sentence_embedding",
        query="task: search result | query: ", passage="title: none | text: ", cuts=Cuts(withhold=0.619, hint=0.688, ok=0.723, resembles=0.801, related=0.893, same=0.954)),
}


def model_dir(name: str, models: Path) -> Path:
    return embed.default_model_dir() if name == "minilm" else models / name


def use(name: str, models: Path) -> None:
    """Put a candidate in use for the rest of this process, as replacing embed.MODEL would. What reads
    its cut-offs reads them as it is imported, so none of it may have been yet."""
    early = {"tapestry.recall", "tapestry.introspect", "tapestry.consolidate"} & set(sys.modules)
    if early:
        raise RuntimeError(f"{sorted(early)} already read {embed.MODEL_TAG}'s cut-offs")
    model = CANDIDATES[name]
    if any(np.isnan(c) for c in vars(model.cuts).values()):
        raise RuntimeError(f"{name} has no cut-offs yet: run calibrate, and write what it says here")
    os.environ["TAPESTRY_MODEL_DIR"] = str(model_dir(name, models))
    embed.MODEL, embed.MODEL_TAG = model, model.tag


# -- cut-offs ----------------------------------------------------------------------------

_ABOUT_ONESELF = re.compile(r"^(I|I'm|I've|I'd|I'll|My|We|We're|We've|Our)\b")
MOMENT_CUTS, FACT_CUTS = ("withhold", "hint", "ok"), ("resembles", "related", "same")


def calibration() -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """The moments and the facts, each with the question whose conversations it's from."""
    from bench import longmemeval as lme
    from bench.later import LME_PER_TYPE, LME_TYPES
    from bench.extract import _pick
    scored = lme.load(lme.DEFAULT_PATH)
    questions = {f.description for f in scored} | {i["question_id"] for i in _pick(LME_TYPES, LME_PER_TYPE)}
    items = json.loads((lme.DATA_DIR / "longmemeval_oracle.json").read_text())
    used = ({m.id for f in scored for m in f.memories}
            | {s for i in items if i["question_id"] in questions for s in i["haystack_session_ids"]})
    asked = {i["question"] for i in items if i["question_id"] in questions}
    moments, facts, seen = [], [], set()

    def add(to: list, text: str, qid: str) -> None:
        if text not in seen:
            seen.add(text)
            to.append((text, qid))
    for i in items:
        if i["question_id"] in questions or i["question"] in asked:
            continue
        add(moments, i["question"], i["question_id"])
        for sid, session in zip(i["haystack_session_ids"], i["haystack_sessions"]):
            if sid in used:
                continue
            said = [t["content"] for t in session if t["role"] == "user"]
            if said and len(said[0]) <= 400:
                add(moments, said[0], i["question_id"])
            for text in said:
                for s in re.split(r"(?<=[.!?])\s+", text):
                    if _ABOUT_ONESELF.match(s) and not s.endswith("?") and 5 <= len(s.split()) <= 40:
                        add(facts, s, i["question_id"])
    return moments, facts


def scores(encode: embed.Encoder, moments, facts) -> tuple[np.ndarray, np.ndarray]:
    """The cosine of every moment with every fact from another question, NaN where it's the same
    one, and of every fact with every other, NaN on and under the diagonal."""
    F = encode([t for t, _ in facts])
    M = encode.query([t for t, _ in moments])
    one = np.array([q for _, q in facts])
    mf, ff = M @ F.T, F @ F.T
    mf[np.array([q for _, q in moments])[:, None] == one[None, :]] = np.nan
    ff[np.tril_indices(len(facts))] = np.nan
    return mf, ff


def cmd_calibrate(names: list[str], models: Path, threads: int, log: bool) -> int:
    moments, facts = calibration()
    print(f"{len(moments)} moments, {len(facts)} facts", flush=True)
    rows, shares = {}, {}
    # Halves of the moments, and of the facts, to say how much a cut-off depends on which were picked.
    halves = [np.random.default_rng(0).permutation(len(x)) for x in (moments, facts)]
    for name in ["minilm", *(n for n in names if n != "minilm")]:
        model = CANDIDATES[name]
        mf, ff = scores(embed.Encoder(model_dir(name, models), threads, model), moments, facts)
        half = lambda n: (mf[np.sort(halves[0][n::2])], ff[np.ix_(*[np.sort(halves[1][n::2])] * 2)])
        out = {}
        for part, (a, b) in {"all": (mf, ff), "half1": half(0), "half2": half(1)}.items():
            a, b = a[~np.isnan(a)], b[~np.isnan(b)]
            for cuts, pairs in ((MOMENT_CUTS, a), (FACT_CUTS, b)):
                for c in cuts:
                    if name == "minilm":
                        shares[part, c] = float((pairs >= getattr(MINILM.cuts, c)).mean())
                    out.setdefault(c, {})[part] = round(float(np.quantile(pairs, 1 - shares[part, c])), 3)
                    if part == "all":
                        out[c] |= {"pairs": len(pairs), "clear": int((pairs >= out[c]["all"]).sum())}
        rows[name] = {"model": model.tag, "cuts": out}
        print(name, json.dumps(out, indent=1), flush=True)
    if log:
        _log({"kind": "encoder-cuts", "moments": len(moments), "facts": len(facts),
              "shares": {c: shares["all", c] for c in (*MOMENT_CUTS, *FACT_CUTS)}, "models": rows})
    return 0


# -- cost ----------------------------------------------------------------------------------

def _rss_mb() -> float:
    line = next(x for x in Path("/proc/self/status").read_text().splitlines() if x.startswith("VmRSS"))
    return round(int(line.split()[1]) / 1024)


def cmd_cost(name: str, models: Path, threads: int, log: bool) -> int:
    """One model in a fresh process. Texts are the calibration ones, a text a call for moments, as
    before a turn, and in one call for facts, as when re-embedding."""
    moments, facts = calibration()
    rng, model, where = np.random.default_rng(0), CANDIDATES[name], model_dir(name, models)
    asked = [moments[i][0] for i in rng.permutation(len(moments))[:200]]
    said = [facts[i][0] for i in rng.permutation(len(facts))[:1000]]
    long = " ".join(t for t, _ in facts)[:8000]
    load_before = os.getloadavg()[0]
    before, t = _rss_mb(), time.perf_counter()
    encode = embed.Encoder(where, threads, model)
    loaded = time.perf_counter() - t
    encode.query(asked[:5])
    each = []
    for q in asked:
        t = time.perf_counter()
        encode.query([q])
        each.append(time.perf_counter() - t)
    t = time.perf_counter()
    encode(said)
    facts_s = len(said) / (time.perf_counter() - t)
    held = _rss_mb() - before
    t = time.perf_counter()
    encode([long])
    out = {"model": model.tag, "threads": threads, "load_average": round(load_before, 1), "machine": platform.machine(),
           "disk_mb": round(sum((where / f).stat().st_size for f in model.files) / 1e6), "dim": model.dim,
           "load_s": round(loaded, 2), "moment_ms": round(float(np.median(each)) * 1000, 1),
           "moment_ms_p95": round(float(np.quantile(each, 0.95)) * 1000, 1), "facts_per_s": round(facts_s),
           "text_of_8000_characters_ms": round((time.perf_counter() - t) * 1000), "memory_mb": held,
           "memory_mb_after_a_long_text": _rss_mb() - before}
    print(json.dumps(out, indent=1))
    if log:
        _log({"kind": "encoder-cost", **out})
    return 0


def _log(row: dict) -> None:
    with open(RESULTS, "a") as fh:
        fh.write(json.dumps({"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), **row}) + "\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bench.encoders", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", type=Path, default=MODELS, help="where the candidates' files are kept")
    ap.add_argument("--threads", type=int, default=2, help="calibrate and cost: 2 is what hosts use")
    ap.add_argument("--log", action="store_true", help="calibrate and cost: append to bench/results.jsonl")
    ap.add_argument("cmd", choices=["fetch", "calibrate", "cost", "with"])
    ap.add_argument("what", nargs=argparse.REMAINDER)
    args = ap.parse_args(argv)
    names = args.what[:1] if args.cmd in ("cost", "with") else args.what or list(CANDIDATES)
    if not names or (unknown := set(names) - set(CANDIDATES)):
        ap.error(f"name one of {', '.join(CANDIDATES)}" + (f", not {', '.join(unknown)}" if names else ""))
    if args.cmd == "fetch":
        for n in names:
            if n != "minilm":
                print(f"{n}: {embed.fetch_model(args.models / n, CANDIDATES[n])}")
        return 0
    if args.cmd == "calibrate":
        return cmd_calibrate(names, args.models, args.threads, args.log)
    if args.cmd == "cost":
        return cmd_cost(names[0], args.models, args.threads, args.log)
    use(names[0], args.models)
    if args.what[1:2] == ["later"]:
        from bench import later as bench
    elif args.what[1:2] == ["run"]:
        from bench import run as bench
    else:
        ap.error("with NAME later|run")
    return bench.main(args.what[2:])


if __name__ == "__main__":
    sys.exit(main())
