"""`goal.split` at the hub (R3.12 D): an agent cuts a goal it holds into parts, by one operation and no model.

Each part is a goal of its own that names the goal, and the revision of it, that it was cut from.
"""
from __future__ import annotations

import threading
import time

import pytest

from test_a_goal_says_what_it_waits_for import Goals
from test_a_promise_says_when_a_goal_is_overdue import _h, _op, _seen, _send, team  # noqa: F401 – fixture


@pytest.fixture
def goals(client, team):  # noqa: F811
    return Parts(client, team)


def part(name, *after, to="", **more):
    return {"part": name, "objective": f"do {name}", "acceptance": [f"{name} passes"], **({"after": list(after)} if after else {}),
            **({"to": to} if to else {}), **more}


class Parts(Goals):
    def split(self, goal, *parts, want=200, who="bob", revision=1):
        parts = [{**p, **({"to": self.team[p["to"]]["id"]} if p.get("to") in self.team else {})} for p in parts]
        done = self.send(who, "goal.split", {"goal_id": goal, "parts": parts}, want, expected_revision=revision)
        return {p["part"]: p for p in done["parts"]} if want == 200 else done

    def seen(self, goal):
        return _seen(self.client, self.team, goal)

    def done(self, goal, who, by, revision=1):
        self.send(who, "goal.complete", {"goal_id": goal, "revision": revision, "evidence": [{"id": f"e{goal}", "kind": "test"}]})
        self.send(by, "goal.verify", {"goal_id": goal, "revision": revision, "result": "verified"})


def test_each_part_is_a_goal_that_names_what_it_was_cut_from_and_everybody_reads_it(goals):
    whole = goals.set("bob")["goal_id"]
    parts = goals.split(whole, part("ui", "db", to="cal"), part("db", to="ann", subagents=True))
    assert {k: (p["did"], p["revision"], p["to"]) for k, p in parts.items()} == {
        "db": ("made", 1, goals.team["ann"]["id"]), "ui": ("made", 1, goals.team["cal"]["id"])}
    db, ui = goals.seen(parts["db"]["goal_id"]), goals.seen(parts["ui"]["goal_id"])
    assert db["part_of"] == {"goal": whole, "part": "db", "revision": 1} and db["subagents"] is True and db["parts"] is None
    assert (ui["objective"], ui["acceptance"], ui["assignment"]["assignee"]) == ("do ui", ["ui passes"], goals.team["cal"]["id"])
    assert ui["waits_for"] == parts["ui"]["waits_for"] == [{"goal": db["id"], "why": "dependency", "state": "active"}]
    seen = goals.seen(whole)
    assert [(p["part"], p["goal"], p["state"]) for p in seen["parts"]] == [("db", db["id"], "active"), ("ui", ui["id"], "active")]
    listed = goals.client.get("/ext/collab/v1/goals", headers=_h(goals.team["ann"]["token"])).json()["goals"]
    assert {g["id"] for g in listed} == {whole, db["id"], ui["id"]}


