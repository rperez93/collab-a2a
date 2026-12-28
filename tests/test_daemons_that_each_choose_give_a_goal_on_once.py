"""A goal nobody holds is given on by itself, once, with whole daemons on a real hub (R3.12 E).

`test_a_goal_nobody_holds_is_given_on_once` holds the hub's half: of any number of choices one is made.
Here every daemon is MADE TO BELIEVE that it is the one to choose, by breaking the election that spares
them the work, and each has its own copy of the record. By the clock and the stand-in panes of
test_a_request_asks_one_question_and_wakes_nobody_while_it_waits.
"""
from __future__ import annotations

import threading

import pytest

from collab import runtime_settings
from collab.client import operations, review_followup, review_loop
from collab.server.policy import DEFAULT_SESSION_POLICY
from test_a_goal_is_held_until_what_it_waits_for_is_done import goal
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
    # The machine's own setting, which each daemon both keeps to and PUBLISHES: the hub asks for the published one.
    team.here, team.sent, get = "running", [], runtime_settings.get
    monkeypatch.setattr(runtime_settings, "get", lambda name, *a, **kw: team.here if name == "orchestration_assign" else get(name, *a, **kw))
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
    # EACH OF THE FOUR THINGS that leave it to one of them is taken away: the election, that whoever raised it goes on with it, the word at the hub
    # of who that was, and that whoever was second sees a goal with a holder.
    monkeypatch.setattr(review_loop, "lowest_by_party", lambda *a: Everybody())
    monkeypatch.setattr(review_loop, "finder", lambda *a: Everybody())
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


@pytest.mark.parametrize("read", ["typed, and its report still on the way", "never typed"])
def test_when_a_person_overrules_a_choice_the_agent_that_read_the_goal_is_told_to_stop(choosing, monkeypatch, capsys, read):
    """The hub does not know yet that the goal was put before hal, and lets ann give it on: two agents have read it."""
    from types import SimpleNamespace

    from collab import goal_cli
    from collab.client import goal_delivery
    from collab.client.hub_client import HubClient, HubError
    team, kept = choosing, {}  # noqa: F811
    # Switched on as the hub knows it, and no daemon here chooses: the choice is sent by the test.
    monkeypatch.setattr(review_followup, "assign_here", lambda: "off")
    real = HubClient.submit_op

    def submit(self, op):
        if op["kind"] == "goal.ack" and op["body"].get("stage") == "submitted" and not kept.get("through"):
            raise HubError("no answer")
        return real(self, op)
    monkeypatch.setattr(HubClient, "submit_op", submit)
    if read == "never typed":
        pending = goal_delivery.Deliveries.pending
        monkeypatch.setattr(goal_delivery.Deliveries, "pending", lambda box: [
            r for r in pending(box) if "/hal/" not in str(box.path) or kept.get("through")])

    def life(daemons):
        kept["made"] = made = released(team, "do A")
        team.clock.ahead += 130
        chosen = team.op("ann", "goal.revise", {"goal_id": made, "chosen": {"generation": 1, "why": "released"}},
                         expected_revision=1, target={"participant": team.people["hal"].id})
        assert chosen["chosen"] == {"to": "hal", "from": "bob"}
        if read == "never typed":
            team.pass_time(daemons, 120, 20)
        else:
            team.until(lambda: team.handed("hal", f"Collab goal {made}"), "the goal before hal")
        assert goal_cli.run(SimpleNamespace(goal_action="give", goal_id=made, to="ann", reason="", json=False),
                            team.profiles["bob"]) == 0, capsys.readouterr()
        team.until(lambda: team.handed("ann", f"Collab goal {made}"), "the goal before ann")
        kept["through"] = True
        team.pass_time(daemons, 1200, 30)

    team.live_with(life, 400)
    made = kept["made"]
    stops = [text for kind, text in team.typed("hal") if kind == "check"]
    assert len(team.handed("hal", f"Collab goal {made}")) == len(stops) == (0 if read == "never typed" else 1)
    assert all(f'goal {made} is no longer yours: "bob" gave it to somebody else. STOP WORK ON IT' in line for line in stops)
    assert not [kind for kind, _ in team.typed("ann") if kind == "check"] and holders(team, made)[-1] == (team.people["ann"].id, "active")


