"""What keeps a goal from being put before its agent, as the hub says it (R3.12 C).

A dependency was stored and read by nothing, and so was `concurrent_goals_per_agent`: a goal was
handed over while the one it depends on was open, and one agent held two at once under a policy
of one. The hub says it in the goal's record and in the answer to the commit; the holder's daemon
acts on it (test_a_goal_is_held_until_what_it_waits_for_is_done).
"""
from __future__ import annotations

import pytest

from collab.server.policy import DEFAULT_SESSION_POLICY
from test_a_promise_says_when_a_goal_is_overdue import _h, _op, _seen, _send, team  # noqa: F401 – fixture

ONE = {"concurrent_goals_per_agent": 1}
DONE = [{"id": "e1", "kind": "commit"}]


@pytest.fixture
def goals(client, team):  # noqa: F811
    made = Goals(client, team)
    made.policy(**ONE)      # one at a time says most of it in the fewest goals; the default has its own test
    return made


class Goals:
    def __init__(self, client, team):  # noqa: F811
        self.client, self.team = client, team

    def send(self, who, kind, body, want=200, **extra):
        r = _send(self.client, self.team[who], _op(kind, body, **extra))
        assert r.status_code == want or want is None and r.status_code != 200, r.text
        return r.json()["operation"] if want == 200 else r.json()["detail"]

    def set(self, to="bob", *deps, want=200, **body):
        return self.send("ann", "goal.set", {"objective": "ship", **({"depends_on": list(deps)} if deps else {}), **body}, want,
                         target={"participant": self.team[to]["id"]})

    def revise(self, goal, revision, want=200, to="", **body):
        return self.send("ann", "goal.revise", {"goal_id": goal, **body}, want, expected_revision=revision,
                         **({"target": {"participant": self.team[to]["id"]}} if to else {}))

    def report(self, goal, who="bob", revision=1):
        return self.send(who, "goal.complete", {"goal_id": goal, "revision": revision, "evidence": DONE})

    def verify(self, goal, result="verified", revision=1):
        return self.send("cal", "goal.verify", {"goal_id": goal, "revision": revision, "result": result})

    def begun(self, goal, who="bob", revision=1):
        self.send(who, "goal.ack", {"goal_id": goal, "revision": revision, "stage": "submitted"})

    def waits(self, goal):
        return [(w["why"], w["goal"]) for w in _seen(self.client, self.team, goal)["waits_for"]]

    def stands(self, **fields):
        self.team["store"].set_policy("shared", set_by="test", body={"policy": {**DEFAULT_SESSION_POLICY, **fields}})

    def policy(self, **limits):
        self.stands(limits={**DEFAULT_SESSION_POLICY["limits"], **limits})


# --- a dependency -------------------------------------------------------------------------------

def test_a_goal_waits_until_the_last_it_depends_on_is_verified(goals):
    a, b = goals.set("bob")["goal_id"], goals.set("cal")["goal_id"]
    made = goals.set("ann", a, b)
    c = made["goal_id"]
    assert [(w["goal"], w["state"]) for w in made["waits_for"]] == [(a, "active"), (b, "active")]
    goals.report(a)
    assert goals.waits(c) == [("dependency", a), ("dependency", b)], "reported is not verified"
    goals.verify(a)
    assert goals.waits(c) == [("dependency", b)]
    goals.report(b, "cal")
    goals.send("bob", "goal.verify", {"goal_id": b, "revision": 1, "result": "verified"})
    assert goals.waits(c) == []
    assert "waits_for" not in goals.set("bob", a), "a goal already verified keeps nobody waiting"


