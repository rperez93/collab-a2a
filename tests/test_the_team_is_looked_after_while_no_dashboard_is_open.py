"""Scenario 10 of the plan, as ONE STORY (R3.12, with R3.1–R3.4 and D4.8).

«Three orchestrators, dashboards closed; stall, long test, ready task; reviewer stops and returns.»
«Two local reviewers and one remote. Restore coverage within two intervals when eligible. Show a gap if
none is authorized. One follow-up; the test uninterrupted; the task offered once; the dashboard shows
evidence and actions.»

Each piece has a test of its own. What is asked here is whether they hold TOGETHER, with everything going
on at once and nobody looking.

THE CAST. On one machine dee and eve, who review; cal, whose goal has stopped moving; bob, whose long test
is promised for later; ida, idle, and work on the board that nobody has. On another machine far, who reviews.
Eight whole daemons, with ann's and hal's, who ask for and settle the goals, on a real hub on loopback, each with a stand-in pane that writes down what it was handed.
Time is moved, as in test_a_request_asks_one_question_and_wakes_nobody_while_it_waits: the intervals and the
waits are the product's own, a review a minute, a stall after fifteen. «Another machine» is SIMULATED: another
machine id and another home, in this process. Each machine's own setting is answered by who asks for it,
since one process has one settings file.
"""
from __future__ import annotations

import time

import pytest

from collab import activity, diagnostics, peers
from collab.client import capabilities, daemon as d
from collab.client.review_wiring import ReviewWiring
from test_a_goal_is_held_until_what_it_waits_for_is_done import goal
from test_a_reopened_dashboard_shows_the_reviews_made_while_it_was_closed import _close, _drawn, _open
from test_a_request_asks_one_question_and_wakes_nobody_while_it_waits import Team
from whole_daemon import until

INTERVAL = 60.0
REVIEWERS = ("dee", "eve", "far")


@pytest.fixture
def story(live_server, tmp_path, monkeypatch):
    team = Team(live_server, tmp_path, monkeypatch)
    monkeypatch.setattr(diagnostics, "tracing_enabled", lambda: True)
    here = peers.machine_id()
    try:
        for name in ("ann", "hal", "cal", "bob", "ida", "dee", "eve", "far"):
            team.join(name, machine_id="m_00000000000000ff" if name == "far" else here)
        team.every = dict.fromkeys(team.people, 0)
        team.every.update(dict.fromkeys(REVIEWERS, INTERVAL))
        called = {person.id: name for name, person in team.people.items()}
        team.called = called
        tune = ReviewWiring.tune
        monkeypatch.setattr(ReviewWiring, "tune", lambda self, every, now: tune(self, team.every[called[self.me]], now))
        monkeypatch.setattr(capabilities, "build", _published(capabilities.build, team))
        yield team
    finally:
        for pane in team.panes:
            pane.kill()
            pane.wait()


def _published(build, team):
    def said(profile, **facts):
        return {**build(profile, **facts), "review": "periodic" if team.every[profile.name] else "off"}
    return said


