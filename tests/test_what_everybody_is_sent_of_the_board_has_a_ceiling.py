"""Everybody reads the roster every few seconds, all open tasks and all projects come with it, and nobody sets how many a session may have. A
client reads it to 2 MiB. So the hub lists the last changed ones and says how many more there are: past its bound a session with a large board
would have had no roster at all, and nobody would have known why."""

from __future__ import annotations

from this_version import OUR_JOIN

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


def test_one_row_that_does_not_fit_empties_nobodys_board(board):
    """The list ended at the first such row, and the last changed is looked at first: one task of a megabyte, and everybody was sent none."""
    board.tasks(20)
    board.store.upsert_task("T_huge", title="t", state="TASK_STATE_SUBMITTED", owner=None, room="general", created_by="alice")
    with board.store._lock:
        board.store._db.execute("UPDATE tasks SET created_by=? WHERE id='T_huge'", ("x" * 1_100_000,))
        board.store._db.commit()
        board.store._task_rev += 1
    shown = board.shown()
    assert [t["id"] for t in shown["tasks"]] == [f"T_{n}" for n in range(20)] and shown["tasks_more"] == 1


def _bob(board, n=1):
    return board.store.add_participant("bob" if n == 1 else f"bob{n}", f"token-of-bob-{n}-" + "x" * 24, meta={"focus": "the parser"}).id


@pytest.mark.parametrize("more, height, last", [
    (0, 8, None), (0, 6, "+3 more"), (900, 9, "900 open tasks not looked through · collab task list --open"),
    (900, 8, "+1 more · 900 open tasks not looked through · collab task list --open"), (900, 6, "+3 more · 900 open tasks not looked through · collab task list --open")])
def test_under_the_filter_goals_are_counted_and_what_was_not_listed_is_not_called_blocked(monkeypatch, more, height, last):
    """Five goals and three tasks. The count was of the tasks alone, and 900 that nobody had looked at stood in it as if they were blocked."""
    from collab.client.panels import work
    goals = {f"g_{n}": work.Goal(f"g_{n}", stage="blocked", objective="x") for n in range(5)}
    monkeypatch.setattr(work, "goals", lambda ctx: goals)
    failed = [{"id": f"T_{n}", "state": "failed", "title": "CSV"} for n in range(3)]
    def drawn(board):
        ctx = Context(snapshot={"tasks": board, "tasks_more": more}, events=[], me_id="p", me_name="ann", blocked_only=True, now=time.time())
        return [text.strip() for text, _ in tasks.render(ctx, 90, height)]
    out = drawn(failed)
    assert len(out) <= height and [one.split()[0] for one in out[:3]] == ["T_0", "T_1", "T_2"]
    assert out[-1] == last if last else out[-1].startswith("goal g_4")
    goals.clear()
    assert drawn([]) == ["nothing blocked", *(["900 open tasks not looked through · collab task list --open"] if more else [])]


def _panel(width, height, *, blocked=True, more=900, board=()):
    ctx = Context(snapshot={"tasks": list(board), "tasks_more": more}, events=[], me_id="p", me_name="ann", blocked_only=blocked, now=time.time())
    return tasks.title(ctx), [text.strip() for text, _ in tasks.render(ctx, width, height)]


def test_in_one_row_the_panel_says_what_was_not_looked_through():
    """«nothing blocked» was left alone there, of a board of which nobody had seen 900 tasks."""
    assert _panel(90, 1)[1] == ["900 open tasks not looked through · collab task list --open"]
    assert _panel(90, 2)[1] == ["nothing blocked", "900 open tasks not looked through · collab task list --open"]
    assert _panel(90, 1, more=0)[1] == ["nothing blocked"]


def test_the_heading_says_that_there_may_be_more():
    assert _panel(90, 5)[0] == "TASKS · blocked (0+)" and _panel(90, 5, more=0)[0] == "TASKS · blocked (0)" and _panel(90, 5, blocked=False)[0] == "TASKS"