def test_one_that_nothing_can_ever_meet_is_refused_with_which_and_why(goals):
    a = goals.set("bob")["goal_id"]
    assert goals.set("bob", "g_nothere", want=409) == {**goals.set("bob", "g_nothere", want=409), "code": "dependency_missing"}
    assert "g_nothere" in goals.set("bob", a, "g_nothere", want=409)["detail"]
    assert goals.set("bob", "g_me", want=409, goal_id="g_me")["code"] == "dependency_circle"
    b = goals.set("bob", a)["goal_id"]
    c = goals.set("bob", b)["goal_id"]
    round_about = goals.revise(a, 1, 409, depends_on=[c])
    assert round_about["code"] == "dependency_circle" and c in round_about["detail"] and a in round_about["detail"]
    assert _seen(goals.client, goals.team, a)["revision"] == 1, "refused, and revised all the same"
    goals.send("ann", "goal.cancel", {"goal_id": c}, expected_revision=1)
    assert goals.set("bob", c, want=409)["code"] == "dependency_cancelled"


def test_one_cancelled_later_is_still_waited_for_and_its_setter_named(goals):
    a = goals.set("bob")["goal_id"]
    c = goals.set("cal", a)["goal_id"]
    done = goals.send("bob", "goal.cancel", {"goal_id": a}, expected_revision=1)
    assert done["left_waiting"] == [{"goal": c, "setter": goals.team["ann"]["id"], "for": done["goal_id"]}]
    [waits] = _seen(goals.client, goals.team, c)["waits_for"]
    assert (waits["goal"], waits["state"]) == (a, "cancelled"), "let go though what it needed was not done"
    goals.revise(c, 1, objective="without it", depends_on=[])
    assert goals.waits(c) == []


def test_a_dependency_no_goal_could_meet_is_refused_before_the_brief_is_settled(goals):
    made = goals.send("ann", "intake.create", {"text": "x"})["intake_id"]
    ref = {"intake": {"id": made, "revision": 1}}
    goals.send("bob", "intake.claim", ref)
    brief = {**ref, "objective": "o", "acceptance": ["c"]}
    assert goals.send("bob", "intake.ready", {**brief, "depends_on": ["g_nothere"]}, 409)["code"] == "dependency_missing"
    assert goals.send("bob", "intake.ready", brief)["result"] == "ready"


# --- how many at a time -------------------------------------------------------------------------

@pytest.mark.parametrize("over", ["reported", "released", "cancelled", "given on"])
def test_a_holders_next_goal_waits_until_its_open_one_is(goals, over):
    first, made = goals.set("bob")["goal_id"], goals.set("bob")
    second = made["goal_id"]
    assert made["waits_for"] == [{"goal": first, "why": "holder_busy", "holder": goals.team["bob"]["id"]}]
    goals.begun(first)
    goals.send("bob", "goal.progress", {"goal_id": first, "revision": 1, "stage": "working"})
    assert goals.waits(second) == [("holder_busy", first)] and goals.waits(first) == []
    assert "waits_for" not in goals.set("cal"), "somebody else waits for bob's"
    if over == "reported":
        goals.report(first)
    elif over == "cancelled":
        goals.send("ann", "goal.cancel", {"goal_id": first}, expected_revision=1)
    else:
        goals.send("bob", "goal.release", {"goal_id": first, "revision": 1})
        if over == "given on":
            goals.revise(first, 1, to="ann")
    assert goals.waits(second) == []


@pytest.mark.parametrize("stage", ["working", "blocked"])
def test_a_goal_given_on_is_begun_by_nobody_until_its_new_holder_begins_it(goals, stage):
    """It kept its old holder's «working», and was put before an agent that had its number of goals already."""
    open_one, given = goals.set("cal")["goal_id"], goals.set("bob")["goal_id"]
    goals.begun(given)
    goals.send("bob", "goal.progress", {"goal_id": given, "revision": 1, "stage": stage})
    goals.send("bob", "goal.release", {"goal_id": given, "revision": 1})
    assert goals.revise(given, 1, to="cal")["waits_for"][0]["goal"] == open_one
    seen = _seen(goals.client, goals.team, given)
    assert (seen["stage"], seen["begun_at"], seen["place"]["standing"]) == ("", None, "held")
    goals.report(open_one, "cal")
    assert goals.waits(given) == [] and _seen(goals.client, goals.team, given)["place"]["standing"] == "active"


