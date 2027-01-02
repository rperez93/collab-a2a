"""What a daemon's review pass has to ask the hub: which goals are open, and who is here.

A reviewer could only read a goal whose id it already had, so one that made no
event on its own feed did not exist for it; and it knew `connected` and not the
hub's own rule for presence, so it named reviewers the hub then refused.
"""

from __future__ import annotations

from this_version import OUR_HEADERS, OUR_JOIN

import gc
import threading
import time

import pytest

from collab import orchestration_schema as schema
from collab import review_rule
from collab.server import goals
from review_subjects import said

V1 = "/ext/collab/v1"


def _h(token):
    return {**OUR_HEADERS, "Authorization": f"Bearer {token}"}


class World:
    def __init__(self, client, session):
        self.client, self.store, self.hub = client, session["store"], session["app"].state.hub
        self.people = {}
        for name in ("ann", "bob", "cal"):
            r = client.post(f"{V1}/join", json={
                **OUR_JOIN, "invite": session["invite"], "name": name,
                "hello": {"machine_id": "m_00000000000000aa", "orchestration": 1}})
            assert r.status_code == 200, r.text
            self.people[name] = r.json()

    def id(self, name):
        return self.people[name]["id"]

    def get(self, who, path, token=None):
        r = self.client.get(f"{V1}{path}", headers=_h(token or self.people[who]["token"]))
        assert r.status_code == 200, r.text
        return r.json()

    def send(self, who, kind, body, **extra):
        r = self.client.post(f"{V1}/ops", headers=_h(self.people[who]["token"]), json={
            "op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": said(kind, body), **extra})
        assert r.status_code == 200, r.text
        return r.json()["operation"]

    def goal(self, holder, objective="x"):
        return self.send("ann", "goal.set", {"objective": objective},
                         target={"participant": self.id(holder)})["goal_id"]


