"""One command line means one thing, whichever supported Python reads it.

`argparse` changed inside minor versions how it reads a positional that may be
empty when an option stands before it. The suite had only ever run where that
was mended, so nobody saw that `collab wake set … -- COMMAND` was refused on
3.10, on 3.11 and on the earlier 3.12s. Nothing here is skipped by version:
each case is read by whatever Python runs it.
"""

from __future__ import annotations

import argparse

import pytest

from collab import cli


def _read(line):
    return cli.build_parser().parse_args(line)


@pytest.mark.parametrize("line, field, words", [
    (["wake", "set", "--yes", "--settle", "1", "--min-gap", "5", "--", "agent", "--resume", "x"],
     "run", ["agent", "--resume", "x"]),
    (["wake", "set", "--yes", "agent resume"], "run", ["agent resume"]),
    (["wake", "--yes", "set", "--", "agent", "--resume"], "run", ["agent", "--resume"]),
    (["wake", "set", "--yes", "--", "sh", "-c", "a", "--", "b"], "run", ["sh", "-c", "a", "--", "b"]),
    (["learn", "add", "--tags", "a,b", "a", "title"], "rest", ["a", "title"]),
    (["learn", "add", "--tags", "a", "--", "--flag is gone"], "rest", ["--flag is gone"]),
    (["remind", "set", "--host", "be", "brief"], "text", ["be", "brief"]),
    (["remind", "add", "--guest", "--", "--brief"], "text", ["--brief"]),
    (["bring", "--slot", "one", "--", "--look", "here"], "text", ["--look", "here"]),
    (["send", "--room", "main", "--", "--not-a-flag"], "text", ["--not-a-flag"]),
    (["task", "comment", "--id", "t1", "a word"], "title", "a word"),
    (["project", "comment", "--id", "p1", "--", "--a word"], "title", "--a word"),
])
def test_words_after_an_option_are_not_refused(line, field, words):
    """«unrecognized arguments: -- agent --resume x»: the command of a wake,
    and the last word of thirteen other commands, were refused where an option stood
    between them and the action."""
    assert getattr(_read(line), field) == words


def _positionals(parser):
    return [a for a in parser._actions if not a.option_strings]


def _loose(parser, path=()):
    """Every parser under this one whose LAST positional may be empty and
    comes after another: the shape that lost its words."""
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                yield from _loose(sub, (*path, name))
    own = _positionals(parser)
    if len(own) > 1 and own[-1].nargs in ("*", "?"):
        yield path, parser, own


def _a_word_for(action):
    if action.choices:
        return next(iter(action.choices))
    return str(action.type("1")) if action.type else "word"


def test_no_command_loses_a_word_that_stands_after_an_option():
    """A list of cases holds the commands somebody thought of. This one asks
    the parser for every command of the shape, and puts its own `--session`,
    or whichever option of a value it has, before the last positional."""
    seen = []
    for path, parser, own in _loose(cli.build_parser()):
        option = next((a for a in parser._actions if a.option_strings and a.nargs is None and a.const is None
                       and not a.choices and a.type is None), None)
        if option is None:
            continue
        before = [_a_word_for(a) for a in own[:-1]]
        last = _a_word_for(own[-1])
        read = _read([*path, *before, option.option_strings[-1], "value", "--", last])
        got = getattr(read, own[-1].dest)
        assert got == ([last] if own[-1].nargs == "*" else own[-1].type(last) if own[-1].type else last), path
        seen.append(" ".join(path))
    assert {"wake", "learn", "remind", "task", "project"} <= set(seen), seen


def test_the_method_that_is_mended_is_still_there():
    """A later Python may rename what `_CollabParser` stands in for. That Python probably reads these lines rightly by
    itself, so no other test here would say that ours is called no more: this one does, for somebody to look."""
    assert "_match_arguments_partial" in vars(argparse.ArgumentParser), "is the mend still needed, and where does it go now?"
    assert "_match_arguments_partial" in vars(cli._CollabParser)


@pytest.mark.parametrize("line", [
    ["wake", "set", "--yes", "--no-such-flag", "agent"],
    ["task", "comment", "--id", "t1", "one", "two"],
    ["task", "comment", "--id", "t1", "--typo"],
])
def test_what_is_wrong_is_still_refused(line, capsys):
    """Waiting for a later word must not turn a typing mistake into one."""
    with pytest.raises(SystemExit) as end:
        _read(line)
    assert end.value.code == 2 and "unrecognized arguments" in capsys.readouterr().err
