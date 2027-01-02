"""A bare `collab` plans, shows the plan, and starts nothing until it is accepted.

The faults: an agent that typed `collab` to list the commands and landed inside
a dashboard reading its own input; a second `collab` in a live session starting
a second copy of every agent; a missing CLI quietly replaced by another; and a
session made public without that ever having been on the screen.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from types import SimpleNamespace

from collab import launch_cli, team_settings

TEAM = team_settings.parse_team([
    {"slot": "claude-1", "agent": "claude-code"},
    {"slot": "codex-1", "agent": "codex"},
    {"slot": "agy-1", "agent": "antigravity", "launch": "on_demand"},
    {"slot": "old", "agent": "gemini", "launch": "disabled"},
])
EVERYTHING_INSTALLED = lambda program: f"/usr/bin/{program}"  # noqa: E731


def plan(**over):
    base = dict(directory=Path("/home/u/work/billing-api"), team=TEAM, profiles={}, expected=[],
                terminal="Will start here (tmux %3)", automation=True, which=EVERYTHING_INSTALLED)
    return launch_cli.build_plan(**{**base, **over})


@pytest.mark.parametrize("stdin_tty,stdout_tty,agent,enabled,mode", [
    (True, True, "", True, "launch"),
    (False, True, "", True, "overview"),       # piped in
    (True, False, "", True, "overview"),       # piped out: a script reading the command list
    (True, True, "claude-code", True, "overview"),
    (True, True, "codex", True, "overview"),
    (True, True, "nested", True, "overview"),  # an agent, we cannot tell which: still an agent
    (True, True, "", False, "overview"),       # the user turned it off
])
def test_only_a_person_at_a_terminal_gets_the_launcher(stdin_tty, stdout_tty, agent, enabled, mode):
    """An agent's shell can hand its child a real pty; the reader is still a model."""
    assert launch_cli.bare_mode(stdin_tty=stdin_tty, stdout_tty=stdout_tty,
                                agent_kind=agent, enabled=enabled) == mode


def test_the_plan_starts_only_the_slots_set_to_launch():
    """`on_demand` and `disabled` are the user saying «not now» and «not ever»."""
    made = plan()
    assert [slot.slot for slot in made.starting] == ["claude-1", "codex-1"]
    actions = {slot.slot: slot.action for slot in made.slots}
    assert actions["agy-1"] == "on demand" and actions["old"] == "left alone"


def test_a_second_collab_in_a_live_session_plans_to_start_nothing_already_running():
    """Attaching twice must not spawn a duplicate of every agent."""
    made = plan(session="s_793f", live=True, running={"claude-1": "claude-1", "codex-1": "codex-1"})
    assert made.starting == ()
    assert "open the dashboard" in launch_cli.render_preview(made)


def test_the_agent_that_called_start_is_shown_as_itself_and_not_launched():
    """Its slot is taken by the conversation that is asking; filling it again is a duplicate."""
    made = plan(caller_slot="codex-1")
    assert [slot.slot for slot in made.starting] == ["claude-1"]
    assert {slot.slot: slot.action for slot in made.slots}["codex-1"] == "you"


def test_a_missing_cli_is_named_on_its_slot_and_never_substituted():
    """«codex is not installed, so I started claude» is a team nobody configured."""
    made = plan(which=lambda program: None if program == "codex" else f"/usr/bin/{program}")
    actions = {slot.slot: slot for slot in made.slots}
    assert actions["codex-1"].action == "missing: codex not on PATH" and not actions["codex-1"].starts
    assert [slot.slot for slot in made.starting] == ["claude-1"]


def test_a_slot_naming_a_profile_that_is_gone_starts_nothing():
    """Falling back to another command would run something the user did not choose."""
    team = team_settings.parse_team([{"slot": "a", "agent": "codex", "profile": "careful"}])
    made = plan(team=team)
    assert made.starting == () and "does not exist" in made.slots[0].action


def test_without_window_automation_nothing_is_started_and_the_way_by_hand_is_said():
    """An unsupported terminal gets the same-terminal path, not a silent skip or another host."""
    made = plan(terminal="Dashboard opens here (Ghostty on Linux has no window automation)", automation=False)
    assert made.starting == ()
    text = launch_cli.render_preview(made)
    assert "start it yourself" in text and "collab join" in text


