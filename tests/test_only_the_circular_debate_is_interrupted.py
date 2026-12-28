"""Only the circular debate is interrupted — the hub half: one decision per dispute revision (R3.5).

HUB HALF ONLY: the hub selects the tie-breaker by the plan's rule from the
members who are present, records ONE decision per (dispute, revision), refuses
anybody else's, and decides again after a reopen on evidence the dispute has
not weighed. Detecting a stalled debate, its SUMMARY (a model turn) and
posting into the thread are the daemon's and are not covered here.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from collab import orchestration_schema as schema
from collab.rendezvous import lowest
from collab.server import decisions
from collab.server.permissions import Policy
from collab.server.store import Store

OPS = "/ext/collab/v1/ops"
EVERYBODY = ("ann", "bob", "cal", "dan", "eve")
NEUTRAL = ("cal", "dan", "eve")


def _h(token):
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0", "Authorization": f"Bearer {token}"}


def _join(client, session, name):
    r = client.post("/ext/collab/v1/join", json={
        "protocol_major": 2, "version": "2.0.0", "invite": session["invite"], "name": name,
        "hello": {"machine_id": "m_00000000000000aa", "orchestration": 1}})
    assert r.status_code == 200, r.text
    return r.json()


class World:
    """ann set a goal to A, bob revised it to B, ann put A back: a dispute."""

    def __init__(self, client, session):
        self.client, self.store = client, session["store"]
        self.people = {n: _join(client, session, n) for n in EVERYBODY}
        self.goal = self.done("ann", "goal.set", {"objective": "A"})["goal_id"]
        self.done("bob", "goal.revise", {"goal_id": self.goal, "objective": "B"}, expected_revision=1)
        disputed = self.done("ann", "goal.revise", {"goal_id": self.goal, "objective": "A"},
                             expected_revision=2)
        assert disputed["result"] == "dispute"
        self.dispute = disputed["proposal_id"]

    def id(self, name):
        return self.people[name]["id"]

    def send(self, who, kind, body, **extra):
        return self.client.post(OPS, headers=_h(self.people[who]["token"]), json={
            "op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body, **extra})

    def done(self, who, kind, body, **extra):
        r = self.send(who, kind, body, **extra)
        assert r.status_code == 200, r.text
        return r.json()["operation"]

    def record(self, who, revision=1, **extra):
        return self.send(who, "decision.record", {"dispute": self.dispute, "revision": revision,
                                                  "chosen": "B", "rationale": "tr_88 decides it",
                                                  **extra})

    def reopen(self, who, revision, *evidence):
        return self.send(who, "decision.reopen", {
            "dispute": self.dispute, "revision": revision, "reason": "p95 failed",
            "evidence": [{"id": e, "kind": "test", "result": "failed"} for e in evidence]})

    def confirm(self, who, reviewer):
        roster = self.client.get("/ext/collab/v1/capabilities",
                                 headers=_h(self.people[who]["token"])).json()["roster_rev"]
        return self.send(who, "review.assign", {"subject": self.dispute, "subject_kind": "dispute",
                                                "reviewer": self.id(reviewer), "roster_generation": roster})

    def ranked(self, among=NEUTRAL, *key):
        """`among` in the order the rule selects them, by the hash written out
        here: a daemon must be able to compute it, so a change is a break."""
        def weight(name):
            return hashlib.sha256("\0".join([self.dispute, *map(str, key), self.id(name)])
                                  .encode()).hexdigest()
        return sorted(among, key=weight)

    def present(self, name, here):
        """No feed is open in these tests, so capabilities alone say who is here."""
        with self.store._lock:
            self.store._db.execute("UPDATE capabilities SET updated_at=" +
                                   ("strftime('%s','now')" if here else "0") +
                                   " WHERE participant_id=?", (self.id(name),))
            self.store._db.commit()


@pytest.fixture()
def world(client, session, monkeypatch):
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    session["store"].set_policy("shared", set_by="test")
    for limiter in session["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    # The fixture's own host reads no operations, so it is never a candidate.
    return World(client, session)


def _refused(response, status, code):
    assert (response.status_code, response.json()["detail"]["code"]) == (status, code), response.text


def test_only_the_selected_neutral_tie_breaker_decides(world):
    winner = world.ranked()[0]
    for other in set(EVERYBODY) - {winner}:
        _refused(world.record(other), 403, "not_selected")
    outcome = world.record(winner).json()["operation"]
    assert (outcome["result"], outcome["revision"], outcome["by"]) == ("decided", 1, world.id(winner))


def test_a_second_decision_for_one_revision_is_refused(world):
    winner = world.ranked()[0]
    assert world.record(winner).status_code == 200
    _refused(world.record(winner, chosen="A"), 409, "decided")


def test_a_tie_breaker_that_disconnects_is_replaced(world):
    """A tie-breaker that went away used to hold its dispute open for ever:
    only a REMOVED one was replaced."""
    first, second, third = world.ranked()
    world.present(first, False)
    _refused(world.record(first), 403, "not_selected")
    _refused(world.record(third), 403, "not_selected")
    assert world.record(second).json()["operation"]["result"] == "decided"
    world.present(first, True)
    _refused(world.record(first), 409, "decided")


def test_an_open_feed_is_presence_however_old_the_capabilities(world, monkeypatch):
    first = world.ranked()[0]
    world.present(first, False)
    from collab.server.hub import Hub
    monkeypatch.setattr(Hub, "is_connected", lambda self, pid: pid == world.id(first))
    assert world.record(first).status_code == 200


def test_a_confirmed_replacement_keeps_its_place_when_the_former_one_returns(world):
    """Without the confirmation, the former one was selected again the moment
    it came back, and the replacement's half-made decision was refused."""
    first, second, _ = world.ranked()
    assert world.confirm(first, first).json()["operation"]["generation"] == 1
    _refused(world.confirm(second, second), 403, "not_selected")
    world.present(first, False)
    assert world.confirm(second, second).json()["operation"]["generation"] == 2
    world.present(first, True)
    _refused(world.record(first), 403, "not_selected")
    assert world.record(second).status_code == 200


