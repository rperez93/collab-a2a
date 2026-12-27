"""The team settings say what will START, so a wrong one must be refused, not guessed.

`team` decides which programs run when somebody types `collab`. The faults this
file prevents are the quiet ones: a misspelt key that leaves a slot on `auto`
and starts a process nobody asked for, two slots with one name so that a
request for «the reviewer» has two answers, and a launch command taken from
anywhere but this machine's own settings.
"""

from __future__ import annotations

import json

import pytest

from collab import config, runtime_settings, team_settings

TEAM = [{"slot": "claude-1", "agent": "claude-code", "launch": "auto", "wake_on": ["goal", "direct", "blocker"]},
        {"slot": "codex-1", "agent": "codex", "launch": "auto", "wake_on": ["goal", "direct", "review"]},
        {"slot": "agy-1", "agent": "antigravity", "launch": "on_demand"}]


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A machine config of its own, so nothing here reads or writes the user's."""
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("COLLAB_AGENT_CONFIG", str(tmp_path / "agent-settings.json"))
    monkeypatch.setenv("COLLAB_STATE_DIR", str(tmp_path / "state"))
    return tmp_path


def test_a_team_round_trips_through_the_registry(home):
    """What `collab config team` accepts is what the launcher later reads back."""
    setting = {s.name: s for s in config.settings()}["team"]
    setting.write(setting.parse(json.dumps(TEAM)))
    read = runtime_settings.get("team")
    assert [slot["slot"] for slot in read] == ["claude-1", "codex-1", "agy-1"]
    assert read[2] == {"slot": "agy-1", "agent": "antigravity", "launch": "on_demand"}, "a list nobody wrote would hold messages back"


def test_no_team_is_the_default_so_nothing_starts_unasked(home):
    """An upgrade must not begin launching programs on a machine that configured none."""
    assert runtime_settings.get("team") == []
    assert runtime_settings.get("launch_profiles") == {}
    assert runtime_settings.get("team_remote") == []


@pytest.mark.parametrize("slot,said", [
    ({"slot": "a", "agent": "codex", "lauch": "disabled"}, "unknown key: lauch"),
    ({"slot": "a", "agent": "codex", "launch": "always"}, "launch must be one of"),
    ({"slot": "a", "agent": "vim"}, "agent must be one of"),
    ({"slot": "Bad Name", "agent": "codex"}, "slot"),
    ({"slot": "a", "agent": "codex", "wake_on": ["goal", "goal"]}, "at most once"),
    ({"slot": "a", "agent": "codex", "wake_on": ["everything"]}, "wake_on"),
    ({"slot": "a", "agent": "codex", "argv": ["sh"]}, "unknown key: argv"),
])
def test_a_slot_that_is_wrong_is_refused_with_the_reason(slot, said):
    """A misspelt `launch` silently dropped would leave the slot on `auto` — which starts it."""
    with pytest.raises(ValueError) as refused:
        team_settings.parse_team([slot])
    assert said in str(refused.value)


def test_two_slots_cannot_share_a_name():
    """«Wake the reviewer» has to have one answer."""
    with pytest.raises(ValueError, match="two slots are called a"):
        team_settings.parse_team([{"slot": "a", "agent": "codex"}, {"slot": "a", "agent": "claude-code"}])


def test_a_team_has_a_ceiling():
    """Past eight agents the plan's layouts stop being readable; a ninth is another session."""
    many = [{"slot": f"s{n}", "agent": "codex"} for n in range(team_settings.MAX_SLOTS + 1)]
    with pytest.raises(ValueError):
        team_settings.parse_team(many)
    assert len(team_settings.parse_team(many[:-1])) == team_settings.MAX_SLOTS


def test_wake_on_none_means_no_event_wakes_it():
    """`none` is a list with nothing in it, not an event called none."""
    assert team_settings.parse_team([{"slot": "a", "agent": "codex", "wake_on": ["none"]}])[0]["wake_on"] == []


def test_the_default_command_is_the_bare_program_and_never_unattended():
    """With no profile the CLI starts interactively, with its own permission prompts."""
    slot = team_settings.parse_team([{"slot": "a", "agent": "antigravity"}])[0]
    assert team_settings.profile_for(slot, {}) == {"argv": ["agy"], "unattended_start": False}


