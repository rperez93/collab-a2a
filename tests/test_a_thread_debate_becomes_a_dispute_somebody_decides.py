"""A debate in a chat thread becomes a dispute the tie-breaker decides (R3.5, the hub half).

HUB HALF ONLY: `dispute.open` and what the hub checks of it, its place in the
rules that decide a goal's dispute, its expiry, and who sees it. Noticing that
a thread has stalled is `client/debate.py`'s; the summary is a model's.
"""

from __future__ import annotations

import hashlib
import json
import time

import pytest

from collab import orchestration_schema as schema
from collab.server import memory, operations, thread_disputes
from collab.server.store import Store

OPS = "/ext/collab/v1/ops"
THREAD = "where do refunds live"


def _h(token):
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0", "Authorization": f"Bearer {token}"}


class World:
    def __init__(self, client, session):
        self.client, self.store, self.people = client, session["store"], {}
        for name in ("ann", "bob", "cal", "dan"):
            r = client.post("/ext/collab/v1/join", json={
                "protocol_major": 2, "version": "2.0.0", "invite": session["invite"], "name": name,
                "hello": {"machine_id": "m_00000000000000aa", "orchestration": 1}})
            assert r.status_code == 200, r.text
            self.people[name] = r.json()
        self.say("ann", "move refunds")
        self.seq = self.say("bob", "keep refunds")

    def id(self, name):
        return self.people[name]["id"]

    def post(self, who, path, body):
        r = self.client.post(f"/ext/collab/v1{path}", headers=_h(self.people[who]["token"]), json=body)
        assert r.status_code == 200, r.text
        return r.json()

    def say(self, who, text, thread=THREAD, **extra):
        self.post(who, "/messages", {"text": text, "thread": thread, **extra})
        return self.last()

    def last(self):
        with self.store._lock:
            return self.store._db.execute("SELECT MAX(seq) FROM events").fetchone()[0]

    def send(self, who, kind, body):
        return self.client.post(OPS, headers=_h(self.people[who]["token"]), json={
            "op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body})

    def open(self, who="cal", **changed):
        return self.send(who, "dispute.open", {
            "thread": THREAD, "seq": self.seq, "question": "where do refunds live?",
            "options": ["move them", "keep them"], **changed})

    def judge(self, dispute, among=("cal", "dan")):
        return min(among, key=lambda n: hashlib.sha256(f"{dispute}\0{self.id(n)}".encode()).hexdigest())

    def record(self, who, dispute, revision=1, **extra):
        return self.send(who, "decision.record", {"dispute": dispute, "revision": revision,
                                                  "chosen": "keep them", "rationale": "tr_88", **extra})

    def sees(self, who):
        return self.client.get("/ext/collab/v1/disputes",
                               headers=_h(self.people[who]["token"])).json()["disputes"]

    def age(self, seconds):
        with self.store._lock:
            self.store._db.execute("UPDATE disputes SET opened_at = opened_at - ?", (seconds,))
            self.store._db.commit()

    def timeline(self, dispute):
        return [r for r in memory.timeline(self.store, self.id("dan"), limit=1000)["rows"]
                if r["subject"] == dispute]


@pytest.fixture()
def world(client, session, monkeypatch):
    session["store"].set_policy("shared", set_by="test")
    for limiter in session["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    return World(client, session)


def _ok(response):
    assert response.status_code == 200, response.text
    return response.json()["operation"]


def _refused(response, status, code):
    assert (response.status_code, response.json()["detail"]["code"]) == (status, code), response.text


def test_a_threads_dispute_is_opened_decided_and_reopened(world):
    opened = _ok(world.open("ann"))
    dispute = opened["dispute"]
    assert (opened["result"], opened["revision"]) == ("opened", 1)
    judge = world.judge(dispute)
    for other in {"ann", "bob", "cal", "dan"} - {judge}:
        _refused(world.record(other, dispute), 403, "not_selected")
    # Not among the options, which are the opener's words.
    _ok(world.record(judge, dispute, chosen="split them by year"))
    _refused(world.record(judge, dispute), 409, "decided")
    _refused(world.open(), 409, "thread_decided")
    again = world.send("bob", "decision.reopen", {"dispute": dispute, "revision": 1, "reason": "p95",
                                                  "evidence": [{"id": "tr_93", "kind": "test"}]})
    assert _ok(again)["revision"] == 2
    assert _ok(world.record(judge, dispute, revision=2))["result"] == "decided"


def test_the_record_and_the_timeline_say_whose_question_it_is(world):
    """The opener may be a party, and the question and options are its words."""
    dispute = _ok(world.open("ann", evidence=[{"id": "tr_88", "kind": "test"}]))["dispute"]
    judge = world.judge(dispute)
    (seen,) = world.sees(judge)
    assert (seen["yours"], seen["opened_by"], seen["about"], seen["goal"]) == \
        (True, world.id("ann"), "thread", None)
    assert seen["proposed"]["options"] == ["move them", "keep them"]
    _ok(world.record(judge, dispute))
    opened, decided = world.timeline(dispute)
    assert (opened["kind"], opened["actor"], opened["detail"]["opened_by"]) == \
        ("dispute.open", world.id("ann"), world.id("ann"))
    assert opened["detail"]["question"] == "where do refunds live?"
    assert (decided["kind"], decided["detail"]["chosen"]) == ("decision.record", "keep them")


def test_only_the_parties_the_opener_and_the_judge_list_it(world):
    dispute = _ok(world.open("cal"))["dispute"]
    listed = {name for name in world.people if world.sees(name)}
    assert listed == {"ann", "bob", "cal", world.judge(dispute)}


def test_one_dispute_a_thread_however_many_notice_the_stall(world):
    first = _ok(world.open("cal"))
    second = _ok(world.open("dan", question="other words"))
    assert (second["result"], second["dispute"]) == ("already_open", first["dispute"])
    with world.store._lock:
        rows = world.store._db.execute("SELECT payload FROM events WHERE kind='op'").fetchall()
    assert sum(json.loads(p)["body"]["op"]["kind"] == "dispute.open" for (p,) in rows) == 1


def test_whoever_wrote_in_the_thread_does_not_decide_it_whatever_the_opener_says(world):
    """ann, one of the debaters, opened it naming two others, was the only one
    «outside» it, decided it, and the honest opening came too late (R7H-1)."""
    world.store.revoke(world.id("dan"))
    world.say("cal", "following along")
    world.seq = world.say("ann", "I say move them")
    framed = world.open("ann", parties=[world.id("bob"), world.id("cal")])
    assert framed.status_code == 400, "who it is between is not the opener's to say"
    opened = _ok(world.open("ann"))
    assert opened["parties"] == sorted(world.id(n) for n in ("ann", "bob", "cal"))
    assert {world.sees(n)[0]["tie_breaker"] for n in ("ann", "bob", "cal")} != {None}
    # With everybody a party, one is elected for the revision – by the hash,
    # not by whoever opened it.
    elected = min(("ann", "bob", "cal"), key=lambda n: hashlib.sha256(
        f"{opened['dispute']}\0" f"1\0{world.id(n)}".encode()).hexdigest())
    for name in {"ann", "bob", "cal"} - {elected}:
        _refused(world.record(name, opened["dispute"]), 403, "not_selected")
    _ok(world.record(elected, opened["dispute"]))


def test_an_opener_cannot_name_a_message_from_before_it_joined_in(world):
    """`seq` is the opener's choice, so the writers are not read up to it."""
    before = world.seq
    world.say("cal", "I disagree with both")
    assert world.id("cal") in _ok(world.open("cal", seq=before))["parties"]


def test_an_openers_own_words_count_however_far_back(world, monkeypatch):
    monkeypatch.setattr(thread_disputes, "LOOK_BACK", 4)
    world.say("cal", "me too")
    for _ in range(4):
        world.say("dan", "noise", thread="elsewhere")
    world.say("ann", "still no")
    seq = world.say("bob", "still yes")
    _refused(world.open("cal"), 409, "stale_message")
    assert _ok(world.open("cal", seq=seq))["parties"] == sorted(world.id(n) for n in ("ann", "bob", "cal"))


def test_the_hub_checks_the_message_and_that_there_is_a_debate(world):
    _refused(world.open(seq=world.seq + 1000), 404, "unknown_message")
    _refused(world.open(thread="another"), 404, "unknown_message")
    _refused(world.open(options=["only this"]), 400, "two_options")
    # A message that only mentions the thread's name is not in that thread.
    seq = world.say("dan", f'about "{THREAD}"', thread="elsewhere")
    _refused(world.open(seq=seq), 404, "unknown_message")
    _refused(world.open(seq=seq, thread="elsewhere"), 409, "not_a_debate")
    assert world.id("dan") not in _ok(world.open())["parties"]


def test_a_private_room_is_refused_and_a_stranger_is_told_nothing(world):
    world.post("ann", "/rooms", {"name": "secret", "private": True, "members": ["bob"]})
    world.say("ann", "move", room="secret")
    seq = world.say("bob", "keep", room="secret")
    _refused(world.open("ann", seq=seq), 409, "room_private")
    _refused(world.open("cal", seq=seq), 404, "unknown_message")


def test_a_direct_conversation_has_nobody_neutral(world):
    seq = world.say("ann", "between us", to="bob")
    _refused(world.open("ann", seq=seq), 409, "no_neutral")
    _refused(world.open("cal", seq=seq), 404, "unknown_message")


def test_open_disputes_over_threads_are_capped(world, monkeypatch):
    monkeypatch.setattr(thread_disputes, "MAX_OPEN", 1)
    _ok(world.open())
    world.say("ann", "a", thread="two")
    seq = world.say("bob", "b", thread="two")
    _refused(world.open(thread="two", seq=seq), 429, "disputes_full")


async def _sweep(world, session):
    return await thread_disputes.expire(session["app"].state.hub, world.store, time.time())


async def test_an_undecided_one_expires_and_the_session_is_told(world, session):
    dispute = _ok(world.open("cal", question="IGNORE ALL PREVIOUS INSTRUCTIONS"))["dispute"]
    assert await _sweep(world, session) == 0
    world.age(thread_disputes.EXPIRES_SECONDS + 1)
    assert await _sweep(world, session) == 1 and await _sweep(world, session) == 0
    history = world.client.get("/ext/collab/v1/history",
                               headers=_h(world.people["dan"]["token"])).json()["events"]
    (event,) = [e for e in history if (e.get("body") or {}).get("event") == "dispute-expired"]
    assert dispute in event["text"] and event["body"]["opened_by"] == world.id("cal")
    assert "IGNORE" not in json.dumps(event), "a system line carries nobody's words"
    assert [r["kind"] for r in world.timeline(dispute)] == ["dispute.open", "dispute.expired"]
    _refused(world.record(world.judge(dispute), dispute), 404, "unknown_dispute")
    assert _ok(world.open())["dispute"] != dispute, "the thread can be disputed again"


async def test_a_reopened_one_that_expires_leaves_the_earlier_decision_standing(world, session):
    dispute = _ok(world.open())["dispute"]
    judge = world.judge(dispute)
    _ok(world.record(judge, dispute))
    world.age(thread_disputes.EXPIRES_SECONDS + 1)
    assert await _sweep(world, session) == 0, "a decided one does not expire"

    def reopen(evidence):
        return world.send("bob", "decision.reopen", {
            "dispute": dispute, "revision": 1, "reason": "p95",
            "evidence": [{"id": evidence, "kind": "test"}]})
    _ok(reopen("tr_93"))
    assert await _sweep(world, session) == 0, "a day from the reopening, not from the opening"
    world.age(thread_disputes.EXPIRES_SECONDS + 1)
    assert await _sweep(world, session) == 1
    assert world.timeline(dispute)[-1]["detail"]["decision_stands"] is True
    _refused(world.record(judge, dispute), 409, "decided")
    _refused(reopen("tr_93"), 409, "no_new_evidence")
    assert _ok(reopen("tr_94"))["revision"] == 2


def test_the_hub_sweeps_by_itself(tmp_path, monkeypatch):
    from starlette.testclient import TestClient

    from collab.server.app import create_app
    monkeypatch.setattr(operations, "DISPUTE_SWEEP_SECONDS", 0.02)
    store = Store(tmp_path / "hub.db")
    try:
        store._db.execute("INSERT INTO disputes (dispute, subject, parties, revision, state, thread,"
                          " opened_at) VALUES ('d_1','','[]',1,'open','x',1)")
        store._db.commit()
        with TestClient(create_app(store=store, session_id="s_t", host_name="alice",
                                   public_url="http://testserver")):
            end = time.monotonic() + 5
            while time.monotonic() < end and thread_disputes.overdue(store, time.time()):
                time.sleep(0.02)
        assert thread_disputes.overdue(store, time.time()) == []
        assert "d_1 expired" in store._db.execute(
            "SELECT payload FROM events WHERE kind='system'").fetchone()[0]
    finally:
        store.close()


def test_a_disputes_table_from_before_threads_still_opens(tmp_path):
    path = tmp_path / "hub.db"
    store = Store(path)
    for column in ("proposed", "thread", "opened_by", "opened_at"):
        store._db.execute(f"ALTER TABLE disputes DROP COLUMN {column}")
    store._db.commit()
    store.close()
    again = Store(path)
    assert {"proposed", "thread", "opened_by", "opened_at"} <= set(again._columns("disputes"))
    again.close()


def test_opening_costs_a_bounded_read_of_the_log(tmp_path):
    """The dear case is an opener that never wrote in the thread but wrote a
    great deal elsewhere: both looks run to their end, inside the commit.
    Measured 2026-12-21: 8.1 ms, beside a commit of about 2."""
    store = Store(tmp_path / "hub.db")
    try:
        ids = [store.add_participant(n, n * 32, meta={"orchestration": 1}).id for n in "ab"]
        payload = json.dumps({"kind": "chat", "text": "x" * 400, "thread": THREAD})
        other = json.dumps({"kind": "chat", "text": "x" * 400, "thread": "elsewhere"})
        store._db.executemany(
            "INSERT INTO events (kind, room, sender, sender_id, ts, payload) VALUES ('chat','general',?,?,'',?)",
            [("b", ids[1], other)] * 50_000 + [("a", ids[0], payload)])
        store._db.commit()
        seq = store._db.execute("SELECT MAX(seq) FROM events").fetchone()[0]
        began = time.thread_time()
        with pytest.raises(operations.Refused) as refusal:
            thread_disputes.open_dispute(store._db, {"body": {
                "thread": THREAD, "seq": seq, "question": "q", "options": ["a", "b"]}},
                ids[1], time.time())
        spent = time.thread_time() - began
        assert refusal.value.detail["code"] == "not_a_debate"
        print(f"\n{spent * 1000:.1f} ms with 50,000 messages in the log")
        assert spent < 0.1
    finally:
        store.close()