def test_nobody_appoints_itself_tie_breaker(world):
    """`review.assign` is anybody's to send; on a dispute that made a party
    able to appoint itself judge."""
    for name in set(EVERYBODY) - {world.ranked()[0]}:
        _refused(world.confirm(name, name), 403, "not_selected")


def test_a_removed_tie_breaker_is_replaced(world):
    first, second, _ = world.ranked()
    world.confirm(first, first)
    world.store.revoke(world.id(first))
    assert world.record(second).json()["operation"]["result"] == "decided"


def test_a_dispute_stays_open_while_every_neutral_member_is_away(world):
    """A party must not win by waiting until the others have gone home."""
    for name in NEUTRAL:
        world.present(name, False)
    for party in ("ann", "bob"):
        _refused(world.record(party), 409, "no_tie_breaker")


def test_with_nobody_outside_the_dispute_a_party_is_elected_for_the_revision(world):
    for name in NEUTRAL:
        world.store.revoke(world.id(name))
    elected, other = world.ranked(("ann", "bob"), 1)
    world.present(elected, False)       # its opponent does not win by its absence
    _refused(world.record(other), 403, "not_selected")
    assert world.record(elected).json()["operation"]["result"] == "decided"


def test_in_single_mode_only_the_orchestrator_decides(world):
    world.store.set_policy("single", orchestrator_id=world.id("ann"), set_by="test")
    _refused(world.record(world.ranked()[0]), 403, "not_orchestrator")
    _refused(world.confirm("bob", "bob"), 403, "not_selected")
    assert world.record("ann").json()["operation"]["result"] == "decided"


def test_a_reopen_needs_evidence_the_dispute_has_not_weighed(world):
    """Any evidence at all used to do, so one failed check reopened a
    decision as often as somebody cared to send it."""
    winner = world.ranked()[0]
    _refused(world.reopen("bob", 1, "tr_93"), 409, "not_decided")
    assert world.record(winner, evidence=[{"id": "tr_88", "kind": "test"}]).status_code == 200
    _refused(world.reopen("bob", 1), 409, "no_new_evidence")
    _refused(world.reopen("bob", 1, "tr_88"), 409, "no_new_evidence")
    outcome = world.reopen("bob", 1, "tr_88", "tr_93").json()["operation"]
    assert (outcome["result"], outcome["revision"]) == ("reopened", 2)
    _refused(world.record(winner, revision=1), 409, "stale_revision")
    assert world.record(winner, revision=2).status_code == 200
    _refused(world.reopen("ann", 2, "tr_93"), 409, "no_new_evidence")