@pytest.mark.parametrize("stage,counts", [("stopped", False), ("finished_anyway", False), ("blocked", True), ("uncertain", True)])
def test_a_goal_its_holder_says_is_stopped_keeps_no_other_waiting(goals, stage, counts):
    """What its daemon refused to hand over is reported stopped: three of those shut out an agent's replacement."""
    first, second = goals.set("bob")["goal_id"], goals.set("bob")["goal_id"]
    goals.send("bob", "goal.progress", {"goal_id": first, "revision": 1, "stage": stage})
    assert goals.waits(second) == ([("holder_busy", first)] if counts else [])
    at = _seen(goals.client, goals.team, second)["place"]
    assert at["standing"] == ("held" if counts else "active")
    goals.send("bob", "goal.progress", {"goal_id": first, "revision": 1, "stage": "working"})
    assert goals.waits(second) == [("holder_busy", first)], "taken up again, it counts again"


def test_a_rejected_report_leaves_it_with_two_for_a_while_and_holds_neither(goals):
    first, second = goals.set("bob")["goal_id"], goals.set("bob")["goal_id"]
    goals.begun(first)
    goals.report(first)
    goals.begun(second)
    goals.verify(first, "rejected")
    assert goals.waits(first) == goals.waits(second) == []
    assert goals.set("bob")["waits_for"], "and a third waits"


def test_they_come_in_the_order_they_were_given_and_one_that_waits_for_another_takes_no_place(goals):
    needed = goals.set("cal")["goal_id"]
    waits_first = goals.set("bob", needed)["goal_id"]
    second, third = goals.set("bob"), goals.set("bob")
    assert "waits_for" not in second and goals.waits(third["goal_id"]) == [("holder_busy", second["goal_id"])]
    goals.begun(second["goal_id"])
    goals.report(needed, "cal")
    goals.send("bob", "goal.verify", {"goal_id": needed, "revision": 1, "result": "verified"})
    assert goals.waits(waits_first) == [("holder_busy", second["goal_id"])]
    goals.report(second["goal_id"])
    assert goals.waits(waits_first) == [] and goals.waits(third["goal_id"]) == [("holder_busy", waits_first)]


def test_the_policy_says_how_many_and_a_change_of_it_counts_at_once(goals):
    first, second, third = (goals.set("bob")["goal_id"] for _ in range(3))
    goals.policy(concurrent_goals_per_agent=2)
    assert [goals.waits(g) for g in (first, second)] == [[], []]
    assert goals.waits(third) == [("holder_busy", first), ("holder_busy", second)]


def test_with_no_policy_set_a_holder_has_three_and_the_fourth_waits_for_them(client, team):  # noqa: F811
    goals = Goals(client, team)
    first, second, third = (goals.set("bob")["goal_id"] for _ in range(3))
    fourth = goals.set("bob")
    assert goals.waits(first) == goals.waits(second) == goals.waits(third) == []
    assert [w["goal"] for w in fourth["waits_for"]] == [first, second, third]
    goals.report(second)
    assert goals.waits(fourth["goal_id"]) == []