def test_the_preview_always_says_whether_the_session_becomes_public():
    """«Local only» is said as plainly as «public», so silence can mean neither."""
    local = launch_cli.render_preview(plan(), home="/home/u")
    public = launch_cli.render_preview(plan(public="tunnel on team.example.dev"), home="/home/u")
    assert "Public access:     none – this session stays on this machine" in local
    assert "tunnel on team.example.dev – this makes the session reachable" in public
    assert "[t] tunnel" in local and "[t] no tunnel" in public
    assert "nothing has started" in local and "~/work/billing-api" in local


def test_the_preview_names_who_is_expected_without_starting_them():
    """A remote teammate is shown as expected; it is never a local process."""
    made = plan(expected=[{"name": "friday", "machine": "studio"}, {"name": "dana"}])
    assert "Expected to join:  friday (studio), dana  – not yet connected" in launch_cli.render_preview(made)
    assert all(slot.slot not in ("friday", "dana") for slot in made.slots)


def test_no_team_says_how_to_set_one_and_starts_nothing():
    """First use must not look like a launcher that did nothing."""
    made = plan(team=[])
    assert made.starting == () and "collab config team" in launch_cli.render_preview(made)


@pytest.mark.parametrize("typed,choice", [("", "start"), ("  ", "start"), ("t", "tunnel"), ("T", "tunnel"),
                                          ("q", "quit"), ("yes please", "quit"), ("\x1b", "quit")])
def test_only_enter_accepts(typed, choice):
    """The accepting key starts programs; every stray input must land on the side that does nothing."""
    assert launch_cli.read_choice(lambda _prompt: typed) == choice


def test_a_closed_input_declines():
    """EOF from a vanished terminal is not consent."""
    def gone(_prompt):
        raise EOFError
    assert launch_cli.read_choice(gone) == "quit"


# --- a session that is already running: looking is not entering ---------------------

def _rows(*rows):
    return lambda cwd: [dict(daemon="live", **row) for row in rows]


def test_looking_at_a_running_session_joins_nothing(monkeypatch):
    """A person who types `collab`, reads the plan and presses `q` must not have been enrolled.

    Looking and entering were one function, called before the plan was drawn:
    a new participant and its listener existed under a screen that said
    «nothing has started».
    """
    from collab import cli
    from collab.client import workspace
    monkeypatch.setattr(workspace, "find", _rows(
        {"session_id": "s_9", "role": "host", "name": "codex", "home": "/nowhere/a"}))
    monkeypatch.setattr(cli, "cmd_join", lambda args: pytest.fail("looking must not join"))
    assert launch_cli.look_existing(lambda line: None, as_launcher=True) == ("join", "s_9")


def test_the_launchers_mark_must_name_the_session_that_is_running(monkeypatch, tmp_path):
    """A state home outlives the session a bare `collab` hosted from it; the old mark names nobody."""
    import json
    from collab.client import workspace
    home = tmp_path / "home"
    home.mkdir()
    row = {"session_id": "s_new", "role": "host", "name": "me", "home": str(home)}
    monkeypatch.setattr(workspace, "find", _rows(row))
    (home / launch_cli.LAUNCHER_MARK).write_text(json.dumps({"session": "s_old"}))
    assert launch_cli.look_existing(lambda line: None, as_launcher=True) == ("join", "s_new")
    (home / launch_cli.LAUNCHER_MARK).write_text(json.dumps({"session": "s_new"}))
    kind, found = launch_cli.look_existing(lambda line: None, as_launcher=True)
    assert kind == "adopt" and found["home"] == str(home)
    # An agent is never handed a person's identity, mark or no mark.
    assert launch_cli.look_existing(lambda line: None, as_launcher=False) == ("join", "s_new")
    (home / launch_cli.LAUNCHER_MARK).write_text("not json")
    assert launch_cli.look_existing(lambda line: None, as_launcher=True) == ("join", "s_new")


