"""A private room's tasks are reviewed and its threads disputed, and nobody outside it is told.

Every operation used to be placed in the open room, so these were refused (`room_private`, review R10H-7). Now the
hub places each by what it is about (`server/private_subjects.py`). ann and bob are in #secret, dan is let in late,
cal is outside and reads operations like everybody here; the host is outside too.
"""

from __future__ import annotations

import json

import pytest

from collab import orchestration_schema as schema
from collab.rendezvous import lowest
from collab.server import thread_disputes
from review_subjects import said
from test_a_room_reaches_only_its_members import GET_ROUTES

V1 = "/ext/collab/v1"
THREAD = "the merger"


def _h(token):
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0", "Authorization": f"Bearer {token}"}


class World:
    def __init__(self, client, session):
        self.client, self.store, self.hub, self.rev = client, session["store"], session["app"].state.hub, 0
        self.tokens = {"host": session["host_token"]}
        self.ids = {"host": self.store.participant_for_token(session["host_token"]).id}
        for name in ("ann", "bob", "cal", "dan"):
            r = client.post(f"{V1}/join", json={
                "protocol_major": 2, "version": "2.0.0", "invite": session["invite"], "name": name,
                "hello": {"machine_id": "m_00000000000000aa", "orchestration": 1}})
            assert r.status_code == 200, r.text
            self.tokens[name], self.ids[name] = r.json()["token"], r.json()["id"]
        self.post("ann", "/rooms", {"name": "secret", "private": True, "members": ["bob"]})
        self.first = self.say("ann", "friday", room="secret")
        self.seq = self.say("bob", "monday", room="secret")
        self.task = self.post("bob", "/tasks", {"action": "propose", "title": "merge them", "room": "secret"})["task"]["id"]
        self.post("bob", "/tasks", {"action": "claim", "id": self.task})

    def post(self, who, path, body):
        r = self.client.post(f"{V1}{path}", headers=_h(self.tokens[who]), json=body)
        assert r.status_code == 200, r.text
        return r.json()

    def get(self, who, path):
        r = self.client.get(f"{V1}{path}", headers=_h(self.tokens[who]))
        assert r.status_code == 200, r.text
        return r.json()

    def say(self, who, text, thread=THREAD, **extra):
        return self.post(who, "/messages", {"text": text, "thread": thread, **extra})["seq"]

    def raw(self, who, kind, body, **extra):
        return self.client.post(f"{V1}/ops", headers=_h(self.tokens[who]), json={
            "op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": said(kind, body), **extra})

    def send(self, who, kind, body, **extra):
        r = self.raw(who, kind, body, **extra)
        assert r.status_code == 200, r.text
        return r.json()["operation"]

    def refused(self, status, code, who, kind, body, **extra):
        r = self.raw(who, kind, body, **extra)
        assert (r.status_code, r.json()["detail"]["code"]) == (status, code), r.text
        return r.text

    def reviewing(self, *names):
        for name in names:
            self.rev += 1
            r = self.client.put(f"{V1}/capabilities", headers=_h(self.tokens[name]),
                                json={"rev": self.rev, "cli": "codex", "review": "periodic"})
            assert r.status_code == 200, r.text

    def letin(self, who):
        self.post("ann", "/rooms/members", {"room": "secret", "add": [who]})

    def out(self, who):
        self.post("ann", "/rooms/members", {"room": "secret", "remove": [who]})

    def finding(self, **changed):
        return {"subject": self.task, "condition": "no_evidence", "evidence_revision": self.seq,
                "note": "the merger is on friday", **changed}

    def dispute(self, **changed):
        return {"thread": THREAD, "seq": self.seq, "question": "which day is the merger?",
                "options": ["friday", "monday"], **changed}

    def ask(self, whom, **changed):
        return {"target": {"participant": self.ids[whom]}, **changed}


