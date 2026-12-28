"""Whose state a command uses cannot always be told: a process above it does not say what it is, a kept selection is gone, two identities
stand side by side. `HomeSelectionError` says which, with the way out. It is said by whoever catches it, and three entries did not: the word
`collab` alone, the status line, and the programs that collab starts by itself. EACH ENTRY RUNS HERE AS IT IS STARTED, and the commands are
taken from the parser, so that the next one is in it without anybody's doing."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import collab
from collab import cli, config

SRC = Path(collab.__file__).resolve().parents[1]
#: It raises where the error begins (`who`), and in everything that names a home (`home`), whichever way an entry asks.
ENTRY = '''
import runpy, sys
from collab import config
def no(*_a, **_k):
    raise config.HomeSelectionError("ZQ no home can be named")
for name in ["agent_key"] if sys.argv[1] == "who" else ["collab_home", "resolve_home", "bound_home", "claimed_home", "base_home", "candidate_homes", "process_owned_home"]:
    assert callable(getattr(config, name))
    setattr(config, name, no)
sys.argv = sys.argv[2:]
runpy.run_module(sys.argv[0], run_name="__main__", alter_sys=True)
'''
PAYLOAD = {"session_id": "abc", "model": {"id": "x"}, "cost": {"total_cost_usd": 1}}
#: (the program, what it is given) → does it say why? The others are asked nothing by a person, and end quietly.
PROGRAMS = {
    ("collab.cli",): True, ("collab.cli", "status"): True, ("collab.cli", "who"): True, ("collab.cli", "send", "hello"): True, ("collab.cli", "logs"): True,
    ("collab.cli", "watch"): True, ("collab.cli", "dashboard"): True, ("collab.cli", "wake", "show"): True, ("collab.cli", "kill"): True,
    ("collab.hub_main", "s_zq"): True, ("collab.daemon_main", "s_zq"): True, ("collab.standby_main", "s_zq"): True,
    ("collab.statusline.entry",): False, ("collab.statusline.render",): False, ("collab.statusline.entry", "--json"): False,
    ("collab.cli", "statusline", "render"): False, ("collab.client.own_agents", "no-such-home"): False}


@pytest.mark.parametrize("how", ["who", "home"])
@pytest.mark.parametrize("program", PROGRAMS, ids=" ".join)
def test_each_program_says_it_or_is_quiet_and_none_ends_in_a_traceback(tmp_path, program, how):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COLLAB", "TMUX")) and k not in config.AGENT_SESSION_KEYS} | {
        "HOME": str(tmp_path), "COLLAB_CONFIG": str(tmp_path / "config.json"), "COLLAB_STATE_DIR": str(tmp_path / "state"),
        "COLLAB_PEERS_DIR": str(tmp_path / "peers"), "PYTHONPATH": str(SRC), "NO_COLOR": "1"}
    done = subprocess.run([sys.executable, "-c", ENTRY, how, *program], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60,
                          input=json.dumps({**PAYLOAD, "workspace": {"current_dir": str(tmp_path)}}))
    out = done.stdout + done.stderr
    assert "Traceback" not in out, out[-1500:]
    assert ("ZQ no home can be named" in out) is PROGRAMS[program] and done.returncode == (1 if PROGRAMS[program] else 0), (done.returncode, out)


def _commands(parser, path=()):
    subs = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    if not subs or path and not subs[0].required:
        yield path, parser
    for name, one in (subs[0].choices.items() if subs else ()):
        yield from _commands(one, (*path, name))


def test_every_command_of_the_parser_says_it_through_the_one_guard(monkeypatch, capsys):
    """By the parser's own list. What each does with its words is not looked at: a command that raises this is heard, whichever it is."""
    parser, heard = cli.build_parser(), []

    def raises(args):
        heard.append(args.command)
        raise config.HomeSelectionError("ZQ no home can be named")
    for path, one in _commands(parser):
        if path:
            one.set_defaults(func=raises)
            for action in one._actions:
                action.required = False
                if not action.option_strings and not isinstance(action, argparse._SubParsersAction):
                    # WITHOUT ITS CHOICES TOO: given nothing, the argparse of Python 3.10 looks for the empty list among them and ends the command,
                    # «argument action: invalid choice: []» at `collab lock`, where that of 3.12.3 and 3.13.18 does not (3.10.14, a whole suite of 3.0.0).
                    action.nargs, action.default, action.choices = "*", None, None
            for group in one._mutually_exclusive_groups:
                group.required = False
    monkeypatch.setattr(cli, "build_parser", lambda: parser)
    monkeypatch.setattr("collab.first_run.notice", lambda command: None)
    names = [path for path, _ in _commands(parser) if path]
    assert len(names) > 100
    for path in names:
        assert cli.main(list(path)) == 1, path
        assert "ZQ no home can be named" in "".join(capsys.readouterr()), path
    assert len(heard) == len(names)


def test_the_programs_that_collab_starts_are_all_here():
    """A new `python -m collab.…` has to be put on the list, or beside it with the reason that it names no home."""
    found = {".".join(p.relative_to(SRC).with_suffix("").parts) for p in (SRC / "collab").rglob("*.py")
             if re.search(r'^if __name__ == "__main__":', p.read_text(encoding="utf-8"), re.M)}
    names_none = {"collab.logpipe": "a log's path", "collab.proxy_main": "the machine's own proxy, of no agent",
                  "collab.station_main": "a session's id: its folder is the machine's", "collab.standby_round": "answers whatever goes wrong as JSON, to its listener"}
    assert found == {program[0] for program in PROGRAMS} | set(names_none)