def test_a_profile_is_chosen_by_name_then_by_kind_and_a_missing_one_is_an_error():
    """A slot naming a profile that is gone must not fall back to something else that runs."""
    profiles = team_settings.parse_launch_profiles(
        {"codex": {"argv": ["codex", "--model", "x"]},
         "careful": {"argv": ["codex"], "unattended_start": True, "cwd": "/srv/work"}})
    plain, named, lost = team_settings.parse_team([
        {"slot": "a", "agent": "codex"}, {"slot": "b", "agent": "codex", "profile": "careful"},
        {"slot": "c", "agent": "codex", "profile": "gone"}])
    assert team_settings.profile_for(plain, profiles)["argv"] == ["codex", "--model", "x"]
    assert team_settings.profile_for(named, profiles) == {"argv": ["codex"], "unattended_start": True,
                                                          "cwd": "/srv/work"}
    with pytest.raises(KeyError):
        team_settings.profile_for(lost, profiles)


@pytest.mark.parametrize("profile", [
    {"argv": []}, {"argv": "codex"}, {"argv": ["codex", ""]}, {"argv": ["a\0b"]},
    {"argv": ["codex"], "unattended_start": "yes"}, {"argv": ["codex"], "cwd": "relative/dir"},
    {"argv": ["codex"], "env": {"X": "1"}},
])
def test_a_launch_profile_that_is_wrong_is_refused(profile):
    """This is the command a peer's request will run; nothing about it may be approximate."""
    with pytest.raises(ValueError):
        team_settings.parse_launch_profiles({"codex": profile})


def test_an_agent_already_running_is_matched_to_a_free_slot_of_its_kind():
    """The agent that started collab must take its slot, or the slot is launched a second time."""
    team = team_settings.parse_team(TEAM + [{"slot": "codex-2", "agent": "codex"},
                                            {"slot": "codex-off", "agent": "codex", "launch": "disabled"}])
    assert team_settings.match_slot(team, "codex")["slot"] == "codex-1"
    assert team_settings.match_slot(team, "codex", {"codex-1"})["slot"] == "codex-2"
    assert team_settings.match_slot(team, "codex", {"codex-1", "codex-2"}) is None   # disabled never matches
    assert team_settings.match_slot(team, "gemini") is None


def test_the_terminal_settings_refuse_what_no_backend_does(home):
    """A layout a backend cannot draw should fail at `collab config`, not at launch."""
    assert runtime_settings.get("terminal_backend") == "auto"
    assert runtime_settings.get("terminal_layout") == {"tmux": "windows"}
    assert team_settings.parse_terminal_layout({"tmux": "tiled"}) == {"tmux": "tiled"}
    for bad in ({"tmux": "tabs"}, {"kitty": "tabs"}, "sideways"):
        with pytest.raises(ValueError):
            team_settings.parse_terminal_layout(bad)
    with pytest.raises(ValueError):
        team_settings.parse_terminal_backend("kitty")


def test_ghostty_is_no_place_for_agent_windows_and_what_2x_saved_of_it_is_still_read(home, capsys):
    """A tab there takes the keyboard, and a key or a paste could reach the agent in it: nothing chooses it. 2.5 took the word and opened
    nothing, and wrote `ghostty: tabs` beside every layout for tmux: refused whole, that took the person's own layout with it."""
    from collab.cli import main
    from collab.config import load_config, save_config
    save_config({**load_config(), "terminal_backend": "ghostty", "terminal_layout": {"tmux": "tiled", "ghostty": "tabs"}})
    assert runtime_settings.get("terminal_backend") == "none", "the default would open windows in tmux for who had said not to"
    assert runtime_settings.get("terminal_layout") == {"tmux": "tiled"}
    assert load_config()["terminal_backend"] == "ghostty", "2.5 reads its own word again"
    for name, value in (("terminal_backend", "ghostty"), ("terminal_layout", {"ghostty": "tabs"})):
        with pytest.raises(ValueError, match="no agent windows in Ghostty: run it in tmux there"):
            runtime_settings.set_value(name, value)
    for argv in (["--terminal", "ghostty"], ["start", "--terminal", "ghostty"]):
        with pytest.raises(SystemExit) as refused:
            main(argv)
        assert refused.value.code == 2 and "no agent windows in Ghostty" in capsys.readouterr().err


def test_launch_profiles_and_the_team_stay_on_this_machine():
    """A launch command published to the hub would tell every peer what runs here, and as what."""
    assert not {"team", "team_remote", "launch_profiles", "terminal_backend", "terminal_layout",
                "launch_on_bare_command"} & set(config.AGENT_KEYS)
    assert not any(config.agent_scoped(name) for name in ("team", "launch_profiles"))
