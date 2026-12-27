"""S2.6: the invite a launch's executor gets, and who the agent it brings in may count as.

The hub's part, through its own routes: each refusal is the answer to the request as the hub gets it. What the
station and the daemon do with the invite is in test_a_remote_launch_is_the_machines_owners_to_allow.
"""
from __future__ import annotations

import itertools
import json
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from collab import orchestration_schema as schema, parties
from collab.server import launch_invites as L
from collab.server.policy import DEFAULT_SESSION_POLICY, validate_layer
from test_a_private_rooms_work_is_reviewed_and_decided_among_its_members import world as private_room  # noqa: F401
from test_an_operation_repeated_is_one_operation import _code, _headers, _join, _post

V1 = "/ext/collab/v1"
HERE, THERE = "m_00000000000000aa", "m_00000000000000bb"


class Session:
    """ann hosts nothing and asks; cal's machine carries out, and lets others start agents; dee is on neither."""

    def __init__(self, client, session):
        self.client, self.store, self.invite, self.host = client, session["store"], session["invite"], session["host_token"]
        for limiter in session["app"].state.operation_budgets.values():
            limiter.limit = 10**6
        self.people = {"ann": _join(client, session, "ann", machine=HERE), "cal": _join(client, session, "cal", machine=THERE),
                       "dee": _join(client, session, "dee", machine="m_00000000000000cc")}
        self.policy()
        self.station("allow")

    def policy(self, **fields):
        self.store.set_policy("shared", set_by="test", body={"policy": {**DEFAULT_SESSION_POLICY, **fields}})

    def station(self, mode, record=True):
        with self.store._lock:                      # the owner's yes, as its key's approval leaves it
            self.store._db.execute("DELETE FROM remote_launch_grants")
            if mode and record:
                self.store._db.execute("INSERT INTO remote_launch_grants VALUES (?,?,?,'ar_test',0)",
                                       (self.people["cal"]["id"], THERE, mode))
            self.store._db.commit()
        doc = {"rev": int(time.time() * 1000) % 10**9, "cli": "codex", **({"station": {"remote_launch": mode}} if mode else {})}
        r = self.client.put(f"{V1}/capabilities", headers=_headers(self.people["cal"]["token"]), json=doc)
        assert r.status_code == 200, r.text

    def launch(self, who="ann", machine=THERE, **body):
        op = {"op_id": schema.new_op_id(), "kind": "launch.request", "session": "s_test", "target": {"machine": machine},
              "body": body or {"slot": "builder", "agent_kind": "codex"}}
        r = _post(self.client, self.people[who]["token"], op)
        assert r.status_code == 200, r.text
        return op["op_id"]

    def status(self, of, state, who="cal"):
        r = _post(self.client, self.people[who]["token"], {
            "op_id": schema.new_op_id(), "kind": "launch.status", "session": "s_test", "body": {"of": of, "state": state}})
        assert r.status_code == 200, r.text

    def ask(self, op_id, who="cal", name="builder", kind="codex"):
        return self.client.post(f"{V1}/launches/{op_id}/invite", headers=_headers(self.people[who]["token"]),
                                json={"name": name, "agent_kind": kind})

    def invited(self, op_id, **kw):
        r = self.ask(op_id, **kw)
        assert r.status_code == 200, r.text
        return r.json()["invite"]

    def join(self, code, name="builder", kind="codex", machine=THERE, **extra):
        return self.client.post(f"{V1}/join", json={
            "protocol_major": 2, "version": "2.0.0", "invite": code, "name": name,
            "hello": {"agent_kind": kind, "machine_id": machine, "orchestration": 1}, **extra})

    def entered(self):
        return sorted(p.name for p in self.store.participants() if p.name not in ("ann", "cal", "dee") and not p.is_host)

    def told(self):
        with self.store._lock:
            rows = self.store._db.execute("SELECT payload FROM events WHERE kind IN ('system','hello') ORDER BY seq").fetchall()
        return [json.loads(r[0]) for r in rows]


@pytest.fixture
def session_(client, session, monkeypatch):
    made = Session(client, session)
    # The askings of one test are not a flood; the limit has a test of its own.
    monkeypatch.setattr("collab.server.auth.RateLimiter.allow", lambda self, key: True)
    return made


# -- the way in ------------------------------------------------------------------------------

