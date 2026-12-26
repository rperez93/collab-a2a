"""A host says, as it lets go, which of this participant's requests it took after it may have lost the session (H6.6).

A host that was started from a backup made before a handoff answers in good faith until it hears of its successor. What it
answered is «recorded» in the outbox here, so it was never sent again, and nobody was told that the session may not have it.

WHO IS BELIEVED: the host that recorded the request, and nobody else. Its telling is signed with its signing key, which is in
no copy of the session's database (`collab.succession`); and the outbox keeps, beside each request, the term and the key that
whoever recorded it had PROVED to that client, seconds before at the most. So a telling changes only entries of THIS outbox, still «recorded», of that
term and of a key that verifies it. The feed it came by proves nothing and need not: anybody else's signature fits no entry.

WHAT IT DOES: the entry is `former_host` from then on, and its person or agent is told once, by the way of every request that
was not run. NOTHING IS SENT AGAIN. `collab again ID` does that, for whoever decides it.

IT KNOWS ONLY REQUESTS THAT ARE IN AN OUTBOX: goals, launches, private requests and the like. A message, a task, a comment or a
file goes straight to the hub and leaves no entry here, so nothing is said of those. Nor is anything heard by a listener that
is not connected in that moment.
"""

from __future__ import annotations

import json
import re
from typing import Any

#: Ids in one telling, as the host sends them (`server/tell_authors.py`).
MOST = 200

_ID = re.compile(r"op_[0-9a-f]{32}")


def heard(profile: Any, data: str) -> list[str]:
    """Take in one telling. The ids whose entries changed; [] for anything that is not for this participant or not shown to
    come from the host that recorded them. Blocking."""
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
            or type(term) is not int or not isinstance(ids, list) or not 0 < len(ids) <= MOST
            or not all(isinstance(one, str) and _ID.fullmatch(one) for one in ids)):
        return []
    box = Outbox(profile.dir)
    if not box.path.exists():
        return []
    return box.of_a_former_host(ids, term, lambda key: succession.signed_by(key, "former-host", said, signature))


__all__ = ["MOST", "heard"]
