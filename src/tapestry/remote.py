"""Reaching a mind on a Tapestry server (PLAN.md stage 6).

A machine connected to a server keeps its sign-in there, in `remote.json` beside its own state
(docs/primitives/KEY.md: the host holds a key, and shows it to no one). Everything the hooks and tools would
do to a mind on this machine is sent there instead, and the server does it with the same code. How a
machine signs in, stays signed in and lets go is `machine_signin`'s.
"""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterator, TextIO

if TYPE_CHECKING:
    from machine_signin import SignIn

SCOPE = "tapestry"
SOFTWARE_ID = "tapestry"
WAIT = 15 * 60          # as long as the server keeps a request waiting for approval


class Unreachable(Exception):
    """The server couldn't be reached, or refused this machine's key. Nothing was done."""


class Unsure(Unreachable):
    """The mind was asked and no answer came, so whether it was done isn't known."""


KNOWN = ("url", "mind_id", "mind", "access")   # what is needed of this machine's key when the server can't be asked


def config_file(home: Path) -> Path:
    return home / "remote.json"


@contextmanager
def _signed_in(home: Path) -> Iterator[SignIn]:
    """This machine's sign-in, with what it can't do raised as Unreachable. Imported only here, because
    every hook would wait for it and only a machine connected to a server needs it."""
    from machine_signin import SignIn, SignInError
    try:
        yield SignIn(config_file(home))
    except SignInError as e:
        raise Unreachable(str(e)) from e


def configured(home: Path) -> dict | None:
    """The server this machine reaches its mind on, or None when the mind is on this machine."""
    if not config_file(home).is_file():
        return None
    with _signed_in(home) as signin:
        known = signin.known
    return {"home": str(home), **{k: v for k, v in known.items() if k in KNOWN}} if known else None


def connect(home: Path, url: str, name: str, *, browse: Callable[[str], object], pasted: TextIO | None = None,
            said: Callable[[str], object] = print, wait: float = WAIT) -> dict:
    """Ask the server for a key for this machine, named `name`, and keep what it gives once the
    person approves it in the browser. Returns what the server says the key is."""
    url = url.rstrip("/")
    with _signed_in(home) as signin:
        signin.connect(url, name=name, scope=SCOPE, resource=f"{url}/mcp", software_id=SOFTWARE_ID,
                       browse=browse, pasted=pasted, say=said, wait=wait)
    return _learn({"url": url, "home": str(home)})


def _learn(server: dict) -> dict:
    """Ask the server what this machine's key is, and keep what it says beside the key, so it is
    still known when the server can't be reached."""
    with _signed_in(Path(server["home"])) as signin:
        return signin.who("/v1/whoami")


def disconnect(home: Path) -> None:
    """Give up this machine's key. Raises Unreachable when the server couldn't be told, so the key
    still stands there; the machine has let go of it all the same."""
    with _signed_in(home) as signin:
        signin.disconnect()


def call(server: dict, what: str, body: dict, *, timeout: float = 20.0) -> dict:
    """Make one request of whoever holds the mind: a server, or a process on this machine for a mind
    kept here (`local.mind`). Raises Unreachable when it couldn't be made or was refused."""
    if "path" in server:
        from tapestry import local
        return local.call(server, what, body, timeout=timeout)
    if "home" not in server:
        raise Unreachable(server.get("why") or "this machine has no key to the memory server")
    with _signed_in(Path(server["home"])) as signin:
        return signin.post(f"/v1/{what}", body, timeout=timeout)


# -- turns this machine holds until the server can be reached --------------------------------

BATCH = 200


