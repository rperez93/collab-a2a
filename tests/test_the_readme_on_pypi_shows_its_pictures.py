"""PyPI shows the README with no repository beside it, so nothing in it may be relative there."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "readme-for-pypi.py"
RAW = "https://raw.githubusercontent.com/rperez93/collab-a2a/v9.8.7/"
BLOB = "https://github.com/rperez93/collab-a2a/blob/v9.8.7/"


def _targets(text: str) -> list[str]:
    outside = "".join(re.split(r"^\s*```.*$", text, flags=re.M)[::2])
    return re.findall(r"\]\(([^)\s]+)\)", outside) + re.findall(r"<(?:img|a)\b[^>]*?(?:src|href)=\"([^\"]+)\"", outside)


def test_every_picture_and_link_is_an_address_at_the_tag_and_the_readme_is_left_alone():
    before = (ROOT / "README.md").read_bytes()
    done = subprocess.run([sys.executable, str(SCRIPT), "v9.8.7"], capture_output=True, text=True, timeout=60,
                          check=True).stdout
    assert (ROOT / "README.md").read_bytes() == before

    old, new = _targets(before.decode()), _targets(done)
    assert len(old) == len(new) > 40, "the links are no longer being found"
    relative = [(a, b) for a, b in zip(old, new) if not re.match(r"[a-z]+:", a)]
    assert len(relative) > 20
    for was, now in relative:
        assert now.startswith((RAW, BLOB)), f"{was} became {now}"
        path = now.removeprefix(RAW).removeprefix(BLOB).partition("#")[0]
        assert (ROOT / path).is_file(), f"{now} leads to nothing in this tree"
        assert now.startswith(RAW) == path.endswith((".png", ".gif", ".svg")), now
    assert all(a == b for a, b in zip(old, new) if re.match(r"[a-z]+:", a)), "an address was changed"


def test_what_is_in_a_block_of_code_is_not_a_link(tmp_path):
    """And written in place it is the same text, which is what the publishing machine builds from."""
    (tmp_path / "scripts").mkdir()
    copy = tmp_path / "scripts" / SCRIPT.name
    copy.write_text(SCRIPT.read_text())
    readme = tmp_path / "README.md"
    readme.write_text("![a\nb](p.png) [`c`](d.md#e) [f](#g)\n```\n[h](i.md)\n```\n[j](k.md)\n")
    subprocess.run([sys.executable, str(copy), "v9.8.7", "--in-place"], timeout=60, check=True)
    assert readme.read_text() == (f"![a\nb]({RAW}p.png) [`c`]({BLOB}d.md#e) [f]({BLOB}README.md#g)\n"
                                  f"```\n[h](i.md)\n```\n[j]({BLOB}k.md)\n")
