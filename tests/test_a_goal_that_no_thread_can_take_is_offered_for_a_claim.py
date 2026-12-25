"""S2.4, 4.6 «Unverified exact addressing»: a goal for an agent that is there and cannot be addressed waits for a claim.

It was reported `stopped`, «unsupported», and stayed its: nobody else could take it before somebody released it by hand. Now the
daemon lets it go, by the release there is and left for a person. THE NARROWING IS THE POINT: whatever was typed is typed, an
agent that follows by `collab listen` is told as before, and a goal for a place where nobody is stays the wait's and `auto_start`'s.

Whole daemons on loopback against a real hub.
"""
from __future__ import annotations

import json

import pytest

from collab import wake
from collab.client import auto_start, daemon_files, followup_notices, goal_delivery, operations, thread_binding
from collab.client.daemon_files import DaemonPaths
from collab.client.hub_client import HubClient
from collab.goal_evidence import OFFERED
from collab.protocol import KIND_OP
from whole_daemon import World, until

C = "/usr/bin/collab"
LISTEN = [C, "wake", "deliver", "--to", "listen", "--target", wake.LISTEN_TARGET]
#: Agents that are there, with no address that a goal can be typed to: a CLI that nobody measured, a pane that is not pinned.
NO_WAY = {"unmeasured": [C, "wake", "deliver", "--to", "claude", "--target", "abc"],
          "not pinned": [C, "wake", "deliver", "--to", "tmux", "--target", "%1"]}


@pytest.fixture
def world(live_server, tmp_path):
    return World(live_server, tmp_path / "cal")


def _arm(world, command, profile=None):
    wake.write_config(DaemonPaths((profile or world.profile).dir).root, wake.WakeConfig(command=command))


def _seen(world, goal, who="hal"):
    with HubClient(world.live["base"], f"{who}-token") as hub:
        return hub.goal(goal)


def _ops(world, kind):
    with world.store._lock:
        rows = world.store._db.execute("SELECT payload FROM events WHERE kind=? ORDER BY seq", (KIND_OP,)).fetchall()
    return [b for b in (json.loads(r[0])["body"] for r in rows) if b["op"]["kind"] == kind]


def _offered(world, goal, **kw):
    # FROM THE HUB'S OWN RECORD: asked over and over, the hub refuses a reader.
    until(lambda: any(b["op"]["body"]["goal_id"] == goal for b in _ops(world, "goal.release")), "the goal offered", 20)
    return _seen(world, goal, **kw)


def _give(world, goal, to, who=None):
    return world.op(who or to, "goal.revise", {"goal_id": goal}, target={"participant": world.people[to].id},
                    expected_revision=_seen(world, goal)["revision"])


# -- which goals --------------------------------------------------------------------------------------

@pytest.mark.parametrize("how", NO_WAY)
def test_it_is_let_go_for_a_claim_and_the_giver_is_told_at_once_in_words(world, tmp_path, how):
    _arm(world, NO_WAY[how])
    hal = world.profile_of("hal", tmp_path / "hal")

    def meanwhile(daemons):
        goal = world.goal("one")
        record = _offered(world, goal)
        assert record["unheld"]["why"] == "released" and record["held_before"] == [world.people["cal"].id]
        [event] = _ops(world, "goal.release")
        assert event["op"]["body"] == {"goal_id": goal, "revision": 1, "reason": OFFERED, "leave": True, "undelivered": True}
        assert event["outcome"]["offered"] == {"giver": world.people["hal"].id}
        from collab.protocol import op_line
        assert "not delivered, exact thread unsupported · awaiting claim" in op_line(event)
        assert _ops(world, "goal.progress") == []

        def heard():
            return [e for e in daemons["hal"].inbox.all_events(500) if (e.body.get("op") or {}).get("kind") == "goal.release"]
        until(heard, "heard")
        # AT ONCE, and nobody but the giver: what the daemon asks of every event.
        assert followup_notices.for_us(hal, heard()[0]) and not followup_notices.for_us(world.profile, heard()[0])

        def line():
            followup_notices.note(hal, daemons["hal"].inbox)
            return followup_notices.next_line(hal, daemons["hal"].inbox)
        said = []
        until(lambda: said or said.extend(line() or ()), "the giver told")
        assert 'which you gave to "cal", was NOT DELIVERED' in said[1] and f"collab goal give {goal} --to" in said[1]
        assert 'also back to "cal", who then keeps it' in said[1]
        assert line() is None, "told once"
    world.run_all([world.profile, hal], meanwhile)


