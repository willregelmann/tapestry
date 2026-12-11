"""Background work: what runs outside any conversation (docs/interfaces/JOBS.md).

Hosts differ in what they offer for this, so Tapestry starts its own jobs, from the hook that
ends a session. A job runs detached, in the owner's process space, and reaches outside only
the model the owner chose to make its judgments. It runs whatever other sessions are open:
it draws only from conversations that have ended (episode.waiting), asks the model nothing
while it holds a write, and does a capped amount per run, one run at a time.
"""

from __future__ import annotations

import fcntl
import os
import subprocess
import sys
import traceback
from pathlib import Path

from opentelemetry import trace

from tapestry import consolidate, episode
from tapestry import judge as judges
from tapestry import unrecorded
from tapestry.mind import Mind

tracer = trace.get_tracer("tapestry.jobs")


def behind_notice(reasons: list[str]) -> str:
    """What the next session is told when background work failed partway."""
    if not reasons:
        return ""
    more = f" (and {len(reasons) - 1} more)" if len(reasons) > 1 else ""
    return (f"[BACKGROUND WORK IS BEHIND: {reasons[0]}{more}. Facts and judgments that were waiting"
            " haven't been made, so what follows may not reflect them.]")


def judge_pending(mind: Mind, judge: judges.Judge, *, limit: int = 25) -> int:
    """Have the judge compare each current memory not yet compared with the ones nearest it.

    Running it again over the same material changes nothing: a memory is marked done once
    every neighbour has an answer, and a failure partway leaves it unmarked. Returns how many
    memories were done.
    """
    done = 0
    for mid in mind.to_judge(limit):
        others = mind.neighbours(mid, prompt=judge.prompt)
        categories = judge.conflicts(mind.content(mid), others) if others else {}
        mind.record_judgments(mid, prompt=judge.prompt, model=judge.model, categories=categories)
        done += 1
    return done


CHOOSE_HERE = "The owner chooses one with `tapestry draw-with claude`, or in the plugin's settings."


def draws(home: Path) -> bool:
    """Whether the owner chose a model to draw with for the minds kept at `home`. One that can't
    run still counts: the job reports it as background work that is behind."""
    try:
        return judges.drawer(home) is not None
    except judges.JudgeUnavailable:
        return True


def waiting_notice(mind: Mind, draws: bool, choose: str = CHOOSE_HERE) -> str:
    """What a session is told when conversations are waiting and no model was chosen to draw
    them, ending with `choose`: who chooses one, and how."""
    n = len(episode.waiting(mind))
    if not n or draws:
        return ""
    return (f"[{n} past conversation{'s are' if n != 1 else ' is'} waiting for the facts {'they' if n != 1 else 'it'}"
            " taught to be drawn into memory, because no model has been chosen to draw them. Until one is,"
            f" only what you note with tapestry_note is remembered from them. {choose}]")


CONFIGURED = object()


def run(home: Path, open_mind, behind: unrecorded.Ledger, *,
        drawer=CONFIGURED, lock: Path | None = None) -> str:
    """One background run: old episodes go, and facts are drawn from ended ones. Returns what
    happened, for the log. Never raises.

    One run at a time for each mind: `lock` is that mind's, beside its state, so a job for one
    mind never stops another mind's (home's own, for the mind that lives there). The run is one
    span, marked as an error when any of its work failed."""
    with tracer.start_as_current_span("background work") as span:
        return _run(span, home, open_mind, behind, drawer, lock)


def _run(span: trace.Span, home: Path, open_mind, behind: unrecorded.Ledger, drawer, lock: Path | None) -> str:
    def failed(why: str, error: Exception) -> None:
        behind.add(why)
        span.record_exception(error)
        span.set_status(trace.StatusCode.ERROR, why)
    try:
        drawer = judges.drawer(home) if drawer is CONFIGURED else drawer
    except judges.JudgeUnavailable as e:
        failed(str(e), e)
        return f"failed: {e}"
    home.mkdir(parents=True, exist_ok=True)
    lock_path = lock or home / "jobs.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return "another job is already running"
        try:
            mind = open_mind()
        except Exception as e:
            failed(f"background work couldn't open the mind ({type(e).__name__}: {e})", e)
            return f"failed: {type(e).__name__}: {e}"
        done = []
        try:
            done.append(f"{episode.expire(mind)} episodes went")
            for name, work, what in (
                    ("drawing", drawer and (lambda: consolidate.consolidate(mind, drawer)), "drawing facts"),):
                if not work:
                    done.append(f"no model chosen for {what}")
                    continue
                try:
                    result = work()
                    span.set_attributes({f"{name}.{k}": v for k, v in result.items()})
                    done.append(f"{name}: {result}")
                except Exception as e:
                    failed(f"{what} failed ({type(e).__name__}: {e})", e)
                    # The session is told only the message; the log keeps where it was raised,
                    # since a detached job can't be watched and may not fail the same way twice.
                    done.append(f"{name} failed: {type(e).__name__}: {e}\n{traceback.format_exc()}")
        finally:
            mind.close()
        return "; ".join(done)


def start(log: Path, *extra: str) -> None:
    """Start the background run detached. It decides for itself whether there is anything to do."""
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a") as fh:
        subprocess.Popen([sys.executable, "-m", "tapestry.cli", "jobs", *extra], stdin=subprocess.DEVNULL,
                         stdout=fh, stderr=fh, start_new_session=True, env=os.environ.copy())
