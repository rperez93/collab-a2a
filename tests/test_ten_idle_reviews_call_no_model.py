"""R3.1: ten review passes over a session where nothing needs judgment call no model and cost almost nothing.

`client/review_loop.one_pass` is the pass; `Schedule` is its clock. The plan's
bar: «ten passes, zero calls, pass under 20 ms CPU», on a simulated clock. The
stronger form of «zero calls» is held too: the module has no path to a
reasoner at all.
"""
from __future__ import annotations

import ast
import time
from pathlib import Path

import pytest

from collab import review_rule
from collab.client import checkpoints, review_loop
from collab.client.review_loop import Schedule, View, one_pass
from collab.review_rule import Member

TEAM = (Member("me", "m1", True), Member("ann", "m1", True), Member("bob", "m1", False),
        Member("cal", "m2", False), Member("dee", "m2", True))


def _goal(goal_id, holder, *, now, quiet_for=0.0, seq=40, **extra):
    return {"id": goal_id, "state": "active", "holder": holder, "revision": 1,
            "revision_at": now - quiet_for - 5, "evidence_at": now - quiet_for,
            "evidence_seq": seq, "updated_at": now, "promises": [], **extra}


def _watched_by_me() -> list[str]:
    return sorted(a.subject for a in review_rule.reviewed_by("me", TEAM))


def test_ten_idle_passes_call_no_model_and_fit_the_plans_budget():
    """An eight-participant session with a goal each, all moving, and a quiet
    thread. Ten passes a minute apart on a simulated clock. Measured
    2026-12-21 with a full test run on the machine: 0.09–0.21 ms of CPU a
    pass. The plan's target is 20 ms; a pass that reads files would be the
    daemon's to keep inside it, this is the arithmetic's share."""
    team = tuple(Member(f"p{n}", f"m{n % 2}", n % 2 == 0) for n in range(8))
    calls = []

    class Reasoner:                        # what a model call would go through
        def turn(self, *a, **k):
            calls.append(a)

    reasoner = Reasoner()                  # exists, is never handed to the pass
    clock, spent, raised = 10_000.0, [], 0
    schedule = Schedule(60, clock)
    for _ in range(10):
        clock += 60
        assert schedule.due(clock)
        schedule.ran(clock)
        view = View(me="p0", members=team,
                    goals=[_goal(f"g_{n}", f"p{n}", now=clock, quiet_for=30) for n in range(8)],
                    reachable={m.id: True for m in team},
                    threads={"standup": [{"fromId": "p1", "seq": 5, "ts": clock - 30,
                                          "text": "pushed 3fa9c1d, tests pass"}]})
        began = time.process_time()
        result = one_pass(view, now=clock)
        spent.append(time.process_time() - began)
        raised += len(result.findings)
        assert result.watched >= 1 and not result.incomplete
    assert raised == 0 and calls == [] and reasoner is not None
    assert max(spent) < 0.020, f"slowest pass {max(spent) * 1000:.2f} ms"


def test_the_pass_has_no_path_to_a_model_at_all():
    """A counter at zero shows that ten passes did not call one. This shows
    that no pass can: the module imports nothing that starts a process, opens
    a socket or speaks to a reasoner, and neither do the three it is built on."""
    forbidden = {"reasoner", "subprocess", "socket", "httpx", "urllib", "asyncio", "worker_runtime",
                 "hub_client", "light_http", "requests", "os"}
    package = Path(review_loop.__file__).parent
    for path in (package / "review_loop.py", package / "checkpoints.py", package / "debate.py",
                 package.parent / "review_rule.py", package.parent / "rendezvous.py"):
        imported = set()
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                imported |= {(node.module or "").split(".")[-1]} | {alias.name for alias in node.names}
        assert not imported & forbidden, (path.name, sorted(imported & forbidden))