def test_an_agent_that_listens_keeps_its_goal_and_hears_of_it_as_before(world):
    _arm(world, LISTEN)

    def meanwhile(daemon):
        goal = world.goal("one")
        until(lambda: _ops(world, "goal.progress"), "reported", 20)
        assert not _seen(world, goal).get("unheld") and _seen(world, goal)["holder"] == world.people["cal"].id
        assert _ops(world, "goal.progress")[0]["op"]["body"]["note"] == goal_delivery.UNSUPPORTED
        assert [r["goal_id"] for r in goal_delivery.Deliveries(world.profile.dir).untold()] == [goal]
    world.run(meanwhile)
    assert _ops(world, "goal.release") == []


def test_only_where_an_agent_is_there_and_was_never_given_its_words(world, monkeypatch):
    """Each alone: no wake at all, a stream beside the wake, a marked slot whose agent has gone, words that were typed here
    before, one that this agent took itself, one that was here before, a row that is not «unsupported»."""
    box, me = goal_delivery.Deliveries(world.profile.dir), world.profile.participant_id

    def noted(goal, issuer="p_hal", state="unsupported"):
        box.note(goal_id=goal, revision=1, handle="", generation=0, seq=1, issuer=issuer, objective="x", checks=[], intake={}, state=state)
        return goal_delivery.to_offer(world.profile, goal, 1)
    assert noted("g_nobody") is False                                                # nothing armed
    _arm(world, NO_WAY["unmeasured"])
    assert noted("g_yes") is True
    assert noted("g_mine", issuer=me) is False and noted("g_waits", state="pending") is False
    assert goal_delivery.to_offer(world.profile, "g_not_here", 1) is False
    box.note(goal_id="g_yes", revision=2, handle="", generation=0, seq=2, issuer="p_hal", objective="y", checks=[], intake={}, state="unsupported")
    assert goal_delivery.to_offer(world.profile, "g_yes", 2) is False, "it has been here before"
    assert noted("g_yes") is False and noted("g_new") is True                       # the first of them is over since
    with monkeypatch.context() as m:
        m.setattr(auto_start, "away", lambda *a: True)
        assert goal_delivery.to_offer(world.profile, "g_new", 1) is False
    with monkeypatch.context() as m:
        m.setattr(thread_binding, "load", lambda *a: {"handle": "th", "generation": 1, "target": {}})
        assert goal_delivery.to_offer(world.profile, "g_new", 1) is False
    _arm(world, LISTEN)
    assert goal_delivery.to_offer(world.profile, "g_new", 1) is False
    # A COMMAND OF THE PERSON'S OWN goes where nobody here knows; a recipe of ours that begins a new run each time does not
    # reach the open session. Asked only: nothing here runs either.
    _arm(world, ["/usr/bin/true"])
    assert goal_delivery.to_offer(world.profile, "g_new", 1) is False
    for agent in ("agy", "gemini", "claude-exec"):
        _arm(world, wake.recipe(agent).command(cwd="/tmp"))
        assert goal_delivery.to_offer(world.profile, "g_new", 1) is True, agent
    # A PINNED PANE is typed into, and never asked about here: nothing of it is «unsupported».
    _arm(world, [C, "wake", "deliver", "--to", "tmux", "--target", "%1", "--expect-pid", "1", "--expect-command", "claude"])
    assert goal_delivery.to_offer(world.profile, "g_new", 1) is False


# -- the claim, and what changes it --------------------------------------------------------------------

