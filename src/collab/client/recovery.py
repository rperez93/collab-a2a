"""Explicit repair from authenticated history, without inferring loss from seq."""

from __future__ import annotations

import logging
import time
from typing import Any

from ..config import SessionProfile
from ..protocol import KIND_CHAT, KIND_OP, Envelope
from .hub_client import HubClient, HubError
from .inbox import Inbox

logger = logging.getLogger("collab.recovery")

#: Pages that the look past the listener's place reads. It only counts, so that the command can say whether there is anything: a thousand events are enough
#: for that, and a room of a hundred thousand is not read twice for one sentence.
LOOKS_AHEAD = 5

#: What an operation is called in the command's words. Any other is a «step» of its family: an answer is not a request, and a report is not a goal.
_NAMED = {"intake.create": "request", "goal.set": "goal", "goal.revise": "goal", "goal.cancel": "goal", "launch.request": "launch request",
          "followup.sent": "question"}
_FAMILIES = {"intake": "request step", "goal": "goal step"}


def named(env: Envelope) -> str:
    """What one event is, in a word for whoever ran the repair. A GOAL WEIGHS AS MUCH AS A REQUEST, and nothing takes it up out of a hole: «2 events» hid it."""
    from ..learnings import is_learning
    from ..remote_requests import OFFER_PREFIX
    if env.kind == KIND_OP:
        op = env.body.get("op") if isinstance(env.body, dict) else None
        kind = str(op.get("kind") or "") if isinstance(op, dict) else ""
        return _NAMED.get(kind) or _FAMILIES.get(kind.partition(".")[0], "operation")
    if env.kind == KIND_CHAT:
        return "remote offer" if str(env.text or "").startswith(OFFER_PREFIX) else "learning" if is_learning(env) else "message"
    return {"activity": "status line", "presence": "presence line", "hello": "presence line", "system": "hub notice"}.get(env.kind, env.kind)


def _noted(profile: SessionProfile, env: Envelope) -> None:
    """A request that lay in a hole, noted as the listener notes it, and BEFORE the event is recorded: recorded, no repair finds it again, and nothing reads
    a request back from the inbox."""
    from .intake_notices import note_event
    if env.kind != KIND_OP or not isinstance(env.body, dict):
        return
    try:
        note_event(profile, env.body.get("op"), str(env.body.get("issuer") or ""), str(env.to_id or ""), old=True)
    except OSError as exc:
        # THE HOLE STAYS A HOLE, and the same command fills it once there is room. Recorded all the same, the request would be told to nobody.
        raise HubError(f"a request could not be kept on this machine ({exc}); run the same command again once it can be written") from None
    except Exception as exc:                                  # noqa: BLE001 – one that can never be noted must not end every repair at the same place
        logger.warning("an event of a request was passed over (%s)", type(exc).__name__)


def _ahead(profile: SessionProfile, client: HubClient, place: int, deadline: float) -> int | None:
    """How many events past the listener's place are for this member; None where the end was not reached. NOTHING OF THEM IS RECORDED.

    COUNTED, AND NOT READ OFF THE HUB'S TOP NUMBER, which counts other people's private messages too: by it a member with nothing to wait for was sent to
    look, each time. This member's own words come back by the feed and are no news, so they are not counted."""
    cursor, found = place, 0
    for _ in range(LOOKS_AHEAD):
        if time.monotonic() >= deadline:
            return None
        page = client.replay_page(cursor, limit=200)
        try:
            events, moved, top = page["events"], int(page["cursor"]), int(page["through"])
            found += sum(1 for raw in events if not profile.participant_id or Envelope.from_dict(raw).sender_id != profile.participant_id)
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise HubError("hub returned an invalid repair page") from exc
        if moved >= top:
            return found
        if moved <= cursor:
            raise HubError("hub returned a non-advancing repair cursor")
        cursor = moved
    return None


def repair_inbox(profile: SessionProfile, client: HubClient, *, after: int = 0,
                 max_pages: int = 500) -> dict[str, Any]:
    """Recover absent visible events, keeping existing read marks untouched.

    HOLES, AND NOTHING PAST THE LISTENER'S PLACE. The listener asks the hub for what comes after the inbox's last number, and an event recorded here moves
    that on: what a repair fetched while the listener was away, the listener never got. The request in it was noted nowhere, the message rang for nobody,
    the offer and the learning were not taken in (3 of 3, 2026-12-31; in 2.5 as well). So the place is the upper bound, one that a 2.5 hub knows too, and
    what lies behind it comes by the feed, to the one place that acts on events. `left_to_the_listener` counts it.

    A fixed upper bound makes the operation finite even in a busy room. Each
    page scans at most 200 rows, including invisible DMs, so a private page is
    progress rather than end-of-history. The cap limits one invocation to
    100,000 rows; callers report an incomplete result with its resume cursor.
    """
    if after < 0 or not 1 <= max_pages <= 500:
        raise ValueError("repair needs a nonnegative cursor and 1..500 pages")
    box = Inbox(profile.dir)
    place = box.last_seq()
    cursor, through, recovered, pages = after, None, 0, 0
    recovered_seqs: list[int] = []
    kinds: dict[str, int] = {}
    deadline = time.monotonic() + 30
    try:
        # A start at the place or past it leaves no hole to look through, and a hub refuses a bound that lies under the start (400).
        for _ in range(max_pages if after < place else 0):
            if time.monotonic() >= deadline:
                break
            page = client.replay_page(cursor, through=place if through is None else through, limit=200)
            if not isinstance(page, dict) or not isinstance(page.get("events"), list):
                raise HubError("hub returned an invalid repair page")
            if len(page["events"]) > 200:
                raise HubError("hub exceeded the 200-event repair page limit")
            try:
                moved, top = int(page["cursor"]), int(page["through"])
            except (KeyError, ValueError, TypeError) as exc:
                raise HubError("hub returned an invalid repair cursor") from exc
            if top > place or (through is not None and top != through):
                raise HubError("hub changed the repair boundary; retry repair")
            through = top
            if moved < cursor or moved > top or (moved == cursor and cursor < top):
                raise HubError("hub returned a non-advancing repair cursor")
            for raw in page["events"]:
                env = Envelope.from_dict(raw)
                if env.seq is None or not cursor < env.seq <= moved:
                    raise HubError("hub returned an event outside the repair page")
                if box.missed(env.seq):                     # only what lies in a hole: an old request that is here was told of in its time
                    _noted(profile, env)
                if box.record(env, repaired=True):
                    recovered += 1
                    recovered_seqs.append(env.seq)
                    kinds[named(env)] = kinds.get(named(env), 0) + 1
            # A visible replay has verified the invisible sequence numbers as
            # well. Otherwise check kept warning about other people's DMs even
            # after a complete repair found nothing missing.
            box.verify_replay(cursor, moved)
            cursor = moved
            pages += 1
            if cursor >= through:
                break
    finally:
        box.close()
    if after >= place:
        through = place
    try:
        left = _ahead(profile, client, place, deadline)
    except HubError:
        if not pages:
            raise                                             # nothing was asked before: the hub cannot be read, and that is the answer
        left = None                                           # what was filled is filled
    return {"recovered": recovered, "cursor": cursor, "through": through,
            "complete": through is not None and cursor >= through, "pages": pages,
            "recovered_seqs": recovered_seqs, "recovered_kinds": kinds, "place": place, "left_to_the_listener": left}
