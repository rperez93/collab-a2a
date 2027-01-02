"""A new session's file is made in a few commits, and is the file it always was.

`collab host` for the first time in a folder stood still for 14 s on a slow disk before its first line: 286 tables, columns and
triggers, each with a commit of its own and two waits for the disk. Counted here by SQLite's own word on each statement and not by
the clock, which says what the machine is doing.
"""
from __future__ import annotations

import sqlite3
import time

import pytest

from collab.server import authority
from collab.server.store import Store

WRITES = ("CREATE", "ALTER", "INSERT", "UPDATE", "DELETE", "DROP")


@pytest.fixture
def commits(monkeypatch):
    """How often the disk was waited for: a write outside a transaction is a commit, and so is every COMMIT."""
    seen = []

    class Watched(sqlite3.Connection):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.set_trace_callback(lambda sql: seen.append((self.in_transaction, sql.strip().upper())))
    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: real(*a, **{"factory": Watched, **kw}))

    def count():
        n = sum(sql.startswith("COMMIT") or not inside and sql.startswith(WRITES) for inside, sql in seen)
        seen.clear()
        return n
    return count


def _shape(path):
    with sqlite3.connect(path) as db:
        return sorted(db.execute("SELECT type, name, tbl_name, sql FROM sqlite_master").fetchall())


def test_a_new_file_waits_for_the_disk_a_few_times_and_not_for_each_table(tmp_path, commits):
    """286 before. What is left: the tables, the columns that came later, the row of authority with its guards, and the fence."""
    store = Store(tmp_path / "hub.db")
    assert commits() <= 12
    assert authority.unfenced(store._db) == [] and authority.read(store._db)["state"] == authority.ACTIVE
    assert store._db.execute("PRAGMA journal_mode").fetchone()[0] == "wal" and not store._db.in_transaction
    before = _shape(tmp_path / "hub.db")
    Store(tmp_path / "hub.db")
    assert _shape(tmp_path / "hub.db") == before, "opened again it is complete"


def test_a_file_whose_making_was_cut_off_is_finished_at_the_next_start(tmp_path, monkeypatch):
    """The tables stand and the machine went off before the rest: it is no new file any more, and is brought up as an older one is."""
    whole = tmp_path / "whole.db"
    Store(whole)
    for step in ("_migrate_and_backfill", "install"):
        path = tmp_path / f"{step}.db"
        with monkeypatch.context() as cut:
            cut.setattr(*((Store, step) if hasattr(Store, step) else (authority, step)), lambda *a, **kw: (_ for _ in ()).throw(KeyboardInterrupt))
            with pytest.raises(KeyboardInterrupt):
                Store(path)
        store = Store(path)
        assert _shape(path) == _shape(whole) and authority.unfenced(store._db) == []


def test_a_file_that_was_let_go_still_opens_with_the_columns_it_lacks(tmp_path):
    """Why only a new file is made in one piece: of one whose fence refuses a back-fill, what was refused is taken back, and
    with it would have gone every column that was added before."""
    path = tmp_path / "hub.db"
    store = Store(path)
    with store._lock:
        store._db.execute("ALTER TABLE review_issues DROP COLUMN asked_at")
        store._db.execute("INSERT INTO events (seq, ts, kind, sender, recipient, recipient_id, payload) VALUES (1,?,?,?,?,NULL,'{}')",
                          (time.time(), "chat", "ann", "bob"))
        store._db.commit()
    store.move_authority("freeze", "handoff")
    again = Store(path)
    assert "asked_at" in again._columns("review_issues") and authority.read(again._db)["state"] == authority.FROZEN
    assert again._db.execute("SELECT recipient_id FROM events").fetchone()[0] is None, "and its rows are as they were"
