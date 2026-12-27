"""Everybody reads the roster every few seconds, all open tasks and all projects come with it, and nobody sets how many a session may have. A
client reads it to 2 MiB. So the hub lists the last changed ones and says how many more there are: past its bound a session with a large board
would have had no roster at all, and nobody would have known why."""

from __future__ import annotations

import time
from types import SimpleNamespace

import httpx
import pytest

from collab import cli
from collab.client import dashboard_json
from collab.client.hub_client import ROSTER_MOST, SNAPSHOT_MOST
from collab.client.panels import Context, tasks
from collab.compatibility import request_headers
from collab.protocol import Envelope
from collab.server import hub as hubs

V1 = "/ext/collab/v1"
FOUR = "\U0001f600"


@pytest.fixture()
def board(session):
    store = session["store"]

    def tasks_(many, **more):
        for n in range(many):
            store.upsert_task(f"T_{n}", **{"title": f"task {n}", "state": "TASK_STATE_SUBMITTED", "owner": None, "room": "general", "created_by": "alice", **more})
    hub = session["app"].state.hub
    host = store.participants()[0].id
    return SimpleNamespace(store=store, tasks=tasks_, hub=hub, host=host, shown=lambda viewer=host: hub.snapshot(viewer=viewer))


def test_the_last_changed_are_listed_and_the_rest_is_counted(board, monkeypatch):
    monkeypatch.setattr(hubs, "TASKS_LISTED", 5)
    board.tasks(5)
    assert len(board.shown()["tasks"]) == 5 and board.shown()["tasks_more"] == 0
    board.tasks(8)
    board.store.upsert_task("T_0", title="changed last", state="TASK_STATE_SUBMITTED", owner=None, room="general", created_by="alice")
    shown = board.shown()
    assert [t["id"] for t in shown["tasks"]] == ["T_0", "T_4", "T_5", "T_6", "T_7"] and shown["tasks_more"] == 3


def test_a_member_is_told_of_no_task_that_they_may_not_read(board, monkeypatch):
    """The count is of the reader's own board: one of everybody's would have said how much there is in rooms that they are not in."""
    monkeypatch.setattr(hubs, "TASKS_LISTED", 2)
    bob = board.store.add_participant("bob", "token-of-bob-" + "x" * 24).id
    board.store.add_room("side", "alice", private=True, members=[board.host])
    for n in range(4):
        board.store.upsert_task(f"T_side_{n}", title="private", state="TASK_STATE_SUBMITTED", owner=None, room="side", created_by="alice")
    board.tasks(3)
    assert board.shown()["tasks_more"] == 5
    assert board.shown(bob)["tasks_more"] == 1 and not any(t["room"] == "side" for t in board.shown(bob)["tasks"])


def test_projects_that_the_listed_tasks_name_come_first(board, monkeypatch):
    """Their titles are what they are here for."""
    monkeypatch.setattr(hubs, "PROJECTS_LISTED", 3)
    for n in range(6):
        board.store.upsert_project(f"P_{n}", title=f"project {n}", owner=None, created_by="alice")
    board.store.upsert_task("T_x", title="t", state="TASK_STATE_SUBMITTED", owner=None, room="general", created_by="alice", project="P_0")
    shown = board.shown()
    assert [p["id"] for p in shown["projects"]] == ["P_0", "P_4", "P_5"] and shown["projects_more"] == 3


def test_few_tasks_that_are_heavy_are_held_to_the_bytes(board):
    """One task may have twenty pull requests with long addresses. It is the bytes that the reader is held to."""
    board.tasks(300, title="t" * 200)
    with board.store._lock:
        board.store._db.executemany("INSERT INTO task_prs (task_id, url, number, added_by, added_at) VALUES (?,?,?,?,0)",
                                    [(f"T_{n}", "https://github.com/" + "o" * 400 + f"/pull/{k}", k, board.host) for n in range(300) for k in range(20)])
        board.store._db.commit()
        board.store._task_rev += 1
    shown = board.shown()
    assert 0 < len(shown["tasks"]) < 300 and len(shown["tasks"]) + shown["tasks_more"] == 300
    assert hubs.TASKS_BYTES * 0.9 < hubs._bytes(shown["tasks"]) <= hubs.TASKS_BYTES and shown["tasks"][-1]["id"] == "T_299"


