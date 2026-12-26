"""Tell the machines of those whose requests a restored host had recorded, as it lets go (H6.6, `server/held_here.py`).

OVER THE FEEDS THAT ARE OPEN, as an event of a name of its own with no number, in no history: a listener that does not know it
passes over it, as those of the released versions do. Each member hears only of its OWN requests, by their ids and nothing
else: no words, no kind, no name of anybody. And how many messages, tasks, comments, files and projects of its own there are besides,
which are in no member's outbox, with the times of the first and the last (`others`, in the first event alone). No new route, and nothing goes to the host that has the session now.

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

#: What is counted, by the kind of its event. MESSAGES AND COMMENTS ONE BY ONE; of the rest how many different ones, since one claim
#: of a task is up to three events. EACH KIND BY WHAT WAS DONE, for the name on an event is not always its author's:
#: - a FILE only as it is shared. The hub writes «received» under the name of whoever FETCHED it, and they were told of a file
#:   that they had written.
#: - a COMMENT is an event of the task or the project it is on, and is none of those.
#: - a TASK and a PROJECT by every other act: proposing, claiming, reporting, checking one, a pull request on it. Each is what this member
#:   did, on a task of anybody's, and a claim that did not come over is worth a look at the board. So these are said as «changed», and
#:   not as «wrote» (`operations.describe_untold`).
#: - a MESSAGE always. One is not typed by whoever it names: the session's standing goal, that goes to each who joins, in the host's name.
#:   It has no mark of its own, and only the host's own person can read one too many for it.
COUNTED = {"chat": "messages", "task": "tasks", "file": "files", "project": "projects"}


def counted_as(kind: str, verb: str) -> str:
    """The kind it is counted under, or ""."""
    if kind in ("task", "project") and verb == "comment":
        return "comments"
    return "" if kind == "file" and verb != "shared" else COUNTED.get(kind, "")


#: The highest count that is said (`client/former_host.COUNT`), which nobody comes near: a host takes a few hundred a minute.
COUNT = 100_000

_ID = re.compile(r"op_[0-9a-f]{32}")


def others(rows: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """By member: how many of each kind it wrote that no outbox knows of, and between which times. Numbers alone."""
    from ..protocol import local_datetime
    found: dict[str, dict[str, Any]] = {}
    for row in rows:
        kind, at = counted_as(row.get("kind") or "", getattr(row, "verb", "")), row.get("at")
        when = local_datetime(at) if isinstance(at, str) else None      # an event keeps its time as text
        at = when.timestamp() if when is not None else at
        if not kind or not row.get("author_id") or not isinstance(at, (int, float)):
            continue
        said = found.setdefault(row["author_id"], {"kinds": {}, "first": at, "last": at})
        said["kinds"].setdefault(kind, set()).add(row.get("seq") if kind in ("messages", "comments") else row.get("id"))
        said["first"], said["last"] = min(said["first"], at), max(said["last"], at)
    return {who: {"kinds": {kind: min(len(which), COUNT) for kind, which in said["kinds"].items()},
                  "first": int(said["first"]), "last": int(said["last"])} for who, said in found.items()}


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
        until, loop, rows = time.monotonic() + WITHIN, of.get("loop"), list(rows)
        besides = others(rows)
        theirs: dict[str, dict[str, None]] = {who: {} for who in besides}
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
                for at in range(0, max(1, min(len(ids), AT_A_TIME * PIECES)), AT_A_TIME):
                    said = {"session": session_id, "term": int(store.term), "to": member, "ids": ids[at:at + AT_A_TIME]}
                    if at == 0 and member in besides:
                        said["others"] = besides[member]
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
        logger.warning("this host had taken what %d member(s) wrote after it may have lost the session; %d of them heard so on "
                       "their feed", len(theirs), told)
    return tell


__all__ = ["AT_A_TIME", "COUNT", "COUNTED", "PIECES", "WITHIN", "install", "others"]
