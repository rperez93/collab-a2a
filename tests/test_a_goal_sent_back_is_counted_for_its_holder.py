"""How often reports on a goal were rejected, and when last, at the hub (R3.12).

For a revision and for whoever holds it: a goal changed, or given to somebody else, starts with
none. It is what a retry is counted by, and from when a holder has its time again.
"""
from __future__ import annotations

from test_a_promise_says_when_a_goal_is_overdue import _goal, _op, _report, _seen, _send, team  # noqa: F401 – fixture


def _back(client, team, goal, revision=1, by="cal"):  # noqa: F811
    r = _send(client, team[by], _op("goal.verify", {"goal_id": goal, "revision": revision, "result": "rejected"}))
    assert r.status_code == 200, r.text


def test_each_rejection_counts_and_a_check_that_passes_does_not(client, team):  # noqa: F811
    goal = _goal(client, team)
    assert _seen(client, team, goal)["sent_back"] is None
    times = []
    for n in (1, 2, 3):
        _report(client, team, goal, (f"e{n}", "commit"), kind="goal.complete")
        assert (_seen(client, team, goal)["sent_back"] or {"times": 0})["times"] == n - 1, "a report counted as a rejection"
        _back(client, team, goal)
        seen = _seen(client, team, goal)
        assert seen["state"] == "active" and seen["sent_back"]["times"] == n
        times.append(seen["sent_back"]["at"])
    assert times == sorted(times) and times[-1] >= seen["evidence_at"]
    _report(client, team, goal, ("e4", "commit"), kind="goal.complete")
    _send(client, team["cal"], _op("goal.verify", {"goal_id": goal, "revision": 1, "result": "verified"}))
    assert _seen(client, team, goal)["sent_back"]["times"] == 3


def test_a_changed_goal_and_a_new_holder_begin_with_none(client, team):  # noqa: F811
    goal = _goal(client, team)
    _report(client, team, goal, ("e1", "commit"), kind="goal.complete")
    _back(client, team, goal)
    r = _send(client, team["ann"], _op("goal.revise", {"goal_id": goal, "objective": "ship it"}, expected_revision=1))
    assert r.status_code == 200 and _seen(client, team, goal)["sent_back"] is None
    _report(client, team, goal, ("e2", "commit"), kind="goal.complete", revision=2)
    _back(client, team, goal, revision=2)
    _send(client, team["bob"], _op("goal.release", {"goal_id": goal, "revision": 2}))
    r = _send(client, team["ann"], _op("goal.revise", {"goal_id": goal}, target={"participant": team["cal"]["id"]}, expected_revision=2))
    assert r.status_code == 200, r.text
    assert _seen(client, team, goal)["assignment"]["generation"] == 2 and _seen(client, team, goal)["sent_back"] is None


def test_a_check_of_nothing_counts_nothing(client, team):  # noqa: F811
    goal = _goal(client, team)
    r = _send(client, team["cal"], _op("goal.verify", {"goal_id": goal, "revision": 1, "result": "rejected"}))
    assert r.status_code == 409 and _seen(client, team, goal)["sent_back"] is None