def test_a_claimed_goal_is_given_once_to_whoever_claimed_it_and_not_to_the_first_again(world, tmp_path):
    """Also with the first one's pane pinned after it."""
    _arm(world, NO_WAY["unmeasured"])
    dan = world.member("dan", tmp_path / "dan")
    _arm(world, LISTEN, dan)

    def meanwhile(daemons):
        goal = world.goal("one")
        _offered(world, goal)
        first = goal_delivery.Deliveries(world.profile.dir)
        until(lambda: not first.holding(goal), "the first one's daemon knows")
        # A STREAM OPENED LATER SAID «is for you», and two agents did it. What the person here reads is how to take it.
        assert first.untold() == [] and goal_delivery.figures(world.profile)["unsupported"] == []
        assert goal_delivery.figures(world.profile)["offered"] == [{"goal_id": goal, "revision": 1}]
        assert _give(world, goal, "dan")["result"] == "committed"
        at_dans = goal_delivery.Deliveries(dan.dir)
        until(lambda: at_dans.path.exists() and at_dans.get(goal, 2), "it is with whoever claimed it")
        until(lambda: "offered" not in goal_delivery.figures(world.profile), "nothing of it left to take")
        # Pinned now, with a goal of its own: the first one's listener has nothing of the other to type.
        _arm(world, ["/usr/bin/collab", "wake", "deliver", "--to", "codex", "--target", "t_1"])
        goal_delivery.settle_unbound(world.profile)
        box = goal_delivery.Deliveries(world.profile.dir)
        assert box.pending() == [] and not box.holding(goal) and box.get(goal, 2) is None and not box.was_typed(goal)
        assert _seen(world, goal)["holder"] == world.people["dan"].id and not _seen(world, goal).get("unheld")
    world.run_all([world.profile, dan], meanwhile)
    assert len(_ops(world, "goal.release")) == 1


def test_an_agent_that_claims_it_by_hand_keeps_it(world):
    """Given back to an agent that cannot be typed to, by itself: it was let go again each time."""
    _arm(world, NO_WAY["not pinned"])

    def meanwhile(daemon):
        goal = world.goal("one")
        _offered(world, goal)
        _give(world, goal, "cal")
        until(lambda: _ops(world, "goal.progress"), "reported as ever", 20)
        assert _seen(world, goal)["holder"] == world.people["cal"].id and not _seen(world, goal).get("unheld")
        assert world.op("cal", "goal.complete", {"goal_id": goal, "revision": 2, "evidence": [
            {"kind": "commit", "id": "a" * 40}]})["result"] == "reported"
    world.run(meanwhile)
    assert len(_ops(world, "goal.release")) == 1


def test_a_change_is_what_the_claimer_gets_and_a_cancel_withdraws_it(world, tmp_path):
    _arm(world, NO_WAY["unmeasured"])

    def meanwhile(daemon):
        goal, other = world.goal("one"), world.goal("other")
        _offered(world, goal)
        _offered(world, other)
        made = world.op("ann", "intake.create", {"text": "two"})
        ref, brief = {"id": made["intake_id"], "revision": 1}, {"objective": "two", "acceptance": ["d"]}
        world.op("hal", "intake.claim", {"intake": ref})
        world.op("hal", "intake.ready", {"intake": ref, **brief})
        world.op("hal", "goal.revise", {"goal_id": goal, **brief}, intake=ref, expected_revision=1)
        assert _seen(world, goal)["unheld"]["left"] is True, "still for a claim, in its new words"
        _give(world, goal, "ann")
        assert (_seen(world, goal)["objective"], _seen(world, goal)["holder"]) == ("two", world.people["ann"].id)
        world.op("hal", "goal.cancel", {"goal_id": other}, expected_revision=1)
        from collab.client.hub_client import OpRefused
        with pytest.raises(OpRefused):
            _give(world, other, "ann")
        until(lambda: daemon.inbox.last_seq() >= world.store.max_seq(), "all heard")
        assert goal_delivery.Deliveries(world.profile.dir).get(goal, 2) is None, "a later change was taken for ours"
    world.run(meanwhile)


def _reworded(world, goal, words, revision):
    made = world.op("ann", "intake.create", {"text": words})
    ref, brief = {"id": made["intake_id"], "revision": 1}, {"objective": words, "acceptance": ["d"]}
    world.op("hal", "intake.claim", {"intake": ref})
    world.op("hal", "intake.ready", {"intake": ref, **brief})
    return world.op("hal", "goal.revise", {"goal_id": goal, **brief}, intake=ref, expected_revision=revision)


