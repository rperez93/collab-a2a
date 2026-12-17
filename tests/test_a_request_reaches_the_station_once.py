"""L1.5 wiring: a participant daemon hands its own launch/wake request to the station.

The hub executes nothing; the op event reaches every local participant that
advertised orchestration. Exactly one — the ISSUER's daemon — forwards it and
reports the status, so the status is reported once. A replayed event (every
reconnect replays) must not deliver the brief twice, and the status it reports
again carries the SAME op_id so the hub answers it from its ledger.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from collab import orchestration_schema as schema
from collab.client import station_forward
from collab.client.station_ipc import StationNotRunning
from collab.config import SessionProfile
from collab.protocol import KIND_OP, Envelope


@pytest.fixture
def profile(tmp_path):
    p = SessionProfile(session_id="s_fwd", url="http://127.0.0.1:1", name="alice",
                       host_name="alice", token="t", home=str(tmp_path / "home"),
                       participant_id="p_alice")
    p.save(make_current=False)
    return p


@pytest.fixture
def hub(monkeypatch):
    seen = {"ops": [], "sent": []}

    class FakeHub:
        def __init__(self, url, token):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def submit_op(self, op):
            seen["ops"].append(op)
            return {"operation": op, "replayed": False}

        def send(self, env):
            seen["sent"].append(env)
            return {}

    monkeypatch.setattr("collab.client.hub_client.HubClient", FakeHub)
    return seen


@pytest.fixture
def station(monkeypatch):
    calls = []

    class FakeStation:
        def execute(self, op, *, issuer_id):
            calls.append((op["op_id"], issuer_id))
            return {"op_id": op["op_id"], "state": "joined", "participant_id": "p_builder",
                    "name": "builder", "slot": "builder"}

    monkeypatch.setattr("collab.client.station_ipc.StationClient.connect",
                        classmethod(lambda cls, sid: FakeStation()))
    return calls


def _launch(brief="Review PR 12"):
    return {"op_id": schema.new_op_id(), "kind": "launch.request", "session": "s_fwd",
            "body": {"slot": "builder", "brief": brief}}


def test_only_the_issuers_daemon_forwards(profile, hub, station):
    assert station_forward.forward(profile, _launch(), "p_somebody_else") is None
    assert station == [] and hub["ops"] == []


def test_the_issuer_forwards_reports_the_status_and_sends_the_brief_once(profile, hub, station):
    op = _launch()
    result = station_forward.forward(profile, op, "p_alice")
    assert result["state"] == "joined"
    (status,) = hub["ops"]
    assert status["kind"] == "launch.status" and status["body"]["of"] == op["op_id"]
    assert status["body"]["participant"] == "p_builder"
    assert [e.to_id for e in hub["sent"]] == ["p_builder"]
    assert hub["sent"][0].text == "Review PR 12"
    station_forward.forward(profile, op, "p_alice")              # the feed replayed it
    assert len(hub["sent"]) == 1, "a replay delivered the brief twice"
    assert hub["ops"][1]["op_id"] == status["op_id"], "a replayed status needs the same op_id"


def test_no_station_is_reported_as_unavailable(profile, hub, monkeypatch):
    def none(cls, sid):
        raise StationNotRunning(sid)

    monkeypatch.setattr("collab.client.station_ipc.StationClient.connect", classmethod(none))
    op = _launch()
    result = station_forward.forward(profile, op, "p_alice")
    assert result["state"] == "unavailable"
    assert hub["ops"][0]["body"]["state"] == "unavailable" and hub["sent"] == []


def test_a_daemon_built_without_init_still_routes_its_own_request(profile, monkeypatch):
    """Half the suite builds daemons with __new__: the class default carries it."""
    from collab.client import daemon as d
    calls = []
    monkeypatch.setattr(station_forward, "forward",
                        lambda profile, op, issuer: calls.append((op["op_id"], issuer)))
    daemon = d.Daemon.__new__(d.Daemon)
    daemon.profile = profile
    op = _launch()

    async def run():
        daemon._note_operation(Envelope(kind=KIND_OP, sender="alice", sender_id="p_alice",
                                        body={"op": op, "issuer": "p_alice"}))
        daemon._note_operation(Envelope(kind=KIND_OP, sender="bob", sender_id="p_bob",
                                        body={"op": _launch(), "issuer": "p_bob"}))
        await asyncio.gather(*list(daemon._op_forwards))

    asyncio.run(run())
    assert calls == [(op["op_id"], "p_alice")]
