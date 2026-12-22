"""What the agents collab starts are called: from a list of the machine's owner, in its order (2026-12-22).

An agent was called after its slot. The slot says what is started, and stays what commands, folders and the
station's own record go by; the name is only what people and agents call it.
"""
from __future__ import annotations

import json
import threading

import pytest

from collab import runtime_settings, team_settings
from collab.client import station as station_mod
from collab.client.station import _Outcome
from test_an_agent_enters_from_another_machine_by_its_launch_alone import Session, _code, _headers, V1
from test_the_station_launches_once import _execute, _launch, station  # noqa: F401 – fixture


@pytest.fixture(autouse=True)
def the_setting(monkeypatch):
    """THE LINE FOR runtime_settings.py, until it is in it."""
    if not any(spec[0] == "agent_names" for spec in runtime_settings.SPECS):
        monkeypatch.setattr(runtime_settings, "SPECS", [*runtime_settings.SPECS, (
            "agent_names", [], team_settings.parse_agent_names, "names")])


def names(*wanted):
    runtime_settings.set_value("agent_names", list(wanted))


def team(*slots):
    runtime_settings.set_value("team", [{"slot": s, "agent": "codex"} for s in slots])


def joined(station, slot):  # noqa: F811
    done = _execute(station, _launch({"slot": slot}))
    assert done["state"] == "joined", done
    return done


def test_with_no_list_an_agent_is_called_after_its_slot_and_nothing_is_written(station):  # noqa: F811
    assert joined(station, "builder")["name"] == "builder"
    assert "called" not in station.slots.get("builder") and station.enrolled[0]["home"].name


def test_each_gets_the_next_name_and_keeps_it_when_it_is_started_again(station):  # noqa: F811
    team("builder", "tester")
    names("friday", "cortana")
    first, second = joined(station, "builder"), joined(station, "tester")
    assert (first["name"], first["slot"], second["name"], second["slot"]) == ("friday", "builder", "cortana", "tester")
    station.fake.stop_children()
    names("other")                                          # a list changed later renames nobody
    assert joined(station, "builder")["name"] == "friday" and len(station.enrolled) == 2, "joined a second time"


def test_two_slots_filled_at_one_moment_never_take_one_name(station):  # noqa: F811
    slots = [f"s{n}" for n in range(8)]
    found, start = {}, threading.Barrier(8)

    def take(slot):
        start.wait()
        found[slot] = station.slots.call(slot, [f"n{n}" for n in range(8)], {})
    threads = [threading.Thread(target=take, args=(s,)) for s in slots]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(found.values()) == [f"n{n}" for n in range(8)]
    assert {s: station.slots.call(s, [], {}) for s in slots} == found, "asked again, it is another"


def test_a_members_name_is_passed_over_and_one_given_back_is_taken_again(station):  # noqa: F811
    call = station.slots.call
    assert call("a", ["Friday", "cortana"], {"p_1": "friday"}) == "cortana", "«Friday» and «friday» are one to whoever says it"
    station.slots.put("a", {**station.slots.get("a"), "participant_id": "p_a"})
    assert call("b", ["cortana"], {"p_1": "x", "p_a": "cortana"}) == ""
    assert call("c", ["cortana"], {"p_1": "x"}) == "cortana", "its agent was removed from the session"
    assert call("d", ["cortana"], {}) == "", "with no roster read, nobody is known to be gone"


def test_with_the_list_used_up_it_is_called_after_its_slot_and_that_is_said(station):  # noqa: F811
    team("builder", "tester")
    names("friday")
    assert not str(joined(station, "builder").get("detail") or "")
    last = joined(station, "tester")
    assert last["name"] == "tester" and last["detail"] == "called tester: every name in agent_names is taken"


