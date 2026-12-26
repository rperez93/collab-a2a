"""A holder's promise says when a goal is overdue — from the record, not from silence.

HUB HALF ONLY of the plan's R3.3: the `checkpoint.promise` operation, its rules
and its reading on `GET /goals/{id}`. The PROGRESS CLASSIFICATION — «a fresh
heartbeat is not progress», a stalled task with a live process detected and a
long test left alone (`test_a_fresh_heartbeat_is_not_progress.py`) — is the
daemon's review loop's, built on this, and is not covered here.
"""

from __future__ import annotations


import pytest

from collab import orchestration_schema as schema

OPS = "/ext/collab/v1/ops"


def _h(token):
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0", "Authorization": f"Bearer {token}"}


def _join(client, session, name):
    r = client.post("/ext/collab/v1/join", json={
        "protocol_major": 2, "version": "2.0.0", "invite": session["invite"], "name": name,
        "hello": {"machine_id": "m_00000000000000aa", "orchestration": 1}})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture()
def team(client, session, monkeypatch):
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    session["store"].set_policy("shared", set_by="test")
    for limiter in session["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    return {n: _join(client, session, n) for n in ("ann", "bob", "cal")} | {"store": session["store"]}


def _op(kind, body, **extra):
    return {"op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body, **extra}


def _send(client, who, op):
    return client.post(OPS, headers=_h(who["token"]), json=op)


def _goal(client, team):
    r = _send(client, team["ann"], _op("goal.set", {"objective": "ship"},
                                       target={"participant": team["bob"]["id"]}))
    return r.json()["operation"]["goal_id"]


def _promise(goal, revision=1, kind="test", due=600, **extra):
    return _op("checkpoint.promise", {"goal_id": goal, "revision": revision, "evidence_kind": kind,
                                      "due_in_seconds": due, **extra})


def _seen(client, team, goal):
    return client.get(f"/ext/collab/v1/goals/{goal}", headers=_h(team["cal"]["token"])).json()["goal"]


def test_only_the_holder_promises_on_its_current_revision(client, team):
    goal = _goal(client, team)
    for who, want in (("cal", 403), ("ann", 403)):
        assert _send(client, team[who], _promise(goal)).status_code == want
    assert _send(client, team["bob"], _promise(goal, revision=2)).status_code == 409
    made = _send(client, team["bob"], _promise(goal, note="the q3 suite"))
    assert made.status_code == 200 and made.json()["operation"]["result"] == "promised"
    again = _send(client, team["bob"], _promise(goal, note="the q3 suite"))
    assert again.json()["operation"]["result"] in ("already_promised", "renewed")


def test_overdue_is_read_off_the_record_and_a_report_keeps_the_promise(client, team):
    goal = _goal(client, team)
    _send(client, team["bob"], _promise(goal, due=30))
    with team["store"]._lock:          # thirty seconds pass
        team["store"]._db.execute("UPDATE goal_promises SET due_at = due_at - 60")
        team["store"]._db.commit()
    seen = _seen(client, team, goal)["promises"]
    assert [(p["evidence_kind"], p["overdue"], p["kept"]) for p in seen] == [("test", True, False)]
    _send(client, team["bob"], _op("goal.complete", {"goal_id": goal, "revision": 1,
                                                     "evidence": [{"id": "e1", "kind": "test"}]}))
    seen = _seen(client, team, goal)["promises"]
    assert (seen[0]["overdue"], seen[0]["kept"]) == (False, True)


def test_a_released_holder_promises_nothing(client, team):
    goal = _goal(client, team)
    _send(client, team["bob"], _op("goal.release", {"goal_id": goal, "revision": 1}))
    r = _send(client, team["bob"], _promise(goal))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "not_target"


def test_moving_a_promise_again_and_again_is_bounded(client, team):
    from collab.server import goals
    goal = _goal(client, team)
    _send(client, team["bob"], _promise(goal, due=60))
    answers = [_send(client, team["bob"], _promise(goal, due=61 + n)).status_code
               for n in range(goals.MAX_PROMISE_RENEWALS + 1)]
    assert answers[:-1] == [200] * goals.MAX_PROMISE_RENEWALS and answers[-1] == 409


def test_the_promise_table_stays_one_row_per_kind(client, team):
    goal = _goal(client, team)
    for kind in ("commit", "test", "pr", "review", "test"):
        _send(client, team["bob"], _promise(goal, kind=kind, due=300))
    with team["store"]._lock:
        n = team["store"]._db.execute("SELECT COUNT(*) FROM goal_promises").fetchone()[0]
    assert n == 4


def _report(client, team, goal, *evidence, kind="goal.progress", revision=1):
    body = {"goal_id": goal, "revision": revision,
            "evidence": [{"id": i, "kind": k} for i, k in evidence]}
    if kind == "goal.progress":
        body["stage"] = "working"
    r = _send(client, team["bob"], _op(kind, body))
    assert r.status_code == 200, r.text


def _later(team, seconds):
    """Everything the hub noted moves into the past."""
    with team["store"]._lock:
        db = team["store"]._db
        for table, columns in {"goals": ("updated_at",), "goal_promises": ("due_at", "at"),
                               "goal_evidence_arrivals": ("at",), "goal_reports": ("at",),
                               "goal_revisions": ("created_at",)}.items():
            for column in columns:
                db.execute(f"UPDATE {table} SET {column} = {column} - ?", (seconds,))
        db.commit()


def test_a_checkpoint_is_kept_before_the_goal_is_complete(client, team):
    """Only `goal.complete` kept a promise, so a checkpoint reached on time,
    with its evidence, still turned overdue."""
    goal = _goal(client, team)
    _send(client, team["bob"], _promise(goal, kind="test", due=1500))
    _report(client, team, goal, ("tr_88", "test"))
    _later(team, 1600)
    seen = _seen(client, team, goal)
    assert seen["state"] == "active"
    assert (seen["promises"][0]["kept"], seen["promises"][0]["overdue"]) == (True, False)


@pytest.mark.parametrize("report", ["goal.progress", "goal.complete"])
def test_evidence_of_another_kind_keeps_nothing(client, team, report):
    goal = _goal(client, team)
    _send(client, team["bob"], _promise(goal, kind="test", due=30))
    _report(client, team, goal, ("abc123", "commit"), kind=report)
    _later(team, 60)
    promise = _seen(client, team, goal)["promises"][0]
    assert (promise["kept"], promise["overdue"]) == (False, True)


def test_evidence_from_before_the_promise_does_not_keep_it(client, team):
    """Sent again after the promise, the same run is still the old one."""
    goal = _goal(client, team)
    _report(client, team, goal, ("tr_1", "test"))
    _later(team, 60)
    _send(client, team["bob"], _promise(goal, kind="test", due=600))
    _report(client, team, goal, ("tr_1", "test"))
    assert _seen(client, team, goal)["promises"][0]["kept"] is False
    _report(client, team, goal, ("tr_2", "test"))
    assert _seen(client, team, goal)["promises"][0]["kept"] is True


def test_the_record_says_when_evidence_last_arrived_and_working_does_not_move_it(client, team):
    """`updated_at` moves on a bare «working», so a holder that only said so
    reset every stall clock: the fresh heartbeat in another field."""
    goal = _goal(client, team)
    first = _seen(client, team, goal)
    assert first["evidence_at"] is None and first["revision_at"] == pytest.approx(first["updated_at"], abs=1)
    _report(client, team, goal, ("tr_1", "test"))
    _later(team, 1000)
    before = _seen(client, team, goal)
    _report(client, team, goal)
    _report(client, team, goal, ("tr_1", "test"))
    after = _seen(client, team, goal)
    assert after["evidence_at"] == before["evidence_at"] and after["revision_at"] == before["revision_at"]
    assert after["updated_at"] > before["updated_at"] + 900
    _report(client, team, goal, ("abc", "commit"))
    assert _seen(client, team, goal)["evidence_at"] > before["evidence_at"] + 900


def test_a_new_revision_starts_without_evidence(client, team):
    goal = _goal(client, team)
    _report(client, team, goal, ("tr_1", "test"))
    _later(team, 1000)
    _send(client, team["ann"], _op("goal.revise", {"goal_id": goal, "objective": "ship it"},
                                   expected_revision=1))
    seen = _seen(client, team, goal)
    assert seen["evidence_at"] is None and seen["revision_at"] > seen["updated_at"] - 1


def test_two_old_items_sent_in_turn_are_not_progress(client, team):
    """Only the last ones sent were remembered, so a, b, a, b was an arrival
    each time and a stalled goal seemed to move for ever (R7H-10)."""
    goal = _goal(client, team)
    seen = []
    for item in ("a", "a", "b", "a", "b", "c", "a"):
        _report(client, team, goal, (f"tr_{item}", "test"))
        seen.append(_seen(client, team, goal)["evidence_seq"])
    assert seen[0] == seen[1] < seen[2] == seen[3] == seen[4] < seen[5] == seen[6]
    # The same id as another kind is another item, and an old one beside a new
    # one does not hide it.
    _report(client, team, goal, ("tr_a", "commit"), ("tr_a", "test"))
    assert _seen(client, team, goal)["evidence_seq"] > seen[-1]


def test_evidence_after_many_full_reports_still_arrives(client, team):
    """The memory was sized by reports and filled by items: after sixteen full
    ones a promised commit, delivered, read as not kept (R8H-3)."""
    goal = _goal(client, team)
    for n in range(17):
        _report(client, team, goal, *((f"tr_{n}_{m}", "test") for m in range(16)))
    before = _seen(client, team, goal)["evidence_seq"]
    _send(client, team["bob"], _promise(goal, kind="commit", due=600))
    _report(client, team, goal, ("abc123", "commit"))
    seen = _seen(client, team, goal)
    assert seen["promises"][0]["kept"] is True and seen["evidence_seq"] > before
    _report(client, team, goal, ("done", "test"), kind="goal.complete")
    assert _seen(client, team, goal)["evidence_seq"] > seen["evidence_seq"]


def test_a_revision_remembers_every_item_its_reports_can_carry(tmp_path):
    from collab.server import goals
    from collab.server.store import Store
    store = Store(tmp_path / "hub.db")
    db = store._db

    def pages():
        db.commit()
        return db.execute("PRAGMA page_count").fetchone()[0]

    def show(n, revision=1, at=None):
        goals._arrived(db, "g_" + "0" * 32, revision, [{"kind": "test", "id": f"{n:064d}"}],
                       float(n) if at is None else at)

    def latest(revision=1):
        return db.execute("SELECT at FROM goal_evidence_arrivals WHERE revision=?", (revision,)).fetchone()[0]
    before = pages()
    for n in range(goals.MAX_ITEMS_SHOWN + 50):
        show(n)
    size = (pages() - before) * db.execute("PRAGMA page_size").fetchone()[0]
    assert latest() == goals.MAX_ITEMS_SHOWN - 1, "past the bound an item is no arrival"
    show(1, revision=2, at=1e6)
    assert latest(2) == 1e6, "a new revision starts afresh"
    print(f"\n{size} bytes for everything one revision can be shown")
    store.close()
    assert size < 300_000


def test_what_an_older_revision_was_shown_is_forgotten(client, team):
    def rows():
        with team["store"]._lock:
            return [r[0] for r in team["store"]._db.execute("SELECT revision FROM goal_items_shown")]
    goal = _goal(client, team)
    _report(client, team, goal, ("tr_1", "test"), ("tr_2", "test"))
    assert rows() == [1, 1]
    _send(client, team["ann"], _op("goal.revise", {"goal_id": goal, "objective": "y"}, expected_revision=1))
    assert rows() == []
    _report(client, team, goal, ("tr_1", "test"), kind="goal.complete", revision=2)
    assert rows() == [2]
    _send(client, team["cal"], _op("goal.verify", {"goal_id": goal, "revision": 2, "result": "verified"}))
    assert rows() == []


def test_evidence_costs_one_row_a_kind_however_often_it_is_reported(client, team):
    goal = _goal(client, team)
    for n in range(20):
        _report(client, team, goal, (f"tr_{n}", "test"), (f"c_{n}", "commit"))
    with team["store"]._lock:
        assert team["store"]._db.execute("SELECT COUNT(*) FROM goal_evidence_arrivals").fetchone()[0] == 2


def test_the_page_names_the_states_the_hub_serves(client, team):
    """The schema of a goal record said «open» and «completed», which no hub
    ever served, and the first classifier was written to those words."""
    from pathlib import Path
    page = (Path(__file__).parents[1] / "docs/orchestration-protocol.md").read_text()
    section = page.split("### A goal's state")[1].split("###")[0]
    source = (Path(__file__).parents[1] / "src/collab/server/goals.py").read_text()
    for state in ("active", "reported", "verified", "cancelled"):
        assert f"| `{state}` |" in section and f"'{state}'" in source.replace('"', "'")
        schema.GOAL_RECORD({"goal_id": "g_1", "revision": 1, "issuer": "p_1", "objective": "x",
                            "state": state}, "goal")
    assert _seen(client, team, _goal(client, team))["state"] == "active"


def test_a_finding_is_keyed_by_the_goals_own_evidence_not_by_the_feed(client, team):
    """Keyed by the reviewer's feed position, every pass was new evidence, and
    the same question was asked once a pass."""
    def last():
        with team["store"]._lock:
            return team["store"]._db.execute("SELECT MAX(seq) FROM events").fetchone()[0]
    goal = _goal(client, team)
    assert _seen(client, team, goal)["evidence_seq"] == last(), "the revision's own event"
    _report(client, team, goal, ("tr_1", "test"))
    arrived = _seen(client, team, goal)["evidence_seq"]
    assert arrived == last()
    _report(client, team, goal)
    _report(client, team, goal, ("tr_1", "test"))
    assert _seen(client, team, goal)["evidence_seq"] == arrived < last()

    def finding():
        return _send(client, team["cal"], _op("review.finding", {
            "subject": goal, "subject_kind": "goal", "condition": "no_evidence",
            "evidence_revision": _seen(client, team, goal)["evidence_seq"]}))
    assert [finding().json()["operation"]["result"] for _ in range(3)] == \
        ["recorded", "coalesced", "coalesced"]
    _send(client, team["ann"], _op("goal.revise", {"goal_id": goal, "objective": "y"}, expected_revision=1))
    assert _seen(client, team, goal)["evidence_seq"] == last()


def test_evidence_in_a_report_past_its_budget_can_still_key_a_finding(client, team, monkeypatch):
    """That report's event is removed, so its seq is above every seq left in
    the log; judged by those, the finding was from the future."""
    from collab.server import report_budget
    monkeypatch.setattr(report_budget, "EVENTS_PER_SUBJECT", 1)
    goal = _goal(client, team)
    _report(client, team, goal, ("tr_1", "test"))
    _report(client, team, goal, ("tr_2", "test"))
    seen = _seen(client, team, goal)["evidence_seq"]
    with team["store"]._lock:
        assert seen > team["store"]._db.execute("SELECT MAX(seq) FROM events").fetchone()[0]

    def finding(evidence):
        return _send(client, team["cal"], _op("review.finding", {
            "subject": goal, "subject_kind": "goal", "condition": "no_evidence", "evidence_revision": evidence}))
    assert finding(seen).status_code == 200
    assert finding(seen + 50).json()["detail"]["code"] == "unknown_evidence"


def test_goal_tables_from_before_the_seq_was_kept_still_open(tmp_path):
    from collab.server.store import Store
    path = tmp_path / "hub.db"
    store = Store(path)
    for table in ("goal_revisions", "goal_evidence_arrivals"):
        store._db.execute(f"ALTER TABLE {table} DROP COLUMN seq")
    store._db.commit()
    store.close()
    again = Store(path)
    assert "seq" in again._columns("goal_revisions") and "seq" in again._columns("goal_evidence_arrivals")
    again.close()
