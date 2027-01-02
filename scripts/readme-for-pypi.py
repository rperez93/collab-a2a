#!/usr/bin/env python3
"""The README as PyPI has to have it: every picture and link that is relative, as an address at one tag.

GitHub finds `docs/media/start.gif` beside the README. PyPI shows the same text with nothing beside it, and each
such picture and link is broken there. At a TAG and not at `main`, so that the page of a release goes on showing
that release.

    scripts/readme-for-pypi.py v3.0.0              prints it
    scripts/readme-for-pypi.py v3.0.0 --in-place   writes it over README.md: for the machine that builds a release
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

README = Path(__file__).resolve().parents[1] / "README.md"
REPOSITORY = "rperez93/collab-a2a"
PICTURE = f"https://raw.githubusercontent.com/{REPOSITORY}"
PAGE = f"https://github.com/{REPOSITORY}/blob"

MARKDOWN = re.compile(r"(!?)(\[(?:[^\[\]]|\[[^\[\]]*\])*\]\()([^)\s]+)(\))")
HTML = re.compile(r"(<(img|a)\b[^>]*?\b(?:src|href)=\")([^\"]+)(\")")


def _address(target: str, tag: str, picture: bool) -> str:
    if re.match(r"[a-z][a-z0-9+.-]*:|//", target):
        return target
    if target.startswith("#"):          # PyPI gives headings no name to point at
        target = "README.md" + target
    return f"{PICTURE if picture else PAGE}/{tag}/{target.removeprefix('./')}"


def for_pypi(text: str, tag: str) -> str:
    out, fenced = [], False
    # By paragraph and not by line: the text of a link is wrapped like any other.
    for part in re.split(r"(^\s*```.*$)", text, flags=re.M):
        if part.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced:
            part = MARKDOWN.sub(lambda m: m[1] + m[2] + _address(m[3], tag, bool(m[1])) + m[4], part)
            part = HTML.sub(lambda m: m[1] + _address(m[3], tag, m[2] == "img") + m[4], part)
        out.append(part)
    return "".join(out)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tag", help="the release's tag, such as v3.0.0")
    parser.add_argument("--in-place", action="store_true", help="write README.md instead of printing")
    args = parser.parse_args()
    if not re.fullmatch(r"[\w.-]+", args.tag):
        parser.error(f"{args.tag!r} is no tag")
    done = for_pypi(README.read_text(encoding="utf-8"), args.tag)
    if args.in_place:
        README.write_text(done, encoding="utf-8")
    else:
        print(done, end="")


if __name__ == "__main__":
    main()
