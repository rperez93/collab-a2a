"""The listener's record of messages (`inbox.jsonl`), read by somebody else while it is written: whole lines, one at a time.

HALF A LINE CAN BE SEEN. The listener writes each message with its newline in one `write`, and where that crosses a page of the file (4,096 bytes) a reader
finds the first part before the rest: for some 7 µs, and up to 340 µs on a processor that others want too. `collab listen --delivery full` and the plain
`collab watch` took that half for a line, could not read it, and then could not read the rest: one message was shown to nobody, and the wake stayed silent, since
somebody was reading. Torn inside a letter of several bytes it ended them, and the full screen too. So it is on 2.5.0,
2.5.1 and 3.0, played on each with the write split on purpose.

RARE. COUNTED on 2027-01-01 on the three together, with nothing forced, by somebody who did not find it: one of 71,888 messages missed, each before seven readers;
that one in a flood of 83 a second on a machine loaded on purpose, and none without that load.

So what is behind the last newline is no line yet, and nobody's place goes past it. NOTHING HERE WRITES, and the database is not asked.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from ..protocol import Envelope

#: Read at once. A message is some hundred bytes, and at most 8,000 letters and 80 KiB of body.
LOOK = 256 * 1024
#: The longest line that is waited for, 4 MiB: the half of one and a whole one behind it, each the largest event that a listener takes from its hub (`bounded_answer.EVENT_MOST`,
#: written out here: that module brings the whole of httpx, and a test holds the two together). One that is longer is none of ours; held back for its newline it would hold back everything behind it, and grow in memory. It is passed over, and counted (`dropped`).
LINE_MOST = 4 * 1024 * 1024
#: How every record begins, in each release since 2.0: the first key of `Envelope.to_dict`.
BEGINS = b'{"collab": '
#: Bytes looked through for one line's beginning, all tries together: each goes over the rest of the line. The worst that a member can send, a body of 80 KiB that is nothing but
#: beginnings, 7,400 of them, with a whole such message behind its half, takes 0.9 GiB.
TRIED_MOST = 1024 * 1024 * 1024


def read(line: bytes) -> Envelope | None:
    """The message in a line, or None for a line that is none. Never raises.

    A LISTENER THAT WAS KILLED IN A LINE LEAVES HALF OF IT, and the next one gets that message again and writes it whole BEHIND THE HALF, in one line. So where a line
    is no record, each later beginning is tried, from left to right. None but the true one can read to the line's end: in an open string the record's first
    quotation mark ends the string, and an open brace is closed by nothing behind it. EACH IS DECODED BY ITSELF: the half may be torn inside a letter."""
    at = tried = 0
    while at >= 0 and tried < TRIED_MOST:
        try:
            return Envelope.from_dict(json.loads(line[at:].decode("utf-8")))
        except Exception:                                     # noqa: BLE001 – nested too deep, no object, a wrong type: no record either way
            tried += len(line) - at
            at = line.find(BEGINS, at + 1)
    return None


def last_line_end(path: Path) -> int:
    """Where to begin if only what comes from now on is wanted: just behind the last newline, and NOT AT THE END OF THE FILE. That may be the middle of a line, and
    the message in it would be missed; it is in no database yet, since its line is written first. 0 for a file that is not there."""
    try:
        with open(path, "rb") as file:
            at = size = file.seek(0, os.SEEK_END)
            while at > 0 and size - at < LINE_MOST:
                here = max(at - 64 * 1024, 0)
                file.seek(here)
                found = file.read(at - here).rfind(b"\n")
                if found >= 0:
                    return here + found + 1
                at = here
            return at if at == 0 else size
    except OSError:
        return 0


class Records:
    """Each message that comes into the file from `at` on, once. `at` None: from now on (`last_line_end`)."""

    def __init__(self, path: Path, at: int | None = None) -> None:
        #: Behind the last line that was given out or passed over: where another reader goes on.
        self.at = last_line_end(path) if at is None else at
        #: Lines that were longer than is waited for.
        self.dropped = 0
        self._file = open(path, "rb")
        self._file.seek(self.at)
        self._held, self._looked, self._passing = bytearray(), 0, False

    def __enter__(self) -> Records:
        return self

    def __exit__(self, *_error) -> None:
        self._file.close()

    def take(self) -> Envelope | None:
        """The next message, or None where no whole line waits. ONE AT A TIME: whoever asks has other things to look at between two of them."""
        while True:
            end = self._held.find(b"\n", self._looked)
            if end < 0:
                self._looked = len(self._held)
                if self._looked > LINE_MOST or self._passing:
                    self.dropped += not self._passing
                    self._passing = True
                    self._forget(self._looked)
                more = self._file.read(LOOK)
                if not more:
                    return None
                self._held += more
                continue
            line, passing = bytes(self._held[:end]), self._passing
            self._forget(end + 1)
            self._passing = False
            if passing:
                continue
            if len(line) > LINE_MOST:                       # its newline came with the look that went past the bound
                self.dropped += 1
            elif line.strip() and (found := read(line)) is not None:
                return found

    def _forget(self, much: int) -> None:
        del self._held[:much]
        self.at += much
        self._looked = 0
