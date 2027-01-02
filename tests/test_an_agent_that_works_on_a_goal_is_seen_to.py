"""TEAM, TASKS and the goal's line say what is known of the work on a goal, and nothing that is not.

In the first pictures of a real run two agents worked on a goal: TEAM said «activity unknown» of one and «idle · waiting to
be woken» of the other, TASKS was empty, and the goal's line was the same after it had been verified. The other faults
held here are those of saying too much: an old word drawn over an agent's own newer one, a report told to somebody the
hub had not told it to, and a panel that costs more than what it says is worth.
"""
from __future__ import annotations

import datetime as dt
import time

import pytest

from collab.client import dashboard as D
from collab.client import panels as P
from collab.client import tui as T
from collab.client.panels import team, work
from collab.columns import width as columns
from collab.protocol import KIND_OP, Envelope
from test_the_dashboard_answers_the_five_questions import EVENTS, HERE, SNAPSHOT, FakeModel, _isolated, _paint  # noqa: F401 – fixture

NOW = 1_800_000_000.0
OBJECTIVE = "The invoice total is the sum of its lines, rounded once"


def op(kind, *, by="p_cod", at=NOW - 60, target=None, to="", outcome=None, **body):
    stamp = dt.datetime.fromtimestamp(at, dt.timezone.utc).isoformat()
    return Envelope(seq=int(at) % 10**6, ts=stamp, kind=KIND_OP, sender=by, sender_id=by, to=to or None, to_id=to,
                    body={"op": {"kind": kind, "op_id": "op_12345678", "body": body, **({"target": {"participant": target}} if target else {})},
                          "outcome": outcome or {}})


def given(at=NOW - 300, goal="g_1", to="p_cod"):
    return op("goal.set", by="p_cla", at=at, target=to, objective=OBJECTIVE, outcome={"goal_id": goal, "revision": 1, "result": "committed"})


def progress(stage="working", at=NOW - 60, **more):
    return op("goal.progress", at=at, goal_id="g_1", revision=1, stage=stage, outcome={"goal_id": "g_1", "result": "noted"}, **more)


def ended(kind, result, at=NOW - 30, by="p_cod"):
    return op(kind, by=by, at=at, goal_id="g_1", outcome={"goal_id": "g_1", "result": result})


def context(events=(), activity=None, me="p_ann", goal=None, **more):
    people = [{"id": "p_ann", "name": "ann", "connected": True}, {"id": "p_cla", "name": "claude-1", "connected": True},
              {"id": "p_cod", "name": "codex-1", "connected": True, "activity": activity}]
    return P.Context(snapshot={"participants": people, "goal": goal, **more}, events=list(events), me_id=me, me_name=me[2:], now=NOW)


def doing(ctx, who="p_cod"):
    return team._state(next(p for p in ctx.snapshot["participants"] if p["id"] == who), ctx)


@pytest.mark.parametrize("events,dot,word,tone", [
    ([given()], "◐", "not begun", "text"),
    ([given(), progress("started")], "●", "started", "good"),
    ([given(), progress()], "●", "working", "good"),
    ([given(NOW - 9000), progress(at=NOW - 8000)], "◐", "working", "good"),         # hours ago: no present tense
    ([given(), progress("blocked", note="which month?")], "◐", "BLOCKED", "warn"),
    ([given(), progress("stopped")], "◐", "STOPPED", "warn"),
    ([given(), progress(), ended("goal.complete", "reported")], "◐", "reported, waits for verification", "text"),
    ([given(), progress(), ended("goal.complete", "reported"), ended("goal.verify", "rejected", NOW - 9, "p_cla")], "◐", "sent back", "warn"),
    ([progress()], "●", "working", "good")])                                          # set before this viewer was here
def test_an_agent_at_a_goal_shows_its_last_word_of_it_and_when(events, dot, word, tone):
    from collab.activity import at_clock
    found = doing(context(events, {"state": "idle", "what": "waiting to be woken", "since": NOW, "stated_at": NOW}))
    said = (f"goal: “{OBJECTIVE}”" if events[0].body["op"]["kind"] == "goal.set" else "goal g_1") + f" · {word}, said "
    assert found == (dot, said + at_clock(work.goals(context(events))["g_1"].at), tone)