def test_the_board_is_weighed_once_for_a_change_and_not_for_each_reader(board, monkeypatch):
    """Everybody asks every few seconds. Measured at 1,000 tasks: weighed for each, a snapshot took 11.4 ms of processor instead of 6.1; now 6.5."""
    weighed, real = [], hubs._bytes
    monkeypatch.setattr(hubs, "_bytes", lambda value: (weighed.append(1), real(value))[1])
    board.tasks(30)
    for _ in range(20):
        board.shown()
    assert len(weighed) == 1
    board.tasks(31)
    board.shown()
    assert len(weighed) == 2


def test_the_largest_honest_answer_is_under_what_a_client_reads(board, session):
    """50 members with every field at its limit in characters of four bytes, more tasks and projects than are listed, 20 long messages. MEASURED:
    the roster 1.82 MB for 2 MiB, the snapshot 2.47 MB for 4 MiB. Whoever makes a field longer finds out here."""
    from fastapi.testclient import TestClient
    tokens = [f"token-{n}-" + "x" * 24 for n in range(50)]
    ids = [board.store.add_participant(f"m{n}" + "é" * 60, token, meta={"focus": FOUR * 500, "repo": FOUR * 500, "branch": FOUR * 500, "color": "green"}).id
           for n, token in enumerate(tokens)]
    with TestClient(session["app"]) as client:
        for token in tokens:
            stats = {"model": "m" * 64, "quotas": {f"window-{k}": {"used_pct": 42.3, "resets_at": "2026-12-31T14:00:00+00:00"} for k in range(8)},
                     **{f"extra{k}" * 8: FOUR * 64 for k in range(6)}}
            assert client.post(f"{V1}/stats", json={"stats": stats}, headers=request_headers(token)).status_code == 200
            assert client.post(f"{V1}/activity", json={"state": "working", "what": FOUR * 400, "files": ["src/" + FOUR * 200] * 20},
                               headers=request_headers(token)).status_code == 200
        board.tasks(hubs.TASKS_LISTED + 100, title=FOUR * 200, owner="m1", owner_id=ids[1], detail=FOUR * 100)
        for n in range(hubs.PROJECTS_LISTED + 50):
            board.store.upsert_project(f"P_{n}", title=FOUR * 200, owner="m1", owner_id=ids[1], created_by="m1", created_by_id=ids[1])
        for n in range(20):
            board.store.append(Envelope(kind="chat", sender="m1", sender_id=ids[1], room="general", text=FOUR * 8_000))
        sizes = {path: len(client.get(f"{V1}/{path}", headers={**request_headers(tokens[1]), "Accept-Encoding": "identity"}).content) for path in ("participants", "snapshot")}
    assert 1_500_000 < sizes["participants"] < ROSTER_MOST * 0.95 and 2_000_000 < sizes["snapshot"] < SNAPSHOT_MOST * 0.95, sizes


# --- and it is said -----------------------------------------------------------------------------------

def _rows(many):
    return [{"id": f"T_{n}", "title": "t", "state": "TASK_STATE_SUBMITTED", "updated_at": n} for n in range(many)]


@pytest.mark.parametrize("rows, more, height, last", [
    (3, 0, 10, "T_0"), (3, 7, 10, "+7 more · collab task list --open"), (12, 0, 10, "+3 more"), (12, 7, 10, "+10 more · collab task list --open"),
    (10, 7, 10, "+8 more · collab task list --open")])
def test_the_panel_counts_those_that_have_no_room_with_those_that_were_not_listed(rows, more, height, last):
    out = tasks.render(Context(snapshot={"tasks": _rows(rows), "tasks_more": more}, events=[], me_id="p", me_name="ann", now=time.time()), 60, height)
    assert len(out) <= height and last in out[-1][0]
    if more == 0 and rows <= height:
        assert "more" not in out[-1][0]


def test_a_script_and_whoever_joined_are_told_too(capsys):
    for more in (0, 5):
        assert dashboard_json.work({"tasks": _rows(2), "tasks_more": more}, [], "p", "ann")["tasks"]["more"] is bool(more)
    cli._print_snapshot({"participants": [], "tasks": [{"id": "T_1", "title": "t", "state": "TASK_STATE_SUBMITTED"}], "tasks_more": 5}, "ann")
    assert "and 5 more: `collab task list --open` shows every one" in capsys.readouterr().out
