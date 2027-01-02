"""Who opened a machine to launches from elsewhere, on whose enrolled key's word (S2.6, R13).

A member's machine starts agents for other members only if its owner said so. The setting is a FILE of that
owner's, and a one-time code at a terminal was what stood before it: a program running as the owner wrote the
file, or detached itself from its agent and typed the code. So the yes is now given with the owner's enrolled
key, in the approval window, and THE HUB KEEPS THAT IT WAS GIVEN – somewhere that no program on the machine can
write to. The station believes its own file only as far as this record goes (`client/remote_launch.py`).

NEITHER IS ENOUGH ALONE, and that is the point: a file with no record here is off, so a program that writes one
opens nothing; and a record here with no file there is off, so a host that would open a member's machine cannot.

WHOSE A MACHINE IS (review R14-2). A machine's id is what a member says of itself, and every member can read it
on the roster: somebody else named it as its own, opened it with a key of its own, and took the launches meant for
it, or closed it to everybody by being the second. So an id belongs to THE FIRST ENROLLED KEY THAT CLAIMED IT, also
while its owner has it off, until that participant is removed. A second claimant is refused, and the session is told.
A key says nothing of a machine it is not on; what this stops is taking one that is somebody's. The first claim is
told to the session as well, with who else reports that machine, because the first to claim could be the wrong one.

ONE GRANT A PARTICIPANT, for one machine and one mode; a new one replaces it, and ending it needs no gesture.
In mode `ask`, each request is a yes of its own, bound to its id and to the digest of what the machine will start.
"""
from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
from typing import Any

from fastapi import Request

SCHEMA = """
CREATE TABLE IF NOT EXISTS remote_launch_grants (
    participant_id TEXT PRIMARY KEY,
    machine_id     TEXT NOT NULL,
    mode           TEXT NOT NULL,
    request_id     TEXT NOT NULL,
    at             REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS machine_owners (
    machine_id     TEXT PRIMARY KEY,
    participant_id TEXT NOT NULL,
    at             REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS remote_launch_yes (
    op_id          TEXT PRIMARY KEY,
    participant_id TEXT NOT NULL,
    digest         TEXT NOT NULL,
    at             REAL NOT NULL
);
"""

SUBJECT = "remote-launch"
MEANS = {
    "ask": "members on other machines may ask to start your configured agents here; each request waits for your yes",
    "allow": "members on other machines can start your configured agents here, on your accounts and in your folders, "
             "with no question each time",
}
#: A yes to one request outlives no request: they live an hour at most.
YES_LIVES = 3600.0
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def _starts(db: sqlite3.Connection, seq: int) -> tuple[str, str]:
    """What the recorded request starts, in words made HERE, and the digest the station will hold it to.

    THE WINDOW SHOWS WHAT THE DIGEST COVERS. The program that asked for the approval used to say what it was
    for: it could ask a yes to one request and describe another, and the person had read the other words."""
    from .. import orchestration_schema as schema
    event = db.execute("SELECT payload FROM events WHERE seq=?", (seq,)).fetchone()
    op = ((json.loads(event["payload"]).get("body") or {}).get("op") or {}) if event is not None else {}
    body = op.get("body") if isinstance(op.get("body"), dict) else {}
    try:
        # As the machine queues it (`client/remote_launch._asked`): its brief is not for the station.
        op = schema.validate({**op, "body": {k: v for k, v in body.items() if k != "brief"}}, enabled_only=True)
    except schema.Invalid:
        return "", ""
    slot, kind = op["body"].get("slot"), op["body"].get("agent_kind")
    named = f"slot {slot}" + (f" ({kind})" if kind else "") if slot else f"an agent of the kind {kind}"
    return f"{named}, once, by this machine's own setting for it", schema.digest(op)


