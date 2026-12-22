"""The sub-agents a coding agent starts itself: a bound where collab launched it, a count, and a word about those left.

By made-up hook input: whether a CLI's hooks bring what its documentation says, only a real turn shows.
"""
from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest

from collab.client import dashboard as D, own_agents as O, panels as P
from test_the_station_launches_once import _execute, _launch, station  # noqa: F401 – fixture


def event(kind, one="a1", **more):
    return json.dumps({"hook_event_name": kind, "agent_id": one, "session_id": "s", **more}).encode()


def test_each_is_counted_from_its_start_to_its_end(tmp_path):
    for one in ("a1", "a2", "a2", "a3"):
        O.take(tmp_path, event("SubagentStart", one))
    assert O.running(tmp_path) == 3, "one that is said twice is one"
    O.take(tmp_path, event("SubagentStop", "a2"))
    O.take(tmp_path, event("SubagentStop", "never started"))
    assert O.running(tmp_path) == 2 and (tmp_path / O.FILE).stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("raw", [b"", b"no", b"[]", b"7", b'{"hook_event_name": 3}', event("SubagentStart", ""), event("SubagentStart", "x" * 129),
                                 event("Stop"), b"\xff\xfe", b"[" * 100_000, event("SubagentStart", "a", pad="x" * O.MAX_INPUT)])
def test_a_hook_that_is_handed_anything_at_all_breaks_nothing(tmp_path, raw, capfd):
    """It runs inside the agent: an error, or a word on its output, would be the agent's to deal with."""
    O.take(tmp_path, raw)
    O.take(tmp_path / "not there", event("SubagentStart"))
    assert O.running(tmp_path) == 0 and capfd.readouterr() == ("", "")


def test_two_hooks_at_one_moment_lose_none_and_the_file_stays_small(tmp_path):
    threads = [threading.Thread(target=O.take, args=(tmp_path, event("SubagentStart", f"a{n}"))) for n in range(40)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert O.running(tmp_path) == 40
    (tmp_path / O.FILE).write_text(json.dumps({f"old{n}": n for n in range(5000)}))
    O.take(tmp_path, event("SubagentStart", "new"))
    assert O.running(tmp_path) == O.KEPT and "new" in json.loads((tmp_path / O.FILE).read_text())


def launched_with(station, monkeypatch, doc, *, here=0):  # noqa: F811
    """The environment a Claude Code agent is opened with, by what the station itself does with this policy."""
    from collab import runtime_settings
    runtime_settings.set_value("team", [{"slot": "writer", "agent": "claude-code"}])
    runtime_settings.set_value("launch_profiles", {"claude-code": {"argv": ["fake-codex"]}})
    runtime_settings.set_value("delegation_max_children", here)
    seen, real = {}, station.fake.open
    monkeypatch.setattr(station.fake, "open", lambda slot, argv, env, cwd: seen.update(env) or real(slot, argv, env=env, cwd=cwd))
    station.handle({"op": "execute", "operation": _launch({"slot": "writer"}), "issuer_id": "p_i", "session_policy": {"revision": 1, "doc": doc}})
    until = time.monotonic() + 10
    while not seen and time.monotonic() < until:
        time.sleep(0.02)
    assert seen, "nothing was launched"
    return tuple(seen.get(name) for name in O.CLAUDE.values())


def test_in_a_session_as_it_is_made_nobodys_sub_agents_are_limited(station, monkeypatch, session):  # noqa: F811
    """By the policy a new session is GIVEN, stored and read back: every one of them had «2» in it, and Claude Code's
    own 64 would have become two."""
    from collab.server.policy import DEFAULT_SESSION_POLICY, session_layer
    session["store"].set_policy("shared", set_by="host", body={"policy": {**DEFAULT_SESSION_POLICY}})
    doc = session_layer(session["store"]).doc
    assert doc["limits"]["launches_per_hour"] == 16, "not the policy of a new session"
    assert launched_with(station, monkeypatch, doc) == (None, None)


def test_a_policy_that_says_one_number_sets_that_one(station, monkeypatch):  # noqa: F811
    assert launched_with(station, monkeypatch, {"limits": {"children_per_agent": 5}}) == ("5", None)


def test_a_launched_agent_is_bounded_by_the_narrowest_limit_and_its_person_has_the_last_word(station, monkeypatch):  # noqa: F811
    limits = {"children_per_agent": 2, "delegation_depth": 1}
    at_once, deep = O.CLAUDE["children_per_agent"], O.CLAUDE["delegation_depth"]
    assert O.bounds("claude-code", limits, {}) == {at_once: "2", deep: "1"}
    assert O.bounds("claude-code", limits, {at_once: "9"}) == {at_once: "9", deep: "1"}
    assert O.bounds("claude-code", {"children_per_agent": 0, "delegation_depth": True}, {}) == {}
    assert O.bounds("codex", limits, {}) == O.bounds("antigravity", limits, {}) == {}, "not known to be taken by them"
    # AS THE STATION LAUNCHES: of the session's number and the machine's own, the smaller.
    assert launched_with(station, monkeypatch, {"limits": limits}, here=1) == ("1", "1")


@pytest.mark.parametrize("agent,panel,words", [
    ("runs", "health", "2 sub-agents of its own"), ("started by hand", "health", "2 sub-agents of its own"),
    ("died", "needs_you", "were still running when it ended"), ("stopped with its station", "needs_you", "were still running when it ended")])
def test_its_person_sees_the_count_and_is_told_of_those_that_were_left(tmp_path, station, agent, panel, words):  # noqa: F811
    """By the station's own record of the agent that it started. A stop forgets that record, and what it had left
    running was then called «of its own», as if it still ran."""
    from collab.client import station as S
    from test_the_dashboard_survives_a_hostile_session import T, World
    viewer = T.Tui(World(tmp_path), view="dashboard")
    home = str(tmp_path)
    if agent != "started by hand":
        assert _execute(station, _launch({"slot": "builder"}))["state"] == "joined"
        home = station.slots.get("builder")["home"]
    viewer.model.profile.home, viewer.model.profile.session_id, viewer.model.profile.participant_id = home, station.session_id, "p_builder"
    for one in ("a1", "a2"):
        O.take(home, event("SubagentStart", one))
    if agent == "died":
        station.fake.stop_children()
    elif agent.startswith("stopped"):
        assert S.reap_owned(station) == (["builder"], [])
    D.poll_goals(viewer)
    until = time.monotonic() + 10
    while viewer.dash.goals_busy and time.monotonic() < until:
        time.sleep(0.02)
    drawn = {p: " | ".join(text for text, _ in P.render(p, D.context(viewer), 200, 40)) for p in ("health", "needs_you")}
    assert words in drawn[panel] and words not in drawn["needs_you" if panel == "health" else "health"], drawn
    O.forget(home)
    assert O.said(SimpleNamespace(home=home, session_id="s", participant_id="p")) == {}
