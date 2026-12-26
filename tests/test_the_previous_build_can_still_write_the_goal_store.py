"""R6-17: a store this build has opened is still one the build before it can write.

A rollback is what somebody does when a new build is the problem. The build at
2c4bc214 writes a goal with `INSERT INTO goals VALUES (…)`, eleven values and no
column names; this build had added a twelfth column, and after a rollback every
new goal was refused there: «table goals has 12 columns but 11 values were
supplied». Its statements are kept below as they stood, so that a column added
to one of its tables fails here and not on somebody's machine.
"""
from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest

from collab.client import goal_delivery

#: Every statement of the older builds that names no columns, verbatim.
AT_2C4BC214 = [
    ("INSERT INTO goals VALUES (?,?,?,?,?,?,?,?,?,?,?)",
     ("g_old", 1, "th", 1, 9, "p_hal", "{}", '{"objective": "x", "acceptance": []}', "pending", "", 0.0)),
    ("INSERT OR REPLACE INTO let_go VALUES (?,?)", ("g_x", 0.0)),
    ("INSERT OR REPLACE INTO cancelled VALUES (?,?)", ("g_x", 0.0)),
    ("INSERT OR IGNORE INTO told VALUES (?,?)", ("g_x", 1)),
]
#: And of the builds between that one and this, for the table they brought.
TRIES = ("CREATE TABLE IF NOT EXISTS tries (goal_id TEXT NOT NULL, revision INTEGER"
         " NOT NULL, count INTEGER NOT NULL, first_at REAL NOT NULL, PRIMARY KEY (goal_id, revision))")
AT_7F059E4B = ("INSERT INTO tries VALUES (?,?,1,?) ON CONFLICT(goal_id, revision)"
               " DO UPDATE SET count=count+1", ("g_old", 1, 0.0))


@pytest.fixture
def box(tmp_path):
    return goal_delivery.Deliveries(tmp_path)


def _note(box, goal_id="g_1", **kw):
    return box.note(goal_id=goal_id, revision=1, handle="th", generation=1, seq=1, issuer="p_hal",
                    intake={"id": "in_1", "revision": 1}, objective="ship", checks=["c"], **kw)


def _used_by_this_build(box):
    _note(box, op_id="op_0000aaaa")
    box.begin_typing("g_1", 1)
    box.not_typed("g_1", 1, "not_now")
    box.untold()


def test_every_statement_of_the_older_builds_still_fits(box):
    _used_by_this_build(box)
    with sqlite3.connect(box.path) as db:
        for sql, values in AT_2C4BC214:
            db.execute(sql, values)
        db.execute(TRIES)
        db.execute(*AT_7F059E4B)
    # And back again: what the older build stored is delivered by this one.
    assert [r["goal_id"] for r in box.pending()] == ["g_1", "g_old"]


def test_a_store_a_development_build_widened_is_put_back(box):
    """op_id was a column of `goals` for a while. Nothing is lost taking it out:
    the goals, their states, and the op each came by."""
    _note(box), _note(box, "g_2")
    box.move("g_2", 1, frm="pending", to="uncertain", reason="cut off")
    with sqlite3.connect(box.path) as db:
        db.execute("ALTER TABLE goals ADD COLUMN op_id TEXT NOT NULL DEFAULT ''")
        db.execute("UPDATE goals SET op_id='op_0000bbbb' WHERE goal_id='g_1'")
        before = [r[:11] for r in db.execute("SELECT * FROM goals ORDER BY goal_id")]
    assert [(r["goal_id"], r["op_id"]) for r in box.pending()] == [("g_1", "op_0000bbbb")]
    with sqlite3.connect(box.path) as db:
        assert db.execute("SELECT * FROM goals ORDER BY goal_id").fetchall() == before
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='goals_wide'").fetchone()
        db.execute(*AT_2C4BC214[0])
    assert goal_delivery.figures(SimpleNamespace(dir=box.path.parent))["uncertain"] == [
        {"goal_id": "g_2", "revision": 1}]


def test_the_op_that_brought_a_goal_is_kept_beside_it(box):
    _note(box, op_id="op_0000cccc")
    assert [r["op_id"] for r in box.pending()] == ["op_0000cccc"]
