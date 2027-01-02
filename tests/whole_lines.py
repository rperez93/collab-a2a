"""What ANOTHER PROCESS has written to a file of lines so far, without a last one that is only half there.

A writer that opens the file, writes one line with its newline and closes it makes one `write` of it, and a reader beside it can see half of that all the same: the file
grows page by page, and where a line crosses a multiple of 4,096 bytes the first page's part is there before the rest. Played on 2027-01-01, one process writing and one
looking: 364, 382 and 3,461 of some 75,000 looks ended in half a line, and every one of them at a page's end. In GitHub's runs since 2026-12-28 it was seen once, on
Python 3.11: «Unterminated string», from a dashboard's record that a test read while the dashboard wrote it. Whether that line stood at a page's end its log does not say."""
from __future__ import annotations

from pathlib import Path


def written(path: Path) -> str:
    """Up to the last newline: a piece behind it is no line yet, and is read at the next look. "" for a file that is not there. CUT AS BYTES: a character may be torn too."""
    try:
        there = Path(path).read_bytes()
    except FileNotFoundError:
        return ""
    return there[:there.rfind(b"\n") + 1].decode(errors="replace")
