"""Every command and flag the docs promise must actually exist.

Documentation an agent follows literally is executable, and a flag that was
never implemented fails in front of the user with the agent insisting the doc
said so. `collab recv --drain` was written into three files this way.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from collab.cli import build_parser, subcommand_parsers

ROOT = Path(__file__).resolve().parent.parent
DOCS = ([ROOT / "README.md", ROOT / "CHANGELOG.md", ROOT / "AGENT_INSTALL.md"]
        + sorted((ROOT / "src" / "collab" / "skills").rglob("*.md"))
        # The shipped rules are followed even more literally than the skills:
        # they are printed at every `host` and `join`, to every agent, and cite
        # the command that proves each rule was kept.
        + [ROOT / "src" / "collab" / "rules" / "COLLAB.md"]
        # The docs/ guide follows collab literally too, so it is held to the
        # same standard: a flag written here that the parser does not accept is
        # a promise an agent would try to keep and the user would watch fail.
        # `rglob`, for the release notes: until 3.0 they were in the README and held with it.
        + sorted((ROOT / "docs").rglob("*.md"))
        + [ROOT / "SPEC.md", ROOT / "CONTRIBUTING.md"]
        # And the knowledge bundle, which is the case this test was written for
        # in its strongest form: it is built to be consumed by an agent that
        # will not open the source to check, so a flag invented there is one
        # nobody is positioned to notice.
        + sorted((ROOT / "knowledge").rglob("*.md")))

#: `collab foo --bar`, however collab is spelled at the front of the line.
USAGE = re.compile(
    r"(?:^|[`\s])(?:[\w./-]*collab)\s+([a-z][a-z-]*)((?:\s+--?[a-z][\w-]*)*)")


def _subcommands() -> dict[str, set[str]]:
    """Every subcommand and the option strings it accepts."""
    out: dict[str, set[str]] = {}
    # `subcommand_parsers` is the one place that knows which parser action is
    # the command table; see its docstring for what guessing cost.
    for _table in (subcommand_parsers(build_parser()),):
        for name, sub in _table.items():
            flags = {opt for a in sub._actions for opt in a.option_strings}
            # Nested command groups (task, file, daemon…) carry their own.
            for a in sub._actions:
                choices = getattr(a, "choices", None)
                if isinstance(choices, dict):
                    for nested in choices.values():
                        flags |= {o for na in nested._actions
                                  for o in na.option_strings}
            out[name] = flags
    return out


def _cited() -> list[tuple[Path, str, str]]:
    found = []
    for doc in DOCS:
        for line in doc.read_text().splitlines():
            line = line.strip()
            if line.startswith(("|", ">", "#")):
                continue          # tables and prose, not commands to run
            for cmd, tail in USAGE.findall(line):
                for flag in re.findall(r"--?[a-z][\w-]*", tail):
                    found.append((doc, cmd, flag))
    return found


def test_the_docs_cite_real_commands():
    known = _subcommands()
    unknown = {(d.name, c) for d, c, _ in _cited() if c not in known}
    assert not unknown, f"documented but not a command: {sorted(unknown)}"


def test_the_docs_cite_real_flags():
    known = _subcommands()
    bad = [(doc.name, cmd, flag) for doc, cmd, flag in _cited()
           if cmd in known and flag not in known[cmd]]
    assert not bad, "documented but not accepted:\n" + "\n".join(
        f"  {d}: collab {c} {f}" for d, c, f in sorted(bad))


def test_the_check_would_catch_a_made_up_flag(tmp_path, monkeypatch):
    """The guard is worthless if it cannot fail."""
    fake = tmp_path / "FAKE.md"
    fake.write_text("```bash\ncollab recv --drain\n```\n")
    import sys
    monkeypatch.setattr(sys.modules[__name__], "DOCS", [fake])

    known = _subcommands()
    bad = [(c, f) for _, c, f in _cited() if c in known and f not in known[c]]
    assert bad == [("recv", "--drain")]


# --- and what follows the command -------------------------------------------------------------
#
# The checks above look at a command only where a FLAG follows it, on one line,
# outside tables. `collab skills pending`, which never existed, was written into
# the dashboard's page and passed; so did any command with nothing after it.

#: A command in backticks, which prose wraps over two lines, or on a line of a
#: fenced block. Everything up to the end of either is taken.
SPAN = re.compile(r"`(?:[\w./-]*/)?collab\s+([^`]+)`")
FENCED = re.compile(r"^\s*(?:\$\s+)?(?:[A-Z_]+=\S+\s+)*(?:[\w./-]*/)?collab\s+(.+)$")
WORD = re.compile(r"[a-z][a-z0-9_-]*\Z")

#: And a command as the dashboard writes it at the end of a line, quoted on its
#: page in «guillemets» and not in backticks.
ON_SCREEN = re.compile(r"·\s+collab\s+([a-z][^»·`\n]*)")

#: What `collab discover` prints, shown in fenced blocks: «collab on HOST (user)».
OUTPUT = re.compile(r"on \S+ \(")


def _written(text: str) -> list[str]:
    """What follows `collab` wherever a command is written, tables included."""
    out, fenced, prose = [], False, []
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            prose.append("")
        elif fenced:
            if (found := FENCED.match(line)) and not OUTPUT.match(found.group(1)):
                out.append(found.group(1))
        else:
            prose.append(line)
    # By paragraph: an unclosed backtick must not pair with one pages below.
    for block in re.split(r"\n\s*\n", "\n".join(prose)):
        out += [" ".join(m.split()) for m in SPAN.findall(block)]
        out += [" ".join(m.split()) for m in ON_SCREEN.findall(" ".join(block.split()))]
    return out


def _refused(parser, words: list[str]) -> str:
    """The first word the parser has no place for, or "".

    Follows subcommands and positionals with fixed choices as far as they go, and
    stops at a flag, at a placeholder (`ID`, `<name>`, `"…"`) and at a positional
    that takes anything. `shared|single` is each of the two."""
    import argparse
    for action in parser._actions:
        if action.option_strings:
            continue
        if not words or not action.choices:
            return ""
        said = words[0].rstrip(".,;:)").split("|")
        if not all(WORD.match(word) for word in said):
            return ""
        for word in said:
            if word not in action.choices:
                return word
        if isinstance(action, argparse._SubParsersAction):
            return _refused(action.choices[said[0]], words[1:])
        words = words[1:]
    return ""


def _not_accepted(docs=None) -> list[tuple[str, str, str]]:
    parser, bad = build_parser(), []
    for doc in DOCS if docs is None else docs:
        name = doc.relative_to(ROOT).as_posix() if doc.is_relative_to(ROOT) else doc.name
        for said in _written(doc.read_text()):
            if word := _refused(parser, said.split()):
                bad.append((name, said, word))
    return bad


def test_the_docs_cite_real_subcommands():
    bad = sorted(set(_not_accepted()))
    assert not bad, "documented but not accepted:\n" + "\n".join(
        f"  {doc}: collab {said}   («{word}»)" for doc, said, word in bad)


def _printed() -> list[tuple[str, int, str]]:
    """Commands named in what the code itself says: every string but the docstrings."""
    import ast
    out = []
    for path in sorted((ROOT / "src" / "collab").rglob("*.py")):
        tree = ast.parse(path.read_text())
        docs = {id(node.body[0].value) for node in ast.walk(tree)
                if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and node.body and isinstance(node.body[0], ast.Expr)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
                out += [(path.relative_to(ROOT).as_posix(), node.lineno, " ".join(said.split()))
                        for said in SPAN.findall(node.value) + ON_SCREEN.findall(node.value)]
    return out


def test_the_messages_name_real_commands():
    """What a person is told to type, by the program itself. NEEDS YOU sent whoever had a
    worker decision waiting to `collab worker decisions`; the command is `pending`."""
    parser, said = build_parser(), _printed()
    bad = [(where, line, text) for where, line, text in said if _refused(parser, text.split())]
    assert len(said) > 200, "the messages are no longer being found"
    assert not bad, "printed but not accepted:\n" + "\n".join(f"  {w}:{n}: collab {t}" for w, n, t in bad)


def test_the_check_reads_every_way_a_command_is_written_and_refuses_what_is_not_one(tmp_path):
    """It is worthless if it cannot fail – and where it cannot see. Tables, a command wrapped
    over two lines, a fenced one with a variable before it, one quoted from the screen."""
    page = tmp_path / "PAGE.md"
    page.write_text("| `collab skills pending` | x |\n\nrun `collab goal\nsett ID` now, or `collab nonsense`\n\n"
                    "«2 waiting · collab worker\ndecisions»\n\n```bash\nCOLLAB_HOME=/x collab task claimm --id T\n"
                    "collab on HOST (someone)\n```\nan open ` tick\n\n`collab mode set shared|singel`\n")
    assert [word for _, _, word in _not_accepted([page])] == [
        "claimm", "pending", "sett", "nonsense", "decisions", "singel"]
    page.write_text("`collab goal show ID` `collab mode set shared|single` `collab \"a brief\"` `collab recv --json`\n"
                    "`collab config any_key` `.venv/bin/collab goal set --intake ID` `collab <cmd> <sub>`\n")
    assert _not_accepted([page]) == []
    assert len({doc for doc in DOCS if _written(doc.read_text())}) > 40, "the pages are no longer being read"


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.parent.name + "/" + p.name)
def test_every_doc_is_actually_scanned(doc):
    """A rename that silently empties the doc list would pass everything."""
    assert doc.exists() and doc.stat().st_size > 0


# --- and the settings they name -----------------------------------------------
#
# `collab config <key>` is a command with a flag-shaped argument, so the checks
# above walk straight past it: `collab config no_such_setting on` is a real
# command with no flags in it, and every one of them passed.
#
# The configure skill's table is held to the registry by
# `test_skill_settings_match_the_registry.py`, key by key and in order. What was
# held nowhere is a key named in PROSE — in another skill, in the README, in the
# guide — which is where most of them are actually met, and where a rename
# leaves an instruction that answers «unknown setting» to whoever follows it.

#: `collab config <key>`, wherever it is written. ONE SPACE, deliberately: the
#: reference lists the bare command with its description padded out to a column,
#: and `collab config      every setting…` is prose about it rather than a key.
#: The cost is a key wrapped onto the next line, which is not how anybody writes
#: an instruction somebody is meant to run.
NAMED_KEY = re.compile(r"collab config (?!--)([a-z][a-z_]*)")


def _named_settings() -> list[tuple[Path, str]]:
    return [(doc, m.group(1))
            for doc in DOCS
            for m in NAMED_KEY.finditer(doc.read_text())]


def test_the_docs_name_real_settings():
    from collab.config import settings

    known = {s.name for s in settings()}
    unknown = sorted({(d.name, k) for d, k in _named_settings()
                      if k not in known})
    assert not unknown, f"documented but not a setting: {unknown}"


def test_the_settings_named_are_actually_being_looked_at():
    """A regex that matched nothing would pass the test above for ever."""
    found = {k for _, k in _named_settings()}
    assert len(found) > 10, found
    assert "compact" in found and "watch_status" in found


def test_the_check_would_catch_a_setting_that_was_renamed(tmp_path, monkeypatch):
    """The guard is worthless if it cannot fail."""
    fake = tmp_path / "FAKE.md"
    fake.write_text("Run `collab config context_compact_at 80` to set it.\n")
    import sys
    monkeypatch.setattr(sys.modules[__name__], "DOCS", [fake])

    from collab.config import settings

    known = {s.name for s in settings()}
    assert [k for _, k in _named_settings() if k not in known] \
        == ["context_compact_at"]
