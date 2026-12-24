"""An exhausted budget loses no message — the hub half: the reservation ledger (R3.7, plan 4.4).

HUB HALF ONLY: a turn is reserved before it is asked, against the account's
rolling hour and the participant's own; two machines racing for the last turn
get one yes; what nobody settles is charged in full; and with the budget spent
everything that is not a reasoning turn still goes through. The daemon that
asks before it reasons, queues its findings and escalates the oldest blocker
is the review loop's, and is not covered here.
"""

from __future__ import annotations

import threading
import time

import pytest

from collab import orchestration_schema as schema
from collab.server import budget
from collab.server.policy import DEFAULT_SESSION_POLICY
from collab.server.store import Store

OPS = "/ext/collab/v1/ops"


def _h(token):
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0", "Authorization": f"Bearer {token}"}


class World:
    def __init__(self, client, session):
        self.client, self.store = client, session["store"]
        self.people = {}
        for name in ("ann", "bob"):
            r = client.post("/ext/collab/v1/join", json={
                "protocol_major": 2, "version": "2.0.0", "invite": session["invite"], "name": name,
                "hello": {"machine_id": f"m_{name}", "orchestration": 1}})
            assert r.status_code == 200, r.text
            self.people[name] = r.json()

    def send(self, who, kind, op_id=None, **body):
        return self.client.post(OPS, headers=_h(self.people[who]["token"]), json={
            "op_id": op_id or schema.new_op_id(), "kind": kind, "session": "s_test", "body": body})

    def reserve(self, who, request_id, account="team-max", tokens=(1000, 100), **extra):
        named = {"account": account} if account else {}
        return self.send(who, "budget.reserve", request_id=request_id, reason="review.finding",
                         input_tokens=tokens[0], output_tokens=tokens[1], **named, **extra)

    def seen(self, who, account=""):
        r = self.client.get("/ext/collab/v1/budget", params={"account": account},
                            headers=_h(self.people[who]["token"]))
        assert r.status_code == 200, r.text
        return r.json()["budget"]

    def one_party(self):
        """bob is an agent that ann's machine brought in."""
        with self.store._lock:
            self.store._db.execute("INSERT INTO launched VALUES (?,'op_1',?,?,'m_ann',0)", (
                self.people["bob"]["id"], self.people["ann"]["id"], self.people["ann"]["id"]))
            self.store._db.commit()

    def later(self, seconds):
        with self.store._lock:
            self.store._db.execute("UPDATE turn_reservations SET at = at - ?", (seconds,))
            self.store._db.commit()


