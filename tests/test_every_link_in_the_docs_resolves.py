"""Every relative link and picture in the pages leads somewhere, its heading included.

The README was split into pages for 3.0, and some two hundred links moved with the text. A link that
leads nowhere is seen by the reader and by nobody else: GitHub shows the page without a word.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGES = [*(ROOT / name for name in ("README.md", "CHANGELOG.md", "SPEC.md", "CONTRIBUTING.md", "AGENT_INSTALL.md")),
         *sorted((ROOT / "docs").rglob("*.md"))]
LINK = re.compile(r"\]\(<?([^)\s>]+)>?\)|<(?:img|a)\b[^>]*?\b(?:src|href)=\"([^\"]+)\"")


def _prose(text: str) -> list[str]:
    """The lines outside fenced blocks."""
    out, fenced = [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced:
            out.append(line)
    return out


def _anchors(path: Path) -> set[str]:
    """The headings of a page as GitHub names them: a repeated one is numbered."""
    found: dict[str, int] = {}
    out = set()
    for line in _prose(path.read_text(encoding="utf-8")):
        if m := re.match(r"#{1,6}\s+(.*?)\s*#*$", line):
            words = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", m[1])
            slug = re.sub(r"[^\w\- ]", "", words.lower()).replace(" ", "-")
            seen = found.get(slug, 0)
            found[slug] = seen + 1
            out.add(f"{slug}-{seen}" if seen else slug)
    return out


def _broken(pages) -> list[str]:
    bad = []
    for page in pages:
        text = re.sub(r"`[^`\n]*`", "", "\n".join(_prose(page.read_text(encoding="utf-8"))))
        for groups in LINK.findall(text):
            link = groups[0] or groups[1]
            if re.match(r"[a-z][a-z0-9+.-]*:", link):
                continue
            path, _, anchor = link.partition("#")
            target = (page.parent / path).resolve() if path else page
            if not target.exists():
                bad.append(f"{page.name}: {link} – no such file")
            elif anchor and target.suffix == ".md" and anchor not in _anchors(target):
                bad.append(f"{page.name}: {link} – no such heading")
    return bad


def test_every_link_in_the_docs_resolves():
    bad = _broken(PAGES)
    assert not bad, "\n".join(bad)


def test_the_check_would_catch_a_lost_page_and_a_lost_heading(tmp_path):
    page = tmp_path / "a.md"
    page.write_text("# One\n[x](gone.md) [y](#two) [z](#one)\n```\n[in a block](no.md)\n```\n<img src=\"no.png\">\n")
    assert [b.split(" – ")[0] for b in _broken([page])] == ["a.md: gone.md", "a.md: #two", "a.md: no.png"]


def test_no_page_shows_somebodys_home():
    """Samples of output were pasted as they came, and until 3.0 the pages showed the name, the
    machine and the folders of whoever had pasted them."""
    invented = {"ann", "alice", "bob", "carol", "you", "user", "demo", "linuxbrew"}
    # NOT YET the skills, the source and the tests, where such samples stand too.
    published = [*PAGES, *(ROOT / "docs").glob("*.json"), *(ROOT / "docs").glob("*.html"),
                 *(ROOT / "docs" / "media" / "make").rglob("*.py"), *(ROOT / "knowledge").rglob("*.md"),
                 *(path for folder in ("benchmarks", "scripts") for path in (ROOT / folder).rglob("*.py"))]
    found = [f"{page.relative_to(ROOT)}: {m[0]}" for page in published
             for m in re.finditer(r"/(?:home|Users)/([\w.-]+)", page.read_text(encoding="utf-8"))
             if m[1] not in invented]
    assert not found, "\n".join(found)