@pytest.mark.parametrize("comes", ["after the first refusal", "after a person was told", "never"])
def test_a_choice_refused_before_the_hub_has_heard_of_the_setting_is_made_again(choosing, monkeypatch, comes):
    """A person switches it on, and the hub goes by what the machine has PUBLISHED, which is up to 15 s behind. The hub
    refuses here itself; only the publishing is held up. One refusal used up the one choice this goal gets.

    THE ORDER IS SET AND NOT LEFT TO THE CLOCK. The machine publishes every 15 s and chooses every 60, so four times between two choices. Here a minute went by
    at a stroke: both began in the same beat, and where the machine was busy the second choice was at the hub first. Refused for a minute, the
    goal is a person's, and a setting that arrives after that changes nothing: it is given to nobody by itself any more. Never twice, and never without a word."""
    import threading

    from collab.client import capabilities
    from collab.client.daemon_files import read_status
    team, kept, publish, there = choosing, {}, capabilities.publish, threading.Event()  # noqa: F811
    team.here = "session"

    def told():
        # OF A GOAL THAT NOBODY HOLDS. The time of these daemons goes on by a second at each look that this test takes, and on a busy machine it
        # takes many: past half an hour, whoever was given the goal here and says nothing of it is told of as well, and rightly so.
        return [line for n in team.profiles for line in (read_status(team.profiles[n]).get("review") or {}).get("needs_person") or [] if "goal unheld" in line]

    def on_its_way():
        return not team.sent if comes == "after the first refusal" else comes == "never" or not kept.get("a person was told")

    switching = threading.Lock()

    def late(profile, **kw):
        # NOT WHILE IT IS SWITCHED ON: a publishing that had begun before read the new setting on its way out, and the first choice was taken at once.
        with switching:
            on = team.here == "running"
            if on and on_its_way():
                return None                 # still on its way
            answer = publish(profile, **kw)
        if on and profile.name == team.sent[0][0]:
            there.set()
        return answer
    monkeypatch.setattr(capabilities, "publish", late)
    submit = operations.submit

    def in_order(profile, op):
        if "chosen" in op["body"] and team.sent and comes == "after the first refusal":
            there.wait(60)                  # the second choice leaves once the setting is at the hub, however slow that was
        return submit(profile, op)
    monkeypatch.setattr(operations, "submit", in_order)

    def life(daemons):
        kept["made"] = made = goal(team, "bob", "do A")
        team.until(lambda: team.handed("bob", "do A"), "the goal before bob")
        with switching:
            team.here = "running"
        team.op("bob", "goal.release", {"goal_id": made, "revision": 1})
        for _ in range(12):
            rounds(team, daemons, 1)
            kept["a person was told"] = bool(told())
        assert comes == "never" or there.wait(60), "the setting never came to the hub"
        kept["held"] = holders(team, made)
        kept["told"] = told()

    team.live_with(life, 400)
    codes = [code for _, code in team.sent]
    assert codes[0] == "assigning_off" and len({who for who, _ in team.sent}) == 1, team.sent
    if comes != "after the first refusal":
        assert set(codes) == {"assigning_off"} and 2 <= len(codes) <= 3 and len(kept["held"]) == 1 and there.is_set() == (comes != "never"), (codes, kept)
        [line] = kept["told"]
        assert "The hub takes no choice from this machine" in line
        return
    assert codes == ["assigning_off", "recorded"] and kept["told"] == [], (codes, kept["told"])
    new = next(n for n, person in team.people.items() if person.id == kept["held"][-1][0])
    assert new != "bob" and len(team.handed(new, f"Collab goal {kept['made']}")) == 1


