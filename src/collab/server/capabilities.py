"""What each participant can do, published at connection time (plan 4.6, S2.1).

`PUT /ext/collab/v1/capabilities` stores one participant's own document,
validated with `orchestration_schema.CAPABILITIES` and capped at
`MAX_CAPABILITIES_BYTES`. `GET /ext/collab/v1/capabilities?since=<rev>` pages
everyone's by ROSTER REVISION, and `/participant-skills` gains the same paging
while its unparameterised form keeps answering today's whole-roster readers.

THE REVISION is the point. A late arrival — a guest joining a session that has
run all morning, a daemon coming back from a sleep — must see every skill
before it schedules anything, and must not re-read everyone on every change to
stay current. So the store keeps one session-wide counter (`Store.roster_rev`)
that moves whenever a participant's capabilities, skill list or membership
changes; a reader reads from 0 once, keeps the highest `rev` it saw, and asks
only for what moved after it. A withdrawal moves it too, so a skill that left
is seen to have left.

WHAT A READER IS TOLD about a participant's skills is one of four states,
never inferred from silence:

* `unknown` — it has published nothing (an older client, or not yet), or a
  `skills` entry with no `count`, which is a client that shares its list and
  could not read it: the CLI running it was not recognised;
* `private` — it published capabilities without a `skills` entry, which is what
  `share_skill_list` off looks like; its list is not shown even if an older
  post left one behind;
* `stale` — its capabilities are older than `FRESH_SECONDS` and it is not
  connected to the feed, so nothing vouches that they still hold;
* `shared` — otherwise. And `withdrawn` for a participant that was removed.

Independent of `share_stats`, as the skill list already is: that setting
governs usage figures, and these are neither.

THE BINDING (`binding`: a thread handle and its generation) addresses a goal
to an exact thread, so it is published only to readers allowed to send one:
the participant itself, and participants that read operations (an older client
cannot send a goal, so has no use for an address). Who may send a goal in a
given session mode is S2.2's `permissions`; `binding_visible` is the one place
that question is asked.

THE STATION (`station`: does this machine take launches, and is its owner asked
each time) is served by the same means to whoever may ask for a launch
(`station_visible`). To everybody else it said who has a key enrolled, where an
agent starts with nobody asked and when an owner closed the machine, and they
could do nothing with it.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import Request

from ..orchestration_schema import CAPABILITIES, MAX_CAPABILITIES_BYTES, Invalid, encode
from ..protocol import EXT_PREFIX, negotiate, supports_orchestration
from .operations import Refused, read_body

#: How long a capability document vouches for itself without its owner being
#: connected. Set against how it is renewed: re-sent at host, join, resume and
#: every reconnect, and a daemon reconnects within seconds of a drop. A
#: participant that has been off the feed for a quarter of an hour is not
#: about to take work, and a scheduler should hear «stale» rather than plan on
#: it. While its feed is open it is never stale — the open feed is the proof.
FRESH_SECONDS = 15 * 60

#: Page sizes. The default answers a whole ordinary session (a handful of
#: participants) in one page; the ceiling matches `skill_sharing.MAX_LISTED`,
#: the most skills one participant may list, so a page never carries more
#: participants than a reader was already prepared to hold skills for.
DEFAULT_PAGE = 50
MAX_PAGE = 200

#: Puts per participant per minute. A connection sends one; a provider switch
#: or a skill install sends another. Each changed put moves the roster revision
#: and makes every reader fetch a page, so a client stuck in a loop is a load
#: on everyone: twelve is a reconnect every five seconds, which nothing does
#: on purpose.
PUTS_PER_MINUTE = 12


def skills_state(row: dict[str, Any] | None, meta: dict[str, Any], *, revoked: bool,
                 connected: bool, now: float) -> str:
    if revoked:
        return "withdrawn"
    doc = row.get("doc") if row else None
    if doc is None:
        # An older client publishes its list over /stats and no capabilities:
        # its list is all there is to go on, and it is current as posted.
        # Freshness is a property of a capability DOCUMENT, so a row without
        # one is never «stale» — the same list today's readers already trust.
        return "shared" if meta.get("skills") else "unknown"
    # PRIVACY BEFORE AGE. Checked the other way round, a private participant
    # that went offline for a quarter of an hour became «stale», which is a
    # visible state — and the leftover list an older /stats post had stored
    # reappeared. What it said last about sharing holds however old it is.
    if "skills" not in doc:
        return "private"
    if not isinstance(doc["skills"], dict) or "count" not in doc["skills"]:
        return "unknown"
    if not connected and now - float(row["updated_at"]) > FRESH_SECONDS:
        return "stale"
    return "shared"


def binding_visible(viewer_id: str, subject_id: str, viewer_meta: dict[str, Any],
                    policy=None) -> bool:
    """Whether `viewer_id` may read `subject_id`'s thread binding: the
    participant itself, or a reader allowed to send it a goal — by session
    mode (S2.2), and never an older client, which cannot send one at all."""
    if viewer_id == subject_id:
        return True
    if not supports_orchestration(viewer_meta):
        return False
    if policy is None:
        return True
    from .permissions import Actor, allowed
    return bool(allowed("goal.change", Actor(viewer_id), policy))


def station_visible(viewer_id: str, subject_id: str, viewer_meta: dict[str, Any], policy: Any) -> bool:
    """Whether `viewer_id` may read which launches `subject_id`'s machine takes: the participant itself, or a
    member whom the session's policy lets ask for one, with a client that can."""
    if viewer_id == subject_id:
        return True
    from .permissions import Actor, allowed
    return supports_orchestration(viewer_meta) and bool(allowed("launch.request", Actor(viewer_id), policy))


