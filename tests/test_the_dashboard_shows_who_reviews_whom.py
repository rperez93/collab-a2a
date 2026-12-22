"""D4.8: who reviews whom, who is left out, the open issues, and the disputes one may see.

The hub serves only the disputes as a list. Assignments and issues are worked
out from the events in this machine's inbox (`client/review_state.py`), so the
first cases drive the REAL hub, replay what it published into a real inbox and
compare the result with the hub's own tables. The faults looked for: an issue
that stays open after it ended; a self-review drawn as a review; a participant
said to be reviewed by nobody because this machine simply had not heard; a
dispute, or its words, shown to somebody it is not for.
"""
from __future__ import annotations

import json
import resource
import time

import pytest

from collab.client import dashboard as D
from collab.client import light_http
from collab.client import panels as P
from collab.client import tui as T
from collab.client.inbox import Inbox
from collab.client.review_state import ReviewState
from collab.protocol import KIND_CHAT, KIND_OP, Envelope
from test_a_thread_debate_becomes_a_dispute_somebody_decides import world  # noqa: F401 – fixture
from test_every_participant_has_one_reviewer import _h, _op, team  # noqa: F401 – fixture
from test_the_dashboard_answers_the_five_questions import HERE, FakeModel, _settle


def _heard(team, inbox, who="ann") -> ReviewState:
    after, state = inbox.last_seq(), ReviewState()
    page = team.client.get(f"/ext/collab/v1/replay?after={after}&limit=500",
                           headers=_h(team.people[who]["token"])).json()
    for event in page["events"]:
        inbox.record(Envelope.from_dict(event))
    state.read(inbox)
    return state


def _hubs(team):
    """The hub's own word on both: {participant: (reviewer, coverage)}, {(family, subject, condition): asked}."""
    with team.store._lock:
        db = team.store._db
        return ({r[0]: (r[1], r[2]) for r in db.execute("SELECT subject, reviewer_id, coverage FROM review_assignments")},
                {(r[0], r[1], r[2]): bool(r[3]) for r in db.execute(
                    "SELECT family, subject, condition, asked FROM issues WHERE state='open'")})


def _same(team, inbox) -> ReviewState:
    state = _heard(team, inbox)
    assigned, issues = _hubs(team)
    assert {s: (r["reviewer"], r["coverage"]) for s, r in state.assigned.items()} == assigned
    assert {k: r["asked"] for k, r in state.issues.items()} == issues
    return state


def _finding(team, who, subject, condition="no_progress", evidence=1, kind="review.finding", **extra):
    return team.send(who, _op(kind, {"subject": subject, "condition": condition, "evidence_revision": evidence, **extra}))


def test_what_this_machine_heard_is_what_the_hub_holds_step_by_step(team, tmp_path):  # noqa: F811
    inbox = Inbox(tmp_path / "me")
    bob, far = team.id("bob"), team.id("far")
    try:
        for named, subject in ((team.first, bob), ("far", far)):
            assert team.assign(named, subject=subject).status_code == 200
        state = _same(team, inbox)
        assert state.assigned[far]["coverage"] == "self-review"
        assert team.assign(team.first).json()["operation"]["result"] == "already_assigned"
        assert _finding(team, "far", bob).status_code == 200
        assert _finding(team, team.second, bob).json()["operation"]["result"] == "coalesced"
        assert _finding(team, "far", bob, "vanished", kind="recovery.attempt").status_code == 200
        assert len(_same(team, inbox).issues) == 2
        assert team.ask(team.first).status_code == 200                      # asked, and taken over
        assert _same(team, inbox).issues[("finding", bob, "no_progress")]["asked"] is True
        # Another's finding while its reviewer holds it is the same observation; the reviewer's
        # own, on new evidence, opens it again and it has not been asked about yet.
        assert _finding(team, "far", bob, evidence=3).json()["operation"]["result"] == "coalesced"
        assert _same(team, inbox).issues[("finding", bob, "no_progress")]["asked"] is True
        assert _finding(team, team.first, bob, evidence=3).json()["operation"]["result"] == "recorded"
        assert _same(team, inbox).issues[("finding", bob, "no_progress")]["asked"] is False
        assert _finding(team, team.first, bob, evidence=3, kind="review.resolve").status_code == 200
        assert _finding(team, team.first, bob, "vanished", kind="review.resolve", issue="recovery").status_code == 200
        assert _same(team, inbox).issues == {}
        # A goal that is cancelled ends every issue about it, with no event for the issues.
        assert team.send("bob", _op("goal.set", {"goal_id": "g_1", "objective": "x"},
                                    target={"participant": bob})).status_code == 200
        goal = team.client.get("/ext/collab/v1/goals/g_1", headers=_h(team.people["far"]["token"])).json()["goal"]
        assert _finding(team, "far", "g_1", evidence=goal["evidence_seq"]).status_code == 200
        assert _same(team, inbox).view()["open"] == 1
        done = team.send("bob", _op("goal.cancel", {"goal_id": "g_1", "reason": "over"}, expected_revision=1))
        assert done.status_code == 200, done.text
        assert _same(team, inbox).view()["open"] == 0
    finally:
        inbox.close()


