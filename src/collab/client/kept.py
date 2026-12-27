"""A message kept until the host is back, because its sender chose that (`collab send --when-back`).

NOT BY ITSELF. Words are no change of state with a revision that the hub can refuse as stale: they act on whoever reads them, at
the moment they are read. So one typed while the host is out of reach is refused where it was typed, and only its sender may say,
for that message, that it is still worth saying later.

IT WAITS IN THE OUTBOX OF THE OPERATIONS (`operations.db`), inside its bounds, under an id that is the hub's delivery key too:
however often it is sent, it is in the conversation once. The listener sends it to whoever hosts the session then. AT THAT MOMENT
IT IS CHECKED AS NEW WORDS ARE, and more closely: whom it was for has to be in the session under the name its sender wrote to, and
the room to be there with its sender in it (`when_back`, `server/app.py`). Where one of them is not, it is not delivered; nor is it
after an hour. Its sender is told of either as of a request that was not run (`Outbox.untold`).
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from ..held import SAID_FROM, TYPED_LIFETIME, length, longest, stamp, waited
from ..protocol import Envelope, surroundings_refusal

#: Not a kind of the protocol: it is never sent to `/ops`. In the outbox it stands beside those that are.
KIND = "chat.when_back"

#: The words that a refusal and a receipt share, in the command and in the composer.
NOTHING_SENT = "nothing was sent"

#: How a reason says so already: ours, and the client's own.
UNSENT = (NOTHING_SENT, "nothing of yours was sent", "this request was not sent")


class CannotKeep(ValueError):
    """Why this message cannot be kept, in words for whoever typed it."""


def away(exc: Exception) -> bool:
    """Is it that this session's host cannot be reached now, in answer to `HubClient.check_host`?

    A host that ANSWERED and is too old raises for itself, with no cause behind it: waiting does not mend that. Nobody there,
    a tunnel that is down (which answers with a page of its own) and another session's hub at the address are «not now»."""
    from .hub_client import NotAuthority, WrongSession
    return isinstance(exc, (NotAuthority, WrongSession)) or exc.__cause__ is not None


def unreached(client: Any, exc: Exception) -> bool:
    """`away`, of an exception that a whole request through `client` ended in: was the host out of reach, and did nothing leave?

    ONLY WHERE THAT IS CERTAIN. A connection that was lost after the request had gone leaves open whether the hub has the
    message, and to keep it then would be to say it twice."""
    import httpx
    from .hub_client import NotAuthority, WrongSession
    return (isinstance(exc, (NotAuthority, WrongSession)) or isinstance(exc.__cause__, (httpx.ConnectError, httpx.ConnectTimeout))
            # No bearer leaves before the host has been looked at, and this one never passed that.
            or (exc.__cause__ is not None and not getattr(client, "_verified_url", True)))


def not_sent(exc: Exception) -> str:
    """A refusal before anything left, with that said once."""
    said = str(exc)
    # The client's own reason ends with it by now, for a host that nobody can reach (`client/unreached.py`), in words of its own.
    return said if any(ending in said.lower() for ending in UNSENT) else f"{said}; {NOTHING_SENT}"


def last_known_id(profile: Any, name: str) -> str:
    """Whose id that name was when the roster was last seen here, or "". The hub decides at delivery whether it still is."""
    try:
        rows = json.loads((Path(profile.dir) / "snapshot.json").read_text(encoding="utf-8")).get("participants")
    except (OSError, ValueError, AttributeError):
        return ""
    found = {r["id"] for r in rows if isinstance(r, dict) and r.get("name") == name and isinstance(r.get("id"), str)} \
        if isinstance(rows, list) else set()
    return found.pop() if len(found) == 1 else ""


def message(text: str, *, to: str = "", to_id: str = "", room: str = "", thread: str = "") -> dict[str, Any]:
    from ..orchestration_schema import new_op_id
    from ..remote_requests import OFFER_PREFIX
    if text.startswith(OFFER_PREFIX):
        raise CannotKeep(f"a request that needs their approval has a life of its own and is not kept; {NOTHING_SENT}")
    if reason := surroundings_refusal(Envelope(kind="chat", room=room, thread=thread)):
        raise CannotKeep(f"{reason}; {NOTHING_SENT}")
    if to and not to_id:
        raise CannotKeep(f"nobody called {to!r} was in the roster when it was last seen here; {NOTHING_SENT} and nothing is kept")
    return {"op_id": new_op_id(), "kind": KIND, "text": text, "to": to, "to_id": to_id, "room": "" if to_id else room,
            "thread": thread, "kept_at": stamp()}


def age(op: dict[str, Any], queued_at: Any = None) -> float:
    """For its hour, and so the longer of what two clocks say (`held.longest`)."""
    return longest(op.get("kept_at"), queued_at)


def body(op: dict[str, Any]) -> dict[str, Any]:
    """What goes to the hub; how long it has waited, by now."""
    seconds, least = waited(op.get("kept_at"))
    return {"kind": "chat", "text": op["text"], "to": op.get("to") or None, "room": op.get("room") or None,
            "thread": op.get("thread") or None, **({"to_id": op["to_id"]} if op.get("to_id") else {}),
            "body": {"collab_worker_delivery": op["op_id"]}, "when_back": True,
            **({"held_s": seconds, **({"held_least": True} if least else {})} if seconds >= SAID_FROM else {})}