def test_changed_while_the_offer_was_on_its_way_it_stays_and_is_reported(world, monkeypatch):
    """One offer a goal: the hub refuses that of the words before, and the new ones are here for the second time."""
    _arm(world, NO_WAY["unmeasured"])
    held_back, real = [], goal_delivery._offer
    monkeypatch.setattr(goal_delivery, "_offer", lambda *a: held_back.append(a))

    def meanwhile(daemon):
        goal = world.goal("one")
        until(lambda: held_back, "about to be offered")
        _reworded(world, goal, "two", 1)
        real(*held_back[0])                                              # of revision 1, which is no more
        until(lambda: _ops(world, "goal.progress"), "reported", 20)
        record = _seen(world, goal)
        assert (record["revision"], record["holder"], record["stage"]) == (2, world.people["cal"].id, "stopped") and not record.get("unheld")
    world.run(meanwhile)
    assert _ops(world, "goal.release") == [] and [b["op"]["body"]["revision"] for b in _ops(world, "goal.progress")] == [2]


def test_a_claimed_goal_stays_under_the_hands_that_work_on_it_when_its_words_change(world):
    """Its next revision was let go as the first had been, and the agent worked on for nobody."""
    _arm(world, NO_WAY["not pinned"])

    def meanwhile(daemon):
        goal = world.goal("one")
        _offered(world, goal)
        _give(world, goal, "cal")
        world.op("cal", "goal.progress", {"goal_id": goal, "revision": 2, "stage": "started"})
        assert _reworded(world, goal, "two", 2)["result"] == "committed"
        until(lambda: any(b["op"]["body"]["revision"] == 3 for b in _ops(world, "goal.progress")), "the new words reported", 20)
        assert _seen(world, goal)["holder"] == world.people["cal"].id and not _seen(world, goal).get("unheld")
    world.run(meanwhile)
    assert len(_ops(world, "goal.release")) == 1


def test_with_one_orchestrator_giving_it_back_leaves_it_there(world):
    """The agent cannot claim it there, and each time that it was given back it was let go again."""
    from collab.client.hub_client import OpRefused
    world.store.set_policy("single", orchestrator_id=world.people["hal"].id, set_by="test")
    _arm(world, NO_WAY["unmeasured"])

    def meanwhile(daemon):
        goal = world.goal("one")
        _offered(world, goal)
        with pytest.raises(OpRefused):
            _give(world, goal, "cal")
        _give(world, goal, "cal", who="hal")
        until(lambda: _ops(world, "goal.progress"), "reported as ever", 20)
        assert _seen(world, goal)["holder"] == world.people["cal"].id and not _seen(world, goal).get("unheld")
        assert world.op("cal", "goal.complete", {"goal_id": goal, "revision": 2, "evidence": [{"kind": "commit", "id": "a" * 40}]})["result"] == "reported"
    world.run(meanwhile)
    assert len(_ops(world, "goal.release")) == 1


@pytest.mark.parametrize("mode", ["shared", "single"])
def test_whoever_did_it_all_the_same_is_told_how_its_report_counts(world, capsys, mode):
    """Told of the goal by hand, as people do with such an agent: «kept as evidence», exit 0, and somebody else did it again."""
    from types import SimpleNamespace
    from collab import goal_cli
    if mode == "single":
        world.store.set_policy("single", orchestrator_id=world.people["hal"].id, set_by="test")
    _arm(world, NO_WAY["not pinned"])

    def report(goal, as_json=False):
        code = goal_cli.run(SimpleNamespace(goal_action="complete", goal_id=goal, pr=[], commit=["a" * 40], json=as_json), world.profile)
        said = capsys.readouterr()
        return code, said.out + said.err

    def meanwhile(daemon):
        goal = world.goal("one")
        _offered(world, goal)
        code, said = report(goal)
        assert code == 1 and f"collab goal give {goal} --to cal" in said and "then report again" in said
        assert ("ask hal to run" in said) == (mode == "single")
        code, said = report(goal, as_json=True)
        assert code == 1 and json.loads(said)["applied"] is False
        _give(world, goal, "cal", who="hal" if mode == "single" else "cal")
        code, said = report(goal)
        assert code == 0 and ": reported" in said
    world.run(meanwhile)