@pytest.mark.parametrize("width, whole", [(90, True), (61, True), (60, False), (52, False)])
def test_the_command_stands_there_whole_or_not_at_all(width, whole):
    """A screen of 80 columns gives this panel 52."""
    assert _panel(width, 5)[1][-1] == "900 open tasks not looked through" + (" · collab task list --open" if whole else "")


def test_a_board_of_which_none_was_listed_is_not_called_empty():
    """The hub passes over a task that is larger alone than the board's share; one that stood there by itself was «no open tasks»."""
    assert _panel(60, 5, blocked=False, more=1)[1] == ["+1 more · collab task list --open"]
    assert _panel(60, 5, blocked=False, more=0)[1] == ["no open tasks"]


def test_the_owner_stays_where_the_last_line_takes_the_row_to_go_on_in():
    long = {"id": "T_0", "state": "working", "title": "a title of forty letters, and some more of it", "owner": "claude-1"}
    line = _panel(40, 2, blocked=False, board=[long])[1][0]
    assert line.endswith("claude-1") and len(line) <= 40, "within the panel's width, or it is cut off there"


def test_a_readers_own_tasks_are_listed_however_old(board, monkeypatch):
    """A member with one old task said to whoever asked that it held none, and its listener offered it work as to one that had nothing to do."""
    from collab.client import responder
    from collab.task_pickup import _board
    monkeypatch.setattr(hubs, "TASKS_LISTED", 3)
    bob = _bob(board)
    board.store.upsert_task("T_bobs", title="old", state="TASK_STATE_WORKING", owner="bob", owner_id=bob, room="general", created_by="alice")
    board.tasks(9)
    shown = board.shown(bob)
    assert "T_bobs" in [t["id"] for t in shown["tasks"]] and shown["tasks_more"] == 7 and "own_tasks_more" not in shown
    assert "T_bobs" not in [t["id"] for t in board.shown()["tasks"]]
    held = responder.Held(goals=[], sender_reads_goals=True, tasks=shown["tasks"])
    assert "T_bobs (working)" in responder._holding(bob, held, time.time())
    assert _board({**shown, "batch": {"id": "B_1"}})[2] is True
    for n in range(5):
        board.store.upsert_task(f"T_bobs_{n}", title="more", state="TASK_STATE_WORKING", owner="bob", owner_id=bob, room="general", created_by="alice")
    assert board.shown(bob)["own_tasks_more"] == 3, "and where even those are too many it is said"
    assert _board({"you": "bob", "batch": {"id": "B_1"}, "tasks": [], "own_tasks_more": 3})[2] is True


def test_a_project_that_is_not_listed_is_not_taken_for_an_open_one():
    from collab.task_pickup import _board
    task = {"id": "T_1", "batch": "B_1", "state": "TASK_STATE_SUBMITTED", "project": "P_far"}
    here = {"you": "bob", "batch": {"id": "B_1"}, "tasks": [task, {**task, "id": "T_2", "project": None}], "projects": [{"id": "P_1"}]}
    assert _board(here)[1] == ["T_1", "T_2"]
    assert _board({**here, "projects_more": 4})[1] == ["T_2"]


def test_a_task_that_a_turn_rests_on_is_asked_for_where_the_roster_has_it_not():
    from collab.client.turn_runner import read_state
    asked = []
    case = SimpleNamespace(finding=SimpleNamespace(subject="G_1"), tasks=[{"id": "T_1"}, {"id": "T_far"}, {"id": "T_gone"}])
    listed = {"tasks": [{"id": "T_1"}], "participants": []}
    hub = SimpleNamespace(goal=lambda g: {}, bounded_snapshot=lambda: {**listed, "tasks_more": 9},
                          task=lambda t: asked.append(t) or ({"id": t} if t == "T_far" else None))
    assert set(read_state(hub, [case]).tasks) == {"T_1", "T_far"} and asked == ["T_far", "T_gone"]
    hub.bounded_snapshot = lambda: listed
    assert set(read_state(hub, [case]).tasks) == {"T_1"} and len(asked) == 2


# --- the members, and the rooms ----------------------------------------------------------------------