def test_a_stalled_goal_of_somebody_i_review_is_one_finding_keyed_by_its_own_evidence():
    mine = _watched_by_me()
    assert mine, "the rule gives this reviewer nobody: the case tests nothing"
    holder, now = mine[0], 50_000.0
    stalled = _goal("g_1", holder, now=now, quiet_for=3600, seq=77)
    result = one_pass(View(me="me", members=TEAM, goals=[stalled], reachable={holder: True}), now=now)
    assert result.findings == (review_loop.Finding(
        "review.finding", "g_1", "goal", "no_evidence", 77,
        review_rule.assignments(TEAM)[holder].kind),)
    # THE SAME finding at every later pass while nothing moves: same subject,
    # same condition, same revision – which is what lets the hub ask once.
    later = one_pass(View(me="me", members=TEAM,
                          goals=[_goal("g_1", holder, now=now + 600, quiet_for=4200, seq=77)],
                          reachable={holder: True}), now=now + 600)
    assert later.findings == result.findings


def test_somebody_elses_subjects_are_left_to_their_reviewer():
    """Every participant has exactly one reviewer, so a stalled goal is raised
    by exactly one daemon – whoever reads the same roster agrees on which."""
    now = 50_000.0
    goals = [_goal(f"g_{m.id}", m.id, now=now, quiet_for=3600) for m in TEAM]
    raised = []
    for member in TEAM:
        result = one_pass(View(me=member.id, members=TEAM, goals=goals,
                               reachable={m.id: True for m in TEAM}), now=now)
        raised += [f.subject for f in result.findings]
    assert sorted(raised) == sorted(f"g_{m.id}" for m in TEAM)


def test_a_holder_that_cannot_be_reached_is_a_recovery_attempt_and_a_promise_moves_the_next_look():
    holder, now = _watched_by_me()[0], 50_000.0
    gone = _goal("g_1", holder, now=now, quiet_for=3600)
    result = one_pass(View(me="me", members=TEAM, goals=[gone], reachable={holder: False}), now=now)
    assert [(f.kind, f.condition) for f in result.findings] == [("recovery.attempt", "holder_unreachable")]
    promised = _goal("g_2", holder, now=now, quiet_for=3600, promises=[
        {"evidence_kind": "test", "due_at": now + 20, "kept": False, "overdue": False}])
    result = one_pass(View(me="me", members=TEAM, goals=[promised], reachable={holder: True}), now=now)
    assert result.findings == () and result.next_look == now + 20      # sooner than the interval


def test_a_goal_whose_own_revision_cannot_be_read_raises_nothing_and_is_counted():
    """Keyed by the reader's place in the feed it would be «new evidence» at
    every pass, and the same question would be asked once a minute. So no
    finding is sent, and the gap is a number somebody can see."""
    holder, now = _watched_by_me()[0], 50_000.0
    for bad in (None, 0, -3, True, "77", 7.5):
        goal = _goal("g_1", holder, now=now, quiet_for=3600)
        goal["evidence_seq"] = bad
        result = one_pass(View(me="me", members=TEAM, goals=[goal], reachable={holder: True}), now=now)
        assert (result.findings, result.unkeyed) == ((), 1), bad
    goal = _goal("not an id!", holder, now=now, quiet_for=3600)
    assert one_pass(View(me="me", members=TEAM, goals=[goal], reachable={holder: True}),
                    now=now).unkeyed == 1


def test_a_view_with_a_known_gap_raises_nothing_and_says_so():
    holder, now = _watched_by_me()[0], 50_000.0
    stalled = _goal("g_1", holder, now=now, quiet_for=3600)
    result = one_pass(View(me="me", members=TEAM, goals=[stalled], reachable={holder: True},
                           complete=False), now=now)
    assert result.findings == () and result.incomplete and result.watched >= 1


