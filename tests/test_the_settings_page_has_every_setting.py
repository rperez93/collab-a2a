"""docs/settings.md has one row for each setting, with the default the program has.

Two tables stood in the README and in this page, three settings were in neither, and nothing compared a
default with the registry: a reader who looked one up could not know whether it was left out or did not exist.
"""
from __future__ import annotations

import re
from pathlib import Path

from collab import config

PAGE = Path(__file__).resolve().parent.parent / "docs" / "settings.md"

#: Worked out for each agent or machine, and described on the page in words.
COMPUTED = {"display_name", "color", "learnings_dir"}


def _rows() -> dict[str, str]:
    found = re.findall(r"^\| `([a-z_]+)` \|.*\| (.+?) \|$", PAGE.read_text(encoding="utf-8"), re.M)
    assert len(found) == len(dict(found)), "a setting has two rows"
    return dict(found)


def _written(value: object) -> str:
    """A default as the page writes it, which is as a person would type it."""
    if isinstance(value, bool):
        return "`on`" if value else "`off`"
    if value is None or value == "":
        return "*(empty)*"
    if isinstance(value, (list, tuple)) and value:
        return f"`{','.join(map(str, value))}`"
    return f"`{value}`"


def test_every_setting_has_one_row_and_no_row_is_of_nothing():
    names, rows = {s.name for s in config.settings()}, _rows()
    assert sorted(names - set(rows)) == [], "settings that the page does not have"
    assert sorted(set(rows) - names) == [], "rows of settings that do not exist"


def test_the_defaults_on_the_page_are_the_programs():
    rows = _rows()
    wrong = {s.name: (rows[s.name], _written(s.default)) for s in config.settings()
             if s.name not in COMPUTED and rows[s.name] != _written(s.default)}
    assert not wrong, f"setting: (on the page, in the program)\n{wrong}"
