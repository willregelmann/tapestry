"""Minds a server keeps encrypted (tapestry.at_rest; docs/primitives/MIND.md, docs/interfaces/SIGN_IN.md)."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import traceback
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from tapestry import at_rest, backup, cli, episode, jobs, server, signin
from tapestry.at_rest import DataKey, MasterKey, WontOpen
from tapestry.mind import Mind, Unreadable
from tapestry.state import State
from tests.test_mind import toy_encode

SECRET = "Marmalade is kept behind the zebra crossing"   # in no schema, and in no other test's words
WORDS = (b"armalade", b"zebra")


def new_master() -> str:
    return Fernet.generate_key().decode()


@pytest.fixture(autouse=True)
def no_master_key_of_this_machine(monkeypatch):
    for name in ("TAPESTRY_MASTER_KEY", "TAPESTRY_OLD_MASTER_KEY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(f"{name}_FILE", raising=False)


@pytest.fixture
def home(tmp_path):
    return tmp_path / "server"


def open_server(home, master: str | None, old: str | None = None) -> server.Server:
    return server.Server(home, encode=toy_encode, model_tag="toy", background=False,
                         master=MasterKey(master, old) if master else None)


@contextlib.contextmanager
def serving(home, master=None, old=None):
    app = open_server(home, master, old)
    try:
        yield app
    finally:
        app.close()


def add(app, name="will", login="will") -> dict:
    owner = app.registry.open_account(4417, login)
    return app.registry.add_mind(owner["id"], name)


def fill(mind: Mind) -> None:
    ep = mind.episode("s1", "atlas")
    ep.add_turn("t1", "user", SECRET + ", said aloud.")
    first = mind.remember(SECRET, source="user", topics=[mind.topics()[0]["name"]] if mind.topics() else [])
    mind.remember("Atlas deploys to Fly.io.", source="user", associate=[first])
    gone = mind.remember("Quokkas run the night shift.", source="user")
    mind.forget(gone)   # leaves a gap in the rows


def raw(path) -> bytes:
    return b"".join(p.read_bytes() for p in (Path(f"{path}{s}") for s in ("", *at_rest.BESIDE)) if p.exists())


def everything(path, key=None) -> list:
    """What a mind's file says, however it is kept."""
    db = at_rest.connect(path, key) if key else sqlite3.connect(path)
    with contextlib.closing(db):
        return list(at_rest._everything(db))


def plain_server(home) -> dict:
    """A server from before it had a master key, holding one mind that has been used."""
    with serving(home) as app:
        row = add(app)
        fill(app.served(row).mind)
    return row


# -- what is on the disk ----------------------------------------------------------------

def test_nothing_a_mind_holds_can_be_read_in_its_file_or_its_write_ahead_log(home):
    with serving(home, new_master()) as app:
        row = add(app)
        mind = app.served(row).mind
        fill(mind)
        mind.remember("Zebra crossings are repainted in marmalade.", source="user")
        assert Path(f"{row['path']}-wal").stat().st_size > 0   # which is only there so far
        held = raw(row["path"])
        assert not any(w in held for w in WORDS) and b"CREATE TABLE" not in held and at_rest.PLAIN not in held
        assert SECRET in [r.content for r in mind.recall("marmalade zebra")]
        mind.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        assert not any(w in raw(row["path"]) for w in WORDS)


def test_the_same_check_finds_the_words_of_a_mind_that_isnt_encrypted(home):
    with serving(home) as app:
        row = add(app)
        fill(app.served(row).mind)
        assert all(w in raw(row["path"]) for w in WORDS)


def test_an_encrypted_mind_keeps_every_rule_the_store_holds(home):
    """Its library is another one than sqlite3, with errors of its own."""
    with serving(home, new_master()) as app:
        row = add(app)
        s = app.served(row)
        fill(s.mind)
        with pytest.raises(s.mind.db.IntegrityError, match="never edited"):
            s.mind.db.execute("UPDATE memories SET content='x'")
        assert s.mind.db.execute("PRAGMA secure_delete").fetchone()[0] == 1
        assert s.mind.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        reading = app._open_reading(s)
        with pytest.raises(reading.db.OperationalError) as refused:
            reading.remember("Not to be kept.", source="user")
        assert reading.refused(refused.value) and not s.mind.refused(refused.value)
        assert [r.content for r in reading.recall("marmalade")][0] == SECRET
        reading.close()