class Outbox:
    """Turns, and ends of sessions, that this machine holds until it reaches the mind they belong to
    (docs/primitives/MIND.md: a mind is behind only while a machine holds turns it couldn't add).

    Kept in a file of one JSON line each, so they outlive the process and a restart. Each line says
    which mind it is for, so one held for a mind is never sent to another this machine is connected to
    later. Adding is an append under a short lock, so it never waits on the network; one sender at a
    time, in any process, sends them in order and drops each once the server has it. A turn sent twice
    is added once, since the server keys turns.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._why = path.with_name(path.name + ".why")   # why the last send stopped, for every process to say

    def _flock(self, suffix: str, *, wait: bool = True):
        import fcntl
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path.with_name(self.path.name + suffix), "a")
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            fh.close()
            return None
        return fh

    def add(self, item: dict, server: dict) -> None:
        to = {k: server[k] for k in ("url", "mind_id") if k in server}
        lock = self._flock(".lock")
        try:
            # What was said is private, so only the owner of this machine's account can read it.
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a") as fh:
                fh.write(json.dumps({**item, "to": to}) + "\n")
        finally:
            lock.close()

    def _lines(self, server: dict | None) -> list[str]:
        """The lines held for this server's mind, oldest first, or every line. A line matches on
        what was known when it was held: before a key is approved, only the server's address is."""
        try:
            lines = [line for line in self.path.read_text().splitlines() if line.strip()]
        except FileNotFoundError:
            return []
        return [line for line in lines if server is None or all(
            server.get(k, v) == v for k, v in (json.loads(line).get("to") or {}).items())]

    def pending(self, server: dict | None = None) -> list[dict]:
        return [json.loads(line) for line in self._lines(server)]

    def waiting(self, server: dict | None = None) -> int:
        """How many turns are waiting."""
        return sum(len(i.get("turns") or []) for i in self.pending(server))

    def behind(self, server: dict) -> tuple[int, str | None]:
        """How many turns a send couldn't deliver, and why. Turns merely on their way aren't behind."""
        try:
            return self.waiting(server), self._why.read_text()
        except FileNotFoundError:
            return 0, None

    def _drop(self, sent: list[str]) -> None:
        gone = set(sent)
        tmp = self.path.with_name(self.path.name + ".tmp")
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fh:
            fh.write("".join(line + "\n" for line in self._lines(None) if line not in gone))
        tmp.replace(self.path)

    def send(self, server: dict, *, timeout: float = 60.0) -> None:
        """Send what is held for this server's mind, in order, until it has it all or can't be
        reached. Returns at once when another sender is at it, which sends what was just added too."""
        sender = self._flock(".send", wait=False)
        if sender is None:
            return
        try:
            while True:
                lock = self._flock(".lock")
                try:
                    if not (lines := self._lines(server)):
                        self._why.unlink(missing_ok=True)
                        sender.close()   # while nothing can be added, so nothing added is left for nobody
                        return
                finally:
                    lock.close()
                try:
                    if "access" not in server:
                        server = {**server, **_learn(server)}
                        continue
                    sent = lines if server["access"] == "read" else self._deliver(server, lines, timeout)
                except Exception as e:
                    self._why.write_text(str(e) if isinstance(e, Unreachable) else f"{type(e).__name__}: {e}")
                    raise
                lock = self._flock(".lock")
                try:
                    self._drop(sent)
                finally:
                    lock.close()
        except Unreachable:
            pass
        finally:
            sender.close()

    @staticmethod
    def _deliver(server: dict, lines: list[str], timeout: float) -> list[str]:
        """Send the first of these, with the turns of the same session that follow it, up to a batch.
        Returns the lines the server now has."""
        first, *rest = [json.loads(line) for line in lines]
        where = {k: v for k, v in first.items() if k not in ("to", "turns", "end")}
        if first.get("end"):
            call(server, "end", where, timeout=timeout)
            return lines[:1]
        turns, n = list(first["turns"]), 1
        for item in rest:
            if item.get("end") or item["session"] != first["session"] or len(turns) + len(item["turns"]) > BATCH:
                break
            turns, n = turns + item["turns"], n + 1
        call(server, "turns", {**where, "turns": turns}, timeout=timeout)
        return lines[:n]


def behind_notice(waiting: int, why: str | None) -> str:
    if not waiting:
        return ""
    return (f"[MEMORY IS BEHIND: {waiting} {'turn' if waiting == 1 else 'turns'} from this machine haven't reached "
            f"the mind yet{f' ({why})' if why else ''}. They are kept here and added as soon as it can be "
            "reached; until then, recall doesn't know what was said in them.]")