def target(op: dict[str, Any]) -> str:
    return f"@{op['to']}" if op.get("to") else f"#{op.get('room') or 'general'}"


def shown(op: dict[str, Any], now: float) -> dict[str, Any]:
    """One that waits, for `collab status` and the dashboard: which, to whom, until when."""
    return {"op_id": str(op.get("op_id")), "target": target(op), "text": str(op.get("text") or "")[:60],
            "until": round(now + max(TYPED_LIFETIME - age(op), 0))}


def line(row: dict[str, Any]) -> str:
    """«to @ann «…», until 10:49 · collab send --take-back op_…»."""
    until = time.strftime("%H:%M", time.localtime(row["until"]))
    return f"to {row['target']} «{row['text']}», waiting for the host until {until} · collab send --take-back {row['op_id']}"


def keep(profile: Any, op: dict[str, Any]) -> None:
    """On disk, and no attempt here: whoever keeps a message has just seen that the host is not there. A second look cost as much
    as the first, and in a cut that says nothing the command took 10.5 s to answer. The listener tries at once when the host is
    back. Raises `operations.Backpressure`."""
    from .operations import Outbox
    Outbox(profile.dir).enqueue(op)


def tell_the_worker(root: Path, op: dict[str, Any]) -> None:
    """The conversation worker answers peers in this participant's name. One that did not know what its own agent had said
    would answer as though it had not. NEVER at the price of the message: it is in the session by now."""
    import sqlite3
    from ..worker import Store
    try:
        store = Store(root)
        if store.enabled():
            store.said_directly(op["op_id"], op["text"], to=op.get("to") or "", to_id=op.get("to_id") or "", room=op.get("room") or "")
    except (OSError, ValueError, sqlite3.Error):
        import logging
        logging.getLogger(__name__).warning("the worker was not told of the kept message %s", op["op_id"])


def may_have_arrived(client: Any, exc: Exception) -> bool:
    """Does this failure of a request through `client` leave open whether the hub has what was sent? A hub that failed (a 5xx) may
    have stored it first, and so may one whose answer was lost."""
    import httpx
    status = getattr(exc, "status", 0)
    return (status >= 500 and status != 503) or (isinstance(exc.__cause__, httpx.HTTPError) and not unreached(client, exc))


def take_back(profile: Any, op_id: str) -> tuple[bool, str]:
    """(taken back?, what is so now)."""
    from .operations import Outbox
    box = Outbox(profile.dir)
    row = box.get(op_id) if box.path.exists() else None
    if row is None or row["op"].get("kind") != KIND:
        return False, f"no message {op_id} was kept here"
    if not box.take_back(op_id):
        row = box.get(op_id) or row
        state = row["state"]
        if state == "queued":
            return False, "it is being sent at this moment; ask again in a few seconds"
        if state == "recorded":
            return False, f"too late: the hub has it, as #{row['answer'].get('seq')}"
        if state == "withdrawn":
            return False, "it was taken back before"
        if row["answer"].get("code") == "expired_unanswered":
            return False, "it is over, and may or may not be in the session: it was sent and no answer came back. Look at the conversation"
        return False, "it was not delivered, and will not be"
    if row["attempts"]:
        return True, ("taken back, and it may be in the session all the same: it was sent, and no answer came back. "
                      "Look at the conversation")
    return True, "taken back; it was never sent"


#: What the hub says of a kept message that cannot be delivered any more, for its sender.
WHY = {"recipient_gone": "they are not in the session any more", "recipient_renamed": "they go by another name now",
       "room_gone": "the room is not there any more, or you are not in it",
       "unauthorized": "you are not in the session any more"}


def describe(op: dict[str, Any], state: str, answer: dict[str, Any]) -> str:
    """One line for its sender: what became of it, and why."""
    from ..names import quoted
    from ..protocol import scrub
    # MARKED AS A NAME: whoever it was for chose it, and this line is typed before the agent in collab's own voice.
    whom = quoted(op["to"]) if op.get("to") else scrub(target(op))
    head = f"Collab request: your message to {whom}, kept until the host was back, "
    # WHOLE: a message is 8,000 characters at the most, and what is cut here its sender has nowhere else.
    said = f": «{scrub(str(op.get('text') or ''))}»"
    if state == "expired":
        if answer.get("code") == "expired_unanswered":
            return (f"{head}waited {length(TYPED_LIFETIME)} and may or may not be in the session, since it was sent and no answer came back. "
                    f"Look at the conversation before you say it again{said}")
        return (f"{head}waited {length(TYPED_LIFETIME)} and was NOT delivered. Read what was said meanwhile, and say it again only if it is "
                f"still true{said}")
    why = WHY.get(str(answer.get("code")), scrub(str(answer.get("detail") or answer.get("code") or "the hub refused it"))[:200])
    return f"{head}was NOT delivered – {why}{said}"
