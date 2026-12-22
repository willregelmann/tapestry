"""Sentence embeddings on ONNX Runtime. No torch.

MODEL is the one model every mind is compared with: all-MiniLM-L6-v2, int8, kept deliberately
identical to what mnemonic measured (BANDS.md). Everything that belongs to a model and to no other
is in its `Model`, the cosines recall and introspection cut at included, so replacing it is replacing
MODEL. Its files are pinned by sha256, because a silently swapped model is a silently corrupted mind:
vectors from two encoders can't be compared. A mind made with another model is refused by recall
until `tapestry reembed` has embedded it again (Mind.reembed).
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from opentelemetry import trace


@dataclass(frozen=True)
class Cuts:
    """The cosines that mean something with one model. Another model's scores are spread differently,
    so each has its own, set by `bench.encoders calibrate`. The first three are between a moment and a
    memory, the rest between two memories."""
    withhold: float    # below this, meaning alone doesn't bring a memory up
    hint: float        # at this or more, a further match is worth hinting at
    ok: float          # at this or more, a memory clearly bears on the moment
    resembles: float   # below this, a neighbour says nothing about where a memory belongs
    related: float     # this close, two memories are about the same thing
    same: float        # this close, two memories very likely say one thing


@dataclass(frozen=True)
class Model:
    tag: str                            # kept with every vector: change it with anything here but `cuts`
    files: dict[str, tuple[str, str]]   # model.onnx, tokenizer.json and any weights beside them: address, sha256
    dim: int
    chunk: int                          # tokens encoded at once; a longer text is the mean of its chunks
    cuts: Cuts
    output: str | None = None           # the output that is already a sentence's vector; None: mean-pool the tokens
    query: str = ""                     # put before a moment
    passage: str = ""                   # put before a memory
    bare_chunks: bool = False           # chunks after the first get no prefix or special tokens


_MINILM = "https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/main/"
MODEL = Model(
    tag="MiniLM-L6-v2-int8@4278337fd0ff",
    files={"model.onnx": (_MINILM + "onnx/model_qint8_arm64.onnx",
                          "4278337fd0ff3c68bfb6291042cad8ab363e1d9fbc43dcb499fe91c871902474"),
           "tokenizer.json": (_MINILM + "tokenizer.json",
                              "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037")},
    dim=384, chunk=256, bare_chunks=True,
    cuts=Cuts(withhold=0.15, hint=0.35, ok=0.45, resembles=0.5, related=0.75, same=0.9))
MODEL_TAG = MODEL.tag

tracer = trace.get_tracer("tapestry.embed")


def default_model_dir() -> Path:
    env = os.environ.get("TAPESTRY_MODEL_DIR")
    if env:
        return Path(env)
    own = Path.home() / ".tapestry" / "model"
    if (own / "model.onnx").is_file():
        return own
    return Path.home() / ".hermes" / "mnemonic-model"  # shared with mnemonic, same sha


class Encoder:
    """Calling it embeds memories; `query` embeds moments, which some models take differently."""

    def __init__(self, model_dir: Path | None = None, threads: int = 2, model: Model | None = None) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.model = model or MODEL
        self.tag = self.model.tag
        d = Path(model_dir or default_model_dir())
        for name, (_, want) in self.model.files.items():
            path = d / name
            if not path.is_file():
                raise FileNotFoundError(f"missing {path.name} in {d}")
            got = hashlib.sha256(path.read_bytes()).hexdigest()
            if got != want:
                raise RuntimeError(f"{path.name} sha256 {got[:12]} != pinned {want[:12]}")
        # A tokenizer.json can ship with truncation and padding baked in;
        # both must be cleared or long memories are silently clipped.
        self._tok = Tokenizer.from_file(str(d / "tokenizer.json"))
        self._tok.no_truncation()
        self._tok.no_padding()
        so = ort.SessionOptions()
        so.intra_op_num_threads = threads
        so.inter_op_num_threads = 1
        self._sess = ort.InferenceSession(str(d / "model.onnx"), so, providers=["CPUExecutionProvider"])
        self._inputs = {i.name for i in self._sess.get_inputs()}
        # A model that also takes pictures or sound is given none.
        self._no_media = {i.name: np.zeros((0, i.shape[-1]), np.float32) for i in self._sess.get_inputs()
                          if i.name.endswith("_features")}

    def _forward(self, rows: list[list[int]]) -> np.ndarray:
        width = max(len(r) for r in rows)
        ids = np.zeros((len(rows), width), dtype=np.int64)
        mask = np.zeros_like(ids)
        for i, r in enumerate(rows):
            ids[i, :len(r)] = r
            mask[i, :len(r)] = 1
        feed = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self._inputs:
            feed["token_type_ids"] = np.zeros_like(ids)
        feed |= self._no_media
        if self.model.output:
            pooled = self._sess.run([self.model.output], feed)[0]
        else:
            m = mask[..., None].astype(np.float32)
            pooled = (self._sess.run(None, feed)[0] * m).sum(1) / np.clip(m.sum(1), 1e-9, None)
        return pooled / np.clip(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-9, None)

    def __call__(self, texts: list[str]) -> np.ndarray:
        return self._encode(texts, self.model.passage)

    def query(self, texts: list[str]) -> np.ndarray:
        return self._encode(texts, self.model.query)

    def _encode(self, texts: list[str], prefix: str) -> np.ndarray:
        with tracer.start_as_current_span("embed", attributes={"texts": len(texts)}):
            vecs = []
            for t in texts:
                v = self._forward(self._chunks(t, prefix)).mean(0)
                vecs.append(v / np.linalg.norm(v))
            return np.vstack(vecs).astype(np.float32) if vecs else np.zeros((0, self.model.dim), np.float32)

    def _chunks(self, text: str, prefix: str) -> list[list[int]]:
        size, ids = self.model.chunk, self._tok.encode(prefix + text).ids
        if len(ids) <= size:
            return [ids]
        if self.model.bare_chunks:
            chunks = [ids[i:i + size] for i in range(0, len(ids), size)]
        else:
            # Cut the text, not its tokens, so each chunk is an input as the model was trained on.
            room = size - len(self._tok.encode(prefix).ids)
            at = [start for start, _ in self._tok.encode(text, add_special_tokens=False).offsets][::room]
            chunks = [self._tok.encode(prefix + text[i:j]).ids[:size] for i, j in zip(at, [*at[1:], len(text)])]
        return [c for c in chunks if len(c) >= 8] or [ids[:size]]


def fetch_model(dest: Path | None = None, model: Model | None = None) -> Path:
    """Download the pinned model into ~/.tapestry/model (or `dest`), verifying sha256."""
    import urllib.request

    d = Path(dest or Path.home() / ".tapestry" / "model")
    d.mkdir(parents=True, exist_ok=True)
    for name, (url, want) in (model or MODEL).files.items():
        target = d / name
        if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == want:
            continue
        tmp = target.with_name(name + ".part")
        urllib.request.urlretrieve(url, tmp)
        got = hashlib.sha256(tmp.read_bytes()).hexdigest()
        if got != want:
            tmp.unlink()
            raise RuntimeError(f"{name} from {url} has sha256 {got[:12]}, "
                               f"expected {want[:12]}; refusing to use it")
        tmp.replace(target)
    return d