def test_of_many_splits_of_one_revision_one_is_made_and_all_of_it(goals):
    whole, answers, start = goals.set("bob")["goal_id"], [], threading.Barrier(6)

    def go(n):
        op = _op("goal.split", {"goal_id": whole, "parts": [part("a"), part(f"b{n}")]}, expected_revision=1)
        start.wait()
        r = _send(goals.client, goals.team["bob"], op)
        answers.append("split" if r.status_code == 200 else r.json()["detail"]["code"])
    threads = [threading.Thread(target=go, args=(n,)) for n in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(answers) == ["already_split"] * 5 + ["split"] and len(goals.seen(whole)["parts"]) == 2


@pytest.mark.parametrize("code,parts", [
    ("bad_parts", [part("a")]), ("bad_parts", [part("a"), part("a")]), ("bad_parts", [part("a"), {**part("b"), "acceptance": []}]),
    ("dependency_circle", [part("a", "b"), part("b", "a")]), ("dependency_circle", [part("a", "a"), part("b")]),
    ("dependency_missing", [part("a", "g_nothere"), part("b")]), ("unknown_target", [part("a"), {**part("b"), "to": "p_nobody"}])])
def test_a_split_that_could_not_be_done_makes_nothing_at_all(goals, code, parts):
    whole = goals.set("bob")["goal_id"]
    refused = goals.split(whole, *parts, want=None)
    assert refused["code"] == code and goals.seen(whole)["parts"] is None
    assert goals.team["store"]._db.execute("SELECT COUNT(*) FROM goals").fetchone()[0] == 1


def test_no_part_waits_for_the_whole_nor_for_what_waits_for_it(goals):
    """The whole is done after its parts: they would wait for each other for good."""
    whole = goals.set("bob")["goal_id"]
    after_it = goals.set("cal", whole)["goal_id"]
    for wrong in (whole, after_it):
        assert goals.split(whole, part("a", wrong), part("b"), want=409)["code"] == "dependency_circle"


def test_no_revision_makes_a_whole_and_its_parts_wait_for_each_other(goals):
    """Refused in a split and made by a revision: held for good, and nobody was told (review R25-1)."""
    whole = goals.set("bob")["goal_id"]
    parts = goals.split(whole, part("a", to="ann"), part("b", "a", to="cal"))
    a, b = parts["a"]["goal_id"], parts["b"]["goal_id"]
    after_it = goals.set("cal", whole)["goal_id"]
    for goal, needs in ((a, whole), (whole, a), (a, after_it), (whole, b), (a, b)):
        refused = goals.revise(goal, 1, 409, depends_on=[needs])
        assert refused["code"] == "dependency_circle" and goal in refused["detail"] and needs in refused["detail"], refused
    assert goals.send("ann", "goal.set", {"objective": "x", "depends_on": [a]}, target={"participant": goals.team["cal"]["id"]})
    # WHAT CAN BE MET IS NOT REFUSED: something outside, and a part that is verified, which nothing waits for any more.
    outside = goals.set("cal")["goal_id"]
    goals.revise(whole, 1, depends_on=[outside])
    # A PART WAITS FOR WHAT ITS WHOLE WAITS FOR, though neither says it: outside would wait for b, and b for outside.
    assert goals.revise(outside, 1, 409, depends_on=[b])["code"] == "dependency_circle"
    goals.done(a, "ann", "cal")
    goals.revise(whole, 2, depends_on=[outside, a])
    assert goals.seen(whole)["revision"] == 3


def test_no_split_closes_a_circle_through_a_goal_outside(goals):
    """a is there already, and something else waits for it; split again, a (or what a waits for) would wait for that."""
    whole = goals.set("bob")["goal_id"]
    a = goals.split(whole, part("a", to="ann"), part("b", to="cal"))["a"]["goal_id"]
    outside = goals.set("cal", a)["goal_id"]
    goals.revise(whole, 1, objective="ship more")
    for wrong in ((part("a", outside), part("b")), (part("a", "b"), part("b", outside))):
        assert goals.split(whole, *wrong, revision=2, want=409)["code"] == "dependency_circle"
    assert (goals.seen(a)["revision"], goals.seen(a)["part_of"]["revision"]) == (1, 1), "refused, and half of it was made"
    assert goals.split(whole, part("a"), part("b", outside), revision=2)["b"]["did"] == "changed"


def test_no_part_waits_for_one_that_the_same_split_drops(goals):
    """Looked at before the split it is still there, and held for good after it."""
    whole = goals.set("bob")["goal_id"]
    b = goals.split(whole, part("a", to="ann"), part("b", to="cal"))["b"]["goal_id"]
    goals.revise(whole, 1, objective="ship more")
    refused = goals.split(whole, part("a"), part("c", b), revision=2, want=409)
    assert refused["code"] == "dependency_cancelled" and b in refused["detail"]
    assert goals.seen(b)["state"] == "active" and len(goals.seen(whole)["parts"]) == 2, "refused, and b was dropped all the same"


def test_it_is_split_by_its_holder_or_the_handler_of_its_request_and_by_nobody_else(goals):
    made = goals.send("ann", "intake.create", {"text": "x"})["intake_id"]
    ref, brief = {"intake": {"id": made, "revision": 1}}, {"objective": "o", "acceptance": ["c"]}
    goals.send("cal", "intake.claim", ref)
    goals.send("cal", "intake.ready", {**ref, **brief})
    whole = goals.send("cal", "goal.set", brief, **ref, target={"participant": goals.team["bob"]["id"]})["goal_id"]
    assert goals.split(whole, part("a"), part("b"), who="ann", want=403)["code"] == "not_yours_to_split"
    parts = goals.split(whole, part("a"), part("b"), who="cal")
    # SETTLED FROM THE SAME REQUEST: a goal's holder reads there what was asked.
    assert goals.seen(parts["a"]["goal_id"])["intake"] == {"id": made, "revision": 1}
    assert goals.split(parts["a"]["goal_id"], part("x"), part("y"), want=409)["code"] == "part_of_another"


def test_new_words_for_the_whole_hold_back_what_nobody_began_until_it_is_split_again(goals):
    whole = goals.set("bob")["goal_id"]
    first = goals.split(whole, part("a", to="ann"), part("b", to="cal"), part("c"), part("d", to="cal"))
    ids = {k: p["goal_id"] for k, p in first.items()}
    goals.begun(ids["a"], "ann")
    goals.revise(whole, 1, objective="ship more")
    assert goals.waits(ids["b"]) == [("parent_moved", whole)] and goals.waits(ids["a"]) == [], "work under way was stopped"
    again = goals.split(whole, part("a", to="ann"), {**part("b"), "objective": "do b otherwise"}, part("d"), part("e", "a"), revision=2)
    assert {k: (p["did"], p["goal_id"] == ids.get(k)) for k, p in again.items()} == {
        "a": ("kept", True), "b": ("changed", True), "d": ("kept", True), "e": ("made", False), "c": ("cancelled", True)}
    b = goals.seen(ids["b"])
    assert (b["objective"], b["revision"], b["assignment"]["assignee"], b["waits_for"]) == ("do b otherwise", 2, goals.team["cal"]["id"], [])
    assert goals.seen(ids["c"])["state"] == "cancelled" and goals.seen(ids["a"])["part_of"]["revision"] == 2
    assert goals.split(whole, part("a"), part("z"), want=409, revision=2)["code"] == "already_split"
    assert goals.split(whole, part("a"), part("z"), want=409, revision=1)["code"] == "stale_revision"


def test_a_whole_that_only_changes_hands_moves_none_of_its_parts(goals):
    whole = goals.set("bob")["goal_id"]
    a = goals.split(whole, part("a", to="ann"), part("b"))["a"]["goal_id"]
    goals.send("bob", "goal.release", {"goal_id": whole, "revision": 1})
    goals.revise(whole, 1, to="cal")
    assert goals.waits(a) == [] and goals.seen(a)["part_of"]["revision"] == 2


def test_a_verified_part_is_not_taken_back_and_other_words_under_its_key_are_a_new_goal(goals):
    whole = goals.set("bob")["goal_id"]
    a = goals.split(whole, part("a", to="ann"), part("b", to="ann"))["a"]["goal_id"]
    goals.done(a, "ann", "cal")
    goals.revise(whole, 1, objective="ship more")
    again = goals.split(whole, {**part("a"), "objective": "and that too"}, part("b"), revision=2)
    assert again["a"]["did"] == "made" and again["a"]["goal_id"] != a and goals.seen(a)["state"] == "verified"


def test_with_a_verified_part_no_longer_named_one_revision_is_still_split_once(goals):
    """That part stays at the revision it was cut from, and every further split of the new one was made: its holder and
    whoever handled its request undid each other's parts, begun ones too (review R25-2)."""
    whole = asked(goals)
    a = goals.split(whole, part("a", to="ann"), part("b", to="ann"), who="cal")["a"]["goal_id"]
    goals.done(a, "ann", "bob")
    goals.revise(whole, 1, objective="ship more")
    made = goals.split(whole, part("b"), part("c", to="ann"), revision=2, who="cal")
    assert (made["b"]["did"], made["c"]["did"]) == ("kept", "made")
    for who in ("bob", "cal"):
        assert goals.split(whole, part("d"), part("e"), revision=2, want=409, who=who)["code"] == "already_split"
    assert goals.seen(made["c"]["goal_id"])["state"] == "active"


def test_a_part_that_was_let_go_is_given_with_its_new_words_to_whom_the_second_split_names(goals):
    whole = goals.set("bob")["goal_id"]
    first = goals.split(whole, part("a"), part("c", to="cal"))
    goals.send("cal", "goal.release", {"goal_id": first["c"]["goal_id"], "revision": 1})
    goals.revise(whole, 1, objective="ship more")
    again = goals.split(whole, part("a", to="ann"), {**part("c", to="ann"), "objective": "do c otherwise"}, revision=2)
    ann = goals.team["ann"]["id"]
    assert {k: (p["did"], p["revision"], p["to"]) for k, p in again.items()} == {"a": ("given", 2, ann), "c": ("given", 2, ann)}
    seen = goals.seen(again["c"]["goal_id"])
    assert (seen["assignment"]["assignee"], seen["assignment"]["generation"], seen["objective"]) == (ann, 2, "do c otherwise")


def test_the_whole_is_reported_when_no_part_is_open_and_then_verified_as_one(goals):
    whole = goals.set("bob")["goal_id"]
    parts = goals.split(whole, part("a", to="ann"), part("b", to="cal"))
    report = {"goal_id": whole, "revision": 1, "evidence": [{"id": "e", "kind": "test"}]}
    refused = goals.send("bob", "goal.complete", report, 409)
    assert refused["code"] == "parts_open" and parts["a"]["goal_id"] in refused["detail"]
    goals.done(parts["a"]["goal_id"], "ann", "cal")
    assert goals.send("bob", "goal.complete", report, 409)["code"] == "parts_open"
    goals.send("ann", "goal.cancel", {"goal_id": parts["b"]["goal_id"]}, expected_revision=1)
    goals.send("bob", "goal.complete", report)
    assert goals.verify(whole)["result"] == "verified"


def test_cancelled_it_takes_its_open_parts_with_it_and_leaves_what_was_done(goals):
    whole = goals.set("bob")["goal_id"]
    parts = goals.split(whole, part("a", to="ann"), part("b", to="cal"), part("c", to="cal"))
    goals.done(parts["a"]["goal_id"], "ann", "cal")
    goals.begun(parts["b"]["goal_id"], "cal")
    goals.send("cal", "goal.progress", {"goal_id": parts["b"]["goal_id"], "revision": 1, "stage": "working"})
    ended = goals.send("ann", "goal.cancel", {"goal_id": whole}, expected_revision=1)
    assert {(p["goal_id"], p["revision"], p["did"]) for p in ended["parts"]} == {(parts[k]["goal_id"], 2, "cancelled") for k in "bc"}
    # IN THE STORED EVENT TOO, which is what the holders' daemons and everybody's feed are made of.
    import json
    from collab.protocol import op_line
    [event] = [json.loads(r[0]) for r in goals.team["store"]._db.execute("SELECT payload FROM events WHERE kind='op'") if '"goal.cancel"' in r[0]]
    assert all(parts[k]["goal_id"] in op_line(event["body"]) for k in "bc") and parts["a"]["goal_id"] not in op_line(event["body"])
    assert [goals.seen(parts[k]["goal_id"])["state"] for k in "abc"] == ["verified", "cancelled", "cancelled"]
    assert goals.seen(parts["b"]["goal_id"])["assignment"]["state"] == "unresolved", "work under way is not undone by a record"


def test_a_goal_in_parts_takes_none_of_its_holders_places_and_its_parts_do(goals):
    goals.policy(concurrent_goals_per_agent=1)
    whole = goals.set("bob")["goal_id"]
    goals.begun(whole)
    waiting = goals.set("bob")["goal_id"]
    assert goals.waits(waiting) == [("holder_busy", whole)]
    a = goals.split(whole, part("a", to="cal"), part("b", to="cal"))
    assert goals.waits(waiting) == [] and goals.seen(waiting)["place"]["standing"] == "active"
    assert goals.waits(a["b"]["goal_id"]) == [("holder_busy", a["a"]["goal_id"])]


def asked(goals, handler="bob", to="cal"):
    """A goal of ann's request that `handler` settled and gave to somebody else: so the handler may cut it too."""
    made = goals.send("ann", "intake.create", {"text": "x"})["intake_id"]
    ref, brief = {"intake": {"id": made, "revision": 1}}, {"objective": "o", "acceptance": ["c"]}
    goals.send(handler, "intake.claim", ref)
    goals.send(handler, "intake.ready", {**ref, **brief})
    return goals.send(handler, "goal.set", brief, **ref, target={"participant": goals.team[to]["id"]})["goal_id"]


@pytest.mark.parametrize("typed_first", [True, False], ids=["cut when its agent has it", "cut before that"])
def test_nobody_empties_another_agents_places_by_cutting_what_it_holds(goals, typed_first):
    """bob gave cal twelve goals one after another and cut each for himself: none was held, none was finished, and cal
    had no place taken (review R25-3). Cut before it was typed it is typed all the same, so that is no way round."""
    wholes = [asked(goals) for _ in range(6)]
    for whole in wholes:
        if typed_first and not goals.waits(whole):
            goals.begun(whole, "cal")
        goals.split(whole, part("a", to="bob"), part("b", to="bob"))
    assert [bool(goals.waits(g)) for g in wholes] == [False] * 3 + [True] * 3
    goals.send("cal", "goal.release", {"goal_id": wholes[0], "revision": 1})
    assert goals.waits(wholes[3]) == [], "its holder may always let one go"
    # ITS HOLDER'S OWN CUT frees the place, as before: it is cal who says that others do it.
    goals.split(asked(goals), part("a", to="bob"), part("b", to="bob"), who="cal")
    taken = [goals.seen(g)["place"]["standing"] for g in wholes[1:3]]
    assert "active" not in taken, "there is nothing for cal to do on a goal that is in parts"


def test_a_part_never_waits_behind_its_own_whole_nor_what_the_part_waits_for(goals):
    """With one place, and the whole in it: the whole waits for its parts, and they would have waited for its place."""
    goals.policy(concurrent_goals_per_agent=1)
    whole = asked(goals)
    goals.begun(whole, "cal")
    first, other = (goals.set("cal")["goal_id"] for _ in range(2))
    assert goals.waits(first) == [("holder_busy", whole)]
    parts = goals.split(whole, part("a", first, to="cal"), part("b", to="cal"))
    a, b = (parts[k]["goal_id"] for k in "ab")
    assert (goals.waits(first), goals.waits(b), goals.waits(other)) == ([], [("holder_busy", first)], [("holder_busy", whole), ("holder_busy", first)][:1])
    for goal, then in ((first, a), (a, b), (b, None)):
        goals.begun(goal, "cal")
        goals.done(goal, "cal", "ann")
        assert then is None or goals.waits(then) == [], "held for good"
    goals.done(whole, "cal", "ann")
    assert goals.waits(other) == []


def test_what_the_whole_waits_for_its_parts_wait_for_too(goals):
    needed = goals.set("cal")["goal_id"]
    whole = goals.set("bob", needed)["goal_id"]
    a = goals.split(whole, part("a", to="ann"), part("b"))["a"]["goal_id"]
    assert goals.waits(a) == [("dependency", needed)]


def test_a_part_that_nobody_was_named_for_is_not_the_sessions_goal(goals):
    """A goal set for nobody is the session's, and it has one at a time."""
    whole = goals.set("bob")["goal_id"]
    goals.split(whole, part("a"), part("b"))
    assert goals.send("ann", "goal.set", {"objective": "the session's own"})["result"] == "committed"


def test_a_split_waits_for_a_pause_to_end(goals):
    whole = goals.set("bob")["goal_id"]
    goals.stands(paused=True)
    assert goals.split(whole, part("a"), part("b"), want=409)["code"] == "paused"


def test_the_largest_split_beside_a_thousand_goals_is_cheap(goals):
    """16 parts that each wait for 32 others: once for each edge, that was 0.27 s and 248 MiB (hub finding G-1)."""
    import json
    import resource
    store, whole = goals.team["store"], goals.set("bob")["goal_id"]
    with store._lock:
        for n in range(1000):
            record = {"objective": "x" * 2000, "acceptance": ["c"], "depends_on": [f"g_o{m}" for m in range(max(0, n - 32), n)]}
            store._db.execute("INSERT INTO goals (goal_id, revision, state, record, author_id, updated_at) VALUES (?,1,'active',?,'p',?)",
                              (f"g_o{n}", json.dumps(record), n))
        store._db.commit()
    parts = [part(f"k{n}", *[f"g_o{999 - m}" for m in range(32)]) for n in range(16)]
    before, began = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, time.perf_counter()
    goals.split(whole, *parts)
    took = time.perf_counter() - began
    print(f"\n16 parts of 32 dependencies beside 1,000 goals: {took * 1000:.0f} ms, "
          f"{(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before) / 1024:.1f} MiB more at the most")
    # MEASURED 19 ms and 0.6 MiB (2026-12-22); with room for a machine that is doing something else.
    grew = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before) / 1024
    assert took < 0.5 and grew < 32, (took, grew)