def test_a_goal_let_go_by_hand_is_reported_on_as_ever(world, capsys):
    """Whoever released it knows that. A script that goes by the exit goes by what it always was."""
    from types import SimpleNamespace
    from collab import goal_cli
    goal = world.goal("one")
    world.op("cal", "goal.release", {"goal_id": goal, "revision": 1})
    assert goal_cli.run(SimpleNamespace(goal_action="complete", goal_id=goal, pr=[], commit=["a" * 40], json=False), world.profile) == 0
    assert "NOBODY HOLDS IT" not in capsys.readouterr().out


def test_the_person_there_reads_how_their_agent_takes_it(world):
    from collab.client.panels import Context, needs_you
    ctx = Context(snapshot={}, events=[], me_id="p_c", me_name="cal", now=0.0, held_goals={"offered": [{"goal_id": "g_1", "revision": 1}]})
    [line] = needs_you.held(ctx)
    assert "waits for a claim" in line and "collab goal give g_1 --to cal" in line


# -- what passes in a moment ----------------------------------------------------------------------------

def test_a_stream_that_was_here_and_is_away_for_a_moment_keeps_the_goal(world):
    _arm(world, NO_WAY["not pinned"])
    with daemon_files.watching(world.profile):
        pass

    def meanwhile(daemon):
        goal = world.goal("one")
        until(lambda: _ops(world, "goal.progress"), "reported", 20)
        assert _seen(world, goal)["holder"] == world.people["cal"].id and _seen(world, goal)["stage"] == "stopped"
    world.run(meanwhile)
    assert _ops(world, "goal.release") == []


@pytest.mark.parametrize("answer, reported", [({"state": "refused", "code": "bad_operation"}, True), ({"state": "expired"}, True),
                                              ({"state": "refused", "code": "stale_revision"}, False), ({"state": "recorded"}, False),
                                              ({"state": "queued"}, False)])
def test_an_offer_that_the_hub_does_not_take_is_reported_as_before(world, monkeypatch, answer, reported):
    """At once, and also when the outbox brings it later: the goal is still this agent's, and nobody had been told."""
    said = []
    monkeypatch.setattr(goal_delivery, "say_stopped", lambda p, *a: said.append(a))
    monkeypatch.setattr(operations, "submit", lambda p, op: answer)
    goal_delivery._offer(world.profile, "g_1", 1)
    assert said == ([("g_1", 1, goal_delivery.UNSUPPORTED)] if reported else [])
    goal_delivery.offer_refused(world.profile, {"kind": "goal.release", "body": {"goal_id": "g_2", "revision": 1}}, answer)
    assert len(said) == reported, "a release by hand is nobody's offer"


def test_an_offer_refused_later_is_reported_by_the_daemon_that_sent_it(world, monkeypatch):
    _arm(world, NO_WAY["unmeasured"])
    from collab.client import operations as ops
    real = ops.send

    def send(box, op_id, hub, **kw):
        op = (box.get(op_id) or {}).get("op") or {}
        if op.get("kind") != "goal.release":
            return real(box, op_id, hub, **kw)
        if not kw.get("background"):
            box.unanswered(op_id, may_be_recorded=False)
            return {"state": "queued", "reason": "no_answer"}
        box.settle(op_id, "refused", {"code": "bad_operation"}, background=True)
        return {"state": "refused", "code": "bad_operation"}
    monkeypatch.setattr(ops, "send", send)

    def meanwhile(daemon):
        goal = world.goal("one")
        until(lambda: _ops(world, "goal.progress"), "reported", 40)
        assert _ops(world, "goal.progress")[0]["op"]["body"] == {"goal_id": goal, "revision": 1, "stage": "stopped", "note": goal_delivery.UNSUPPORTED}
    world.run(meanwhile)