def _wanted(db: sqlite3.Connection, raw: Any, user: Any, session_id: str) -> dict[str, Any]:
    """What is asked for, as the approval's operation; the same for the same ask, so that the receipt covers it."""
    from ..privacy import machine_label
    from .operations import Refused
    raw = raw if isinstance(raw, dict) else {}
    meta = db.execute("SELECT meta FROM participants WHERE id=? AND revoked=0", (user.id,)).fetchone()
    meta = json.loads(meta["meta"] or "{}") if meta is not None else {}
    machine = str(meta.get("machine_id") or "") if isinstance(meta, dict) else ""
    if not machine or raw.get("machine") != machine:
        raise Refused(409, "another_machine", "a machine is opened from itself; start this participant's listener there first")
    if raw.get("mode") in MEANS:
        _still_free(db, machine, user.id)
        what = {"mode": raw["mode"], "means": MEANS[raw["mode"]], "until": "you run `collab remote-launch off`"}
        authority = f"lets other machines start agents on this one: {raw['mode']}"
    else:
        op_id, digest = raw.get("op_id"), raw.get("digest")
        row = db.execute("SELECT o.executor_id, o.machine_id, o.seq, p.name, e.ts FROM operations o LEFT JOIN participants p ON"
                         " p.id=o.issuer_id LEFT JOIN events e ON e.seq=o.seq WHERE o.op_id=? AND o.kind='launch.request' AND o.expires_at>?",
                         (str(op_id), time.time())).fetchone()
        if row is None or row["executor_id"] != user.id or row["machine_id"] != machine:
            raise Refused(409, "not_waiting", "no request with that id waits for this machine")
        if op_id in _over(db, user.id, time.time()):
            raise Refused(409, "not_waiting", "that request has ended: whoever asked took it back, or it was carried out")
        if not isinstance(digest, str) or not _DIGEST.match(digest):
            raise Refused(400, "bad_digest", "the digest of what this machine would start")
        starts, recorded = _starts(db, row["seq"])
        if recorded != digest:
            raise Refused(409, "another_request", "that is not the digest of the request with that id")
        # WHEN, and not how long ago: the same words have to come out again as the yes is used.
        what = {"op_id": op_id, "digest": digest, "starts": starts, "asked_at": row["ts"],
                "asked_by": f"{row['name'] or 'somebody who has left'} (the hub's word)"}
        authority = "starts one agent on this machine, once"
    return {"subject": SUBJECT, "destination": f"machine {machine_label(machine)}", "authority": authority,
            "payload": {"session": session_id, "machine": machine, **what}}


def owner_of(db: sqlite3.Connection, machine: str) -> str:
    """Whose this machine is: the first participant here whose key claimed it; "" for nobody's."""
    row = db.execute("SELECT m.participant_id FROM machine_owners m JOIN participants p ON p.id=m.participant_id"
                     " AND p.revoked=0 WHERE m.machine_id=?", (machine,)).fetchone() or db.execute(
        # One opened by a build that kept no owners.
        "SELECT g.participant_id FROM remote_launch_grants g JOIN participants p ON p.id=g.participant_id AND p.revoked=0"
        " WHERE g.machine_id=? ORDER BY g.at, g.participant_id LIMIT 1", (machine,)).fetchone()
    return row["participant_id"] if row is not None else ""


def _still_free(db: sqlite3.Connection, machine: str, participant_id: str) -> None:
    from .operations import Refused
    owner = owner_of(db, machine)
    if owner and owner != participant_id:
        name = db.execute("SELECT name FROM participants WHERE id=?", (owner,)).fetchone()["name"]
        raise Refused(409, "machine_claimed", f"that machine was opened first with {name}'s enrolled key and is theirs; "
                                              "use that participant, or have the host remove it if it is gone")


def current(db: sqlite3.Connection, participant_id: str, now: float) -> dict[str, Any]:
    row = db.execute("SELECT machine_id, mode FROM remote_launch_grants WHERE participant_id=?", (participant_id,)).fetchone()
    return {"participant": participant_id, "machine": row["machine_id"] if row else "", "mode": row["mode"] if row else "off",
            "approved": {r["op_id"]: r["digest"] for r in db.execute(
                "SELECT op_id, digest FROM remote_launch_yes WHERE participant_id=? AND at>?", (participant_id, now - YES_LIVES))}
            if row and row["mode"] == "ask" else {}, **({"over": over} if row and (over := _over(db, participant_id, now)) else {})}


def _over(db: sqlite3.Connection, participant_id: str, now: float) -> list[str]:
    """The launches this participant was given that have ended before their time – taken back by whoever asked, above all.
    Its station starts none of them, whatever yes comes late (Q13)."""
    from .remote_launch import RANK
    return [r["op_id"] for r in db.execute(
        "SELECT o.op_id FROM operations o JOIN request_states s ON s.op_id=o.op_id WHERE o.kind='launch.request'"
        " AND o.executor_id=? AND o.issuer_id<>o.executor_id AND o.expires_at>? AND s.rank>=? ORDER BY o.expires_at DESC LIMIT 200",
        (participant_id, now, RANK["joined"]))]


