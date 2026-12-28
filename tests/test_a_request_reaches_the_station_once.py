"""L1.5 wiring: a participant daemon hands its own launch/wake request to the station.

The hub executes nothing; the op event reaches every local participant that
advertised orchestration. Exactly one — the ISSUER's daemon — hands it to the
station and reports each state as it changes, so each status is reported once.
The feed is not the journal: a daemon that dies between recording the event
and handing it over must hand it over after it restarts, from a cursor that
moves only once the station has the request. A replayed transition carries the
SAME status op_id, the brief goes once, and a request found long after its
lifetime launches nothing.
"""
from __future__ import annotations

from this_version import OUR_JOIN

import asyncio
import threading
import time

import httpx
import pytest

from collab import orchestration_schema as schema
from collab import peers
from collab.client import station_forward
from collab.client.hub_client import HubError
from collab.client.inbox import Inbox
from collab.client.station_ipc import StationNotRunning
from collab.config import SessionProfile
from collab.protocol import KIND_OP, Envelope, now_iso


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setattr(station_forward, "FOLLOW_EVERY", 0.01)
    monkeypatch.setattr(station_forward.time, "sleep", lambda s: time.monotonic() and None
                        if s > 0.5 else _real_sleep(s))
    p = SessionProfile(session_id="s_fwd", url="http://127.0.0.1:1", name="alice",
                       host_name="alice", token="t", home=str(tmp_path / "home"),
                       participant_id="p_alice")
    p.save(make_current=False)
    monkeypatch.setitem(ISSUER, "profile", p)
    return p


#: Whose requests `_launch` makes. IN ITS OUTBOX, as its command puts each there before it is sent: the feed's word that it
#: issued one is not enough.
ISSUER: dict = {}
_real_sleep = time.sleep


