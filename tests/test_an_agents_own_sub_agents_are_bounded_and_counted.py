"""The sub-agents a coding agent starts itself: a bound where collab launched it, a count, and a word about those left.

By made-up hook input, and run by `sh` as the host runs it: whether a CLI's hooks bring what its documentation says, only a real turn shows.
"""
from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from collab.client import dashboard as D, own_agents as O, panels as P
from test_the_station_launches_once import _execute, _execute_with, _launch, station  # noqa: F401 – fixture


def event(kind, one="a1", **more):
    return json.dumps({"hook_event_name": kind, "agent_id": one, "session_id": "s", **more}).encode()


def test_each_is_counted_from_its_start_to_its_end(tmp_path):
    for one in ("a1", "a2", "a2", "a3"):
        O.take(tmp_path, event("SubagentStart", one))
    assert O.running(tmp_path) == 3, "one that is said twice is one"
    O.take(tmp_path, event("SubagentStop", "a2"))
    O.take(tmp_path, event("SubagentStop", "never started"))
    assert O.running(tmp_path) == 2 and (tmp_path / O.FILE).stat().st_mode & 0o077 == 0


def test_one_that_its_person_stopped_is_counted_no_more_once_the_turn_ends(tmp_path):
    """No end comes for it. The turn's own end says which are still there: Claude Code 2.1.355's words for them."""
    still = [{"id": "a1", "type": "subagent", "status": "running", "description": "kid 0", "agent_type": "general-purpose"},
             {"id": "a2", "type": "subagent", "status": "completed"}, "x", {"id": ["no"], "status": 3}]
    O.take(tmp_path, json.dumps({"hook_event_name": "Stop", "background_tasks": still}).encode())
    assert not (tmp_path / O.FILE).exists(), "with nothing counted it writes nothing"
    for one in ("a1", "a2", "a3"):
        O.take(tmp_path, event("SubagentStart", one))
    O.take(tmp_path, event("Stop"))
    assert O.running(tmp_path) == 3, "a version that does not list them says nothing about them"
    O.take(tmp_path, json.dumps({"hook_event_name": "Stop", "background_tasks": still}).encode())
    assert O.running(tmp_path) == 1
    O.take(tmp_path, json.dumps({"hook_event_name": "Stop", "background_tasks": []}).encode())
    assert O.running(tmp_path) == 0


@pytest.mark.parametrize("raw", [b"", b"no", b"[]", b"7", b'{"hook_event_name": 3}', event("SubagentStart", ""), event("SubagentStart", "x" * 129),
                                 event("Stop"), b"\xff\xfe", b"[" * 100_000, event("SubagentStart", "a", pad="x" * O.MAX_INPUT), event("Stop", background_tasks="a1")])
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


def by_the_shell(home, raw, **how):
    """As Claude Code runs it: the command from the settings file, handed to `sh`, the event on its stdin."""
    argv = O.hooked("claude-code", ["claude"], home)
    hooks = json.loads(open(argv[2], encoding="utf-8").read())["hooks"]
    kind = json.loads(raw)["hook_event_name"] if raw[:1] == b"{" else "SubagentStop"
    [entry] = hooks[kind][0]["hooks"]
    assert entry["type"] == "command" and entry["timeout"] == O.HOOK_SECONDS
    return subprocess.run(["sh", "-c", entry["command"]], input=raw, capture_output=True, timeout=30, **how)


@pytest.fixture(params=["this Python's own way", "without -P"])
def started(request, monkeypatch):
    """Both ways to keep a folder off the path, whichever Python this is: the one for 3.10 is run on every other too."""
    if request.param == "without -P":
        monkeypatch.setattr(O.own_python, "KNOWS_P", False)
    return request.param


def test_the_hook_counts_when_it_is_run_as_the_host_runs_it(tmp_path, started):
    """In a folder with a `json.py` of the person's own, a home with a blank and a quote in its name, and the last words
    of a sub-agent that are longer than 64 KiB: cut there, it counted as running for good."""
    home, work = tmp_path / "it's a home", tmp_path / "work"
    home.mkdir(), work.mkdir()
    for name in ("json", "runpy", "contextlib", "collab"):  # what is imported first differs by the way it is started
        (work / f"{name}.py").write_text(f"open({str(tmp_path / 'it ran')!r}, 'a').write(__name__)\nraise SystemExit(2)")
    env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(Path(O.__file__).parents[2])}
    for one in ("a1", "a2"):
        done = by_the_shell(home, event("SubagentStart", one), cwd=work, env=env)
        assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")
    assert O.running(home) == 2
    by_the_shell(home, event("SubagentStop", "a1", last_assistant_message="x" * 300_000), cwd=work, env=env)
    assert O.running(home) == 1
    assert not (tmp_path / "it ran").exists(), "code from the folder the agent works in ran inside the hook"


@pytest.mark.parametrize("raw", [b"", b"no", event("SubagentStop", "x"), b'{"hook_event_name": 3}'.replace(b"3", b'"SubagentStop"')])
def test_a_hook_never_says_anything_nor_fails(tmp_path, raw, monkeypatch):
    assert by_the_shell(tmp_path, raw).returncode == 0
    monkeypatch.setattr(O.sys, "executable", "/not/there/python3")
    done = by_the_shell(tmp_path, raw)
    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b""), "a collab that was moved away"


