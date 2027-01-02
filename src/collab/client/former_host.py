"""A host says, as it lets go, which of this participant's requests it took after it may have lost the session (H6.6).

A host that was started from a backup made before a handoff answers in good faith until it hears of its successor. What it
answered is «recorded» in the outbox here, so it was never sent again, and nobody was told that the session may not have it.

WHO IS BELIEVED: the host that recorded the request, and nobody else. Its telling is signed with its signing key, which is in
no copy of the session's database (`collab.succession`); and the outbox keeps, beside each request, the term and the key that
whoever recorded it had PROVED to that client, seconds before at the most. So a telling changes only entries of THIS outbox, still «recorded», of that
term and of a key that verifies it. The feed it came by proves nothing and need not: anybody else's signature fits no entry.

WHAT IT DOES: the entry is `former_host` from then on, and its person or agent is told once, by the way of every request that
was not run. NOTHING IS SENT AGAIN. `collab again ID` does that, for whoever decides it.

OF WHAT IS IN NO OUTBOX it says how many (`others`): a message, a task, a comment, a file or a project goes straight to the hub, and no
entry here could be looked at. Messages and comments come whole besides, in tellings of their own (`given_back`), and are counted here
only where they did not. That is a notice and nothing else: said once, by the same way, no entry changes, nothing is sent and
nothing is started. Here there is no entry whose key would prove who speaks, so it is believed only by the key that this host had
PROVED on the very feed it came by. NOT ONE CHARACTER OF THE HOST'S IS SHOWN: it gives kinds that are on our list, whole numbers and two
times, and whatever is none of those is dropped (`counted`). The sentence is ours (`operations.describe_untold`).

Nothing is heard by a listener that is not connected in that moment.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

logger = logging.getLogger("collab.daemon")

#: Ids in one telling, as the host sends them (`server/tell_authors.py`).
MOST = 200
#: The kinds that are said, in this order, and the highest number of one (`server/tell_authors.COUNT`).
KINDS = ("messages", "comments", "tasks", "files", "projects")
COUNT = 100_000
#: How far a time may lie in the past, or ahead of this machine's clock. No such host runs for a year unheard.
PAST, AHEAD = 366 * 86_400.0, 86_400.0

_ID = re.compile(r"op_[0-9a-f]{32}")


def counted(others: Any, now: float) -> dict[str, Any] | None:
    """What is left of it that can be said: known kinds with whole numbers, and two times. None where that is nothing."""
    if not isinstance(others, dict) or not isinstance(others.get("kinds"), dict):
        return None
    first, last = others.get("first"), others.get("last")
    # COMPARED AS IT IS and made no float of: a whole number of 400 figures is one that has none, and raises.
    if any(type(at) not in (int, float) or at != at for at in (first, last)) or not (
            now - PAST <= first <= last <= now + AHEAD):
        return None
    kinds = {kind: n for kind in KINDS if type(n := others["kinds"].get(kind)) is int and 0 < n <= COUNT}
    return {"kinds": kinds, "first": int(first), "last": int(last)} if kinds else None


def heard(profile: Any, data: str, host: Any = None) -> list[str]:
    """Take in one telling. The ids whose entries changed; [] for anything that is not for this participant or not shown to
    come from the host that recorded them. `host`: the term, with its key, that was proved on the feed it came by. Blocking."""
    from .. import succession
    from .operations import Outbox
    try:
        said = json.loads(data)
    except (ValueError, RecursionError):
        return []
    # MORE THAN THESE may be there one day, and is signed with the rest and passed over here.
    if not isinstance(said, dict) or not {"session", "term", "to", "ids", "signature"} <= set(said):
        return []
    term, ids, signature = said["term"], said["ids"], said.pop("signature")
    if (said["session"] != profile.session_id or not profile.participant_id or said["to"] != profile.participant_id
            or type(term) is not int or not isinstance(ids, list) or len(ids) > MOST
            or not all(isinstance(one, str) and _ID.fullmatch(one) for one in ids)):
        return []
    box = Outbox(profile.dir)
    # THE REQUESTS FIRST, and the rest by itself: whatever is wrong with a count takes nothing from them.
    changed = box.of_a_former_host(ids, term, lambda key: succession.signed_by(key, "former-host", said, signature)) if (
        ids and box.path.exists()) else []
    try:
        others, key = counted(said.get("others"), time.time()), getattr(host, "key", "")
        if others and key and int(host) == term and succession.signed_by(key, "former-host", said, signature):
            # WHICH TELLING IT WAS, for the words that come behind it are not to be counted twice (`given_back.left`).
            telling = said.get("telling")
            box.others_of_a_former_host(signature, f"{term} {key}", {**others, **({"telling": telling} if isinstance(telling, str) and len(telling) == 16 else {})})
    except Exception as exc:                                  # noqa: BLE001 – it is a notice, and is left out
        logger.warning("what else a former host had taken could not be noted (%s)", type(exc).__name__)
    return changed


__all__ = ["COUNT", "KINDS", "MOST", "counted", "heard"]
