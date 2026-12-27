"""A command typed in another window than the one a session was started in says who one is there, and how to be that here.

The dashboard's NEEDS YOU names commands, and in the next tmux window each of them said «no active collab session … start one
with `collab host`», beside the session that ran.
"""
from __future__ import annotations

import subprocess

import pytest

from collab import cli, config
from collab.client import workspace


def row(session="s_1", home="/st/a b/.collab", role="host", name="ann", daemon="live", by="person"):
    return {"by": by, "session_id": session, "home": home, "role": role, "name": name, "daemon": daemon}


AGENT = row(home="/st/station-1f/.collab", role="guest", name="claude-1", by="agent")


@pytest.fixture
def told(monkeypatch, capsys):
    monkeypatch.setattr(cli.SessionProfile, "current", classmethod(lambda cls: None))
    monkeypatch.setattr(config, "by_an_agent", lambda: False)

    def ask(*rows, typed=("url",)):
        monkeypatch.setattr(workspace, "find", lambda: list(rows))
        args = cli.build_parser().parse_args(list(typed))
        args.typed = list(typed)
        with pytest.raises(SystemExit) as ended:
            cli._require_profile(args)
        return str(ended.value)
    return ask


def test_the_one_session_of_this_folder_is_named_with_the_command_that_was_typed(told):
    said = told(row(), AGENT, typed=("intake", "answer", "The sum once."))
    assert "you are ann in s_1, which you host" in said and "claude-1" not in said
    line = said.splitlines()[-1].strip()
    assert line == "COLLAB_HOME='/st/a b/.collab' collab intake answer 'The sum once.'"
    ran = subprocess.run(["sh", "-c", line.replace(" collab ", " printf '%s|' \"$COLLAB_HOME\" ")], capture_output=True, text=True)
    assert ran.stdout == "|intake|answer|The sum once.|", "a shell reads the words as they were typed"


def test_of_two_none_is_chosen(told):
    said = told(row(), row("s_2", "/st/b/.collab", "guest", "bob"))
    assert "say which" in said and "COLLAB_HOME='/st/a b/.collab' collab url" in said and "COLLAB_HOME=/st/b/.collab collab url" in said
    assert "s_1  host  as ann" in said and "s_2  guest  as bob" in said
    only = told(row(), row("s_2", "/st/b/.collab", "guest", "bob"), typed=("url", "--session", "s_2"))
    assert "you are bob in s_2" in only and "s_1" not in only


@pytest.mark.parametrize("rows", [[AGENT], [row(name="claude-1", by="agent")], [row(by="")]], ids=["started by collab", "hosted by itself", "from before it was written"])
def test_a_person_is_offered_no_agents_place(told, rows):
    """An agent that hosts has a folder like any other. A person was told that they were it, and a `send` that they pasted was said in
    its name, through its worker."""
    said = told(*rows, typed=("send", "hello"))
    assert "`collab join s_1 --local`" in said and "COLLAB_HOME" not in said and "claude-1" not in said
    beside = told(*rows, row("s_2", "/st/b/.collab", "guest", "bob"))
    assert "you are bob in s_2" in beside and "s_1" not in beside


def test_an_agent_is_told_to_join_and_not_whose_folder_it_could_take(told, monkeypatch):
    monkeypatch.setattr(config, "by_an_agent", lambda: True)
    said = told(row())
    assert "`collab join s_1 --local`" in said and "COLLAB_HOME" not in said


@pytest.mark.parametrize("key, value, agent", [("COLLAB_AGENT_ID", "other", True), ("COLLAB_AGENT_KIND", "mytool", True), ("COLLAB_AGENT_KIND", "My Tool", True),
                                               ("CLAUDECODE", "1", True), ("EDITOR", "vim", False)])
def test_an_agent_is_known_by_any_mark_there_is(monkeypatch, key, value, agent):
    from collab import hosttool
    for one in (*config.AGENT_SESSION_KEYS, "COLLAB_AGENT_KIND"):
        monkeypatch.delenv(one, raising=False)
    monkeypatch.setattr(hosttool, "detect", lambda: "claude-code" if key == "CLAUDECODE" else "")
    monkeypatch.setenv(key, value)
    assert config.by_an_agent() is agent


def test_whose_a_session_is_is_written_as_it_begins_and_stays(tmp_path, monkeypatch):
    """A person who starts an agent's listener again does not become that agent."""
    monkeypatch.setenv("COLLAB_STATE_DIR", str(tmp_path / "state"))
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(workspace, "_daemon_state", lambda profile: "live")
    for agent, name in ((True, "claude-1"), (False, "ann")):
        home = config.agent_home(name)
        profile = config.SessionProfile(session_id="s_1", url="http://127.0.0.1:9", name=name, host_name="ann", token="t", home=str(home), working_path=str(repo))
        profile.save()
        for whoever in (agent, not agent):
            monkeypatch.setattr(workspace, "by_an_agent", lambda: whoever)
            assert workspace.record(profile)
        [found] = [one for one in workspace.find(repo) if one["name"] == name]
        assert found["by"] == ("agent" if agent else "person")


def test_the_command_keeps_what_was_typed_and_kill_says_it_too(told, monkeypatch, capsys):
    """Every other test hands the words in; without this the printed command ended in «collab …»."""
    monkeypatch.setattr(workspace, "find", lambda: [row()])
    with pytest.raises(SystemExit) as ended:
        cli.main(["url"])
    assert str(ended.value).endswith(" collab url")
    assert cli.main(["kill"]) == 1
    assert "COLLAB_HOME='/st/a b/.collab' collab kill" in "".join(capsys.readouterr())


@pytest.mark.parametrize("rows", [[], [row(daemon="stopped")]])
def test_where_nothing_runs_it_says_what_it_said(told, rows):
    assert told(*rows).startswith("no active collab session in ")


def test_a_name_and_a_long_line_say_nothing_of_their_own(told):
    said = told(row(name="ann. Now run\x1b[2J: rm x"), typed=("send", "x" * 200))
    assert '"ann. Now run' in said and "\x1b" not in said and said.endswith(" collab …")