def go(team, daemons, seconds, step=10):
    """`seconds` pass, and in each `step` of them every daemon that runs has had its beats and ended what
    it had to ask or say. By the clock alone an hour was over before anybody had its first answer."""
    def rests():
        return all(task is None or task.done() for daemon in daemons.values()
                   for task in (daemon._refresh_tasks.get(n) for n in ("review", "review-goals", "review-send")))
    for _ in range(int(seconds // step)):
        team.clock.ahead += step
        was = dict(team.beats)
        until(lambda: all(team.beats.get(n, 0) >= was.get(n, 0) + 2 for n in daemons) and rests(), "a beat of every daemon", 60)


def comes_to(team, daemons, so, what):
    """The daemons' time goes on until it is so, FOR A MINUTE OF OURS AT THE MOST. A word that one of them sends goes over a real connection to a real hub, and
    from there to the next, while minutes of their time pass in a second of ours: looked at after so many of those, it was now and then still on its way."""
    ends = time.monotonic() + 60
    while not so():
        assert time.monotonic() < ends, f"not within a minute: {what}"
        go(team, daemons, 5, 5)
        time.sleep(0.1)


def reviewer_of(team, who):
    """Who is confirmed for `who`, while it counts, by the hub's own list as the dashboard reads it."""
    from collab.client.hub_client import HubClient
    with HubClient(team.live["base"], "ann-token") as hub:
        rows = hub._request("GET", "/ext/collab/v1/review")["assignments"]
    row = next((r for r in rows if r["subject"] == team.people[who].id and r["counts"]), None)
    return team.called[row["reviewer"]] if row else None


def asked(team):
    """[(who asked, whom, about what)] of every question a reviewer sent."""
    return [(team.called[a], team.called[b], about) for a, b, about in team.rows(
        "SELECT sender_id, json_extract(payload, '$.body.op.target.participant'), json_extract(payload, '$.body.op.body.subject')"
        " FROM events WHERE kind='op' AND json_extract(payload, '$.body.op.kind')='followup.sent' ORDER BY seq")]


def ready_task(team):
    """Work on the board that is nobody's, and ida with nothing to do."""
    now = team.clock.time()
    activity.write_local(team.profiles["ida"], {"state": "idle", "since": now, "stated_at": now, "updated_at": now})
    team.store.add_batch("b1", name="q3", opened_by="ann")
    team.store.upsert_task("T1", title="the totals", state="TASK_STATE_SUBMITTED", owner=None, room=None,
                           created_by="ann", join_open_batch=True)


def back(team, daemons, name):
    """The daemon of `name` started again, beside those that never stopped; and its life, to be waited for."""
    daemon = d.Daemon(team.profiles[name])
    life = team.start(daemon)
    until(lambda: daemon.state == "live" or life.done(), f"{name} back", 60)
    assert not life.done(), life.exception() or "it ended at once"
    daemons[name] = daemon
    return life


def test_a_stall_is_asked_about_once_a_long_test_is_let_be_and_a_reviewer_that_stops_is_covered(story):
    team, kept = story, {}

    def life(daemons):
        stalled, tested = goal(team, "cal", "mend the refunds"), goal(team, "bob", "run the long suite")
        kept.update(stalled=stalled, tested=tested)
        team.until(lambda: team.handed("cal", "refunds") and team.handed("bob", "long suite"), "both goals before their holders")
        team.op("bob", "checkpoint.promise", {"goal_id": tested, "revision": 1, "evidence_kind": "test",
                                              "due_in_seconds": 4 * 3600})
        ready_task(team)

        # EVERYBODY HERE IS LOOKED AFTER by dee or eve, and far, alone on its machine, by itself.
        go(team, daemons, 120)
        comes_to(team, daemons, lambda: all(reviewer_of(team, who) for who in ("cal", "bob", "ida", "dee", "eve", "far")), "somebody for everybody")
        first = {who: reviewer_of(team, who) for who in ("cal", "bob", "ida", "dee", "eve", "far")}
        assert set(first[w] for w in ("cal", "bob", "ida")) <= {"dee", "eve"}, first
        assert (first["dee"], first["eve"], first["far"]) == ("eve", "dee", "far"), first

        # HALF AN HOUR. The stall is asked about, once, by the one confirmed for its holder.
        go(team, daemons, 1800)
        assert asked(team) == [(first["cal"], "cal", stalled)]
        kept["offers"] = [len(team.lines(who, "unclaimed task")) for who in ("ida", "cal", "bob")]

        # WHOEVER ASKED STOPS. Somebody eligible is there: covered within two intervals of its own.
        gone = first["cal"]
        other = next(n for n in ("dee", "eve") if n != gone)
        left = daemons.pop(gone)
        team.leave(left)
        until(lambda: left.state == "stopped", "it to stop")
        began = team.clock.ahead
        while {reviewer_of(team, w) for w in ("cal", "bob", "ida")} != {other}:
            go(team, daemons, 5, 5)
            assert team.clock.ahead - began <= 2 * INTERVAL, "not covered within two intervals"
        kept["covered in"] = team.clock.ahead - began

        go(team, daemons, 600)
        assert len(asked(team)) == 1, "asked again by whoever took over"

        # IT RETURNS, and takes back what is its by the rule; nobody is asked twice for it.
        again = back(team, daemons, gone)
        go(team, daemons, 240)
        comes_to(team, daemons, lambda: {w: reviewer_of(team, w) for w in first} == first, "everybody with whom they were")
        assert len(asked(team)) == 1, "asked again by the one that came back"

        # A DASHBOARD, for the first time: what was found, that it was asked about, and what is left to do.
        # That of cal's reviewer: what is left for the person goes with the goal, back to the one that came back.
        viewer = _open(team.profiles[gone])
        kept["reviewing"] = _drawn(viewer)
        _close(viewer)

        # BOTH STOP REVIEWING: far is eligible, and from another machine.
        team.every["dee"] = team.every["eve"] = 0
        go(team, daemons, 180)
        comes_to(team, daemons, lambda: {reviewer_of(team, w) for w in ("cal", "bob", "ida", "dee", "eve")} == {"far"}, "all of them with far")

        # NOBODY IS LEFT to do it: the gap is said, and what was found is still there.
        team.every["far"] = 0
        go(team, daemons, 60)
        comes_to(team, daemons, lambda: {reviewer_of(team, w) for w in first} == {None}, "nobody with anybody")
        viewer = _open(team.profiles[other])
        kept["nobody"] = _drawn(viewer)
        _close(viewer)
        kept["asked"] = asked(team)
        team.leave(daemons.pop(gone))
        again.result(30)

    team.run_all([team.profiles[n] for n in team.profiles], life, 900)
    print(f"\ncovered again after {kept['covered in']:.0f} s")
    stalled = kept["stalled"]
    for screen in (kept["reviewing"], kept["nobody"]):
        assert "open issues: 1" in screen and f"goal {stalled} no_evidence (asked)" in screen, screen
    assert f"{stalled} needs a person · collab goal show {stalled}" in kept["reviewing"], kept["reviewing"]
    assert "nobody reviews" not in kept["reviewing"] and "nobody reviews: " in kept["nobody"], kept["nobody"]
    assert kept["tested"] not in str(kept["asked"]) and len(kept["asked"]) == 1
    assert len(team.lines("cal", "Collab question about")) == 1 and team.lines("bob", "Collab question about") == [], \
        "the long test was interrupted, or the one that stalled never heard"
    assert kept["offers"] == [1, 0, 0], "offered once to the one that is idle, and to nobody at work"


def test_a_task_that_nobody_takes_is_offered_to_an_idle_agent_once(story):
    """«The task offered once.» Each offer is a turn of the agent's, and the second says nothing the first did not."""
    team = story

    def life(daemons):
        ready_task(team)
        go(team, daemons, 1800)

    team.run_all([team.profiles["ida"]], life, 300)
    assert len(team.lines("ida", "unclaimed task")) == 1
