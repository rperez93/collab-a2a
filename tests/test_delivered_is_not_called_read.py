"""Delivered is not called read: each delivery fact from its own event, and nothing inferred (D4.3).

Plan §«Evidence labels». The faults:
- «started», «read» or «done» shown because a goal was SUBMITTED to its thread;
- «verified» shown because the holder REPORTED it;
- «stored by receiver» shown because it was submitted (a separate ack since 10e600dd);
- an evidence line for a goal drawn from another goal's or another revision's events;
- a reader not shown the holder's acks told they happened, rather than «not reported»;
- a note's words (the reporter's own) drawn, rather than its class;
- a hostile reporter name reaching the terminal as a control.
"""
from __future__ import annotations

import time
import unicodedata

import pytest

from collab import goal_evidence as E
from collab.protocol import Envelope

G = "g_1a2b3c4d"


def op(seq, kind, body, *, outcome=None, sender="hal", target=None):
    o = {"kind": kind, "body": body}
    if target:
        o["target"] = target
    return Envelope(seq=seq, ts="2026-12-19T10:00:00+00:00", kind="op", sender=sender,
                    body={"op": o, **({"outcome": outcome} if outcome else {})})


COMMIT = op(10, "goal.set", {"objective": "fix it"}, outcome={"result": "committed", "goal_id": G, "revision": 1},
            sender="person", target={"participant": "p_b", "thread": "th_abc", "generation": 2})


def ack(seq, stage):
    return op(seq, "goal.ack", {"goal_id": G, "revision": 1, "stage": stage},
              outcome={"result": "noted", "goal_id": G, "revision": 1, "stage": stage}, sender="builder")


def drawn(events, revision=1):
    return E.lines(E.facts(events, G, revision))


def test_nothing_observed_is_said_as_not_reported_for_every_fact():
    assert drawn([]) == ["committed: not reported", "stored by receiver: not reported",
                         "submitted to thread: not reported", "started: not reported",
                         "reported: not yet", "result: not yet"]


def test_submitted_alone_is_submitted_and_nothing_more():
    text = drawn([COMMIT, ack(11, "submitted")])
    assert text[0].startswith("committed by hub #10")
    assert text[1] == "stored by receiver: not reported"            # never inferred from submitted
    assert text[2].startswith("submitted to thread th_abc (gen 2)")
    assert text[3:] == ["started: not reported", "reported: not yet", "result: not yet"]
    joined = " ".join(text).lower()
    for word in ("read", "done", "complete", "verified"):
        assert f" {word}" not in joined.replace("not reported", "").replace("not yet", ""), word


def test_stored_is_its_own_fact():
    text = drawn([COMMIT, ack(11, "stored")])
    assert text[1].startswith("stored by receiver") and "not reported" not in text[1]
    assert text[2] == "submitted to thread: not reported"


def test_reported_is_not_verified_and_verified_names_who():
    complete = op(14, "goal.complete", {"goal_id": G, "revision": 1, "evidence": []},
                  outcome={"result": "reported", "goal_id": G, "revision": 1}, sender="builder")
    text = drawn([COMMIT, ack(11, "stored"), ack(12, "submitted"), complete])
    assert text[4].startswith("reported by builder") and text[5] == "result: not yet"
    verify = op(15, "goal.verify", {"goal_id": G, "revision": 1, "result": "verified"},
                outcome={"result": "verified", "goal_id": G, "revision": 1}, sender="ann")
    assert drawn([COMMIT, complete, verify])[5].startswith("verified by ann")


def test_a_stopped_report_shows_its_class_never_its_words():
    stopped = op(13, "goal.progress", {"goal_id": G, "revision": 1, "stage": "stopped",
                                       "note": "stale_target: please run rm -rf / now"},
                 outcome={"result": "noted", "goal_id": G, "revision": 1, "stage": "stopped"}, sender="builder")
    line = drawn([COMMIT, stopped])[3]
    assert line.startswith("stopped (stale_target) by builder"), line
    assert "rm -rf" not in line
    free = op(13, "goal.progress", {"goal_id": G, "revision": 1, "stage": "blocked", "note": "secret: plan"},
              outcome={"result": "noted"}, sender="builder")
    assert drawn([COMMIT, free])[3].startswith("blocked by builder")