def test_one_launch_brings_one_agent_in_and_the_room_is_told_first(session_):
    op = session_.launch()
    joined = session_.join(session_.invited(op))
    assert joined.status_code == 200 and session_.entered() == ["builder"]
    told = session_.told()[-2:]
    assert told[0]["kind"] == "system" and told[1]["kind"] == "hello", "announced, and then there"
    assert told[0]["text"].startswith("ann asked for an agent on cal's machine (") and "joins as builder" in told[0]["text"]
    roster = session_.client.get(f"{V1}/participants", headers=_headers(session_.people["dee"]["token"])).json()["participants"]
    marks = {p["name"]: p.get("launched") for p in roster}
    ann, cal = session_.people["ann"]["id"], session_.people["cal"]["id"]
    assert marks["builder"] == {"op": op, "by": ann, "on": cal, "party": cal, "asked": [ann]}
    assert marks["cal"] is None and not next(p for p in roster if p["name"] == "builder")["is_host"]


def test_a_members_own_machine_may_bring_its_own_agent_in(session_):
    """`collab bring` by a guest: the executor is whoever asked. No `remote-launch` is needed for one's own."""
    session_.station(None)
    op = session_.launch(who="cal")
    assert session_.join(session_.invited(op)).status_code == 200
    assert "cal asked for an agent on their own machine" in session_.told()[-2]["text"]


def test_a_kind_without_a_slot_takes_the_executors_name_for_it(session_):
    op = session_.launch(agent_kind="codex")
    assert _code(session_.ask(op, kind="gemini")) == "another_slot"
    assert session_.join(session_.invited(op, name="codex-1"), name="codex-1").status_code == 200


# -- who gets no invite ----------------------------------------------------------------------

@pytest.mark.parametrize("mode, says", [("no", "denied in this session"), ("legacy", "keeps its rules")])
def test_a_session_that_denies_it_or_is_older_admits_nobody_so(session_, mode, says):
    op = session_.launch()
    if mode == "legacy":
        with session_.store._lock:
            session_.store._db.execute("DELETE FROM session_policy")
            session_.store._db.commit()
    else:
        session_.policy(agents_from_other_machines=False)
    r = session_.ask(op)
    assert _code(r) == "agents_not_admitted" and says in r.json()["detail"]["detail"]


def test_the_sessions_own_link_is_another_door_and_rotating_it_is_what_closes_it(session_):
    """What docs/security.md says of it (R12-4), held here so that the page changes if this does."""
    session_.policy(agents_from_other_machines=False)
    for n in range(3):
        assert session_.join(session_.invite, name=f"x{n}").status_code == 200
    roster = session_.client.get(f"{V1}/participants", headers=_headers(session_.people["dee"]["token"])).json()["participants"]
    assert not [p for p in roster if "launched" in p]
    _rotated(session_)
    assert session_.join(session_.invite, name="x3").status_code == 401


def test_the_switch_is_a_policy_field_that_absent_is_yes_and_any_no_wins():
    from collab.server.policy import Layer, narrowest
    assert "agents_from_other_machines" not in DEFAULT_SESSION_POLICY
    say = lambda *docs: narrowest(*(Layer(str(n), doc) for n, doc in enumerate(docs)))["agents_from_other_machines"]
    yes, no = {"agents_from_other_machines": True}, {"agents_from_other_machines": False}
    assert validate_layer(yes) == yes
    assert (say(), say({}), say(yes), say({}, yes), say(yes, no), say(no)) == (True, True, True, True, False, False)


@pytest.mark.parametrize("who", ["ann", "dee"])
def test_only_the_executor_may_ask(session_, who):
    assert _code(session_.ask(session_.launch(), who=who)) == "not_the_executor"
    assert _code(session_.ask("op_" + "0" * 32, who=who)) == "not_the_executor", "and hears no more of one that is not there"


def test_a_launch_that_is_over_gives_none(session_):
    for state in ("failed", "unavailable", "needs_local_action", "joined"):
        op = session_.launch()
        session_.status(op, state)
        assert _code(session_.ask(op)) == "ended"
    op = session_.launch()
    with session_.store._lock:
        session_.store._db.execute("UPDATE operations SET expires_at=? WHERE op_id=?", (time.time() - 1, op))
        session_.store._db.commit()
    assert _code(session_.ask(op)) == "expired"


@pytest.mark.parametrize("kw", [{"name": "other"}, {"kind": "gemini"}])
def test_another_slot_or_kind_than_the_launch_names_is_refused(session_, kw):
    assert _code(session_.ask(session_.launch(), **kw)) == "another_slot"


def test_a_name_somebody_has_is_refused(session_):
    for name in ("dee", "dee\u200d"):
        assert session_.ask(session_.launch(agent_kind="codex"), name=name).status_code in (400, 409)