def test_the_record_says_which_goal_is_the_active_one_and_in_what_order_the_others_come(goals):
    """An agent has one `/goal`. With several goals before it nothing said which that should be, and two
    readers of the same record would each have worked one out."""
    def order(*ids):
        seen = [_seen(goals.client, goals.team, g)["place"] for g in ids]
        assert len({(p["active"], p["of"]) for p in seen if p}) <= 1, "one record names another goal than the next"
        assert all(p["standing"] != "active" or p["active"] == g for p, g in zip(seen, ids) if p)
        return [(p["standing"], p["n"]) if p else None for p in seen]
    goals.policy(concurrent_goals_per_agent=2)
    needed = goals.set("cal")["goal_id"]
    late = goals.set("bob", needed)["goal_id"]
    a, b, c = (goals.set("bob")["goal_id"] for _ in range(3))
    assert order(a, b, late, c) == [("active", 1), ("ready", 2), ("held", 3), ("held", 4)]
    goals.begun(b)
    assert order(b, a, late, c) == [("active", 1), ("ready", 2), ("held", 3), ("held", 4)], "the one it began, though given later"
    assert [bool(goals.waits(g)) for g in (b, a, late, c)] == [False, False, True, True], "the record says two things"
    goals.begun(a)
    goals.send("bob", "goal.progress", {"goal_id": a, "revision": 1, "stage": "working"})
    goals.revise(b, 1, objective="more")
    assert order(b, a) == [("active", 1), ("ready", 2)], "another goal's news took its place"
    goals.send("bob", "goal.progress", {"goal_id": b, "revision": 2, "stage": "blocked"})
    assert order(b, a) == [("ready", 1), ("active", 2)], "one that is blocked let nobody by"
    listed = goals.client.get("/ext/collab/v1/goals", headers=_h(goals.team["bob"]["token"])).json()["goals"]
    assert {g["id"]: g["place"] for g in listed} == {
        g: _seen(goals.client, goals.team, g)["place"] for g in (needed, late, a, b, c)}, "the list says otherwise"
    goals.report(a)
    assert order(a) == [None] and order(b, late, c)[0] == ("ready", 1)
    assert {(p["standing"], p["n"]) for p in (_seen(goals.client, goals.team, g)["place"] for g in (late, c))} == {("active", 2), ("held", 3)}
    goals.send("bob", "goal.release", {"goal_id": b, "revision": 2})
    assert order(b) == [None]


def brought_in(goals, who, by, own=False, asked=""):
    """`who` came in by a launch that `by`'s machine carried out, for `asked` or for itself, as the hub records it."""
    store, table = goals.team["store"], "launched_by_host" if own else "launched"
    with store._lock:
        columns = [c[1] for c in store._db.execute(f"PRAGMA table_info({table})")]
        values = {"participant_id": goals.team[who]["id"], "op_id": "op_x", "asked_by": goals.team[asked or by]["id"],
                  "executor_id": goals.team[by]["id"], "machine_id": "m", "at": 1.0}
        store._db.execute(f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})", [values[c] for c in columns])
        store._db.commit()


@pytest.mark.parametrize("limit", [3, 1])
@pytest.mark.parametrize("own", [False, True], ids=["a guest's agent", "the host's own"])
@pytest.mark.parametrize("begun", [False, True])
def test_strangers_goals_never_keep_an_agent_from_its_own_partys_and_one_goes_past_the_number(goals, limit, own, begun):
    """bob made three requests, settled them and gave them to cal; what cal's own user set then waited (review R23-3)."""
    goals.policy(concurrent_goals_per_agent=limit)
    brought_in(goals, "cal", "ann", own)
    to_cal = {"target": {"participant": goals.team["cal"]["id"]}}

    def give(who):
        return goals.send(who, "goal.set", {"objective": "x"}, **to_cal)["goal_id"]
    theirs = [give("bob") for _ in range(limit)]
    if begun:
        [goals.begun(g, "cal") for g in theirs]
    first, second, stranger = give("ann"), give("ann"), give("bob")
    assert goals.waits(first) == [], "waited for a stranger's"
    assert goals.waits(second) == [("holder_busy", first)], "a second limit, and behind the wrong goals"
    assert goals.waits(stranger) == [("holder_busy", g) for g in theirs]
    # WHAT IS HELD AND WHAT IS CALLED READY are one count.
    for goal in (*theirs, first, second, stranger):
        assert (_seen(goals.client, goals.team, goal)["place"]["standing"] == "held") == bool(goals.waits(goal))
    goals.report(theirs[0], "cal")
    # ANN'S OWN FILL THE NUMBER where it is one; else her second is now the one past it. Never the stranger's.
    assert goals.waits(second) == ([("holder_busy", first)] if limit == 1 else []) and goals.waits(stranger) != []