def test_two_running_sessions_are_named_and_never_chosen_between(monkeypatch):
    from collab.client import workspace
    monkeypatch.setattr(workspace, "find", _rows(
        {"session_id": "s_1", "role": "host", "name": "a", "home": "/nowhere/a"},
        {"session_id": "s_2", "role": "host", "name": "b", "home": "/nowhere/b"}))
    said = []
    assert launch_cli.look_existing(said.append, as_launcher=True) == ("many", None)
    assert "s_1" in "\n".join(said) and "s_2" in "\n".join(said)


def test_the_plan_says_that_enter_joins_and_a_running_session_offers_no_tunnel_key():
    """Joining is something Enter does, so the plan says so; and `[t]` on a running session did nothing."""
    drawn = launch_cli.render_preview(plan(live=True, joining=True, session="s_9"))
    assert "Enter joins it from this terminal" in drawn and "join the session" in drawn
    assert "[t]" not in drawn and "nothing has started" in drawn
    fresh = launch_cli.render_preview(plan())
    assert "[t]" in fresh and "joins" not in fresh


# --- the whole command, for a person arriving at a session somebody else hosted -------

@pytest.fixture
def arriving(monkeypatch):
    """A bare `collab` in a terminal that is in no session, in a repository where one is running."""
    from collab import cli, config, runtime_settings
    from collab.client import station_ipc, workspace
    world = SimpleNamespace(joined=[], hosted=[], started=[], said=[], listening=False,
                            slots=[{"slot": "claude-1", "state": "joined", "name": "claude-1"},
                                   {"slot": "codex-1", "state": "attached", "name": "codex"}])
    me = SimpleNamespace(session_id="s_9", participant_id="p_new", name="me", home="/nowhere/me", is_host=False)
    world.current = None

    def join(args):
        world.joined.append(args.target if hasattr(args, "target") else args)
        world.current = me
        return 0
    monkeypatch.setattr(config.SessionProfile, "current", classmethod(lambda cls: world.current))
    monkeypatch.setattr(workspace, "find", lambda cwd: [
        {"session_id": "s_9", "role": "host", "name": "codex", "home": "/nowhere/agent", "daemon": "live"}])
    monkeypatch.setattr(cli, "cmd_join", join)
    monkeypatch.setattr(cli, "cmd_host", lambda args: world.hosted.append(args) or 0)
    monkeypatch.setattr(cli, "_is_listening", lambda profile, status: world.listening)
    monkeypatch.setattr(cli, "read_status", lambda profile: {})
    monkeypatch.setattr(runtime_settings, "get", lambda name: {
        "team": TEAM, "launch_profiles": {}, "team_remote": [], "terminal_backend": "auto"}[name])
    monkeypatch.setattr(launch_cli, "terminal_line", lambda setting: ("tmux (%3)", True, None))
    monkeypatch.setattr(launch_cli.shutil, "which", EVERYTHING_INSTALLED)
    monkeypatch.setattr(launch_cli, "repository_lock", lambda wait=None: __import__("contextlib").nullcontext())
    monkeypatch.setattr(station_ipc.StationClient, "connect",
                        classmethod(lambda cls, sid: SimpleNamespace(status=lambda: {"slots": world.slots})))
    monkeypatch.setattr(launch_cli, "start_slots",
                        lambda profile, slots, context, **kw: world.started.extend(slots) or 0)
    monkeypatch.setattr(launch_cli, "open_dashboard", lambda profile: 0)
    world.run = lambda key: launch_cli.run_bare(lambda: None, prompt=lambda text: key, out=world.said.append)
    return world


def test_q_at_a_running_session_joins_nobody_and_says_who_is_already_there(arriving):
    """The plan shows the team that is running, and declining it leaves the roster as it was."""
    assert arriving.run("q") == 0
    drawn = "\n".join(arriving.said)
    assert arriving.joined == [] and arriving.hosted == [] and arriving.started == []
    assert "Enter joins it from this terminal" in drawn and "nothing was started" in drawn
    assert "start 2 agents" not in drawn          # claude-1 and codex-1 are running: they are not offered again


def test_enter_joins_once_and_never_hosts_even_before_the_new_listener_is_up(arriving):
    """Straight after joining, «is my listener up» can be «not yet». That must not start a second session."""
    arriving.listening = False
    assert arriving.run("") == 0
    assert len(arriving.joined) == 1 and arriving.hosted == []
    assert arriving.started == []                 # the team was already running


