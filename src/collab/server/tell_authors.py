"""Tell the machines of those whose requests a restored host had recorded, as it lets go (H6.6, `server/held_here.py`).

OVER THE FEEDS THAT ARE OPEN, as an event of a name of its own with no number, in no history: a listener that does not know it
passes over it, as those of the released versions do. Each member hears only of its OWN requests, by their ids and nothing
else: no words, no kind, no name of anybody. No new route, and nothing goes to the host that has the session now.

SIGNED with this host's signing key, over the session, the term it served under, whom it is for and the ids. A member believes
it for requests that it had recorded with this host in this term, and for no others (`client/former_host.py`).

NEVER IN THE WAY OF THE END. It runs behind the list, on the same thread, in what is left of the same five seconds
(`held_here.WITHIN`), and has a limit of its own besides (`WITHIN`). Whoever is not connected then is not told, nor is anybody
by a host that hears of its successor at its start and serves nobody.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from pathlib import Path
from typing import Any, Callable, Iterable

logger = logging.getLogger("collab.hub")

#: Ids in one telling (`client/former_host.MOST`): the 201st is in a second one. And tellings to one member, of whose feed the
#: queue holds 256: past 2,000 requests, 83 minutes of the 24 that the hub takes from one member in a minute, the rest are in the
#: list alone, and the log says so.
AT_A_TIME, PIECES = 200, 10
#: The whole of it: putting it into the feeds, and waiting for the feeds to have taken it.
WITHIN = 2.0

_ID = re.compile(r"op_[0-9a-f]{32}")


def install(app: Any, hub: Any, store: Any, session_id: str) -> Callable[[Iterable[dict[str, Any]]], None]:
    """`tell(rows)`, for the thread that has written the list. It never raises."""
    of: dict[str, Any] = {}

    @app.on_event("startup")
    async def _loop() -> None:
        of["loop"] = asyncio.get_running_loop()

    def tell(rows: Iterable[dict[str, Any]]) -> None:
        try:
            _tell(rows)
        except Exception as exc:                              # noqa: BLE001 – the host ends all the same
            logger.warning("those whose requests this host had recorded could not be told: %s", type(exc).__name__)

    def _tell(rows: Iterable[dict[str, Any]]) -> None:
        from .. import succession
        until, loop, theirs = time.monotonic() + WITHIN, of.get("loop"), {}
        for row in rows:
            if isinstance(row.get("id"), str) and _ID.fullmatch(row["id"]) and row.get("author_id"):
                theirs.setdefault(row["author_id"], {})[row["id"]] = None
        directory = Path(store.path).parent
        if not theirs or loop is None or not (directory / succession.FILE).exists():
            return                                      # a key made now would be nobody's
        private, _ = succession.host_key(directory)

        if over := sum(max(0, len(ids) - AT_A_TIME * PIECES) for ids in theirs.values()):
            logger.warning("%d request(s) are in the list and are told to nobody: more than %d by one member", over, AT_A_TIME * PIECES)

        async def put() -> int:
            told = 0
            for member, ids in theirs.items():
                ids, heard = list(ids), False
                for at in range(0, min(len(ids), AT_A_TIME * PIECES), AT_A_TIME):
                    said = {"session": session_id, "term": int(store.term), "to": member, "ids": ids[at:at + AT_A_TIME]}
                    heard |= await hub.ask(member, {**said, "signature": succession.sign(private, "former-host", said)}, event="former-host")
                told += heard
            # TAKEN BY THE FEEDS before the server is told to stop, which ends them.
            while hub.waiting(theirs) and time.monotonic() < until:
                await asyncio.sleep(0.02)
            await asyncio.sleep(0.05)
            return told
        going = asyncio.run_coroutine_threadsafe(put(), loop)
        try:
            told = going.result(max(0.0, until - time.monotonic()) + 0.2)
        except BaseException:
            going.cancel()
            raise
        logger.warning("this host had recorded requests of %d member(s) after it may have lost the session; %d of them heard so on "
                       "their feed", len(theirs), told)
    return tell


__all__ = ["AT_A_TIME", "PIECES", "WITHIN", "install"]
