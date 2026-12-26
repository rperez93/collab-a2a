"""S2.6 at the command line: whose agent somebody is, and what a removal leaves behind."""
from __future__ import annotations

import pytest

from collab import cli


class _Hub:
    def __init__(self, answer):
        self.answer, self.asked = answer, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def kick(self, name, *, with_brought):
        self.asked.append((name, with_brought))
        return self.answer


@pytest.mark.parametrize("words, answer, says", [
    (["kick", "cal"], {"removed": "cal", "also_removed": [], "brought_and_still_here": ["b1", "b2"]},
     ["still here, brought in from their machine: b1, b2", "collab kick NAME"]),
    (["kick", "cal", "--with-brought"], {"removed": "cal", "also_removed": ["b1", "b2"], "brought_and_still_here": []},
     ["removed with them: b1, b2"]),
    (["kick", "cal"], {"removed": "cal"}, [])], ids=["left", "taken along", "an older hub"])
def test_the_command_names_those_it_brought_in(monkeypatch, capsys, words, answer, says):
    hub = _Hub(answer)
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: object())
    monkeypatch.setattr(cli, "_client", lambda profile: hub)
    args = cli.build_parser().parse_args(words)
    assert args.func(args) == 0 and hub.asked == [("cal", len(words) == 3)]
    said = capsys.readouterr()
    text = said.out + said.err
    assert "removed cal" in text and all(s in text for s in says)
    assert says or ("still here" not in text and "with them" not in text)


def test_the_roster_says_whose_agent_it_is(capsys):
    people = [{"id": "p_a", "name": "ann", "is_host": True}, {"id": "p_c", "name": "cal"},
              {"id": "p_b", "name": "b1", "launched": {"on": "p_c", "by": "p_a"}}]
    cli._print_snapshot({"participants": people}, "ann")
    out = capsys.readouterr().out
    assert out.count("brought in from") == 1 and "brought in from cal's machine, asked for by ann" in out


@pytest.mark.parametrize("admit", ["allow", "deny"])
def test_the_switch_is_a_word_of_the_mode_command(admit):
    args = cli.build_parser().parse_args(["mode", "agents", admit])
    assert (args.mode_action, args.admit, args.func) == ("agents", admit, cli.cmd_mode)