def test_a_flood_of_askings_is_refused_before_anything_is_read(client, session, monkeypatch):
    made = Session(client, session)
    op, reads = made.launch(), []
    monkeypatch.setattr(L, "issue", lambda *a: reads.append(1) or {})
    codes = [made.ask(op).status_code for _ in range(30)]
    assert codes.count(200) == len(reads) == L.ASKS_PER_MINUTE and codes[-1] == 429


def test_the_limit_is_the_members_and_not_each_agents_own(session_):
    """Each of the sixteen brought in was an issuer with sixteen of its own (R12-1)."""
    session_.policy(limits={**DEFAULT_SESSION_POLICY["limits"], "launches_per_hour": 3})
    for n in range(2):
        name = f"a{n}"
        session_.people[name] = session_.join(session_.invited(session_.launch(who="cal", agent_kind="codex"), name=name),
                                              name=name).json()
    # The first of them goes on where cal left off, on the same machine: one more, and no more.
    op = session_.launch(who="a0", agent_kind="codex")
    waiting = session_.launch(who="a1", agent_kind="codex")
    late = session_.invited(waiting, who="a1", name="b1")
    assert session_.join(session_.invited(op, who="a0", name="b0"), name="b0").status_code == 200
    r = session_.join(late, name="b1")
    assert (r.status_code, _code(r)) == (429, "limit_reached"), "counted where it is spent, not only where it is given"
    assert _code(session_.ask(session_.launch(who="a0", agent_kind="codex"), who="a0", name="b2")) == "limit_reached"
    session_.store.revoke(next(p.id for p in session_.store.participants() if p.name == "b0"))
    assert session_.join(late, name="b1").status_code == 429, "one removed again was brought in all the same"
    with session_.store._lock:
        session_.store._db.execute("UPDATE launched SET at=at-3601")
        session_.store._db.commit()
    assert session_.join(late, name="b1").status_code == 200 and session_.entered() == ["a0", "a1", "b1"]


def test_nobody_uses_up_another_members_launches(session_):
    """ann asked for three on cal's machine, and cal could start nothing there for an hour (R14-5)."""
    session_.policy(limits={**DEFAULT_SESSION_POLICY["limits"], "launches_per_hour": 3})

    def brought(who, name):
        r = session_.ask(session_.launch(who=who, agent_kind="codex"), name=name,
                         who="cal" if who in ("ann", "dee") else who)      # one on that machine starts its own
        if r.status_code != 200:
            return _code(r)
        session_.people[name] = session_.join(r.json()["invite"], name=name).json()
        return "in"
    assert [brought("ann", f"a{n}") for n in range(2)] == ["in"] * 2
    # What came in for ann, on cal's machine and of cal's party, asks for more: that is ann's third, and ann's fourth.
    assert [brought("a0", "a2"), brought("a1", "a3"), brought("ann", "a4")] == ["in", "limit_reached", "limit_reached"]
    assert [brought("cal", f"c{n}") for n in range(3)] == ["in"] * 3, "and cal has its own three"
    assert brought("c0", "c4") == "limit_reached" and brought("dee", "d0") == "in"


# -- one that was given ----------------------------------------------------------------------

def test_it_is_used_once_by_two_at_once(session_):
    code = session_.invited(session_.launch())
    with ThreadPoolExecutor(4) as pool:
        codes = sorted(r.status_code for r in pool.map(lambda _: session_.join(code), range(4)))
    assert codes[0] == 200 and all(c in (401, 409) for c in codes[1:]) and session_.entered() == ["builder"]


def test_ten_connections_with_one_invite_tell_the_room_once(session_, monkeypatch):
    """Eight announcements were made for the one agent that entered (R12-5)."""
    code, before = session_.invited(session_.launch()), len(session_.told())
    publish = session_.client.app.state.hub.publish

    async def slowly(env, **kw):                    # the others arrive while the first is being told of
        if env.kind == "system":
            import asyncio
            await asyncio.sleep(0.3)
        return await publish(env, **kw)
    monkeypatch.setattr(session_.client.app.state.hub, "publish", slowly)
    with ThreadPoolExecutor(10) as pool:
        codes = sorted(r.status_code for r in pool.map(lambda _: session_.join(code), range(10)))
    assert codes[0] == 200 and all(c in (401, 409) for c in codes[1:])
    assert [e["kind"] for e in session_.told()[before:]] == ["system", "hello"] and session_.entered() == ["builder"]