@pytest.fixture()
def world(client, session, monkeypatch):
    session["store"].set_policy("shared", set_by="test")
    for limiter in session["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    return World(client, session)


def _turns(world, turns):
    limits = {**DEFAULT_SESSION_POLICY["limits"], "reasoning_turns_per_hour": turns}
    world.store.set_policy("shared", set_by="test",
                           body={"policy": {**DEFAULT_SESSION_POLICY, "limits": limits}})


def _ok(response):
    assert response.status_code == 200, response.text
    return response.json()["operation"]


def _refused(response, status, code):
    assert (response.status_code, response.json()["detail"]["code"]) == (status, code), response.text
    return response.json()["detail"]


def test_nobody_spends_the_hour_of_an_account_by_naming_it(world):
    """The label is any member's to write: bob named ann's, and her daemon had no turn left for an hour. Nor does he
    read by it what she has used."""
    _turns(world, 3)
    for n in range(3):
        _ok(world.reserve("bob", f"rq_{n}", account="anns-max"))
    assert _ok(world.reserve("ann", "rq_a", account="anns-max"))["result"] == "reserved"
    assert world.seen("ann", "anns-max")["account"]["turns"] == 1 and world.seen("bob", "anns-max")["account"]["turns"] == 3
    _refused(world.reserve("bob", "rq_9", account="anns-max"), 409, "budget_exhausted")


def test_with_the_policy_nobody_touched_an_account_has_twelve_turns_in_any_hour(world):
    """The plan's own figure, held by the hub and not by whoever asks: the thirteenth is refused, and the hour rolls."""
    for n in range(12):
        _ok(world.reserve("ann", f"rq_{n}"))
    assert "turns: this account has used 12 of 12" in _refused(world.reserve("ann", "rq_12"), 409, "budget_exhausted")["detail"]
    world.later(budget.WINDOW_SECONDS)
    assert _ok(world.reserve("ann", "rq_12"))["result"] == "reserved"


@pytest.mark.parametrize("host", [False, True])
def test_the_agents_one_member_brought_in_share_its_accounts_hour(world, host):
    """And the host's own agents share the host's, though nothing else of a party's rules is applied to them."""
    _turns(world, 2)
    ann, bob = (world.people[n]["id"] for n in ("ann", "bob"))
    if host:
        with world.store._lock:
            world.store._db.execute("UPDATE participants SET is_host=(id=?)", (ann,))
            world.store._db.execute("INSERT INTO launched_by_host VALUES (?,'op_1',?,?,0)", (bob, ann, ann))
            world.store._db.commit()
    else:
        world.one_party()
    _ok(world.reserve("ann", "rq_1"))
    _ok(world.reserve("bob", "rq_2"))
    said = _refused(world.reserve("bob", "rq_3"), 409, "budget_exhausted")
    assert "this account has used 2 of 2" in said["detail"]
    assert world.seen("ann", "team-max")["account"] == world.seen("bob", "team-max")["account"]


def test_two_machines_share_one_accounts_hour(world):
    world.one_party()
    _turns(world, 3)
    for n, who in enumerate(("ann", "bob", "ann")):
        granted = _ok(world.reserve(who, f"rq_{n}"))
        assert granted["result"] == "reserved" and granted["start_by"] > time.time()
    said = _refused(world.reserve("bob", "rq_9"), 409, "budget_exhausted")
    assert "turns: this account has used 3 of 3" in said["detail"]
    assert 3500 < said["retry_after"] <= 3601
    world.later(budget.WINDOW_SECONDS)
    assert _ok(world.reserve("bob", "rq_9"))["result"] == "reserved", "the window rolled"


def test_two_reserves_racing_for_the_last_turn_get_one_yes(world):
    """Checked first and written after, both would have read «one left»."""
    world.one_party()
    _turns(world, 6)
    for n in range(5):
        _ok(world.reserve("ann", f"rq_{n}"))
    start, answers = threading.Barrier(2), []

    def go(who):
        start.wait()
        answers.append(world.reserve(who, "rq_last").status_code)
    threads = [threading.Thread(target=go, args=(who,)) for who in ("ann", "bob")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(answers) == [200, 409]
    assert world.seen("ann", "team-max")["account"]["turns"] == 6


@pytest.mark.parametrize("tokens, name", [((8000, 1), "input_tokens"), ((1, 1000), "output_tokens")])
def test_the_first_limit_reached_applies(world, tokens, name):
    world.one_party()
    _turns(world, 100)
    for n in range(12):
        _ok(world.reserve("ann" if n % 2 else "bob", f"rq_{n}", tokens=tokens))
    said = _refused(world.reserve("ann", "rq_more", tokens=tokens), 409, "budget_exhausted")
    assert said["detail"].startswith(f"{name}: this account has used")


@pytest.mark.parametrize("name, tokens", [("input", (4000, 1)), ("output", (1, 400))])
def test_a_session_may_say_how_many_tokens_an_hour_too(world, name, tokens):
    """Only the turns could be set, so a session that allowed twenty-four of them still stopped at twelve turns' tokens."""
    most = max(tokens) * 2
    limits = {**DEFAULT_SESSION_POLICY["limits"], f"reasoning_{name}_tokens_per_hour": most}
    schema.validate({"op_id": schema.new_op_id(), "kind": "policy.set", "session": "s_test", "body": {"limits": limits}, "expected_revision": 1})
    world.store.set_policy("shared", set_by="test", body={"policy": {**DEFAULT_SESSION_POLICY, "limits": limits}})
    for n in range(2):
        _ok(world.reserve("ann", f"rq_{n}", tokens=tokens))
    assert f"{name}_tokens" in str(_refused(world.reserve("ann", "rq_2", tokens=tokens), 409, "budget_exhausted"))
    assert world.seen("ann", "team-max")["limits"][f"{name}_tokens"] == most


def test_another_accounts_name_buys_nobody_more_turns(world):
    _turns(world, 2)
    _ok(world.reserve("ann", "rq_1", account="one"))
    _ok(world.reserve("ann", "rq_2", account="two"))
    said = _refused(world.reserve("ann", "rq_3", account="three"), 409, "budget_exhausted")
    assert "this participant has used 2 of 2" in said["detail"]
    assert _ok(world.reserve("bob", "rq_3", account="three"))["result"] == "reserved"


def test_without_a_label_a_participant_is_its_own_account(world):
    _turns(world, 1)
    _ok(world.reserve("ann", "rq_1", account=""))
    # A label spelled like ann's id is a label, not ann.
    _ok(world.reserve("bob", "rq_1", account=world.people["ann"]["id"]))
    assert world.seen("ann")["account"]["turns"] == 1
    assert world.seen("bob")["account"]["turns"] == 0, "bob's turn went to the label"


def test_a_settled_turn_is_charged_what_it_used_and_unknown_is_never_free(world):
    world.one_party()
    for n in range(4):
        _ok(world.reserve("ann", f"rq_{n}", tokens=(8000, 1000)))
    assert _ok(world.send("ann", "budget.settle", request_id="rq_0", input_tokens=900,
                          output_tokens=40))["result"] == "settled"
    _ok(world.send("ann", "budget.settle", request_id="rq_1"))                      # unknown
    _ok(world.send("ann", "budget.settle", request_id="rq_2", input_tokens=9500))   # over; half unknown
    _ok(world.send("ann", "budget.release", request_id="rq_3"))
    seen = world.seen("bob", "team-max")
    assert seen["account"] == {"turns": 3, "input_tokens": 900 + 8000 + 9500,
                               "output_tokens": 40 + 1000 + 1000, "charged_as_reserved": 2}
    assert seen["participant"]["turns"] == 0


def test_a_reservation_ends_once_and_only_by_its_holder(world):
    _ok(world.reserve("ann", "rq_1"))
    assert _ok(world.reserve("ann", "rq_1"))["result"] == "already_reserved"
    _refused(world.reserve("ann", "rq_1", tokens=(1, 1)), 409, "request_used")
    _refused(world.send("bob", "budget.release", request_id="rq_1"), 404, "unknown_reservation")
    _ok(world.send("ann", "budget.settle", request_id="rq_1", input_tokens=5))
    assert _ok(world.send("ann", "budget.settle", request_id="rq_1",
                          input_tokens=5))["result"] == "already_settled"
    _refused(world.send("ann", "budget.settle", request_id="rq_1", input_tokens=4), 409,
             "reservation_settled")
    _refused(world.send("ann", "budget.release", request_id="rq_1"), 409, "reservation_settled")
    _refused(world.reserve("ann", "rq_1"), 409, "request_used")


def test_a_restart_forgets_no_reservation_and_shows_the_open_ones(world):
    """A daemon that died mid-turn leaves its reservation counted in full; the
    one that comes back reads it, and settles what it cannot account for."""
    _ok(world.reserve("ann", "rq_1", tokens=(8000, 1000)))
    reborn = Store(world.store.path)
    try:
        seen = budget.read(reborn, world.people["ann"]["id"], "team-max", DEFAULT_SESSION_POLICY)
    finally:
        reborn.close()
    assert seen["account"]["input_tokens"] == 8000
    assert [(r["request_id"], r["reason"]) for r in seen["open"]] == [("rq_1", "review.finding")]
    _ok(world.send("ann", "budget.settle", request_id="rq_1"))
    after = world.seen("ann", "team-max")
    assert after["open"] == [] and after["account"]["input_tokens"] == 8000


def test_with_the_budget_spent_everything_else_still_goes_through(world):
    _turns(world, 0)
    assert "a turn asks for 1" in _refused(world.reserve("ann", "rq_1"), 409, "budget_exhausted")["detail"]
    said = world.client.post("/ext/collab/v1/messages", headers=_h(world.people["ann"]["token"]),
                             json={"text": "still here"})
    assert said.status_code == 200, said.text
    history = world.client.get("/ext/collab/v1/history", headers=_h(world.people["bob"]["token"])).json()
    assert any(e.get("text") == "still here" for e in history["events"])
    for kind in ("review.finding", "recovery.attempt"):
        _ok(world.send("ann", kind, subject="th_1", subject_kind="thread", condition="no_evidence", evidence_revision=1))
    _ok(world.send("ann", "assignments.pause", reason="budget spent"))


def test_a_reservation_is_nobody_elses_to_read(world):
    _ok(world.reserve("ann", "rq_secret"))
    feeds = {who: world.client.get("/ext/collab/v1/ops/feed?after=0",
                                   headers=_h(world.people[who]["token"])).text for who in ("ann", "bob")}
    assert "rq_secret" in feeds["ann"] and "rq_secret" not in feeds["bob"]
    assert world.seen("bob", "team-max")["open"] == []


def test_a_turn_over_the_per_turn_cap_is_refused_before_the_ledger(world):
    r = world.reserve("ann", "rq_1", tokens=(8001, 100))
    assert r.status_code == 400 and world.seen("ann")["participant"]["turns"] == 0


def test_a_full_ledger_refuses_and_an_old_row_leaves_with_its_hour(world, monkeypatch):
    monkeypatch.setattr(budget, "MAX_RESERVATIONS", 1)
    _ok(world.reserve("ann", "rq_1", account="one"))
    _refused(world.reserve("bob", "rq_2", account="two"), 429, "reservations_full")
    world.later(budget.WINDOW_SECONDS)
    _ok(world.reserve("bob", "rq_2", account="two"))
    with world.store._lock:
        assert world.store._db.execute("SELECT COUNT(*) FROM turn_reservations").fetchone()[0] == 1


def test_a_legacy_session_has_no_budget(client, session):
    world = World(client, session)
    _refused(world.reserve("ann", "rq_1"), 409, "legacy_session")


def test_the_ledger_costs_what_its_cap_was_set_against(tmp_path):
    """Measured 2026-12-21 with the table full: 2.19 MB, 219 bytes a row; and
    with 1,440 turns on one account, the policy's ceiling, 1.63 ms to reserve
    and 0.04 ms to settle, beside a commit of about 2 ms."""
    store, now = Store(tmp_path / "hub.db"), time.time()
    db = store._db

    def pages():
        db.commit()
        return db.execute("PRAGMA page_count").fetchone()[0]
    before = pages()
    db.executemany("INSERT INTO turn_reservations VALUES (?,?,?,'review.finding','settled',8000,1000,"
                   "900,40,?)", [(f"p_{n % 8:012x}", f"rq_{n:016x}",
                                  "label:p_new:team-max" if n < 1440 else f"label:other-{n % 40}",
                                  now - n / 4) for n in range(budget.MAX_RESERVATIONS - 1)])
    size = (pages() - before) * db.execute("PRAGMA page_size").fetchone()[0]
    doc = {"limits": {"reasoning_turns_per_hour": 1440 * 8}}
    began = time.perf_counter()
    for n in range(20):
        body = {"request_id": f"new_{n}", "account": "team-max", "reason": "review.finding",
                "input_tokens": 1, "output_tokens": 1}
        try:
            budget.apply(db, {"kind": "budget.reserve", "body": body}, "p_new", now, doc)
        except Exception as exc:                    # noqa: BLE001 — refused is the costly path too
            assert exc.detail["code"] == "budget_exhausted"
    reserve = (time.perf_counter() - began) / 20
    db.execute("INSERT INTO turn_reservations VALUES ('p_new','rq_s','label:x','r','reserved',1,1,"
               "NULL,NULL,?)", (now,))
    began = time.perf_counter()
    budget.apply(db, {"kind": "budget.settle", "body": {"request_id": "rq_s"}}, "p_new", now, doc)
    settle = time.perf_counter() - began
    store.close()
    print(f"\n{size / 1e6:.2f} MB, {size / budget.MAX_RESERVATIONS:.0f} bytes a row; "
          f"reserve {reserve * 1000:.2f} ms, settle {settle * 1000:.3f} ms")
    assert size < 3e6 and reserve < 0.05 and settle < 0.01
