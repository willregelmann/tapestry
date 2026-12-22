"""How long each Claude Code hook takes, from starting its process to its last byte.

    python -m bench.hook_time [NAME=CHECKOUT ...] [-n RUNS] [--memories N] [--log]

Installs the plugin of each checkout (this one, unless others are named) the way Claude Code would,
in a temporary home with a mind of its own, and runs its hooks through `bin/tapestry` as hooks.json
does. Several take turns, one run each, so whatever else the machine is doing slows them alike.
Nothing here is the user's: no mind, setting or running process of theirs is touched, and no model
is asked anything.

    cold    nothing holds the mind, so whatever a hook needs is started and loaded for it
    warm    the hook before it left whatever it leaves running

A checkout whose hooks leave nothing running is cold every time. Both have the operating system's
file cache, so a first hook after a restart takes longer than either. `kept` is how long after a Stop
hook starts its turn is in the episode, which no session waits for. The tool server is timed from
its first call, and its memory, and that of whatever holds the mind, is what each has to itself
(Pss, on Linux).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import signal
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from tapestry import embed

ROOT = Path(__file__).resolve().parent
RESULTS = ROOT / "results.jsonl"
OWNER = "bench"
PROMPT = "Which tool does the atlas project use to run its tests, and who keeps the bees?"

FILL = """
import random, sys
from tapestry.hosts import claude_code as cc
from tapestry.mind import Mind
from tapestry import embed
rng = random.Random(7)
who, does = ["Sam", "Priya", "Ines", "Tomas", "Wren", "Ash"], ["keeps", "repairs", "sells", "paints", "studies", "collects"]
what = ["bees", "old radios", "sail boats", "clocks", "maps", "fig trees", "test suites", "pytest plugins", "looms", "kites"]
where = ["in Vermont", "by the harbour", "at the office", "on Thursdays", "for the atlas project", "with a neighbour"]
mind = cc.open_mind()
mind.topic("atlas", "The atlas project")
for i in range(int(sys.argv[1])):
    mind.remember(f"{rng.choice(who)} {rng.choice(does)} {rng.choice(what)} {rng.choice(where)}, as of visit {i}.",
                  source="user", topics=["atlas"] if i % 2 else [], at=1.79e9 + i)
mind.close()
"""


class Plugin:
    """One checkout's plugin, installed in a temporary home."""

    def __init__(self, root: Path, tmp: Path, memories: int) -> None:
        self.root, self.home = root, tmp
        self.config = tmp / "claude"
        self.project = tmp / "atlas"
        (self.project / ".git").mkdir(parents=True)
        self.config.mkdir()
        shutil.copytree(embed.default_model_dir(), tmp / ".tapestry" / "model")
        self.env = {"PATH": os.environ["PATH"], "HOME": str(tmp), "CLAUDE_CONFIG_DIR": str(self.config),
                    "CLAUDE_PLUGIN_ROOT": str(root), "CLAUDE_PLUGIN_DATA": str(tmp / "data"), "TAPESTRY_OWNER": OWNER,
                    "CLAUDE_PID": "1"}
        subprocess.run([root / "bin" / "tapestry", "install"], env=self.env, check=True, stdout=subprocess.DEVNULL)
        runtime = tmp / "data" / f"runtime-{(tmp / 'data' / 'built-from').read_text().strip()}"
        subprocess.run([runtime / "bin" / "python", "-c", FILL, str(memories)], env=self.env, check=True)
        self.mind = self.config / ".tapestry" / "minds" / f"{OWNER}.db"

    def holder(self) -> int | None:
        """The process that holds the mind, where the checkout has one."""
        try:
            return int((self.mind.with_name(self.mind.name + "-state") / "holder" / "lock").read_text())
        except (OSError, ValueError):
            return None

    def stop(self) -> None:
        if (pid := self.holder()) is None:
            return
        try:
            os.kill(pid, signal.SIGTERM)
            while True:
                os.kill(pid, 0)
                time.sleep(0.01)
        except ProcessLookupError:
            pass

    def hook(self, event: str, **given) -> float:
        inp = json.dumps({"hook_event_name": event, "session_id": "bench", "cwd": str(self.project), **given})
        began = time.perf_counter()
        out = subprocess.run([self.root / "bin" / "tapestry", "hook"], input=inp, env=self.env, text=True,
                             capture_output=True, check=True).stdout
        took = time.perf_counter() - began
        if "UNAVAILABLE" in out or (event in ("SessionStart", "UserPromptSubmit") and "additionalContext" not in out):
            raise SystemExit(f"{event} didn't reach the mind: {out[:400]}")
        return took

    def kept(self) -> float:
        """How long after a Stop hook starts the turn it was given is in the episode."""
        said = f"We settled on {uuid.uuid4().hex}."
        transcript = self.home / "transcript.jsonl"
        transcript.write_text(json.dumps({"type": "assistant", "uuid": uuid.uuid4().hex, "timestamp":
                                          dt.datetime.now(dt.timezone.utc).isoformat(),
                                          "message": {"content": [{"type": "text", "text": said}]}}) + "\n")
        began = time.perf_counter()
        self.hook("Stop", transcript_path=str(transcript))
        db = sqlite3.connect(self.mind)
        try:
            while not db.execute("SELECT 1 FROM turns WHERE text=?", (said,)).fetchone():
                if time.perf_counter() - began > 30:
                    raise SystemExit("a turn was never kept")
                time.sleep(0.005)
        finally:
            db.close()
        return time.perf_counter() - began

    def tools(self) -> "Tools":
        return Tools(self)