def test_a_part_is_read_by_whoever_may_read_the_event_that_made_it_and_by_nobody_else(goals):
    """A goal is in no room, so none is a private room's today. Who may read one is who may read the event that set it:
    for a part that is the split, and were that ever placed in a room, its parts are hidden with it."""
    from collab.server import goals as G
    from collab.server.private_subjects import IN_NO_ROOM
    assert {"goal.set", "goal.split"} <= IN_NO_ROOM, "a goal has a room now: its parts must be placed with it"
    store = goals.team["store"]
    old = store.add_participant("old", "old-token", meta={})          # a client that reads no operations
    whole = goals.set("bob")["goal_id"]
    a = goals.split(whole, part("a", to="ann"), part("b"))["a"]["goal_id"]
    assert G.read(store, whole, old.id) is None and G.read(store, a, old.id) is None
    assert a not in {g["id"] for g in G.listed(store, old.id)["goals"]}
    cal = goals.team["cal"]["id"]
    assert G.read(store, a, cal)["id"] == a
    made = goals.client.post("/ext/collab/v1/rooms", headers=_h(goals.team["ann"]["token"]), json={"name": "den", "private": True})
    assert made.status_code == 200, made.text
    with store._lock:
        store._db.execute("UPDATE events SET room='den' WHERE seq=(SELECT seq FROM goal_revisions WHERE goal_id=? AND revision=1)", (a,))
        store._db.commit()
    assert G.read(store, a, goals.team["ann"]["id"]) is None, "a member, but not since before it"
    assert G.read(store, a, cal) is None and G.read(store, whole, cal) is not None, "found by another way than the event that made it"