def _viewer(tmp_path, people=None):
    model = FakeModel(tmp_path / "me")
    if people is not None:
        model.snapshot["participants"] = people
    viewer = T.Tui(model, view="dashboard")
    viewer.dash.local_machine = HERE
    viewer.dash.station_at = viewer.dash.intakes_at = viewer.dash.goals_at = time.monotonic() + 3600
    return viewer


def _panel(viewer, name, width=300, height=30) -> list[str]:
    return [text for text, _ in P.render(name, D.context(viewer), width, height)]


def _assigned(**rows):
    return {"assigned": {s: {"reviewer": r, "coverage": c} for s, (r, c) in rows.items()}}


def test_the_team_panel_says_who_reviews_each_and_who_nobody_was_heard_to(tmp_path):
    viewer = _viewer(tmp_path)
    viewer.dash.reviews = _assigned(p_codex=("p_me", "local"), p_me=("p_me", "self-review"),
                                    p_dana=("p_friday", "cross-machine"))
    lines = _panel(viewer, "team")
    assert lines[0] == "no reviewer known: friday"
    text = "\n".join(lines)
    assert "reviewed by claude-1" in text and "reviewed by friday (from another machine)" in text
    assert "watches itself, nobody else does" in text and "reviewed by claude-1 (you)" not in text
    assert "    reviewed by claude-1" in lines, "at its usual width the end of the figures is cut off"
    for height in (3, 5, 9, 11):
        small = _panel(viewer, "team", height=height)
        assert len(small) <= height and small[0] == lines[0], small
    narrow = _panel(viewer, "team", width=24, height=16)        # the panel at 80x24
    assert "    reviewed by claude-1" in narrow and narrow[0] == "no reviewer known: frid…", narrow


def test_an_assignment_whose_reviewer_is_away_or_gone_is_not_drawn_as_cover(tmp_path):
    viewer = _viewer(tmp_path)
    viewer.dash.reviews = _assigned(p_codex=("p_dana", "local"), p_me=("p_removed", "local"))
    text = "\n".join(_panel(viewer, "team"))
    assert "reviewed by dana (OFFLINE)" in text                     # dana is not connected
    assert "no reviewer known: claude-1, friday" in text and "p_removed" not in text


def test_a_session_that_does_not_review_is_not_drawn_as_one_full_of_gaps(tmp_path):
    viewer = _viewer(tmp_path)
    for panel in ("team", "health", "needs_you"):
        said = "\n".join(_panel(viewer, panel))
        assert "review" not in said and "open issues" not in said and "dispute" not in said, said


def test_the_panel_says_when_there_is_nothing_because_nobody_reviews_yet(team, tmp_path):  # noqa: F811
    """No reviewer and no issue drawn reads as «all is well» where nobody has looked. Said once
    the record was read, and not again after the first review, open or ended."""
    viewer = _viewer(tmp_path)
    said = "reviews: none yet, no daemon sent one"

    def poll():
        viewer.dash.goals_at = float("-inf")
        D.poll_goals(viewer)
        _settle(viewer)
        viewer.dash.goals_at = time.monotonic() + 3600
        return _panel(viewer, "health", width=38)
    assert said not in poll() and viewer.dash.reviews == {}, "a hub too old to take reviews"
    viewer.model.snapshot["paused"] = None
    assert said not in _panel(viewer, "health"), "not read since"
    assert said in poll()
    bob = team.id("bob")
    assert _finding(team, "far", bob).status_code == 200
    assert _finding(team, "far", bob, kind="review.resolve").status_code == 200
    _heard(team, viewer.model.inbox)
    assert said not in poll() and viewer.dash.reviews.get("open") is None


def test_health_names_the_newest_issues_and_counts_the_rest(tmp_path):
    viewer = _viewer(tmp_path)
    viewer.dash.reviews = {"issues": [
        {"family": "finding", "subject": "p_codex", "condition": "no_progress", "asked": True, "handler": "p_me"},
        {"family": "recovery", "subject": "g_1\x1b[2J", "condition": "vanished", "asked": False, "handler": "p_me"}],
        "open": 5}
    lines = _panel(viewer, "health")
    at = lines.index("open issues: 5, the newest:")
    assert lines[at + 1] == "  codex-1 no_progress (asked)", lines
    assert lines[at + 2].startswith("  g_1") and lines[at + 2].endswith("vanished (unreachable)"), lines
    assert "\x1b" not in "".join(lines)


def test_the_poll_draws_a_real_record_and_the_same_answer_repaints_nothing(team, tmp_path):  # noqa: F811
    viewer = _viewer(tmp_path)
    assert team.assign(team.first).status_code == 200 and _finding(team, "far", team.id("bob")).status_code == 200
    _heard(team, viewer.model.inbox)

    def poll():
        viewer.dash.goals_at = float("-inf")
        D.poll_goals(viewer)
        _settle(viewer)
        viewer.dash.goals_at = time.monotonic() + 3600
        return viewer.dash.reviews
    first = poll()
    assert first["open"] == 1 and team.id("bob") in first["assigned"], first
    assert poll() is first