def test_a_read_only_key_to_an_encrypted_mind_is_told_nothing_was_recorded(home):
    with serving(home, new_master()) as app:
        row = add(app)
        key = {"id": "k1", "mind_id": row["id"], "mind": "will", "name": "Ash on laptop", "access": "read",
               "account_id": row["account_id"], "path": row["path"]}
        code, out = app.handle_key(key, "turns", {"session": "s1", "turns": [
            {"key": "t1", "source": "user", "text": "hello"}]})
        assert code == 403 and "nothing was recorded" in out["error"]


def test_background_work_draws_in_an_encrypted_mind(home, monkeypatch):
    with serving(home, new_master()) as app:
        s = app.served(add(app))
        fill(s.mind)
        monkeypatch.setattr(episode, "QUIET", 0)
        asked = []
        app.drawer = object()
        monkeypatch.setattr(jobs.consolidate, "consolidate", lambda mind, drawer: asked.append(mind.content(1)) or {})
        app.start_jobs(s, when_quiet=True)
        app._jobs[s.id].join(20)
        assert s.state.behind.peek() == []
        app.start_jobs(s)
        app._jobs[s.id].join(20)
        assert s.state.behind.peek() == [] and asked and set(asked) == {SECRET}


def test_a_version_2_mind_that_is_encrypted_leaves_no_plain_copy_when_it_is_brought_up_to_date(tmp_path):
    path, key = tmp_path / "old.db", DataKey.new()
    old = sqlite3.connect(path)
    old.executescript((Path(__file__).parent / "fixtures" / "mind_v2.sql").read_text())
    old.execute("INSERT INTO memories(id, content, key, created_at) VALUES (1, ?, 'note-1', 12)", (SECRET,))
    old.execute("INSERT INTO evidence(memory_id, kind, source, ts) VALUES (1, 'observe', 'user', 12)")
    old.commit()
    old.close()
    at_rest.encrypt(path, key)
    mind = Mind(path, encode=toy_encode, model_tag="toy", data_key=key)
    assert mind.content(1) == SECRET
    mind.close()
    [copy] = tmp_path.glob("old.db.v2-*.bak")
    with contextlib.closing(at_rest.connect(copy, key)) as db:
        assert db.execute("SELECT content FROM memories").fetchall() == [(SECRET,)]
    assert not any(w in raw(copy) + raw(path) for w in WORDS)


# -- a key that is missing or wrong --------------------------------------------------------

def test_a_mind_that_cant_be_opened_is_refused_and_never_replaced_by_an_empty_one(home):
    """docs/primitives/MIND.md"""
    master = new_master()
    with serving(home, master) as app:
        row = add(app)
        fill(app.served(row).mind)
    before = Path(row["path"]).read_bytes()
    for wrong in (None, new_master()):
        with pytest.raises(WontOpen, match="'will'"):
            open_server(home, wrong)
        reg = server.Registry(home, MasterKey(wrong) if wrong else None)
        with pytest.raises(WontOpen):
            reg.data_key(row["id"])
        with pytest.raises(WontOpen):   # nor is another mind made that some other key would open, or none
            reg.add_mind(row["account_id"], "ash")
    assert [m["name"] for m in server.Registry(home).minds()] == ["will"]
    assert Path(row["path"]).read_bytes() == before and list((home / "minds").glob("*.db")) == [Path(row["path"])]