def shown(doc: dict[str, Any] | None, *, with_binding: bool, with_station: bool) -> dict[str, Any] | None:
    if doc is None:
        return None
    kept_back = {key for key, told in (("binding", with_binding), ("station", with_station)) if not told}
    return {k: v for k, v in doc.items() if k not in kept_back} if kept_back & doc.keys() else doc


def page_args(request: Request, top: int) -> tuple[int, int] | None:
    """`(since, limit)` from the query, or None when the caller asked for the
    whole roster. A cursor is a number the hub handed out: anything else, or a
    number from the future, is refused rather than clamped — a client that
    built a cursor wrongly should find out, not silently skip changes."""
    raw_since = request.query_params.get("since")
    raw_limit = request.query_params.get("limit")
    if raw_since is None and raw_limit is None:
        return None
    try:
        since = int(raw_since or 0)
        limit = int(raw_limit or DEFAULT_PAGE)
    except ValueError:
        raise Refused(400, "invalid_cursor", "since and limit are whole numbers") from None
    if since < 0 or since > top:
        raise Refused(400, "invalid_cursor", f"since must be between 0 and {top}")
    if not 1 <= limit <= MAX_PAGE:
        raise Refused(400, "invalid_cursor", f"limit is 1 to {MAX_PAGE}")
    return since, limit


def page(store, viewer_id: str, since: int, limit: int, entry) -> dict[str, Any]:
    """One page of roster changes after `since`, each rendered by
    `entry(person, row, viewer_id, viewer_meta, now)`."""
    # THE COUNTER BEFORE THE ROWS. Read after them, it had what was published in between, and the rows had not: the reader took it for its place, and never
    # asked for that change again. One listener went on for good believing that another reviews which had stopped, and the next was drawn by that.
    top = store.roster_rev()
    rows = store.capabilities_since(since, limit + 1)
    more = len(rows) > limit
    rows = rows[:limit]
    now = time.time()
    viewer = store.participant_by_id(viewer_id)
    viewer_meta = viewer.meta if viewer is not None else {}
    out = []
    for row in rows:
        person = store.participant_by_id(row["participant_id"])
        if person is None:
            continue
        out.append(entry(person, row, viewer_id, viewer_meta, now))
    return {"roster_rev": top,
            "participants": out,
            # The cursor for the next page: the last revision on this one.
            "next": rows[-1]["rev"] if more else None,
            # WHEN THIS WAS TRUE, by the hub's clock: a reader takes the offset
            # to its own from it, and every other time on these pages is the
            # hub's.
            "served_at": now,
            "untrusted": True}