def test_whose_goal_goes_ahead_is_by_who_asked_for_an_agent_and_not_by_whose_machine_it_runs_on(goals):
    """ann had an agent, bob, started on cal's machine: what it set for cal went past everybody's as cal's own (R25-8)."""
    brought_in(goals, "bob", "cal", asked="ann")

    def give(who, to):
        return goals.send(who, "goal.set", {"objective": "x"}, target={"participant": goals.team[to]["id"]})["goal_id"]
    first = give("ann", "cal")
    assert goals.waits(give("bob", "cal")) == [("holder_busy", first)], "went ahead as cal's own"
    assert goals.waits(give("cal", "cal")) == [], "cal's own"
    # AND ON THE AGENT ITSELF: whoever asked for it is its user, and cal only lends the machine.
    first = give("cal", "bob")
    assert goals.waits(give("ann", "bob")) == [] and goals.waits(give("cal", "bob")) == [("holder_busy", first)]


def test_a_part_is_whose_the_whole_is_and_not_whose_who_cut_it(goals):
    """A stranger's goal that its holder cut into parts for itself went ahead of others' as the holder's own."""
    brought_in(goals, "cal", "ann")
    first = goals.send("bob", "goal.set", {"objective": "x"}, target={"participant": goals.team["cal"]["id"]})["goal_id"]
    goals.begun(first, "cal")
    whole = goals.send("bob", "goal.set", {"objective": "y"}, target={"participant": goals.team["cal"]["id"]})["goal_id"]
    parts = goals.send("cal", "goal.split", {"goal_id": whole, "parts": [
        {"part": p, "objective": p, "acceptance": ["ok"], "to": goals.team["cal"]["id"]} for p in "ab"]}, expected_revision=1)["parts"]
    assert all([w["goal"] for w in p["waits_for"]] == [first] for p in parts), parts


@pytest.mark.parametrize("limit", [3, 1])
def test_a_strangers_goal_waits_for_a_bounded_number_of_the_partys(goals, limit):
    """One stranger's goal takes long, and the party keeps its own coming: a second stranger's still waited after 25 of
    them, though it was older than all but two (review R25-9). With ONE place it waits for the first stranger's."""
    goals.policy(concurrent_goals_per_agent=limit)
    brought_in(goals, "cal", "ann")

    def give(who):
        return goals.send(who, "goal.set", {"objective": "x"}, target={"participant": goals.team["cal"]["id"]})["goal_id"]

    def begin(*those):
        for goal in those:
            if not goals.waits(goal):
                goals.begun(goal, "cal")
                begun.append(goal)
    begun, long = [], give("bob")
    begin(long)
    ours = [give("ann") for _ in range(limit)]
    begin(*ours)
    stranger, passed = give("bob"), 0
    while goals.waits(stranger) and passed < 8:
        ours.append(give("ann"))
        done = next(g for g in ours if g in begun)
        ours.remove(done)
        goals.report(done, "cal")
        # THE STRANGER'S IS ASKED ABOUT LAST: whichever its daemon asks first, one of them is let go.
        before = len(begun)
        begin(*[g for g in ours if g not in begun], stranger)
        passed += len([g for g in begun[before:] if g != stranger])
        assert len([g for g in (long, stranger, *ours) if g in begun]) <= limit + 1, "more at once than was allowed before"
    if limit == 1:
        assert goals.waits(stranger) == [("holder_busy", long)], "behind the party's too"
        goals.report(long, "cal")
        assert goals.waits(stranger) == []
        return
    assert stranger in begun and passed <= 4, passed
    # AND THE PARTY WAITS FOR NO STRANGER because of it: only behind its own.
    late = give("ann")
    assert all(one not in (long, stranger) for _, one in goals.waits(late))


def test_a_number_that_went_down_keeps_the_partys_goal_from_nobody(goals):
    goals.policy(concurrent_goals_per_agent=3)
    brought_in(goals, "cal", "ann")
    to_cal = {"target": {"participant": goals.team["cal"]["id"]}}
    theirs = [goals.send("bob", "goal.set", {"objective": "x"}, **to_cal)["goal_id"] for _ in range(3)]
    [goals.begun(g, "cal") for g in theirs]
    goals.policy(concurrent_goals_per_agent=1)
    ours = [goals.send("ann", "goal.set", {"objective": "x"}, **to_cal)["goal_id"] for _ in range(2)]
    assert goals.waits(ours[0]) == [] and goals.waits(ours[1]) == [("holder_busy", ours[0])]


