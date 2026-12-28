"""A file that collab makes is 0600 by its own mode.

Messages, the roster, logs and what was sent as a file were 0644, and 0664 under Ubuntu's umask, in 2.5.1 as in all before it: only the 0700
folder above kept others out. A folder that somebody opens, a copy of a home or a backup that keeps the modes, and they lay open (found 2026-12-27).

ONE PLACE makes them, `private_dirs`.
"""
from __future__ import annotations

import os
import sqlite3
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from collab import logcap, private_dirs

def _open(top):
    """What `find TOP -type f -perm /077` lists."""
    return {str(p.relative_to(top)): oct(stat.S_IMODE(p.stat().st_mode)) for p in Path(top).rglob("*")
            if p.is_file() and not p.is_symlink() and p.stat().st_mode & 0o077}


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


@pytest.fixture
def state(tmp_path, monkeypatch):
    for name in ("COLLAB_HOME", "COLLAB_STATE_DIR", "COLLAB_CONFIG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / ".local" / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    from collab.config import state_root
    root = state_root()
    assert root.is_relative_to(tmp_path)
    return private_dirs.private_folder(root)


def _left_open(folder, count, mode=0o664):
    folder.mkdir(parents=True, exist_ok=True)
    for n in range(count):
        one = folder / f"f{n}"
        one.write_text("x")
        one.chmod(mode)


# --- the four ways of making one ------------------------------------------------------------------

@pytest.fixture(params=[0o002, 0o022, 0o077])
def umask(request):
    before = os.umask(request.param)
    yield request.param
    os.umask(before)


def test_each_makes_it_closed_and_closes_one_that_was_open(tmp_path, umask):
    ways = {"text": lambda p: private_dirs.private_text(p, "né", encoding="utf-8"), "touch": private_dirs.private_touch,
            "open": lambda p: private_dirs.private_open(p, "a", encoding="utf-8").close(), "db": lambda p: sqlite3.connect(private_dirs.private_db(p)).close()}
    for name, way in ways.items():
        new, old = tmp_path / f"{name}-new", tmp_path / f"{name}-old"
        old.write_text("")
        old.chmod(0o664)
        way(new), way(old)
        assert (_mode(new), _mode(old)) == (0o600, 0o600), name
    assert (tmp_path / "text-new").read_text(encoding="utf-8") == "né"
    private_dirs.private_text(tmp_path / "text-new", "a")
    assert (tmp_path / "text-new").read_text() == "a", "no rest of what was longer"
    os.utime(tmp_path / "touch-new", (1, 1))
    private_dirs.private_touch(tmp_path / "touch-new")
    assert time.time() - (tmp_path / "touch-new").stat().st_mtime < 60


def test_what_sqlite_makes_beside_a_database_has_its_mode(tmp_path, umask):
    """The side files hold the newest rows. A new database, and one from before that has them open already."""
    for name in ("new.db", "old.db"):
        path = tmp_path / name
        if name == "old.db":
            before = sqlite3.connect(path)
            before.execute("PRAGMA journal_mode=WAL").fetchone(), before.execute("CREATE TABLE t (a)"), before.commit()
            for one in tmp_path.glob("old.db*"):
                one.chmod(0o664)
        db = sqlite3.connect(private_dirs.private_db(path))
        db.execute("PRAGMA journal_mode=WAL").fetchone(), db.execute("CREATE TABLE IF NOT EXISTS u (a)"), db.commit()
        assert {p.name for p in tmp_path.glob(name + "*")} == {name, name + "-wal", name + "-shm"}
        assert _open(tmp_path) == {}
        db.close()
    before.close()
    db = sqlite3.connect(private_dirs.private_db(tmp_path / "rolls-back.db"), isolation_level=None)
    db.execute("CREATE TABLE t (a)"), db.execute("BEGIN IMMEDIATE"), db.execute("INSERT INTO t VALUES (1)")
    assert (tmp_path / "rolls-back.db-journal").exists() and _open(tmp_path) == {}
    db.close()


def test_closing_a_database_lets_go_of_no_lock_on_it(tmp_path):
    """Any handle of a file that a process closes takes all of its locks on that file with it: another process then wrote into a transaction."""
    path = tmp_path / "a.db"
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("CREATE TABLE t (a)")
    path.chmod(0o664)
    db.execute("BEGIN IMMEDIATE")
    private_dirs.private_db(path)
    other = subprocess.run([sys.executable, "-c", "import sqlite3, sys; sqlite3.connect(sys.argv[1], timeout=0).execute('INSERT INTO t VALUES (1)')", str(path)],
                           capture_output=True, text=True)
    assert "database is locked" in other.stderr and _mode(path) == 0o600
    db.close()


def test_a_log_that_is_cut_leaves_an_older_one_as_closed_as_itself(tmp_path, umask):
    log = tmp_path / "daemon.log"
    capped = logcap.CappedFile(log)
    capped.write(b"x\n")
    assert _mode(log) == 0o600
    with log.open("a") as out:
        out.write("a line\n" * 1000)
    assert logcap.trim(log, 100)
    assert (tmp_path / "daemon.log.1").exists() and _open(tmp_path) == {}
    capped.close()


def test_what_a_person_asked_for_at_a_place_of_their_own_is_as_they_have_their_files(state, tmp_path):
    before = os.umask(0o002)
    try:
        private_dirs.text_a_person_named(tmp_path / "draft.md", "x")
        private_dirs.text_a_person_named(state / "draft.md", "x")
    finally:
        os.umask(before)
    assert (_mode(tmp_path / "draft.md"), _mode(state / "draft.md")) == (0o664, 0o600)


# --- what cannot be done --------------------------------------------------------------------------

def test_a_file_that_is_another_users_is_neither_written_nor_changed(tmp_path, monkeypatch):
    """Put there while the folder was open: whatever we wrote into it would be theirs to read."""
    planted = tmp_path / "inbox.jsonl"
    planted.write_text("theirs")
    planted.chmod(0o666)
    real, inode = {name: getattr(os, name) for name in ("fstat", "stat")}, planted.stat().st_ino

    def says(name):
        def of(what, *a, **kw):
            found = real[name](what, *a, **kw)
            return os.stat_result((*found[:4], os.getuid() + 1, *found[5:10])) if found.st_ino == inode else found
        return of
    monkeypatch.setattr(os, "fstat", says("fstat"))
    monkeypatch.setattr(private_dirs, "_writes_anywhere", lambda: False)
    for way in (lambda: private_dirs.private_text(planted, "mine"), lambda: private_dirs.private_open(planted, "a"), lambda: private_dirs.private_open(planted, "wb")):
        with pytest.raises(private_dirs.AnotherUsers, match="belongs to another user of this machine: nothing of yours is written there"):
            way()
    monkeypatch.setattr(os, "stat", says("stat"))
    with pytest.raises(private_dirs.AnotherUsers, match="belongs to another user"):
        private_dirs.private_db(planted)
    monkeypatch.undo()
    assert (planted.read_text(), _mode(planted)) == ("theirs", 0o666)


def test_where_no_mode_can_be_changed_the_file_is_written_all_the_same(state, monkeypatch, umask):
    """A Windows drive under WSL. And a new one is closed from the moment it is there, with nothing to change afterwards."""
    def refuses(path, *a, **kw):
        raise PermissionError(1, "Operation not permitted", str(path))
    _left_open(state, 1)
    monkeypatch.setattr(os, "chmod", refuses)
    private_dirs.private_text(state / "f0", "new")
    assert (state / "f0").read_text() == "new"
    private_dirs.private_text(state / "made", "x")
    private_dirs.private_db(state / "made.db")
    assert (_mode(state / "made"), _mode(state / "made.db")) == (0o600, 0o600)
    sqlite3.connect(private_dirs.private_db(state / "f0"))
