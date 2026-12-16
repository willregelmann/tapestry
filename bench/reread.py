"""A source read again: how drawing a changed document keeps what it still says (PLAN.md, G).

    python -m bench.reread REPO [--pairs N] [--model haiku] [--effort medium] [--log]

Takes real edits from a git repository of Markdown: for up to N files, two consecutive
revisions where the file's words changed. Each pair goes into a fresh mind: the older revision is
read and drawn, then the newer one, as the owner's `tapestry read` would have them read.

What it reports, summed over the pairs:
- how many passages changed, and how many facts the older revision gave;
- what drawing the newer revision did: how many of the older facts are still current, how many
  times it confirmed one, how many it replaced with a correction, how many it withdrew, and
  how many new facts it drew;
- lost: withdrawn facts that the newer revision gave again under a new identity, a new fact
  within LOST_COSINE of one withdrawn. A mind that mounted a knodule from this source loses its own
  evidence and filing on those. Lower is better; 0 is the ideal.

Only counts are logged, never a file's name or words, so a private repository can be measured.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

from bench.extract import RESULTS
from tapestry import consolidate, draw as drawing, embed, episode, sources
from tapestry.claude import ClaudeCode
from tapestry.mind import Mind

LOST_COSINE = 0.85
ADDRESS = "bench://reread/"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


def pairs(repo: Path, limit: int) -> list[tuple[str, str, str]]:
    """(path, older text, newer text) for the latest edit of each Markdown file edited more than
    once, the files with the most commits first."""
    counts: dict[str, int] = {}
    for line in _git(repo, "log", "--format=", "--name-only", "--", "*.md").splitlines():
        if line.strip():
            counts[line] = counts.get(line, 0) + 1
    out = []
    for path, _ in sorted(counts.items(), key=lambda kv: -kv[1]):
        revs = _git(repo, "log", "--format=%H", "--", path).split()
        for new, old in zip(revs, revs[1:]):
            try:
                a, b = _git(repo, "show", f"{old}:{path}"), _git(repo, "show", f"{new}:{path}")
            except subprocess.CalledProcessError:
                continue
            if a.strip() != b.strip():
                out.append((path, a, b))
                break
        if len(out) >= limit:
            break
    return out


def one(path: str, older: str, newer: str, drawer, encode) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        mind = Mind(Path(tmp) / "m.db", encode=encode, model_tag=embed.MODEL_TAG)
        try:
            mind.topic("docs", "A team's documents: decisions, specs, plans and the words they use.")
            address = ADDRESS + str(abs(hash(path)))
            cost = 0.0
            real = drawer.read

            def counted(**kw):
                nonlocal cost
                got = real(**kw)
                cost += (drawer.last or {}).get("cost_usd") or 0.0
                return got
            drawer.read = counted
            first_page = sources.markdown(older, path)
            ep = episode.Episode.read(mind, None, address=address, title=first_page["title"], topic="docs",
                                      passages=first_page["sections"], at=1000.0)
            first = consolidate.draw_reading(mind, ep, drawer)
            before = {m["id"] for m in mind.memories(["docs"])}
            page = sources.markdown(newer, path)
            ep = episode.Episode.read(mind, None, address=address, title=page["title"], topic="docs",
                                      passages=page["sections"], at=2000.0)
            second = consolidate.draw_reading(mind, ep, drawer)
            drawer.read = real
            rows = {m["id"]: m for m in mind.memories(["docs"], superseded=True)}
            withdrawn = [i for i in before if rows[i]["withdrawn_at"] is not None
                         and rows[i]["superseded_by"] is None]
            new = [i for i in rows if i not in before and rows[i]["superseded_by"] is None
                   and rows[i]["withdrawn_at"] is None]
            lost = 0
            if withdrawn and new:
                vec = lambda ids: np.vstack([np.frombuffer(mind.db.execute(
                    "SELECT embedding FROM memories WHERE id=?", (i,)).fetchone()[0], dtype="<f4") for i in ids])
                lost = int(((vec(withdrawn) @ vec(new).T).max(axis=1) >= LOST_COSINE).sum())
            changed = len({episode.passage(f"{h}\n{t}" if h else t) for h, t in page["sections"]}
                          - {episode.passage(f"{h}\n{t}" if h else t) for h, t in first_page["sections"]})
            return {"passages": len(page["sections"]), "changed": changed, "first_facts": first["facts"],
                    "still_current": sum(1 for i in before if mind.current(i)),
                    "confirmed": second["confirmed"], "replaced": second["replaced"], "new": second["facts"],
                    "withdrawn": len(withdrawn), "lost": lost, "cost_usd": round(cost, 5)}
        finally:
            mind.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("repo")
    ap.add_argument("--pairs", type=int, default=10)
    ap.add_argument("--model", default="haiku")
    ap.add_argument("--effort", default="medium")
    ap.add_argument("--log", action="store_true", help="append the result to bench/results.jsonl")
    a = ap.parse_args()
    drawer = drawing.Drawer(ClaudeCode(a.model, effort=a.effort))
    encode = embed.Encoder()
    rows = []
    for path, older, newer in pairs(Path(a.repo), a.pairs):
        rows.append(one(path, older, newer, drawer, encode))
        print(json.dumps(rows[-1]), flush=True)
    total = {k: round(sum(r[k] for r in rows), 5) for k in rows[0]} if rows else {}
    if total.get("withdrawn"):
        total["lost_share"] = round(total["lost"] / total["withdrawn"], 3)
    print(json.dumps({"pairs": len(rows), **total}))
    if a.log and rows:
        with open(RESULTS, "a") as fh:
            fh.write(json.dumps({"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                                 "kind": "reread", "drawer": drawer.model, "prompt": drawing.READ_PROMPT,
                                 "effort": a.effort, "pairs": len(rows), "metrics": total, "rows": rows}) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
