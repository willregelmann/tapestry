"""Background work: what runs outside any conversation (docs/interfaces/JOBS.md).

Hosts differ in what they offer for this, so Tapestry starts its own jobs: `run` when a session
ends, and `when_quiet` when something was said, which waits for the conversation to go quiet. A job
runs detached, in the owner's process space, and reaches outside only the model the owner chose to
draw with. It runs whatever sessions are open: it draws only from exchanges that are over
(episode.waiting), asks the model nothing while it holds a write, and does a capped amount per run,
one run at a time.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import traceback
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Mapping

from opentelemetry import trace

from tapestry import consolidate, draw, episode
from tapestry.mind import Mind
from tapestry.state import State

tracer = trace.get_tracer("tapestry.jobs")


def behind_notice(reasons: list[str]) -> str:
    """What the next session is told when background work failed partway."""
    if not reasons:
        return ""
    more = f" (and {len(reasons) - 1} more)" if len(reasons) > 1 else ""
    return (f"[BACKGROUND WORK IS BEHIND: {reasons[0]}{more}. Facts that were waiting"
            " haven't been drawn, so what follows may not reflect them.]")


CHOOSE_HERE = "The owner chooses one with `tapestry draw-with claude`, or in the plugin's settings."


def draws(choose: Callable[[], draw.Drawer | None]) -> bool:
    """Whether `choose` gives a model to draw with. One that was chosen and can't run still counts:
    the job reports it as background work that is behind."""
    try:
        return choose() is not None
    except draw.Unavailable:
        return True


def waiting_notice(mind: Mind, draws: bool, choose: str = CHOOSE_HERE) -> str:
    """What a session is told when conversations are waiting and no model was chosen to draw
    them, ending with `choose`: who chooses one, and how."""
    n = len(episode.waiting(mind))
    if not n or draws:
        return ""
    return (f"[{n} conversation{'s are' if n != 1 else ' is'} waiting for the facts {'they' if n != 1 else 'it'}"
            " taught to be drawn into memory, because no model has been chosen to draw them. Until one is,"
            f" only what you note with tapestry_note is remembered from them. {choose}]")


def run(state: State, open_mind: Callable[[], Mind], choose: Callable[[], draw.Drawer | None]) -> str:
    """One background run on the mind `state` belongs to: old words go, and facts are drawn from
    what is over with the model `choose` gives, or none. Returns what happened, for the log. Never
    raises.

    One run at a time for each mind, and one that finds another going waits its turn, since what it
    was started for may have come too late for the other. The run is
    one span, marked as an error when any of its work failed."""
    with tracer.start_as_current_span("background work") as span:
        return _run(span, state, open_mind, choose)


def _run(span: trace.Span, state: State, open_mind, choose) -> str:
    def failed(why: str, error: Exception) -> None:
        state.behind.add(why)
        span.record_exception(error)
        span.set_status(trace.StatusCode.ERROR, why)
    try:
        drawer = choose()
    except draw.Unavailable as e:
        failed(str(e), e)
        return f"failed: {e}"
    with state.alone():
        try:
            mind = open_mind()
        except Exception as e:
            failed(f"background work couldn't open the mind ({type(e).__name__}: {e})", e)
            return f"failed: {type(e).__name__}: {e}"
        done = []
        try:
            done.append(f"{episode.expire(mind)} old turns went")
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


def when_quiet(path: Path, open_mind: Callable[[], Mind], choose: Callable[[], draw.Drawer | None], *,
               say: Callable[[str], Any] = lambda out: None, sleep: Callable[[float], Any] = time.sleep) -> None:
    """Run once the conversations in progress on the mind at `path` have gone quiet, until none is in
    progress. Nothing else comes after the last thing said in a conversation, so this is what draws it.

    One waits for each mind. Whatever was said while another was waiting, that one sees: it lets go
    before it looks again. The mind isn't held open while waiting."""
    state = State(path)
    def look(at: Callable[[Mind], Any]) -> Any:
        with closing(Mind.reading(path, encode=None, model_tag="")) as mind:
            return at(mind)
    try:
        quiet = look(episode.next_quiet)
        while draws(choose):
            if quiet is not None:
                with state.timing() as mine:
                    if not mine:
                        return
                    # A time from a clock that runs ahead can't hold this up for longer than a pause.
                    sleep(min(max(0.0, quiet - time.time()), episode.QUIET))
            if look(episode.waiting):
                say(run(state, open_mind, choose))
            quiet = look(episode.next_quiet)
            if quiet is None:
                return
    except Exception as e:
        state.behind.add(f"waiting for a conversation to go quiet failed ({type(e).__name__}: {e})")
        raise


def start(log: Path, *extra: str, when_quiet: bool, env: Mapping[str, str] | None = None) -> None:
    """Start `tapestry jobs` detached, to run now or once the conversations in progress go quiet, in
    the environment of the session it is started for when that isn't this process's. It decides for
    itself whether there is anything to do."""
    extra = (*extra, "--when-quiet") if when_quiet else extra
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a") as fh:
        job = subprocess.Popen([sys.executable, "-m", "tapestry.cli", "jobs", *extra], stdin=subprocess.DEVNULL,
                               stdout=fh, stderr=fh, start_new_session=True, env=dict(os.environ if env is None else env))
    threading.Thread(target=job.wait, daemon=True).start()   # or it stays a zombie while this process lives