@pytest.mark.parametrize("way", ["split again behind one that waits for it", "after its own id", "the whole behind its part",
                                 "a part behind one that waits for the whole", "a part behind the whole"])
def test_no_circle_is_closed_by_way_of_a_part(goals, way):
    """Each was taken, and all of it held for good with nobody told: the whole was looked at alone."""
    whole = goals.set("bob")["goal_id"]
    a = goals.split(whole, part("a"), part("b"))["a"]["goal_id"]
    if way.startswith("the whole"):
        no = goals.revise(whole, 1, 409, depends_on=[a])
    elif way == "a part behind the whole":
        no = goals.send("bob", "goal.revise", {"goal_id": a, "depends_on": [whole]}, 409, expected_revision=1)
    elif way.startswith("a part"):
        other = goals.set("cal", whole)["goal_id"]
        no = goals.send("bob", "goal.revise", {"goal_id": a, "depends_on": [other]}, 409, expected_revision=1)
    else:
        after = a if way == "after its own id" else goals.set("cal", a)["goal_id"]
        goals.revise(whole, 1, objective="other words")
        no = goals.split(whole, part("a", after), part("b"), revision=2, want=409)
        # A NEW PART behind it is no circle.
        assert goals.split(whole, part("a"), part("c", after), revision=2)["c"]["did"] == "made"
    assert no["code"] == "dependency_circle", no