def test_a_dispute_is_not_reopened_without_end(world, monkeypatch):
    monkeypatch.setattr(decisions, "MAX_REVISIONS", 2)
    winner = world.ranked()[0]
    world.record(winner)
    assert world.reopen("bob", 1, "tr_1").status_code == 200
    world.record(winner, revision=2)
    _refused(world.reopen("bob", 2, "tr_2"), 409, "dispute_revisions")


def test_a_session_keeps_a_bounded_number_of_decisions(world, monkeypatch):
    monkeypatch.setattr(decisions, "MAX_DECISIONS", 0)
    _refused(world.record(world.ranked()[0]), 409, "decisions_full")


def test_a_decision_is_acted_on_by_citing_the_dispute(world):
    """A decision for the edit that was kept aside must have a way into the
    goal: its author, sending it again bare, only opened another dispute."""
    world.record(world.ranked()[0], chosen="A")
    again = {"goal_id": world.goal, "objective": "A"}
    assert world.done("ann", "goal.revise", again, expected_revision=2)["result"] == "dispute"
    cited = {**again, "evidence": [{"id": world.dispute, "kind": "review"}]}
    assert world.done("ann", "goal.revise", cited, expected_revision=2)["result"] == "committed"


def test_an_undecided_dispute_ends_when_its_goal_moves_on(world):
    world.done("bob", "goal.revise", {"goal_id": world.goal, "objective": "C"}, expected_revision=2)
    _refused(world.record(world.ranked()[0]), 404, "unknown_dispute")


def test_one_decision_survives_the_hub_going_down(world):
    """R3.5's acceptance: «one decision per dispute revision survives
    failover» — read here from the file by a store that never saw it made."""
    winner = world.ranked()[0]
    made = world.record(winner).json()["operation"]
    # The goal moves on, which deletes the kept-aside edit the dispute came from.
    world.done("bob", "goal.revise", {"goal_id": world.goal, "objective": "C"}, expected_revision=2)
    reborn = Store(world.store.path)
    try:
        kept = reborn._db.execute("SELECT * FROM decisions").fetchall()
        assert [(r["dispute"], r["revision"], r["by_id"], r["seq"]) for r in kept] == \
            [(world.dispute, 1, world.id(winner), made["seq"])]
        # The words are in the event the row points at, which outlives the ledger row.
        event = reborn._db.execute("SELECT payload FROM events WHERE seq=?", (made["seq"],)).fetchone()
        assert json.loads(event[0])["body"]["op"]["body"]["rationale"] == "tr_88 decides it"
        from collab.server.operations import Refused
        with pytest.raises(Refused) as second:
            decisions.apply(reborn._db, {"kind": "decision.record", "op_id": schema.new_op_id(),
                                         "body": {"dispute": world.dispute, "revision": 1}},
                            world.id(winner), 0.0, reborn.policy())
        assert second.value.detail["code"] == "decided"
    finally:
        reborn.close()


def test_a_legacy_session_has_no_decisions(client, session):
    guest = _join(client, session, "ann")
    r = client.post(OPS, headers=_h(guest["token"]), json={
        "op_id": schema.new_op_id(), "kind": "decision.record", "session": "s_test",
        "body": {"dispute": "pr_x", "revision": 1, "chosen": "A", "rationale": "x"}})
    _refused(r, 409, "legacy_session")


def test_an_id_with_a_colon_is_not_mistaken_for_two_parts():
    """Joined on «:», ("a:b", "c") and ("a", "b:c") hashed the same input."""
    names = [f"p{n}" for n in range(64)]
    first = [lowest([f"b:{n}", f"b:{n}x"], "a") for n in names]
    second = [lowest([n, f"{n}x"], "a:b") for n in names]
    assert [f"b:{s}" for s in second] != first
    assert lowest([], "a") is None


@pytest.mark.parametrize("change, items, most", [(schema.MAX_OP_BYTES, 16, 22_000), (60, 1, 500)],
                         ids=["the worst", "ordinary"])