@pytest.fixture
def hub(monkeypatch):
    seen = {"ops": [], "sent": [], "fail": 0}

    class FakeHub:
        def __init__(self, url, token, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def submit_op(self, op):
            seen["ops"].append(op)
            if seen["fail"]:
                seen["fail"] -= 1
                raise HubError("no answer")
            return {"operation": op, "replayed": False}

        def send(self, env):
            seen["sent"].append(env)
            return {}

    monkeypatch.setattr("collab.client.hub_client.HubClient", FakeHub)
    return seen


class FakeStation:
    """Replies `reserved`, then walks reserved → started → joined on status."""

    def __init__(self):
        self.executed = []
        self.progress: dict[str, list[str]] = {}

    def execute(self, op, *, issuer_id, session_policy=None, hub_seq=None):
        self.policies = getattr(self, 'policies', []) + [session_policy]
        """Like the real one: a repeated op_id answers its CURRENT state."""
        self.executed.append(op["op_id"])
        if op["op_id"] in self.progress and self.executed.count(op["op_id"]) > 1:
            return self.status(op["op_id"])
        self.progress.setdefault(op["op_id"], ["started", "joined"])
        return {"op_id": op["op_id"], "state": "reserved", "slot": "builder"}

    def status(self, op_id=""):
        steps = self.progress[op_id]
        state = steps.pop(0) if len(steps) > 1 else steps[0]
        return {"op_id": op_id, "state": state, "participant_id": "p_builder",
                "name": "builder", "slot": "builder"}


@pytest.fixture
def station(monkeypatch):
    fake = FakeStation()
    monkeypatch.setattr("collab.client.station_ipc.StationClient.connect",
                        classmethod(lambda cls, sid: fake))
    return fake


def _launch(brief="Review PR 12", **extra):
    body = {"slot": "builder", **({"brief": brief} if brief else {})}
    op = {"op_id": schema.new_op_id(), "kind": "launch.request", "session": "s_fwd",
          "body": body, **extra}
    if "profile" in ISSUER:
        from collab.client.operations import Outbox
        Outbox(ISSUER["profile"].dir).enqueue(op)
    return op


def test_a_request_whose_outbox_cannot_be_read_now_waits_and_is_not_dropped(profile, hub, station, monkeypatch):
    from collab.client.operations import Outbox
    op, real = _launch(), Outbox.get

    def locked(self, op_id):
        raise OSError("locked")
    monkeypatch.setattr(Outbox, "get", locked)
    assert station_forward.forward(profile, op, "p_alice") is None and station.executed == []
    monkeypatch.setattr(Outbox, "get", real)
    assert station_forward.forward(profile, op, "p_alice")["state"] == "reserved"
    _settle()


def _settle():
    deadline = time.monotonic() + 5
    # Thread.start() returns before _follow necessarily registers its key.
    # An empty set in that gap tore down the fake station under the worker,
    # which then spent the rest of the test trying to reach a real one.
    for thread in threading.enumerate():
        if thread.name == "collab-station-follow":
            thread.join(max(0.0, deadline - time.monotonic()))
            assert not thread.is_alive()
    assert not station_forward._following


def test_only_the_issuers_daemon_acts(profile, hub, station):
    assert station_forward.forward(profile, _launch(), "p_somebody_else") == {"state": "ignored"}
    assert station.executed == [] and hub["ops"] == []


def test_a_launch_for_another_machine_is_not_handed_to_the_issuers_own_station(profile, hub, station):
    """S2.6. The hub routes it to a station THERE; carried out here as well, it
    was two agents for one request, and one on a machine nobody named. Nor is
    anything reported: how it went is the other machine's to say, and the first
    ending the hub hears is the one that stands. The cursor goes past it."""
    away = _launch(target={"machine": "m_00000000000000ff"})
    here = _launch(target={"machine": peers.machine_id()})
    assert station_forward.forward(profile, away, "p_alice") == {"state": "ignored"}
    inbox = Inbox(profile.dir)
    _record_op(inbox, 1, away)
    _record_op(inbox, 2, here)
    assert station_forward.catch_up(profile, inbox.after(0)) == 2
    _settle()
    assert station.executed == [here["op_id"]]
    assert {o["body"]["of"] for o in hub["ops"]} == {here["op_id"]}


def test_each_transition_is_reported_once_and_the_brief_goes_once(profile, hub, station):
    """reserved at once, then started and joined from the station's status;
    replaying the request reports nothing new and sends no second brief."""
    op = _launch()
    assert station_forward.forward(profile, op, "p_alice")["state"] == "reserved"
    _settle()
    states = [o["body"]["state"] for o in hub["ops"]]
    assert states == ["reserved", "started", "joined"]
    assert len({o["op_id"] for o in hub["ops"]}) == 3, "each state is its own status op"
    assert [e.to_id for e in hub["sent"]] == ["p_builder"] and hub["sent"][0].text == "Review PR 12"
    station_forward.forward(profile, op, "p_alice")             # the feed replayed it
    _settle()
    assert len(hub["sent"]) == 1, "a replay delivered the brief twice"
    assert [o["body"]["state"] for o in hub["ops"]] == states, "an unchanged state was reported again"


def test_a_status_the_hub_did_not_answer_is_retried_as_the_same_op(profile, hub, station):
    hub["fail"] = 2
    op = _launch(brief="")
    station.progress[op["op_id"]] = ["joined"]
    station_forward.forward(profile, op, "p_alice")
    _settle()
    first = [o["op_id"] for o in hub["ops"] if o["body"]["state"] == "reserved"]
    assert len(first) == 3 and len(set(first)) == 1


def _record_op(inbox, seq, op, issuer="p_alice", ts=None):
    inbox.record(Envelope(kind=KIND_OP, sender="alice", sender_id=issuer, seq=seq,
                          ts=ts or now_iso(), body={"op": op, "issuer": issuer}))


def test_a_request_recorded_but_never_forwarded_is_handed_over_after_a_restart(
        profile, hub, station, tmp_path):
    """The daemon died between `inbox.record` and the forward. The restarted
    daemon's catch-up hands it over from the cursor, and moves the cursor."""
    inbox = Inbox(profile.dir)
    try:
        op = _launch(brief="")
        station.progress[op["op_id"]] = ["joined"]
        inbox.record(Envelope(kind="chat", text="hi", sender="bob", sender_id="p_bob", seq=1))
        _record_op(inbox, 2, op)
        assert station_forward.cursor(profile) == 0
        assert station_forward.catch_up(profile, inbox.after(0)) == 2
        _settle()
        assert station.executed == [op["op_id"]]
        assert station_forward.cursor(profile) == 2
        station_forward.catch_up(profile, inbox.after(station_forward.cursor(profile)))
        assert station.executed == [op["op_id"]], "a pass after the cursor forwarded it again"
    finally:
        inbox.close()


def test_without_a_station_the_request_waits_behind_the_cursor(profile, hub, monkeypatch):
    """No station yet: nothing is reported (the CLI that issued it starts one),
    and the cursor does not move past it, so a later pass hands it over."""
    def none(cls, sid):
        raise StationNotRunning(sid)

    monkeypatch.setattr("collab.client.station_ipc.StationClient.connect", classmethod(none))
    inbox = Inbox(profile.dir)
    try:
        op = _launch(brief="")
        _record_op(inbox, 5, op)
        assert station_forward.catch_up(profile, inbox.after(0)) == 0
        assert hub["ops"] == [] and station_forward.cursor(profile) == 0
        fake = FakeStation()
        fake.progress[op["op_id"]] = ["joined"]
        monkeypatch.setattr("collab.client.station_ipc.StationClient.connect",
                            classmethod(lambda cls, sid: fake))
        assert station_forward.catch_up(profile, inbox.after(0)) == 5
        _settle()
        assert fake.executed == [op["op_id"]]
    finally:
        inbox.close()


def test_a_request_found_after_its_lifetime_launches_nothing(profile, hub, station):
    inbox = Inbox(profile.dir)
    try:
        op = _launch(ttl_seconds=60)
        _record_op(inbox, 3, op, ts="2026-01-01T00:00:00Z")
        assert station_forward.catch_up(profile, inbox.after(0)) == 3
        assert station.executed == [] and hub["ops"] == []
    finally:
        inbox.close()


def test_a_daemon_built_without_init_catches_up_on_its_own_request(profile, monkeypatch):
    """Half the suite builds daemons with __new__: the class defaults carry it."""
    from collab.client import daemon as d
    seen = []
    monkeypatch.setattr(station_forward, "catch_up",
                        lambda profile, events: seen.extend(e.seq for e in events) or 0)
    daemon = d.Daemon.__new__(d.Daemon)
    daemon.profile = profile
    inbox = Inbox(profile.dir)
    daemon._inbox = inbox
    monkeypatch.setattr(d.Daemon, "inbox", property(lambda self: self._inbox))
    op = _launch()
    _record_op(inbox, 7, op)

    async def run():
        daemon._note_operation(Envelope(kind=KIND_OP, sender="alice", sender_id="p_alice",
                                        body={"op": op, "issuer": "p_alice"}))
        daemon._note_operation(Envelope(kind=KIND_OP, sender="bob", sender_id="p_bob",
                                        body={"op": _launch(), "issuer": "p_bob"}))
        await daemon._op_forwards

    try:
        asyncio.run(run())
    finally:
        inbox.close()
    assert seen == [7]


def _policy_hub(monkeypatch, answers, reads):
    from collab.client.hub_client import HubError

    class PolicyHub:
        def __init__(self, url, token, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def _bounded_get(self, path, **kwargs):
            reads.append(path)
            if answers["value"] is None:
                raise HubError("no answer")
            return answers["value"]

    monkeypatch.setattr("collab.client.hub_client.HubClient", PolicyHub)


def _snapshot(profile, mode, revision, *, age=0.0):
    import json as _json
    from collab.client.daemon_files import DaemonPaths
    root = DaemonPaths(profile.dir).root
    root.mkdir(parents=True, exist_ok=True)
    (root / "snapshot.json").write_text(_json.dumps(
        {"mode": mode, "policy_revision": revision, "fetched_at": time.time() - age}))


def test_the_session_policy_handed_to_the_station_is_read_once_per_revision(profile, monkeypatch):
    """A FRESH snapshot at the cached revision is used without a request; a
    moved revision reads the record once."""
    reads, answers = [], {"value": {"revision": 2, "mode": "shared", "policy": {"paused": True}}}
    _policy_hub(monkeypatch, answers, reads)
    _snapshot(profile, "shared", 2)
    assert station_forward.session_policy(profile) == {"revision": 2, "doc": {"paused": True}}
    assert station_forward.session_policy(profile)["revision"] == 2
    assert reads == ["/ext/collab/v1/policy"], "a fresh snapshot at the cached revision asked again"


def test_a_stale_legacy_snapshot_asks_the_hub_which_may_say_otherwise(profile, monkeypatch):
    """P2 (a): the session gained a mode while the daemon was offline. Its
    stale «legacy» snapshot decides nothing; the hub's moded answer does."""
    station_forward._legacy_confirmed.discard(str(profile.dir))
    reads, answers = [], {"value": {"revision": 1, "mode": "shared", "policy": {"paused": True}}}
    _policy_hub(monkeypatch, answers, reads)
    _snapshot(profile, "legacy", 0, age=3600)
    assert station_forward.session_policy(profile) == {"revision": 1, "doc": {"paused": True}}


def test_a_stale_snapshot_with_an_unreachable_hub_is_unreadable_never_the_cache(profile, monkeypatch):
    """P2 (b): a superseded cached record must not outlive its revision while
    the daemon is offline; with no fresh snapshot and no hub, it is unreadable."""
    reads, answers = [], {"value": {"revision": 3, "mode": "shared", "policy": {}}}
    _policy_hub(monkeypatch, answers, reads)
    _snapshot(profile, "shared", 3)
    assert station_forward.session_policy(profile)["revision"] == 3        # the cache is written
    _snapshot(profile, "shared", 3, age=3600)
    answers["value"] = None
    assert "unreadable" in station_forward.session_policy(profile)
    _snapshot(profile, "legacy", 0, age=3600)
    assert "unreadable" in station_forward.session_policy(profile)


def test_legacy_is_confirmed_by_the_hub_once_then_a_fresh_snapshot_suffices(profile, monkeypatch):
    station_forward._legacy_confirmed.discard(str(profile.dir))
    reads, answers = [], {"value": {"revision": 0, "mode": "legacy", "policy": None}}
    _policy_hub(monkeypatch, answers, reads)
    _snapshot(profile, "legacy", 0)
    assert station_forward.session_policy(profile) == {"legacy": True}
    assert station_forward.session_policy(profile) == {"legacy": True}
    assert len(reads) == 1, "legacy was asked of the hub more than once with a fresh snapshot"

def test_a_status_the_hub_already_holds_is_recorded_not_retried(profile, monkeypatch):
    """L6: an earlier submit of this state landed and its answer was lost; the
    hub now says `op_id_reused` for OUR derived id. That is «recorded» — not a
    warning every half second for two minutes."""
    from collab.client.hub_client import OpRefused
    calls = []

    class ReusedHub:
        def __init__(self, url, token, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def submit_op(self, op):
            calls.append(op)
            raise OpRefused(409, "op_id_reused")

    monkeypatch.setattr("collab.client.hub_client.HubClient", ReusedHub)
    op = _launch(brief="")
    station_forward._report(profile, op, {"state": "reserved"})
    station_forward._report(profile, op, {"state": "reserved"})
    assert len(calls) == 1 and station_forward._load(profile)["reported"][op["op_id"]] == "reserved"


def test_one_state_always_has_one_body(profile):
    """L6: the body for (request, state) cannot vary between polls."""
    op = _launch(brief="")
    early = station_forward.status_operation(op, {"state": "reserved"})
    later = station_forward.status_operation(op, {"state": "reserved", "participant_id": "p_x",
                                                  "name": "x", "detail": "enrolling"})
    assert early == later


def test_a_launch_that_found_its_slot_running_does_not_hand_over_the_brief(profile, hub):
    """L7: the agent already in the slot did not come from this request."""
    op = _launch(brief="do the thing")
    station_forward._report(profile, op, {"state": "joined", "participant_id": "p_old",
                                          "already_running": True, "detail": "already running"})
    assert hub["sent"] == []


def test_the_brief_carries_the_hubs_delivery_key(profile, hub):
    op = _launch(brief="do the thing")
    station_forward._report(profile, op, {"state": "joined", "participant_id": "p_new", "name": "n"})
    (sent,) = hub["sent"]
    assert sent.body == {"collab_worker_delivery": f"brief:{op['op_id']}"}


def test_a_crash_between_sending_the_brief_and_remembering_it_still_delivers_once(
        live_server, tmp_path, monkeypatch):
    """The crash point: the hub accepted the brief, the process died before it
    wrote that down, and the replay sends it again. The hub's delivery key
    (`Store.append_once`, per sender) keeps it one event."""
    import httpx
    from collab.client.hub_client import HubClient

    def join(name):
        with httpx.Client(base_url=live_server["base"]) as http:
            return http.post("/ext/collab/v1/join", json={
                **OUR_JOIN, "invite": live_server["invite"],
                "name": name}).json()

    issuer, target = join("issuer"), join("target")
    # The hub's own session, as it says it: a client checks, before its token goes,
    # that the host answers for the session its profile names (L8).
    answers_for = httpx.get(live_server["base"] + "/ext/collab/v1/identity", timeout=5).json()["session_id"]
    p = SessionProfile(session_id=answers_for, url=live_server["base"],
                       name="issuer", host_name="h", token=issuer["token"], home=str(tmp_path / "i"),
                       participant_id=issuer["id"])
    p.save(make_current=False)
    op = {**_launch(brief="exactly once please"), "session": p.session_id}
    real_update = station_forward._update
    crashed = {"done": False}

    def crash_once(profile, change):
        probe = {"cursor": 0, "briefed": [], "watching": {}, "reported": {}}
        change(probe)
        if probe["briefed"] and not crashed["done"]:   # the remember-the-brief write
            crashed["done"] = True
            raise RuntimeError("killed between send and remember")
        return real_update(profile, change)

    monkeypatch.setattr(station_forward, "_update", crash_once)
    monkeypatch.setattr(station_forward, "_submit", lambda profile, status: True)
    result = {"state": "joined", "participant_id": target["id"], "name": "target"}
    with pytest.raises(RuntimeError):
        station_forward._report(p, op, result)
    assert crashed["done"], "the crash point was never reached"
    station_forward._report(p, op, result)                      # the replay after the restart
    with HubClient(live_server["base"], target["token"]) as hub:
        texts = [e.text for e in hub.history(limit=200)]
    assert texts.count("exactly once please") == 1


def test_the_session_policy_has_three_answers_and_unreadable_is_not_legacy(profile, monkeypatch):
    """F1/P1: legacy ({"legacy": true}), the record, or UNREADABLE — never «unreadable» as legacy."""
    import json as _json
    from collab.client.daemon_files import DaemonPaths
    from collab.client.hub_client import HubError
    root = DaemonPaths(profile.dir).root
    root.mkdir(parents=True, exist_ok=True)
    answers = {"value": HubError("slow")}

    class Hub:
        def __init__(self, url, token, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def _bounded_get(self, path, **kwargs):
            if isinstance(answers["value"], Exception):
                raise answers["value"]
            return answers["value"]

    monkeypatch.setattr("collab.client.hub_client.HubClient", Hub)
    (root / "snapshot.json").write_text(_json.dumps({"mode": "shared", "policy_revision": 3}))
    assert "unreadable" in station_forward.session_policy(profile)
    answers["value"] = {"revision": 2, "mode": "shared", "policy": {}}
    assert "unreadable" in station_forward.session_policy(profile), "older than the snapshot is not current"
    answers["value"] = {"revision": 3, "mode": "shared", "policy": {"paused": True}}
    assert station_forward.session_policy(profile) == {"revision": 3, "doc": {"paused": True}}
    (root / "snapshot.json").unlink()                     # no snapshot: ask the hub itself
    answers["value"] = {"revision": 0, "mode": "legacy", "policy": None}
    assert station_forward.session_policy(profile) == {"legacy": True}


def test_a_first_reply_is_noted_on_the_feed_without_touching_the_disk(profile, monkeypatch):
    """Review e: `note_event` runs on the daemon's feed loop. On a hit it used
    to write the table to disk there (measured 0.14 ms median, 14 ms worst on
    the loop); now it only looks up and returns the sender, and the caller
    removes it from disk in a thread (`forget_reply`). Measured after: 0.017 ms
    median, 0.033 ms p95."""
    from types import SimpleNamespace
    station_forward._awaiting.pop(str(profile.dir), None)
    station_forward.load_awaiting(profile)
    station_forward._await_reply(profile, "p_new", "op_x")
    assert station_forward._load(profile)["awaiting_reply"] == {"p_new": "op_x"}

    def no_disk(*args, **kwargs):
        raise AssertionError("note_event wrote to disk on the feed loop")

    with monkeypatch.context() as m:
        m.setattr(station_forward, "_update", no_disk)
        assert station_forward.note_event(profile, SimpleNamespace(sender_id="p_other")) is None
        assert station_forward.note_event(profile, SimpleNamespace(sender_id="p_new")) == "p_new"
        assert station_forward.note_event(profile, SimpleNamespace(sender_id="p_new")) is None
    station_forward.forget_reply(profile, "p_new")
    assert station_forward._load(profile)["awaiting_reply"] == {}


def test_policy_freshness_has_its_own_bound_whatever_the_roster_setting(profile, monkeypatch):
    """D2: freshness borrowed `participant_stale_after`; set to 600, a «legacy»
    snapshot fetched just before `collab mode set` was trusted for ten
    minutes. Past `POLICY_FRESH_SECONDS` the hub is asked, whatever it says."""
    import collab.runtime_settings as rs
    real_get = rs.get
    monkeypatch.setattr(rs, "get", lambda name, *a, **k: 600 if name == "participant_stale_after"
                        else real_get(name, *a, **k))
    station_forward._legacy_confirmed.add(str(profile.dir))          # confirmed earlier
    reads, answers = [], {"value": {"revision": 1, "mode": "shared", "policy": {"paused": True}}}
    _policy_hub(monkeypatch, answers, reads)
    _snapshot(profile, "legacy", 0, age=station_forward.POLICY_FRESH_SECONDS + 5)
    assert station_forward.session_policy(profile) == {"revision": 1, "doc": {"paused": True}}
    assert reads == ["/ext/collab/v1/policy"]
    assert station_forward._fresh(time.time() - station_forward.POLICY_FRESH_SECONDS + 1)


# -- S2.10: the scoped operation feed -------------------------------------------------

class FeedHub:
    """Serves `ops_feed` pages from a list of (seq, op | None, outcome) rows."""

    def __init__(self, rows, top=None, invalid_once=False):
        self.rows, self.top, self.asked = rows, top, []
        self.invalid_once = invalid_once

    def ops_feed(self, after=0, *, limit=100):
        from collab.client.hub_client import InvalidCursor
        self.asked.append(after)
        if self.invalid_once and after > 0:
            self.invalid_once = False
            raise InvalidCursor("operation feed failed (400): invalid_cursor")
        page = [r for r in self.rows if r[0] > after][:limit]
        items = []
        for seq, op, outcome in page:
            if op is None:
                continue                         # a row this reader may not see
            env = Envelope(kind=KIND_OP, sender="alice", sender_id="p_alice", seq=seq,
                           ts=now_iso(), body={"op": op, "issuer": "p_alice"})
            items.append({"event": env.to_dict(), "outcome": outcome})
        top = self.top if self.top is not None else max((r[0] for r in self.rows), default=0)
        cursor = page[-1][0] if page else max(after, top if not page else after)
        return {"operations": items, "cursor": cursor, "committed_seq": top}


def test_the_old_cursor_is_migrated_once_and_its_field_is_no_longer_used(profile):
    """An upgraded profile keeps its place: the cursor comes from
    `station-forward.json` the first time, into `operations.db`, and the old
    file's field is neither read nor written again (the file stays, for its
    briefs and reports)."""
    import json as _json
    path = station_forward._state_path(profile)
    path.write_text(_json.dumps({"cursor": 57, "briefed": ["op_x"]}))
    assert station_forward.cursor(profile) == 57
    station_forward._advance(profile, 60)
    assert station_forward.cursor(profile) == 60
    assert _json.loads(path.read_text())["cursor"] == 57 and _json.loads(path.read_text())["briefed"] == ["op_x"]
    path.write_text(_json.dumps({"cursor": 3}))
    assert station_forward.cursor(profile) == 60, "the old field was read again"
    station_forward._advance(profile, 10)
    assert station_forward.cursor(profile) == 60, "the cursor moved backwards"


def test_the_feed_hands_over_our_requests_passes_pruned_rows_and_moves_to_the_hubs_cursor(
        profile, hub, station):
    mine, old = _launch(brief=""), _launch(brief="")
    station.progress[mine["op_id"]] = ["joined"]
    feed = FeedHub([(3, old, None), (5, None, None), (8, mine, {"result": "ok"})], top=12)
    counts = station_forward.catch_up_from_feed(profile, feed)
    _settle()
    assert station.executed == [mine["op_id"]], "a pruned (outcome: null) row was forwarded"
    assert counts["pruned"] == 1 and station_forward.cursor(profile) == 12
    station_forward.catch_up_from_feed(profile, feed)
    assert station.executed == [mine["op_id"]], "the cursor let a request through twice"


def test_a_request_the_station_did_not_take_stays_behind_the_cursor(profile, hub, monkeypatch):
    from collab.client.station_ipc import StationNotRunning

    def absent(cls, sid):
        raise StationNotRunning("no station yet")

    monkeypatch.setattr("collab.client.station_ipc.StationClient.connect", classmethod(absent))
    feed = FeedHub([(4, _launch(brief=""), {"result": "ok"}), (9, _launch(brief=""), {"result": "ok"})])
    station_forward.catch_up_from_feed(profile, feed)
    assert station_forward.cursor(profile) == 0, "the cursor passed a request nobody took"


def test_a_cursor_the_hub_will_not_take_is_read_again_from_the_start(profile, hub, station):
    station_forward._advance(profile, 40)
    op = _launch(brief="")
    station.progress[op["op_id"]] = ["joined"]
    feed = FeedHub([(7, op, {"result": "ok"})], invalid_once=True)
    station_forward.catch_up_from_feed(profile, feed)
    _settle()
    assert feed.asked[:2] == [40, 0] and station.executed == [op["op_id"]]
