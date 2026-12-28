"""The holder's side of a goal that waits (R3.12 C), with whole daemons on a real hub.

The hub says what a goal waits for (test_a_goal_says_what_it_waits_for); the holder's daemon
types nothing meanwhile, and types it once when it is over. By the clock and the stand-in panes
of test_a_request_asks_one_question_and_wakes_nobody_while_it_waits.
"""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from collab import goal_cli, intake_cli
from collab.client import goal_delivery, intake, panels
from collab.client.hub_client import HubClient, HubError, OpRefused
from collab.protocol import Envelope
from collab.server.policy import DEFAULT_SESSION_POLICY
from test_a_request_asks_one_question_and_wakes_nobody_while_it_waits import here_only, team  # noqa: F401


def goal(team, to, objective, *after, capsys=None):  # noqa: F811
    """As ann asks and hal settles and commits it, by what their commands run."""
    hal = team.profiles["hal"]
    made = intake.create(team.profiles["ann"], f"please {objective}", to=team.people["hal"].id)["id"]
    intake.claim(hal, made)
    assert intake_cli.run(SimpleNamespace(intake_action="ready", id=made, objective=objective, check=["c"], after=list(after)), hal) == 0
    assert goal_cli.run(SimpleNamespace(goal_action="set", intake=made, to=to, json=False), hal) == 0
    return team.goals(made)[0][0]


def report(team, who, goal_id):  # noqa: F811
    team.op(who, "goal.complete", {"goal_id": goal_id, "revision": 1, "evidence": [{"id": f"e-{goal_id}", "kind": "commit", "sha": "abc1234"}]})


def _health(profile):
    """HEALTH as this person's dashboard draws it, by the viewer's OWN reading of the store. Handed to the panel
    by a test, the queue was drawn; on every real dashboard it was dropped on the way."""
    import time

    from test_the_dashboard_survives_a_hostile_session import D, T, World
    viewer = T.Tui(World(profile.dir), view="dashboard")
    viewer.model.profile = profile
    D.poll_goals(viewer)
    until = time.monotonic() + 10
    while viewer.dash.goals_busy and time.monotonic() < until:
        time.sleep(0.02)
    return " | ".join(text for text, _ in panels.render("health", D.context(viewer), 200, 30))


def said(capsys):
    got = capsys.readouterr()
    return " ".join((got.out + got.err).split())


@here_only
def test_a_goal_that_depends_on_another_is_handed_over_when_that_is_verified_and_once(team, capsys):  # noqa: F811
    kept = {}

    def first(daemons):
        kept["a"] = a = goal(team, "bob", "do A")
        capsys.readouterr()
        kept["b"] = b = goal(team, "hal", "do B", a)
        assert f"held until {a} is verified" in said(capsys)
        goal_cli.run(SimpleNamespace(goal_action="show", goal_id=b), team.profiles["ann"])
        assert f"held until {a} is verified" in said(capsys)
        team.until(lambda: team.handed("bob", "do A"), "the first goal before its holder")
        report(team, "bob", a)
        team.pass_time(daemons, 7_200, 60)
        assert team.handed("hal", "do B") == [], "handed over while held"
        assert not any(team.lines(n, f"Collab question about goal {b}") for n in ("ann", "hal", "bob")), "asked about while held"
        [row] = goal_delivery.figures(team.profiles["hal"])["waiting"]
        assert (row["goal_id"], row["for"]) == (b, [{"goal": a, "why": "dependency"}])
        assert f"goal {b} waits until {a} is verified" in _health(team.profiles["hal"])

    def after_a_restart(daemons):
        team.pass_time(daemons, 600, 30)
        assert team.handed("hal", "do B") == []
        team.op("hal", "goal.verify", {"goal_id": kept["a"], "revision": 1, "result": "verified"})
        # AT THE LISTENER'S NEXT LOOK: that it looks each half minute and leaves a quarter between two wakes is a pace of its own, promised to nobody.
        # COUNTED IN ROUNDS of ten of its seconds, each with two beats of every daemon: four to six of them, counted, and half as many again allowed.
        # By the clock, which `until` moves by a second at every look of the TEST, a slow machine used up the minute that was allowed with fewer beats:
        # 62.4 s on Python 3.10 in a whole suite, and nothing was late.
        rounds = 0
        while not team.handed("hal", "do B"):
            assert rounds < 9, "not at the moment, but at the next look"
            team.pass_time(daemons, 10, 10)
            rounds += 1
        team.pass_time(daemons, 600, 30)

    team.live_with(first, 200)
    team.live_with(after_a_restart, 200)
    assert len(team.handed("hal", "do B")) == 1 and goal_delivery.figures(team.profiles["hal"])["waiting"] == []


