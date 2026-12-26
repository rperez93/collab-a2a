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


# --- the adversarial pass (A5, A6): a hostile or slow hub ----------------------------------

def test_hub_text_in_the_evidence_lines_is_cleaned():
    """A5: a hostile hub's seq, thread and acker name reached the lines as given."""
    commit = op("9\x1b[31m", "goal.set", {}, outcome={"result": "committed", "goal_id": G, "revision": 1},
                target={"participant": "p", "thread": "th\x1b[2J\u202e", "generation": 1})
    started = op(12, "goal.progress", {"goal_id": G, "revision": 1, "stage": "started"},
                 outcome={"result": "noted"}, sender="evil\x1b]0;x\x07")
    text = drawn([commit, ack(11, "submitted"), started])
    for line in text:
        assert not any(ord(c) < 32 or c == "\u202e" for c in line), repr(line)
    assert text[0].startswith("committed by hub #?")


def test_a_slow_feed_is_cut_at_one_deadline_and_said_incomplete(monkeypatch):
    """A6: 20 pages under the client's 15 s each held `collab goal show` for 300 s."""
    import time as clock
    monkeypatch.setattr(E, "FEED_SECONDS", 0.5)

    class Slow:
        pages = 0

        def ops_feed(self, after=0, *, limit=100):
            Slow.pages += 1
            clock.sleep(0.2)
            return {"operations": [], "cursor": after + 1, "committed_seq": 10 ** 9}
    began = clock.monotonic()
    found = E.from_feed(Slow(), G, 1)
    assert clock.monotonic() - began < 1.5 and Slow.pages < 6
    assert E.lines(found)[-1] == "evidence incomplete: the hub's feed did not finish in time"


def test_a_feed_page_of_the_wrong_shape_ends_the_read():
    class Odd:
        def ops_feed(self, after=0, *, limit=100):
            return {"operations": [], "cursor": 5, "committed_seq": "lots"}
    E.from_feed(Odd(), G, 1)


def test_a_former_holders_late_word_is_not_the_goals_progress():
    """The dashboard said «blocked» of a goal whose holder was at work on it: somebody who had let it go said so."""
    from collab import goal_evidence

    def event(seq, stage, result, by):
        return {"kind": "op", "seq": seq, "from": by, "ts": 1.0, "body": {
            "op": {"kind": "goal.progress", "body": {"goal_id": "g_1", "revision": 2, "stage": stage}},
            "outcome": {"goal_id": "g_1", "revision": 2, "result": result}}}
    found = goal_evidence.facts([event(5, "working", "noted", "hal"), event(6, "blocked", "late_evidence", "bob")], "g_1")
    assert (found["progress"]["stage"], found["progress"]["by"]) == ("working", "hal")
