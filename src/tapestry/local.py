"""Reaching a mind kept on this machine: the counterpart of `tapestry.remote`.

One process holds the mind open with the embedding model loaded (`tapestry.holder`), and hooks, the
tool server and `tapestry recall` ask it what they would ask a server, in the same words. It is
started by whoever first finds nobody holding the mind, so nobody has to run it.

It is asked over a socket in a folder beside the mind that only this user can enter, so nothing
listens on the network. The holder speaks first, once it has taken a caller on. A caller it never
greeted was never heard, and can safely ask whoever holds the mind next: that is what makes it safe
for a holder to stop just as somebody calls.
"""

from __future__ import annotations

import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from tapestry.remote import Unreachable, Unsure
from tapestry.state import State

GREETING = b"\n"
RUNTIME_LOCK = "TAPESTRY_RUNTIME_LOCK"   # names the launcher's runtime a process runs from (bin/tapestry)
LONGEST = 100    # bytes in a socket's address: 104 on macOS and 108 on Linux, with the byte that ends it
TOOL = 180.0     # seconds a tool may take once asked: reading a long source does


def mind(path: Path) -> dict:
    """The mind in this file, as `reach.There` is told where a mind is."""
    path = path.resolve()
    return {"url": path.as_uri(), "path": str(path), "access": "write"}


def call(mind: dict, what: str, body: dict, *, timeout: float = 20.0) -> dict:
    """Ask whoever holds the mind one thing, starting a holder when nobody does. Raises Unreachable
    when it wasn't done, and Unsure when that can't be told."""
    # A job runs in the environment of the session it was started for, so that goes along.
    out = exchange(mind, {"what": what, "body": body, "env": dict(os.environ)}, timeout=timeout)
    if "error" in out:
        raise Unreachable(out["error"])
    return out["answer"]


def exchange(mind: dict, request: dict, *, timeout: float) -> dict:
    until = time.monotonic() + timeout
    with _greeted(State(mind["path"]), until) as line:
        line.settimeout(TOOL if request["what"] == "tool" else max(until - time.monotonic(), 0.01))
        try:
            line.sendall(json.dumps(request).encode() + b"\n")
            with line.makefile("rb") as answer:
                out = answer.readline()
        except OSError as e:
            raise Unsure(f"the process holding this mind didn't answer ({type(e).__name__}: {e})") from e
    if not out.endswith(b"\n"):
        raise Unsure("the process holding this mind stopped before it answered")
    return json.loads(out)


@contextmanager
def _greeted(state: State, until: float) -> Iterator[socket.socket]:
    """A line to whoever holds the mind, once they have greeted us."""
    started = None
    while (line := _connect(state.holder, until)) is None:
        if started is not None and started.poll():
            raise Unreachable(f"the process that holds this mind couldn't start ({_last_said(state)})")
        # One that ended well found another holding the mind. If that one has gone since, start again.
        if started is None or started.poll() == 0:
            started = start(state)
        if time.monotonic() > until:
            raise Unreachable(f"the process that holds this mind didn't start in time; see {state.holder_log}")
        time.sleep(0.01)
    with line:
        yield line


def _connect(folder: Path, until: float) -> socket.socket | None:
    """A line to the holder that listens in `folder`, or None when nobody there took us on."""
    try:
        entry = folder.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(entry.st_mode) or entry.st_uid != os.geteuid() or entry.st_mode & 0o077:
        raise Unreachable(f"others on this machine could answer in {folder}, so nothing was asked there. Delete it,"
                          " or make it a folder of your own that nobody else can enter")
    line = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        line.settimeout(max(until - time.monotonic(), 0.01))
        with short(folder) as at:
            line.connect(str(at / "socket"))
        if line.recv(len(GREETING)) == GREETING:
            return line
    except TimeoutError as e:
        raise Unreachable(f"the process holding this mind (pid {holding(folder) or 'unknown'}) isn't answering") from e
    except (FileNotFoundError, ConnectionError, BlockingIOError):   # gone, going, or too busy to queue for
        pass
    except BaseException:
        line.close()
        raise
    line.close()
    return None


def holding(folder: Path) -> int | None:
    """The process that last took hold of the mind, which may have gone since."""
    try:
        return int((folder / "lock").read_text())
    except (OSError, ValueError):
        return None


@contextmanager
def short(folder: Path) -> Iterator[Path]:
    """`folder`, by a path short enough for a socket in it to have an address."""
    if len(os.fsencode(folder / "socket")) <= LONGEST:
        yield folder
        return
    # Only the address is limited, not where it leads. /tmp, for when TMPDIR is long as well.
    base = tempfile.gettempdir()
    with tempfile.TemporaryDirectory(prefix="tapestry-", dir=base if len(os.fsencode(base)) < 70 else "/tmp") as tmp:
        link = Path(tmp) / "h"
        link.symlink_to(folder)
        yield link


def start(state: State) -> subprocess.Popen:
    """Start `tapestry hold` detached. It finds the mind from the environment, as this process did,
    and leaves at once if another holds it already."""
    python, env = _current_runtime()
    state.folder.mkdir(parents=True, exist_ok=True)
    with open(state.holder_log, "a") as log:
        child = subprocess.Popen([python, "-m", "tapestry.cli", "hold"], stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=log, start_new_session=True, cwd="/", env=env)
    threading.Thread(target=child.wait, daemon=True).start()   # or it stays a zombie while this process lives
    return child


def _current_runtime() -> tuple[str, dict[str, str]]:
    """The Python to start a holder with, and its environment: the plugin's newest runtime, which a
    tool server that has outlived an update isn't itself running from."""
    env = dict(os.environ)
    if lock := env.get(RUNTIME_LOCK):
        if (newest := newest_runtime(Path(lock).parent)) and (newest / "bin" / "python").exists():
            return str(newest / "bin" / "python"), {**env, RUNTIME_LOCK: str(newest / "in-use")}
    return sys.executable, env


def newest_runtime(runtime: Path) -> Path | None:
    """The runtime the launcher runs now, beside this one, or None when it names none."""
    try:
        return runtime.with_name("runtime-" + (runtime.parent / "built-from").read_text().strip())
    except OSError:
        return None


def _last_said(state: State) -> str:
    try:
        said = state.holder_log.read_text().split("\n")
    except OSError:
        said = []
    return next((line.strip() for line in reversed(said) if line.strip()), f"see {state.holder_log}")