def test_a_flood_costs_little(tmp_path):
    """200 MiB on its stdin: read to 4 MiB and no further."""
    import resource
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    command = O.hook_command(tmp_path)
    done = subprocess.run(["sh", "-c", f"head -c 200000000 /dev/zero | {command}"], capture_output=True, timeout=30)
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    assert done.returncode == 0 and after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime < 2.0


@pytest.mark.parametrize("agent, argv, added", [
    ("claude-code", ["claude"], True), ("claude-code", ["/opt/bin/claude", "--model", "x"], True), ("codex", ["codex"], False),
    ("claude-code", ["my-wrapper", "claude"], False), ("claude-code", ["claude", "--settings", "mine.json"], False),
    ("claude-code", ["claude", "--settings={}"], False), ("claude-code", [], False)])
def test_only_claude_code_without_settings_of_its_persons_gets_the_hooks(tmp_path, agent, argv, added):
    got = O.hooked(agent, argv, tmp_path)
    assert got == ([argv[0], "--settings", str(tmp_path / O.HOOKS), *argv[1:]] if added else argv)
    assert (tmp_path / O.HOOKS).exists() is added
    if added:
        assert (tmp_path / O.HOOKS).stat().st_mode & 0o077 == 0
        assert O.hooked(agent, argv, tmp_path / "gone") == argv, "without a count, and not not at all"


def test_the_station_starts_claude_code_with_the_hooks_in_its_own_home(station, monkeypatch, tmp_path):  # noqa: F811
    from collab import runtime_settings
    program = tmp_path / "claude"
    program.write_text("#!/bin/sh\nsleep 30\n")
    program.chmod(0o755)
    runtime_settings.set_value("team", [{"slot": "writer", "agent": "claude-code"}])
    runtime_settings.set_value("launch_profiles", {"claude-code": {"argv": [str(program), "--verbose"]}})
    seen, real = [], station.fake.open
    monkeypatch.setattr(station.fake, "open", lambda slot, argv, env, cwd: seen.append(argv) or real(slot, argv, env=env, cwd=cwd))
    _execute_with(station, _launch({"slot": "writer"}), {"revision": 1, "doc": {}})
    assert [str(program), "--verbose"] == [part for part in seen[0] if part != "--settings" and O.HOOKS not in part]
    home = station.slots.get("writer")["home"]
    assert f"{home}/{O.HOOKS}" in " ".join(seen[0])


def launched_with(station, monkeypatch, doc, *, here=0):  # noqa: F811
    """The environment a Claude Code agent is opened with, by what the station itself does with this policy."""
    from collab import runtime_settings
    runtime_settings.set_value("team", [{"slot": "writer", "agent": "claude-code"}])
    runtime_settings.set_value("launch_profiles", {"claude-code": {"argv": ["fake-codex"]}})
    runtime_settings.set_value("delegation_max_children", here)
    seen, real = {}, station.fake.open
    monkeypatch.setattr(station.fake, "open", lambda slot, argv, env, cwd: seen.update(env) or real(slot, argv, env=env, cwd=cwd))
    # TO ITS END, and not until the pane is open: the thread that carries it out (`collab-station-writer`, by the slot's
    # name) then sometimes outlived the test.
    _execute_with(station, _launch({"slot": "writer"}), {"revision": 1, "doc": doc})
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


def ended(station):  # noqa: F811
    """An agent that the station started, that had a sub-agent and is gone: its profile."""
    assert _execute(station, _launch({"slot": "builder"}))["state"] == "joined"
    home = station.slots.get("builder")["home"]
    O.take(home, event("SubagentStart", "a1"))
    return SimpleNamespace(home=home, session_id=station.session_id, participant_id="p_builder")


def test_the_line_about_those_left_goes_a_day_after_it_was_first_shown(station):  # noqa: F811
    """Nobody can put it away, and the agent may never be started again."""
    profile, began = ended(station), 1_000_000.0
    assert O.said(profile, began)["left"] is False and not (Path(profile.home) / O.SHOWN).exists(), "the day began with the agent at work"
    station.fake.stop_children()
    first = began + 5 * 86400                               # nobody looked for five days
    assert O.said(profile, first)["left"] and O.said(profile, first + O.SHOWN_FOR - 60)["left"]
    assert O.said(profile, first + O.SHOWN_FOR) == {} == O.said(profile, first + 9 * 86400)


def test_the_line_about_those_left_goes_with_the_agents_next_start_and_what_that_leaves_is_told_anew(station):  # noqa: F811
    profile, now = ended(station), 1_000_000.0
    station.fake.stop_children()
    assert O.said(profile, now)["left"]
    assert _execute(station, _launch({"slot": "builder"}))["state"] == "joined"
    assert O.said(profile, now + 60) == {}
    O.take(profile.home, event("SubagentStart", "b1"))
    station.fake.stop_children()
    assert O.said(profile, now + 2 * O.SHOWN_FOR)["left"], "its day was over before it began"


@pytest.mark.parametrize("kept", ["", "no", "9" * 400, "99999999999"])
def test_a_time_that_is_none_hides_nothing_and_is_noted_anew(station, kept):  # noqa: F811
    profile, now = ended(station), 1_000_000.0
    station.fake.stop_children()
    (Path(profile.home) / O.SHOWN).write_text(kept)
    assert O.said(profile, now)["left"] and O.said(profile, now + O.SHOWN_FOR) == {}
