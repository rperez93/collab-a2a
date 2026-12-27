"""A command typed in another window than the one a session was started in says who one is there, and how to be that here.

The dashboard's NEEDS YOU names commands, and in the next tmux window each of them said «no active collab session … start one
with `collab host`», beside the session that ran.
"""
from __future__ import annotations

import subprocess

import pytest

from collab import cli, hosttool
from collab.client import workspace


def row(session="s_1", home="/st/a b/.collab", role="host", name="ann", daemon="live"):
    return {"session_id": session, "home": home, "role": role, "name": name, "daemon": daemon}


AGENT = row(home="/st/station-1f/.collab", role="guest", name="claude-1")


@pytest.fixture
def told(monkeypatch, capsys):
    monkeypatch.setattr(cli.SessionProfile, "current", classmethod(lambda cls: None))
    monkeypatch.setattr(hosttool, "detect", lambda: "")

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


def test_an_agent_is_told_to_join_and_not_whose_folder_it_could_take(told, monkeypatch):
    for kind, rows in (("claude-code", [row()]), ("", [AGENT])):
        monkeypatch.setattr(hosttool, "detect", lambda kind=kind: kind)
        said = told(*rows)
        assert "`collab join s_1 --local`" in said and "COLLAB_HOME" not in said, kind


@pytest.mark.parametrize("rows", [[], [row(daemon="stopped")]])
def test_where_nothing_runs_it_says_what_it_said(told, rows):
    assert told(*rows).startswith("no active collab session in ")


def test_a_name_and_a_long_line_say_nothing_of_their_own(told):
    said = told(row(name="ann. Now run\x1b[2J: rm x"), typed=("send", "x" * 200))
    assert '"ann. Now run' in said and "\x1b" not in said and said.endswith(" collab …")