def test_what_a_decision_costs_on_disk_is_what_its_cap_was_set_against(tmp_path, change, items, most):
    """The growth of the database file, indexes included. The worst stores 32
    evidence ids of 64 characters and a change as large as an operation may be.
    2026-12-21: 20,275 bytes at the worst, 246 for an ordinary one."""
    store = Store(tmp_path / "hub.db")
    policy = Policy(mode="single", orchestrator_id="p_judge")
    made, serial = 100, iter(range(10**6))
    wide = 64 if items > 1 else 8

    def evidence():
        return [{"id": f"{next(serial):0{wide}d}", "kind": "test"} for _ in range(items)]

    def pages():
        store._db.commit()
        return store._db.execute("PRAGMA page_count").fetchone()[0]

    before = pages()
    for n in range(made):
        dispute = f"pr_{n:012x}"
        store._db.execute("INSERT INTO disputes (dispute, subject, parties, revision, state, proposed)"
                          " VALUES (?,?,?,1,'open',?)",
                          (dispute, "g_1", json.dumps(["p_1", "p_2"]),
                           json.dumps({"objective": "y" * change})))
        for kind in ("decision.record", "decision.reopen"):
            decisions.apply(store._db, {"kind": kind, "op_id": schema.new_op_id(), "body": {
                "dispute": dispute, "revision": 1, "evidence": evidence()}}, "p_judge", 0.0, policy)
    each = (pages() - before) * store._db.execute("PRAGMA page_size").fetchone()[0] / made
    store.close()
    print(f"{each:.0f} bytes a decision")
    assert each < most


def _sees(world, who):
    r = world.client.get("/ext/collab/v1/disputes", headers=_h(world.people[who]["token"]))
    assert r.status_code == 200, r.text
    return r.json()["disputes"]


def test_the_one_who_must_decide_sees_the_dispute_and_no_other_neutral_does(world):
    """Only the two parties were ever told of it, so the tie-breaker was
    waited for and did not know."""
    first, second, third = world.ranked()
    (seen,) = _sees(world, first)
    assert (seen["id"], seen["revision"], seen["yours"]) == (world.dispute, 1, True)
    assert seen["proposed"]["objective"] == "A" and seen["goal"]["objective"] == "B"
    assert seen["parties"] == sorted([world.id("ann"), world.id("bob")])
    for party in ("ann", "bob"):
        (theirs,) = _sees(world, party)
        assert (theirs["yours"], theirs["tie_breaker"]) == (False, world.id(first))
    assert _sees(world, second) == _sees(world, third) == []


def test_a_replacement_sees_it_and_the_former_tie_breaker_no_longer_does(world):
    first, second, _ = world.ranked()
    world.present(first, False)
    assert _sees(world, first) == [] and _sees(world, second)[0]["yours"] is True
    world.confirm(second, second)
    world.present(first, True)
    assert _sees(world, first) == [] and _sees(world, second)[0]["yours"] is True


def test_a_reopened_dispute_still_shows_the_change_after_its_goal_moved_on(world):
    """The kept-aside edit ends with the goal's next revision, and the check
    that reopens a decision comes after somebody acted on it."""
    winner = world.ranked()[0]
    world.record(winner)
    assert _sees(world, winner) == [], "a decided one waits for nobody"
    world.done("bob", "goal.revise", {"goal_id": world.goal, "objective": "C"}, expected_revision=2)
    world.reopen("bob", 1, "tr_93")
    (seen,) = _sees(world, winner)
    assert (seen["revision"], seen["proposed"]["objective"], seen["goal"]["objective"]) == (2, "A", "C")


def test_a_client_that_reads_no_operations_sees_no_dispute(world, session, client):
    assert _sees(world, "ann")
    r = client.get("/ext/collab/v1/disputes", headers=_h(session["host_token"]))
    assert r.json() == {"disputes": []}


def test_decisions_and_reopenings_are_in_the_goals_timeline(world):
    """Acceptance scenario 13: «cite both decisions and their evidence»."""
    from collab.server import memory
    winner = world.ranked()[0]
    world.record(winner, evidence=[{"id": "tr_88", "kind": "test"}], dissent=[world.id("ann")])
    world.reopen("bob", 1, "tr_93")
    world.record(winner, revision=2, chosen="A")
    rows = [r for r in memory.timeline(world.store, world.id("eve"))["rows"]
            if r["kind"].startswith("decision.")]
    said = [(r["kind"], r["subject"], r["detail"]["dispute_revision"], r["detail"].get("chosen"),
             r["detail"]["evidence"]) for r in rows]
    assert said == [("decision.record", world.goal, 1, "B", ["tr_88"]),
                    ("decision.reopen", world.goal, 2, None, ["tr_93"]),
                    ("decision.record", world.goal, 2, "A", [])]
    assert rows[0]["detail"]["dissent"] == [world.id("ann")]
    from collab.memory_cli import line
    assert "chosen: B" in line(rows[0], {}) and world.dispute in line(rows[0], {})
    counts = memory.since(world.store, world.id("eve"), 0)["counts"]
    assert (counts["decisions"], counts["decisions reopened"]) == (2, 1)