class Tools:
    """One session's tool server."""

    def __init__(self, plugin: Plugin) -> None:
        self.plugin = plugin
        self.process = subprocess.Popen([plugin.root / "bin" / "tapestry", "mcp"], env=plugin.env, cwd=plugin.project,
                                        text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self._ask("initialize", {})

    def _ask(self, method: str, params: dict) -> float:
        began = time.perf_counter()
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}) + "\n")
        self.process.stdin.flush()
        if json.loads(self.process.stdout.readline())["result"].get("isError"):
            raise SystemExit("a tool call failed")
        return time.perf_counter() - began

    def recall(self) -> float:
        return self._ask("tools/call", {"name": "tapestry_recall", "arguments": {"query": PROMPT}})

    def close(self) -> None:
        self.process.stdin.close()
        self.process.wait(10)


def own_memory(pid: int | None) -> float | None:
    try:
        lines = Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines()
    except OSError:
        return None
    return round(next(int(line.split()[1]) for line in lines if line.startswith("Pss:")) / 1024, 1)


def ms(seconds: float) -> float:
    return round(seconds * 1000, 1)


def spread(took: list[float]) -> dict:
    cuts = statistics.quantiles(took, n=10)
    return {"median": ms(statistics.median(took)), "p10": ms(cuts[0]), "p90": ms(cuts[-1]), "runs": len(took)}


def turns(plugins: dict[str, Plugin], runs: int, one) -> dict[str, dict]:
    """How long `one` takes with each plugin, taking turns."""
    took: dict[str, list[float]] = {name: [] for name in plugins}
    for _ in range(runs):
        for name, p in plugins.items():
            took[name].append(one(p))
    return {name: spread(t) for name, t in took.items()}


def measure(plugins: dict[str, Plugin], runs: int) -> dict[str, dict]:
    out: dict[str, dict] = {name: {} for name in plugins}

    def record(what: str, got: dict[str, dict]) -> None:
        for name, value in got.items():
            out[name][what] = value
            print(f"{what:24} {name:12} {json.dumps(value)}", flush=True)

    def cold(event: str, given: dict):
        def one(p: Plugin) -> float:
            p.stop()
            return p.hook(event, **given)
        return one
    for event, given in {"SessionStart": {"source": "startup"}, "UserPromptSubmit": {"prompt": PROMPT}, "Stop": {}}.items():
        record(f"{event} cold", turns(plugins, runs, cold(event, given)))
        for p in plugins.values():
            p.hook("UserPromptSubmit", prompt=PROMPT)
        record(f"{event} warm", turns(plugins, runs, lambda p: p.hook(event, **given)))
    record("kept", turns(plugins, runs, Plugin.kept))
    servers = {name: p.tools() for name, p in plugins.items()}
    try:
        record("first tool call", {name: ms(t.recall()) for name, t in servers.items()})
        record("later tool calls", turns(servers, runs, Tools.recall))
        record("tool server MB", {name: own_memory(t.process.pid) for name, t in servers.items()})
        record("holder MB", {name: own_memory(p.holder()) for name, p in plugins.items()})
    finally:
        for t in servers.values():
            t.close()
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("builds", nargs="*", metavar="NAME=CHECKOUT", default=[f"this={ROOT.parent}"])
    ap.add_argument("-n", type=int, default=40, help="how many times each hook runs, cold and warm")
    ap.add_argument("--memories", type=int, default=2000)
    ap.add_argument("--log", action="store_true", help="append the results to bench/results.jsonl")
    args = ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="tapestry-hooks-", ignore_cleanup_errors=True) as tmp:
        plugins: dict[str, Plugin] = {}
        try:
            for build in args.builds:
                name, root = build.split("=", 1)
                (home := Path(tmp) / name).mkdir()
                plugins[name] = Plugin(Path(root).resolve(), home, args.memories)
            out = measure(plugins, args.n)
        finally:
            for p in plugins.values():
                p.stop()
    if args.log:
        with open(RESULTS, "a") as fh:
            for name, got in out.items():
                fh.write(json.dumps({"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "kind": "hook-time",
                                     "build": name, "beside": [n for n in out if n != name], "memories": args.memories,
                                     "machine": f"{os.uname().machine}, {os.cpu_count()} cores", "ms": got}) + "\n")


if __name__ == "__main__":
    sys.exit(main())