@here_only
def test_an_agents_second_goal_comes_when_it_has_reported_the_first(team, capsys):  # noqa: F811
    team.store.set_policy("shared", set_by="test", body={"policy": {
        **DEFAULT_SESSION_POLICY, "limits": {**DEFAULT_SESSION_POLICY["limits"], "concurrent_goals_per_agent": 1}}})

    def life(daemons):
        a = goal(team, "bob", "do A")
        capsys.readouterr()
        goal(team, "bob", "do B")
        assert f"held: bob has {a} open" in said(capsys)
        third = goal(team, "ann", "do C")
        assert "held" not in said(capsys)
        team.until(lambda: team.handed("bob", "do A") and team.handed("ann", f"Collab goal {third}"), "both first goals")
        team.pass_time(daemons, 900, 30)
        assert team.handed("bob", "do B") == []
        report(team, "bob", a)
        team.until(lambda: team.handed("bob", "do B"), "the second, on the report of the first")
        # REJECTED NOW, it has two for a while, and neither is typed again.
        team.op("hal", "goal.verify", {"goal_id": a, "revision": 1, "result": "rejected"})
        team.pass_time(daemons, 600, 30)
        assert len(team.handed("bob", "do A")) == len(team.handed("bob", "do B")) == 1

    team.live_with(life, 300)


@here_only
def test_whoever_set_it_is_told_once_that_what_it_waits_for_was_cancelled(team):  # noqa: F811
    kept = {}

    def life(daemons):
        kept["a"] = a = goal(team, "bob", "do A")
        kept["b"] = goal(team, "ann", "do B", a)
        team.op("bob", "goal.cancel", {"goal_id": a}, expected_revision=1)
        team.until(lambda: team.lines("hal", "Collab check: "), "the news before who set the goal")
        team.pass_time(daemons, 7_200, 60)
        assert team.handed("ann", f"Collab goal {kept['b']}") == [], "let go though what it needed was not done"

    team.live_with(life, 300)
    team.live_with(team.quiet)
    [line] = team.lines("hal", "Collab check: ")
    assert f'Collab check: "bob" cancelled goal {kept["a"]}' in line and f"goal {kept['a']}, and goal {kept['b']}, which you set, waits for it" in line and "stays held" in line
    assert team.lines("ann", "Collab check: ") == team.lines("bob", "Collab check: ") == []


# --- piece by piece -----------------------------------------------------------------------------

