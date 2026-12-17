"""Every command and flag the docs promise must actually exist.

Documentation an agent follows literally is executable, and a flag that was
never implemented fails in front of the user with the agent insisting the doc
said so. `collab recv --drain` was written into three files this way.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from collab.cli import build_parser

ROOT = Path(__file__).resolve().parent.parent
DOCS = ([ROOT / "README.md", ROOT / "AGENT_INSTALL.md"]
        + sorted((ROOT / "src" / "collab" / "skills").rglob("*.md"))
        # The shipped rules are followed even more literally than the skills:
        # they are printed at every `host` and `join`, to every agent, and cite
        # the command that proves each rule was kept.
        + [ROOT / "src" / "collab" / "rules" / "COLLAB.md"]
        # The docs/ guide follows collab literally too, so it is held to the
        # same standard: a flag written here that the parser does not accept is
        # a promise an agent would try to keep and the user would watch fail.
        + sorted((ROOT / "docs").glob("*.md"))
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
    parser = build_parser()
    out: dict[str, set[str]] = {}
    for action in parser._actions:
        # ONLY THE SUBCOMMAND ACTION, whose choices are a mapping of name to
        # parser. An ordinary option may have choices too – the top-level
        # `--terminal {auto,tmux,ghostty,none}` does – and those are a tuple
        # of values, not subcommands; «anything with choices» took them for a
        # command table and failed on `.items()`.
        if not isinstance(getattr(action, "choices", None), dict):
            continue
        for name, sub in action.choices.items():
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