def install(app, hub, store, require) -> None:
    from .auth import RateLimiter
    from .remote_launch_grants import owner_of
    from .review import is_present
    puts = RateLimiter(limit=PUTS_PER_MINUTE, window=60)

    def cap_entry(person, row, viewer_id, viewer_meta, now, policy=None):
        state = skills_state(row, person.meta, revoked=person.revoked,
                             connected=hub.is_connected(person.id), now=now)
        policy = policy if policy is not None else store.policy()
        # WHOSE KEY OPENED THE MACHINE THIS MEMBER SAYS IT IS ON, beside the machine it says. The id is the member's own
        # word; the key is the hub's record. Whoever asks for a launch there aims by the two together: by the word alone
        # it went to a third member's machine and accounts, or to the asker's own.
        machine = str(person.meta.get("machine_id") or "")
        with store._lock:
            by = owner_of(store._db, machine) if machine and not person.revoked else ""
        return {"id": person.id, "machine": {"id": machine, "by": by}, "name": person.name, "rev": row["rev"] if row else 0,
                "state": state, "updated_at": row["updated_at"] if row else None,
                # THE HUB'S OWN PRESENCE RULE, the one that chooses reviewers
                # and tie-breakers. `connected` is not it: for half a minute
                # after a drop a daemon that went by that named somebody else
                # and was refused `presence_changed`.
                "present": not person.revoked and is_present(
                    hub.presence(person.id), row["updated_at"] if row else None, now),
                **({"not_heard_since": since} if not person.revoked and (since := hub.not_heard_since(person.id)) is not None else {}),
                "capabilities": None if person.revoked else shown(
                    row.get("doc") if row else None,
                    with_binding=binding_visible(viewer_id, person.id, viewer_meta, policy),
                    with_station=station_visible(viewer_id, person.id, viewer_meta, policy))}

    @app.put(f"{EXT_PREFIX}/capabilities", tags=["collab"])
    async def put_capabilities(request: Request) -> dict[str, Any]:
        user = require(request)
        if not puts.allow(user.id):
            wait = puts.retry_after(user.id) or 60
            raise Refused(429, "rate_limited", f"send again in {wait} s", retry_after=wait)
        raw = await read_body(request, limit=MAX_CAPABILITIES_BYTES)
        try:
            doc = CAPABILITIES(raw, "capabilities")
        except Invalid as exc:
            raise Refused(400, exc.code, exc.detail) from None
        if len(encode(doc)) > MAX_CAPABILITIES_BYTES:
            raise Refused(413, "too_large",
                          f"capabilities are at most {MAX_CAPABILITIES_BYTES} bytes")
        rev, changed = await asyncio.to_thread(store.put_capabilities, user.id, doc)
        # THE SECOND LOCK on the orchestration marker (behind create_session's
        # for the host): only a build that reads operations sends a capability
        # document, and the daemon sends one on every connect. So the document's
        # `orchestration` RAISES the stored marker — to the version negotiated
        # from it, never past what this hub speaks — and never lowers it:
        # lowering is a re-join's, through /join, where a downgrade shows.
        offered = negotiate(doc.get("orchestration"))
        if offered:
            def raise_marker() -> None:
                with store.edit_meta(user.id) as meta:
                    if meta is not None and int(meta.get("orchestration") or 0) < offered:
                        meta["orchestration"] = offered
            await asyncio.to_thread(raise_marker)
        return {"rev": rev, "changed": changed, "roster_rev": store.roster_rev()}

    @app.get(f"{EXT_PREFIX}/capabilities", tags=["collab"])
    async def get_capabilities(request: Request) -> dict[str, Any]:
        user = require(request)
        # No cursor is a read from the beginning, one page of it: the same
        # thing a late arrival asks for, and `next` says when there is more.
        since, limit = page_args(request, store.roster_rev()) or (0, DEFAULT_PAGE)
        return await asyncio.to_thread(page, store, user.id, since, limit, cap_entry)
