"""An operation survives every point a failure can strike between asking and hearing (S2.10).

The row names four: before commit, after commit but before fan-out, during
the acknowledgement, and after a reconnect. The hub's answer to each is the
same two facts: an operation is DURABLE before it is published, and the scoped
feed (`GET /ext/collab/v1/ops/feed`) reads the committed log from a cursor the
reader stored — with the same visibility as replay, through one predicate.
So a reader resuming from its cursor misses nothing and sees nothing twice,
and a writer that never heard back sends the same op_id again and is answered
from the record.
"""

from __future__ import annotations

import pytest

from collab import orchestration_schema as schema
from collab.protocol import ORCHESTRATION_VERSIONS, negotiate

FEED = "/ext/collab/v1/ops/feed"


def _headers(token: str) -> dict[str, str]:
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0",
            "Authorization": f"Bearer {token}"}


def _join(client, session, name: str, offered=1) -> dict:
    hello = {"machine_id": "m_00000000000000aa"}
    if offered is not None:
        hello["orchestration"] = offered
    r = client.post("/ext/collab/v1/join", json={
        "protocol_major": 2, "version": "2.0.0", "invite": session["invite"],
        "name": name, "hello": hello})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture()
def pair(client, session):
    return _join(client, session, "bob"), _join(client, session, "carol")


def _wake(target_id: str) -> dict:
    return {"op_id": schema.new_op_id(), "kind": "wake.request", "session": "s_test",
            "target": {"participant": target_id}, "body": {"reason": "review"}}


def _feed(client, who, after=0, limit=100) -> dict:
    r = client.get(FEED, headers=_headers(who["token"]), params={"after": after, "limit": limit})
    assert r.status_code == 200, r.text
    return r.json()


def _drain(client, who, after=0, limit=100) -> tuple[list[str], int]:
    seen, cursor = [], after
    while True:
        page = _feed(client, who, cursor, limit)
        seen += [item["event"]["body"]["op"]["op_id"] for item in page["operations"]]
        if page["cursor"] == cursor:
            return seen, cursor
        cursor = page["cursor"]


# --- the feed -----------------------------------------------------------------

def test_the_feed_returns_each_operation_once_with_its_outcome(client, pair):
    bob, carol = pair
    ops = [_wake(carol["id"]) for _ in range(3)]
    for op in ops:
        assert client.post("/ext/collab/v1/ops", headers=_headers(bob["token"]), json=op).status_code == 200
    page = _feed(client, carol)
    assert [i["event"]["body"]["op"]["op_id"] for i in page["operations"]] == [o["op_id"] for o in ops]
    assert all(i["outcome"]["state"] == "recorded" for i in page["operations"])
    assert page["cursor"] == page["committed_seq"]
    assert _feed(client, carol, page["cursor"])["operations"] == []


def test_the_cursor_moves_past_rows_this_reader_may_not_see(client, session, pair, monkeypatch):
    """A page of nothing but other people's events must not look like the end."""
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)  # about the cursor
    bob, carol = pair
    dave = _join(client, session, "dave")
    goal = {"op_id": schema.new_op_id(), "kind": "goal.set", "session": "s_test",
            "body": {"objective": "x"}, "target": {"participant": carol["id"]}}
    session["store"].set_policy("shared", set_by="test")
    client.post("/ext/collab/v1/ops", headers=_headers(bob["token"]), json=goal)
    gid = client.get("/ext/collab/v1/snapshot", headers=_headers(bob["token"])).json()["goal"]["id"]
    for _ in range(3):                                     # target-audience acks: bob and carol only
        client.post("/ext/collab/v1/ops", headers=_headers(carol["token"]), json={
            "op_id": schema.new_op_id(), "kind": "goal.ack", "session": "s_test",
            "body": {"goal_id": gid, "revision": 1, "stage": "stored"}})
    last = client.post("/ext/collab/v1/ops", headers=_headers(bob["token"]), json=_wake(dave["id"]))
    assert last.status_code == 200
    seen, cursor = _drain(client, dave, limit=1)
    assert len(seen) == 2, seen                           # the goal and the wake, never the acks
    assert cursor == client.get(FEED, headers=_headers(dave["token"])).json()["committed_seq"]


def test_the_feed_and_replay_agree_on_what_a_reader_sees(client, session, pair):
    """One predicate (`Store._reader`), so the two cannot drift: for a member,
    an outsider and an older client, the op events in /replay are exactly
    the feed's."""
    bob, carol = pair
    older = _join(client, session, "olde", offered=None)
    for _ in range(2):
        client.post("/ext/collab/v1/ops", headers=_headers(bob["token"]), json=_wake(carol["id"]))
    for who in (bob, carol, older):
        replay = client.get("/ext/collab/v1/replay?after=0", headers=_headers(who["token"])).json()
        in_replay = [e["body"]["op"]["op_id"] for e in replay["events"] if e["kind"] == "op"]
        assert _drain(client, who)[0] == in_replay, who["name"]
    assert _drain(client, older)[0] == []


def test_a_page_is_cut_by_bytes_and_resumes_at_the_first_row_it_left_out(
        client, session, pair, monkeypatch):
    from collab.server import operations
    bob, carol = pair
    monkeypatch.setattr(operations, "FEED_BYTES", 1)      # one operation a page
    ops = [_wake(carol["id"]) for _ in range(3)]
    for op in ops:
        client.post("/ext/collab/v1/ops", headers=_headers(bob["token"]), json=op)
    seen, _ = _drain(client, carol)
    assert seen == [o["op_id"] for o in ops]