def _also_report(db: sqlite3.Connection, machine: str, but: str) -> list[str]:
    """The other members that say they are on this machine, by name."""
    return [r["name"] for r in db.execute(
        "SELECT name FROM participants WHERE revoked=0 AND id<>? AND json_extract(meta,'$.machine_id')=?"
        " ORDER BY joined_at LIMIT 8", (but, machine))]


def _write(db: sqlite3.Connection, participant_id: str, payload: dict[str, Any], request_id: str, now: float) -> None:
    db.execute("DELETE FROM remote_launch_yes WHERE at<=?", (now - YES_LIVES,))
    if "mode" in payload:
        # What was approved ends with the setting it was approved under.
        db.execute("DELETE FROM remote_launch_yes WHERE participant_id=?", (participant_id,))
        _still_free(db, payload["machine"], participant_id)
        db.execute("INSERT OR REPLACE INTO machine_owners SELECT ?,?,? WHERE NOT EXISTS (SELECT 1 FROM machine_owners"
                   " WHERE machine_id=? AND participant_id=?)",
                   (payload["machine"], participant_id, now, payload["machine"], participant_id))
        db.execute("INSERT OR REPLACE INTO remote_launch_grants VALUES (?,?,?,?,?)",
                   (participant_id, payload["machine"], payload["mode"], request_id, now))
    else:
        db.execute("INSERT OR REPLACE INTO remote_launch_yes VALUES (?,?,?,?)",
                   (payload["op_id"], participant_id, payload["digest"], now))


def end(db: sqlite3.Connection, participant_id: str) -> None:
    """What a participant's key opened is open no longer. In the transaction of whoever calls it.

    A YES IS WORTH WHAT ITS KEY IS (review R14-4): it stood after that key was reported missing, and after it was
    replaced – by an owner who had found that a program enrolled it. ANY key of the participant ends it: which one
    gave the yes may have been forgotten by then, and giving it again is one gesture."""
    db.execute("DELETE FROM remote_launch_grants WHERE participant_id=?", (participant_id,))
    db.execute("DELETE FROM remote_launch_yes WHERE participant_id=?", (participant_id,))


