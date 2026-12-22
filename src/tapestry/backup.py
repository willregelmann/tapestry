"""Nightly backups of every mind a server holds, and of its control.db (PLAN.md stage 6).

Each is copied with SQLite's own backup, which is safe while the server writes, into a dated file. The
copy of an encrypted mind is encrypted with the same data key, and is only of use with a control.db
that holds that key and the master key it is wrapped with, so control.db is copied too, and the
master key never is. Older copies than `--keep` are deleted, so forgetting reaches the backups within
that many days (docs/primitives/MEMORY.md: every copy kept for safekeeping catches up). Destroying a
data key reaches no sooner: until then a copy of control.db still holds it.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING

from tapestry import server

if TYPE_CHECKING:
    from tapestry.at_rest import DataKey, MasterKey


class Incomplete(RuntimeError):
    """Some minds couldn't be copied. Everything else was."""


def back_up(home: Path, to: Path, keep: int, now: float | None = None, master: MasterKey | None = None) -> list[Path]:
    """Copy every mind, then control.db, which so holds the key of every copy made. One mind that can't
    be copied doesn't keep the others from it; Incomplete then says which."""
    now = time.time() if now is None else now
    stamp = dt.datetime.fromtimestamp(now).strftime("%Y%m%d-%H%M%S")
    to.mkdir(parents=True, exist_ok=True)
    registry = server.Registry(home, master)
    made, failed = [], []
    with registry.hold():
        for m in registry.minds():
            dest = to / f"{m['id']}-{stamp}.db"
            try:
                key = registry.data_key(m["id"])
                if key is None and not Path(m["path"]).is_file():
                    continue   # made, and never opened yet
                _copy(Path(m["path"]), dest, key)
            except Exception as e:
                failed.append(f"{m['id']}: {type(e).__name__}: {e}")
                dest.unlink(missing_ok=True)
                continue
            made.append(dest)
        _copy(home / "control.db", to / f"control-{stamp}.db", None)
    for old in to.glob("*.db"):
        if old.stat().st_mtime < now - keep * 86400:
            old.unlink()
    if failed:
        raise Incomplete(f"{len(made)} minds were backed up and {len(failed)} weren't: {'; '.join(failed)}")
    return made


def _copy(path: Path, dest: Path, key: DataKey | None) -> None:
    if key is not None:
        from tapestry import at_rest
        with closing(at_rest.connect(path, key, reading=True)) as src, closing(at_rest.connect(dest, key, new=True)) as out:
            src.backup(out)
        return
    os.close(os.open(dest, os.O_WRONLY | os.O_CREAT, 0o600))
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as src, closing(sqlite3.connect(dest)) as out:
        src.backup(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="tapestry.backup")
    ap.add_argument("--to", required=True)
    ap.add_argument("--keep", type=int, default=14, help="days a copy is kept")
    ap.add_argument("--every", type=float, default=0, help="seconds between backups; 0 backs up once")
    ap.add_argument("--home", default=os.environ.get("TAPESTRY_SERVER_HOME") or str(Path.home() / ".tapestry-server"))
    a = ap.parse_args(argv)
    home = Path(a.home)
    try:
        master = server.master_key(home)
    except RuntimeError as e:
        print(f"Not backing up: {e}.", file=sys.stderr, flush=True)
        return 1
    while True:
        code, at = 0, dt.datetime.now().isoformat(timespec="seconds")
        try:
            made = back_up(home, Path(a.to), a.keep, master=master)
            print(f"{at} backed up {len(made)} minds", flush=True)
        except Incomplete as e:
            code = 1
            print(f"{at} BACKUP INCOMPLETE: {e}", file=sys.stderr, flush=True)
        if not a.every:
            return code
        time.sleep(a.every)


if __name__ == "__main__":
    sys.exit(main())