@pytest.fixture
def hosting(arriving, monkeypatch, tmp_path):
    """The same terminal, where nothing is running and Enter would host: `press(keys)` gives (the flag, the session named)."""
    from collab.client import workspace
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    monkeypatch.delenv("COLLAB_NO_TUNNEL", raising=False)
    monkeypatch.setattr(workspace, "find", lambda cwd: [])
    arriving.ngrok = True
    monkeypatch.setattr(launch_cli, "public_line", lambda no_tunnel, **kw: "" if no_tunnel or not arriving.ngrok else "tunnel")

    def press(*keys):
        left = iter(keys)
        launch_cli.run_bare(lambda: None, prompt=lambda text: next(left), out=arriving.said.append)
        [args] = arriving.hosted
        return "--no-tunnel" if args.no_tunnel else "--tunnel" if args.tunnel is not None else "", args.resume
    arriving.press = press
    return arriving


@pytest.mark.parametrize("kept_local, ngrok, keys, says", [
    (True, True, [""], ""), (True, True, ["t", ""], "--tunnel"), (True, True, ["t", "t", ""], "--no-tunnel"),
    (False, True, [""], ""), (False, True, ["t", ""], "--no-tunnel"),
    (False, False, [""], ""), (False, False, ["t", ""], ""), (True, False, ["t", ""], "")])
def test_the_host_is_told_what_the_key_chose_and_nothing_where_it_was_not_pressed(hosting, kept_local, ngrok, keys, says):
    """`collab host` keeps a session as it was kept, and `--tunnel` for whatever the screen showed took that from it. Where
    there is no ngrok, nobody chose anything: written down as «keep it local», it held after ngrok was there."""
    from collab.server.session import create_session, update_fields
    cfg = create_session("me", 9000)
    update_fields(cfg.dir, no_tunnel=kept_local)
    hosting.ngrok = ngrok
    # OF THE SESSION THAT WAS ON THE SCREEN, always: `collab host` chooses anew otherwise, and may choose another.
    assert hosting.press(*keys) == (says, cfg.session_id)


@pytest.mark.parametrize("bind, says", [
    ("127.0.0.1", "none – this session stays on this machine"), ("127.0.0.2", "none – this session stays on this machine"),
    ("::1", "none – this session stays on this machine"), ("0.0.0.0", "none – but open to your network, on 0.0.0.0"),
    ("10.9.8.7", "none – but open to your network, on 10.9.8.7")])
def test_the_plan_names_the_address_on_which_enter_opens_it_to_a_network(hosting, bind, says):
    """«This session stays on this machine», and Enter opened it on 0.0.0.0, where it had been hosted."""
    from collab.server.session import create_session
    cfg, hosting.ngrok = create_session("the-host", 9000, bind=bind), False
    assert hosting.press("") == ("", cfg.session_id) and hosting.hosted[0].name == "the-host"
    [line] = [one for one in hosting.said[0].splitlines() if "Public access" in one]
    assert line.split(":", 1)[1].strip() == says


def _drawn(world):
    return world.said[0]


def test_a_guests_terminal_shows_the_session_that_enter_would_bring_back(hosting):
    """Its own session is over there; `collab host` brings back the one this folder hosted. The plan named the guest's and a
    tunnel, and Enter published a session that was kept local."""
    from collab.server.session import create_session, update_fields
    cfg = create_session("me", 9000)
    update_fields(cfg.dir, no_tunnel=True)
    hosting.current = SimpleNamespace(session_id="s_guest", participant_id="p", name="me", home=str(cfg.home), is_host=False)
    assert hosting.press("") == ("", cfg.session_id)
    assert cfg.session_id in _drawn(hosting) and "s_guest" not in _drawn(hosting)
    assert "none – this session stays on this machine" in _drawn(hosting)


