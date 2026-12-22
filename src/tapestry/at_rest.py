"""How a server keeps a mind's file encrypted on its disk (docs/primitives/MIND.md).

SQLCipher encrypts the file: every page of it, its write-ahead log and its journal, with a data key
that belongs to that mind alone. The data key is kept wrapped by the server's master key (Fernet, from
`cryptography`) in control.db, and the master key is kept by whoever runs the server, never among the
minds. An encryption key here is never a key an agent holds (docs/primitives/KEY.md), so this module
always says which it means.

None of this is used for a mind on its owner's own machine: it needs the `server` extra, and only a
mind given a data key is opened through it.

SQLite's locks don't work between two copies of the library in one process, so an encrypted file is
only ever opened here, and a plain one only here while it is being encrypted.
"""

from __future__ import annotations

import os
import secrets
from contextlib import closing
from itertools import zip_longest
from pathlib import Path
from typing import Iterator, Mapping

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from sqlcipher3 import dbapi2

PLAIN = b"SQLite format 3\0"   # how every unencrypted SQLite file starts
BESIDE = ("-wal", "-shm", "-journal")   # what SQLite may keep next to a file
# The settings a file is written with, said outright so that a later SQLCipher, whose own differ,
# still opens it.
SETTINGS = 4
# How much of a file a connection keeps decrypted in memory. Recall reads every vector, and with SQLite's
# own 2 MB a mind of 5,000 memories is decrypted again on each one (bench.at_rest).
CACHE_MB = 32


class WontOpen(RuntimeError):
    """An encrypted mind that can't be opened, or a master key that can't be used. Says why, and
    never what any key is."""


class DataKey:
    """The encryption key of one mind's file. It never shows itself, whatever prints it."""
    __slots__ = ("_raw",)

    def __init__(self, raw: bytes) -> None:
        if len(raw) != 32:
            raise ValueError("a data key is 32 bytes")
        self._raw = raw

    @classmethod
    def new(cls) -> "DataKey":
        return cls(secrets.token_bytes(32))

    def _literal(self) -> str:
        """As SQLCipher takes a raw key, which it uses as it is rather than deriving one from it."""
        return f"x'{self._raw.hex()}'"

    def __repr__(self) -> str:
        return "DataKey(hidden)"


class MasterKey:
    """What wraps every mind's data key on one server. While it is being replaced the old one still
    unwraps, and only the new one wraps."""

    def __init__(self, current: str, old: str | None = None) -> None:
        try:
            keys = [Fernet(k) for k in (current, old) if k is not None]
        except ValueError:
            raise WontOpen("the master key isn't one: make one with `tapestry server master-key make FILE`") from None
        self._keys, self.replacing = MultiFernet(keys), old is not None

    @classmethod
    def from_env(cls, env: Mapping[str, str], home: Path) -> "MasterKey | None":
        """The master key named by TAPESTRY_MASTER_KEY, or in the file TAPESTRY_MASTER_KEY_FILE names,
        and one being replaced by the same names with OLD_. None when there is none."""
        current, old = (_setting(env, name, home) for name in ("TAPESTRY_MASTER_KEY", "TAPESTRY_OLD_MASTER_KEY"))
        if current is None and old is not None:
            raise WontOpen("TAPESTRY_OLD_MASTER_KEY is set and TAPESTRY_MASTER_KEY isn't")
        return cls(current, old) if current is not None else None

    def wrap(self, key: DataKey) -> str:
        return self._keys.encrypt(key._raw).decode()

    def unwrap(self, wrapped: str) -> DataKey:
        try:
            return DataKey(self._keys.decrypt(wrapped))
        except InvalidToken:
            raise WontOpen("the master key here isn't the one its encryption key was wrapped with") from None

    def rewrap(self, wrapped: str) -> str:
        try:
            return self._keys.rotate(wrapped).decode()
        except InvalidToken:
            raise WontOpen("neither master key here is the one an encryption key was wrapped with") from None


def _setting(env: Mapping[str, str], name: str, home: Path) -> str | None:
    said, file = env.get(name), env.get(f"{name}_FILE")
    if said is not None and file is not None:
        raise WontOpen(f"{name} and {name}_FILE are both set: keep one")
    if file is not None:
        _away_from(home, Path(file))
        try:
            said = Path(file).read_text()
        except (OSError, UnicodeDecodeError) as e:
            raise WontOpen(f"the file {name}_FILE names can't be read ({type(e).__name__})") from None
    if said is not None and not said.strip():
        raise WontOpen(f"{name} is set and empty")
    return said.strip() if said is not None else None