def test_a_name_the_hub_refuses_costs_no_agent(station, monkeypatch):  # noqa: F811
    """Somebody came with that name since the roster here was read."""
    names("friday")
    real, tried = station_mod._enrol, []

    def enrol(st, name, *rest):
        tried.append(name)
        if name == "friday":
            raise _Outcome("failed", "other", "joining as friday failed (exit 1)")
        return real(st, name, *rest)
    monkeypatch.setattr(station_mod, "_enrol", enrol)
    assert joined(station, "builder")["name"] == "builder" and tried == ["friday", "builder"]
    assert station.slots.get("builder")["called"] == "", "it would try that name at every start"


def test_a_join_that_may_have_happened_is_not_made_a_second_time(station, monkeypatch):  # noqa: F811
    names("friday")
    tried = []

    def enrol(st, name, *rest):
        tried.append(name)
        raise _Outcome("uncertain", "timeout", "did not finish")
    monkeypatch.setattr(station_mod, "_enrol", enrol)
    assert _execute(station, _launch({"slot": "builder"}))["state"] == "uncertain" and tried == ["friday"]


@pytest.mark.parametrize("bad", ['["a", "A"]', '["collab"]', '["a\\u0007"]', '[""]', '[7]', '{"a": 1}', json.dumps(["x" * 65]),
                                 json.dumps([f"n{n}" for n in range(65)])])
def test_the_list_takes_names_a_participant_could_have_and_none_twice(bad):
    with pytest.raises(ValueError):
        team_settings.parse_agent_names(bad)
    assert team_settings.parse_agent_names('["friday", "J.A.R.V.I.S."]') == ["friday", "J.A.R.V.I.S."]


# --- on another machine -------------------------------------------------------------------------

@pytest.fixture
def hub(client, session):
    return Session(client, session)


def asked(hub, op_id, **said):
    return hub.client.post(f"{V1}/launches/{op_id}/invite", headers=_headers(hub.people["cal"]["token"]),
                           json={"agent_kind": "codex", **said})


def test_an_invite_is_held_to_the_slot_that_was_asked_for_whatever_its_agent_is_called(hub):
    launch = hub.launch()                                   # names the slot «builder»
    assert _code(asked(hub, launch, name="friday")) == "another_slot"
    assert _code(asked(hub, launch, name="friday", slot="other")) == "another_slot"
    assert _code(asked(hub, launch, name="dee", slot="builder")) == "name_taken"
    given = asked(hub, launch, name="friday", slot="builder")
    assert given.status_code == 200 and given.json()["name"] == "friday"


@pytest.mark.parametrize("hub_says", ["name_taken", "another_slot", None])
def test_the_invite_is_asked_for_by_the_name_and_then_by_the_slots_own(tmp_path, monkeypatch, hub_says):
    """`another_slot` is what a hub answers that knows a launched agent by its slot alone."""
    from contextlib import nullcontext
    from types import SimpleNamespace

    from collab import routes
    from collab.client import station_forward
    from collab.client.hub_client import OpRefused
    calls, handed = [], []

    def invite(op_id, name, kind, slot=""):
        calls.append((name, slot))
        if hub_says and name == "friday":
            raise OpRefused(409, hub_says, "no")
        return "code"

    class Station:
        def execute(self, op, **fields):
            handed.append(fields.get("route"))
            return {"state": "joined"} if fields.get("route") else {"needs_invite": {
                "name": "friday", "slot": "builder", "agent_kind": "codex"}}
    monkeypatch.setattr(routes, "for_a_newcomer", lambda profile: "http://127.0.0.1:9")
    monkeypatch.setattr(station_forward, "_hub", lambda profile: nullcontext(SimpleNamespace(launch_invite=invite)))
    done = station_forward.execute(SimpleNamespace(dir=tmp_path, home=str(tmp_path)), Station(), {"op_id": "op_1"})
    want = "builder" if hub_says else "friday"
    assert done == {"state": "joined"} and handed[-1]["name"] == want
    assert calls == [("friday", "builder")] + ([("builder", "")] if hub_says else [])