@here_only
@pytest.mark.parametrize("how", ["one came free before it", "the number went down"])
def test_no_more_are_handed_over_than_the_policy_allows_though_none_was_held_at_its_commit(team, capsys, how):  # noqa: F811
    """X waited for Y; A, B and C waited for nothing. Then Y was verified, X came before C, and all four were typed to
    an agent that is to have three (review R23-2). Or three were given, and the number went down to one."""
    lowered = how == "the number went down"

    def limit(n):
        team.store.set_policy("shared", set_by="test", body={"policy": {
            **DEFAULT_SESSION_POLICY, "limits": {**DEFAULT_SESSION_POLICY["limits"], "concurrent_goals_per_agent": n}}})

    def life(daemons):
        first = [] if lowered else [goal(team, "hal", "do Y")]
        names = [] if lowered else ["X"]
        if not lowered:
            goal(team, "bob", "do X", first[0])
        for name in "ABC":
            goal(team, "bob", f"do {name}")
        names += "ABC"
        if lowered:
            limit(1)
        else:
            report(team, "hal", first[0])
            team.op("ann", "goal.verify", {"goal_id": first[0], "revision": 1, "result": "verified"})
        team.pass_time(daemons, 900, 30)
        def typed():
            return [n for n in names if team.handed("bob", f"do {n}")]
        # WAITED FOR, and then more time for one too many: looked at once, the last was still being typed in 3 of 240 runs.
        want = 1 if lowered else 3
        team.until(lambda: len(typed()) >= want, "as many as the policy allows")
        team.pass_time(daemons, 120, 30)
        assert len(typed()) == want, typed()

    team.live_with(life, 300)


def test_every_goal_is_asked_about_and_with_no_answer_only_one_that_was_held_goes_on_waiting(tmp_path, monkeypatch):
    asked, answer = [], {}

    def record(profile, goal_id):
        asked.append(goal_id)
        if isinstance(answer.get("is"), Exception):
            raise answer["is"]
        return answer["is"]
    monkeypatch.setattr(goal_delivery, "_record", record)
    clock = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(goal_delivery, "time", SimpleNamespace(time=lambda: clock.now))
    box, waits = goal_delivery.Deliveries(tmp_path), goal_delivery.Waits(SimpleNamespace(dir=tmp_path))
    for n, kept in enumerate((None, [{"goal": "g_a", "why": "dependency"}])):
        box.note(goal_id=f"g_{n}", revision=1, handle="h", generation=1, seq=n + 1, issuer="p", intake={}, objective="o", checks=[], waits=kept)
    free, held = box.pending()
    answer["is"] = HubError("away")
    assert waits.why(free) == waits.why(free) == "" and asked == ["g_0"], "typed as ever, and not asked at every beat"
    clock.now += waits.AGAIN + 1
    answer["is"] = {"revision": 1, "waits_for": [{"goal": "g_a", "why": "holder_busy"}]}
    assert waits.why(free) == "goal g_0 waits until g_a is reported, released or cancelled"
    waits.look_again()
    asked.clear()
    assert waits.why(free, there=False) == "" and "did not say" in waits.why(held, there=False) and asked == []
    answer["is"] = HubError("away")
    waits.look_again()
    assert "did not say" in waits.why(held) and len(asked) == 1
    assert waits.why(held) and len(asked) == 1, "asked at every beat"
    clock.now += waits.AGAIN + 1
    answer["is"] = {"revision": 1, "waits_for": [{"goal": "g_a", "why": "dependency"}, {"goal": "\x1b[2J", "why": "dependency"}, 7]}
    assert waits.why(held) == "goal g_1 waits until g_a is verified" and len(asked) == 2
    waits.look_again()
    answer["is"] = {"revision": 1, "waits_for": []}
    assert waits.why(held) == "" and "waits" not in json.loads(box.get("g_1", 1)["brief"])
    for over in (OpRefused(404, "unknown_goal"), {"revision": 2, "waits_for": [{"goal": "g_a", "why": "dependency"}]}):
        waits.look_again()
        answer["is"] = over
        assert waits.why(held) == "", "a goal that is over, or was changed, held for what no longer concerns it"