def test_what_an_agent_says_itself_comes_before_its_goal():
    """While it says it is working, always; and any word of its own that is newer than the goal's."""
    working = {"state": "working", "what": "the CSV export", "since": time.time(), "updated_at": time.time(), "stated_at": time.time()}
    assert "the CSV export" in doing(context([given(), progress()], working))[1]
    idle = {"state": "idle", "what": "waiting on your review", "since": NOW - 5, "stated_at": NOW - 5}
    assert "waiting on your review" in doing(context([given(), progress(at=NOW - 60)], idle))[1]
    assert "goal: " in doing(context([given(), progress(at=NOW - 2)], idle))[1]


@pytest.mark.parametrize("events", [
    [], [given(), ended("goal.cancel", "cancelled", by="p_cla")], [given(), ended("goal.verify", "verified", by="p_cla")],
    [given(), ended("goal.release", "released")],
    [op("goal.set", by="p_cla", target="p_cod", objective="x", outcome={"goal_id": "g_1", "result": "conflict"})],
    [op("goal.progress", goal_id="g_1", stage="working", outcome={"goal_id": "g_1", "result": "late_evidence"})],
    [op("goal.progress", goal_id=["g_1"], stage="working"), op("goal.progress", goal_id="g_1", stage={"a": 1})]])
def test_a_goal_that_is_over_or_was_never_its_own_is_not_said_of_it(events):
    assert doing(context(events)) == ("◐", "has not said what it is doing", "dim")


def test_the_hubs_word_that_a_goal_is_over_stands_where_the_event_did_not_arrive():
    goal = {"id": "g_1", "objective": OBJECTIVE, "state": "verified", "stage": "working"}
    assert doing(context([given(), progress()], goal=goal))[1] == "has not said what it is doing"


def test_a_goal_that_changed_hands_is_said_of_whoever_has_it():
    events = [given(), progress(), op("goal.revise", by="p_cla", at=NOW - 20, target="p_cla", goal_id="g_1",
                                      outcome={"goal_id": "g_1", "revision": 2, "result": "committed"})]
    ctx = context(events)
    assert "not begun" in doing(ctx, "p_cla")[1] and "has not said" in doing(ctx)[1]


def test_a_report_between_two_others_is_not_told_to_a_third():
    """An event addressed to one of two others is not this viewer's. Were one ever here, no panel may say so."""
    ctx = context([given(), progress("blocked", to="p_cla")], me="p_ann")
    assert "not begun" in doing(ctx)[1]
    assert "BLOCKED" in doing(context([given(), progress("blocked", to="p_cla")], me="p_cla"))[1]


def test_who_looks_is_not_told_that_they_have_said_nothing():
    lines = [text for text, _ in P.render("team", context(), 60, 20)]
    assert lines[0] == " ◐ ann (you)  place ?" and lines[1].startswith(" ◐ claude-1"), lines


@pytest.mark.parametrize("state,stage,said", [
    ("active", "", "not begun"), ("active", "working", "working"), ("active", "blocked", "BLOCKED"),
    ("reported", "working", "reported, waits for verification"), ("verified", "working", "VERIFIED"), (None, None, "not begun")])
def test_the_goals_line_and_an_empty_board_say_how_the_goal_stands(state, stage, said):
    goal = {"id": "g_1", "revision": 2, "objective": OBJECTIVE, "state": state, "stage": stage,
            "checks": [{"text": "tests pass", "passed": state == "verified"}]}
    from collab.client.panels import goal as panel
    assert panel.line(context([given()], goal=goal))[0] == "GOAL g_1 r2" + (f" · {said}" if said else "") + f"  “{OBJECTIVE}”"
    board = [text for text, _ in P.render("tasks", context([given()], goal=goal), 78, 10)]
    assert board[0].startswith("no tasks") and board[1] == " · ".join(filter(None, ("goal g_1", "codex-1", said)))
    assert board[2] == f"  [{'x' if state == 'verified' else ' '}] tests pass"
    assert [text for text, _ in P.render("tasks", context(), 78, 10)] == ["no open tasks"]


def test_a_long_line_goes_on_in_the_rows_that_are_free_and_is_cut_only_without_any():
    """At 120 columns TEAM cut «idle · waiting to b…» above seven empty rows."""
    ctx = context([given(), progress()])
    whole = P.render("team", ctx, 38, 20)
    assert OBJECTIVE in " ".join(" ".join(text.split()) for text, _ in whole) and not any("…" in text for text, _ in whole), whole
    for height in range(1, 21):
        rows = P.render("team", ctx, 38, height)
        assert len(rows) <= height and all(columns(text) <= 38 for text, _ in rows)
        assert all(name in " ".join(t for t, _ in rows) for name in ("ann", "claude-1", "codex-1")) or height < 3, (height, rows)