def test_agents_joined_by_hand_are_strangers_to_each_other_and_share_the_number(goals):
    """The hub knows a party by its launches alone: here the rule does nothing, and three stay three."""
    goals.policy(concurrent_goals_per_agent=3)
    to_cal = {"target": {"participant": goals.team["cal"]["id"]}}
    theirs = [goals.send(who, "goal.set", {"objective": "x"}, **to_cal)["goal_id"] for who in ("bob", "bob", "bob", "ann")]
    assert [bool(goals.waits(g)) for g in theirs] == [False, False, False, True]


@pytest.mark.parametrize("late", ["stored", "submitted"])
@pytest.mark.parametrize("said", ["submitted", "started", "working", "blocked", "stopped", "uncertain"])
def test_a_receipt_that_comes_late_takes_nothing_back(goals, said, late):
    """The listener's waited in the outbox, and the agent's own report went at once. A blocked goal was one that nobody
    had begun, and what its holder waited for was asked about no more."""
    goal = goals.set("bob")["goal_id"]
    goals.send("bob", "goal.ack" if said == "submitted" else "goal.progress", {"goal_id": goal, "revision": 1, "stage": said})
    goals.send("bob", "goal.ack", {"goal_id": goal, "revision": 1, "stage": late})
    # TYPED A SECOND TIME, one that was refused at delivery or is uncertain IS submitted again.
    again = late == "submitted" and said in ("stopped", "uncertain")
    assert _seen(goals.client, goals.team, goal)["stage"] == ("submitted" if again else said)


def test_a_receipt_counts_for_a_new_revision_and_for_a_new_holder(goals):
    goal = goals.set("bob")["goal_id"]
    goals.begun(goal)
    goals.send("bob", "goal.progress", {"goal_id": goal, "revision": 1, "stage": "working"})
    goals.revise(goal, 1, objective="more")
    for stage in ("stored", "submitted"):
        goals.send("bob", "goal.ack", {"goal_id": goal, "revision": 2, "stage": stage})
        assert _seen(goals.client, goals.team, goal)["stage"] == stage
    goals.send("bob", "goal.release", {"goal_id": goal, "revision": 2})
    goals.revise(goal, 2, to="cal")
    goals.send("cal", "goal.ack", {"goal_id": goal, "revision": 3, "stage": "stored"})
    assert _seen(goals.client, goals.team, goal)["stage"] == "stored"


def test_a_goal_that_was_begun_is_never_held_again(goals):
    first, second = goals.set("bob")["goal_id"], goals.set("bob")["goal_id"]
    goals.begun(second)                                     # a daemon that does not ask
    assert goals.waits(second) == [] and goals.waits(first) == [("holder_busy", second)]
    goals.revise(second, 1, objective="more")
    assert goals.waits(second) == [], "its holder is at work on it"


def test_a_held_goal_is_nobodys_stall_and_its_time_begins_when_it_is_put_before_its_agent(goals):
    """Held for hours, and then its holder asked at once why nothing moves."""
    from collab.client import checkpoints as C
    first, second = goals.set("bob")["goal_id"], goals.set("bob")["goal_id"]
    with goals.team["store"]._lock:
        goals.team["store"]._db.execute("UPDATE goal_revisions SET created_at = created_at - 7200")
        goals.team["store"]._db.commit()

    def judged(goal, after=0.0):
        import time
        seen = _seen(goals.client, goals.team, goal)
        return C.classify(seen, now=time.time() + after, reachable=True).kind
    assert (judged(first), judged(second)) == (C.STALLED, C.WAITING) and C.WAITING not in C.NEEDS_A_LOOK
    goals.begun(first)
    goals.report(first)
    goals.begun(second)
    assert judged(second) == C.PROGRESSING and judged(second, 16 * 60) == C.STALLED
    goals.begun(second)
    goals.send("bob", "goal.progress", {"goal_id": second, "revision": 1, "stage": "working"})
    assert judged(second, 16 * 60) == C.STALLED, "«working» once more began its time again"