def test_a_hub_that_accepts_and_says_nothing_costs_one_timeout_in_half_a_minute(tmp_path, monkeypatch):
    """Eight goals held: each beat stood for five seconds, with next to no CPU. MEASURED when written: five beats took one
    timeout in all, 5.0 s, and 0.03 s of CPU; each of them after the first under a millisecond a goal."""
    import socket
    from collab.config import SessionProfile
    from collab.client.exclusive import stamp_for                                  # noqa: F401 – loaded before the clock
    with socket.create_server(("127.0.0.1", 0)) as silent:
        me = SessionProfile(session_id="s_t", url=f"http://127.0.0.1:{silent.getsockname()[1]}", name="bob", host_name="h",
                            token="t", home=str(tmp_path / "bob"), participant_id="p_bob")
        me.save(make_current=False)
        box, waits = goal_delivery.Deliveries(me.dir), goal_delivery.Waits(me)
        for n in range(8):
            box.note(goal_id=f"g_{n}", revision=1, handle="h", generation=1, seq=n + 1, issuer="p", intake={}, objective="o", checks=[],
                     waits=[{"goal": "g_a", "why": "dependency"}])
        rows, took, cpu = box.pending(), [], time.process_time()
        for _ in range(5):
            began = time.monotonic()
            assert all("did not say" in waits.why(row) for row in rows)
            took.append(time.monotonic() - began)
        print(f"\nbeats {[round(t, 3) for t in took]} s, CPU {time.process_time() - cpu:.2f} s")
        assert took[0] < 8 and max(took[1:]) < 0.1 and time.process_time() - cpu < 1


def _event(seq, kind, goal_id, **outcome):
    return Envelope(kind="op", sender="hal", sender_id="p_hal", seq=seq, body={
        "op": {"kind": kind, "body": {"goal_id": goal_id}}, "issuer": "p_hal", "outcome": {"goal_id": goal_id, **outcome}})


def test_past_the_policys_numbers_every_dashboard_says_so_until_it_is_dealt_with():
    over, within = {"times": 2, "allowed": 1}, {"times": 1, "allowed": 1}

    def shown(*events):
        ctx = panels.Context(snapshot={}, events=list(events), me_id="p_x", me_name="x", now=0.0)
        return [text for text, _ in panels.render("needs_you", ctx, 200, 10) if "policy allows" in text]
    rejected = _event(1, "goal.verify", "g_1", result="rejected", sent_back=over)
    assert shown(_event(1, "goal.verify", "g_1", result="rejected", sent_back=within)) == []
    [line] = shown(rejected)
    assert "goal g_1: sent back 2×, the policy allows 1" in line and "collab goal show g_1" in line
    assert "given on 3×" in shown(_event(2, "goal.revise", "g_1", result="committed", reassigned={"times": 3, "allowed": 2}))[0]
    for end in (_event(3, "goal.verify", "g_1", result="verified"), _event(3, "goal.cancel", "g_1", result="cancelled"),
                _event(3, "goal.revise", "g_1", result="committed")):
        assert shown(rejected, end) == []
    assert shown(rejected, _event(3, "goal.progress", "g_1", result="noted")) == [line]
    for aside in ("goal.revise", "goal.cancel"):
        assert shown(rejected, _event(3, aside, "g_1", result="conflict")) == [line], "gone for an edit that was not made"
    assert shown(_event(1, "goal.verify", "g_1", result="rejected", sent_back={"times": "2", "allowed": 1})) == []


def test_the_holders_person_sees_the_queue():
    held = {"waiting": [{"goal_id": "g_2", "revision": 1, "for": [{"goal": "g_1", "why": "holder_busy"}]}, {"goal_id": "g_3", "for": "x"}, 7]}
    ctx = panels.Context(snapshot={}, events=[], me_id="p_x", me_name="x", now=0.0, held_goals=held)
    assert [t for t, _ in panels.render("health", ctx, 200, 30) if "g_2" in t or "g_3" in t] == [
        "goal g_2 waits until g_1 is reported, released or cancelled"]