def test_the_givers_line_goes_with_a_cancel_and_stays_with_other_words(world, tmp_path):
    _arm(world, NO_WAY["unmeasured"])
    hal = world.profile_of("hal", tmp_path / "hal")

    def meanwhile(daemons):
        inbox = daemons["hal"].inbox
        gone, stays = world.goal("one"), world.goal("other")
        _offered(world, gone)
        _offered(world, stays)
        world.op("ann", "goal.cancel", {"goal_id": gone}, expected_revision=1)
        _reworded(world, stays, "two", 1)
        until(lambda: inbox.last_seq() >= world.store.max_seq(), "all heard")
        followup_notices.note(hal, inbox)
        with followup_notices._rows(hal) as data:
            rows = [r for r in data["rows"].values() if r["kind"] == followup_notices.OFFERED]
            for row in rows:
                row["at"] -= 3 * followup_notices.WAITS                  # it waits for a giver that is away for days
        followup_notices.note(hal, inbox)
        with followup_notices._rows(hal) as data:
            rows = {r["subject"]: r for r in data["rows"].values() if r["kind"] == followup_notices.OFFERED}
        assert set(rows) == {gone, stays}
        assert [followup_notices._stands(hal, inbox, rows[g])[0] for g in (gone, stays)] == [False, True]
    world.run_all([world.profile, hal], meanwhile)


# -- nobody starts for it, and nothing is lost ----------------------------------------------------------

def test_no_daemon_chooses_for_it(world):
    """And so none is started for it: a daemon starts an agent for a goal that it chose it for. `left` is what the hub refuses every daemon's choice by, whatever the policy's `assign` says."""
    from collab.client.hub_client import OpRefused
    from collab.server.policy import DEFAULT_SESSION_POLICY
    world.store.set_policy("shared", set_by="test", body={"policy": {**DEFAULT_SESSION_POLICY, "assign": "start"}})
    _arm(world, NO_WAY["unmeasured"])

    def meanwhile(daemon):
        goal = world.goal("one")
        _offered(world, goal)
        with world.store._lock:                                          # a day later: past every wait
            world.store._db.execute("UPDATE goal_assignments SET updated_at=updated_at-86400")
            world.store._db.commit()
        with pytest.raises(OpRefused, match="left it for a person"):
            world.op("ann", "goal.revise", {"goal_id": goal, "chosen": {"generation": 1, "why": "released", "open_goals": 0}},
                     target={"participant": world.people["ann"].id}, expected_revision=1)
    world.run(meanwhile)


def test_with_the_outbox_full_the_offer_is_owed_and_made_when_there_is_room(world, monkeypatch):
    _arm(world, NO_WAY["unmeasured"])
    room = operations.MAX_QUEUED

    def meanwhile(daemon):
        monkeypatch.setattr(operations, "MAX_QUEUED", 0)
        goal = world.goal("one")
        until(lambda: operations.Outbox(world.profile.dir).owed(), "the offer owed")
        assert _seen(world, goal)["holder"] == world.people["cal"].id
        monkeypatch.setattr(operations, "MAX_QUEUED", room)
        _offered(world, goal)
    world.run(meanwhile)


def test_a_release_by_hand_is_no_offer(world):
    """The same words neither: whoever types them does not have the giver told that nothing was delivered."""
    for extra in ({"leave": True, "reason": OFFERED}, {"undelivered": True}, {}):
        goal = world.goal("one")
        assert "offered" not in world.op("cal", "goal.release", {"goal_id": goal, "revision": 1, **extra})


@pytest.mark.parametrize("outcome", [{"offered": True}, {"offered": {"giver": 7}}, {"offered": {}}, {}])
def test_what_an_older_or_a_strange_hub_says_tells_nobody_anything(outcome):
    from types import SimpleNamespace
    body = {"op": {"kind": "goal.release", "body": {"goal_id": "g_1"}}, "outcome": {"result": "released", "goal_id": "g_1", **outcome}}
    assert followup_notices._was_offered(SimpleNamespace(kind=KIND_OP, body=body, sender_id="p_c"), "p_h") == ""