@pytest.mark.parametrize("harm", ["missing", "empty", "another mind's", "plain", "damaged"])
def test_an_encrypted_mind_whose_file_isnt_its_own_is_refused_and_left_as_it_was(home, harm):
    master = new_master()
    with serving(home, master) as app:
        row, other = add(app), add(app, "ash")
        fill(app.served(row).mind)
        app.served(other)
    path = Path(row["path"])
    if harm == "missing":
        path.unlink()
    elif harm == "empty":
        path.write_bytes(b"")
    elif harm == "another mind's":
        shutil.copy(other["path"], path)
    elif harm == "plain":
        path.unlink()
        Mind(path, encode=toy_encode, model_tag="toy").close()
    else:
        path.write_bytes(b"\0" * 4096 + path.read_bytes()[4096:])
    before = path.read_bytes() if path.exists() else None
    with serving(home, master) as app:
        for _ in range(2):
            with pytest.raises(WontOpen):
                app.served(row)
        assert app.served(other).mind.topics() == []   # one that can't be opened keeps no other from it
    assert (path.read_bytes() if path.exists() else None) == before
    with pytest.raises((WontOpen, Unreadable)):
        Mind.reading(path, encode=toy_encode, model_tag="toy", data_key=DataKey.new())


def test_no_key_shows_in_an_error_a_log_a_printed_object_or_what_the_account_sees(home, caplog, capfd):
    master = new_master()
    with serving(home, master) as app:
        row = add(app)
        fill(app.served(row).mind)
        key = app.registry.data_key(row["id"])
        shown = [repr(key), str(key), repr(app.registry.master), repr(vars(app.served(row).mind)), json.dumps(app.account_view(
            app.registry.accounts()[0])), repr(app.registry.minds()), repr(app.registry.mind(row["account_id"], "will"))]
        with app.registry._db() as db:
            [token] = [r[0] for r in db.execute("SELECT data_key FROM minds")]
    for attempt in (lambda: open_server(home, new_master()), lambda: MasterKey(master[:-3]),
                    lambda: at_rest.connect(row["path"], DataKey(bytes(32))),
                    lambda: MasterKey.from_env({"TAPESTRY_MASTER_KEY": master + "x"}, home)):
        with pytest.raises(WontOpen) as e:
            attempt()
        shown.append("".join(traceback.format_exception(e.value)))
    shown.append(caplog.text + "".join(capfd.readouterr()))
    secrets = (master, master[:-3], key._raw.hex(), str(key._raw), token)
    assert not [s for s in secrets if any(s in text for text in shown)]
    control = (home / "control.db").read_bytes()
    assert master.encode() not in control and key._raw not in control and key._raw.hex().encode() not in control


# -- the master key --------------------------------------------------------------------------

def test_the_master_key_comes_from_the_environment_or_a_file_and_never_from_beside_the_minds(tmp_path, home):
    file = tmp_path / "keys" / "master"
    file.parent.mkdir()
    at_rest.make_master_key(file, home)
    assert file.stat().st_mode & 0o777 == 0o600
    wrapped = MasterKey(file.read_text().strip()).wrap(key := DataKey.new())
    for env in ({"TAPESTRY_MASTER_KEY_FILE": str(file)}, {"TAPESTRY_MASTER_KEY": file.read_text()}):
        assert MasterKey.from_env(env, home).unwrap(wrapped)._raw == key._raw
    assert MasterKey.from_env({}, home) is None
    with pytest.raises(FileExistsError):
        at_rest.make_master_key(file, home)
    home.mkdir()
    with pytest.raises(WontOpen, match="never kept beside the minds"):
        at_rest.make_master_key(home / "master", home)
    shutil.copy(file, home / "master")
    (tmp_path / "link").symlink_to(home / "master")
    for bad in ({"TAPESTRY_MASTER_KEY_FILE": str(home / "master")}, {"TAPESTRY_MASTER_KEY_FILE": str(tmp_path / "link")},
                {"TAPESTRY_MASTER_KEY": ""}, {"TAPESTRY_MASTER_KEY_FILE": str(tmp_path / "none")},
                {"TAPESTRY_MASTER_KEY": new_master(), "TAPESTRY_MASTER_KEY_FILE": str(file)},
                {"TAPESTRY_OLD_MASTER_KEY": new_master()}):
        with pytest.raises(WontOpen):
            MasterKey.from_env(bad, home)


def test_what_the_server_starts_is_never_handed_its_master_key(home, monkeypatch):
    monkeypatch.setenv("TAPESTRY_MASTER_KEY", new_master())
    assert server.master_key(home) is not None
    assert not [n for n in os.environ if "MASTER_KEY" in n]