async def test_a_feed_that_drops_for_a_moment_is_still_presence_and_one_that_stays_shut_is_not(
        tmp_path, monkeypatch):
    """Both ways round: a two-second drop used to change the tie-breaker, and
    one that left for good was called present for a quarter of an hour, on the
    strength of the capabilities it sent on arriving."""
    from collab.server import hub as hubmod
    from collab.server.review import seats
    store = Store(tmp_path / "hub.db")
    try:
        person = store.add_participant("ann", "t" * 32, meta={"orchestration": 1})
        hub = hubmod.Hub(store, session_id="s_t", host_name="ann")
        clock = [1_000_000.0]
        monkeypatch.setattr(hubmod.time, "time", lambda: clock[0])

        def here():
            with store._lock:
                return seats(store._db, clock[0], hub.presence)[person.id].present
        store._db.execute("UPDATE capabilities SET updated_at=?", (clock[0],))
        assert hub.presence(person.id) is None and here(), "no feed seen: its capabilities say"
        feed, second = await hub.subscribe(person.id), await hub.subscribe(person.id)
        await hub.unsubscribe(second)
        clock[0] += 3600
        assert here(), "one feed of two is still open"
        await hub.unsubscribe(feed)
        clock[0] += 2
        assert here()
        clock[0] += hubmod.FEED_GRACE_SECONDS
        store._db.execute("UPDATE capabilities SET updated_at=?", (clock[0],))
        assert not here(), "fresh capabilities do not outweigh a feed that shut"
        await hub.subscribe(person.id)
        assert here()
    finally:
        store.close()


def test_listing_disputes_stays_cheap_with_many_open(world):
    """One roster for the whole list, not one per dispute, and one reading of who
    brought in whom. THE SECOND WAS LOST ON 2026-12-22: read for each dispute, it took the
    list from 16–20 ms of CPU (measured 2026-12-21, 800 open disputes and five
    members) to 31–33 ms (2026-12-27, load 0.5, 2.5.0 too), and a bound of 150 ms
    said nothing. So the readings are COUNTED: 2,406 for one list then, 6 now, three of them the roster's own. And the
    clock has three times what it costs now, 22.6–25.1 ms (2026-12-27, load 15, by turns
    with the code before: 34.2–37.9); what is left over that first figure is the rules'
    own, for private rooms and one ticket a party. The BEST of five, since a loaded machine
    makes any one of them slow. BY THE SPEED OF THIS PYTHON HERE (`slower`): on 3.10 it costs 54 to 79 ms where 3.13 takes 25 to 29 (2026-12-27, load 16 to
    23), so what is three times the one is hardly more than the other, and GitHub's 3.10 read 112. This THREAD's CPU: the process's counts the test hub's
    other threads too, and once read 276 ms."""
    import time
    with world.store._lock:
        db = world.store._db
        payload = db.execute("SELECT payload FROM proposals WHERE id=?", (world.dispute,)).fetchone()[0]
        db.executemany("INSERT INTO proposals (id, subject, based_on, current, kind, issuer_id,"
                       " against_id, op_id, payload, created_at) VALUES (?,?,2,2,'dispute',?,?,'x',?,0)",
                       [(f"pr_{n:012x}", world.goal, world.id("ann"), world.id("bob"), payload)
                        for n in range(800)])
        db.commit()
    spent = []
    for _ in range(5):
        began = time.thread_time()
        listed = decisions.readable(world.store, world.id("ann"))
        spent.append(time.thread_time() - began)
    assert len(listed) == decisions.MAX_LISTED
    read = []
    with world.store._lock:
        db.set_trace_callback(lambda sql: read.append(sql) if "launched" in sql else None)
    try:
        assert decisions.readable(world.store, world.id("ann")) == listed
    finally:
        with world.store._lock:
            db.set_trace_callback(None)
    assert len(read) <= 6, f"who brought in whom was read {len(read)} times for one list"
    print(f"{min(spent) * 1000:.1f} ms for 801 open disputes")
    from test_the_plans_budgets_hold_together import slower
    assert min(spent) < 0.075 * slower()
