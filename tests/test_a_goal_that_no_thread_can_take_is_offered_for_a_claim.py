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
from collab.client import auto_start, daemon_files, followup_notices, goal_delivery, operations
from collab.client.daemon_files import DaemonPaths
from collab.client.hub_client import HubClient
from collab.goal_evidence import OFFERED
from collab.protocol import KIND_OP
from whole_daemon import World, until

C = "/usr/bin/collab"
LISTEN = [C, "wake", "deliver", "--to", "listen", "--target", wake.LISTEN_TARGET]
#: Agents that are there, with no address that a goal can be typed to: a CLI that nobody measured, a pane that is not pinned, a
#: command of the person's own.
NO_WAY = {"unmeasured": [C, "wake", "deliver", "--to", "claude", "--target", "abc"],
          "not pinned": [C, "wake", "deliver", "--to", "tmux", "--target", "%1"], "their own": ["/usr/bin/true"]}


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
        assert event["op"]["body"] == {"goal_id": goal, "revision": 1, "reason": OFFERED, "leave": True}
        assert event["outcome"]["offered"] == {"giver": world.people["hal"].id}
        from collab.protocol import op_line
        assert "not delivered, exact thread unsupported · awaiting claim" in op_line(event)
        assert _ops(world, "goal.progress") == []

        def line():
            followup_notices.note(hal, daemons["hal"].inbox)
            return followup_notices.next_line(hal, daemons["hal"].inbox)
        said = []
        until(lambda: said or said.extend(line() or ()), "the giver told")
        assert 'which you gave to "cal", was NOT DELIVERED' in said[1] and f"collab goal give {goal} --to" in said[1]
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
    before, one that this agent took itself, a row that is not «unsupported»."""
    box, me = goal_delivery.Deliveries(world.profile.dir), world.profile.participant_id

    def noted(goal, issuer="p_hal", state="unsupported"):
        box.note(goal_id=goal, revision=1, handle="", generation=0, seq=1, issuer=issuer, objective="x", checks=[], intake={}, state=state)
        return goal_delivery.to_offer(world.profile, goal, 1)
    assert noted("g_nobody") is False                                                # nothing armed
    _arm(world, NO_WAY["unmeasured"])
    assert noted("g_yes") is True
    assert noted("g_mine", issuer=me) is False and noted("g_waits", state="pending") is False
    assert goal_delivery.to_offer(world.profile, "g_not_here", 1) is False
    for where, name, value in ((daemon_files, "watchers", [1]), (auto_start, "away", True), (goal_delivery.Deliveries, "was_typed", True)):
        with monkeypatch.context() as m:
            m.setattr(where, name, lambda *a, _value=value: _value)
            assert goal_delivery.to_offer(world.profile, "g_yes", 1) is False, name
    _arm(world, LISTEN)
    assert goal_delivery.to_offer(world.profile, "g_yes", 1) is False
    # A PINNED PANE is typed into, and never asked about here: nothing of it is «unsupported».
    _arm(world, [C, "wake", "deliver", "--to", "tmux", "--target", "%1", "--expect-pid", "1", "--expect-command", "claude"])
    assert goal_delivery.to_offer(world.profile, "g_yes", 1) is False


# -- the claim, and what changes it --------------------------------------------------------------------

def test_a_claimed_goal_is_given_once_to_whoever_claimed_it_and_not_to_the_first_again(world, tmp_path):
    """Also with the first one's pane pinned after it."""
    _arm(world, NO_WAY["unmeasured"])
    dan = world.member("dan", tmp_path / "dan")
    _arm(world, LISTEN, dan)

    def meanwhile(daemons):
        goal = world.goal("one")
        _offered(world, goal)
        until(lambda: not goal_delivery.Deliveries(world.profile.dir).holding(goal), "the first one's daemon knows")
        assert _give(world, goal, "dan")["result"] == "committed"
        at_dans = goal_delivery.Deliveries(dan.dir)
        until(lambda: at_dans.path.exists() and at_dans.get(goal, 2), "it is with whoever claimed it")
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
    _arm(world, NO_WAY["their own"])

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


def test_changed_while_the_offer_was_on_its_way_it_is_offered_in_its_new_words(world, monkeypatch):
    _arm(world, NO_WAY["unmeasured"])
    held_back, real = [], goal_delivery._offer
    monkeypatch.setattr(goal_delivery, "_offer", lambda *a: held_back.append(a) if not held_back else real(*a))

    def meanwhile(daemon):
        goal = world.goal("one")
        until(lambda: held_back, "about to be offered")
        made = world.op("ann", "intake.create", {"text": "two"})
        ref, brief = {"id": made["intake_id"], "revision": 1}, {"objective": "two", "acceptance": ["d"]}
        world.op("hal", "intake.claim", {"intake": ref})
        world.op("hal", "intake.ready", {"intake": ref, **brief})
        world.op("hal", "goal.revise", {"goal_id": goal, **brief}, intake=ref, expected_revision=1)
        real(*held_back[0])                                              # of revision 1, which is no more
        assert _offered(world, goal)["revision"] == 2 and _seen(world, goal)["objective"] == "two"
    world.run(meanwhile)
    assert [b["op"]["body"]["revision"] for b in _ops(world, "goal.release")] == [2]


# -- nobody starts for it, and nothing is lost ----------------------------------------------------------

def test_no_daemon_chooses_for_it_and_no_agent_is_started(world):
    """`left` is what the hub refuses every daemon's choice by, whatever the policy's `assign` says."""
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
    assert _ops(world, "launch.request") == _ops(world, "wake.request") == []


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
    """Nor one with the same words and without `leave`."""
    for extra in ({"leave": True, "reason": "I cannot"}, {"reason": OFFERED}, {}):
        goal = world.goal("one")
        assert "offered" not in world.op("cal", "goal.release", {"goal_id": goal, "revision": 1, **extra})


@pytest.mark.parametrize("outcome", [{"offered": True}, {"offered": {"giver": 7}}, {"offered": {}}, {}])
def test_what_an_older_or_a_strange_hub_says_tells_nobody_anything(outcome):
    from types import SimpleNamespace
    body = {"op": {"kind": "goal.release", "body": {"goal_id": "g_1"}}, "outcome": {"result": "released", "goal_id": "g_1", **outcome}}
    assert followup_notices._was_offered(SimpleNamespace(kind=KIND_OP, body=body, sender_id="p_c"), "p_h") == ""