def _full(n):
    """One member's report with every field at its limit in characters of four bytes: 25 KB of a roster."""
    text, at = FOUR * 150, 1798395000.1234567
    quotas = {FOUR * 20 + f"{k}": {"used_pct": 42.3, "resets_at": at} for k in range(8)}
    from collab.telemetry import NESTED, NUMBERS, TEXT
    worker = {f: quotas if f == "quotas" else True if f in ("enabled", "running") else
              text if f in ("agent", "model", "source", "cost_kind", "cost_scope", "usage_model", "last_model", "quota_scope") else at for f in NESTED["worker"]}
    return {**dict.fromkeys(NUMBERS, at), **dict.fromkeys(TEXT, text), "model": text, "quotas": quotas, "worker": worker,
            "subagents": {"active": 3, "total": 9, "source": text, "observed_at": at}, **{FOUR * 62 + f"{k}": FOUR * 64 for k in range(6)}}


def test_the_largest_answer_there_can_be_is_under_what_a_client_reads(board, session):
    """As many members as a session takes, each with a name of 64 characters of four bytes and forty of them with every field at its limit; more
    tasks, projects and rooms than are listed; 20 long messages. The 50 members of an earlier measurement had no worker's figures: with those and a
    full board they were 2.5 MB, past the 2 MiB, and nobody would have had a roster. Whoever makes a field longer finds out here."""
    from fastapi.testclient import TestClient
    tokens = [f"token-{n}-" + "x" * 24 for n in range(hubs.MEMBERS_MOST - 1)]
    words = {"focus": FOUR * 500, "repo": FOUR * 500, "branch": FOUR * 500, "color": "#00cccc", "machine_id": "m_00000000000000aa"}
    ids = [board.store.add_participant(f"{n:04d}" + FOUR * 60, token, meta=words).id for n, token in enumerate(tokens)]
    with TestClient(session["app"]) as client:
        for token in tokens[:40]:
            assert client.post(f"{V1}/stats", json={"stats": _full(0)}, headers=request_headers(token)).status_code == 200
            assert client.post(f"{V1}/activity", json={"state": "working", "what": FOUR * 400, "files": ["src/" + FOUR * 200] * 20},
                               headers=request_headers(token)).status_code == 200
        board.store.add_batch("B_1", name=FOUR * 200, opened_by="alice")
        board.tasks(hubs.TASKS_LISTED + 100, title=FOUR * 200, owner="m1", owner_id=ids[1], detail=FOUR * 100, join_open_batch=True)
        for n in range(hubs.PROJECTS_LISTED + 50):
            board.store.upsert_project(f"P_{n}", title=FOUR * 200, owner="m1", owner_id=ids[1], created_by="m1", created_by_id=ids[1])
        for n in range(1_000):
            board.store.add_room(f"{n:04d}" + FOUR * 60, "alice")
        for n in range(20):
            board.store.append(Envelope(kind="chat", sender="m1", sender_id=ids[1], room="general", text=FOUR * 8_000))
        got = {path: client.get(f"{V1}/{path}", headers={**request_headers(tokens[1]), "Accept-Encoding": "identity"}) for path in ("participants", "snapshot")}
    sizes, roster = {path: len(answer.content) for path, answer in got.items()}, got["participants"].json()
    assert 1_500_000 < sizes["participants"] < ROSTER_MOST * 0.98 and 2_000_000 < sizes["snapshot"] < SNAPSHOT_MOST * 0.95, sizes
    assert len(roster["participants"]) == hubs.MEMBERS_MOST and roster["participants_cut"] == 3, "nobody is left out"
    me = next(p for p in roster["participants"] if p["id"] == ids[1])
    assert len(me["focus"]) == 500 and me["stats"]["worker"], "and the reader's own row is whole"
    assert len(roster["batch"]["holding"]) == hubs.HOLDING_LISTED and roster["batch"]["holding_more"] == 1_050
    assert 0 < len(roster["rooms"]) < 1_001 and len(roster["rooms"]) + roster["rooms_more"] == 1_001


