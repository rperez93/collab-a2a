"""The most that reasoning turns may use of a machine's account in an hour, held by the machine (R3.7).

THE HUB'S LIMITS ARE THE SESSION'S POLICY'S, and in shared mode any member's human may change that. A guest could raise what
everybody else's account spends, from 96,000 tokens in and 12,000 out an hour to 11,520,000 and 1,440,000, with the debates'
summaries on by default. So this is asked first and the hub after it: a policy can lower what is spent here, and cannot raise it.

EVERY TURN OF THIS MACHINE COUNTS, of any participant and any session: the file lies beside the lock that lets one turn run on the
machine (`paid_turn.lock_path`), and is read and written only by whoever holds that. Two machines with one account have one each.

WRITTEN BEFORE THE TURN STARTS, at the most that it can use, and made right by what the CLI reports. A run that dies leaves it as
it was: charged in full. What cannot be read counts as an hour that is used up, and is over in an hour; what cannot be written
starts no turn.

WHAT IT CANNOT DO. Any program that runs as you can change the setting, or this file. And the last turn's input is an estimate:
one that takes more than its cap goes over by that much, and stops every later one (`paid_turn`).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

FILE = "reasoning-hour.json"
SECONDS = 3600.0

#: Twelve turns at the cap of one: what the session's policy says when nobody has changed it.
INPUT_TOKENS = 96_000
#: Counted at the 4,000 that a turn is held to (`cli_reasoner.OUTPUT_CEILING`) and not at the 1,000 it is asked for, or this would
#: not be the most. At the 1,254 to 1,699 that were measured eight to ten turns can begin; under the hub's 12,000, which reserves
#: 1,000 for each, it is seven to nine. So as shipped it is the hub's that is felt.
OUTPUT_TOKENS = 16_000

#: What an unreadable file is taken for. Over whatever the settings allow.
_ALL = 1_000_000_000


class Hour:
    """`path`: the file. NOTHING HERE LOCKS: whoever calls has the machine's turn."""

    def __init__(self, path: Path, most: tuple[int, int]) -> None:
        self.path, self.most = path, most

    def used(self, now: float, *, look: bool = False) -> tuple[int, int] | None:
        """`look`: for somebody who only shows it and has no turn. Writes nothing, and is None where it cannot be read."""
        rows = self._rows(now, look=look)
        return None if rows is None else (sum(r["input"] for r in rows), sum(r["output"] for r in rows))

    def has_room(self, wanted: tuple[int, int], now: float) -> bool:
        return all(used + want <= most for used, want, most in zip(self.used(now), wanted, self.most))

    def begin(self, request_id: str, wanted: tuple[int, int], now: float) -> bool:
        """Count a turn, in full. False, and then it must not start, where there is no room or no writing it down."""
        if not self.has_room(wanted, now):
            return False
        return self._keep([*self._rows(now), {"id": request_id, "at": now, "input": wanted[0], "output": wanted[1]}])

    def end(self, request_id: str, now: float, *, sent: bool, used: dict[str, int]) -> None:
        """What it really used; a figure nobody gave stays as it was counted. One that was not sent used nothing."""
        self._keep([{**r, **used} if r["id"] == request_id else r for r in self._rows(now) if sent or r["id"] != request_id])

    def _rows(self, now: float, *, look: bool = False) -> list[dict[str, Any]] | None:
        try:
            with self.path.open("rb") as fh:
                found = json.loads(fh.read(1024 * 1024))
            # A clock that was set back leaves rows in the future, which would never be an hour old.
            rows = [{"id": str(r["id"]), "at": min(float(r["at"]), now), "input": int(r["input"]), "output": int(r["output"])} for r in found]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
            if look:
                return None
            rows = [{"id": "", "at": now, "input": _ALL, "output": _ALL}]
            self._keep(rows)                                # or it would begin its hour again at every look
        return [r for r in rows if now - r["at"] < SECONDS]

    def _keep(self, rows: list[dict[str, Any]]) -> bool:
        from .paid_turn import _write
        return _write(self.path, rows)


__all__ = ["FILE", "Hour", "INPUT_TOKENS", "OUTPUT_TOKENS", "SECONDS"]
