"""F2: goal-deliveries.db is moved aside only when it is provably corrupt.

Every `sqlite3.DatabaseError` used to set the store aside – and a locked
store, a full disk and a file that would not open all raise
`OperationalError`, which IS a DatabaseError. The store was renamed away with
every held goal in it, a fresh one started, and those goals were forgotten
without a word to anybody. And the noting itself ran sqlite on the event loop.
"""
from __future__ import annotations

import asyncio
import sqlite3
import threading
from pathlib import Path

import pytest

from collab.client import daemon as d
from collab.client import goal_delivery
from collab.config import SessionProfile
from collab.protocol import KIND_OP, Envelope

PAGE = 4096


@pytest.fixture
def profile(tmp_path):
    p = SessionProfile(session_id="s_f2", url="http://127.0.0.1:1", name="ann", host_name="h",
                       token="t", home=str(tmp_path / "ann"), participant_id="p_ann")
    p.save(make_current=False)
    return p


@pytest.fixture
def daemon(profile):
    dm = d.Daemon.__new__(d.Daemon)
    dm.profile = profile
    return dm


@pytest.fixture
def stopped(monkeypatch):
    said = []
    monkeypatch.setattr(goal_delivery, "report_stopped",
                        lambda profile, goal_id, revision, note: said.append((goal_id, revision, note)))
    return said


def _store(profile, *rows):
    box = goal_delivery.Deliveries(profile.dir)
    with box._db() as db:
        for goal_id, state in rows:
            db.execute("INSERT INTO goals (goal_id, revision, handle, generation, seq, issuer,"
                       " intake, brief, state, reason, updated_at)"
                       " VALUES (?, 1, 'th_1', 1, 1, 'p_hal', '{}', '{}', ?, '', 0)",
                       (goal_id, state))
        db.execute("INSERT INTO cancelled VALUES ('g_old', 0)")
    return box


def _damage_an_index_page(box):
    """Garbage over the `cancelled` index (page 5): the integrity check fails,
    the goals table (page 2) still reads – damage is usually local."""
    roots = dict(sqlite3.connect(box.path).execute("SELECT name, rootpage FROM sqlite_master"))
    with open(box.path, "r+b") as f:
        f.seek((roots["sqlite_autoindex_cancelled_1"] - 1) * PAGE)
        f.write(b"\xa5" * PAGE)


def _asides(box):
    return sorted(p.name for p in box.path.parent.glob("goal-deliveries.db.damaged-*"))


@pytest.mark.parametrize("fault", [
    sqlite3.OperationalError("database is locked"),
    sqlite3.OperationalError("database or disk is full"),
    sqlite3.OperationalError("unable to open database file"),
    sqlite3.DatabaseError("database disk image is malformed"),   # said, not shown: the check passes
    RuntimeError("something else"),
])
def test_a_store_that_is_not_provably_corrupt_is_left_where_it_is(daemon, profile, stopped, fault):
    box = _store(profile, ("g_1", "pending"), ("g_2", "uncertain"))
    daemon._set_aside_goal_store(fault)
    assert box.path.exists() and not _asides(box), f"{fault!r} moved a healthy store aside"
    assert [r["goal_id"] for r in box.pending()] == ["g_1"]
    assert stopped == []
    assert "skipped" in daemon._wake_note
    daemon._wake_note = ""
    daemon._set_aside_goal_store(fault)
    assert daemon._wake_note == "", "the same fault was said at every beat"


def test_a_corrupt_store_goes_aside_with_its_journal_and_every_held_goal_is_reported(
        daemon, profile, stopped):
    box = _store(profile, ("g_1", "pending"), ("g_2", "uncertain"), ("g_3", "typing"),
                 ("g_4", "delivered"))
    _damage_an_index_page(box)
    # Empty, as sqlite leaves one in persist mode. A HOT journal makes the
    # read-only check fail to open, which proves nothing – and the next
    # ordinary open rolls it back – so that store is left for that beat.
    journal = Path(f"{box.path}-journal")
    journal.write_bytes(b"")
    assert goal_delivery.provably_corrupt(sqlite3.DatabaseError("malformed"), box.path)
    daemon._set_aside_goal_store(sqlite3.DatabaseError("database disk image is malformed"))
    asides = _asides(box)
    assert len(asides) == 2 and asides[1] == asides[0] + "-journal", asides
    assert not box.path.exists() and not journal.exists(), \
        "a sidecar left behind belongs to no store, or to the wrong one"
    assert sorted(g for g, _r, _n in stopped) == ["g_1", "g_2", "g_3"]
    assert all(n.startswith("store_damaged: ") and asides[0] in n for _g, _r, n in stopped)
    assert "3 held goal(s) reported stopped" in daemon._wake_note


def test_a_store_that_is_not_a_database_at_all_says_its_goals_could_not_be_read(
        daemon, profile, stopped):
    box = goal_delivery.Deliveries(profile.dir)
    box.path.parent.mkdir(parents=True, exist_ok=True)
    box.path.write_bytes(b"this is not a database" * 100)
    daemon._set_aside_goal_store(sqlite3.DatabaseError("file is not a database"))
    assert len(_asides(box)) == 1 and not box.path.exists()
    assert stopped == [] and "could not be read" in daemon._wake_note
    assert daemon._goals_to_account[0] == "store_damaged", "and nobody was to be told"


async def test_a_goal_is_noted_off_the_loop_and_in_feed_order(daemon, monkeypatch):
    """`from_event` is sqlite with a 10 s busy timeout; on the loop, one busy
    store froze the feed, the heartbeat and every wake."""
    loop_thread = threading.current_thread()
    seen = []

    def from_event(profile, env, outcome=None):
        seen.append((env.body["n"], threading.current_thread() is loop_thread))
        return False

    monkeypatch.setattr(goal_delivery, "from_event", from_event)
    for n in range(5):
        daemon._note_goal(Envelope(kind=KIND_OP, sender="hub", body={"n": n}, seq=n + 1))
    await daemon._goal_notes_drained()
    assert seen == [(n, False) for n in range(5)]


async def test_a_busy_store_while_noting_moves_nothing(daemon, profile, monkeypatch, stopped):
    box = _store(profile, ("g_1", "pending"))

    def locked(profile, env, outcome=None):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(goal_delivery, "from_event", locked)
    daemon._note_goal(Envelope(kind=KIND_OP, sender="hub", body={"n": 1}, seq=1))
    await daemon._goal_notes_drained()
    await asyncio.sleep(0)
    assert box.path.exists() and not _asides(box) and stopped == []
