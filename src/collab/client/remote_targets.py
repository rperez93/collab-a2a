"""Which targets a remote request may name on a member's machine: asked here, and answered here for our own (S2.7, A6).

THE ANSWER IS THE LISTENER'S, never the agent's: nothing is typed, nothing is queued for a wake, no turn is spent, and the
question is not in the inbox. It is NAMES ONLY: the target that this participant's person bound with `collab remote bind`, as
long as what is armed is still what they bound. No program, no path, no word on whether it runs.

A NAME IS WHAT IT IS THERE: the number of a pane, a Codex thread's own id, or what the person typed for a tmux target, which can
be a session's name (`work:0.1`) and so somebody's. Never a path: `_identifier` lets no slash through. It opens nothing by itself: a request that names
it is reviewed and approved like every other.

TOLD ONLY WHERE THIS MACHINE'S OWN SETTING SAYS `allow` and the hub has that on record by its owner's key: the same two that a
launch from elsewhere needs (`remote_launch`). The hub asks the same before it passes a question on; a host
that asks without it is told nothing where the setting here is not `allow`. Where it is, the key's record is that host's own word.
"""
from __future__ import annotations

import re
import sqlite3
from typing import Any
from ..atomic import to_read

#: The most of an answer that is read, and the time for the whole of it: the hub waits six seconds for the other listener.
MAXIMUM, DEADLINE = 4096, 10.0

_QUESTION = re.compile(r"tq_[0-9a-f]{24}\Z")

ASK_THEM = ("no target names were told for {name}: ask them which one to name with --target. A request that names another is refused when they "
            "review it, and they are told then which name to give you")


# -- the answer ---------------------------------------------------------------------------------------

def names(profile: Any) -> list[str]:
    """The target bound on this machine for this participant, if a request could be delivered to it now. READ-ONLY: `Inbox.bound_target`
    ends what was approved where the command has changed, and a question from outside is no reason to do that."""
    from .. import wake
    from ..remote_delivery import destination, working_directory
    from ..remote_requests import Inbox, binding_digest
    path = Inbox(profile.dir).path
    if not path.exists():
        return []
    db = sqlite3.connect(to_read(path), uri=True, timeout=2)
    try:
        row = db.execute("SELECT target,digest FROM local_binding WHERE singleton=1").fetchone()
    finally:
        db.close()
    command = list(wake.read_config(profile.dir).command)
    if row is None or binding_digest(row[0], command, working_directory(profile)) != row[1] or destination(command)["session_id"] != row[0]:
        return []
    return [row[0]]


def told(profile: Any) -> list[str] | None:
    """What is answered to a member that asks; None for «not told». Blocking, and raises nothing: whatever fails is not told."""
    from . import remote_launch
    session_id = str(profile.session_id)
    try:
        if remote_launch._believed(remote_launch.setting(session_id), remote_launch.proof(session_id)) != "allow":
            return None
        return names(profile)
    except Exception:                                         # noqa: BLE001
        return None


def answer(profile: Any, said: Any) -> bool:
    """Answer a question that came on the feed. False for one that is none of ours to answer. Blocking."""
    from ..protocol import EXT_PREFIX
    from ..routes import options
    from .hub_client import HubClient
    if not isinstance(said, dict) or said.get("what") != "remote-targets" or not isinstance(said.get("id"), str) or not _QUESTION.match(said["id"]):
        return False
    with HubClient(profile.url, profile.token, timeout=3.0, session=getattr(profile, "session_id", ""),
                   state_dir=getattr(profile, "dir", None), **options(profile)) as hub:
        # WITH AN END TO IT: a hub that drips its receipt would hold one of the two places for good.
        hub._bounded_request("POST", f"{EXT_PREFIX}/remote-targets/{said['id']}", body={"targets": told(profile)},
                             maximum=MAXIMUM, label="receipt")
    return True


# -- the question -------------------------------------------------------------------------------------

class NotTold(ValueError):
    """No names, whatever the reason: said to the person as is."""


def ask(profile: Any, participant: str, name: str) -> list[str]:
    """The names a request to that member may be aimed at, or `NotTold`. BOUNDED: so many bytes and so many seconds, whatever
    the hub sends or does not send. ASKED ONCE: an older hub or listener is not asked again, and nothing here waits for one."""
    from ..protocol import EXT_PREFIX
    from ..remote_requests import target_names
    from .light_http import LightError, get_json
    try:
        said = get_json(profile, f"{EXT_PREFIX}/remote-targets", params={"to": participant}, maximum=MAXIMUM, timeout=DEADLINE, deadline=DEADLINE)
    except LightError as exc:
        if exc.status == 429:
            raise NotTold("asked too often: ask again in a minute") from None
        raise NotTold(ASK_THEM.format(name=name)) from None
    found = target_names(said.get("targets")) if isinstance(said, dict) and said.get("to") == participant else None
    if found is None:
        raise NotTold(ASK_THEM.format(name=name))
    return found


__all__ = ["DEADLINE", "MAXIMUM", "NotTold", "answer", "ask", "names", "told"]