def test_what_was_found_before_the_release_and_comes_after_it_takes_the_goal_from_nobody(choosing, monkeypatch):
    """The finding of whoever reviewed its holder lay in an outbox while the holder let it go. Another raised that nobody holds it, and its person was told. Then
    the first one came to the hub, and every listener took that one for whoever looks after it: the line was gone, and the other read «not ours»."""
    from collab.client.daemon_files import read_status
    team, kept = choosing, {}  # noqa: F811
    team.here = "off"

    def lines():
        return [n for n in team.profiles if any("goal unheld" in x for x in (read_status(team.profiles[n]).get("review") or {}).get("needs_person") or [])]

    def life(daemons):
        made = goal(team, "bob", "do A")
        team.until(lambda: team.handed("bob", "do A"), "the goal before bob")
        team.op("bob", "goal.release", {"goal_id": made, "revision": 1})
        for _ in range(12):
            if lines():
                break
            rounds(team, daemons, 1)
        (first,) = kept["first"] = lines()
        evidence, = team.rows("SELECT json_extract(payload, '$.body.op.body.evidence_revision') FROM events WHERE kind='op' AND"
                              " json_extract(payload, '$.body.op.kind')='review.finding'")[-1]
        late = next(n for n in ("ann", "hal") if n != first)
        kept["late"] = team.op(late, "review.finding", {"subject": made, "subject_kind": "goal", "condition": "no_evidence", "evidence_revision": evidence})["result"]
        kept["then"] = []
        for _ in range(18):
            rounds(team, daemons, 1)
            kept["then"].append(lines())

    team.live_with(life, 500)
    assert kept["late"] == "recorded" and all(there == kept["first"] for there in kept["then"]), kept


def _held_back(monkeypatch):
    """What this returns is true: the hub is told of a finding, and no step is taken about it by anybody. Cleared, everything goes on."""
    held, real = {"back": True}, review_followup.FollowUps.round
    monkeypatch.setattr(review_followup.FollowUps, "round", lambda self, now: [] if held else real(self, now))
    return held


@pytest.mark.parametrize("comes", ["before a person was told", "after a person was told", "before it, and nobody remembers who raised it"])
def test_a_reviewer_that_comes_later_takes_no_unheld_goal_from_the_person_who_is_told_of_it(choosing, monkeypatch, comes):
    """WHO NOTICES A GOAL THAT NOBODY HOLDS IS DRAWN among those who review, and one that began to later was drawn before the one that had told the hub. It read
    «not ours», since that one was there still; and that one found the goal no more. NOBODY WAS TOLD ANY MORE, whatever became of the goal, and a line that
    stood in NEEDS YOU was gone. Seen once in a whole run, where a setting that came late to the hub brought such a one."""
    from collab.client import capabilities
    from collab.client.daemon_files import read_status
    from collab.rendezvous import lowest_by_party
    # BOB LETS IT GO, AND RAISES NOTHING: what the one it was with raised itself holds nobody back, and with him as the raiser there was nothing to see.
    team, kept, build = choosing, {"off": {"bob"}}, capabilities.build  # noqa: F811
    team.here = "off"                                       # nobody is chosen here: a goal that nobody holds is a person's

    def built(profile, **facts):
        return {**build(profile, **facts), **({"review": "off"} if profile.name in kept["off"] else {})}
    monkeypatch.setattr(capabilities, "build", built)
    held = _held_back(monkeypatch) if comes.startswith("before") else {}    # the order is set: nobody is told until the other has come
    forgotten = comes.endswith("who raised it")
    if forgotten:                                           # started again, and it lies further back than a start reads
        from collab.client.review_wiring import ReviewWiring
        monkeypatch.setattr(ReviewWiring, "_note_step", lambda self, env: None)

    def told():
        return {n: lines for n in team.profiles
                if (lines := [x for x in (read_status(team.profiles[n]).get("review") or {}).get("needs_person") or [] if "goal unheld" in x])}

    def reviews(who, by):
        """How all of them have it."""
        return all(next((m.reviews for m in (one._review._members or ((),))[0] if m.id == team.people[who].id), None) is by for one in kept["daemons"].values())

    def life(daemons):
        kept["daemons"] = daemons
        made = goal(team, "bob", "do A")
        team.until(lambda: team.handed("bob", "do A"), "the goal before bob")
        ids = {n: team.people[n].id for n in daemons}
        first = next(n for n, one in ids.items() if one == lowest_by_party(sorted(ids.values()), lambda pid: pid, made))
        kept["off"] = {"bob", first}
        team.until(lambda: reviews(first, False) and reviews("bob", False), "everybody has it that these do not review", 90)
        team.op("bob", "goal.release", {"goal_id": made, "revision": 1})
        raised = "SELECT sender_id FROM events WHERE kind='op' AND json_extract(payload, '$.body.op.kind')='review.finding'"
        for _ in range(12):
            if told() if comes.startswith("after") else team.rows(raised):
                break
            rounds(team, daemons, 1)
        kept["raised"], kept["first"], kept["then"] = [ids_[0] for ids_ in team.rows(raised)], first, told()
        kept["off"] = {"bob"} - {first}
        team.until(lambda: reviews(first, True), "everybody has it that this one reviews", 90)
        held.clear()
        rounds(team, daemons, 18)
        kept["told"] = told()

    team.live_with(life, 500)
    (raiser,) = [n for n, person in team.people.items() if person.id == kept["raised"][0]]
    assert raiser not in (kept["first"], "bob") and bool(kept["then"]) == comes.startswith("after"), "that is not the order that this is about"
    # Forgotten, it is the later one's after a quarter of an hour: rather that than nobody's.
    assert list(kept["told"]) == [kept["first"] if forgotten else raiser] and all(len(lines) == 1 for lines in kept["told"].values()), (raiser, kept["first"], kept["told"])