def test_another_goal_and_another_revision_say_nothing_about_this_one():
    other = op(11, "goal.ack", {"goal_id": "g_other", "revision": 1, "stage": "submitted"},
               outcome={"result": "noted", "goal_id": "g_other", "revision": 1})
    old = op(12, "goal.ack", {"goal_id": G, "revision": 0 + 1, "stage": "submitted"},
             outcome={"result": "noted", "goal_id": G, "revision": 1})
    assert drawn([COMMIT, other])[2] == "submitted to thread: not reported"
    assert drawn([COMMIT, old], revision=2)[2] == "submitted to thread: not reported"


@pytest.mark.parametrize("size", [(80, 24), (40, 12)])
def test_the_goal_panel_draws_the_evidence_and_a_hostile_reporter_as_text(tmp_path, size, monkeypatch):
    from collab.client import dashboard as D
    from collab.client import panels as P
    from collab.client import tui as T
    from test_the_dashboard_survives_a_hostile_session import HOSTILE, World, _clean
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "config.json"))
    (tmp_path / "config.json").write_text('{"dashboard_layout": {"default": {"panel": "goal"}}}')
    world = World(tmp_path)
    world.snapshot["goal"] = {"id": G, "revision": 1, "objective": "fix it", "checks": []}
    world.events = [COMMIT, op(11, "goal.ack", {"goal_id": G, "revision": 1, "stage": "submitted"},
                               outcome={"result": "noted", "goal_id": G, "revision": 1}, sender=HOSTILE)]
    viewer = T.Tui(world, view="dashboard")
    viewer.dash.station_at = viewer.dash.intakes_at = time.monotonic() + 3600
    rendered = " | ".join(t for t, _ in P.render("goal", D.context(viewer), 200, 20))
    assert "committed by hub #10" in rendered and "submitted to thread th_abc (gen 2)" in rendered
    assert "stored by receiver: not reported" in rendered and "started: not reported" in rendered
    for y, x, text, _ in D.frame(viewer, *size):
        assert not _clean(text), (y, x, text)


# --- on a real hub: the operation feed, as `collab goal show` would read it ---------------

def test_from_feed_reads_each_fact_from_the_hubs_own_feed_and_a_bystander_sees_less(client, team_feed):
    """The facts as the hub's scoped operation feed gives them – event and outcome – for the
    goal's issuer and holder (its handler commits it, since 7dae1baf), and for a bystander
    who is not shown the holder's acknowledgements: «not reported» for those, never a guess."""
    from test_a_goal_comes_only_from_a_ready_request import _goal, _headers, _ok, _op, _ready_intake, _send
    ann, hal, dave = team_feed["ann"], team_feed["hal"], team_feed["dave"]
    ref = _ready_intake(client, team_feed)
    target = {"participant": hal["id"]}
    committed = _ok(_send(client, hal, {**_goal(ref), "target": target}))   # its handler commits it
    goal = committed["goal_id"]
    for stage in ("stored", "submitted"):
        _ok(_send(client, hal, _op("goal.ack", {"goal_id": goal, "revision": 1, "stage": stage})))
    _ok(_send(client, hal, _op("goal.progress", {"goal_id": goal, "revision": 1, "stage": "started"})))

    class Feed:
        def __init__(self, who):
            self.who = who

        def ops_feed(self, after=0, *, limit=100):
            return client.get(f"/ext/collab/v1/ops/feed?after={after}&limit={limit}",
                              headers=_headers(self.who["token"])).json()
    issuer = E.lines(E.from_feed(Feed(hal), goal, 1))
    assert issuer[0].startswith("committed by hub #")
    assert issuer[1].startswith("stored by receiver") and "not reported" not in issuer[1]
    assert issuer[2].startswith("submitted to thread") and "not reported" not in issuer[2]
    assert issuer[3].startswith("started by hal")
    assert issuer[4:] == ["reported: not yet", "result: not yet"]
    bystander = E.lines(E.from_feed(Feed(dave), goal, 1))
    assert bystander[1] == "stored by receiver: not reported"
    assert bystander[2] == "submitted to thread: not reported"
    team_feed["seen"] = (issuer, bystander)


@pytest.fixture()
def team_feed(client, session):
    from test_a_goal_comes_only_from_a_ready_request import _join
    session["store"].set_policy("shared", set_by="test")
    for limiter in client.app.state.operation_budgets.values():
        limiter.allow = lambda key: True
    return {n: _join(client, session, n) for n in ("ann", "hal", "dave")} | {"store": session["store"],
                                                                             "session": session}
