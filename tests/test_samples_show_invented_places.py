"""A sample of output in a page, a skill or a record shows a home folder that nobody has.

These files are published, and the skills are copied to every machine that installs collab. A sample is
easiest to make by pasting, so the check is here and not in a reviewer's memory.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: Names made up for samples, and the folder in which Homebrew lives on Linux.
INVENTED = {"demo", "ann", "alice", "bob", "carol", "robin", "you", "user", "linuxbrew"}
HOME = re.compile(r"(?:/home/|/Users/|[A-Z]:\\+Users\\+)([\w.-]+)")


def _published() -> list[Path]:
    return [*ROOT.glob("*.md"), *(ROOT / "knowledge").rglob("*.md"),
            *(p for p in (ROOT / "docs").rglob("*") if p.suffix in (".md", ".json", ".html")),
            *(p for name in ("docs/media/make", "benchmarks", "scripts") for p in (ROOT / name).rglob("*.py")),
            *(p for name in ("skills", "rules") for p in (ROOT / "src" / "collab" / name).rglob("*.md"))]


def _real_looking(files: list[Path]) -> list[str]:
    return [f"{path.name}:{number}: {found[0]}" for path in files
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            for found in HOME.finditer(line) if found[1] not in INVENTED]


def test_samples_show_invented_places():
    files = _published()
    assert len(files) > 60, "the published files are no longer being found"
    found = _real_looking(files)
    assert not found, "use /home/demo in a sample:\n" + "\n".join(found)


def test_the_check_would_catch_a_pasted_path(tmp_path):
    page = tmp_path / "page.md"
    page.write_text("  repo  /home/demo/work/api\n  repo  /home/jsmith/api\n  or C:\\Users\\jsmith\\api\n")
    assert _real_looking([page]) == ["page.md:2: /home/jsmith", "page.md:3: C:\\Users\\jsmith"]
