"""«A reopened dashboard shows the evidence and actions of closed-dashboard reviews» (plan D4.8).

A review is made by the daemon, and a viewer keeps nothing for the next one. What was looked for: a
finding, the question asked about it or the line left for the person, on no screen of whoever opens
the dashboard after it all happened, because they reach only a viewer that is open at the time.

Real: the hub on loopback, one participant's whole daemon with its review loop, and the viewer as
`collab dashboard` makes it, with its own polls and its own frame. The hour of silence is written
into the hub's record; the wait between two steps is a second.
"""
from __future__ import annotations

from collab.client import dashboard as D
from collab.client import followup, followup_taken
from collab.client import tui as T
from test_a_finding_is_told_once_by_the_confirmed_reviewer import _ops, world  # noqa: F401 – fixture
from test_the_daemon_reviews_without_a_model import _quiet_for, every  # noqa: F401 – fixture
from test_the_dashboard_answers_the_five_questions import _settle
from whole_daemon import until


def _open(profile):
    """A viewer of its own, by the steps of `tui.run`: from what is on disk and at the hub, and nothing else."""
    model = T.Model(profile=profile)
    model.load_initial(limit=T.DASHBOARD_OPEN_WITH)
    viewer = T.Tui(model, view="dashboard")
    viewer.dash.recap = T._dashboard_recap(model)
    return viewer


def _drawn(viewer) -> str:
    viewer.model.refresh_side()
    viewer.dash.intakes_at = viewer.dash.goals_at = float("-inf")
    D.poll_intakes(viewer)
    D.poll_goals(viewer)
    _settle(viewer)
    return "\n".join(text for _, _, text, _ in D.frame(viewer, 160, 48))


def _close(viewer):
    T._dashboard_closed(viewer.model, viewer.dash.recap)
    viewer.model.inbox.close()


def test_a_reopened_dashboard_shows_the_evidence_and_actions_of_closed_dashboard_reviews(world, monkeypatch):  # noqa: F811
    for module in (followup, followup_taken):
        monkeypatch.setattr(module, "WAIT", 1.0)
    kept = {}

    def meanwhile(daemon):
        kept["goal"] = goal = world.goal("one")
        before = _open(world.profile)
        assert "needs a person" not in _drawn(before) and "open issues" not in _drawn(before), "nothing to show yet"
        _close(before)
        # NO DASHBOARD IS OPEN from here until all of it has happened.
        _quiet_for(world, goal, 3600)
        until(lambda: _ops(world, "review.finding") and _ops(world, "followup.sent"), "the finding and the question", 40)
        until(daemon._review_followups.lines, "the line for the person", 40)
        looked = daemon._review.passes
        until(lambda: daemon._review.passes > looked + 2, "it written down for whoever looks")
        after = _open(world.profile)
        kept["screen"] = _drawn(after)
        _close(after)

    world.run(meanwhile, 120)
    goal, screen = kept["goal"], kept["screen"]
    assert "open issues: 1" in screen, screen                                       # that it was found
    assert f"goal {goal} no_evidence (asked)" in screen, screen                     # what, and that it was asked about
    assert f"{goal} needs a person · collab goal show {goal}" in screen, screen     # what is left to do, and with what
    assert "reviews: looked" in screen, screen                                      # and by a loop that still runs
