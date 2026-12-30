"""Handing the session to its standby, while both machines are there (H6.3) – the old host's half.

`client/takeover.py` is the other half; `authority.py` has the four durable
steps. In order:

1. CHECK (`POST /handoff/prepare`): the standby holds a copy, lacks no shared
   file this host still has, and its address leads to it NOW, asked from here.
   Then a strong approval is opened on exactly this handoff. What the host's
   human reads names the members who will need a fresh link, and says what a
   lost disk would mean.
2. FREEZE (`POST /handoff/start`, with the receipt), in ONE transaction: unused
   approvals and open reservations are voided, the session is told, and the
   file takes no write after that. The standby is woken at its address.
3. LAST ROUND: the standby copies the frozen file as it copies any other.
4. RELINQUISH (`GET /handoff/finish`): the standby says, signed, which snapshot
   it holds. If it is the frozen one, the file becomes `relinquished` and keeps
   the grant, in one write, and the grant is the answer. Asked again by the same
   standby, it gives the same one.

ONE MACHINE, NOT ONE KEY. A copy of the standby's directory – a restored home, a
cloned machine – holds its key, its token and the session's copy, and both were
given the grant and became the host under one term, with proofs nobody can tell
apart (review R9-4). So whoever asks says a CLAIM it made up and kept for this,
and the grant is for the first one: another machine with the same key made up
another. A clone taken after that moment holds the claim too, and nothing here
can tell those two apart (docs/state-storage.md).

WHAT A GRANT SHOWS. Anybody may ask a host for the grants that led to it
(`/identity`), so they name the session, the term and the next host's public
key. Whom it was for, which machine and which copy are in the DETAILS, which
only the two machines have; the grant carries their digest.

WHY A GET GIVES THE SESSION AWAY. A frozen host refuses everything that is not
one (`app.AuthorityGate`), and that rule has no exceptions so that nobody has
to look for them. It is safe to repeat, and it takes the standby's token AND a
signature by the key the host's human approved.

GIVING UP. Frozen and not relinquished, no grant exists anywhere, so the host may
simply go on: after `WAIT` seconds in which the last round has not moved – or
`LONGEST` in all – it thaws and says so. AT ONCE where the standby lacks a file
whose bytes are wrong HERE, or cannot be read: no round mends that. A hub that dies here is thawed when it
starts (`host_role.settle`). What was voided stays void.

THE ONE BAD MOMENT, said to the human before the gesture: relinquished, and the
grant not yet received. Nobody can write until this host is back and hands the
same grant over.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from fastapi import Request

from .. import standby_main, succession
from ..protocol import DEFAULT_ROOM, EXT_PREFIX, KIND_SYSTEM, Envelope
from . import authority
from .operations import Refused, read_body
from .permissions import Actor, allowed
from .policy_routes import _token
from .replica import MAX_FILES, ReplicaError, damage, enter, gone_since, left_behind

logger = logging.getLogger("collab.hub")

#: Seconds a frozen host waits for its standby's last round to move. A round of
#: half a gigabyte took 12 s at worst here, most of it the standby reading its
#: copy back, when it asks for nothing.
WAIT = 120.0

#: And in all, however it moves: a session nobody can write to for longer is a
#: handoff that should be tried another day.
LONGEST = 600.0

#: The sentence the approval window, the command and docs/proxy-hosting.md share.
IF_THE_DISK_IS_LOST = ("Relinquished, grant not received: if its disk is lost the session cannot continue. "
                       "Only the standby's copy is left then, and collab has no command that starts a session "
                       "from it.")


def void(db: sqlite3.Connection, now: float) -> None:
    """What must not outlive this host's hold on the session (plan 4.11).

    USED STAYS USED: a consumed approval keeps its row, so nothing runs twice.
    Not used is ended, and whoever wants it asks the new host again:

    * approvals waiting or given, their receipts and their challenges. The
      command line and folder in a remote one's review are cleared with it;
    * the pairing of a request with such an approval, so that the same request
      can be put to its receiver again;
    * a yes to ONE launch from another machine (S2.6). The machine's standing
      permission ends too, but at the takeover (`remote_launch_grants
      .change_hands`): a handoff that is given up has changed nobody's host;
    * invites for one launch's agent (S2.6), as the link is retired;
    * reasoning turns reserved and not settled. COUNTED AS SPENT, at what was
      reserved: the turn may be running now, and its account pays for it.
    """
    have = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "approval_requests" in have:
        db.execute("UPDATE approval_requests SET canonical=X'' WHERE kind='remote-deliver'")
        db.execute("UPDATE approval_requests SET state='declined', receipt_hash=NULL"
                   " WHERE state IN ('pending', 'approved')")
        db.execute("DELETE FROM approval_challenges")
    for table in ("approval_remote_bindings", "approval_skill_bindings"):
        if table in have:
            db.execute(f"DELETE FROM {table} WHERE state='prepared'")
    if "remote_launch_yes" in have:
        db.execute("DELETE FROM remote_launch_yes")
    from .launch_invites import close
    close(db)
    if "turn_reservations" in have:
        db.execute("UPDATE turn_reservations SET state='settled' WHERE state='reserved'")


def install(app: Any, hub: Any, store: Any, session_id: str, require: Any) -> None:
    directory = Path(store.path).parent
    enrolment = app.state.replica_enrolment
    changing = asyncio.Lock()
    app.state.handoff_task = None
    #: Which handoff this is, counted from the hub's start: what waits for one ends with it.
    app.state.handoff_number = 0
    #: The files that the last handoff was given up for, damaged here. For the command of the host's human, which waits.
    app.state.handoff_damaged = {}
    #: How many shared files the person said yes to leaving behind, and for how many more the last handoff was given up.
    app.state.handoff_left, app.state.handoff_gone = 0, 0

    async def told(event: str, text: str, **body: Any) -> None:
        await hub.publish(Envelope(kind=KIND_SYSTEM, sender="collab", room=DEFAULT_ROOM, text=text,
                                   body={"event": event, **body}))

    def checked(raw: Any) -> tuple[Any, dict[str, Any], dict[str, Any]]:
        """(the participant, its enrolment, its route), or why there can be no handoff now."""
        from .policy import narrowest, session_layer
        found, now = enrolment.standby, time.time()
        if type(raw) is not dict or type(raw.get("participant")) is not str:
            raise Refused(400, "missing_field", "participant")
        if found is None or found["participant"] != raw["participant"]:
            raise Refused(409, "not_the_standby", "a session is handed only to its enrolled standby")
        person = store.participant_by_id(found["participant"])
        if person is None or person.revoked:
            raise Refused(409, "not_the_standby", "the standby has left the session")
        if store.authority()["state"] != authority.ACTIVE:
            raise Refused(409, "not_active", "this host is not holding the session now")
        if not narrowest(session_layer(store))["replicate_private_rooms"]:
            raise Refused(409, "private_rooms_not_replicated", "this session's policy keeps private rooms on "
                                                              "this host, so there is no whole copy to hand over")
        held, route = enrolment.held, enrolment.route(now)
        if held is None:
            raise Refused(409, "no_copy", "the standby holds no copy yet")
        if held["missing"]:
            raise Refused(409, "copy_incomplete", f"the standby lacks {held['missing']} shared file{'' if held['missing'] == 1 else 's'} this host has")
        if store.files():
            try:
                enter(directory / "files")              # before anybody is asked, and before the freeze: no round gets a list then
            except ReplicaError as exc:
                raise Refused(409, exc.code, exc.detail) from None
        if route is None:
            raise Refused(409, "no_route", "the standby has published no address, or it has ended")
        return person, found, route

    def fresh_links(standby_id: str) -> list[str]:
        """Members who cannot be counted on to follow. TWO THINGS ARE NEEDED: to
        have shown, since this hub started, that they can check a new host (an
        older collab never asks), and a listener that is here now, for it is the
        listener that keeps the standby's address. Somebody who ran one command
        and is away has the key and not the address."""
        seen, here = app.state.can_check_a_host, hub.connected()
        return sorted(p.name for p in store.participants() if not p.revoked and not p.is_host
                      and p.id != standby_id and (p.id not in seen or p.id not in here))

    def left_now() -> tuple[int, int]:
        """(how many files would stay behind, of how many where the host has none of them), as of the standby's last round."""
        held = enrolment.held or {}
        return int(held.get("lost") or 0), int(held.get("all_of") or 0)

    def operation(person: Any, found: dict[str, Any], route: dict[str, Any], links: list[str], left: tuple[int, int]) -> dict[str, Any]:
        return {"subject": "session.handoff", "destination": f"{person.name} on machine {found['machine']}",
                "authority": "that machine hosts this session from then on, and this one no longer does",
                "payload": {"participant": person.id, "name": person.name, "machine": found["machine"],
                            "standby_signing_key": found["signing"], "address": route["url"],
                            "session": session_id, "members_who_will_need_a_fresh_link": links,
                            "files_that_will_not_be_there": left_behind(*left) or "none",
                            "voided": "approvals not used yet and open reasoning reservations",
                            "if_something_fails": IF_THE_DISK_IS_LOST}}

    async def asked(request: Request) -> tuple[Any, dict[str, Any], Any, dict[str, Any], dict[str, Any]]:
        user = require(request)
        raw = await read_body(request, limit=64 * 1024)
        if not user.is_host or not allowed("session.handoff", Actor(user.id, is_host=True, human=True),
                                           await asyncio.to_thread(store.policy)):
            raise Refused(403, "human_required", "only the host's human hands the session over")
        person, found, route = await asyncio.to_thread(checked, raw)
        why = await asyncio.to_thread(standby_main.ask, route["url"], session_id, found["signing"])
        if why.startswith(standby_main.OTHER_MAJOR):
            # SAID APART: «serve it again» is no way out of this one. A handoff that found it
            # out after the freeze would wait for a last round that never comes.
            raise Refused(409, "other_version", f"nothing was handed over: asked at the standby's address, {why}")
        if why:
            raise Refused(409, "route_not_reached", f"asked from this host just now, the standby's address "
                                                    f"does not lead to it: {why}")
        return user, raw, person, found, route

    @app.post(f"{EXT_PREFIX}/handoff/prepare", tags=["collab"])
    async def prepare(request: Request) -> dict[str, Any]:
        from .approval_store import Rejected
        user, _, person, found, route = await asked(request)
        core, token = app.state.approvals, _token(request)
        if not await asyncio.to_thread(core.keys, token):
            raise Refused(409, "no_approval_surface", "no strong-approval key is enrolled for this "
                          "participant; enrol one with `collab consent enrol` on a machine with Windows "
                          "Hello or a passkey")
        links = await asyncio.to_thread(fresh_links, person.id)
        left = left_now()
        what = operation(person, found, route, links, left)
        try:
            made = await asyncio.to_thread(core.create_request, token, target_id=user.id, operation=what)
        except Rejected as exc:
            raise Refused(exc.status, exc.code) from None
        return {"request_id": made["request_id"], "approval_digest": made["digest"],
                "expires_at": made["expires_at"], "files_left_behind": left[0], "all_of": left[1], **what["payload"]}

    @app.post(f"{EXT_PREFIX}/handoff/start", tags=["collab"])
    async def start(request: Request) -> dict[str, Any]:
        from . import approval_challenge as challenges
        from .approval_store import Rejected
        async with changing:
            user, raw, person, found, route = await asked(request)
            links = raw.get("members_who_will_need_a_fresh_link")
            if (type(raw.get("approval_request_id")) is not str or type(raw.get("receipt")) is not str
                    or type(links) is not list or not all(type(n) is str for n in links)):
                raise Refused(400, "missing_field", "approval_request_id, receipt and "
                                                    "members_who_will_need_a_fresh_link")
            left = raw.get("files_left_behind", 0), raw.get("all_of", 0)
            if not all(type(n) is int and 0 <= n <= MAX_FILES for n in left):
                raise Refused(400, "missing_field", "files_left_behind and all_of")
            if left_now()[0] > left[0]:
                raise Refused(409, "files_changed", "more shared files would stay behind than were approved")
            # ANOTHER ONE SINCE, and the human did not read it: ask again. One
            # fewer is no surprise to anybody.
            more = set(await asyncio.to_thread(fresh_links, person.id)) - set(links)
            if more:
                raise Refused(409, "members_changed", "more members would need a fresh link than were approved: "
                              + ", ".join(sorted(more)))
            review = challenges.review({**operation(person, found, route, links, left), "api_version": 1,
                                        "session_id": session_id, "requester_id": user.id, "target_id": user.id})
            try:
                await asyncio.to_thread(app.state.approvals.consume, _token(request), raw["approval_request_id"],
                                        receipt=raw["receipt"], digest=review.digest)
            except Rejected as exc:
                raise Refused(exc.status, exc.code, "the approval does not cover this handoff") from None
            env = Envelope(kind=KIND_SYSTEM, sender="collab", room=DEFAULT_ROOM,
                           text=f"this session is moving to {person.name}'s machine; nothing is accepted until it is "
                                "there, and listeners follow by themselves. Approvals not used yet have to be asked "
                                "for again",
                           body={"event": "handoff-started", "participant": person.id, "by": user.id})
            # NO COPY FROM BEFORE THIS FREEZE COUNTS. A snapshot taken in an earlier
            # handoff, given up since, also says «frozen»: kept here, it was
            # accepted for this one, and what had been written in between – a
            # message the host had acknowledged – would have been left behind.
            # From here to the freeze a new one says «active».
            await asyncio.to_thread(app.state.replica_forget)
            app.state.handoff_damaged = {}
            app.state.handoff_left, app.state.handoff_gone = left[0], 0
            app.state.handoff_number += 1                   # before the freeze: from here on the one before has nothing to wait for
            async with hub._publish_lock:
                # TOLD, VOIDED AND FROZEN IN ONE TRANSACTION: `remember` runs
                # after the event and is the last thing before the commit.
                await asyncio.to_thread(
                    store._append_keyed, env, remember=lambda db, seq: authority.void_and_freeze(
                        db, f"handoff to {person.id}", lambda d: void(d, time.time())) and env)
                await hub._deliver(env)
            app.state.handoff_task = asyncio.create_task(give_up(app.state.handoff_number))
            await asyncio.to_thread(standby_main.ask, route["url"], session_id, found["signing"], wake=True)
        return {"state": "frozen", "address": route["url"]}

    async def give_up(mine: int) -> None:
        """Thaw a handoff that stopped moving. ITS OWN, by its number: «frozen» alone was also the next one, begun in the second between two looks,
        which then ran on the clock of the first and was cut short by as long as that had lasted."""
        began = time.monotonic()
        while True:
            await asyncio.sleep(1.0)
            held = await asyncio.to_thread(store.authority)
            if held["state"] != authority.FROZEN or app.state.handoff_number != mine:
                return
            now, moved = time.monotonic(), max(began, app.state.replica_touched)
            if now - moved < WAIT and now - began < LONGEST:
                continue
            async with changing:            # a handoff begins and ends under it: none can begin between this look and the thaw
                if app.state.handoff_number != mine:
                    return
                try:
                    await asyncio.to_thread(store.move_authority, "thaw")
                except authority.WrongState:
                    return                  # it was finished in this very second
            await told("handoff-abandoned", "the handoff was not finished in time; this host holds the session "
                                            "again. Approvals asked for before it have to be asked for again")
            return

    async def stop_waiting() -> None:
        if app.state.handoff_task is not None:
            app.state.handoff_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await app.state.handoff_task
    app.router.add_event_handler("shutdown", stop_waiting)

    @app.get(f"{EXT_PREFIX}/handoff", tags=["collab"])
    async def status(request: Request) -> dict[str, Any]:
        """Where a handoff stands, to every member: they were told it began."""
        user = require(request)
        held, found = await asyncio.to_thread(store.authority), enrolment.standby
        to = found["participant"] if held["state"] == authority.FROZEN and found else None
        if held["state"] == authority.RELINQUISHED and held["grant"]:
            to = json.loads(held["grant"])["details"]["participant"]
        # WHAT BECAME OF THE LAST ONE, for the command of the host's human, which waits.
        own = {"damaged": app.state.handoff_damaged, "gone_since": app.state.handoff_gone, "files_left_behind": app.state.handoff_left} if user.is_host else {}
        return {"state": held["state"], "term": held["term"], "participant": to, **{key: value for key, value in own.items() if value}}

    @app.get(f"{EXT_PREFIX}/handoff/finish", tags=["collab"])
    async def finish(request: Request) -> dict[str, Any]:
        """The standby holds the frozen snapshot: the session is its own from here."""
        user, asked_for = require(request), request.query_params
        held = await asyncio.to_thread(store.authority)
        if held["state"] == authority.RELINQUISHED and held["grant"]:
            # WHOSE IT IS STANDS IN THE GRANT, in the session's own file. Who is
            # enrolled, or what a policy says, has no more part in it.
            granted = json.loads(held["grant"])
            if granted["details"]["participant"] != user.id:
                raise Refused(403, "not_the_standby", "this session was handed to another member's machine")
            found = {"signing": granted["link"]["grant"]["key"]}
        else:
            found = await asyncio.to_thread(app.state.replica_standby_of, user)
        snapshot_id, missing, lost = (asked_for.get(name) or "" for name in ("snapshot", "missing", "lost"))
        claim = asked_for.get("claim") or ""
        if (len(snapshot_id) > 128 or not all(n.isascii() and n.isdigit() and len(n) <= 9 for n in (missing, lost))
                or not 32 <= len(claim) <= 128):
            raise Refused(400, "bad_request", "snapshot, missing, lost and claim")
        if not succession.signed_by(found["signing"], "holds", {
                "session": session_id, "snapshot": snapshot_id, "missing": int(missing), "lost": int(lost), "claim": claim}, asked_for.get("signature")):
            raise Refused(403, "bad_signature", "this is not signed with the key the host approved")

        not_whole = Refused(409, "not_the_last_round", "that is not a whole copy of the frozen session; "
                                                       "bring it up to date and ask again")

        def give() -> dict[str, Any]:
            held = store.authority()
            if held["state"] == authority.RELINQUISHED:
                given = json.loads(held["grant"]) if held["grant"] else {}
                if held["grant_target"] != found["signing"] or not given or given["details"]["claim"] != claim:
                    # SIGNED, over the claim it answers: it is what makes a standby
                    # stop, and somebody at this address could say it too (R9d-2).
                    refusal = Refused(409, "granted_to_another", "this session was handed to another machine; one "
                                                                 "with the same key and token asked for it first")
                    refusal.detail["signature"] = succession.sign(succession.host_key(directory)[0], "refused", {
                        "session": session_id, "claim": claim})
                    raise refusal
                return given
            if held["state"] != authority.FROZEN:
                raise Refused(409, "not_frozen", "no handoff is under way")
            snapshot = app.state.replica_current()
            if (snapshot is None or snapshot.id != snapshot_id or snapshot.manifest["authority"] != authority.FROZEN
                    or snapshot.manifest["seq"] != store.max_seq()):
                raise not_whole
            if int(missing):
                # IT HAS ALL THAT CAN BE HAD, and this host's own bytes of a file are wrong: no other round mends that. Each try counted as movement, and
                # the session stood frozen for the whole of `LONGEST`, with nobody told which file (2026-12-29; 2.5.1 as well).
                if not (hurt := dict(snapshot.damaged)):
                    raise not_whole
                app.state.handoff_damaged = hurt            # before the state: the command that waits goes by the state, and reads both at once
                try:
                    store.move_authority("thaw")
                except authority.WrongState as exc:
                    app.state.handoff_damaged = {}
                    raise Refused(409, exc.code, "the handoff ended before this arrived") from None
                raise Refused(409, "file_damaged", damage(hurt))
            # NOT MORE THAN THE PERSON SAID YES TO. What was shared since the standby's last round, and went from here since, was in no count: three good files stayed
            # behind an empty folder, every command ended with 0, and this host had it on record as it gave the session away (2026-12-29). Never more than
            # its own list has as gone: the standby's word alone gives no handoff up.
            gone = min(int(lost), sum(f["state"] == "missing" for f in snapshot.manifest["files"]))
            if gone > app.state.handoff_left:
                app.state.handoff_gone = gone - app.state.handoff_left
                try:
                    store.move_authority("thaw")
                except authority.WrongState as exc:
                    app.state.handoff_gone = 0
                    raise Refused(409, exc.code, "the handoff ended before this arrived") from None
                raise Refused(409, "files_gone", gone_since(app.state.handoff_gone))
            private, _ = succession.host_key(directory)
            details = {"salt": succession.encode(os.urandom(16)), "participant": found["participant"],
                       "machine": found["machine"], "snapshot": snapshot_id, "claim": claim,
                       "seq": snapshot.manifest["seq"], "at": int(time.time()),
                       # Kept in no table: it is this hub's own record (`hub.json`).
                       "title": str(hub.title or "")[:200]}
            grant = {"v": 1, "session": session_id, "from": held["term"], "term": held["term"] + 1,
                     "key": found["signing"], "details": succession.digest(details)}
            given = {"link": {"grant": grant, "signature": succession.sign(private, "grant", grant)},
                     "details": details}
            app.state.handoff_left = gone                   # what truly stays; before the state, by which the command goes
            try:
                store.move_authority("relinquish", found["signing"], None, json.dumps(given))
            except authority.WrongState as exc:
                raise Refused(409, exc.code, "the handoff ended before this arrived") from None
            logger.warning("the session was handed to %s under term %s", found["participant"], grant["term"])
            return given
        async with changing:
            try:
                given = await asyncio.to_thread(give)
            except Refused as exc:
                if why := {"file_damaged": "a shared file is damaged on this host or cannot be read there",
                           "files_gone": "shared files are gone from this host that nobody had said yes to leaving behind"}.get(exc.detail["code"]):
                    await told("handoff-abandoned", f"the handoff was given up, since {why}; it holds the session again. "
                                                    "Approvals asked for before it have to be asked for again")
                raise
        # EVERY FEED ENDS, so that each listener looks for the session again
        # and finds it at its new host instead of reading here for ever.
        await _end_feeds(hub)
        return given


async def _end_feeds(hub: Any) -> None:
    async with hub._lock:
        for subscriptions in hub._subs.values():
            for sub in subscriptions:
                if not sub.close_reason:
                    sub.close_reason = "handed-over"
                    while not sub.queue.empty():
                        sub.queue.get_nowait()
                    sub.queue.put_nowait(None)


__all__ = ["IF_THE_DISK_IS_LOST", "install", "void"]