def test_what_a_frame_costs_with_goals_in_it(tmp_path):
    """Laid out again only when something moved, so this is no cost at rest: an unchanged frame took 0.054 ms before and
    after. Laid out, 120×40 with four participants and 200 goal events: 0.94 ms of processor before, 1.75 ms with all that the
    screen says now (medians of seven, three times each, 2026-12-27, a machine at rest). While the time of every event was
    read, and not only of those drawn, the goals alone took 3 ms. The bound is some ten times that, for a machine at work."""
    viewer = T.Tui(FakeModel(tmp_path / "me", events=[*EVENTS, *(e for n in range(100) for e in (
        given(NOW + n, f"g_{n}", "p_codex"), progress(at=NOW + n)))], snapshot=SNAPSHOT), view="dashboard")
    viewer.dash.local_machine = HERE
    viewer.dash.goals_at = viewer.dash.intakes_at = viewer.dash.station_at = time.monotonic() + 3600
    _paint(viewer, 120, 40, now=NOW)
    began = time.process_time()
    for _ in range(50):
        viewer.dash.frame_key = ()
        D.frame(viewer, 120, 40, now=NOW)
    each = (time.process_time() - began) / 50
    assert each < 0.03, f"{each * 1000:.1f} ms of processor for a frame"


# --- one source --------------------------------------------------------------------------

def _places(viewer, size=(120, 40)):
    """How the goal stands, as each place on one screen says it."""
    import re
    rows = _paint(viewer, *size, now=NOW).splitlines()
    screen = "\n".join(rows)
    words = "(not begun|working|BLOCKED|reported, waits for verification|sent back|VERIFIED|CANCELLED)"
    left, right = " ".join(" ".join(r[:40] for r in rows).split()), " ".join(" ".join(r[40:] for r in rows).split())
    return {"goal": (re.search(rf"GOAL g_1\S*(?: r\d+)? · {words}", screen) or [None, None])[1],
            "tasks": (re.search(rf"goal g_1 · codex-1 · {words}", right) or [None, None])[1],
            "team": (re.search(rf"goal: .*? · {words}", left) or [None, None])[1]}


def _screen(tmp_path, events, goal, seq):
    people = [{"id": "p_me", "name": "ann", "connected": True}, {"id": "p_cod", "name": "codex-1", "connected": True}]
    for n, env in enumerate(events):
        env.seq = n + 1
    viewer = T.Tui(FakeModel(tmp_path / "me", events=events, snapshot={"participants": people, "goal": goal, "seq": seq}), view="dashboard")
    viewer.dash.local_machine = HERE
    viewer.dash.goals_at = viewer.dash.intakes_at = viewer.dash.station_at = float("inf")
    return viewer


@pytest.mark.parametrize("events,word", [
    ([given()], "not begun"), ([given(), progress()], "working"), ([given(), progress("blocked")], "BLOCKED"),
    ([given(), progress(), ended("goal.complete", "reported")], "reported, waits for verification"),
    ([given(), progress(), ended("goal.complete", "reported"), ended("goal.verify", "rejected")], "sent back")])
@pytest.mark.parametrize("behind", [True, False])
def test_every_place_on_one_screen_says_the_same_of_a_goal(tmp_path, events, word, behind):
    """The daemon fetches the snapshot every few seconds and an event waits for none: «not begun» stood on the goal's line and
    under TASKS while TEAM said «working, said 07:50». With the snapshot behind by all that came after the goal was set, and
    with it up to date."""
    hub = {"id": "g_1", "revision": 1, "objective": OBJECTIVE, "state": "active", "stage": "", "checks": []}
    if not behind:
        goal = work.goals(context(events))["g_1"]
        hub.update(state=goal.state, stage=goal.stage)
    viewer = _screen(tmp_path, events, hub, 1 if behind else len(events))
    assert _places(viewer) == {"goal": word, "tasks": word, "team": word}


def test_a_snapshot_that_is_later_than_the_events_stands_everywhere(tmp_path):
    """Somebody else's word, which this viewer was not shown: blocked by the events here, working again by the hub."""
    hub = {"id": "g_1", "revision": 1, "objective": OBJECTIVE, "state": "active", "stage": "working", "checks": []}
    assert set(_places(_screen(tmp_path, [given(), progress("blocked")], hub, 9)).values()) == {"working"}
    assert "said" not in doing(context([given(), progress("blocked")], goal=hub, seq=10 ** 9))[1], "the time is of another word"