# --- disputes: the hub's list, for whom it serves it ------------------------------------------

def test_a_dispute_is_asked_of_the_one_who_decides_and_its_words_are_not_kept(world, tmp_path, monkeypatch):  # noqa: F811
    """The hub answers each reader with what that reader may see: the parties, the one to decide,
    and nobody else. What the poll keeps has no word of the question, the options or the goal."""
    opened = world.open("ann")
    assert opened.status_code == 200, opened.text
    dispute = opened.json()["operation"]["dispute"]
    judge = world.judge(dispute)
    other = "dan" if judge == "cal" else "cal"
    seen = {}
    for who in ("ann", judge, other):
        viewer = _viewer(tmp_path / who, [{"id": world.id(n), "name": n, "connected": True} for n in world.people])
        monkeypatch.setattr(light_http, "get_json", lambda profile, path, _who=who, **kw: world.client.get(
            path, headers=_h(world.people[_who]["token"])).json())
        viewer.dash.intakes_at = float("-inf")
        D.poll_intakes(viewer)
        _settle(viewer)
        viewer.dash.intakes_at = time.monotonic() + 3600
        seen[who] = ("\n".join(_panel(viewer, "needs_you")), "\n".join(_panel(viewer, "health")))
        assert "refunds" not in json.dumps(viewer.dash.disputes) + "".join(seen[who]), who
    needs, health = seen[judge]
    assert f"dispute {dispute} about a chat thread, between " in needs and "is yours to decide" in needs, needs
    assert "ann" in needs and "bob" in needs and "1 yours to decide" in health
    needs, health = seen["ann"]
    assert "dispute" not in needs and "disputes: 1 you may see" in health and "yours" not in health
    assert "dispute" not in seen[other][0] + seen[other][1], "neither a party nor the one to decide"


@pytest.mark.parametrize("status, kept", [(404, False), (503, True), (0, True)])
def test_a_hub_without_disputes_draws_none_and_one_that_fails_keeps_the_last(tmp_path, monkeypatch, status, kept):
    viewer = _viewer(tmp_path)
    viewer.dash.disputes = {"rows": [{"id": "dp_1", "yours": True, "parties": []}], "open": 1}

    def answer(profile, path, **kw):
        if path.endswith("/disputes"):
            raise light_http.LightError("no", status)
        return {"intakes": []}
    monkeypatch.setattr(light_http, "get_json", answer)
    viewer.dash.intakes_at = float("-inf")
    D.poll_intakes(viewer)
    _settle(viewer)
    assert bool(viewer.dash.disputes) is kept


# --- what a record costs ----------------------------------------------------------------------

def test_a_long_record_is_read_once_and_then_only_what_is_new(tmp_path):
    """20,000 operations among 40,000 events, on the poll's thread. Measured (WSL2, 2026-12-21): 0.16-0.17 s of CPU for the first
    read, 1.4-1.8 ms for each one after. What is kept is bounded as the hub's own tables are."""
    inbox = Inbox(tmp_path / "me")
    try:
        with inbox._lock:
            rows = []
            for n in range(1, 40_001):
                env = Envelope(seq=n, ts="2026-12-21T10:00:00+00:00", kind=KIND_OP if n % 2 else KIND_CHAT,
                               sender="a", sender_id="p_a", room="general", text="x", body={
                                   "op": {"kind": "review.finding", "body": {"subject": f"g_{n}", "condition": "c",
                                                                             "evidence_revision": n}},
                                   "outcome": {"result": "recorded", "handler": "p_a"}} if n % 2 else {})
                rows.append((n, env.kind, json.dumps(env.to_dict()), env.ts))
            columns = [r[1] for r in inbox._db.execute("PRAGMA table_info(inbox)")]
            known = {"seq": 0, "kind": 1, "payload": 2, "ts": 3}
            inbox._db.executemany(f"INSERT INTO inbox ({','.join(columns)}) VALUES ({','.join('?' * len(columns))})",
                                  [tuple(r[known[c]] if c in known else "" for c in columns) for r in rows])
            inbox._db.commit()
        state = ReviewState()

        def cpu():
            usage = resource.getrusage(resource.RUSAGE_THREAD)
            return usage.ru_utime + usage.ru_stime
        before = cpu()
        state.read(inbox)
        first = cpu() - before
        before = cpu()
        for _ in range(100):
            state.read(inbox)
            state.view()
        later = (cpu() - before) / 100
        print(f"\nfirst read {first:.3f} s, each later one {later * 1e3:.3f} ms")
        assert state.seq == 39_999 and len(state.issues) == 10_000 and state.view()["open"] == 10_000
        assert first < 5 and later < 0.02, (first, later)
    finally:
        inbox.close()
