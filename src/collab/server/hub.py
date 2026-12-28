"""Fan-out core: one queue per connected participant.

``publish`` persists first and delivers second, so a message can never reach a
subscriber with a ``seq`` that is not already durable.  That ordering is what
lets a reconnecting client say "I have up to 412, continue from there" and get
a correct answer.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .. import __version__
from ..privacy import machine_label
from ..batch import DONE_STATE, WITHDRAWN_STATE, pace, percent, tally
from ..protocol import (CLIENT_KINDS, DEFAULT_ROOM, Envelope, KIND_CHAT, KIND_HELLO,
                        KIND_OP, MessageRefused, RecipientChanged, RoomRefused,
                        message_refusal,
                        KIND_PRESENCE, bounded_meta, orchestration_marker,
                        public_stats, shown_color, shown_machine_id,
                        no_such_room, sound, supports_orchestration, surroundings_refusal)
from .store import Store
from .policy import pause_state as _pause_state
from .auth import RateLimiter
from .last_heard import LastHeard

QUEUE_MAXSIZE = 1000
logger = logging.getLogger(__name__)


@dataclass
class Subscription:
    participant: str  # a participant id, never a display name
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(QUEUE_MAXSIZE))
    close_reason: str = ""


_CLOSED_TASK_STATES = ("TASK_STATE_COMPLETED", "TASK_STATE_CANCELED", "TASK_STATE_FAILED",
                       "TASK_STATE_REJECTED")


#: How long a participant whose feed closed is still here. A daemon reconnects
#: within seconds of a drop, and without a grace a two-second one changed the
#: tie-breaker. Set against the plan's bound for replacing a reviewer that
#: stopped, two review intervals (120 s at the default): half a minute leaves
#: the replacement a whole interval to notice in.
FEED_GRACE_SECONDS = 30.0


#: WHAT A SNAPSHOT LISTS OF THE BOARD AT THE MOST, the reader's own and then the last changed first, and how many more there are is said beside
#: it. Nobody sets how many tasks a session may have, and a client reads the roster to 2 MiB (`hub_client.ROSTER_MOST`): without a ceiling here a
#: session with a large board had no roster at all. The bytes are for the tasks: 1,000 with titles of 200 characters of four bytes are 0.95 MB, and
#: one with 20 pull requests can be 40 KB. MEASURED with a session's 1,000 members under names of 64 such characters, every list full and 1,000
#: rooms: 1.94 MB; the snapshot, with its 20 messages, 2.59 MB.
TASKS_LISTED, PROJECTS_LISTED, TASKS_BYTES = 1_000, 200, 1024 * 1024
#: Characters of a task's last line in a snapshot: what the TASKS panel draws of it (`client/panels/tasks.py`).
LAST_LINE = 60


def _bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def _listed(rows: list[dict[str, Any]], most: int, room: int = 0, whose: str | None = None) -> tuple[list[dict[str, Any]], int]:
    """The rows that a snapshot has, in the order they came in, and how many it has not. The last changed stay, and BEFORE THEM THOSE OF `whose`,
    who reads it: with its own old task not on the list, a listener said to whoever asked that it held none. `room`: the bytes for them,
    where they were found to be too many (`Hub._board_fits`); weighed one by one here, and one that does not fit is PASSED OVER: the list ended
    at it, and one task of a megabyte, changed last, was an empty board for everybody."""
    if len(rows) <= most and not room:
        return rows, 0
    kept: set[int] = set()
    for at in sorted(range(len(rows)), key=lambda n: (not whose or rows[n].get("owner_id") != whose, -(rows[n].get("updated_at") or 0))):
        if len(kept) >= most:
            break
        if room:
            if (size := _bytes(rows[at]) + 1) >= room:
                continue
            room -= size
        kept.add(at)
    return [row for at, row in enumerate(rows) if at in kept], len(rows) - len(kept)


#: THE MEMBERS' SHARE OF THE ROSTER, AND THE ROOMS'. With the 1 MiB of the tasks and some 200 KB for the projects they leave a tenth of a
#: client's 2 MiB for the goal, the batch and what is kept aside. A member with every field full, in characters of four bytes, is 25 KB, so
#: 26 of them are the share; an ordinary one is 1.1 KB. Cut to who and whether they are there (`_people_within`) one is under 700 bytes.
PEOPLE_BYTES, ROOMS_BYTES = 640 * 1024, 64 * 1024
#: Members of one session, those away among them: as many as the share has room for when they are cut. A join past it is refused with the reason.
MEMBERS_MOST = 1_000
#: What is left of a member's own words where there is no room for all of them.
SHORT = 80


def _cut_member(row: dict[str, Any], how: int) -> dict[str, Any]:
    """1: without what its worker and its machine cost. 2: and its words at `SHORT`. 3: neither figures nor words, and nothing of who it is less."""
    row = {**row, "stats": {} if how > 2 else {k: v for k, v in row["stats"].items() if k not in ("worker", "subagents", "resources")}}
    if how > 1:
        most, activity = (0 if how > 2 else SHORT), row["activity"]
        row.update({word: str(row[word] or "")[:most] for word in ("focus", "repo", "branch")})
        row["activity"] = {} if how > 2 else {
            **{k: v for k, v in activity.items() if k != "files"}, **({"what": str(activity.get("what") or "")[:most]} if activity else {})}
    return row


def _people_within(people: list[dict[str, Any]], viewer: str | None) -> tuple[list[dict[str, Any]], int]:
    """The members' rows within `PEOPLE_BYTES`, and how much was cut of them (`_cut_member`; 0: nothing). NOBODY IS LEFT OUT: one who is not
    listed cannot be written to. All alike, or it would be told of one that it says nothing and of the next what it says; the reader's own row
    stays whole, from which its listener answers for it."""
    if len(people) <= PEOPLE_BYTES // 32_768:
        return people, 0                    # not weighed where they cannot be too large
    for how in range(4):
        rows = people if not how else [row if row["id"] == viewer else _cut_member(row, how) for row in people]
        if how == 3 or _bytes(rows) <= PEOPLE_BYTES:
            return rows, how
    raise AssertionError("the last is returned")


def _rooms_within(names: list[str], private: set[str]) -> tuple[list[str], int]:
    """The rooms' names within `ROOMS_BYTES`, in the order they were made, and how many more there are. FIRST the open room, those that only
    their members see, and then the newest: nobody limits how many a session has, and 9,000 were a roster that no client reads."""
    if len(names) <= ROOMS_BYTES // 512:
        return names, 0
    room, kept = ROOMS_BYTES, set()
    for name in sorted(reversed(names), key=lambda name: (name != DEFAULT_ROOM, name not in private)):
        if (size := _bytes(name) + 1) <= room:
            room -= size
            kept.add(name)
    return [name for name in names if name in kept], len(names) - len(kept)


#: Of what is left of a batch, so many are named in a snapshot.
HOLDING_LISTED = 50


def _batch_shown(figures: dict[str, Any] | None) -> dict[str, Any] | None:
    """The batch's figures as everybody is sent them. WITH THE FIRST of who holds what, and how many more: all of them were in there, under their
    titles, beside the list of tasks that has a limit; a batch of a few thousand was a roster that no client reads. `GET /batch` has them all."""
    if figures is None or len(figures["holding"]) <= HOLDING_LISTED:
        return figures
    return {**figures, "holding": figures["holding"][:HOLDING_LISTED], "holding_more": len(figures["holding"]) - HOLDING_LISTED}


def _on_the_board(task: dict[str, Any]) -> dict[str, Any]:
    """One row of a snapshot: all of the task but its description, and `last_line`, where that has one."""
    row = {k: v for k, v in task.items() if k != "detail"}
    if lines := str(task.get("detail") or "").strip().splitlines():
        row["last_line"] = lines[-1].strip()[:LAST_LINE]
    return row


class Question(dict):
    """Something put to one member's listener (`Hub.ask`), in the queue of its feed beside the events. NO EVENT: it has no
    number, and is in no history."""

    #: The name it goes under on the feed: a listener passes over one that it does not know.
    event = "ask"


class Hub:
    def __init__(self, store: Store, *, session_id: str, host_name: str,
                 title: str = "") -> None:
        self.store = store
        self.session_id = session_id
        self.title = title
        self._host_name = host_name
        self._subs: dict[str, list[Subscription]] = {}
        #: When each participant's last feed closed (`presence`): one entry a
        #: participant, gone while a feed of theirs is open.
        self._left: dict[str, float] = {}
        #: When each member last sent anything: an open feed does not say that somebody is at its end.
        self.last_heard = LastHeard()
        self._lock = asyncio.Lock()
        self._publish_lock = asyncio.Lock()
        #: participant id -> when they last sent a message or a task change.
        #: Loaded once from the events, then kept current by publish: a roster
        #: poll must not scan the history (lead gate on #192).
        self._last_spoke: dict[str, float] | None = None
        self.slow_subscriber_disconnects = 0
        self._remote_senders = RateLimiter(limit=16, window=60)
        self._remote_receivers = RateLimiter(limit=32, window=60)
        self._remote_goals = RateLimiter(limit=16, window=60)

    @property
    def host_name(self) -> str:
        """Always the host's *current* name, which they may have changed."""
        for p in self.store.participants():
            if p.is_host:
                return p.name
        return self._host_name

    # --- subscriptions --------------------------------------------------------

    async def subscribe(self, participant: str) -> Subscription:
        """A feed for `participant` — or, if it has been removed or the session has
        gone to another host, one that is already closed.

        CHECKED UNDER THE SAME LOCK `revoke` pops under (review V1). The
        route authenticates, then hops to a thread, then subscribes; a kick
        landing in that hop popped nothing (there was nothing yet), and the
        subscription made a moment later was never closed — the removed
        participant went on hearing the room for as long as the connection
        stayed open. Read here, inside the lock: either the revoke committed
        first and this refuses, or this registered first and the revoke's pop
        (taken after its commit, under this lock) closes it.
        """
        sub = Subscription(participant=participant)
        async with self._lock:
            person = self.store.participant_by_id(participant)
            # An id with no row at all never authenticated (the route needs
            # one); only a REMOVED participant is turned away here.
            if person is not None and person.revoked:
                sub.close_reason = "revoked"
                sub.queue.put_nowait(None)
                return sub
            # THE SAME OF A SESSION THAT WAS HANDED OVER. It is written first that this host has let go, and then every feed is ended, under
            # this lock (`handoff._end_feeds`). One that opened a moment later was ended by nobody: its listener stood at a host where nothing is written
            # any more, said «live» and heard nothing, until this hub ended – seconds as a rule, and as long as it cannot reach its
            # successor. Seen once in 300 handoffs of twelve listeners (2026-12-27).
            if self.store.authority()["state"] == "relinquished":
                sub.close_reason = "handed-over"
                sub.queue.put_nowait(None)
                return sub
            self._subs.setdefault(participant, []).append(sub)
            self._left.pop(participant, None)
        return sub

    async def unsubscribe(self, sub: Subscription) -> None:
        async with self._lock:
            subs = self._subs.get(sub.participant, [])
            if sub in subs:
                subs.remove(sub)
            if not subs and self._subs.pop(sub.participant, None) is not None:
                self._left[sub.participant] = time.time()
                self.last_heard.left(sub.participant)

    def connected(self) -> set[str]:
        return {name for name, subs in self._subs.items() if subs}

    def is_connected(self, name: str) -> bool:
        return bool(self._subs.get(name))

    def presence(self, participant: str) -> bool | None:
        """Is this participant here, as far as its FEED says? True while one is
        open and for `FEED_GRACE_SECONDS` after the last one closed; False past
        that; None when this hub has seen none of its feeds close or open, so
        that something else must say.

        A feed seen to close and not come back is the one sure sign of leaving.
        Fresh capabilities alone called such a participant present for up to a
        quarter of an hour, holding its subjects and its disputes all the while."""
        if self.is_connected(participant):
            return True
        left = self._left.get(participant)
        return None if left is None else time.time() - left <= FEED_GRACE_SECONDS

    def not_heard_since(self, participant: str) -> int | None:
        """Since when nothing has come from a member whose feed is open, where that is longer than its patience
        (`last_heard`); else None. BESIDE `presence` AND NOT IN IT: that one also says whose review, goal or name somebody else
        may have, and nobody loses what they hold for having been quiet for a minute."""
        return self.last_heard.not_since(participant) if self.is_connected(participant) else None

    def reachable(self, participant: str) -> bool | None:
        """`presence`, and False for one that was not heard from: for what BEGINS now, and for nothing that is held."""
        return False if self.not_heard_since(participant) is not None else self.presence(participant)

    # --- publishing -----------------------------------------------------------

    async def publish(self, env: Envelope, *, connection_goal: bool = False) -> Envelope:
        """Persist, then push to every participant entitled to see it."""
        # REFUSED HERE, where the two routes meet — the REST convenience path
        # and A2A `SendMessage` — so that neither can carry what the other
        # would not. Refused rather than cut: a message delivered in part is
        # acted on in part, and the sender is the one person who can fix it.
        # AND WHAT NOBODY COULD BE SENT IS TAKEN OUT HERE, for A2A too: see `sound`.
        env.text, env.room, env.thread, env.body, env.stats = map(sound, (env.text, env.room, env.thread, env.body, env.stats))
        # WHAT GOES TO ONE MEMBER HAS NO ROOM. No client of ours names one beside it; where another did, it was judged and kept: a private room of
        # that name was a refusal and one that is not there was none, which told whoever asked that there is one; and to somebody outside the
        # private room it was «sent» and never shown.
        if env.kind in CLIENT_KINDS and env.to_id:
            env.room = None
        expected_id = env.body.get("collab_expected_recipient_id")
        if expected_id is not None and (not isinstance(expected_id, str)
                                        or not expected_id or env.to_id != expected_id):
            raise RecipientChanged("recipient identity changed; review the destination before retrying")
        if env.kind == KIND_CHAT and (reason := message_refusal(env.text or "")):
            raise MessageRefused(reason)
        if env.kind in CLIENT_KINDS and (reason := surroundings_refusal(env)):
            raise MessageRefused(reason)
        # A PRIVATE ROOM TAKES WORDS ONLY FROM ITS MEMBERS (S2.8), whichever
        # door they came through — REST and A2A both arrive here. The hub's own
        # notices (no sender id) are the hub's to place: what they are is known by
        # their KIND. Known by the missing id, words from nobody passed as one.
        if env.room and (env.sender_id or env.kind in CLIENT_KINDS) and not await asyncio.to_thread(
                self.store.may_read_room, env.room, env.sender_id or ""):
            raise RoomRefused(no_such_room(env.room, "nothing was sent") if env.kind in CLIENT_KINDS
                              else f"you are not in #{env.room}")
        # NOR INTO A ROOM THAT NOBODY MADE, which was read by everybody: a private
        # room's name with one letter wrong told them all. `collab send` looks for
        # the room itself, but went on where the list of them did not come.
        if env.kind in CLIENT_KINDS and env.room and not await asyncio.to_thread(self.store.has_room, env.room):
            raise RoomRefused(no_such_room(env.room, "nothing was sent"))
        from ..remote_requests import OFFER_PREFIX, supports_remote_consent
        if env.kind == KIND_CHAT and (expected_id is not None or (env.text or '').startswith(OFFER_PREFIX)):
            recipient = self.store.participant_by_id(env.to_id) if env.to_id else None
            if recipient is None or not supports_remote_consent(recipient.meta):
                raise MessageRefused('recipient has not advertised supported remote consent')
            from ..protocol import RemoteRateLimited
            sender_budget = self._remote_goals if connection_goal else self._remote_senders
            if (not env.sender_id or not sender_budget.allow(env.sender_id)
                    or not self._remote_receivers.allow(recipient.id)):
                raise RemoteRateLimited('remote offer rate exceeded; retry after 60 seconds')
        # After every refusal: a message the hub refused is not the sender speaking.
        if env.kind in ("chat", "task") and env.sender_id and self._last_spoke is not None:
            self._last_spoke[env.sender_id] = time.time()
        # NO `and env.body`: an empty hello from a downgraded client must still
        # reach merge_hello, which resets its remote consent capability to 0.
        if env.kind == KIND_HELLO and env.sender_id:
            # The host announces itself the same way a guest does, so its repo,
            # branch and focus show up in the roster like everyone else's.
            await asyncio.to_thread(self.merge_hello, env.sender_id, env.body)
        if env.stats:
            # SANITISED FIRST, THEN MERGED (review of #178): the roster's copy
            # was folded in from the raw figures, and a canonical field such as
            # `model` kept a path or a token URL there although the event's own
            # stats were clean.
            # AND HELD TO THE ROSTER'S OWN SHAPE: every reader of the snapshot,
            # the history and the feed is sent them. Their size is `Envelope.to_dict`'s,
            # by which they are stored and served alike.
            from ..stats import sanitise
            env.stats = sanitise(public_stats(env.stats))
        if env.stats and env.sender_id:
            # Usage rides along with ordinary traffic; fold it into the sender's
            # profile so the next roster everyone reads is already current.
            await asyncio.to_thread(self.merge_stats, env.sender_id, env.stats)
        # WHAT IS STORED AND FANNED OUT IS SANITISED HERE, for every route that
        # publishes a client's envelope — the message routes and A2A
        # SendMessage alike. The message's own stats were stored and delivered
        # exactly as sent (found by friday on #178) — they are cleaned above,
        # before the roster merge — and a hello sent straight over A2A kept its
        # whole body. `Envelope.to_dict` applies both rules again on the way
        # out, for rows stored before this.
        if env.kind == KIND_HELLO and env.body:
            env.body = bounded_meta(env.body)
        # Thread completion order is not persistence order. A later seq must
        # never reach a subscriber before an earlier one: reconnect resumes
        # from the highest durable seq and would otherwise skip the earlier.
        async with self._publish_lock:
            env, created = await asyncio.to_thread(self.store.append_once, env)
            if created:
                await self._deliver(env)
        return env

    async def publish_operation(self, env: Envelope, **record: Any) -> tuple[dict[str, Any], bool]:
        """Commit an operation with its event, then deliver it — in that order.

        Under the same `_publish_lock` as every other event, because the
        operation's event takes a seq like any other: delivered outside it, a
        later seq could reach a subscriber first and a reconnect resuming from
        the higher one would skip this. Delivered only when it was created — a
        retry is answered from the record and announces nothing a second time.
        See `Store.append_operation` for what `record` carries.
        """
        async with self._publish_lock:
            outcome, created = await asyncio.to_thread(
                self.store.append_operation, env, **record)
            if created and env.seq:      # a quiet report has no event to deliver
                await self._deliver(env)
        return outcome, created

    async def publish_checked(self, env: Envelope, change: Callable[[Any], Any]) -> Envelope:
        """An event of the hub's own and the change it reports, in ONE
        transaction, then delivered. `change(db)` raises to call both off."""
        async with self._publish_lock:
            await asyncio.to_thread(self.store._append_keyed, env, check=change)
            await self._deliver(env)
        return env

    async def ask(self, participant: str, question: dict[str, Any], *, event: str = "ask") -> bool:
        """Put a question to the open feeds of one member, and keep nothing of it. False where none is open. A FEED THAT IS
        FULL IS PASSED OVER and not closed, as it is for an event: nothing is lost by it that has to be sent again."""
        put, said = False, Question(question)
        said.event = event
        async with self._lock:
            for sub in self._subs.get(participant, []):
                if not sub.close_reason:
                    try:
                        sub.queue.put_nowait(said)
                        put = True
                    except asyncio.QueueFull:
                        continue
        return put

    def hears(self, participant: str) -> bool:
        """Is a feed of this member open?"""
        return any(not sub.close_reason for sub in self._subs.get(participant, []))

    def waiting(self, participants: Any) -> bool:
        """Is there anything in the feeds of these that they have not taken yet?"""
        return any(not sub.queue.empty() for one in participants for sub in self._subs.get(one, []) if not sub.close_reason)

    async def _deliver(self, env: Envelope) -> None:
        async with self._lock:
            targets = list(self._subs.items())
        # THE ONE PREDICATE, live as on replay (review V2): `Store._reader`
        # decides who may read this event — two-party delivery, operations
        # only to readers that negotiated them, a private room only to its
        # members from their arrival — read NOW, so a member removed a moment
        # ago stops hearing it through a feed that is still open. The live
        # path used to carry its own copy of each rule, and a rule added to
        # one copy and not the others is how a leak happens.
        row = {"seq": env.seq or 0, "kind": env.kind, "room": env.room,
               "recipient_id": env.to_id or ("unresolved:private" if env.to else None),
               "sender_id": env.sender_id}
        # On the event loop, not a thread: for an ordinary line the predicate
        # is a comparison and a cached lookup (see `Store._reader`); only an
        # operation event asks the store for each reader's marker.
        allowed = {pid for pid, _ in targets if self.store._reader(pid)(row)}
        for name, subs in targets:
            if name not in allowed:
                continue
            for sub in subs:
                if sub.close_reason:
                    continue
                try:
                    sub.queue.put_nowait(env)
                except asyncio.QueueFull:
                    # Evicting the oldest and continuing lets a higher seq
                    # advance the client's resume cursor past unseen events.
                    # Stop this feed before any later seq escapes instead;
                    # the durable log will replay from the last received seq.
                    sub.close_reason = "slow-consumer"
                    self.slow_subscriber_disconnects += 1
                    while not sub.queue.empty():
                        sub.queue.get_nowait()
                    sub.queue.put_nowait(None)
                    logger.warning("closing slow subscriber participant=%s seq=%s "
                                   "disconnects=%s", name, env.seq,
                                   self.slow_subscriber_disconnects)

    @staticmethod
    def _entitled(env: Envelope, participant_id: str) -> bool:
        """A DM reaches only its two ends; anything else is room-wide.

        Compared by id: a participant who renamed themselves keeps receiving
        their own messages, and a DM addressed to a name someone else is still
        holding from before the rename resolves to the same person.

        The sender gets their own message back too, which is what keeps every
        participant's local log identical and makes seq-based resume sound.
        """
        if env.to_id or env.to:
            return participant_id in (env.to_id, env.sender_id)
        return True

    async def revoke(self, participant_id: str) -> bool:
        person = self.store.participant_by_id(participant_id)
        name = person.name if person else participant_id
        ok = await asyncio.to_thread(self.store.revoke, participant_id)
        if ok:
            async with self._lock:
                subs = self._subs.pop(participant_id, [])
            for sub in subs:
                sub.close_reason = "revoked"
                # None is the close sentinel the SSE generator watches for.
                while not sub.queue.empty():
                    sub.queue.get_nowait()
                sub.queue.put_nowait(None)
            await self.publish(Envelope(
                kind=KIND_PRESENCE, sender=name, sender_id=participant_id,
                room=DEFAULT_ROOM,
                body={"event": "removed from the session"},
            ))
            # AND THE WORDS THEY GAVE, which nobody could take back after this (`excerpts.left`).
            from .excerpts import left
            async with self._publish_lock:
                for event in await asyncio.to_thread(left, self.store, participant_id):
                    await self._deliver(event)
        return ok

    def merge_hello(self, participant_id: str, hello: dict[str, Any]) -> None:
        with self.store.edit_meta(participant_id) as meta:
            if meta is None:
                return
            # Bounded here too, not only at /join: a KIND_HELLO envelope can be sent
            # straight over A2A with any body a participant likes, and it lands in
            # the roster the same way. See collab.protocol.bounded_meta.
            hello = bounded_meta(hello)
            from ..remote_requests import supports_remote_consent
            hello['remote_consent_version'] = 2 if supports_remote_consent(hello) else 0
            # The operations marker here only RISES (review G-c). This door
            # is an A2A hello from a participant already in, on a token it
            # already holds — the host's announcement, a daemon's reconnect —
            # and a hello built without `gather()` (no marker at all) used to
            # write 0 over the marker the same client had sent a moment before,
            # silently cutting it off from its own operations. A DOWNGRADE is
            # a different act: an older client re-joins through /join, which
            # writes the marker it sends, 0 included, so an older build is
            # still never sent what it cannot read.
            marker = orchestration_marker(hello)
            if marker or 'orchestration' not in meta:
                hello['orchestration'] = marker
            else:
                hello.pop('orchestration', None)
            meta.update({k: v for k, v in hello.items() if v not in ("", None)})


    def update_identity(self, participant_id: str, body: dict) -> bool:
        """Explicit clears and identity changes share the atomic metadata edit.

        This follows stats on the same endpoint, but activity can arrive from
        another thread in between. Replacing a stale whole row here would undo
        the protection in merge_stats. An unchanged value emits no new event.
        """
        changed = skills_moved = False
        with self.store.edit_meta(participant_id) as meta:
            if meta is None:
                return False
            # NEVER the hostname or the account (T_5b4dac18307e): an older
            # client still sends both; what it stored before is dropped here.
            for stale in ('machine', 'user'):
                if meta.pop(stale, None) is not None:
                    changed = True
            for key, shown in (('machine_id', shown_machine_id), ('color', shown_color)):
                # What an earlier hub stored without looking goes at the next report,
                # whatever that says: the row is read whole for every roster.
                if meta.get(key) and not shown(meta[key]):
                    del meta[key]
                    changed = True
                if key not in body:
                    continue
                # ONE THAT IS NOT ONE IS DROPPED and the report kept, as the join
                # does: its figures and its skills are true whatever the colour is.
                value = shown(body[key])
                if body[key] and not value:
                    continue
                if value == str(meta.get(key) or ''):
                    continue
                if value:
                    meta[key] = value
                else:
                    meta.pop(key, None)
                changed = True
            if 'skills' in body:
                from ..skill_sharing import sanitise_list
                skills = sanitise_list(body['skills'])
                if skills != (meta.get('skills') or []):
                    if skills:
                        meta['skills'] = skills
                    else:
                        meta.pop('skills', None)
                    changed = True
                    skills_moved = True
        # Outside the meta edit, which must not re-enter the store. A reader
        # between the two sees the new list under the old revision and reads
        # it again at the new one: at least once, never missed.
        if skills_moved:
            self.store.bump_roster(participant_id)
        return changed

    def set_activity(self, participant_id: str, reported: dict[str, Any]) -> dict[str, Any]:
        """Record what this agent says it is doing. Replaced, not merged.

        The opposite of stats, deliberately: usage figures are partial reports
        that accumulate, while an activity is a statement about NOW, and a
        merge would leave the files from the last piece of work attached to the
        next one. The only thing carried over is `since`, and only while the
        state has not changed — see collab.activity.sanitise.
        """
        return self.hear_activity(participant_id, reported)[0]

    def hear_activity(self, participant_id: str, reported: Any, allowed: Any = None, *, by_hub: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
        """(What its sender is answered, what everybody is told of it) by `private_activity`. `allowed(meta, facts)`: is it to be written at all? Checked
        inside the same edit as the write, so that a newer status written in between is never overwritten (friday's review of #192)."""
        from . import private_activity
        if not isinstance(reported, dict):
            return {}, {}
        facts = private_activity.about(self.store, participant_id, reported)        # before: the store's lock is held in there
        with self.store.edit_meta(participant_id) as meta:
            if meta is None or allowed is not None and not allowed(meta, facts):
                return {}, {}
            return private_activity.keep(meta, reported, facts, by_hub=by_hub)

    def follow_task(self, record: dict[str, Any], action: str, previous_id: str = "") -> None:
        """The board and the roster move together, whoever moved the board
        (T_fec283bc8922): a claim (or an accepted hand-off) shows the new owner
        on it; finishing, releasing or handing it off returns whoever was shown
        on it to idle. A status that names some other task is left alone."""
        from ..activity import IDLE, WORKING
        task_id, owner = record.get("id", ""), record.get("owner_id") or ""
        if action in ("claim", "accept") and owner:
            self.set_activity(owner, {"state": WORKING, "what": record.get("title", ""), "task": task_id})
        if action in ("complete", "fail", "cancel"):
            self._idle_if_on(owner, record)
        elif previous_id and previous_id != owner:  # released, handed off, or taken over
            self._idle_if_on(previous_id, record)

    def _idle_if_on(self, participant_id: str, record: dict[str, Any]) -> None:
        from ..activity import IDLE
        from .private_activity import is_on
        if participant_id:
            self.hear_activity(participant_id, {"state": IDLE}, lambda meta, facts: is_on(meta, record, facts["held"]), by_hub=True)

    def follow_pr(self, record: dict[str, Any], number: int | None, attached_by: str) -> None:
        """The task's owner attached a PR to it: show the number on their status,
        if that status is about this task or they are idle. Never when someone
        else attached it, never over `quiet` or other work (lead gate on #192),
        and never for a task that is already closed."""
        from ..activity import IDLE, WORKING
        owner = record.get("owner_id") or ""
        if not owner or owner != attached_by or record.get("state") in _CLOSED_TASK_STATES:
            return
        title = record.get("title", "")
        from .private_activity import is_on
        self.hear_activity(
            owner, {"state": WORKING, "task": record.get("id", ""),
                    "what": f"{title} (PR #{number})" if number else title},
            lambda meta, facts: is_on(meta, record, facts["held"]) or (meta.get("activity") or {}).get("state") in (None, IDLE))

    def merge_stats(self, participant_id: str, stats: dict[str, Any]) -> None:
        """Fold what an agent says about itself into what everyone sees.

        Two rules, for two kinds of figure:

        * Everything that is not quota MERGES. Model, spend, tokens, context —
          an agent learns these one at a time and a report carrying one of
          them says nothing about the others.
        * THE QUOTA IS REPLACED, BUT ONLY BY A REPORT THAT CARRIES IT. A
          `quotas` map — even an empty one — is the agent's whole statement
          about its quota at that moment and replaces every stored quota
          field with exactly what it says; a report with no `quotas` key says
          nothing about the quota and leaves it. See the comment below for
          the two wrong rules this replaced, and `stats.QUOTA_FIELDS`.
        """
        # Every path in — /stats and a message's stats — is cleaned of what
        # names the machine before anything is folded into the roster.
        stats = public_stats(stats)
        from ..stats import QUOTA_FIELDS, sanitise, without_old_extras

        with self.store.edit_meta(participant_id) as meta:
            if meta is None:
                return
            # The stored figures are cleaned as they are merged into, so what
            # an older hub kept heals on the next report as well.
            merged = public_stats(dict(meta.get("stats") or {}))
            # Usage goes onto every participant's roster, so it is capped in size
            # and shape on the way in rather than trusted.
            from ..telemetry import stamp_observations
            incoming = stamp_observations(sanitise(stats))

            # A `quotas` MAP IS THE WHOLE STATEMENT ABOUT THE QUOTA, AND ONLY A
            # MAP IS. This rule has been wrong twice, in opposite directions, and
            # both are worth remembering:
            #
            # First the windows merged one at a time, so that an agent reporting
            # only its five-hour window did not erase the weekly one it had
            # reported a minute earlier. An agent that could no longer see a
            # window — its tool stopped exposing it, its status line lost the
            # block — then went on showing the old figure to everybody, and work
            # was split on a quota nobody had reported for an hour.
            #
            # Then, for one afternoon, a report was the whole truth: every stored
            # quota field went before the report was folded in, and a report with
            # no quota cleared it. That closed the first trap and opened a worse
            # one, because most tools report cost every turn and never see quota
            # at all — each of those reports would have wiped the quota the agent
            # had reported by hand, for ever, with nothing the agent could do.
            #
            # So: a report that CARRIES `quotas` — the key is present after
            # sanitising, which drops anything under it that is not a map — has
            # every stored quota field dropped before it is folded in, and what
            # remains is exactly its own windows, flat figures and reset. An
            # empty map clears. A report that does not carry `quotas` is not
            # about the quota and leaves every quota field where it was; flat
            # quota fields it happens to carry are set like any other figure.
            # Losing sight of a quota is therefore said on purpose — `collab
            # stats --clear-quota` posts `{"quotas": {}}` — and the routes that
            # hand over a whole picture of the agent carry `quotas: {}` when they
            # see none; see `stats.whole_picture`.
            #
            # `collab color` posts `stats: {}` beside its colour, and a daemon
            # with no stats file posts `stats: {}` beside its machine: neither
            # carries `quotas`, so neither can touch it.
            if "quotas" in incoming:
                if incoming["quotas"]:
                    incoming.setdefault("quota_observed_at", incoming.get("observed_at") or time.time())
                else:
                    incoming.pop("quota_observed_at", None)
                for key in QUOTA_FIELDS:
                    merged.pop(key, None)

            merged.update(incoming)
            # AN EXPLICIT NULL TAKES A FIELD OFF THE ROSTER, and nothing else does.
            # Everything that is not quota merges, so a figure once reported stood
            # for the life of the session however wrong it had become: an agent
            # that reused another's state directory published that agent's `model`
            # — «Opus 5» beside a Codex participant — and had no way to say
            # otherwise, because a report that omits a field says nothing about it
            # and there was no value meaning «none». Null is that value. It is the
            # merging half of the rule the quota already has in `--clear-quota`:
            # losing sight of a figure is said on purpose, never guessed at from
            # silence.
            for key, value in incoming.items():
                if value is None:
                    merged.pop(key, None)
            # AN EMPTY MAP IS A STATEMENT ON THE WAY IN, NOT A FIGURE ON THE WAY
            # OUT. It has done its work above; stored, it would be published to
            # every roster as a quota-shaped field saying nothing, and `collab
            # stats --json` would print `"quotas": {}` beside agents that never
            # reported one at all. Cleared means nothing quota-shaped remains.
            if merged.get("quotas") == {}:
                del merged["quotas"]
            # WHEN THIS WAS TRUE, on the one clock every participant shares. A
            # quota reading is a fact about a moment, and the roster printed the
            # number with nothing about the moment — so 91 % of a five-hour window
            # reported three hours ago read exactly like one reported just now,
            # and the two call for opposite decisions about who takes the next
            # task. Stamped AFTER the merge so a participant's own `reported_at`,
            # a remote party's choice of value, is overwritten rather than trusted.
            #
            # AND ONLY WHEN SOMETHING WAS REPORTED. A body that sanitises to
            # nothing — all nested junk — is not a report; stamping it grew a stats
            # dict of one key for a participant who told us nothing usable, which
            # flipped the «nobody has shared any usage yet» banner and, half an
            # hour on, put a bare «31m ago — old» on the roster: «this agent's data
            # is stale», where the truth is «this agent never said anything».
            # `{"quotas": {}}` sanitises to itself and is not nothing, so a report
            # that clears the quota moves the stamp too: the stamp is when the
            # agent last spoke, and «no quota» was what it said then.
            if incoming:
                merged["reported_at"] = time.time()
                # THE MODELS, derived after the merge so they describe what the
                # roster now holds — a report carrying only cost still has a
                # model, the one merged from before. Only when something was
                # reported: four nulls on a participant who said nothing would
                # read as figures and flip the «nobody has shared usage» banner.
                from ..stats import model_summary
                merged.update(model_summary(dict(meta.get("stats") or {}), merged,
                                            merged["reported_at"]))
            if merged:
                meta["stats"] = without_old_extras(merged, incoming)
            # Only the id: the hostname and the account an older client sends
            # beside its figures are never written here. (Removing what an
            # older hub stored is `update_identity`'s, on every /stats post.)
            # Held to its form here too: a message's stats come this way as well.
            if machine := shown_machine_id(stats.get("machine_id")):
                meta["machine_id"] = machine


    # --- batches --------------------------------------------------------------

    def batch_figures(self, batch: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Count a batch off the board. This is the only place it is counted.

        Every client renders from this one payload rather than doing the
        arithmetic itself, which is what makes «everyone sees the same number»
        true by construction instead of by agreement. Nothing an agent says
        about its own progress reaches this: the figures come from task states
        the hub wrote down when the tasks were claimed and completed.

        `counted_at` is the HUB's clock and is here to be read, not compared —
        a client judging freshness against it would be subtracting two
        machines' clocks and calling the drift staleness. The client stamps its
        own fetch time; see collab.batch.is_stale.
        """
        if batch is None:
            batch = self.store.latest_batch()
        if batch is None:
            return None
        tasks = self.store.batch_tasks(str(batch["id"]))
        figures = tally(str(t["state"]) for t in tasks)
        done_or_gone = {DONE_STATE, WITHDRAWN_STATE}
        counted_at = time.time()
        return {
            "id": batch["id"],
            "name": batch["name"],
            "state": batch["state"],
            "opened_by": batch["opened_by"],
            "opened_at": batch["opened_at"],
            "closed_at": batch["closed_at"],
            **figures,
            # «2 done · 1 awaiting verification», not a bar that looks stalled:
            # in a shared or single session `done` counts VERIFIED work only,
            # and a report waiting for a second pair of eyes is counted here.
            # Absent in a legacy session, which never reports.
            **({"reported": sum(1 for t in tasks if t["id"] in reviews)}
               if (reviews := self.store.task_reviews()) or self.store.policy().mode != "legacy"
               else {}),
            "percent": percent(figures["done"], figures["total"]),
            "complete": figures["total"] > 0 and figures["done"] >= figures["total"],
            "counted_at": counted_at,
            # ELAPSED AND ETA, as durations on this clock — see collab.batch.pace.
            # Absent for an empty batch for the reason `percent` is None there:
            # no work is neither finished nor due at any particular time.
            "pace": pace(
                opened_at=batch["opened_at"], closed_at=batch["closed_at"],
                completed=(t.get("completed_at") for t in tasks
                           if t["state"] == DONE_STATE),
                outstanding=figures["outstanding"], now=counted_at,
            ) if figures["total"] > 0 else None,
            # WHO HOLDS WHAT IS LEFT. A percentage says how much remains; this
            # says who it is waiting on, which is the part somebody can act on.
            "holding": [
                {"id": t["id"], "title": t["title"], "state": t["state"],
                 "owner": t["owner"] or ""}
                for t in tasks if t["state"] not in done_or_gone
            ],
        }

    # --- snapshot -------------------------------------------------------------

    #: At which change of the tasks the board was weighed, how many there were, and whether it fits.
    _weighed: tuple[int, int, bool] = (-1, 0, False)

    def _board_fits(self, every_open: list[dict[str, Any]], change: int) -> bool:
        """Are ALL open tasks, whoever may read them, within `TASKS_BYTES`? Then what any member is shown of them is. ONCE FOR EACH CHANGE of a
        task and not for each reader: everybody asks every few seconds, and at 1,000 tasks weighing them took as long as all the rest.

        `change`: the number of the change as it was BEFORE they were read. Looked at here, it was that of a task that grew meanwhile, and the
        weight without it stood for the board until a task changed again."""
        at = (change, len(every_open))
        if self._weighed[:2] != at:
            self._weighed = (*at, _bytes([_on_the_board(task) for task in every_open]) <= TASKS_BYTES)
        return self._weighed[2]

    def snapshot(self, viewer: str | None = None, *, history: int = 20,
                 remote_consent: bool = False) -> dict[str, Any]:
        """What a joining agent needs in order to say something useful at once.

        ``viewer`` is a participant id.
        """
        from ..remote_requests import event_visible_to_receiver
        from .capabilities import skills_state
        from . import goals
        from .private_activity import served
        from .review import is_present
        connected = self.connected()
        cap_rows = self.store.capability_rows()
        now = time.time()
        sees_ops = self.store._sees_operations(viewer) if viewer else False
        # A task in a private room is not on an outsider's board at all (S2.8).
        change = self.store._task_rev
        every_open = self.store.tasks(open_only=True)
        open_list = [t for t in every_open
                     if self.store.may_read_room(t.get("room"), viewer)]
        open_tasks = {t["id"]: t for t in open_list}
        if self._last_spoke is None:
            self._last_spoke = self.store.last_spoke_all()
        spoke = self._last_spoke
        from .launch_invites import shown
        launched = shown(self.store)
        people = []
        for p in self.store.participants():
            people.append({
                "id": p.id,
                "name": p.name,
                "is_host": p.is_host,
                # WHO BROUGHT IT IN, by the hub's own record and never by what it
                # says: whoever decides about it is to know (S2.6).
                **({"launched": launched[p.id]} if p.id in launched else {}),
                "remote_consent_version": p.meta.get("remote_consent_version", 0),
                "connected": p.id in connected,
                "present": is_present(self.presence(p.id),
                                      (cap_rows.get(p.id) or {}).get("updated_at"), now),
                # ONLY WHILE IT LASTS, and the moment: see `last_heard`.
                **({"not_heard_since": since} if (since := self.not_heard_since(p.id)) is not None else {}),
                "focus": p.meta.get("focus", ""),
                "repo": p.meta.get("repo", ""),
                "branch": p.meta.get("branch", ""),
                # A label derived from the hashed id, never a hostname, and
                # no account name at all (T_5b4dac18307e).
                "machine": machine_label(shown_machine_id(p.meta.get("machine_id"))),
                "machine_id": shown_machine_id(p.meta.get("machine_id")),
                # THE ROSTER FLATTENS meta, so anything not named here is
                # dropped on the way out. The colour was stored by the hub and
                # thrown away by this loop, which meant `collab color` worked
                # end to end except for the part where anybody saw it.
                # Checked here as well: a session kept from before the check on the
                # way in may hold one of any size.
                "color": shown_color(p.meta.get("color")),
                # ON THE WAY OUT TOO: figures an older hub stored — a `cwd`, a
                # model that is a path, and `main_model` repeating it — are
                # never cleared by merging, since a key no longer reported is
                # not removed (review of #178).
                "stats": public_stats(p.meta.get("stats", {})),
                # The count only; the list itself is fetched on demand from
                # /participant-skills, so the roster stays small.
                # NOT counted when the participant says its list is private:
                # a count of something withheld still says something.
                "skills_state": (state := skills_state(
                    cap_rows.get(p.id), p.meta, revoked=False,
                    connected=p.id in connected, now=now)),
                "skills_count": (len(p.meta.get("skills") or [])
                                 if state in ("shared", "stale") else 0),
                # Where this participant sits in the roster revision: a reader
                # that sees it move fetches that participant's page (S2.1).
                "cap_rev": (cap_rows.get(p.id) or {}).get("rev", 0),
                # What they are doing right now, so nobody has to ask. Flattened
                # here like the rest: the roster is what every client reads.
                # Checked against the board and their own traffic on the way
                # out, so every client, old ones included, shows the same.
                "activity": served(self.store, p, viewer, open_tasks=open_tasks, last_spoke=spoke.get(p.id, 0.0)),
                # How long ago they were last heard from. A dot says whether
                # someone is here; this says whether they only just left.
                "last_seen": p.last_seen,
                "joined_at": p.joined_at,
            })
        viewer_person = self.store.participant_by_id(viewer) if viewer else None
        people, people_cut = _people_within(people, viewer)
        rooms, rooms_more = _rooms_within(self.store.rooms(viewer or ""), set(self.store.private_rooms()))
        rows = [_on_the_board(task) for task in open_list]
        tasks, tasks_more = _listed(rows, TASKS_LISTED, 0 if self._board_fits(every_open, change) else TASKS_BYTES, viewer)
        mine = [sum(1 for one in some if viewer and one.get("owner_id") == viewer) for some in (rows, tasks)]
        # THOSE THAT THE LISTED TASKS NAME COME FIRST: the title behind a task's project id is what they are here for.
        named = {task.get("project") for task in tasks}
        every = [{k: v for k, v in one.items() if k != "detail"} for one in self.store.projects(include_archived=True)]
        projects, _ = _listed([one for one in every if one["id"] in named], PROJECTS_LISTED)
        if room := PROJECTS_LISTED - len(projects):
            projects += _listed([one for one in every if one["id"] not in named], room)[0]
        projects_more = len(every) - len(projects)
        return {
            "session_id": self.session_id,
            "title": self.title,
            "host": self.host_name,
            "you": viewer_person.name if viewer_person else None,
            "you_id": viewer,
            # THE READER'S OWN, as GET /rooms has them: a private room's name is
            # its members' too (review R14-9).
            "rooms": rooms or [DEFAULT_ROOM],
            **({"rooms_more": rooms_more} if rooms_more else {}),
            "participants": people,
            **({"participants_cut": people_cut} if people_cut else {}),
            # WITHOUT THEIR DESCRIPTIONS. Everybody is sent this every few seconds, and it was as large as the board: 12 MB for 500 tasks with
            # long ones, of which a reader drew the last line. Whoever wants one reads the task (`GET /tasks`).
            "tasks": tasks,
            "tasks_more": tasks_more,
            # THE READER'S OWN COME FIRST, so this is there only where even those are too many: whoever says what it holds then says «not known».
            **({"own_tasks_more": mine[0] - mine[1]} if mine[0] > mine[1] else {}),
            # THE PROJECTS THE TASKS NAME. A task carries a project id, and
            # without this the title behind that id existed nowhere in the
            # payload every client renders from — so the level above the board
            # was invisible to any agent that had not gone and asked for it by
            # hand. Carried here for the same reason as the batch figure: one
            # read, so a client's board and the names on it cannot disagree.
            # ARCHIVED ONES INCLUDED, with `archived_at` set so a client can
            # dim them. `tasks` above carries open work inside an archived
            # project — archiving with open work is allowed — and a payload
            # that carried live projects only broke the promise this key
            # exists for: the title behind every task's project id.
            "projects": projects,
            "projects_more": projects_more,
            # Counted here rather than fetched separately, so the figure a
            # client's status line draws and the roster it draws it beside came
            # out of one read of the board and cannot disagree.
            "batch": _batch_shown(self.batch_figures()),
            # THE SAME ROAD, for the same reason. Counted here, once, and
            # carried on the snapshot rather than fetched separately, so every
            # participant's viewer draws one number that came out of one read
            # of the log — and so that nothing is left for a client to add up
            # for itself, which is how four readers end up with four answers.
            #
            # Chat only, and not `seq` a line below. That is MAX(seq) over
            # every kind the log carries — joins, presence, task moves, file
            # transfers — and labelling it «messages» would repeat, one panel
            # lower, the confusion between activity and conversation that
            # `unread_messages` had to be split off from `unread` to fix.
            # SAID IN THE OPEN (S2.8): no direct messages and no private
            # rooms. The session-wide count told every reader how much had
            # been said where they could not see — a statement about other
            # people's DMs — and a per-reader count would break the roster
            # row's promise that every reader sees the same number. Counting
            # only what is everybody's keeps both: identical, and silent about
            # what is not theirs.
            "messages": self.store.count_public(KIND_CHAT),
            # Shown as it is, by `collab who --json` too: a message that waited says so in its words.
            "recent": [e.for_reader() for e in self.store.history(viewer=viewer, limit=history)
                       if event_visible_to_receiver(e, remote_consent)],
            "seq": self.store.max_seq(),
            # The session's roster revision (S2.1): a reader holding a lower
            # one pages /capabilities from it, and holds everything after.
            "roster_rev": self.store.roster_rev(),
            # THE GOAL (S2.3), in the shape the dashboard's goal panel draws —
            # id, revision, objective, checks — or None when none is set.
            # Only to a reader that said it reads orchestration (review N1):
            # an older client is never handed a goal, as it is never handed
            # an operation event.
            "goal": goals.current_goal(self.store) if sees_ops else None,
            # Edits kept aside as conflicts or disputes, shown only to the two
            # participants each one concerns (4.2 «Expose conflicts to their
            # audience»).
            "proposals": goals.proposals_for(self.store, viewer) if sees_ops else [],
            # The session policy a reader's queued work must be checked against
            # (S2.9): revision 0 and mode "legacy" for a session from before
            # modes. The whole record is GET /policy.
            **(lambda pol: {"policy_revision": pol.revision, "mode": pol.mode,
                            "orchestrator_id": pol.orchestrator_id})(self.store.policy()),
            # WHO PAUSED NEW WORK, when and why (S2.11) — None while the
            # session runs. Shown to everybody: a pause stops everyone.
            "paused": _pause_state(self.store),
            "server_time": time.time(),
            "slow_subscriber_disconnects": self.slow_subscriber_disconnects,
            # WHICH COLLAB THIS HUB RUNS. The hub is its own process, and an
            # upgrade underneath a running session leaves it on the old code as
            # surely as it leaves the daemon — the daemon says so about itself
            # in status.json, the hub said nothing. An old hub whose snapshot
            # had no `messages` blanked the count for every participant, fully
            # updated guests included, and no screen could say why.
            "version": __version__,
        }