def test_a_bad_cursor_is_refused(client, pair):
    bob, _ = pair
    for params in ({"after": -1}, {"limit": 0}, {"limit": 999}, {"after": "x"}):
        r = client.get(FEED, headers=_headers(bob["token"]), params=params)
        assert r.status_code == 400 and r.json()["detail"]["code"] == "invalid_cursor", params


# --- the four fault points ------------------------------------------------------

def test_a_failure_before_commit_records_nothing_and_the_resend_records_once(
        client, session, pair, monkeypatch):
    from collab.server import skill_approval_policy
    bob, carol = pair
    op = _wake(carol["id"])
    real = skill_approval_policy.record
    calls = {"n": 0}

    def dies_once(db, env):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("the disk went away mid-commit")
        return real(db, env)
    monkeypatch.setattr(skill_approval_policy, "record", dies_once)
    # The test client re-raises the hub's failure: to the writer this is «no
    # answer», and the rule for no answer is to send the same op again.
    with pytest.raises(RuntimeError, match="mid-commit"):
        client.post("/ext/collab/v1/ops", headers=_headers(bob["token"]), json=op)
    assert _drain(client, carol)[0] == []
    again = client.post("/ext/collab/v1/ops", headers=_headers(bob["token"]), json=op)
    assert again.status_code == 200 and again.json()["replayed"] is False
    assert _drain(client, carol)[0] == [op["op_id"]]


def test_a_crash_after_commit_before_fan_out_loses_nothing(client, session, pair, monkeypatch):
    """Committed, then the fan-out fails: no live subscriber heard it, and the
    writer had no answer. The feed has it from the reader's cursor, and the
    writer's resend is answered from the record."""
    bob, carol = pair
    hub = session["app"].state.hub
    _, cursor = _drain(client, carol)
    op = _wake(carol["id"])

    async def fails(env):
        raise RuntimeError("the hub died before fanning out")
    with monkeypatch.context() as patched:
        patched.setattr(hub, "_deliver", fails)
        with pytest.raises(RuntimeError, match="fanning out"):
            client.post("/ext/collab/v1/ops", headers=_headers(bob["token"]), json=op)
    assert _drain(client, carol, cursor)[0] == [op["op_id"]]
    resent = client.post("/ext/collab/v1/ops", headers=_headers(bob["token"]), json=op)
    assert resent.status_code == 200 and resent.json()["replayed"] is True


def test_a_lost_acknowledgement_is_answered_from_the_record(client, pair):
    bob, carol = pair
    op = _wake(carol["id"])
    first = client.post("/ext/collab/v1/ops", headers=_headers(bob["token"]), json=op).json()
    # The answer above is «lost»: the writer sends the same op_id again.
    again = client.post("/ext/collab/v1/ops", headers=_headers(bob["token"]), json=op).json()
    assert again["replayed"] is True and again["operation"]["seq"] == first["operation"]["seq"]
    assert _drain(client, carol)[0] == [op["op_id"]], "one operation, not two"


def test_after_a_reconnect_the_reader_gets_exactly_what_it_missed(client, pair):
    bob, carol = pair
    before = [_wake(carol["id"]) for _ in range(2)]
    for op in before:
        client.post("/ext/collab/v1/ops", headers=_headers(bob["token"]), json=op)
    _, stored = _drain(client, carol)                       # the reader stores its cursor
    missed = [_wake(carol["id"]) for _ in range(3)]          # …and is away for these
    for op in missed:
        client.post("/ext/collab/v1/ops", headers=_headers(bob["token"]), json=op)
    seen, _ = _drain(client, carol, stored)
    assert seen == [o["op_id"] for o in missed]


# --- version negotiation ----------------------------------------------------------

def test_both_sides_speak_the_highest_version_they_share():
    assert negotiate(1) == 1
    assert negotiate(max(ORCHESTRATION_VERSIONS) + 5) == max(ORCHESTRATION_VERSIONS)
    for nothing in (0, None, True, "1", 1.5, -2):
        assert negotiate(nothing) == 0, nothing


def test_the_join_answer_and_the_handshake_say_what_was_negotiated(client, session):
    newer = _join(client, session, "newer", offered=7)
    assert newer["orchestration"]["negotiated"] == 1
    assert newer["orchestration"]["versions"] == list(ORCHESTRATION_VERSIONS)
    assert set(newer["orchestration"]["kinds"]) == set(schema.ENABLED)
    older = _join(client, session, "older", offered=None)
    assert older["orchestration"]["negotiated"] == 0
    shake = client.get("/ext/collab/v1/compatibility").json()
    assert shake["orchestration"]["versions"] == list(ORCHESTRATION_VERSIONS)


def test_an_operation_above_the_negotiated_version_is_refused(client, session, pair, monkeypatch):
    """Every version is 1 today, so this is the check a version 2 needs on
    day one: an op in a version the participant did not negotiate."""
    bob, carol = pair
    with session["store"].edit_meta(bob["id"]) as meta:
        meta["orchestration"] = 1
    monkeypatch.setitem(schema.KINDS, "wake.request", schema.KINDS["wake.request"])
    from collab.server import operations
    real = operations.validate

    def as_version_two(raw, **kw):
        clean = real(raw, **kw)
        clean["v"] = 2
        return clean
    monkeypatch.setattr(operations, "validate", as_version_two)
    r = client.post("/ext/collab/v1/ops", headers=_headers(bob["token"]), json=_wake(carol["id"]))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "version_not_negotiated"