def _away_from(home: Path, file: Path) -> None:
    if file.resolve().is_relative_to(home.resolve()):
        raise WontOpen(f"a master key is never kept beside the minds it opens: keep it outside {home}")


def make_master_key(file: Path, home: Path) -> None:
    """A new master key, in a new file only its owner can read. It is never printed."""
    _away_from(home, file)
    with open(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(Fernet.generate_key().decode() + "\n")


# -- an encrypted file -------------------------------------------------------------------

def connect(path: Path | str, key: DataKey, *, reading: bool = False, new: bool = False) -> dbapi2.Connection:
    """A connection to an encrypted file. One that is missing, empty or not opened by this key is
    refused, so an empty mind never stands in for one that couldn't be opened. Only `new` makes a
    file, and only where there is none."""
    path = Path(path).resolve()
    if new:
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    elif not path.is_file():
        raise WontOpen(f"there is no file at {path}, where an encrypted mind should be")
    elif not path.stat().st_size:
        raise WontOpen(f"{path} is empty, where an encrypted mind should be")
    db = dbapi2.connect(f"{path.as_uri()}?mode={'ro' if reading else 'rw'}", uri=True, isolation_level=None,
                        check_same_thread=False, timeout=30)
    try:
        db.execute(f'PRAGMA key = "{key._literal()}"')
        db.execute(f"PRAGMA cipher_compatibility = {SETTINGS}")
        db.execute(f"PRAGMA cache_size = {-CACHE_MB * 1024}")
        db.execute("SELECT count(*) FROM sqlite_master").fetchone()
        if new:
            db.execute("PRAGMA journal_mode=WAL")   # writes the first page, so the file is never empty
    except dbapi2.DatabaseError as e:
        db.close()
        if new:
            path.unlink()
        if e.sqlite_errorcode & 0xFF != dbapi2.SQLITE_NOTADB:
            raise
        raise WontOpen(f"{path} isn't opened by its encryption key: it is damaged, or another mind's file, "
                       "or not encrypted") from None
    except BaseException:
        db.close()
        raise
    return db


def is_plain(path: Path) -> bool:
    """Whether a file is an unencrypted SQLite file. Only for a file this process has no connection
    to: closing it here would let go of SQLite's locks on it."""
    with open(path, "rb") as f:
        return f.read(len(PLAIN)) == PLAIN


# -- encrypting a file that isn't --------------------------------------------------------

def encrypt(path: Path, key: DataKey) -> None:
    """Put an encrypted copy of the mind at `path` in its place, once the copy is proven the same.

    Interrupted anywhere, `path` is a whole mind: the plain one until the copy replaces it in one
    step, and the encrypted one after. Run again, it finishes whichever it was. The plain file is
    gone once replaced, though its blocks stay on the disk until something is written over them."""
    path = path.resolve()   # a link's target is what holds the words
    copy = path.with_name(path.name + ".encrypting")
    _clear(copy)            # what an interrupted run left
    if not is_plain(path):
        with closing(connect(path, key)) as db:
            _whole(db)
        return
    was = path.stat()
    with closing(_alone(path)) as plain:
        try:
            _copy(plain, copy, key)
            os.chown(copy, was.st_uid, was.st_gid)
            os.chmod(copy, was.st_mode & 0o777)
            _to_disk(copy)
            # An old write-ahead log would be read into whatever file has this name next.
            if left := [s for s in BESIDE if Path(f"{path}{s}").exists()]:
                raise RuntimeError(f"{path} still has {', '.join(left)} beside it, so it wasn't replaced")
            os.replace(copy, path)
        except Exception:
            _clear(copy)
            raise
    _to_disk(path.parent)


def bring_in(path: Path, to: Path, key: DataKey) -> None:
    """An encrypted copy, at `to`, of the plain mind at `path`, which stays where it is."""
    path = path.resolve()
    if not is_plain(path):
        raise WontOpen(f"{path} isn't an unencrypted mind")
    if to.exists():
        raise FileExistsError(f"there is already a file at {to}")
    try:
        with closing(_alone(path)) as plain:
            _copy(plain, to, key)
        _to_disk(to)
        _to_disk(to.parent)
    except Exception:
        _clear(to)
        raise


def _alone(path: Path) -> dbapi2.Connection:
    """A connection to a plain file that nothing else has open, or can write to until it closes, with
    its write-ahead log folded in and gone."""
    db = dbapi2.connect(f"{path.as_uri()}?mode=rw", uri=True, isolation_level=None, timeout=1)
    try:
        # Leaving WAL needs every other connection gone, and takes the -wal and -shm files away.
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("PRAGMA locking_mode=EXCLUSIVE")
        db.execute("BEGIN EXCLUSIVE")
        db.execute("COMMIT")   # the lock stays until the connection closes
        _whole(db, encrypted=False)
    except dbapi2.OperationalError as e:
        db.close()
        if e.sqlite_errorcode & 0xFF != dbapi2.SQLITE_BUSY:
            raise
        raise RuntimeError(f"something else has {path} open: stop it first") from None
    except BaseException:
        db.close()
        raise
    return db


def _copy(plain: dbapi2.Connection, copy: Path, key: DataKey) -> None:
    """Write an encrypted copy the way SQLCipher does, then open it afresh and compare everything."""
    with closing(connect(copy, key, new=True)) as db:   # made here, so no one else can read it
        db.execute("PRAGMA journal_mode=DELETE")
    plain.execute(f"PRAGMA cipher_default_compatibility = {SETTINGS}")
    plain.execute("ATTACH DATABASE ? AS copy KEY ?", (str(copy), key._literal()))
    plain.execute("PRAGMA copy.synchronous = OFF")   # the whole file is put on the disk at once, before it is used
    try:
        plain.execute("SELECT sqlcipher_export('copy')").fetchall()
        for kept in ("user_version", "application_id"):   # which the export leaves out
            plain.execute(f"PRAGMA copy.{kept} = {plain.execute(f'PRAGMA main.{kept}').fetchone()[0]}")
    finally:
        plain.execute("DETACH DATABASE copy")
    with closing(connect(copy, key)) as db:
        _whole(db)
        for a, b in zip_longest(_everything(plain), _everything(db)):
            if a != b:
                raise RuntimeError(f"the encrypted copy of {copy.name.removesuffix('.encrypting')} isn't the same "
                                   "as the mind, so nothing was replaced")


def _whole(db: dbapi2.Connection, *, encrypted: bool = True) -> None:
    """Every page is as it was written, the tables are sound, and the word index agrees with itself."""
    bad = db.execute("PRAGMA cipher_integrity_check").fetchall() if encrypted else []
    bad = bad or [r for r in db.execute("PRAGMA integrity_check") if r != ("ok",)]
    if bad:
        raise RuntimeError(f"the mind's file is damaged ({len(bad)} problems found), so nothing was replaced")
    for (name,) in db.execute("SELECT name FROM sqlite_master WHERE sql LIKE 'CREATE VIRTUAL TABLE%fts5%'").fetchall():
        db.execute(f'INSERT INTO "{name}"("{name}") VALUES (\'integrity-check\')')


def _everything(db: dbapi2.Connection) -> Iterator[tuple]:
    """All a file says, in an order two copies share: its schema, and every row of every table, the
    word index's own among them. Rows are in the order they were added, which some readings go by."""
    yield tuple(db.execute(f"PRAGMA main.{p}").fetchone()[0] for p in ("user_version", "application_id"))
    yield from db.execute("SELECT type, name, tbl_name, sql FROM main.sqlite_master ORDER BY type, name")
    tables = db.execute("SELECT name, type, wr FROM pragma_table_list WHERE schema='main'"
                        " AND type IN ('table', 'shadow') AND name <> 'sqlite_schema' ORDER BY name").fetchall()
    for name, _, without_rowid in tables:
        yield ("table", name)
        yield from db.execute(f'SELECT * FROM main."{name}"' + ("" if without_rowid else " ORDER BY rowid"))


def _clear(copy: Path) -> None:
    for s in ("", *BESIDE):
        Path(f"{copy}{s}").unlink(missing_ok=True)


def _to_disk(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