def test_asked_again_the_earlier_one_admits_nobody_and_three_times_is_enough(session_):
    op = session_.launch()
    first, second, third = (session_.invited(op) for _ in range(3))
    assert _code(session_.ask(op)) == "asked_enough"
    assert session_.join(first).status_code == session_.join(second).status_code == 401
    assert session_.join(third).status_code == 200
    assert _code(session_.ask(op)) in ("used", "asked_enough", "name_taken")


@pytest.mark.parametrize("kw", [{"name": "other"}, {"kind": "gemini"}, {"kind": None}, {"machine": HERE}])
def test_it_admits_only_what_it_was_given_for_and_a_mistake_does_not_spend_it(session_, kw):
    code = session_.invited(session_.launch())
    assert _code(session_.join(code, **kw)) == "not_what_was_asked" and session_.entered() == []
    assert session_.join(code).status_code == 200


def _executor_gone(s):
    s.store.revoke(s.people["cal"]["id"])


def _rotated(s):
    s.store.replace_invite("another-link")


CLOSED = {
    "the launch ended": lambda s, op: s.status(op, "failed"),
    "the owner turned remote-launch off": lambda s, op: s.station(None),
    "its approval ended, and it says allow still": lambda s, op: s.station("allow", record=False),
    "the switch was turned off": lambda s, op: s.policy(agents_from_other_machines=False),
    "the session was paused": lambda s, op: s.policy(paused=True),
    "the executor was removed": lambda s, op: _executor_gone(s),
    "the asker was removed": lambda s, op: s.store.revoke(s.people["ann"]["id"]),
    "the host rotated the link": lambda s, op: _rotated(s),
    "its time ran out": lambda s, op: s.store._db.execute("UPDATE launch_invites SET expires_at=0") and s.store._db.commit(),
}


@pytest.mark.parametrize("what", CLOSED)
def test_what_closes_the_door_in_between_closes_it(session_, what):
    op = session_.launch()
    code = session_.invited(op)
    CLOSED[what](session_, op)
    before = len(session_.told())
    assert session_.join(code).status_code in (401, 403, 409) and session_.entered() == []
    assert len(session_.told()) == before, "and nobody is told of one that did not come"


def test_an_agent_that_is_let_in_nowhere_for_a_pause_is_told_what_lifts_it(session_):
    code = session_.invited(session_.launch())
    session_.policy(paused=True)
    said = session_.join(code)
    assert said.status_code == 409 and "`collab unpause` lifts it" in said.text, said.text


def test_what_closes_it_after_the_room_was_told_closes_it_too(session_, monkeypatch):
    """The last asking is in the transaction that adds the member."""
    op = session_.launch()
    code, announce = session_.invited(op), L.Entry.announcement

    def meanwhile(self):
        found = announce(self)
        with session_.store._lock:                  # as a PUT /capabilities without it would, on the hub's own loop
            session_.store._db.execute("UPDATE capabilities SET doc='{}' WHERE participant_id=?", (session_.people["cal"]["id"],))
            session_.store._db.commit()
        return found
    monkeypatch.setattr(L.Entry, "announcement", meanwhile)
    assert _code(session_.join(code)) == "remote_not_enabled" and session_.entered() == []
    assert session_.told()[-1]["text"] == "builder did not join after all", "whoever was told of it is told that too"
    session_.station("allow")
    monkeypatch.setattr(L.Entry, "announcement", announce)
    assert session_.join(code).status_code == 200, "not spent: neither happened"


def test_a_room_that_cannot_be_told_lets_nobody_in(session_, monkeypatch):
    code, publish = session_.invited(session_.launch()), session_.client.app.state.hub.publish

    async def full(env, **kw):
        if env.kind == "system":
            raise OSError("no space left on device")
        return await publish(env, **kw)
    monkeypatch.setattr(session_.client.app.state.hub, "publish", full)
    with pytest.raises(OSError):
        session_.join(code)
    assert session_.entered() == []


def test_no_members_place_is_taken_with_it(session_):
    """Not even by who proves to be that member: it is for somebody new."""
    op = session_.launch()
    code = session_.invited(op)
    again = session_.client.post(f"{V1}/join", json={"protocol_major": 2, "version": "2.0.0", "invite": session_.invite,
                                                     "name": "builder", "hello": {}}).json()
    r = session_.join(code, resume_token=again["token"])
    assert r.status_code == 409 and _code(r) == "name_taken"


