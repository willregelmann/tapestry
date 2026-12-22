"""The process that holds a mind on this machine, for hooks and tools that come and go.

Each Claude Code hook is a process that lives for one moment. This one stays between them, with the
mind open and the embedding model loaded, and answers what a server would be asked, in the same
words (`served.MOMENTS`). Callers find it, and start it, through `tapestry.local`.

One holds each mind. Whoever has the lock in the mind's holder folder is the holder, and the system
lets go of a lock when its process ends, however that happens, so a holder that crashed leaves
nothing to clear up: the next takes the lock and replaces the socket it left. Only the lock's owner
ever touches the socket.

It stops by itself, once everybody it took on has their answer:
- when nothing has asked it anything for IDLE seconds;
- when what it runs from was replaced, by a plugin update or, in a checkout, by an edit;
- when its socket is no longer where callers look, because the mind's folder went or was replaced.

It never does background work (docs/interfaces/JOBS.md). It starts that as a hook used to, in a
process of its own, which goes on when the holder stops and never keeps it from answering.
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import signal
import socketserver
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator, Mapping

from tapestry import local
from tapestry.moment import Where
from tapestry.state import State

if TYPE_CHECKING:
    from tapestry.mind import Mind
    from tapestry.served import Attached

logger = logging.getLogger(__name__)

IDLE = 30 * 60        # seconds, unless TAPESTRY_HOLD_FOR says otherwise
LOOK = 5.0            # seconds between looks at whether to stop, when nobody calls
SETTLE = 1.0          # seconds callers are kept waiting for others to finish, so that it can be replaced
GIVE_UP = 30.0        # seconds to wait for a holder that is stopping, or hasn't started listening

OpenMind = Callable[[], "Mind"]
Attach = Callable[["Mind", Mapping[str, str]], "Attached"]


class Held:
    """The mind, open as many times as it is used at once, so nobody waits for another's request: a
    tool that reads a long source holds up no prompt. Between requests it stays open."""

    def __init__(self, path: Path, open_mind: OpenMind, attach: Attach) -> None:
        self.path, self._open, self._attach = path, open_mind, attach
        self._idle: list[tuple[Mind, tuple | None]] = []
        self._lock = threading.Lock()

    def reply(self, request: dict) -> dict:
        """The answer to one request, or why there is none."""
        try:
            with self.mind() as mind:
                from tapestry.served import MOMENTS
                # What is started for the caller runs from this process's runtime, whichever theirs is.
                own = {k: v for k, v in os.environ.items() if k == local.RUNTIME_LOCK}
                body, env = request["body"], {k: v for k, v in request["env"].items() if k != local.RUNTIME_LOCK} | own
                return {"answer": MOMENTS[request["what"]](self._attach(mind, env), Where.named(body), body)}
        except Exception as e:
            logger.exception("a request couldn't be answered")
            return {"error": str(e) if isinstance(e, CantOpen) else f"{type(e).__name__}: {e}"}

    @contextmanager
    def mind(self) -> Iterator["Mind"]:
        mind, file = self._take()
        try:
            yield mind
        except BaseException:
            mind.close()
            raise
        with self._lock:
            self._idle.append((mind, file))

    def _take(self) -> tuple["Mind", tuple | None]:
        """The mind as opened before, or opened again when its file isn't the one that was opened: what
        is written to a file that was replaced is lost."""
        with self._lock:
            while self._idle:
                mind, file = self._idle.pop()
                if file == self._file():
                    return mind, file
                mind.close()
        try:
            return self._open(), self._file()
        except Exception as e:
            raise CantOpen(f"tapestry couldn't open ({type(e).__name__}: {e})") from e

    def _file(self) -> tuple | None:
        return _identity(self.path)

    def close(self) -> None:
        with self._lock:
            while self._idle:
                self._idle.pop()[0].close()


class CantOpen(RuntimeError):
    pass


class _Caller(socketserver.StreamRequestHandler):
    timeout = 60   # for a caller that was greeted and then says nothing

    def handle(self) -> None:
        self.wfile.write(local.GREETING)
        if (line := self.rfile.readline()).endswith(b"\n"):
            self.wfile.write(json.dumps(self.server.held.reply(json.loads(line))).encode() + b"\n")


class _Holder(socketserver.ThreadingUnixStreamServer):
    request_queue_size = 128

    def __init__(self, folder: Path, held: Held, idle: float) -> None:
        self.held, self._idle = held, idle
        self.timeout = min(LOOK, idle / 4)
        self._busy, self._last, self._count = 0, time.monotonic(), threading.Condition()
        self._socket = folder / "socket"
        self._socket.unlink(missing_ok=True)   # what a holder that crashed left
        with local.short(folder) as at:
            super().__init__(str(at / "socket"), _Caller)
        self._socket.chmod(0o600)
        self._ours = _identity(self._socket)

    def process_request(self, request, client_address) -> None:
        with self._count:
            self._busy += 1
        super().process_request(request, client_address)

    def shutdown_request(self, request) -> None:
        super().shutdown_request(request)
        with self._count:
            self._busy -= 1
            self._last = time.monotonic()
            self._count.notify()

    def handle_error(self, request, client_address) -> None:
        logger.warning("a caller was lost", exc_info=True)   # it stopped waiting

    def serve(self) -> str:
        """Answer until there is a reason to stop, and say what it was. Whoever waited while this was
        starting is answered first, however long that took."""
        self._last = time.monotonic()
        while True:
            self.handle_request()
            if why := self._why_stop():
                return why

    def _why_stop(self) -> str | None:
        if _identity(self._socket) != self._ours:
            why = "callers no longer look here"
        elif _outdated():
            why = "there is a newer version"
        else:
            with self._count:
                unused = 0 if self._busy else time.monotonic() - self._last
            return f"unused for {unused:.0f} seconds" if unused >= self._idle else None
        # Callers that never pause would keep it here for ever, so new ones wait a moment while it
        # finishes with the rest. When one of those takes longer, it goes on answering and looks again.
        with self._count:
            return why if self._count.wait_for(lambda: not self._busy, SETTLE) else None

    def server_close(self) -> None:
        """Stop taking callers on, then wait for those already greeted. One still in the queue is never
        greeted, so it asks the next holder."""
        if _identity(self._socket) == self._ours:
            self._socket.unlink(missing_ok=True)
        super().server_close()


def hold(path: Path, open_mind: OpenMind, attach: Attach) -> int:
    """Hold the mind at `path` until it isn't needed. Returns at once when another process does."""
    folder = State(path).holder
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.mkdir(mode=0o700, exist_ok=True)
    lock = _lock(folder)
    if lock is None:
        return 0
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(process)d %(message)s")
    held = Held(path, open_mind, attach)
    server = _Holder(folder, held, float(os.environ.get("TAPESTRY_HOLD_FOR") or IDLE))
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    why = "told to"
    try:
        logger.info("holding %s", path)
        try:
            with held.mind():   # so the first caller, who is waiting already, doesn't wait for it later
                pass
        except CantOpen as e:
            logger.warning("%s; whoever asks is told", e)
        why = server.serve()
    finally:
        server.server_close()
        held.close()
        logger.info("letting go: %s", why)
    return 0


def _lock(folder: Path) -> Any:
    """The lock that makes this process the holder, or None when another holds the mind."""
    lock, until = open(folder / "lock", "a+"), time.monotonic() + GIVE_UP
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if (folder / "socket").exists():
                return None
            if time.monotonic() > until:
                raise SystemExit(f"process {local.holding(folder)} has the mind and doesn't answer")
            time.sleep(0.01)
            continue
        lock.truncate(0)
        lock.write(str(os.getpid()))
        lock.flush()
        return lock


def _identity(file: Path) -> tuple | None:
    try:
        at = file.stat()
    except FileNotFoundError:
        return None
    return at.st_dev, at.st_ino


def _outdated() -> bool:
    """Whether the launcher has a newer runtime than the one this process runs from, or in a checkout,
    which has none, whether the code has changed since this process loaded it."""
    if lock := os.environ.get(local.RUNTIME_LOCK):
        return local.newest_runtime(Path(lock).parent) not in (None, Path(lock).parent)
    return _changed() != _LOADED


def _changed() -> int | None:
    try:
        return max(f.stat().st_mtime_ns for f in Path(__file__).parent.rglob("*.py"))
    except (FileNotFoundError, ValueError):   # changing as we look
        return None


_LOADED = _changed()