def change_hands(db: sqlite3.Connection) -> dict[str, str]:
    """The session has a new host, and no machine is open to it that was opened to the one before: a host routes the
    launches and holds these records, so a yes is also a yes to that host (review R14-8). Who had one, id → name.
    AT THE TAKEOVER, and not at the freeze: a handoff that is given up changes nobody's host. Whose a machine is
    stays."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='remote_launch_grants'").fetchone() is None:
        return {}                                            # a copy of a session from an earlier build
    closed = {one: name for one, name in db.execute(
        "SELECT p.id, p.name FROM remote_launch_grants g JOIN participants p ON p.id=g.participant_id AND p.revoked=0"
        " ORDER BY p.joined_at, p.id")}
    db.execute("DELETE FROM remote_launch_grants")
    db.execute("DELETE FROM remote_launch_yes")
    return closed


def _key_stands(db: sqlite3.Connection, request_id: str) -> None:
    """The key was good when the approval was used; it may have been frozen since, in a transaction before this one."""
    from .operations import Refused
    if db.execute("SELECT 1 FROM approval_requests r JOIN approval_keys k ON k.session_id=r.session_id AND"
                  " k.owner_id=r.target_id AND k.credential_id=r.credential_id AND k.state='active' WHERE r.id=?",
                  (request_id,)).fetchone() is None:
        raise Refused(409, "credential_changed", "the key that approved this is no longer in force")


def install(app: Any, store: Any, session_id: str, require: Any) -> None:
    from ..privacy import machine_label
    from ..protocol import DEFAULT_ROOM, EXT_PREFIX, KIND_SYSTEM, Envelope
    from . import approval_challenge as challenges
    from .approval_store import Rejected
    from .operations import Refused, read_body
    from .policy_routes import _token
    path = f"{EXT_PREFIX}/remote-launch"

    refused: set[tuple[str, str]] = set()

    async def told(text: str, body: dict[str, Any]) -> None:
        await app.state.hub.publish(Envelope(kind=KIND_SYSTEM, sender="collab", room=DEFAULT_ROOM, text=text, body=body))

    def locked(work: Any) -> Any:
        with store._lock:
            try:
                found = work(store._db)
                store._db.commit()
                return found
            finally:
                if store._db.in_transaction:
                    store._db.rollback()

    @app.post(path + "/prepare", tags=["collab"])
    async def prepare(request: Request) -> dict[str, Any]:
        user = require(request)
        raw = await read_body(request, limit=4096)
        try:
            operation = await asyncio.to_thread(locked, lambda db: _wanted(db, raw, user, session_id))
        except Refused as refusal:
            machine = str(raw.get("machine") or "")[:64] if isinstance(raw, dict) else ""
            if refusal.detail["code"] == "machine_claimed" and (user.id, machine) not in refused:
                # ONCE for each claimant and machine, and only for one that has an owner.
                refused.add((user.id, machine))
                await told(f"{user.name} tried to open {machine_label(machine)} with a key of its own and was refused: "
                           "that machine is another member's",
                           {"event": "machine-claim-refused", "participant": user.id, "machine": machine_label(machine)})
            raise
        core, token = app.state.approvals, _token(request)
        if not await asyncio.to_thread(core.keys, token):
            raise Refused(409, "no_approval_surface", "opening this machine needs your enrolled key, and none is enrolled "
                          "for this participant: run `collab consent enrol` yourself, on a machine with Windows Hello or a passkey")
        try:
            made = await asyncio.to_thread(core.create_request, token, target_id=user.id, operation=operation)
        except Rejected as exc:
            raise Refused(exc.status, exc.code) from None
        return {"request_id": made["request_id"], "approval_digest": made["digest"], "expires_at": made["expires_at"]}

    @app.post(path, tags=["collab"])
    async def grant(request: Request) -> dict[str, Any]:
        """What the human approved, and nothing else: the digest is rebuilt from THIS request, so a receipt for
        another machine, mode or launch covers none of it."""
        user = require(request)
        raw = await read_body(request, limit=4096)
        if not isinstance(raw, dict) or not all(isinstance(raw.get(k), str) for k in ("approval_request_id", "receipt")):
            raise Refused(400, "missing_field", "approval_request_id and receipt")
        operation = await asyncio.to_thread(locked, lambda db: _wanted(db, raw, user, session_id))
        review = challenges.review({**operation, "api_version": 1, "session_id": session_id,
                                    "requester_id": user.id, "target_id": user.id})
        try:
            await asyncio.to_thread(app.state.approvals.consume, _token(request), raw["approval_request_id"],
                                    receipt=raw["receipt"], digest=review.digest)
        except Rejected as exc:
            raise Refused(exc.status, exc.code, "the approval does not cover this exact change") from None

        machine = operation["payload"]["machine"]
        first = "mode" in operation["payload"] and not await asyncio.to_thread(locked, lambda db: owner_of(db, machine))

        def write(db: sqlite3.Connection) -> dict[str, Any]:
            _key_stands(db, raw["approval_request_id"])
            _write(db, user.id, operation["payload"], raw["approval_request_id"], time.time())
            return current(db, user.id, time.time())
        made = await asyncio.to_thread(locked, write)
        if first:
            others = await asyncio.to_thread(locked, lambda db: _also_report(db, machine, user.id))
            await told(f"{user.name}'s enrolled key now stands for {machine_label(machine)}: launches for that machine go "
                       f"to {user.name}" + (f". {', '.join(others)} report the same machine" if others else ""),
                       {"event": "machine-claimed", "participant": user.id, "machine": machine_label(machine)})
        return made

    @app.get(path, tags=["collab"])
    async def standing(request: Request) -> dict[str, Any]:
        """One's own, and nobody else's: what the station asks before it starts anything."""
        user = require(request)
        return await asyncio.to_thread(locked, lambda db: current(db, user.id, time.time()))

    @app.delete(path, tags=["collab"])
    async def withdraw(request: Request) -> dict[str, Any]:
        user = require(request)

        def drop(db: sqlite3.Connection) -> dict[str, Any]:
            end(db, user.id)
            return current(db, user.id, time.time())
        return await asyncio.to_thread(locked, drop)


__all__ = ["MEANS", "SCHEMA", "SUBJECT", "change_hands", "current", "end", "install", "owner_of"]
