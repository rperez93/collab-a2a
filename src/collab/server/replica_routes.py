"""Who may hold a copy of this session, and handing it over in blocks (H6.2).

`server/replica.py` makes a copy; this decides for whom, and says so to
everybody. One standby a session.

1. THE STANDBY'S OWNER OPTS IN on their own machine, which makes a key and
   offers its public half (`POST /replica/offer`) with that of the key it
   would sign as the session's host with. Nothing follows from it.
2. THE HOST'S HUMAN APPROVES, by the strong gesture, on exactly this: that
   participant, that machine, that key, the host's own key, and what the copy
   contains (`POST /replica/prepare`, then `/replica/enrol` with the receipt).
   A token is not enough, and no flag stands in for the gesture: whoever holds
   the copy can read every private room in it.
3. THE SESSION IS TOLD, in a system event, BEFORE the first block can leave –
   the enrolment is written after the event – and again when it ends.
   The standby may then publish the ADDRESS it would serve the session at
   (`POST /replica/route`, H6.4). The host asks it from outside and tells
   members of it, with an end date, in the routes of their snapshot. Reaching
   it grants nothing: a member goes there last, and believes only a host that
   proves a later term (`collab.succession`).
4. The standby fetches (`GET /replica/manifest`, `/blocks`, `/file`). Every one
   asks again whether it is still the standby, still a member, and whether the
   session's policy still allows it.

ENDING IT NEEDS NO GESTURE (`POST /replica/remove`): the host, or the standby
itself, only narrows who holds the session. What was already copied cannot be
taken back, and nothing here says it can.

PRIVATE ROOMS. A block holds whole pages of the file, so a copy cannot leave
them out. With `replicate_private_rooms: false` in the session's policy no
block is sent at all: the standby stays enrolled, holds nothing new, and the
status says why it is not ready.

ALL THE FETCHING IS GET, though taking a snapshot is work: a host frozen for a
handoff refuses everything else (`app.AuthorityGate`), and the last round runs
on exactly that. For the same reason the enrolment lives in a file beside the
database, never in it.
"""

from __future__ import annotations

import asyncio
import json
import struct
import threading
import time
from pathlib import Path
from typing import Any, Callable

from fastapi import Request
from fastapi.responses import Response

from ..protocol import DEFAULT_ROOM, EXT_PREFIX, KIND_SYSTEM, Envelope
from ..succession import host_key as signing_key
from ..succession import key_bytes, sign, signed_by, write_private
from .connections import CONNECTION
from .operations import Refused, read_body
from .permissions import Actor, allowed
from .policy_routes import _token
from .replica import (BLOCK, MAX_REQUEST, Host, ReplicaError, Snapshot, fingerprint, new_key)

#: Offers kept waiting for the host, one a participant, and for how long. An
#: offer is a key and a name; the bound is on a list a person reads.
MAX_OFFERS = 8
OFFER_SECONDS = 24 * 3600.0

#: Manifests a standby may ask for in a minute. Each is a snapshot – a second of
#: disk on a session of half a gigabyte – and a round needs one.
SNAPSHOTS_PER_MINUTE = 12

#: Block and file requests a minute. At 4 MiB each this is 40 GB a minute: no
#: limit on an honest round, an end to a loop that asks for nothing new.
FETCHES_PER_MINUTE = 10_000

#: Answers carrying the copy that may be under way to the standby at once. An
#: honest round asks for one at a time; the second is for one whose connection
#: broke and which the hub has not noticed yet. Each holds at most 4 MiB here.
IN_FLIGHT = 2

#: Seconds without the peer taking anything, and for one whole answer. 4 MiB in
#: two minutes is 280 kbit/s: a link slower than that keeps no copy.
STALLED, SENDING = 20.0, 120.0

#: Routes a standby may publish in a minute; each makes the host ask an address.
ROUTES_PER_MINUTE = 6

#: How far ahead a route may be dated: `standby_main.HOLDS`, and clocks that
#: disagree by five minutes.
ROUTE_HOLDS = 24 * 3600.0 + 300