@pytest.fixture()
def world(client, session, monkeypatch):
    session["store"].set_policy("shared", set_by="test")
    for limiter in session["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    return World(client, session)


#: What moves by itself: the hub's clock, and how far the log has got – which an outsider does learn.
MOVES = {"served_at", "generated_at", "cursor", "committed_seq", "through", "complete_to_seq", "seq", "until", "at_seq",
         "built_to", "server_time", "ts"}


def _differences(a, b, where=""):
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted({*a, *b}):
            if key not in MOVES:
                yield from _differences(a.get(key), b.get(key), f"{where}.{key}")
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for n, (x, y) in enumerate(zip(a, b)):
            yield from _differences(x, y, f"{where}[{n}]")
    elif a != b:
        yield f"{where}: {json.dumps(a)[:150]} -> {json.dumps(b)[:150]}"


def _everything(world, who, *asked):
    """All that `who` can read: every GET route there is (held complete by the sweep these come from)."""
    seen = {}
    for route in [r.removeprefix(V1) for r in GET_ROUTES] + list(asked):
        r = world.client.get(f"{V1}{route}", headers=_h(world.tokens[who]))
        try:
            seen[route] = {"status": r.status_code, "body": r.json()}
        except ValueError:
            seen[route] = {"status": r.status_code, "body": r.text}
    # The «record complete to seq N» line is the length of the log, in words.
    summary = seen["/memory/summary"]["body"]
    for part in ("body", "body_ids"):
        summary[part] = [line for line in summary[part].splitlines() if not line.startswith("record complete to seq")]
    return seen


def _a_whole_review_and_a_whole_dispute(world, task=None, seq=None):
    task = task or world.task
    world.send("ann", "review.finding", world.finding(subject=task))
    world.send("ann", "followup.sent", {k: v for k, v in world.finding(subject=task, question="friday?").items() if k != "note"},
               **world.ask("bob"))
    world.send("ann", "recovery.attempt", world.finding(subject=task, note="gave bob the merger's date"))
    world.send("ann", "review.resolve", {**{k: v for k, v in world.finding(subject=task).items() if k != "note"},
                                         "reason": "the merger is done"})
    made = world.send("ann", "dispute.open", world.dispute(seq=seq or world.seq))["dispute"]
    (row,) = [d for d in world.get("ann", "/disputes")["disputes"] if d["id"] == made]
    judge = next(n for n, i in world.ids.items() if i == row["tie_breaker"])
    world.send(judge, "decision.record", {"dispute": made, "revision": 1, "chosen": "friday", "rationale": "the merger"})
    world.send("bob", "decision.reopen", {"dispute": made, "revision": 1, "reason": "the merger moved",
                                          "evidence": [{"id": "tr_1", "kind": "test"}]})
    return made


def test_nobody_outside_can_tell_that_any_of_it_happened(world):
    watched = {who: world.client.portal.call(world.hub.subscribe, world.ids[who]).queue for who in ("cal", "host", "bob")}
    before = {who: _everything(world, who) for who in ("cal", "host")}
    dispute = _a_whole_review_and_a_whole_dispute(world)
    after = {who: _everything(world, who) for who in ("cal", "host")}
    for who in before:
        assert list(_differences(before[who], after[who])) == [], who
        assert watched[who].empty(), f"{who}'s open feed heard of it"
        text = json.dumps(after[who])
        assert "merger" not in text and dispute not in text and world.task not in text
    assert watched["bob"].qsize() == 7, "and a member hears each of the seven"
    # The same in the open room is seen, so the comparison sees what there is to see.
    for action in ("propose", "claim"):
        world.post("bob", "/tasks", {"action": action, "id": "T-open", "title": "x"})
    world.say("ann", "friday")
    seq = world.say("bob", "monday")
    before = _everything(world, "cal")
    _a_whole_review_and_a_whole_dispute(world, "T-open", seq)
    assert len(list(_differences(before, _everything(world, "cal")))) > 3 and not watched["cal"].empty()


def test_the_events_are_in_the_room_and_a_senders_word_for_it_is_not_asked(world):
    _a_whole_review_and_a_whole_dispute(world)
    rooms = {(e["body"]["op"]["kind"], e["room"]) for e in world.get("bob", "/history?limit=500")["events"] if e["kind"] == "op"}
    assert rooms == {(k, "secret") for k in ("review.finding", "followup.sent", "recovery.attempt", "review.resolve",
                                             "dispute.open", "decision.record", "decision.reopen")}
    r = world.raw("ann", "review.finding", world.finding(condition="y"), room="general")
    assert r.status_code == 400, "there is no such field"


@pytest.mark.parametrize("kind, body, extra", [
    ("review.finding", {"condition": "x", "evidence_revision": 1}, {}),
    ("review.resolve", {"condition": "no_evidence", "evidence_revision": 1}, {}),
    ("recovery.attempt", {"condition": "x", "evidence_revision": 1}, {}),
    ("followup.sent", {"condition": "x", "evidence_revision": 1}, {"target": True}),
    ("review.assign", {"roster_generation": 1}, {})])
def test_an_outsider_is_told_what_somebody_is_told_of_what_does_not_exist(world, kind, body, extra):
    world.send("ann", "review.finding", world.finding())
    dispute = world.send("ann", "dispute.open", world.dispute())["dispute"]
    if kind == "review.assign":
        body = {"reviewer": world.ids["cal"], "roster_generation": world.get("cal", "/capabilities")["roster_rev"]}
    extra = world.ask("bob") if extra else {}
    for real, none in ((world.task, "T_000000000000"), (dispute, "d_000000000000")):
        said_of = [world.refused(404, "unknown_subject", "cal", kind, {**body, "subject": s}, **extra) for s in (real, none)]
        assert said_of[0].replace(real, none) == said_of[1]
    for op, more in (("decision.record", {"chosen": "x", "rationale": "y"}),
                     ("decision.reopen", {"reason": "x", "evidence": [{"id": "tr_1", "kind": "test"}]})):
        said_of = [world.refused(404, "unknown_dispute", "cal", op, {"dispute": d, "revision": 1, **more})
                   for d in (dispute, "d_000000000000")]
        assert said_of[0].replace(dispute, "d_000000000000") == said_of[1]
    world.refused(404, "unknown_message", "cal", "dispute.open", world.dispute())


def test_a_private_task_is_reviewed_by_somebody_in_the_room(world):
    """bob's confirmed reviewer is cal, who may not know of the task: held to cal, nobody could ask bob about it."""
    world.reviewing("cal")
    world.send("cal", "review.assign", {"subject": world.ids["bob"], "reviewer": world.ids["cal"],
                                        "roster_generation": world.get("cal", "/capabilities")["roster_rev"]})
    world.send("ann", "review.finding", world.finding())
    (issue,) = world.get("ann", "/review")["issues"]
    assert issue["reviewer"] is None and issue["about"] == world.ids["bob"]
    world.reviewing("ann")
    assert world.get("ann", "/review")["issues"][0]["reviewer"] == world.ids["ann"], "the rule, among the members"
    world.letin("dan")
    asked = {k: v for k, v in world.finding().items() if k != "note"}
    world.refused(409, "not_reviewer", "dan", "followup.sent", asked, **world.ask("bob"))
    assert world.send("ann", "followup.sent", asked, **world.ask("bob"))["result"] == "asked"
    # Whoever is asked is in the room: it is told there.
    text = world.refused(409, "room_private", "ann", "followup.sent", {**asked, "condition": "z"}, **world.ask("cal"))
    assert "has to be in the task's room" in text
    # For what is not private, cal's assignment stands as ever.
    open_one = {"subject": world.ids["bob"], "condition": "x", "evidence_revision": 1}
    world.refused(409, "not_reviewer", "ann", "followup.sent", open_one, **world.ask("bob"))


def test_whoever_was_taken_out_of_the_room_holds_nothing_there(world):
    """Review R13b-6: dan had found it, was taken out, and nobody left could ask about it."""
    world.letin("dan")
    found = world.send("dan", "review.finding", world.finding())
    asked = {k: v for k, v in world.finding().items() if k != "note"}
    world.refused(409, "issue_held", "ann", "followup.sent", asked, **world.ask("bob"))
    world.out("dan")
    got = world.send("ann", "followup.sent", asked, **world.ask("bob"))
    assert (got["result"], got["handler"], got["generation"]) == ("asked", world.ids["ann"], found["generation"] + 1)


def test_no_kind_is_accepted_whose_place_nobody_has_thought_of():
    from collab.server import private_subjects
    assert schema.ENABLED == private_subjects.PLACED | private_subjects.IN_NO_ROOM
    assert not private_subjects.PLACED & private_subjects.IN_NO_ROOM
    # And one that names a task or a dispute is not called one about nothing.
    for kind in private_subjects.IN_NO_ROOM:
        allowed = schema.KINDS[kind]
        for field in ("task_id", "dispute", "subject_kind"):
            with pytest.raises(schema.Invalid, match=field):
                allowed.body({field: "T-1"}, "body")


def test_a_private_tasks_id_cannot_be_guessed_or_tried(world):
    """Review R13b-7: whoever proposed a task under a private one's id was told that it exists."""
    def propose(who, **more):
        r = world.client.post(f"{V1}/tasks", headers=_h(world.tokens[who]), json={"action": "propose", "title": "x", **more})
        return r.status_code, r.json().get("detail", "")
    assert propose("ann", id="T-merger", room="secret") == (
        400, "in a private room the hub names the task: propose it without an id")
    assert propose("cal", id="T-merger")[0] == 200, "nothing was taken by it"
    assert "already exists" in propose("ann", id=world.task)[1], "a member is told as ever"
    status, said_of = propose("cal", id=world.task)
    assert status == 409 and "exist" not in said_of


def test_an_assignment_names_whoever_holds_the_task(world):
    world.reviewing("ann")
    text = world.refused(409, "room_private", "ann", "review.assign", {
        "subject": world.task, "reviewer": world.ids["ann"], "roster_generation": world.get("ann", "/capabilities")["roster_rev"]})
    assert "name who holds the task" in text


def _tie_breaker(world, who="ann"):
    (found,) = world.get(who, "/disputes")["disputes"]
    return found["tie_breaker"]


def test_who_decides_is_a_member_who_could_read_it_all(world):
    """dan was let in after the first message: the debate is not one it can read, so the parties settle it, as where
    nobody outside a dispute is left. Somebody who was there from the beginning is neutral."""
    world.letin("dan")
    dispute = world.send("ann", "dispute.open", world.dispute())["dispute"]
    assert _tie_breaker(world) == lowest([world.ids["ann"], world.ids["bob"]], dispute, 1)
    assert world.get("dan", "/disputes")["disputes"] == [] and world.get("cal", "/disputes")["disputes"] == []
    record = {"dispute": dispute, "revision": 1, "chosen": "friday", "rationale": "x"}
    world.refused(403, "not_selected", "dan", "decision.record", record)
    later = world.say("ann", "one", thread="later", room="secret")
    seq = world.say("bob", "two", thread="later", room="secret")
    assert later < seq
    again = world.send("bob", "dispute.open", world.dispute(thread="later", seq=seq))["dispute"]
    mine = [d for d in world.get("dan", "/disputes")["disputes"] if d["yours"]]
    assert [d["id"] for d in mine] == [again]
    world.send("dan", "decision.record", {**record, "dispute": again})


def test_whoever_leaves_the_room_neither_sees_it_nor_decides_it(world):
    world.letin("dan")
    world.say("ann", "one", thread="later", room="secret")
    seq = world.say("bob", "two", thread="later", room="secret")
    dispute = world.send("bob", "dispute.open", world.dispute(thread="later", seq=seq))["dispute"]
    assert _tie_breaker(world) == world.ids["dan"]
    world.out("dan")
    assert world.get("dan", "/disputes")["disputes"] == [] and _tie_breaker(world) != world.ids["dan"]
    world.refused(404, "unknown_dispute", "dan", "decision.record",
                  {"dispute": dispute, "revision": 1, "chosen": "x", "rationale": "y"})
    world.send("ann", "review.finding", world.finding())
    world.out("bob")                                            # a party, and the one it is about
    assert world.get("bob", "/disputes")["disputes"] == [] and world.get("bob", "/review")["issues"] == []
    assert _tie_breaker(world) == world.ids["ann"], "the one party still there"


def test_with_one_orchestrator_it_is_theirs_or_refused(world):
    world.store.set_policy("single", orchestrator_id=world.ids["cal"], set_by="test")
    text = world.refused(409, "room_private", "ann", "dispute.open", world.dispute())
    assert "let them in, or settle it among yourselves" in text
    world.letin("cal")
    world.refused(409, "room_private", "ann", "dispute.open", world.dispute())       # they cannot read how it began
    world.say("ann", "one", thread="later", room="secret")
    seq = world.say("bob", "two", thread="later", room="secret")
    world.send("ann", "dispute.open", world.dispute(thread="later", seq=seq))
    assert _tie_breaker(world) == world.ids["cal"]


async def test_the_notice_that_nobody_decided_it_stays_in_the_room(world, session):
    import time
    dispute = world.send("ann", "dispute.open", world.dispute())["dispute"]
    assert await thread_disputes.expire(world.hub, world.store, time.time() + thread_disputes.EXPIRES_SECONDS + 1) == 1
    told = [e for e in world.get("bob", "/history?limit=500")["events"] if dispute in str(e.get("text"))]
    assert [e["room"] for e in told] == ["secret"]
    assert dispute not in json.dumps(_everything(world, "cal"))


def test_finding_where_a_long_thread_begins_costs_little(world):
    """Read once, when a private room's dispute opens, with the store's lock held. Measured 2026-12-22, the thread
    behind 50,000 other messages of the room."""
    import time
    db = world.store._db
    with world.store._lock:
        payload = json.dumps({"kind": "chat", "text": "x" * 400, "thread": "another"})
        db.executemany("INSERT INTO events (kind, room, sender, sender_id, ts, payload) VALUES ('chat','secret','a',?,'',?)",
                       ((world.ids["ann"], payload) for _ in range(50_000)))
        db.commit()
    world.say("ann", "one", thread="late", room="secret")
    seq = world.say("bob", "two", thread="late", room="secret")
    began = time.monotonic()
    world.send("ann", "dispute.open", world.dispute(thread="late", seq=seq))
    took = time.monotonic() - began
    print(f"\n{took * 1000:.0f} ms")
    assert took < 1