def test_rotating_the_master_key_leaves_the_old_one_opening_nothing_kept_here(home, monkeypatch, capsys):
    old, new = new_master(), new_master()
    with serving(home, old) as app:
        rows = [add(app), add(app, "ash")]
        fill(app.served(rows[0]).mind)
    before = Path(rows[0]["path"]).read_bytes()
    shutil.copy(home / "control.db", home.parent / "control-before.db")
    with serving(home, new, old) as app:   # both work until it is done, with the server running
        monkeypatch.setenv("TAPESTRY_MASTER_KEY", new)
        monkeypatch.setenv("TAPESTRY_OLD_MASTER_KEY", old)
        assert cli.main(["server", "--home", str(home), "master-key", "rotate"]) == 0
        assert app.served(rows[0]).mind.content(1) == SECRET
    said = capsys.readouterr().out
    assert "2 minds" in said and old not in said and new not in said
    with pytest.raises(WontOpen):
        open_server(home, old)
    with serving(home, new) as app:
        assert app.served(rows[0]).mind.content(1) == SECRET
    assert Path(rows[0]["path"]).stat().st_size == len(before)   # the files aren't rewritten
    # A copy of control.db from before is still opened by the old one: destroying that is what ends it.
    shutil.copy(home.parent / "control-before.db", home / "control.db")
    with serving(home, old) as app:
        assert app.served(rows[0]).mind.content(1) == SECRET


def test_a_rotation_that_cant_finish_changes_nothing(home):
    first, second = new_master(), new_master()
    with serving(home, first) as app:
        rows = [add(app), add(app, "ash")]
    with contextlib.closing(sqlite3.connect(home / "control.db")) as db, db:
        db.execute("UPDATE minds SET data_key=? WHERE id=?", (MasterKey(new_master()).wrap(DataKey.new()), rows[1]["id"]))
    with pytest.raises(WontOpen):
        server.Registry(home, MasterKey(second, first)).rewrap()
    assert server.Registry(home, MasterKey(first)).data_key(rows[0]["id"])


# -- encrypting a mind that isn't -------------------------------------------------------------

def test_encrypting_a_mind_keeps_everything_it_holds_and_takes_the_plain_file_away(home, monkeypatch, capsys):
    row = plain_server(home)
    before = everything(row["path"])
    Path(row["path"]).chmod(0o640)
    monkeypatch.setenv("TAPESTRY_MASTER_KEY", new_master())
    master = os.environ["TAPESTRY_MASTER_KEY"]
    assert cli.main(["server", "--home", str(home), "mind", "encrypt", "--all"]) == 0
    assert "now encrypted" in capsys.readouterr().out
    held = b"".join(p.read_bytes() for p in home.rglob("*") if p.is_file() and p.parent.name == "minds")
    assert not any(w in held for w in WORDS)
    assert Path(row["path"]).stat().st_mode & 0o777 == 0o640
    with serving(home, master) as app:
        assert app.registry.minds()[0]["encrypted"]
        assert "Encrypted the file of the mind 'will'" in app.registry.history(row["account_id"])[0]["what"]
        assert everything(row["path"], app.registry.data_key(row["id"])) == before
        assert app.served(row).mind.recall("marmalade")[0].content == SECRET
        assert app.served(row).mind.episode("s1").turns()[0]["text"].startswith(SECRET)
    monkeypatch.setenv("TAPESTRY_MASTER_KEY", master)
    assert cli.main(["server", "--home", str(home), "mind", "encrypt", "--all"]) == 0
    assert "already encrypted" in capsys.readouterr().out