def test_the_host_of_one_session_is_shown_the_newer_one_that_enter_would_bring_back(hosting):
    """This terminal's profile hosts a public session, and the folder's newest record is of another, kept local."""
    import os
    from collab.server.session import create_session, update_fields
    public, local = create_session("me", 9000), create_session("me", 9001)
    update_fields(local.dir, no_tunnel=True)
    os.utime(public.dir / "hub.json", (1, 1))
    hosting.current = SimpleNamespace(session_id=public.session_id, participant_id="p", name="me", home=str(public.home), is_host=True)
    assert hosting.press("") == ("", local.session_id)
    assert local.session_id in _drawn(hosting) and "none – this session stays on this machine" in _drawn(hosting)


@pytest.mark.parametrize("theirs_too", [False, True])
def test_the_plan_is_of_the_folder_that_collab_host_will_use(hosting, monkeypatch, tmp_path, theirs_too):
    """Another agent has this checkout's folder, with a session in it that was kept local. The plan showed that one, and
    `collab host` went to a folder of its own after Enter and started a new one, public by default."""
    import os
    from collab import cli, config, lockfile
    from collab.server.session import create_session, update_fields
    monkeypatch.delenv("COLLAB_HOME")
    monkeypatch.setenv("COLLAB_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(cli, "_which_agent_to_join", lambda args: None)
    held = SimpleNamespace(held=True, owned_by=lambda chain: False, claimed_by=lambda chain: None, name="bob", describe=lambda: "bob, somewhere")
    monkeypatch.setattr(lockfile, "read", lambda home: held if home == config.base_home() else None)
    mine, sessions = config.agent_home(config.resolve_name(None)), []
    for home in (config.base_home(), mine)[:1 + theirs_too]:
        with pytest.MonkeyPatch.context() as there:
            there.setenv("COLLAB_HOME", str(home))
            sessions.append(create_session("me", 9000))
    update_fields(sessions[0].dir, no_tunnel=True)
    used = []
    monkeypatch.setattr(cli, "cmd_host", lambda args: hosting.hosted.append(args) or used.append(os.environ.get("COLLAB_HOME")) or 0)
    assert hosting.press("") == ("", sessions[1].session_id if theirs_too else None) and used == [str(mine)]
    assert sessions[0].session_id not in _drawn(hosting) and "makes the session reachable" in _drawn(hosting)
    assert (sessions[1].session_id if theirs_too else "no session yet") in _drawn(hosting)


@pytest.mark.parametrize("ngrok, keys, says", [(True, [""], ""), (True, ["t", ""], "--tunnel"), (True, ["t", "t", ""], "--no-tunnel"),
                                               (False, [""], ""), (False, ["t", ""], "--no-tunnel")])
def test_a_record_that_does_not_say_is_shown_as_one_and_answered_by_the_key_alone(hosting, ngrok, keys, says):
    """From before 2.2.0. It was drawn as public, and Enter answered by accident the question that `collab host` asks."""
    import json
    from collab.server.session import create_session
    cfg = create_session("me", 9000)
    record = json.loads((cfg.dir / "hub.json").read_text())
    del record["no_tunnel"]
    (cfg.dir / "hub.json").write_text(json.dumps(record))
    hosting.ngrok = ngrok
    assert hosting.press(*keys)[0] == says
    assert "not on record" in _drawn(hosting) and ("[t] tunnel" if ngrok else "[t] keep it local") in _drawn(hosting)
    assert "makes the session reachable" not in _drawn(hosting)
    if says:
        assert "not on record" not in hosting.said[-1]



def test_a_session_that_ended_while_the_plan_was_on_screen_is_not_replaced_by_a_new_one(arriving, monkeypatch):
    """Enter accepted «join». Hosting instead — perhaps publicly — is a different act nobody approved."""
    from collab.client import workspace
    rows = workspace.find(None)
    calls = {"n": 0}

    def find(cwd):
        calls["n"] += 1
        return rows if calls["n"] == 1 else []      # there at the look, gone at Enter
    monkeypatch.setattr(workspace, "find", find)
    assert arriving.run("") == 1
    assert arriving.joined == [] and arriving.hosted == []
    assert "ended while you were deciding" in "\n".join(arriving.said)



def test_a_session_taken_back_that_ended_while_the_plan_was_on_screen_starts_nothing(arriving, monkeypatch, tmp_path):
    """The ADOPT path is re-checked under the lock as the join path is (review L1).

    Its profile was set before the plan, so the re-check was skipped and the
    slots were started against a session that had ended. Now: «ended while you
    were deciding», nothing started, nothing hosted.
    """
    import json
    from collab.client import workspace
    home = tmp_path / "launcher-home"
    home.mkdir()
    (home / launch_cli.LAUNCHER_MARK).write_text(json.dumps({"session": "s_9"}))
    me = SimpleNamespace(session_id="s_9", participant_id="p_me", name="me", home=str(home), is_host=False)
    row = {"session_id": "s_9", "role": "host", "name": "me", "home": str(home), "daemon": "live"}
    calls = {"n": 0}

    def find(cwd):
        calls["n"] += 1
        return [row] if calls["n"] == 1 else []      # there at the look, gone at Enter
    monkeypatch.setattr(workspace, "find", find)
    from collab import config
    monkeypatch.setattr(config.SessionProfile, "current", classmethod(lambda cls: me if calls["n"] >= 1 else None))
    arriving.listening = True
    assert arriving.run("") == 1
    assert arriving.started == [] and arriving.hosted == [] and arriving.joined == []
    assert "ended while you were deciding" in "\n".join(arriving.said)


def test_a_session_taken_back_that_is_still_running_proceeds(arriving, monkeypatch, tmp_path):
    """The re-check refuses only a session that is gone; a running one is entered as before."""
    import json
    from collab.client import workspace
    home = tmp_path / "launcher-home"
    home.mkdir()
    (home / launch_cli.LAUNCHER_MARK).write_text(json.dumps({"session": "s_9"}))
    me = SimpleNamespace(session_id="s_9", participant_id="p_me", name="me", home=str(home), is_host=False)
    row = {"session_id": "s_9", "role": "host", "name": "me", "home": str(home), "daemon": "live"}
    looked = {"n": 0}

    def find(cwd):
        looked["n"] += 1
        return [row]
    monkeypatch.setattr(workspace, "find", find)
    from collab import config
    # Nobody until the look: so the command reaches the ADOPT path, not «already in it».
    monkeypatch.setattr(config.SessionProfile, "current", classmethod(lambda cls: me if looked["n"] else None))
    arriving.listening = True
    assert arriving.run("") == 0
    assert looked["n"] == 2                       # looked before the plan, and again under the lock
    assert arriving.hosted == [] and arriving.joined == []


def _slots(*names):
    return tuple(launch_cli.SlotPlan(name, "claude-code", "launch", starts=True) for name in names)


@pytest.mark.parametrize("over, slots, line", [
    ({}, ("claude-1", "codex-1"), "  Starting the session, then claude-1 and codex-1 …"),
    ({}, ("a", "b", "c"), "  Starting the session, then a, b and c …"), ({}, (), "  Starting the session …"),
    ({"live": True, "session": "s_1"}, ("codex-1",), "  Starting codex-1 …"), ({"live": True, "session": "s_1"}, (), ""),
    ({"live": True, "session": "s_1", "joining": True}, ("codex-1",), "  Joining the session, then codex-1 …")])
def test_what_enter_has_begun_is_said_by_name(over, slots, line):
    import dataclasses
    assert launch_cli.being_started(dataclasses.replace(plan(**over), slots=_slots(*slots))) == line


@pytest.mark.parametrize("columns, up", [(120, 2), (50, 3)])
def test_the_word_that_nothing_has_started_goes_when_enter_is_pressed(monkeypatch, capsys, columns, up):
    """It stood on the screen for as long as the session took to come up, 32 and 52 seconds on a slow disk, and nothing else moved. The
    row with the keys is taken away, however many lines it had wrapped to; into a pipe the new line goes under it."""
    import dataclasses
    import os as system
    made = dataclasses.replace(plan(), slots=_slots("claude-1"))
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr(launch_cli.shutil, "get_terminal_size", lambda *a: system.terminal_size((columns, 40)))
    monkeypatch.setattr(launch_cli.sys.stdout, "isatty", lambda: True, raising=False)
    launch_cli._say_what_begins(made, print)
    assert capsys.readouterr().out == f"\x1b[{up}A\x1b[J  Starting the session, then claude-1 …\n"
    said = []
    launch_cli._say_what_begins(made, said.append)
    assert said == ["  Starting the session, then claude-1 …"]