@pytest.mark.parametrize("then", ["it reviews no more", "it goes", "it has told its own person, and reviews no more"])
def test_where_the_one_who_raised_it_does_so_no_more_another_tells_a_person(choosing, monkeypatch, then):
    """STILL PRESENT AND REVIEWING NOBODY, it held the goal back from whoever was drawn in its place, once it had told its own person: that one's line had gone
    with its review, and nobody else had one."""
    from collab.client import capabilities
    from collab.client.daemon_files import read_status
    team, kept, build = choosing, {"off": {"bob"}}, capabilities.build  # noqa: F811 – bob lets it go: see the one above
    team.here = "off"
    after = then.startswith("it has told")
    held = _held_back(monkeypatch) if not after else {}     # the order is set: nobody is told before that one has gone, or it is told first

    def built(profile, **facts):
        return {**build(profile, **facts), **({"review": "off"} if profile.name in kept["off"] else {})}
    monkeypatch.setattr(capabilities, "build", built)
    # Its own listener passes no more either: `tune` at 0.
    from collab.client.review_wiring import ReviewWiring
    tune = ReviewWiring.tune
    monkeypatch.setattr(ReviewWiring, "tune", lambda self, every, now: tune(self, 0 if self.me == kept.get("raiser") and kept.get("name") in kept["off"] else every, now))

    def life(daemons):
        made = goal(team, "bob", "do A")
        team.until(lambda: team.handed("bob", "do A"), "the goal before bob")
        bob = team.people["bob"].id
        team.until(lambda: all(next((m.reviews for m in (one._review._members or ((),))[0] if m.id == bob), None) is False for one in daemons.values()),
                   "everybody has it that bob does not review", 90)
        team.op("bob", "goal.release", {"goal_id": made, "revision": 1})
        raised = "SELECT sender_id FROM events WHERE kind='op' AND json_extract(payload, '$.body.op.kind')='review.finding'"
        for _ in range(12):
            if team.rows(raised):
                break
            rounds(team, daemons, 1)
        kept["raiser"] = team.rows(raised)[0][0]
        kept["name"] = name = next(n for n, person in team.people.items() if person.id == kept["raiser"])
        lines = lambda n: [x for x in (read_status(team.profiles[n]).get("review") or {}).get("needs_person") or [] if "goal unheld" in x]  # noqa: E731
        if after:
            team.until(lambda: lines(name), "its own person told", 60)
        assert [n for n in daemons if lines(n)] == [name] * after, "that is not the order that this is about"
        if then == "it goes":
            team.leave(daemons[name])
        else:
            kept["off"] = {name}                            # and bob reviews, so that somebody does
        others = {n: one for n, one in daemons.items() if n != name}         # and it stays among those that are ended with the story
        rounds(team, others, 1)
        held.clear()
        rounds(team, others, 8)                             # well before the quarter of an hour after which it would be another's anyway
        kept["told"] = [n for n in others if lines(n)]

    team.live_with(life, 500)
    assert len(kept["told"]) == 1 and kept["name"] not in (*kept["told"], "bob"), (kept["name"], kept["told"])