def test_the_code_is_kept_nowhere_as_it_is(session_):
    op = session_.launch()
    code = session_.invited(op)
    session_.join(code)
    with session_.store._lock:
        dump = "\n".join(session_.store._db.iterdump())
    assert code not in dump and op in dump


def test_nobody_says_of_themselves_that_they_were_launched(session_):
    r = session_.client.post(f"{V1}/join", json={"protocol_major": 2, "version": "2.0.0", "invite": session_.invite, "name": "eve",
                                                 "hello": {"launched": {"by": "p_x", "on": "p_y"}, "launched_by": "ann"}})
    assert r.status_code == 200
    roster = session_.client.get(f"{V1}/participants", headers=_headers(r.json()["token"])).json()["participants"]
    assert "launched" not in next(p for p in roster if p["name"] == "eve")


@pytest.mark.parametrize("of", ["cal", "child"])
@pytest.mark.parametrize("with_them", [False, True])
def test_one_that_enters_while_its_bringer_is_removed_is_in_the_answer(session_, monkeypatch, with_them, of):
    """It was neither removed nor named (R12-6). `child`: the same, one step further down."""
    session_.people["child"] = session_.join(session_.invited(session_.launch(agent_kind="codex"), name="child"), name="child").json()
    op = session_.launch(who=of, agent_kind="codex")
    code, hub = session_.invited(op, who=of, name="late"), session_.client.app.state.hub
    revoke, target = hub.revoke, session_.people[of]["id"]

    async def meanwhile(pid):
        if pid == target:
            entry = L.Entry(session_.store, L.found(session_.store, code), "late", {"agent_kind": "codex", "machine_id": THERE})
            entry.check()
            session_.store.add_participant("late", "late-token", meta={}, spend=entry.spend)
        return await revoke(pid)
    monkeypatch.setattr(hub, "revoke", meanwhile)
    r = session_.client.post(f"{V1}/revoke", headers=_headers(session_.host), json={"name": "cal", "with_brought": with_them}).json()
    if of == "child" and not with_them:
        return                                          # its bringer was not removed: nothing happened meanwhile
    assert sorted(r["also_removed"] if with_them else r["brought_and_still_here"]) == ["child", "late"], r
    assert session_.entered() == ([] if with_them else ["child", "late"])


def test_a_rotation_gives_a_launch_none_of_its_askings_back(session_):
    op = session_.launch(agent_kind="codex")
    for n in range(3):
        first = session_.invited(op, name="z")
        _rotated(session_)
        assert session_.join(first, name="z").status_code == 401
    assert _code(session_.ask(op, name="z")) == "asked_enough"


# -- who counts as somebody else ---------------------------------------------------------------

#: ann asked cal's machine for b1 and b2, and b1's own machine carried b3 in for dee.
LAUNCHED = {"b1": {"by": "ann", "on": "cal"}, "b2": {"by": "ann", "on": "cal"}, "b3": {"by": "dee", "on": "b1"}}


@pytest.mark.parametrize("checker, of, may", [
    ("dee", "ann", True), ("ann", "ann", False),
    ("b1", "cal", False), ("cal", "b1", False), ("b1", "b2", False), ("b3", "cal", False), ("cal", "b3", False),
    ("b1", "ann", False), ("ann", "b1", True), ("b3", "dee", False), ("b3", "ann", False), ("dee", "b3", True),
    ("b1", "dee", True)])
def test_an_agent_is_no_somebody_else_to_whom_it_was_brought_in_by_or_for(checker, of, may):
    assert parties.independent(LAUNCHED, checker, of) is may


def test_the_mark_says_enough_when_one_of_the_chain_has_left():
    """b3 is cal's by way of b1. With b1 gone from the roster, the rows that are left still say so."""
    b3, b2 = parties.standing(LAUNCHED, "b3"), parties.standing(LAUNCHED, "b2")
    assert b3 == ("cal", ("ann", "dee")) and not parties.apart("b3", b3, "b2", b2)


def test_a_person_who_chooses_is_told_whose_agent_it_is(session_):
    from collab.client.who_can import ask
    from types import SimpleNamespace as S
    session_.join(session_.invited(session_.launch()))
    get = lambda path: session_.client.get(f"{V1}/{path}", headers=_headers(session_.people["dee"]["token"])).json()
    hub = S(participants=lambda: get("participants"), capabilities=lambda since=0, limit=50: get(f"capabilities?since={since}&limit={limit}"),
            participant_skills=lambda: get("participant-skills"), open_goals=lambda: get("goals"), policy=lambda: get("policy"))
    _, _, notes = ask(hub, skill="review")
    assert notes == ["builder was brought in from cal's machine, asked for by ann"]