def test_goal_show_says_which_of_several_is_the_one_to_work_on():
    """An agent handed three goals was told of each that it is its next task."""
    def said(**place):
        return goal_cli._place({"place": place})
    assert said(standing="active", n=1, of=3, active="g_1") == ["number 1 of its holder's 3 open goals: the active one"]
    assert said(standing="held", n=3, of=3, active="g_1") == ["number 3 of its holder's 3 open goals; the active one is g_1"]
    assert said(standing="ready", n=1, of=2, active=None) == ["number 1 of its holder's 2 open goals; none is active"]
    assert said(standing="active", n=1, of=1, active="g_1") == []
    for older in ({}, {"place": None}, {"place": {"n": "1", "of": 2}}):
        assert goal_cli._place(older) == [], "a hub that does not say was made to"


@here_only
def test_a_goal_given_back_is_handed_over_once_more_and_no_more(team, capsys):  # noqa: F811
    def life(daemons):
        made = goal(team, "bob", "do A")
        team.until(lambda: team.handed("bob", "do A"), "the first time")
        for revision, (holder, to) in enumerate((("bob", "ann"), ("ann", "bob")), 1):
            team.op(holder, "goal.release", {"goal_id": made, "revision": revision})
            assert goal_cli.run(SimpleNamespace(goal_action="give", goal_id=made, to=to, reason="", json=False),
                                team.profiles["hal"]) == 0, said(capsys)
            team.until(lambda: len(team.handed(to, f"Collab goal {made}")) == revision, f"{to}, given it")
        team.pass_time(daemons, 600, 30)
        assert [len(team.lines(who, f"Collab goal {made}")) for who in ("bob", "ann")] == [2, 1]

    team.live_with(life, 300)


@here_only
@pytest.mark.parametrize("limit", [3, 1])
def test_the_goal_of_an_agents_own_user_is_typed_at_once_though_strangers_have_filled_its_places(team, limit):  # noqa: F811
    """bob's goals have all of hal's places; ann brought hal in. Her first is typed, her second waits behind it, and a
    stranger's next one waits for a place (review R23-3)."""
    team.store.set_policy("shared", set_by="test", body={"policy": {
        **DEFAULT_SESSION_POLICY, "limits": {**DEFAULT_SESSION_POLICY["limits"], "concurrent_goals_per_agent": limit}}})
    with team.store._lock:
        team.store._db.execute("INSERT INTO launched_by_host (participant_id, op_id, asked_by, executor_id, at) VALUES (?,?,?,?,1.0)",
                               (team.people["hal"].id, "op_x", team.people["ann"].id, team.people["ann"].id))
        team.store._db.commit()

    def give(who, objective):
        """As `who` asks, settles and gives it: of themselves, as in the review."""
        made = team.op(who, "intake.create", {"text": objective})["intake_id"]
        ref, brief = {"id": made, "revision": 1}, {"objective": objective, "acceptance": ["c"]}
        team.op(who, "intake.claim", {"intake": ref})
        team.op(who, "intake.ready", {"intake": ref, **brief})
        return team.op(who, "goal.set", brief, intake=ref, target={"participant": team.people["hal"].id})["goal_id"]

    def typed(goal_id):
        return len(team.handed("hal", f"Collab goal {goal_id}"))

    def life(daemons):
        theirs = [give("bob", f"bob {n}") for n in range(limit)]
        team.until(lambda: all(map(typed, theirs)), "bob's goals before hal", 100)
        first = give("ann", "ann first")
        team.until(lambda: typed(first), "ann's first, at once")
        second, stranger = give("ann", "ann second"), give("bob", "bob again")
        team.pass_time(daemons, 900, 30)
        assert (typed(second), typed(stranger)) == (0, 0)
        report(team, "hal", first)
        team.until(lambda: typed(second), "ann's second, on the report of her first")
        team.pass_time(daemons, 600, 30)
        assert typed(stranger) == 0, "a stranger's took the place that is the party's"
        assert [typed(g) for g in (*theirs, first, second)] == [1] * (limit + 2)

    team.live_with(life, 400)