def test_a_goal_set_since_the_last_snapshot_is_the_one_the_screen_is_about(tmp_path):
    """And one cancelled since is not; a part of a goal takes the whole's place on no line."""
    old = {"id": "g_0", "revision": 1, "objective": "the one before", "state": "verified", "stage": "", "checks": []}
    viewer = _screen(tmp_path, [given(), progress()], old, 0)
    assert _places(viewer) == {"goal": "working", "tasks": "working", "team": "working"}
    hub = {"id": "g_1", "revision": 1, "objective": OBJECTIVE, "state": "active", "stage": "", "checks": []}
    assert "no goal yet" in _paint(_screen(tmp_path, [given(), ended("goal.cancel", "cancelled")], hub, 1), 120, 40, now=NOW)
    split = op("goal.split", goal_id="g_0", outcome={"goal_id": "g_0", "parts": [{"goal_id": "g_1", "did": "made"}]})
    assert "GOAL g_0" in _paint(_screen(tmp_path, [split, given()], {**old, "state": "active"}, 0), 120, 40, now=NOW)


# --- a request, and a report nobody looks at -------------------------------------------------

def request(kind, by, to, at=NOW - 60, **body):
    ref = {} if kind == "intake.create" else {"intake": {"id": "in_1", "revision": 1}}
    return op(kind, by=by, to=to, at=at, outcome={"intake_id": "in_1"}, **ref, **body)


ASKED = [request("intake.create", "p_ann", "p_cla", text_withheld=True), request("intake.claim", "p_cla", "p_ann")]
QUESTION = request("intake.clarify", "p_cla", "p_ann", question="SECRET-Q")
ANSWER = request("intake.respond", "p_ann", "p_cla", answer="SECRET-A")


@pytest.mark.parametrize("events,said", [
    (ASKED[:1], "has not said"), (ASKED, "settling a request of yours, since "), ([*ASKED, QUESTION], "asked about a request of yours, waits for the answer"),
    ([*ASKED, QUESTION, ANSWER], "settling a request of yours"),
    ([*ASKED, request("intake.ready", "p_cla", "p_ann", objective="o")], "has not said"),
    ([*ASKED, request("intake.cancel", "p_ann", "p_cla")], "has not said")])
def test_an_agent_that_settles_a_request_is_seen_to_by_its_two_parties(events, said):
    """In words that give nothing of it away, and nothing at all to a third member, whose record does not have the events
    and whose panels would not say them if it had."""
    for n, env in enumerate(events):
        env.seq = n + 1
    found = doing(context(events), "p_cla")[1]
    assert said in found and "SECRET" not in found, found
    assert "has not said" in doing(context(events, me="p_cod"), "p_cla")[1]
    if "settling" in said:
        assert doing(context(events, me="p_cla"), "p_cla")[1].startswith("settling a request of ann's")


@pytest.mark.parametrize("here,minutes,why", [
    (("p_ann", "p_cod"), 1, "nobody else is here to verify it"), (("p_ann", "p_cla", "p_cod"), 1, ""),
    (("p_ann", "p_cla", "p_cod"), 16, "nobody has verified it for 16 minutes")])
@pytest.mark.parametrize("mine", [True, False])
def test_a_report_nobody_will_look_at_is_put_to_whoever_asked_for_it(here, minutes, why, mine):
    """Its verification is what closes it, and it stood there for ever on no list of anybody's."""
    from collab.client.panels import needs_you
    source = op("goal.set", by="p_cla", at=NOW - 3000, target="p_cod", objective=OBJECTIVE,
                outcome={"goal_id": "g_1", "revision": 1, "result": "committed"})
    source.body["op"]["intake"] = {"id": "in_1" if mine else "in_of_somebody_else", "revision": 1}
    ctx = context([*ASKED, source, ended("goal.complete", "reported", at=NOW - 60 * minutes)])
    for person in ctx.snapshot["participants"]:
        person["connected"] = person["id"] in here
    lines = needs_you.nobody_looks(ctx)
    assert bool(lines) == bool(why and mine), lines
    if lines:
        assert why in lines[0] and lines[0].endswith("collab goal verify g_1 --result verified") and "collab goal show g_1" in lines[0]