def test_a_stalled_thread_is_raised_by_one_reviewer_outside_the_argument():
    now = 50_000.0
    argument = [{"fromId": "ann" if n % 2 == 0 else "bob", "seq": 100 + n, "ts": now - 600 + n,
                 "text": f"my point number {n} stands exactly as I stated it before"}
                for n in range(8)]
    by = {}
    for member in TEAM:
        result = one_pass(View(me=member.id, members=TEAM, threads={"refunds": argument}), now=now)
        for finding in result.findings:
            by[member.id] = finding
    assert len(by) == 1, by
    (who, finding), = by.items()
    assert who not in ("ann", "bob") and who in {m.id for m in TEAM if m.reviews}
    assert (finding.subject, finding.subject_kind, finding.condition, finding.coverage) == (
        "refunds", "thread", "debate_exchanges", "thread")
    assert finding.evidence_revision == 100          # no pointer was ever brought: the thread's start
    assert review_loop.thread_subject("where do refunds live?").startswith("t_")
    assert review_loop.thread_subject("where do refunds live?") == review_loop.thread_subject(
        "where do refunds live?")


def test_participants_nobody_reviews_are_shown_and_a_flood_of_findings_is_bounded():
    team = (Member("me", "m1", False), Member("ann", "m1", False))
    assert one_pass(View(me="me", members=team), now=1.0).uncovered == ("ann", "me")
    solo = (Member("me", "m1", True),)
    now = 50_000.0
    many = [_goal(f"g_{n:04d}", "me", now=now, quiet_for=3600) for n in range(500)]
    result = one_pass(View(me="me", members=solo, goals=many, reachable={"me": True}), now=now)
    assert len(result.findings) == review_loop.MAX_FINDINGS and result.dropped == 500 - 64
    assert {f.coverage for f in result.findings} == {review_rule.SELF_REVIEW}
    assert [f.subject for f in result.findings] == sorted(f.subject for f in result.findings)


def test_an_hour_asleep_is_one_pass_and_a_late_pass_says_how_late():
    """«After sleep or reconnect the loop runs one pass over the accumulated
    change, never one per missed interval.»"""
    schedule = Schedule(60, now=0.0)
    assert not schedule.due(59.9) and schedule.due(60.0)
    assert schedule.ran(60.0) == 0.0
    passes = 0
    woke = 60.0 + 3600.0
    while schedule.due(woke):
        assert schedule.ran(woke) == pytest.approx(3540.0)     # how late the ONE pass was
        passes += 1
    assert passes == 1 and not schedule.due(woke + 59) and schedule.due(woke + 60)


def test_the_interval_is_applied_live_and_zero_is_off():
    schedule = Schedule(300, now=0.0)
    assert schedule.publishes == "periodic"
    schedule.set_interval(15, now=10.0)
    assert not schedule.due(24.9) and schedule.due(25.0)
    schedule.set_interval(0, now=25.0)
    assert not schedule.due(10**9) and schedule.publishes == "off"
    assert schedule.ran(30.0) == 0.0 and not schedule.due(10**9)
    schedule.set_interval(60, now=100.0)
    assert not schedule.due(159.0) and schedule.due(160.0)
    schedule.not_before(120.0)                 # a promise falls due sooner
    assert schedule.due(120.0)
    schedule.ran(120.0)
    schedule.not_before(10**9)                 # never pushed back past the interval
    assert schedule.due(180.0)


@pytest.mark.parametrize("value, want", [
    (60, 60.0), (0, 0.0), (-5, 0.0), (1, 15.0), (14.9, 15.0), (901, 900.0), (10**9, 900.0),
    ("60", 60.0), (None, 60.0), (True, 60.0), (float("nan"), 60.0),
])
def test_a_setting_that_cannot_be_read_does_not_turn_the_review_off(value, want):
    """Zero disables; nothing else does. A typo in a setting that silently
    stopped every review would be found by nobody."""
    assert review_loop.interval(value) == want
    assert checkpoints.STALL_AFTER == 900.0