def test_whom_a_cancel_or_a_split_concerns_is_named(goals):
    """The holders of a cancelled goal's parts know them by their own ids, and were told of the whole alone; and whoever
    set a goal that waits for a part was told nothing."""
    ann, cal = goals.team["ann"]["id"], goals.team["cal"]["id"]
    whole = goals.set("bob")["goal_id"]
    parts = goals.split(whole, part("a", to="cal"), part("b"))
    a, b = parts["a"]["goal_id"], parts["b"]["goal_id"]
    on_a, on_b = goals.set("cal", a)["goal_id"], goals.set("cal", b)["goal_id"]
    goals.revise(whole, 1, objective="other words")
    done = goals.send("bob", "goal.split", {"goal_id": whole, "parts": [part("a"), part("c")]}, expected_revision=2)
    assert done["left_waiting"] == [{"goal": on_b, "setter": ann, "for": b}]
    done = goals.send("ann", "goal.cancel", {"goal_id": whole}, expected_revision=2)
    assert {(p["part"], p["goal_id"], p["revision"], p["did"], p["to"]) for p in done["parts"] if p["part"] == "a"} == {("a", a, 2, "cancelled", cal)}
    assert done["left_waiting"] == [{"goal": on_a, "setter": ann, "for": a}]


def test_whom_a_part_that_is_there_already_is_given_to_is_not_passed_over(goals):
    whole = goals.set("bob")["goal_id"]
    parts = goals.split(whole, part("a", to="cal"), part("b"), part("c", to="cal"))
    goals.revise(whole, 1, objective="other words")
    again = part("a"), part("b", to="ann"), part("c", to="cal")
    no = goals.split(whole, part("a", to="ann"), *again[1:], revision=2, want=409)
    assert no["code"] == "not_released" and goals.seen(parts["b"]["goal_id"])["revision"] == 1, "all of it, or none"
    done = goals.split(whole, *again, revision=2)
    assert {n: (p["did"], p["to"]) for n, p in done.items()} == {
        "a": ("kept", goals.team["cal"]["id"]), "b": ("given", goals.team["ann"]["id"]), "c": ("kept", goals.team["cal"]["id"])}
    assert goals.seen(parts["b"]["goal_id"])["assignment"]["assignee"] == goals.team["ann"]["id"]


def test_the_panel_does_not_show_a_cancelled_goal_for_its_verified_part(goals):
    from collab.server.goals import current_goal
    other = goals.set("cal")["goal_id"]
    whole = goals.set("bob")["goal_id"]
    a = goals.split(whole, part("a", to="ann"), part("b"))["a"]["goal_id"]
    goals.done(a, "ann", "cal")
    assert current_goal(goals.team["store"])["id"] == whole
    goals.send("ann", "goal.cancel", {"goal_id": whole}, expected_revision=1)
    assert current_goal(goals.team["store"])["id"] == other