@pytest.mark.parametrize("mark, words", [
    (None, ""), ({"by": 3}, ""), ({"on": "c", "by": "c"}, "brought in from cal's machine"),
    ({"on": "x", "by": "y"}, "brought in from the machine of somebody who has left, asked for by somebody who has left")])
def test_the_mark_in_words(mark, words):
    assert parties.said(mark, {"c": "cal"}) == words


def test_a_record_that_goes_round_still_ends():
    ring = {"a": {"on": "b", "by": "a"}, "b": {"on": "a", "by": "b"}}
    assert parties.independent(ring, "a", "c") and parties.brought_by(ring, "a") == ["b"]
    assert parties.party({"a": {"on": 3}}, "a") == "a"


def test_a_goal_is_not_verified_by_the_agent_its_holder_brought_in(session_):
    from review_subjects import said  # noqa: F401  (the helpers a goal needs live beside it)
    op = session_.launch()
    builder = session_.join(session_.invited(op)).json()
    session_.people["builder"] = builder

    def send(who, kind, body, **extra):
        return _post(session_.client, session_.people[who]["token"], {
            "op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body, **extra})
    intake = send("ann", "intake.create", {"text": "x"}).json()["operation"]["intake_id"]
    ref, brief = {"id": intake, "revision": 1}, {"objective": "x", "acceptance": ["c"]}
    send("dee", "intake.claim", {"intake": ref})
    send("dee", "intake.ready", {"intake": ref, **brief})
    goal = send("dee", "goal.set", brief, intake=ref, target={"participant": session_.people["cal"]["id"]}).json()["operation"]["goal_id"]
    assert send("cal", "goal.complete", {"goal_id": goal, "revision": 1, "evidence": [{"id": "e", "kind": "test"}]}).status_code == 200
    verify = {"goal_id": goal, "revision": 1, "result": "verified"}
    assert _code(send("builder", "goal.verify", verify)) == "not_independent"
    assert send("dee", "goal.verify", verify).status_code == 200


@pytest.mark.parametrize("sides, decides", [
    (("cal", "ann"), None), (("cal", "dee"), "ann"), (("ann", "dee"), "cal"), (("builder", "dee"), "ann"),
    (("builder", "ann"), None), (("cal", "gone"), "ann")])
def test_a_tie_is_not_broken_by_the_agent_of_one_side(session_, sides, decides):
    """cal's own agent was the third member present, and it was chosen for cal against ann (R12-2)."""
    from collab.server import decisions
    from collab.server.permissions import Policy
    builder = session_.join(session_.invited(session_.launch(who="cal"))).json()
    ids = {**{k: v["id"] for k, v in session_.people.items()}, "builder": builder["id"], "gone": "p_gone"}
    here = {ids["cal"], ids["builder"], ids["ann"]}                 # dee and the host are away
    with session_.store._lock:
        chosen = [decisions.tie_breaker(session_.store._db, f"d{n}", {"parties": sorted(ids[s] for s in sides), "revision": 1},
                                        Policy(mode="shared", revision=1), time.time(), presence=lambda p: p in here)
                  for n in range(64)]           # with 12, ids that all fell one way failed this once
    names = {v: k for k, v in ids.items()}
    assert {names.get(c) for c in chosen} == ({"cal", "builder"} if sides == ("ann", "dee") else {decides})


@pytest.mark.parametrize("whose", ["a guest's", "the host's"])
def test_a_party_has_one_ticket_when_others_ties_are_broken(session_, client, session, whose):
    """Review R14-1: with sixteen agents one party decided 400 of 400 disputes between two others. There was no
    third party then, and there it still does; with one, it had 17 tickets in 18."""
    from collab.server import decisions
    from collab.server.permissions import Policy
    eve = _join(client, session, "eve", machine="m_00000000000000ee")["id"]
    host = session_.store.participant_for_token(session_.host).id
    party = {session_.people["cal"]["id"] if whose == "a guest's" else host}
    with session_.store._lock:
        db = session_.store._db
        for n in range(16):
            db.execute("INSERT INTO participants (id,name,token_hash,is_host,joined_at,last_seen,meta) VALUES (?,?,?,0,1,1,?)",
                       (f"p_{n}", f"a{n}", f"h{n}", json.dumps({"orchestration": 1})))
            if whose == "a guest's":
                db.execute("INSERT INTO launched VALUES (?,?,?,?,'m',1)", (f"p_{n}", f"op_{n}", *party, *party))
            else:
                db.execute("INSERT INTO launched_by_host VALUES (?,?,?,?,1)", (f"p_{n}", f"op_{n}", *party, *party))

        mine = {f"p_{n}" for n in range(16)} | party
        sides = sorted(session_.people[s]["id"] for s in ("ann", "dee"))
        here = mine | {eve}
        chosen = [decisions.tie_breaker(db, f"d{n}", {"parties": sides, "revision": 1}, Policy(mode="shared", revision=1),
                                        time.time(), presence=lambda p: p in here) for n in range(400)]
    of_the_party = sum(c in mine for c in chosen)
    print(f"\n{of_the_party} of 400 by the party of seventeen, {chosen.count(eve)} by the one alone")
    assert 140 < of_the_party < 260 and of_the_party + chosen.count(eve) == 400
    assert len({c for c in chosen if c in mine}) > 5, "and within the party it falls on each"


def test_one_ticket_a_party_changes_nothing_where_nobody_was_brought_in():
    from collab.rendezvous import lowest, lowest_by_party
    people = [f"p_{n}" for n in range(9)]
    assert all(lowest_by_party(people, lambda p: "", key) == lowest(people, key) for key in range(200))
    assert lowest_by_party([], lambda p: "", "k") is None


def test_a_reviewer_is_drawn_by_party_too():
    """On one machine, and where another machine's reviewer takes somebody over."""
    from collab.review_rule import Member, assignments
    many = [Member(f"p_{n}", "m1", True, "p_cal", ()) for n in range(16)]
    for machine in ("m1", "m2"):
        subjects = [Member(f"s_{n}", machine) for n in range(300)]
        by = [a.reviewer for k, a in assignments([*many, Member("p_eve", "m1", True), *subjects]).items() if k.startswith("s_")]
        assert 100 < by.count("p_eve") < 200, (machine, by.count("p_eve"))


def test_whoever_is_asked_to_verify_is_drawn_by_party_and_may():
    from collab.client.followup import Person, _whom
    from collab.client.review_loop import About, Finding
    people = {"p_cal": Person(True, reviews=True), "p_eve": Person(True, reviews=True), "p_ann": Person(True, reviews=True),
              **{f"p_{n}": Person(True, reviews=True, party="p_cal", asked=("p_ann",)) for n in range(16)}}

    def asked(holder):
        return [_whom(Finding("review.finding", f"g_{n}", "goal", "report_unverified", 1, "local", About(holder=holder)), people)
                for n in range(300)]
    assert set(asked("p_cal")) == {"p_eve", "p_ann"}, "none of its own"
    mine = [w for w in asked("p_eve") if w == "p_cal" or w[2:].isdigit()]
    assert 100 < len(mine) < 200, "half, of two parties"
    assert set(asked("p_ann")) == {"p_cal", "p_eve"}, "not those that were asked for by the holder"
    # THE HOST'S OWN are drawn as one too, and none of them is left out.
    people.update({f"p_{n}": Person(True, reviews=True, counted="p_cal") for n in range(16)})
    mine = [w for w in asked("p_eve") if w == "p_cal" or w[2:].isdigit()]
    assert 100 < len(mine) < 200 and len(set(asked("p_cal"))) > 10


def test_who_can_names_one_of_each_party_before_a_second_of_any():
    from collab.client.scheduler import Candidate, Need, Policy, choose
    now = 1_000_000.0
    fit = dict(present=True, cli="codex", context_pct=10.0, context_at=now, quota_scope="independent", quotas={
        w: {"used_pct": 10.0, "observed_at": now, "resets_at": now + 3600} for w in ("5h", "7d")})
    people = [Candidate(f"p_{n}", party="p_cal", **fit) for n in range(16)] + [Candidate(p, **fit) for p in ("p_eve", "p_ann")]
    made = choose(Need(key="g_1", cost_pct=1.0), people, Policy(), now)
    ranked = [r.id for r in made.ranked]
    assert len(ranked) == 18, made.others[:1]
    assert {"p_eve", "p_ann"} < set(ranked[:3])


def test_in_a_private_room_the_agent_of_one_side_breaks_no_tie_either(private_room):
    """There the choice is among the members who can read the debate from its beginning; dan can, and ann's machine
    brought it in."""
    room = private_room
    with room.store._lock:
        room.store._db.execute("INSERT INTO launched VALUES (?,'op_1',?,?,'m',0)", (room.ids["dan"], room.ids["ann"], room.ids["ann"]))
        room.store._db.commit()
    room.letin("dan")

    def debate(thread):
        room.say("ann", "one", thread=thread, room="secret")
        seq = room.say("bob", "two", thread=thread, room="secret")
        return room.send("bob", "dispute.open", room.dispute(thread=thread, seq=seq))["dispute"]

    def chosen(dispute):
        return next(d["tie_breaker"] for d in room.get("ann", "/disputes")["disputes"] if d["id"] == dispute)
    first = debate("first")
    record = {"revision": 1, "chosen": "friday", "rationale": "x"}
    assert chosen(first) is None and not [d for d in room.get("dan", "/disputes")["disputes"]]
    assert "nobody independent of both sides" in room.refused(409, "no_tie_breaker", "dan", "decision.record", {"dispute": first, **record})
    room.letin("cal")                                       # independent, but not there when it began
    assert chosen(first) is None
    second = debate("second")
    assert chosen(second) == room.ids["cal"]
    room.refused(403, "not_selected", "dan", "decision.record", {"dispute": second, **record})
    room.send("cal", "decision.record", {"dispute": second, **record})


def test_a_report_counts_only_those_who_may_verify_it(session_):
    """cal, with nobody but its own agent, was told that somebody could (R12-7)."""
    session_.people["builder"] = session_.join(session_.invited(session_.launch())).json()

    def report(who):
        ask = lambda **kw: session_.client.post(f"{V1}/tasks", headers=_headers(session_.people[who]["token"]), json=kw).json()
        task = ask(action="propose", title="t")["task"]["id"]
        ask(action="claim", id=task)
        return ask(action="complete", id=task, evidence=[])["independent_reviewers"]
    # Five members, the host among them: all but cal and its agent; for ann, all but ann and the agent it asked for.
    assert (report("cal"), report("ann"), report("dee"), report("builder")) == (3, 3, 4, 3)


# -- a removal ---------------------------------------------------------------------------------

@pytest.mark.parametrize("with_them", [False, True])
def test_a_kick_names_those_it_brought_in_and_removes_them_only_if_told_to(session_, with_them):
    names = itertools.count()
    for _ in range(2):
        name = f"codex-{next(names)}"
        session_.join(session_.invited(session_.launch(agent_kind="codex"), name=name), name=name)
    r = session_.client.post(f"{V1}/revoke", headers=_headers(session_.host),
                             json={"name": "cal", **({"with_brought": True} if with_them else {})}).json()
    both = ["codex-0", "codex-1"]
    assert sorted(r["also_removed"]) == (both if with_them else [])
    assert sorted(r["brought_and_still_here"]) == ([] if with_them else both)
    assert session_.entered() == ([] if with_them else both)


def test_the_hub_and_every_daemon_leave_the_same_ones_out_of_a_review(session_):
    """Each works the rule out for itself; a mark that one reads and the other does not is two reviewers."""
    from collab import review_rule
    from collab.client.review_wiring import _standing
    from collab.server.permissions import Policy
    from collab.server.review import rule_for, seats
    builder = session_.join(session_.invited(session_.launch())).json()
    session_.people["builder"] = builder
    ids = {name: person["id"] for name, person in session_.people.items()}
    for name in ("builder", "dee"):
        r = session_.client.put(f"{V1}/capabilities", headers=_headers(session_.people[name]["token"]),
                                json={"rev": 5, "cli": "codex", "review": "periodic"})
        assert r.status_code == 200, r.text
    with session_.store._lock:
        hub = seats(session_.store._db, time.time(), lambda pid: True)
    rows = session_.client.get(f"{V1}/participants", headers=_headers(session_.people["dee"]["token"])).json()["participants"]
    members = [review_rule.Member(p["id"], p["machine_id"], p["id"] in (ids["builder"], ids["dee"]), *_standing(p)) for p in rows]
    daemon = review_rule.assignments(members)
    for name in ("ann", "cal", "builder"):
        said = rule_for(hub, ids[name], Policy(mode="shared", revision=1))
        assert said == daemon[ids[name]], name
    assert daemon[ids["builder"]].kind == review_rule.SELF_REVIEW
    assert daemon[ids["cal"]].reviewer == ids["dee"], "though builder reviews, and is on cal's own machine"


@pytest.mark.parametrize("mark", [None, 3, {"party": 3, "asked": "ann"}, {"asked": [1, {}]}])
def test_a_mark_that_is_no_mark_is_a_party_of_ones_own(mark):
    from collab.client.review_wiring import _standing
    assert _standing({"launched": mark}) == ("", (), "")