def test_a_released_goal_is_nobodys_and_one_reviewer_says_so_not_its_former_holders():
    """Review R7C-7. The hub goes on naming the participant who released a goal
    as its `holder`. Read by that field, the one who let it go was chased for a
    stall and nobody was told the goal had no owner. It is raised once, as
    what it is, by one reviewer chosen by the goal's id – whoever watches the
    former holder is watching a participant, not this goal."""
    now = 50_000.0
    released = _goal("g_1", "bob", now=now, quiet_for=3600, seq=91,
                     assignment={"generation": 1, "assignee": "bob", "state": "released"})
    orphan = _goal("g_2", None, now=now, quiet_for=3600, seq=92)
    raised = {}
    for member in TEAM:
        result = one_pass(View(me=member.id, members=TEAM, goals=[released, orphan],
                               reachable={m.id: True for m in TEAM}), now=now)
        for finding in result.findings:
            raised.setdefault(finding.subject, []).append((member.id, finding))
    assert sorted(raised) == ["g_1", "g_2"]
    (who, finding), = raised["g_1"]
    assert (finding.condition, finding.coverage, finding.evidence_revision) == ("goal_unheld", "unheld", 91)
    assert who in {m.id for m in TEAM if m.reviews}
    (_, missing), = raised["g_2"]
    assert (missing.condition, missing.coverage) == ("record_incomplete", "unheld")


@pytest.mark.parametrize("goals", [None, [None, "text", 7], [{"id": "g", "holder": "ann",
    "state": "active", "promises": 7, "evidence_at": 10**400, "revision_at": True,
    "evidence_seq": 5}], [{"id": "g", "holder": "ann", "state": "active", "updated_at": 1.0,
    "promises": [{"due_at": 10**400, "overdue": True}, {"due_at": 10**400}], "evidence_seq": 5}]])
def test_a_record_no_hub_should_send_does_not_end_the_pass(goals):
    """Review R7C-9: `promises: 7`, a time of 10**400, `goals` null. Only a wrong
    hub sends these – and one bad goal must not end the pass for all the rest."""
    good = _goal("g_good", "ann", now=50_000.0, quiet_for=3600, seq=9)
    team = (Member("me", "m1", True), Member("ann", "m1", False))
    view = View(me="me", members=team, goals=(list(goals) + [good]) if goals else goals,
                reachable={"ann": True}, threads={"t": [{"fromId": "ann", "seq": 1, "ts": 10**400,
                                                           "text": "anyone?"}]})
    result = one_pass(view, now=50_000.0)
    if goals:
        assert "g_good" in {f.subject for f in result.findings}


def test_an_id_that_is_not_an_id_and_lists_that_are_not_lists_end_no_pass():
    """Review R8C-9: a goal nobody holds whose id is a lone surrogate (valid
    JSON) raised when it was hashed; `goals` or a thread's messages that are
    not lists raised when iterated. Counted, skipped, and the rest goes on."""
    now = 50_000.0
    team = (Member("me", "m1", True), Member("ann", "m1", False))
    good = _goal("g_good", "ann", now=now, quiet_for=3600, seq=9)
    orphan = _goal("\ud800", None, now=now, quiet_for=3600, seq=4)
    result = one_pass(View(me="me", members=team, goals=[orphan, good], reachable={"ann": True},
                           threads={"t": "not a list", 7: [], "\ud800": [
                               {"fromId": "a" if n % 2 else "b", "seq": n + 1, "ts": now - 60,
                                "text": f"my position number {n} stands exactly as stated"}
                               for n in range(8)]}), now=now)
    assert [f.subject for f in result.findings if f.coverage != "thread"] == ["g_good"]
    assert result.unkeyed == 1
    assert one_pass(View(me="me", members=team, goals="nope", threads=None), now=now).findings == ()


def test_the_setting_refuses_a_number_too_large_to_be_one():
    from collab import runtime_settings
    with pytest.raises(ValueError):
        runtime_settings._review_interval(10 ** 400)