@pytest.fixture()
def world(client, session, monkeypatch):
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    session["store"].set_policy("shared", set_by="test")
    for limiter in session["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    return World(client, session)


def test_the_open_goals_are_listed_as_each_is_read_alone(world):
    first, second = world.goal("bob"), world.goal("cal")
    world.send("bob", "checkpoint.promise", {"goal_id": first, "revision": 1, "evidence_kind": "test",
                                             "due_in_seconds": 600})
    world.send("bob", "goal.progress", {"goal_id": first, "revision": 1, "stage": "working",
                                        "evidence": [{"id": "tr_1", "kind": "commit"}]})
    before = time.time()
    answer = world.get("cal", "/goals")
    assert [g["id"] for g in answer["goals"]] == [second, first], "the last to be set comes first, whatever changed"
    assert answer["more"] is False and before <= answer["served_at"] <= time.time()
    for goal in answer["goals"]:
        assert goal == world.get("cal", f"/goals/{goal['id']}")["goal"]
    assert answer["goals"][1]["evidence_seq"] and answer["goals"][1]["promises"]


def test_a_goal_that_has_ended_is_not_listed_and_a_reported_one_is(world):
    reported, cancelled, verified = world.goal("bob", "a"), world.goal("bob", "b"), world.goal("bob", "c")
    for goal in (reported, verified):
        world.send("bob", "goal.complete", {"goal_id": goal, "revision": 1,
                                            "evidence": [{"id": f"tr_{goal}", "kind": "test"}]})
    world.send("cal", "goal.verify", {"goal_id": verified, "revision": 1, "result": "verified"})
    world.send("ann", "goal.cancel", {"goal_id": cancelled}, expected_revision=1)
    assert [(g["id"], g["state"]) for g in world.get("cal", "/goals")["goals"]] == [(reported, "reported")]


def test_a_client_that_reads_no_goals_is_listed_none(world, session):
    """The same rule as the read of one: the host here never said it reads operations."""
    goal = world.goal("bob")
    r = world.client.get(f"{V1}/goals/{goal}", headers=_h(session["host_token"]))
    assert r.status_code == 404
    assert world.get("", "/goals", session["host_token"])["goals"] == []


def test_a_long_list_is_cut_and_says_so(world, monkeypatch):
    made = [world.goal("bob", f"goal {n}") for n in range(4)]
    monkeypatch.setattr(goals, "MAX_LISTED", 3)
    answer = world.get("cal", "/goals")
    assert [g["id"] for g in answer["goals"]] == made[:0:-1] and answer["more"] is True
    monkeypatch.setattr(goals, "MAX_LISTED", 200)
    monkeypatch.setattr(goals, "MAX_LIST_BYTES", 10)
    answer = world.get("cal", "/goals")
    assert len(answer["goals"]) == 1 and answer["more"] is True, "never an empty answer that says «more»"


def test_a_cut_list_is_read_to_its_end_by_its_own_next(world, monkeypatch):
    """Newest first, a cut leaves out the goals nothing happens to: the stalled
    ones. The times are made equal, so that the id has to decide too."""
    made = {world.goal("bob", f"goal {n}") for n in range(7)}
    with world.store._lock:
        world.store._db.execute("UPDATE goal_revisions SET created_at=1000.5 WHERE goal_id IN (SELECT goal_id FROM goals LIMIT 5)")
        world.store._db.commit()
    for name, value in (("MAX_LISTED", 2), ("MAX_LIST_BYTES", 10)):
        monkeypatch.setattr(goals, name, value)
        seen, path = [], "/goals"
        while path:
            answer = world.get("cal", path)
            seen += [g["id"] for g in answer["goals"]]
            onward = answer["next"]
            assert (onward is not None) is answer["more"]
            path = onward and f"/goals?after_at={onward['at']!r}&after_id={onward['id']}"
        assert sorted(seen) == sorted(made), name


def test_a_goal_reported_on_between_two_pages_is_on_one_of_them(world, monkeypatch):
    """By the time of its last change it moved in front of the page already read. And past the budget of events a
    report makes none, so nothing told the reader either: it took the goal for ended."""
    from collab.server import report_budget
    made = [world.goal("bob", f"goal {n}") for n in range(4)]
    monkeypatch.setattr(report_budget, "EVENTS_PER_SUBJECT", 1)
    monkeypatch.setattr(goals, "MAX_LISTED", 2)

    def report():
        return world.send("bob", "goal.progress", {"goal_id": made[0], "revision": 1, "stage": "working"})["result"]
    report()
    with world.store._lock:                                     # and that was long ago
        world.store._db.execute("UPDATE goals SET updated_at=1000 WHERE goal_id=?", (made[0],))
        world.store._db.commit()
    first = world.get("cal", "/goals")
    assert report() == "noted_quietly"
    second = world.get("cal", f"/goals?after_at={first['next']['at']!r}&after_id={first['next']['id']}")
    assert [g["id"] for g in first["goals"] + second["goals"]] == made[::-1] and second["more"] is False


@pytest.mark.parametrize("at", ["x", "nan", "inf", ""])
def test_a_place_the_hub_did_not_give_is_refused(world, at):
    r = world.client.get(f"{V1}/goals?after_at={at}&after_id=g_1", headers=_h(world.people["cal"]["token"]))
    assert r.status_code == 400 and "invalid_cursor" in r.text


def test_two_hundred_goals_are_a_read_a_review_pass_can_afford(world):
    """Taken a goal at a time under the store's lock. THREE MEASURES, since none sees all of it. The first two are the listing's own statements and
    steps, counted on this thread alone: the hub's other threads share the connection, and what they ask is left out. So no load and no collector
    moves them. Figures of 2027-01-02.

    STATEMENTS: 37 a goal, and 40 allowed. THE BOUND IS TODAY'S COST AND NOT AN APPROVED BUDGET: whether 37 a goal are wanted is an open question. It
    was 18 when this was written on 2026-12-21; 69a0775e made the first large step the next day, and it came to 37 by 2026-12-24, so the released
    2.5.0 and 2.5.1 have it. Two more for each goal pass and a third is red, as are the 42 that it was for an hour on 2026-12-22. Whoever needs the
    third says so here.

    STEPS of the database's own machine: 760 a goal, 844 on Python 3.10, and 1,500 allowed. One statement for each goal that reads every goal is only
    one statement more, and grows with the square all the same: the listing had one on 2026-12-22, and its steps a goal went from 1,272 at 50 goals to
    3,821 at 200 while its statements stayed at 24. Today they are level from 25 goals to 200.

    AND THE PROCESSOR'S TIME, for what is dear without asking the database. Median of a hundred calls on Python 3.13, 3.11 and 3.10: 20, 19 and 62 ms
    at 6543e230 of 2026-12-21, and 38, 50 and 125 at 4bfc8707 of 2027-01-02. 250 ms is over the dearest single one of the hundred on 3.10, the slowest
    we support (211 ms), and under ten times the least on 3.13 (28 ms). WITH THE COLLECTOR OFF: in a process that has run a part of this suite one
    full collection took up to 569 ms, and it falls where it falls; the one call that was measured here was once 232 ms, over its 200. AND THE LEAST
    OF FIVE, against whatever else disturbs a call."""
    for n in range(goals.MAX_LISTED):
        world.goal("bob", f"goal {n}")
    cal, db, here = world.id("cal"), world.store._db, threading.get_ident()
    goals.listed(world.store, cal)              # the timeline catches up once
    asked, steps = [], []
    # ON AND OFF UNDER THE STORE'S LOCK. A thread of the hub's inside a statement has SQLite's lock and waits for Python's, to call these; whoever
    # takes them off has Python's and waits for SQLite's. Without the store's lock between the two, neither goes on.
    with world.store._lock:
        db.set_trace_callback(lambda sql: asked.append(sql) if threading.get_ident() == here else None)
        db.set_progress_handler(lambda: steps.append(1) if threading.get_ident() == here else None, 1)      # a wider stride starts again with each statement
    try:
        answer = goals.listed(world.store, cal)
    finally:
        with world.store._lock:
            db.set_trace_callback(None)
            db.set_progress_handler(None, 0)
    assert len(answer["goals"]) == goals.MAX_LISTED and answer["more"] is False
    spent, collects = [], gc.isenabled()
    gc.disable()
    try:
        for _ in range(5):
            began = time.thread_time()
            goals.listed(world.store, cal)
            spent.append(time.thread_time() - began)
    finally:
        if collects:
            gc.enable()
    print(f"\n{min(spent) * 1000:.0f} ms at the least of {len(spent)}, {len(steps)} steps and {len(asked)} statements for {goals.MAX_LISTED} goals")
    assert len(asked) < 40 * goals.MAX_LISTED
    assert 0 < len(steps) < 1500 * goals.MAX_LISTED
    assert min(spent) < 0.25, [round(each, 3) for each in spent]


def _present(world, who="ann"):
    """`present` for bob, wherever it is served."""
    bob = world.id("bob")
    pages = {"capabilities": world.get(who, "/capabilities"), "participants": world.get(who, "/participants"),
             "snapshot": world.get(who, "/snapshot")}
    found = {name: next(p for p in page["participants"] if p["id"] == bob) for name, page in pages.items()}
    assert len({row["present"] for row in found.values()}) == 1, found
    return found["snapshot"]["present"], found["snapshot"]["connected"]


def test_presence_is_served_by_the_rule_that_chooses_a_reviewer(world, monkeypatch):
    """`connected` turns false the moment a feed drops; a daemon that went by it
    named somebody else and was refused for half a minute."""
    from collab.server import hub as hubmod
    from collab.server.review import seats
    bob, portal = world.id("bob"), world.client.portal

    def everywhere():
        with world.store._lock:
            ruled = seats(world.store._db, time.time(), world.hub.presence)[bob].present
        present, connected = _present(world)
        assert present is ruled
        return present, connected
    assert everywhere() == (True, False), "no feed seen, capabilities just sent"
    feed = portal.call(world.hub.subscribe, bob)
    assert everywhere() == (True, True)
    portal.call(world.hub.unsubscribe, feed)
    assert everywhere() == (True, False), "the grace"
    monkeypatch.setattr(hubmod, "FEED_GRACE_SECONDS", -1.0)
    assert everywhere() == (False, False), "shut for good, however fresh the capabilities"


def test_a_daemon_that_goes_by_present_names_the_reviewer_the_hub_selects(world):
    for n, name in enumerate(("bob", "cal"), start=1):
        r = world.client.put(f"{V1}/capabilities", headers=_h(world.people[name]["token"]),
                             json={"rev": n, "cli": "codex", "review": "periodic"})
        assert r.status_code == 200, r.text
    feed = world.client.portal.call(world.hub.subscribe, world.id("bob"))
    world.client.portal.call(world.hub.unsubscribe, feed)       # bob drops, a moment ago
    page = world.get("ann", "/capabilities")
    machines = {p["id"]: p["machine_id"] for p in world.get("ann", "/snapshot")["participants"]}
    members = [review_rule.Member(p["id"], machines[p["id"]], p["present"] and
                                  (p["capabilities"] or {}).get("review") == "periodic")
               for p in page["participants"] if p["id"] in machines]
    chosen = review_rule.reviewer_of(world.id("ann"), members).reviewer
    who = next(n for n in world.people if world.id(n) == chosen)
    assert world.send(who, "review.assign", {"subject": world.id("ann"), "reviewer": chosen,
                                             "roster_generation": page["roster_rev"]})["result"] == "assigned"


def test_a_removed_participant_is_not_present_and_the_page_gives_the_hubs_clock(world):
    world.store.revoke(world.id("bob"))
    before = time.time()
    page = world.get("ann", "/capabilities")
    assert before <= page["served_at"] <= time.time()
    assert next(p for p in page["participants"] if p["id"] == world.id("bob"))["present"] is False


# --- who reviews whom, and what is open --------------------------------------------------------

def _reviewing(world, *names):
    for name in names:
        world.rev = getattr(world, "rev", 0) + 1
        r = world.client.put(f"{V1}/capabilities", headers=_h(world.people[name]["token"]),
                             json={"rev": world.rev, "cli": "codex", "review": "periodic"})
        assert r.status_code == 200, r.text


def _assign(world, who, subject):
    return world.send(who, "review.assign", {
        "subject": subject, "reviewer": world.id(who),
        "roster_generation": world.get(who, "/capabilities")["roster_rev"]})


def test_a_reader_that_saw_none_of_the_events_learns_who_reviews_whom_and_what_is_open(world):
    goal = world.goal("bob")
    _reviewing(world, "cal")
    assert _assign(world, "cal", goal)["result"] == "assigned"
    key = {"subject": goal, "condition": "no_evidence",
           "evidence_revision": world.get("cal", f"/goals/{goal}")["goal"]["evidence_seq"]}
    world.send("ann", "review.finding", key)
    (issue,) = world.get("ann", "/review")["issues"]
    assert (issue["state"], issue["handler"], issue["generation"]) == ("found", world.id("ann"), 1)
    assert issue["asked_at"] is None
    found_at, asking = issue["at"], time.time()
    world.send("cal", "followup.sent", {**key, "question": "what is blocking it?"},
               target={"participant": world.id("bob")})
    before = time.time()
    seen = world.get("ann", "/review")
    (issue,), (assignment,) = seen["issues"], seen["assignments"]
    assert before <= seen["served_at"] <= time.time() and seen["more"] == {"assignments": False, "issues": False}
    # Assigned as the goal's reviewer, kept as its holder's.
    assert (assignment["subject"], assignment["reviewer"], assignment["coverage"], assignment["counts"]) == \
        (world.id("bob"), world.id("cal"), "local", True)
    assert (issue["subject"], issue["about"], issue["reviewer"], issue["state"], issue["handler"]) == \
        (goal, world.id("bob"), world.id("cal"), "asked", world.id("cal"))
    assert {k: issue[k] for k in key} == key and issue["at"] == found_at
    assert asking <= issue["asked_at"] <= seen["served_at"], "how long the question has waited"
    world.send("ann", "review.finding", key)
    assert world.get("ann", "/review")["issues"][0]["asked_at"] == issue["asked_at"], "found again, not asked again"
    world.send("cal", "review.resolve", key)
    assert world.get("ann", "/review")["issues"] == [], "an ended one is not open"


def test_a_question_outlives_being_set_aside_with_the_time_it_was_asked(world):
    """And a file from before the time was kept answers without it, written or not."""
    bob = world.id("bob")
    _reviewing(world, "cal")
    _assign(world, "cal", bob)
    key = {"subject": bob, "condition": "x", "evidence_revision": 1}
    world.send("cal", "followup.sent", {**key, "question": "?"}, target={"participant": bob})
    (first,) = world.get("ann", "/review")["issues"]
    with world.store._lock:
        world.store._db.execute("UPDATE review_issues SET state='set_aside'")
        world.store._db.commit()
    world.send("cal", "review.finding", key)
    (again,) = world.get("ann", "/review")["issues"]
    assert (again["state"], again["asked_at"]) == ("asked", first["asked_at"]) and again["at"] > first["at"]
    with world.store._lock:
        world.store._db.execute("ALTER TABLE review_issues DROP COLUMN asked_at")
        world.store._db.commit()
    (older,) = world.get("ann", "/review")["issues"]
    assert older["state"] == "asked" and older["asked_at"] is None
    with world.store._lock:
        world.store._migrate()
        world.store._db.commit()
    assert world.get("ann", "/review")["issues"][0]["asked_at"] is None


def test_a_reviewer_that_stopped_is_listed_and_does_not_count(world):
    _reviewing(world, "cal")
    _assign(world, "cal", world.id("bob"))
    world.send("ann", "review.finding", {"subject": world.id("bob"), "condition": "x", "evidence_revision": 1})
    r = world.client.put(f"{V1}/capabilities", headers=_h(world.people["cal"]["token"]),
                         json={"rev": 50, "cli": "codex", "review": "off"})
    assert r.status_code == 200
    seen = world.get("ann", "/review")
    assert seen["assignments"][0]["counts"] is False and seen["issues"][0]["reviewer"] is None
    world.store.revoke(world.id("bob"))
    seen = world.get("ann", "/review")
    assert seen["assignments"] == [] and seen["issues"][0]["about"] is None, "nobody reviews who has left"


def test_reading_the_review_state_at_its_caps_is_cheap(world, monkeypatch):
    """Every issue the table may hold open, half of them about private tasks
    this reader may not see, and every assignment it may keep. Reading holds
    the store's lock throughout. Measured 2026-12-21: 6 ms of CPU."""
    from collab.server import review
    db = world.store._db
    with world.store._lock:
        db.execute("INSERT INTO rooms (name, created_at, private) VALUES ('secret',0,1)")
        db.executemany("INSERT INTO tasks (id,title,state,room,created_by,created_at,updated_at)"
                       " VALUES (?,'x','working','secret','ann',0,0)",
                       ((f"T-{n}",) for n in range(review.MAX_OPEN_ISSUES // 2)))
        db.executemany("INSERT INTO review_issues (audience, family, subject_kind, subject, condition, evidence_revision,"
                       " generation, state, handler_id, at) VALUES ('session','finding',?,?,'x',1,1,'open',?,?)",
                       ((*(("task", f"T-{n}") if n < review.MAX_OPEN_ISSUES // 2 else ("thread", f"th_{n}")),
                         world.id("bob"),
                         float(-n)) for n in range(review.MAX_OPEN_ISSUES)))
        db.executemany("INSERT INTO participants (id,name,token_hash,is_host,joined_at,last_seen,meta)"
                       " VALUES (?,?,?,0,0,0,'{}')", ((f"p_{n}", f"n{n}", f"h{n}") for n in range(200)))
        db.executemany("INSERT INTO review_assignments (subject, reviewer_id, generation, roster_generation,"
                       " at) VALUES (?,?,1,1,?)", ((f"p_{n}" if n < 200 else f"d_{n}", world.id("bob"), float(n))
                                                   for n in range(review.MAX_ASSIGNMENTS)))
        db.commit()
    review.listed(world.store, world.id("cal"))
    began = time.thread_time()
    seen = review.listed(world.store, world.id("cal"))
    spent = time.thread_time() - began
    assert len(seen["issues"]) == review.MAX_LISTED and seen["more"]["issues"] is True
    assert len(seen["assignments"]) == 200 and not any(i["subject"].startswith("T-") for i in seen["issues"])
    print(f"\n{spent * 1000:.0f} ms at the caps")
    assert spent < 0.1
