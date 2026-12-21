"""6i: the goal store forgets what is over, and is read by its index.

Nothing was ever deleted, and every reader read every row: 200,000 rows cost
0.12 s of CPU a read – on the beat, in the dashboard's poll, in `collab status`.
"""
from __future__ import annotations

import json
import sqlite3
import time
from types import SimpleNamespace

import pytest

from collab.client import goal_delivery as G

NOW = 2_000_000_000.0
DAY = 86400.0


@pytest.fixture
def box(tmp_path):
    return G.Deliveries(tmp_path)


def _row(box, goal, state, age_days, revision=1):
    box.note(goal_id=goal, revision=revision, handle="th", generation=1, seq=revision, issuer="p",
             intake={"id": "in_1"}, objective="x", checks=[], op_id="op_0000aaaa")
    with box._db() as db:
        db.execute("UPDATE goals SET state=?, updated_at=? WHERE goal_id=? AND revision=?",
                   (state, NOW - age_days * DAY, goal, revision))


@pytest.mark.parametrize("state", ["pending", "typing", "held", "uncertain"])
def test_what_still_waits_is_kept_however_old(box, state):
    _row(box, "g_1", state, 4000)
    assert box.prune(now=NOW) == 0 and box.get("g_1", 1)["state"] == state


@pytest.mark.parametrize("state", ["delivered", "refused", "unsupported"])
def test_the_newest_revision_of_a_goal_still_held_is_kept_ninety_days(box, state):
    """`holding` knows a target-less revise for ours by it (F3)."""
    _row(box, "g_1", state, 89)
    _row(box, "g_2", state, 91)
    assert box.prune(now=NOW) == 1
    assert box.holding("g_1") and not box.holding("g_2")


@pytest.mark.parametrize("over", ["a later revision", "a cancel", "a release"])
def test_a_delivery_whose_goal_moved_on_is_kept_a_week(box, over):
    for goal, age in (("g_new", 6), ("g_old", 8)):
        _row(box, goal, "delivered", age)
        if over == "a later revision":
            _row(box, goal, "delivered", 0, revision=2)
        else:
            box.cancel(goal) if over == "a cancel" else box.let_go(goal, "released")
    assert box.prune(now=NOW) == 1
    assert box.get("g_new", 1) and not box.get("g_old", 1)


def test_nothing_is_left_beside_a_row_that_went(box):
    _row(box, "g_1", "delivered", 100)
    box.told("g_1", 1), box.cancel("g_1")
    with box._db() as db:
        db.execute("INSERT INTO try_runs VALUES ('g_1', 1, 1, 0, 0)")
        db.execute("UPDATE cancelled SET at=?", (NOW - 100 * DAY,))
    assert box.prune(now=NOW) == 1
    with sqlite3.connect(box.path) as db:
        for table in ("goals", "goal_ops", "try_runs", "told", "cancelled"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table


def test_a_mark_outlives_the_event_it_answers(box):
    """A cancel can come before the goal it cancels has a row; it stays a week."""
    box.cancel("g_1")
    box.prune(now=time.time() + 6 * DAY)
    _row(box, "g_1", "pending", 0)
    assert box.begin_typing("g_1", 1) != ""


def test_past_the_count_the_oldest_go_but_never_a_days_worth(box, monkeypatch):
    """A row younger than a day may have its event handed over again, and the
    goal would be typed a second time."""
    monkeypatch.setattr(G, "KEEP_ROWS", 3)
    for n in range(6):
        _row(box, f"g_{n}", "delivered", 10 - n)       # g_0 the oldest
    assert box.prune(now=NOW) == 3
    assert [n for n in range(6) if box.get(f"g_{n}", 1)] == [3, 4, 5]
    monkeypatch.setattr(G, "KEEP_ROWS", 0)
    with box._db() as db:
        db.execute("UPDATE goals SET updated_at=?", (NOW - DAY / 2,))
    assert box.prune(now=NOW) == 0


def _grown(box, rows, uncertain=3):
    with box._db() as db:
        db.executemany(
            "INSERT INTO goals VALUES (?,1,'th',1,?,'p','{}',?,?,'',?)",
            ((f"g_{n}", n, json.dumps({"objective": "x" * 200, "acceptance": ["c"]}),
              "uncertain" if n < uncertain else "delivered", NOW - 5 * DAY) for n in range(rows)))


def _cpu(call, times=20):
    began = time.process_time()
    for _ in range(times):
        call()
    return (time.process_time() - began) / times


def test_a_store_grown_to_two_hundred_thousand_rows_reads_in_a_moment(box, capsys):
    """Measured on the development machine, CPU a read at 200,000 rows: the
    figures 9 ms (they were 120), the beat's pending goals 0.3 ms;
    a full pass of the pruning 109 ms. At the 10,000 rows kept: 0.8 ms."""
    _grown(box, 200_000)
    profile = SimpleNamespace(dir=box.path.parent)
    assert G.figures(profile)["delivered"] == 199_997
    assert len(G.figures(profile)["uncertain"]) == 3
    figures, pending = _cpu(lambda: G.figures(profile)), _cpu(box.pending)
    prune = _cpu(lambda: box.prune(now=NOW), 1)
    passes = 1
    while box.prune(now=NOW) >= G.PRUNE_BATCH:
        passes += 1
        assert passes < 200
    kept = G.figures(profile)
    assert kept["delivered"] == G.KEEP_ROWS and len(kept["uncertain"]) == 3
    small = _cpu(lambda: G.figures(profile))
    with capsys.disabled():
        print(f"\nfigures {figures * 1e3:.2f} ms, pending {pending * 1e3:.2f} ms, prune "
              f"{prune * 1e3:.1f} ms, figures when kept {small * 1e3:.2f} ms, passes {passes}")
    assert figures < 0.05 and pending < 0.01 and prune < 1.0 and small < 0.01


def test_the_names_in_the_figures_are_bounded_and_the_newest(box, monkeypatch):
    monkeypatch.setattr(G, "FIGURES_NAMED", 2)
    _grown(box, 10, uncertain=5)
    assert G.figures(SimpleNamespace(dir=box.path.parent))["uncertain"] == [
        {"goal_id": "g_3", "revision": 1}, {"goal_id": "g_4", "revision": 1}]


def test_a_store_no_daemon_has_opened_since_still_reads(box):
    """`figures` never writes, so it cannot make the index it would like."""
    _grown(box, 100)
    with sqlite3.connect(box.path) as db:
        db.execute("DROP INDEX goals_by_state")
    assert G.figures(SimpleNamespace(dir=box.path.parent))["delivered"] == 97


@pytest.mark.asyncio
@pytest.mark.parametrize("gone, again", [(G.PRUNE_BATCH, 60.0), (5, 3600.0), ("locked", 60.0)])
async def test_the_daemon_prunes_every_hour_and_sooner_while_there_is_more(
        tmp_path, monkeypatch, gone, again):
    from collab.client import daemon as d
    G.Deliveries(tmp_path).cancel("g_1")
    dm = d.Daemon.__new__(d.Daemon)
    dm.profile = SimpleNamespace(dir=tmp_path)

    def prune(self):
        if gone == "locked":
            raise sqlite3.OperationalError("database is locked")
        return gone

    monkeypatch.setattr(G.Deliveries, "prune", prune)
    dm._schedule_refresh("goal-prune", dm._prune_goals, interval=dm.PRUNE_GOALS_EVERY)
    await dm._refresh_tasks["goal-prune"]
    assert dm._refresh_due["goal-prune"] - time.monotonic() == pytest.approx(again, abs=5)
