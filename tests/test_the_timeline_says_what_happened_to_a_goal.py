"""TIMELINE is where a person looks for what happened to the work: a goal event there said «op»."""
from __future__ import annotations

from collab.client import panels as P
from test_the_dashboard_shows_private_intake import P_, _h, _op, _polled, _viewer, hub  # noqa: F401 – fixture
from collab.client import dashboard as D


def test_every_step_of_a_goal_is_named_as_the_viewer_reads_it(hub):  # noqa: F811
    send = hub["send"]
    ref = {"id": send("ann", "intake.create", {"text": "x"})["intake_id"], "revision": 1}
    send("hal", "intake.claim", {"intake": ref})
    send("hal", "intake.ready", {"intake": ref, "objective": "ship", "acceptance": ["c"]})
    hal = hub["people"]["hal"]
    made = hub["client"].post(f"{P_}/ops", headers=_h(hal["token"]), json={
        **_op("goal.set", {"objective": "ship", "acceptance": ["c"]}), "intake": ref, "target": {"participant": hal["id"]}})
    goal = made.json()["operation"]["goal_id"]
    send("hal", "goal.progress", {"goal_id": goal, "revision": 1, "stage": "working"})
    viewer = _viewer(hub, "dave")
    _polled(viewer)
    rows = [text for text, _ in P.render("timeline", D.context(viewer), 200, 40)]
    assert any(f"goal.set {goal} r1 · committed" in row for row in rows), rows
    assert any(f"goal.progress {goal}" in row for row in rows) and not any(row.endswith(" op") for row in rows), rows