def test_the_event_carries_what_the_daemons_and_dashboards_act_on(goals):
    """The answer had it and the event had not, so nobody but the sender knew."""
    from test_a_promise_says_when_a_goal_is_overdue import _h
    a = goals.set("bob")["goal_id"]
    b = goals.set("cal", a)["goal_id"]
    goals.report(a)
    goals.verify(a, "rejected")
    goals.send("bob", "goal.cancel", {"goal_id": a}, expected_revision=1)
    events = goals.client.get("/ext/collab/v1/history?limit=50", headers=_h(goals.team["cal"]["token"])).json()["events"]
    said = {(e["body"]["op"]["kind"], e["body"]["outcome"]["goal_id"]): e["body"]["outcome"] for e in events if e["kind"] == "op"}
    assert said["goal.set", b]["waits_for"] == [{"goal": a, "why": "dependency", "state": "active"}]
    assert said["goal.verify", a]["sent_back"] == {"times": 1, "allowed": 1}
    assert said["goal.cancel", a]["left_waiting"] == [{"goal": b, "setter": goals.team["ann"]["id"], "for": a}]


# --- past the policy, a person ------------------------------------------------------------------

def test_a_goal_given_on_past_the_policys_number_goes_through_and_says_so(goals):
    goals.policy(reassignments_per_task=1)
    goal, holder = goals.set("bob")["goal_id"], "bob"
    for revision, to in enumerate(("cal", "ann"), 1):
        goals.send(holder, "goal.release", {"goal_id": goal, "revision": revision})
        given = goals.revise(goal, revision, to=to)
        assert given["result"] == "committed"
        assert given.get("reassigned") == ({"times": 2, "allowed": 1} if revision == 2 else None)
        holder = to


def test_a_rejection_says_how_many_and_how_many_are_allowed_and_refuses_nothing(goals):
    goal = goals.set("bob")["goal_id"]
    for n in (1, 2, 3):
        goals.report(goal)
        assert goals.verify(goal, "rejected")["sent_back"] == {"times": n, "allowed": 1}
    goals.report(goal)
    assert "sent_back" not in goals.verify(goal)


def test_a_dependency_is_looked_into_once_however_many_wait_for_it(goals):
    """INSIDE THE COMMIT. Of 1,000 goals with 32
    dependencies each and 8 KB of words, each was read for every one that waits for it and all were held together:
    0.27 s and +248 MiB resident for one goal.set; read once and let go, 0.014 s and nothing measurable."""
    import json
    import tracemalloc

    from collab.server import goals as G
    db, columns = goals.team["store"]._db, ("goal_id", "revision", "state", "record", "author_id", "updated_at")
    with goals.team["store"]._lock:
        for n in range(1000):
            record = {"objective": "x" * 8000, "depends_on": [f"g_{k}" for k in range(max(0, n - 32), n)]}
            db.execute(f"INSERT INTO goals ({', '.join(columns)}) VALUES (?,1,'active',?,'p_x',1)", (f"g_{n}", json.dumps(record)))
        reads = []
        db.set_trace_callback(lambda sql: reads.append(sql) if "FROM goals" in sql else None)
        tracemalloc.start()
        try:
            G.check_dependencies(db, "g_new", ["g_999", "g_999"])
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
            db.set_trace_callback(None)
        with pytest.raises(G.Refused) as circle:
            G.check_dependencies(db, "g_0", ["g_999"])
        db.rollback()
    print(f"\n{len(reads)} reads, {peak / 2**20:.2f} MiB at most")
    assert len(reads) == 1001 and peak < 2 * 2**20
    assert circle.value.detail["code"] == "dependency_circle" and "g_999 already waits for g_0" in circle.value.detail["detail"]