def test_what_was_only_in_the_write_ahead_log_is_encrypted_with_the_rest(home):
    """A server that was killed leaves its last writes there."""
    row = plain_server(home)
    kept = home.parent / "killed"
    mind = Mind(row["path"], encode=toy_encode, model_tag="toy")
    mind.remember("Written just before the end.", source="user")
    kept.mkdir()
    for s in ("", "-wal"):
        shutil.copy(f"{row['path']}{s}", kept / f"m{s}")
    mind.close()
    for s in ("", "-wal"):
        shutil.copy(kept / f"m{s}", f"{row['path']}{s}")
    assert Path(f"{row['path']}-wal").stat().st_size
    reg = server.Registry(home, MasterKey(new_master()))
    assert reg.encrypt(row["id"])
    assert not [s for s in at_rest.BESIDE if Path(f"{row['path']}{s}").exists()]
    with contextlib.closing(at_rest.connect(row["path"], reg.data_key(row["id"]))) as db:
        assert ("Written just before the end.",) in db.execute("SELECT content FROM memories").fetchall()


# Every point at which encrypting could be cut off, as (what is called, on which call).
CUTS = [(at_rest, "_alone", 1), (at_rest, "_copy", 1), (at_rest, "_whole", 2), (at_rest, "_everything", 2),
        (at_rest.os, "chown", 1), (at_rest, "_to_disk", 1), (at_rest.os, "replace", 1), (at_rest, "_to_disk", 2),
        (server.Registry, "_record", 1)]


@pytest.mark.parametrize("end", ["killed", "failed"])
@pytest.mark.parametrize("cut", range(len(CUTS)), ids=lambda i: f"{CUTS[i][1]}-{CUTS[i][2]}")
def test_encrypting_cut_off_anywhere_loses_nothing_and_can_be_run_again(home, cut, end):
    row, master = plain_server(home), new_master()
    before = everything(row["path"])
    child = os.fork()   # a process of its own, which dies there with nothing unwound
    if not child:
        try:
            where, name, nth = CUTS[cut]
            real, calls = getattr(where, name), []
            def cutting(*a, **k):
                calls.append(1)
                if len(calls) == nth:
                    if end == "killed":
                        os.kill(os.getpid(), signal.SIGKILL)
                    raise OSError("no space left on the device")
                return real(*a, **k)
            setattr(where, name, cutting)
            server.Registry(home, MasterKey(master)).encrypt(row["id"])
        except OSError:
            os._exit(7)
        finally:
            os._exit(1)
    status = os.waitpid(child, 0)[1]
    assert os.WIFSIGNALED(status) if end == "killed" else os.WEXITSTATUS(status) == 7
    path, reg = Path(row["path"]), server.Registry(home, MasterKey(master))
    if at_rest.is_plain(path):
        if end == "failed":   # left as it was, still served
            with serving(home, master) as app:
                assert not app.registry.minds()[0]["encrypted"] and app.served(row).mind.content(1) == SECRET
        assert everything(path) == before
    if end == "killed":   # refused until it is finished, and never opened as an empty one
        with serving(home, master) as app, pytest.raises(WontOpen, match="interrupted"):
            app.served(row)
    assert reg.encrypt(row["id"])
    assert everything(path, reg.data_key(row["id"])) == before
    assert not any(w in b"".join(p.read_bytes() for p in path.parent.iterdir() if p.is_file()) for w in WORDS)
    assert [p.name for p in path.parent.iterdir() if p.is_file()] == [path.name]


def test_a_copy_that_isnt_the_same_never_replaces_the_mind(home, monkeypatch):
    row = plain_server(home)
    before = everything(row["path"])
    sound = at_rest._whole
    def lose_a_row(db, *, encrypted=True):
        """The copy is sound, and lacks something, as it is about to be compared."""
        sound(db, encrypted=encrypted)
        if encrypted:
            db.execute("DELETE FROM associations WHERE rowid=1")
    monkeypatch.setattr(at_rest, "_whole", lose_a_row)
    reg = server.Registry(home, MasterKey(new_master()))
    with pytest.raises(RuntimeError, match="isn't the same"):
        reg.encrypt(row["id"])
    assert everything(row["path"]) == before and reg.data_key(row["id"]) is None
    assert [p.name for p in (home / "minds").iterdir() if p.is_file()] == [Path(row["path"]).name]