#: What the approver is told the copy contains. Said here once, shown in the
#: approval window and on the page (docs/proxy-hosting.md).
CONTAINS = (
    "every message, private rooms and direct conversations included",
    "requests while they are being refined, with their words",
    "approvals waiting to be decided, with the receiving machine's command line and folder",
    "goals, tasks, decisions and the files the session still keeps",
    "members' tokens and invites as hashes only; not this host's own token or tunnel credentials",
)


class Enrolment:
    """The one standby, the offers, and what the standby last said it holds."""

    def __init__(self, directory: Path) -> None:
        self.path = Path(directory) / "standby.json"
        self._lock = threading.Lock()
        self._doc = self._load()

    def _load(self) -> dict[str, Any]:
        try:
            doc = json.loads(self.path.read_text())
            if isinstance(doc, dict) and isinstance(doc.get("offers"), dict):
                return doc
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            # UNREADABLE IS NOBODY: no block leaves on the word of a file that
            # cannot be read. The host enrols again.
            pass
        return {"host": None, "standby": None, "offers": {}, "held": None, "route": None}

    def _save(self) -> None:
        # SYNCED: it is written in a handoff's last round too. One that came back
        # empty after a power cut says that nobody is the standby, and the host
        # makes itself another sealing key.
        write_private(self.path, self._doc)

    def host_key(self) -> tuple[str, str]:
        with self._lock:
            if not self._doc["host"]:
                private, public = new_key()
                self._doc["host"] = {"private": private, "public": public}
                self._save()
            return self._doc["host"]["private"], self._doc["host"]["public"]

    @property
    def standby(self) -> dict[str, Any] | None:
        return self._doc["standby"]

    @property
    def held(self) -> dict[str, Any] | None:
        return self._doc["held"]

    def route(self, now: float) -> dict[str, Any] | None:
        """Where members may look for the standby, while that holds."""
        found = self._doc.get("route")
        return found if self._doc["standby"] and found and found["until"] > now else None

    def last_route(self) -> str:
        """The address the standby last published, ended or not: where a host that
        was away asks whether the session moved there (`host_role`)."""
        found = self._doc.get("route")
        return str(found.get("url") or "") if isinstance(found, dict) else ""

    def publish(self, participant: str, url: str, until: float) -> bool:
        with self._lock:
            if not self._doc["standby"] or self._doc["standby"]["participant"] != participant:
                return False            # removed while its address was being asked
            self._doc["route"] = {"url": url, "until": until}
            self._save()
            return True

    def offers(self, now: float) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {pid: o for pid, o in self._doc["offers"].items() if o["at"] > now - OFFER_SECONDS}

    def offer(self, participant: str, public: str, signing: str, machine: str, now: float) -> None:
        with self._lock:
            offers = {pid: o for pid, o in self._doc["offers"].items() if o["at"] > now - OFFER_SECONDS}
            if participant not in offers and len(offers) >= MAX_OFFERS:
                raise Refused(429, "offers_full", f"{MAX_OFFERS} machines already wait for the host",
                              retry_after=3600)
            offers[participant] = {"public": public, "signing": signing, "machine": machine, "at": now}
            self._doc["offers"] = offers
            self._save()

    def enrol(self, participant: str, offer: dict[str, Any], now: float) -> None:
        with self._lock:
            self._doc["standby"] = {"participant": participant, "public": offer["public"],
                                    "signing": offer["signing"], "machine": offer["machine"], "at": now}
            self._doc["offers"].pop(participant, None)
            self._doc["held"] = self._doc["route"] = None
            self._save()

    def end(self) -> dict[str, Any] | None:
        with self._lock:
            was, self._doc["standby"], self._doc["held"] = self._doc["standby"], None, None
            self._doc["route"] = None
            self._save()
            return was

    def holds(self, snapshot: str, seq: int, missing: int, lost: int, all_of: int, now: float) -> None:
        """`all_of`: how many files are on record, where the host has not one of them; else 0."""
        with self._lock:
            self._doc["held"] = {"snapshot": snapshot, "seq": seq, "missing": missing, "lost": lost, "all_of": all_of, "at": now}
            self._save()


def _public_key(raw: Any) -> str:
    if key_bytes(raw) is None:
        raise Refused(400, "bad_key", "a standby offers two 32-byte public keys in base64: `public` "
                                      "(X25519) and `signing` (Ed25519)")
    return raw


