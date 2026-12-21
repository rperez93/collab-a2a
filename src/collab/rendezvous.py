"""One choice every party computes alike: the lowest hash of (key, candidate).

Plan 4.4 settles «who» questions — who breaks a tie, who reviews whom — by
rendezvous hashing, so that two daemons and the hub reach the same answer
without asking each other. That holds only while there is ONE copy of the
arithmetic: a second one that joined its parts differently would disagree with
the first in silence, and each side would refuse the other's choice. So it
lives here, outside `server/` and `client/`, and both import it.

PURE: no clock, no database, no roster. Who is a CANDIDATE is the caller's
rule; this only picks among them.

The parts are joined with NUL. An id may hold «:» (`orchestration_schema._ID`),
so joining on it made ("a:b", "c") and ("a", "b:c") the same input.
"""

from __future__ import annotations

import hashlib
from typing import Iterable


def lowest(candidates: Iterable[str], *key: object) -> str | None:
    """The candidate with the lowest hash of (*key, candidate); None of none.

    Removing a candidate that was not chosen changes nothing, which is what
    makes a roster change move only the choices it has to."""
    def weight(candidate: str) -> str:
        return hashlib.sha256("\0".join([*map(str, key), candidate]).encode()).hexdigest()
    return min(candidates, key=weight, default=None)


__all__ = ["lowest"]