def test_a_mind_in_use_is_not_encrypted_under_whoever_is_using_it(home):
    row, master = plain_server(home), MasterKey(new_master())
    with serving(home):
        with pytest.raises(RuntimeError, match="stop it first"):
            server.Registry(home, master).encrypt(row["id"])
    # Something that isn't a Tapestry server, and holds no lock of Tapestry's.
    other = subprocess.Popen([sys.executable, "-c", "import sqlite3,sys; d=sqlite3.connect(sys.argv[1]);"
                              "d.execute('PRAGMA journal_mode=WAL'); d.execute('SELECT count(*) FROM memories').fetchone();"
                              "print('open', flush=True); sys.stdin.read()", row["path"]],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert other.stdout.readline() == b"open\n"
        with pytest.raises(RuntimeError, match="has .* open"):
            server.Registry(home, master).encrypt(row["id"])
    finally:
        other.communicate()
    assert at_rest.is_plain(Path(row["path"])) and server.Registry(home, master).data_key(row["id"]) is None


def test_a_mind_made_and_never_used_is_encrypted_and_one_whose_file_is_lost_is_not_made_anew(home):
    with serving(home) as app:
        unused, lost = add(app), add(app, "ash")
        app.served(lost)
    State(lost["path"]).unrecorded.add("something")
    Path(lost["path"]).unlink()
    master = new_master()
    reg = server.Registry(home, MasterKey(master))
    assert reg.encrypt(unused["id"])
    with pytest.raises(WontOpen, match="no file"):
        reg.encrypt(lost["id"])
    assert not Path(lost["path"]).exists()
    with serving(home, master) as app:
        assert app.served(unused).mind.topics() == []


def test_a_mind_brought_in_is_encrypted_and_the_file_it_came_from_is_left_and_named(home, tmp_path, monkeypatch, capsys):
    mine = tmp_path / "will.db"
    mind = Mind(mine, encode=toy_encode, model_tag="toy")
    fill(mind)
    mind.close()
    before, master = everything(mine), new_master()
    server.Registry(home).open_account(4417, "will")
    monkeypatch.setenv("TAPESTRY_MASTER_KEY", master)
    assert cli.main(["server", "--home", str(home), "mind", "add", "will", "--account", "will", "--path", str(mine)]) == 0
    said = capsys.readouterr().out
    assert f"still at {mine}, not encrypted" in said
    assert everything(mine) == before
    reg = server.Registry(home, MasterKey(master))
    [row] = reg.minds()
    assert row["encrypted"] and Path(row["path"]).parent == home / "minds"
    assert everything(row["path"], reg.data_key(row["id"])) == before
    monkeypatch.setenv("TAPESTRY_MASTER_KEY", master)   # one that can't be brought in leaves nothing
    assert cli.main(["server", "--home", str(home), "mind", "add", "ash", "--account", "will", "--path", str(tmp_path / "no")]) == 1
    assert len(reg.minds()) == 1 and len(list((home / "minds").iterdir())) == 1


# -- backups ----------------------------------------------------------------------------------

def test_a_backup_is_encrypted_and_restores_with_its_control_db_and_the_master_key(home, tmp_path):
    master, to = new_master(), tmp_path / "backups"
    with serving(home, master) as app:   # while the server writes
        row = add(app)
        fill(app.served(row).mind)
        [copy] = backup.back_up(home, to, keep=14, master=MasterKey(master))
        before = everything(row["path"], app.registry.data_key(row["id"]))
    [control] = to.glob("control-*.db")
    held = b"".join(p.read_bytes() for p in to.iterdir())
    assert not any(w in held for w in WORDS) and master.encode() not in held
    assert {p.stat().st_mode & 0o777 for p in to.iterdir()} == {0o600}
    shutil.rmtree(home)   # the server and everything on it is lost
    (home / "minds").mkdir(parents=True)
    shutil.copy(control, home / "control.db")
    shutil.copy(copy, row["path"])
    with pytest.raises(WontOpen):   # the backup alone opens nothing
        open_server(home, None)
    with serving(home, master) as app:
        assert app.served(row).mind.content(1) == SECRET
        assert everything(row["path"], app.registry.data_key(row["id"]))[1:] == before[1:]


def test_a_backup_from_before_a_rotation_opens_with_the_data_key_kept_since(home, tmp_path):
    old, new, to = new_master(), new_master(), tmp_path / "backups"
    with serving(home, old) as app:
        row = add(app)
        fill(app.served(row).mind)
    [copy] = backup.back_up(home, to, keep=14, master=MasterKey(old))
    server.Registry(home, MasterKey(new, old)).rewrap()
    key = server.Registry(home, MasterKey(new)).data_key(row["id"])
    with contextlib.closing(at_rest.connect(copy, key)) as db:
        assert db.execute("SELECT content FROM memories WHERE id=1").fetchone() == (SECRET,)


def test_a_mind_that_cant_be_backed_up_is_named_and_keeps_no_other_from_it(home, tmp_path):
    master, to = MasterKey(new_master()), tmp_path / "backups"
    reg = server.Registry(home, master)
    owner = reg.open_account(4417, "will")
    good, bad = reg.add_mind(owner["id"], "ash"), reg.add_mind(owner["id"], "will")
    Path(bad["path"]).unlink()
    with pytest.raises(backup.Incomplete, match=bad["id"]):
        backup.back_up(home, to, keep=14, master=master)
    assert sorted(p.name.split("-")[0] for p in to.iterdir()) == ["control", good["id"]]


# -- what the approval page says (docs/interfaces/SIGN_IN.md) ------------------------------------

def test_the_approval_says_how_this_server_keeps_the_minds_it_offers_and_no_more(home):
    pages = lambda app: signin.Pages(app.registry, None, set(), "http://x", draws=lambda: False)
    row, master = plain_server(home), new_master()
    with serving(home) as app:
        kept, said = pages(app)._kept(app.registry.minds())
        assert kept == "none" and "aren't encrypted" in said and "can read them" in said
    with serving(home, master) as app:
        add(app, "ash")
        kept, said = pages(app)._kept(app.registry.minds())
        assert kept == "some" and "<b>will</b>" in said and "<b>ash</b>" not in said
        assert "whoever runs it can still read" in said
    server.Registry(home, MasterKey(master)).encrypt(row["id"])
    with serving(home, master) as app:
        kept, said = pages(app)._kept(app.registry.minds())
        assert kept == "all" and "aren't" not in said and "whoever runs it can still read" in said


def test_a_mind_named_in_an_approval_is_encrypted_from_the_start(home):
    with serving(home, new_master()) as app:
        reg = app.registry
        owner = reg.open_account(4417, "will")
        reg.add_client("c", "{}")
        key, _ = reg.approve(reg.add_request("c", "{}", 60), owner, name="Ash", code="x", code_lifetime=60, new_mind="ash")
        assert reg.mind(owner["id"], "ash")["encrypted"] and not at_rest.is_plain(Path(key["path"]))
        assert "data_key" not in key
        with pytest.raises(ValueError):   # whatever fails, nothing is made
            reg.approve(reg.add_request("c", "{}", 60), owner, name="Ash", code="y", code_lifetime=60, new_mind="ash")
        assert len(list((home / "minds").glob("*.db"))) == 1


# -- a mind on its owner's own machine -------------------------------------------------------------

def test_a_mind_on_its_owners_machine_is_opened_without_any_of_this(tmp_path):
    out = subprocess.run([sys.executable, "-c", (
        "import sys; sys.modules['sqlcipher3']=None; sys.modules['cryptography']=None\n"
        "from pathlib import Path; from tapestry.mind import Mind; from tapestry import cli, jobs, server\n"
        "from tests.test_mind import toy_encode\n"
        "m=Mind(Path(sys.argv[1]), encode=toy_encode, model_tag='toy'); m.remember('Sam keeps bees.', source='user'); m.close()\n"
        "r=Mind.reading(sys.argv[1], encode=toy_encode, model_tag='toy'); print(r.content(1), type(r.db).__module__)")
        , str(tmp_path / "will.db")], capture_output=True, text=True, cwd=Path(__file__).parent.parent,
        env={**os.environ, "PYTHONPATH": "src:machine-signin:."})
    assert out.stdout.split() == ["Sam", "keeps", "bees.", "sqlite3"], out.stderr