def _operation(session_id: str, person, offer: dict[str, Any], host_public: str,
               host_signing: str) -> dict[str, Any]:
    """What the host's human reads and approves, and what the receipt covers."""
    return {"subject": "standby.enrol", "destination": f"{person.name} on machine {offer['machine']}",
            "authority": "lets that machine keep a whole, readable copy of this session",
            "payload": {"participant": person.id, "name": person.name, "machine": offer["machine"],
                        "standby_key": offer["public"], "standby_signing_key": offer["signing"],
                        "standby_fingerprint": fingerprint(offer["public"], offer["signing"]),
                        "host_key": host_public, "host_signing_key": host_signing,
                        "host_fingerprint": fingerprint(host_public, host_signing),
                        "the_copy_contains": list(CONTAINS),
                        "session": session_id}}


class Sending:
    """The answers on their way to the standby: how many, and how to end them.

    WHY COUNTED. The hub gave each answer to its connection whole. A standby that
    asked and never read held 4 MiB of the HOST's memory a request, for as long
    as it liked, and the limit on requests a minute allowed ten thousand: 240 of
    them took a hub from 98 to 1,136 MiB, and removing the standby freed none of
    it (review R10H-1). The peer is one machine the host's human approved; the
    memory is everybody's."""

    def __init__(self, drop: Callable[[Any], None]) -> None:
        self.drop, self.now = drop, {}      # one answer's key -> its connection, None until it is being sent

    def begin(self) -> object:
        if len(self.now) >= IN_FLIGHT:
            # REFUSED, not queued: a queue is the same memory with a delay.
            raise Refused(429, "busy", "answers to this standby are still under way", retry_after=2)
        key = object()
        self.now[key] = None
        return key

    def over(self, key: object) -> None:
        self.now.pop(key, None)

    def end_all(self) -> None:
        for client in [c for c in self.now.values() if c is not None]:
            self.drop(client)


class Paced(Response):
    """A body sent piece by piece, each once the peer has taken the one before.

    A peer that takes nothing for `STALLED` seconds, or is not done in `SENDING`,
    loses the connection AND what was waiting in it. Merely closed, a connection
    keeps its unsent bytes for as long as the peer keeps it open."""

    PIECE = 64 * 1024

    def __init__(self, body: bytes, sending: Sending, key: object, media_type: str) -> None:
        super().__init__(body, media_type=media_type, headers={"Cache-Control": "no-store"})
        self.sending, self.key = sending, key

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        client, until = scope.get(CONNECTION), time.monotonic() + SENDING
        self.sending.now[self.key] = client
        try:
            await send({"type": "http.response.start", "status": self.status_code, "headers": self.raw_headers})
            for at in range(0, max(1, len(self.body)), self.PIECE):
                await asyncio.wait_for(send({
                    "type": "http.response.body", "body": self.body[at:at + self.PIECE],
                    "more_body": at + self.PIECE < len(self.body)}),
                    max(0.0, min(STALLED, until - time.monotonic())))
        except asyncio.TimeoutError:
            self.sending.drop(client)
        finally:
            self.sending.over(self.key)


#: How long the answer of a standby's address about its version is believed, and
#: how long it is waited for. Every member may ask for the status.
VERSION_KEPT, VERSION_ASKED = 60.0, 2.0


class StandbysVersion:
    """Whether the standby's machine runs another major than this host.

    ASKED AT ITS ADDRESS, since it says nothing here: a collab of another major asks
    the host for its version first, reads that the two do not fit, and sends nothing
    more. Its copy then stands where it was, and as long as nobody writes the status
    called a machine «ready» that can never fetch the last round of a handoff."""

    def __init__(self) -> None:
        self._lock, self._of, self._until, self._why = threading.Lock(), "", 0.0, ""

    def why_not(self, url: str) -> str:
        from .. import standby_main
        with self._lock:
            if self._of != url or time.monotonic() >= self._until:
                self._why = standby_main.another_major(url, deadline=VERSION_ASKED)
                self._of, self._until = url, time.monotonic() + VERSION_KEPT
            return self._why