@pytest.mark.parametrize("many, cut", [(20, 0), (30, 1), (60, 2)])
def test_a_members_figures_go_first_and_then_their_words(many, cut):
    row = {"id": "p", "name": "n", "connected": True, "focus": "f" * 500, "repo": "r" * 500, "branch": "b" * 500, "color": "#00cccc", "last_seen": 1.0,
           "stats": {"model": "opus", "worker": {"source": "w" * 8_000 if many < 60 else "w"}, "note": "n" * (9_000 if many == 60 else 1)},
           "activity": {"state": "working", "what": "a" * 120, "files": ["f" * 80] * 6}}
    people = [{**row, "id": f"p{n}", "last_seen": float(n)} for n in range(many)]
    if many == 30:
        people = [{**p, "stats": {**p["stats"], "worker": {"source": "w" * 30_000}}} for p in people]
    if many == 60:
        people = [{**p, "focus": "f" * 3_000, "stats": {"model": "opus", "note": "n" * 8_000}} for p in people]
    rows, how = hubs._people_within(people, "p7")
    assert (how, len(rows)) == (cut, many) and rows[7] == people[7]
    assert all((r["id"], r["name"], r["connected"], r["last_seen"], r["color"]) == (p["id"], "n", True, p["last_seen"], "#00cccc") for r, p in zip(rows, people))
    if cut:
        assert "worker" not in rows[0]["stats"] and rows[0]["stats"]["model"] == "opus"
        assert len(rows[0]["focus"]) == (80 if cut == 2 else 500) and ("files" in rows[0]["activity"]) == (cut == 1)


def test_a_session_takes_no_more_members_than_a_roster_has_room_for(session, monkeypatch):
    from fastapi.testclient import TestClient
    from test_hub import _join

    from collab.server import app as apps
    monkeypatch.setattr(apps, "MEMBERS_MOST", 2)
    with TestClient(session["app"]) as client:
        bob = _join(client, session, "bob")
        body = {**OUR_JOIN, "invite": session["invite"], "name": "cal", "hello": {}}
        refused = client.post(f"{V1}/join", json=body)
        assert refused.status_code == 409 and "collab kick" in refused.json()["detail"]
        assert _join(client, session, "bob", resume_token=bob["token"])["token"], "whoever is one of them comes back"


def test_the_rooms_a_reader_is_in_are_named_before_the_rest(board, monkeypatch):
    monkeypatch.setattr(hubs, "ROOMS_BYTES", 2_048)
    board.store.add_room("ours", "alice", private=True, members=[board.host])
    for n in range(300):
        board.store.add_room(f"room-{n:03d}", "alice")
    shown = board.shown()
    assert shown["rooms"][:2] == ["general", "ours"] and shown["rooms"][-1] == "room-299"
    assert len(shown["rooms"]) + shown["rooms_more"] == 302 and hubs._bytes(shown["rooms"]) <= 2_100


def test_what_a_member_says_of_itself_adds_up_to_no_more(board):
    """Six unknown figures were allowed in a report and reports are merged: sixty left 365, 114 KB on everybody's roster. A whole number has no length
    of its own, and a control character is six bytes of JSON."""
    from collab.protocol import bounded_meta
    bob = _bob(board)
    for k in range(20):
        board.hub.merge_stats(bob, {"tokens_in": k, **{f"new-{k}-{n}": n for n in range(6)}})
    board.hub.merge_stats(bob, {"context_tokens": int("9" * 200), "tokens_out": int("9" * 4_000), "lines_added": int("9" * 200), "huge": int("9" * 4_000), "last": 7})
    stats = next(p for p in board.shown()["participants"] if p["id"] == bob)["stats"]
    assert {k for k in stats if k.startswith("new")} == {f"new-19-{n}" for n in range(1, 6)} and stats["last"] == 7
    assert stats["tokens_in"] == 19 and not {"context_tokens", "tokens_out", "lines_added", "huge"} & set(stats)
    assert bounded_meta({"focus": "one\r\ntwo\x1b[2J" + "\x01" * 400, "repo": "a\x01b"}) == {"focus": "one two[2J", "repo": "ab"}
    assert board.hub.set_activity(bob, {"state": "working", "what": "one\ntwo\x01", "files": ["a\x01.py"]})["what"] == "one two"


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
