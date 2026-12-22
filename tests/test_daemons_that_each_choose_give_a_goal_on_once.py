"""A goal nobody holds is given on by itself, once, with whole daemons on a real hub (R3.12 E).

`test_a_goal_nobody_holds_is_given_on_once` holds the hub's half: of any number of choices one is made.
Here every daemon is MADE TO BELIEVE that it is the one to choose, by breaking the election that spares
them the work, and each has its own copy of the record. By the clock and the stand-in panes of
test_a_request_asks_one_question_and_wakes_nobody_while_it_waits.
"""
from __future__ import annotations

import threading

import pytest

from collab.client import operations, review_followup, review_loop
from collab.server.policy import DEFAULT_SESSION_POLICY
from test_a_goal_is_held_until_what_it_waits_for_is_done import goal, wired  # noqa: F401 – fixture
from test_a_goal_nobody_holds_is_given_on_once import with_chosen
from test_a_request_asks_one_question_and_wakes_nobody_while_it_waits import here_only, team  # noqa: F401

pytestmark = here_only


class Everybody:
    """What an election answers when each asker is told that it is the one."""

    def __eq__(self, other):
        return True

    def __ne__(self, other):
        return False


@pytest.fixture
def choosing(team, monkeypatch):  # noqa: F811
    with_chosen(monkeypatch)
    monkeypatch.setattr(review_followup, "assign_here", lambda: team.here)
    team.here, team.sent = "running", []
    real = operations.submit

    def submit(profile, op):
        outcome = real(profile, op)
        if "chosen" in op["body"]:
            team.sent.append((profile.name, outcome.get("code") or outcome["state"]))
        return outcome
    monkeypatch.setattr(operations, "submit", submit)
    # The figures of these agents are not said, and an unknown one is the policy's to allow.
    team.stands = lambda **more: team.store.set_policy("shared", set_by="test", body={"policy": {
        **DEFAULT_SESSION_POLICY, "escalate": {"after_failed_reassignments": 2, "on_unknown_capacity": "small_budget"}, **more}})
    team.stands()
    return team


def released(team, objective):  # noqa: F811
    made = goal(team, "bob", objective)
    team.until(lambda: team.handed("bob", objective), "the goal before bob")
    team.op("bob", "goal.release", {"goal_id": made, "revision": 1})
    return made


def rounds(team, daemons, minutes=12):  # noqa: F811
    """Minutes go by, and in each EVERY daemon ends a review pass and what it then has to say to the hub.
    By the clock alone twenty minutes were over in two seconds, before a reviewer had its first answer:
    nobody was chosen, and that proved nothing."""
    def idle():
        return all(task is None or task.done() for daemon in daemons.values()
                   for task in (daemon._refresh_tasks.get(n) for n in ("review", "review-goals", "review-send")))
    for _ in range(minutes):
        team.clock.ahead += 61
        was = {n: (d._review_followups.passes, team.beats.get(n, 0)) for n, d in daemons.items()}
        # Time trickles on: a pass that could not see everything is made again a minute later.
        team.until(lambda: idle() and all(d._review_followups.passes > was[n][0] and team.beats[n] > was[n][1] + 3
                                          for n, d in daemons.items()), "a review pass of every daemon", 90)


def holders(team, made):  # noqa: F811
    return team.rows(f"SELECT assignee_id, state FROM goal_assignments WHERE goal_id='{made}' ORDER BY generation")


def test_three_daemons_that_each_think_themselves_the_one_to_choose_give_it_on_once(choosing, monkeypatch):
    # EACH OF THE THREE THINGS that leave it to one of them is taken away: the election, the word at the hub
    # of who raised it first, and that whoever was second sees a goal with a holder.
    monkeypatch.setattr(review_loop, "lowest_by_party", lambda *a: Everybody())
    issue = review_followup.issue_of
    monkeypatch.setattr(review_followup, "issue_of", lambda *a: (row := issue(*a)) and {**row, "handler": None})
    together, give = threading.Barrier(2), review_followup.FollowUps._give

    def at_once(self, finding, step):
        try:
            together.wait(10)
        except threading.BrokenBarrierError:
            pass
        return give(self, finding, step)
    monkeypatch.setattr(review_followup.FollowUps, "_give", at_once)
    team, kept = choosing, {}  # noqa: F811

    def life(daemons):
        kept["made"] = made = released(team, "do A")
        rounds(team, daemons)

    team.live_with(life, 400)
    first, second = holders(team, kept["made"])
    assert first == (team.people["bob"].id, "released") and second[1] == "active"
    assert second[0] in (team.people["ann"].id, team.people["hal"].id), "given back to whoever let it go"
    # TYPED TO WHOEVER WAS CHOSEN, and counted by the goal's own line. By its words it was counted once too when
    # nobody had been typed it: ann reads them in the line that says her request is settled.
    new = next(n for n, person in team.people.items() if person.id == second[0])
    assert {n: len(team.handed(n, f"Collab goal {kept['made']}")) for n in ("ann", "hal", "bob")} == {
        "ann": 0, "hal": 0, "bob": 1, new: 1}
    codes = [code for _, code in team.sent]
    assert codes.count("recorded") == 1 and set(codes) == {"recorded", "already_chosen"}, team.sent
    assert len({who for who, _ in team.sent}) > 1, "only one of them tried: this proves nothing of a race"
    assert team.rows("SELECT * FROM proposals") == []


@pytest.mark.parametrize("why", ["nothing: the control", "off here", "off for the session", "switched on by nobody", "paused", "still held"])
def test_nobody_is_chosen_where_it_is_not_to_be(choosing, why):
    team, kept = choosing, {}  # noqa: F811

    def life(daemons):
        if why == "still held":
            kept["made"] = made = goal(team, "bob", "do A")
            team.until(lambda: team.handed("bob", "do A"), "the goal before bob")
        else:
            kept["made"] = made = released(team, "do A")
        if why in ("off here", "switched on by nobody"):
            team.here = "off" if why == "off here" else "session"
        elif why != "still held" and not why.startswith("nothing"):
            team.stands(**({"assign": "off"} if why.startswith("off") else {"paused": True}))
        rounds(team, daemons)
        kept["held"] = len(holders(team, made))

    team.live_with(life, 400)
    assert kept["held"] == (2 if why.startswith("nothing") else 1), team.sent
    assert bool(team.sent) == why.startswith("nothing")