def install(app, hub, store, session_id: str, require) -> None:
    from .auth import RateLimiter
    directory = Path(store.path).parent
    enrolment = Enrolment(directory / "replica")
    source = Host(directory / "replica", Path(store.path), directory / "files", session_id)
    app.state.replica_enrolment = enrolment
    snapshots = RateLimiter(limit=SNAPSHOTS_PER_MINUTE, window=60)
    fetches = RateLimiter(limit=FETCHES_PER_MINUTE, window=60)
    routed = RateLimiter(limit=ROUTES_PER_MINUTE, window=60)
    #: The snapshot being handed over. One: a new round's replaces it.
    current: dict[str, Snapshot | None] = {"snapshot": None}
    changing = asyncio.Lock()
    version = StandbysVersion()
    app.state.replica_current = lambda: current["snapshot"]
    # Whoever runs the server can take a connection away (`hub_main`); without it
    # one that stalled is left to its peer, and still counts for nothing here.
    sending = Sending(lambda client: getattr(app.state, "connections", None) and app.state.connections.drop(client))
    app.state.replica_touched = 0.0
    app.state.replica_forget = lambda: forget()
    app.state.replica_standby_of = lambda user: standby_of(user)

    def forget() -> None:
        held, current["snapshot"] = current["snapshot"], None
        if held is not None:
            held.close()
        discard()

    def discard() -> None:
        """The snapshot's file, unless it is the one being handed over."""
        if current["snapshot"] is None or enrolment.standby is None:
            (directory / "replica" / "snapshot.db").unlink(missing_ok=True)

    def private_rooms_travel() -> bool:
        from .policy import narrowest, session_layer
        return narrowest(session_layer(store))["replicate_private_rooms"]

    def standby_of(user) -> dict[str, Any]:
        """The enrolment, if this caller is the standby and may be sent anything."""
        found = enrolment.standby
        if found is None or found["participant"] != user.id:
            # The same words whether there is a standby or not: who holds a copy
            # is said to members by the status, not by a refusal.
            raise Refused(403, "not_the_standby", "only the session's enrolled standby is sent its copy")
        if not private_rooms_travel():
            raise Refused(409, "private_rooms_not_replicated",
                          "this session's policy does not let private rooms leave the host, and a copy "
                          "cannot leave them out; nothing is sent")
        return found

    def limited(limiter, user) -> None:
        if not limiter.allow(user.id):
            wait = limiter.retry_after(user.id) or 60
            raise Refused(429, "rate_limited", f"ask again in {wait} s", retry_after=wait)

    async def told(text: str, body: dict[str, Any]) -> None:
        await hub.publish(Envelope(kind=KIND_SYSTEM, sender="collab", room=DEFAULT_ROOM, text=text, body=body))

    @app.post(f"{EXT_PREFIX}/replica/offer", tags=["collab"])
    async def offer(request: Request) -> dict[str, Any]:
        """This participant's machine would keep a copy, with this key."""
        user = require(request)
        raw = await read_body(request, limit=4096)
        raw = raw if isinstance(raw, dict) else {}
        public, signing = _public_key(raw.get("public")), _public_key(raw.get("signing"))
        if user.is_host:
            raise Refused(409, "host_is_no_standby", "a copy on the host's own machine survives nothing "
                                                     "the session does not")
        person = await asyncio.to_thread(store.participant_by_id, user.id)
        machine = str(person.meta.get("machine_id") or "") if person else ""
        host = next((p for p in await asyncio.to_thread(store.participants) if p.is_host), None)
        if not machine or (host is not None and machine == host.meta.get("machine_id")):
            raise Refused(409, "not_another_machine", "a standby is on a machine that names itself and is "
                                                      "not the host's")
        await asyncio.to_thread(enrolment.offer, user.id, public, signing, machine, time.time())
        return {"state": "offered", "fingerprint": fingerprint(public, signing),
                "next": "the host's human approves it on their own machine"}

    async def _asked(request: Request) -> tuple[Any, dict[str, Any], Any, dict[str, Any], dict[str, Any]]:
        """(caller, body, the participant, its offer, the operation to approve)."""
        user = require(request)
        raw = await read_body(request, limit=8192)
        if not isinstance(raw, dict) or type(raw.get("participant")) is not str:
            raise Refused(400, "missing_field", "participant")
        decided = allowed("standby.enrol", Actor(user.id, is_host=user.is_host, human=True),
                          await asyncio.to_thread(store.policy))
        if not user.is_host or not decided:
            raise Refused(403, "human_required", "only the host's human enrols a standby")
        if enrolment.standby is not None:
            raise Refused(409, "standby_exists", "this session has its standby; remove it first")
        person = await asyncio.to_thread(store.participant_by_id, raw["participant"])
        found = enrolment.offers(time.time()).get(raw["participant"])
        if person is None or person.revoked or found is None:
            raise Refused(404, "no_offer", "that participant has offered no machine, or its offer is over")
        _, public = await asyncio.to_thread(enrolment.host_key)
        _, signing = await asyncio.to_thread(signing_key, directory)
        return user, raw, person, found, _operation(session_id, person, found, public, signing)

    @app.post(f"{EXT_PREFIX}/replica/prepare", tags=["collab"])
    async def prepare(request: Request) -> dict[str, Any]:
        user, _, _, _, operation = await _asked(request)
        core, token = app.state.approvals, _token(request)
        if not await asyncio.to_thread(core.keys, token):
            raise Refused(409, "no_approval_surface", "no strong-approval key is enrolled for this "
                          "participant; enrol one with `collab consent enrol` on a machine with Windows "
                          "Hello or a passkey")
        from .approval_store import Rejected
        try:
            made = await asyncio.to_thread(core.create_request, token, target_id=user.id,
                                           operation=operation)
        except Rejected as exc:
            raise Refused(exc.status, exc.code) from None
        return {"request_id": made["request_id"], "approval_digest": made["digest"],
                "expires_at": made["expires_at"], **operation["payload"]}

    @app.post(f"{EXT_PREFIX}/replica/enrol", tags=["collab"])
    async def enrol(request: Request) -> dict[str, Any]:
        from . import approval_challenge as challenges
        from .approval_store import Rejected
        async with changing:
            user, raw, person, found, operation = await _asked(request)
            if type(raw.get("approval_request_id")) is not str or type(raw.get("receipt")) is not str:
                raise Refused(400, "missing_field", "approval_request_id and receipt")
            # Rebuilt from what is true NOW: another key or machine offered
            # since, and the receipt does not cover it.
            review = challenges.review({**operation, "api_version": 1, "session_id": session_id,
                                        "requester_id": user.id, "target_id": user.id})
            try:
                await asyncio.to_thread(app.state.approvals.consume, _token(request),
                                        raw["approval_request_id"], receipt=raw["receipt"],
                                        digest=review.digest)
            except Rejected as exc:
                raise Refused(exc.status, exc.code, "the approval does not cover this standby") from None
            # TOLD FIRST. If this cannot be stored, nobody is enrolled.
            await told(f"{person.name}'s machine will keep a whole copy of this session, private rooms and "
                       "direct messages included, as its standby; the host approved it",
                       {"event": "standby-enrolled", "participant": person.id, "machine": found["machine"],
                        "by": user.id})
            await asyncio.to_thread(enrolment.enrol, person.id, found, time.time())
        return {"state": "enrolled", "participant": person.id}

    @app.post(f"{EXT_PREFIX}/replica/route", tags=["collab"])
    async def route(request: Request) -> dict[str, Any]:
        """The standby's address, told to members once it has been asked."""
        from .. import routes, standby_main
        from ..peers import is_loopback
        user = require(request)
        raw = await read_body(request, limit=8192)
        found = enrolment.standby
        if found is None or found["participant"] != user.id:
            raise Refused(403, "not_the_standby", "only the session's enrolled standby publishes its address")
        limited(routed, user)
        raw = raw if isinstance(raw, dict) else {}
        address, until, now = routes.url(raw.get("url")), raw.get("until"), time.time()
        # A member's token goes to whatever this leads to, once that has proved
        # itself: over TLS, or not at all. Plain loopback only for a session
        # that is itself on loopback.
        if not address or not (address.startswith("https://") or (
                is_loopback(address) and is_loopback(app.state.public_url()))):
            raise Refused(400, "bad_route", "a standby's address is an https:// one, with no query")
        if type(until) is not int or not now < until <= now + ROUTE_HOLDS:
            raise Refused(400, "bad_route", "a route holds until a time within the next day")
        if not signed_by(found["signing"], "route", {"session": session_id, "url": address, "until": until},
                         raw.get("signature")):
            raise Refused(403, "bad_signature", "the route is not signed with the key the host approved")
        why = await asyncio.to_thread(standby_main.ask, address, session_id, found["signing"])
        if why:
            raise Refused(409, "route_not_reached", f"asked from the host, {why}; members were not told of it")
        if not await asyncio.to_thread(enrolment.publish, user.id, address, until):
            raise Refused(403, "not_the_standby", "this machine is no longer the session's standby")
        return {"state": "published", "until": until}

    @app.post(f"{EXT_PREFIX}/replica/remove", tags=["collab"])
    async def remove(request: Request) -> dict[str, Any]:
        user = require(request)
        async with changing:
            found = enrolment.standby
            if found is None or not (user.is_host or found["participant"] == user.id):
                raise Refused(404, "no_standby", "this session has no standby you may remove")
            # STOPPED FIRST, told after: nothing more leaves while it is said.
            await asyncio.to_thread(enrolment.end)
            sending.end_all()
            await asyncio.to_thread(forget)
            person = await asyncio.to_thread(store.participant_by_id, found["participant"])
            name = person.name if person else found["participant"]
            await told(f"{name}'s machine is no longer this session's standby and is sent nothing more; "
                       "what it already holds is still there",
                       {"event": "standby-removed", "participant": found["participant"], "by": user.id})
        return {"state": "removed", "participant": found["participant"]}

    @app.get(f"{EXT_PREFIX}/replica", tags=["collab"])
    async def status(request: Request) -> dict[str, Any]:
        """Whether this session has a standby, and how far behind: to every
        member, who was told when it was enrolled. Keys and offers only to
        those they are for."""
        user = require(request)

        def answer() -> dict[str, Any]:
            now, found, held = time.time(), enrolment.standby, enrolment.held
            person = store.participant_by_id(found["participant"]) if found else None
            seq, travel = store.max_seq(), private_rooms_travel()
            out: dict[str, Any] = {"served_at": now, "seq": seq, "standby": None}
            if found is not None:
                gone = person is None or person.revoked
                behind = max(0, seq - held["seq"]) if held else None
                route = enrolment.route(now)
                other = version.why_not(route["url"]) if route and held and not gone and travel else ""
                state, why = (
                    ("removed", "it has left the session") if gone else
                    ("other_version", other) if other else
                    ("excluded", "this session's policy does not let private rooms leave the host, so "
                                 "nothing is sent") if not travel else
                    ("empty", "it has not received a copy yet") if held is None else
                    ("incomplete", f"{held['missing']} shared file{' is' if held['missing'] == 1 else 's are'} missing") if held["missing"] else
                    ("behind", f"{behind} event{'' if behind == 1 else 's'} since its copy") if behind else ("ready", ""))
                out["standby"] = {"participant": found["participant"], "enrolled_at": found["at"],
                                  "state": state, "why": why, "behind": behind,
                                  "copied_at": held["at"] if held else None,
                                  "route": route}
                if found["participant"] == user.id:
                    public, signing = enrolment.host_key()[1], signing_key(directory)[1]
                    out["host_key"], out["host_signing_key"] = public, signing
                    out["host_fingerprint"] = fingerprint(public, signing)
                    # THE KEY THAT SEALS, SIGNED BY THE ONE THAT IS THIS HOST. A host
                    # that lost the first made another, and its standby refused it
                    # for good (review R10H-3).
                    out["host_key_signature"] = sign(signing_key(directory)[0], "sealing", {
                        "session": session_id, "key": public})
            if user.is_host:
                out["offers"] = [{"participant": pid, "machine": o["machine"], "at": o["at"],
                                  "fingerprint": fingerprint(o["public"], o["signing"])}
                                 for pid, o in enrolment.offers(now).items()]
            return out
        return await asyncio.to_thread(answer)

    @app.get(f"{EXT_PREFIX}/replica/manifest", tags=["collab"])
    async def manifest(request: Request) -> Response:
        """A new snapshot's list, sealed for the standby."""
        user = require(request)
        found = await asyncio.to_thread(standby_of, user)
        limited(snapshots, user)
        key = sending.begin()
        try:
            made = await listed(user, found)
            # Up to 4 MB for a session of 4 GiB: sent as the blocks are.
            return Paced(json.dumps(made).encode(), sending, key, "application/json")
        except BaseException:
            sending.over(key)
            raise

    async def listed(user, found: dict[str, Any]) -> dict[str, Any]:
        def take() -> Snapshot:
            private, _ = enrolment.host_key()
            return source.take(private, found["public"])
        try:
            made = await asyncio.to_thread(take)
        except ReplicaError as exc:
            raise Refused(429 if exc.code == "busy" else 507 if exc.code == "disk_full" else 409,
                          exc.code, exc.detail, retry_after=5 if exc.code == "busy" else 0) from None
        # ASKED AGAIN after the second it took: it may have been removed, or the
        # policy changed, while the snapshot was being made. Then what was made
        # goes too: a removal had looked for it before it was there, and the
        # whole session stayed on the disk beside itself (review R10H-9).
        try:
            await asyncio.to_thread(standby_of, user)
        except Refused:
            made.close()
            await asyncio.to_thread(discard)
            raise
        if enrolment.standby != found:                  # in the moment since: no `await` from here on
            made.close()
            discard()
            raise Refused(403, "not_the_standby", "only the session's enrolled standby is sent its copy")
        was, current["snapshot"] = current["snapshot"], made
        if was is not None:
            was.close()
        return made.sealed_manifest()

    def serving(request: Request, user) -> Snapshot:
        standby_of(user)
        snapshot = current["snapshot"]
        #: A handoff waits as long as its last round moves (`handoff.py`).
        app.state.replica_touched = time.monotonic()
        if snapshot is None or snapshot.id != request.query_params.get("snapshot"):
            raise Refused(409, "snapshot_moved", "that snapshot is no longer served; ask for a new list")
        return snapshot

    def number(raw: str | None) -> int:
        if raw is None or not raw.isascii() or not raw.isdigit() or len(raw) > 9:
            raise Refused(400, "bad_request", "blocks and parts are numbers")
        return int(raw)

    async def sealed(make) -> Response:
        """Sealed pieces one after another, each behind its length."""
        key = sending.begin()
        try:
            pieces = await asyncio.to_thread(make)
            return Paced(b"".join(struct.pack(">I", len(p)) + p for p in pieces), sending, key,
                         "application/octet-stream")
        except ReplicaError as exc:
            sending.over(key)
            raise Refused({"file_gone": 410, "snapshot_moved": 409}.get(exc.code, 400),
                          exc.code, exc.detail) from None
        except BaseException:
            sending.over(key)
            raise

    @app.get(f"{EXT_PREFIX}/replica/blocks", tags=["collab"])
    async def blocks(request: Request) -> Response:
        user = require(request)
        limited(fetches, user)
        snapshot = await asyncio.to_thread(serving, request, user)
        asked = (request.query_params.get("n") or "").split(",", MAX_REQUEST)
        wanted = [number(n) for n in asked]
        return await sealed(lambda: snapshot.blocks(wanted))

    @app.get(f"{EXT_PREFIX}/replica/file", tags=["collab"])
    async def file_part(request: Request) -> Response:
        user = require(request)
        limited(fetches, user)
        snapshot = await asyncio.to_thread(serving, request, user)
        file_id, part = request.query_params.get("id") or "", number(request.query_params.get("part"))
        return await sealed(lambda: [snapshot.file_part(file_id, part)])

    @app.get(f"{EXT_PREFIX}/replica/held", tags=["collab"])
    async def held(request: Request) -> dict[str, Any]:
        """The standby says what it now holds, for the status, and how many shared
        files it lacks THAT THIS HOST HAS (`standby.State.owed`), and how many that this
        host has not. Its word: nothing is decided by it here, and a handoff proves it again."""
        user = require(request)
        limited(fetches, user)
        snapshot = await asyncio.to_thread(serving, request, user)
        missing, lost = number(request.query_params.get("missing")), number(request.query_params.get("lost") or "0")
        listed = snapshot.manifest["files"]
        all_of = len(listed) if all(f["state"] == "missing" for f in listed) else 0
        await asyncio.to_thread(enrolment.holds, snapshot.id, snapshot.manifest["seq"], missing, lost, all_of,
                                time.time())
        return {"state": "noted"}


__all__ = ["BLOCK", "CONTAINS", "Enrolment", "install"]
