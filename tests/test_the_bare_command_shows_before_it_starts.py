"""A bare `collab` plans, shows the plan, and starts nothing until it is accepted.

The faults: an agent that typed `collab` to list the commands and landed inside
a dashboard reading its own input; a second `collab` in a live session starting
a second copy of every agent; a missing CLI quietly replaced by another; and a
session made public without that ever having been on the screen.
"""

from __future__ import annotations

from pathlib import Path

import pytest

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
