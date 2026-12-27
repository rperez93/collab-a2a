"""Remote launch, the hub's half (S2.6): who carries a request out, and how far it got.

A launch aimed at another machine names the MACHINE and a slot, never a
participant and never a command (the operation carries an agent kind; what
runs is the executing station's own setting). The hub picks the EXECUTOR —
the one participant on that machine whose daemon runs a station its owner has
opened to remote launches — records it on the operation's ledger row and in
its outcome, and from then on admits that executor, beside the issuer, to
report on the request. Nobody else: a participant that merely says it is on
the same machine is not the station (6897be36, review M6).

The hub's choice is ROUTING, not permission. The executing station checks its
own local consent and limits last, and a refusal there comes back as a status:
`needs_local_action` or `unavailable`, with a class.

THE EXECUTOR, decided inside the commit:

* the participant's capability document carries `station.remote_launch`
  equal to `ask` or `allow` — published only when that machine's owner turned
  remote launches on; absent, or anything else, is deny;
* the hub itself has the owner's yes on record, by the enrolled key, for that
  machine and that mode (`remote_launch_grants`). The document is what a
  program on that machine says; the record is not. A daemon can be fooled
  there – by a setting and a profile written for it, and a server that plays
  the hub – and then publishes what nobody approved;
* it is not revoked, its `machine_id` is the target machine, and it is HERE,
  by the rule for everybody (`review.is_present`): its feed is open or dropped
  a moment ago, and only where this hub has seen none of its feeds, it re-sent
  its capabilities within `capabilities.FRESH_SECONDS`. Fresh capabilities
  alone were enough once, so that a machine whose listener was stopped was
  given launches for a quarter of an hour, while the roster showed it offline.
  AND IT WAS HEARD FROM LATELY (`last_heard`): behind a tunnel the feed of one
  that was cut off stays open, and two launches were taken for such a machine
  and lay there until they ended `unavailable`;
* the machine is that participant's: its key was the first to claim that id
  (`remote_launch_grants.owner_of`). A machine id is what a member says of
  itself, so who else names it is neither asked nor in the way. Nobody
  qualifies → `no_executor`.

FORWARD-ONLY STATE per request, written in the status's own transaction::

    requested 0 → reserved 1 → started 2 → uncertain 3 → joined | failed
                                                         | unavailable
                                                         | needs_local_action  4

A report whose rank is not above the current one — an earlier state, the
same state again, or a second terminal after the first — is answered
`replay` with the state that STANDS, writes no event, and changes nothing.
`uncertain` may be followed by a terminal: that is how an uncertain launch is
resolved. The first terminal wins.

NO WORD AT ALL (`expire`). An executor can go in the moment after it was chosen,
and then nobody said anything of the request to whoever had asked, then or ever:
three were asked for in two minutes, each good for thirty seconds, and the asker
heard of none. So the hub says it, once the request has ended: `unavailable`, or
`uncertain` where the executor had asked for a way in for the agent, since then
it had begun. Only of a request given to ANOTHER member. One that a member's own
machine carries out is that member's own daemon to speak of.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Callable

SCHEMA = """
CREATE TABLE IF NOT EXISTS request_states (
    op_id       TEXT PRIMARY KEY,
    state       TEXT NOT NULL,
    rank        INTEGER NOT NULL,
    reporter_id TEXT NOT NULL,
    at          REAL NOT NULL
);
"""

TERMINAL = ("joined", "failed", "unavailable", "needs_local_action")
RANK = {"requested": 0, "reserved": 1, "started": 2, "uncertain": 3,
        **{state: 4 for state in TERMINAL}}

#: The values of `station.remote_launch` that open a machine to remote
#: launches. Anything else — absent included — is deny.
OPEN = ("ask", "allow")


#: Seconds after a request has ended in which its executor's own word is still waited for. That word says
#: more – which class, and why – and a machine that has no station says so as the request ends.
GRACE = 10.0

#: How often requests that ended without a word are looked for: one read by an index, of the ended
#: operations of the last hour. Whoever asked waits this and `GRACE` past the end, no more.
SWEEP_SECONDS = 10.0


def executor(db: sqlite3.Connection, machine: str, now: float,
             presence: Callable[[str], bool | None] | None = None) -> str:
    """The one participant that carries out a launch on `machine`, or a
    `Refused` saying why there is none to choose. `presence`: `Hub.reachable`."""
    from .operations import Refused
    from .review import is_present
    found = []
    for row in db.execute(
            "SELECT p.id, p.meta, c.doc, c.updated_at, g.machine_id AS granted, g.mode FROM participants p"
            " JOIN capabilities c ON c.participant_id = p.id"
            " LEFT JOIN remote_launch_grants g ON g.participant_id = p.id WHERE p.revoked = 0"):
        try:
            meta = json.loads(row["meta"] or "{}")
            doc = json.loads(row["doc"] or "{}")
        except ValueError:
            continue
        if not isinstance(meta, dict) or meta.get("machine_id") != machine:
            continue
        station = doc.get("station") if isinstance(doc, dict) else None
        if not isinstance(station, dict) or station.get("remote_launch") not in OPEN:
            continue
        if (row["granted"], row["mode"]) != (machine, station["remote_launch"]):
            continue
        if is_present(presence(row["id"]) if presence is not None else None, row["updated_at"], now):
            found.append(row["id"])
    # WHOSE KEY CLAIMED IT, and nobody who only says that it is on that machine
    # (review R14-2). The owner's being off or away sends the launch to nobody.
    from .remote_launch_grants import owner_of
    owner = owner_of(db, machine)
    found = [one for one in found if one == owner]
    if not found:
        # ONE SENTENCE for «nobody there runs a station» and «its owner has
        # not opened it»: a document without the field is how both look, and
        # telling them apart would say more than the roster already does.
        raise Refused(409, "no_executor",
                      "no participant on that machine takes remote launches")
    return found[0]


def advance(db: sqlite3.Connection, request_op_id: str, state: str, reporter_id: str,
            now: float) -> dict[str, Any]:
    """Move the request forward to `state`, or answer `replay` with what stands."""
    rank = RANK.get(state, 0)
    row = db.execute("SELECT state, rank FROM request_states WHERE op_id=?",
                     (request_op_id,)).fetchone()
    if row is not None and (rank <= int(row["rank"]) or int(row["rank"]) == RANK["joined"]):
        return {"result": "replay", "state": row["state"]}
    db.execute("INSERT INTO request_states (op_id, state, rank, reporter_id, at) VALUES (?,?,?,?,?)"
               " ON CONFLICT(op_id) DO UPDATE SET state=excluded.state, rank=excluded.rank,"
               " reporter_id=excluded.reporter_id, at=excluded.at",
               (request_op_id, state, rank, reporter_id, now))
    return {"result": "advanced", "state": state}


class Spoken(Exception):
    """Somebody said how it stands between its being found and being ended."""


def _unheard(db: sqlite3.Connection, now: float, op_id: str = "") -> list[sqlite3.Row]:
    """The launches given to another member that ended with no word of them: id, and whether it had asked for a way in."""
    return db.execute(
        "SELECT o.op_id, o.seq, EXISTS (SELECT 1 FROM launch_invites i WHERE i.op_id=o.op_id) AS begun FROM operations o"
        " LEFT JOIN request_states s ON s.op_id=o.op_id WHERE o.expires_at<=? AND o.kind='launch.request' AND s.op_id IS NULL"
        " AND o.executor_id NOT IN ('', o.issuer_id) AND (?='' OR o.op_id=?)", (now - GRACE, op_id, op_id)).fetchall()


async def expire(hub: Any, store: Any, session_id: str, now: float) -> int:
    """Say of every such request how it ended, to whoever may read it. How many."""
    import asyncio

    from ..client.station_forward import NO_WORD, NO_WORD_BEGUN
    from ..orchestration_schema import new_op_id
    from ..protocol import DEFAULT_ROOM, KIND_OP, Envelope

    def found() -> list[tuple[str, bool, str]]:
        with store._lock:
            return [(row["op_id"], bool(row["begun"]), str(asked["room"] or DEFAULT_ROOM) if (asked := store._db.execute(
                "SELECT room FROM events WHERE seq=?", (row["seq"],)).fetchone()) is not None else DEFAULT_ROOM)
                    for row in _unheard(store._db, now)]
    ended = 0
    for of, begun, room in await asyncio.to_thread(found):
        state = "uncertain" if begun else "unavailable"
        # A STATUS LIKE ANY OTHER, so that every reader of one reads this too; with no issuer, which no member's
        # can be: the hub writes that field from the token.
        env = Envelope(kind=KIND_OP, sender="collab", room=room, body={"op": {
            "v": 1, "op_id": new_op_id(), "kind": "launch.status", "session": session_id, "body": {
                "of": of, "state": state, "class": "timeout",
                "detail": NO_WORD_BEGUN if begun else NO_WORD}},
            "issuer": "", "outcome": {"result": "advanced", "state": state}})

        def end(db: sqlite3.Connection, of: str = of, begun: bool = begun, state: str = state) -> None:
            rows = _unheard(db, now, of)
            if not rows or bool(rows[0]["begun"]) != begun:
                raise Spoken(of)
            advance(db, of, state, "collab", now)
        try:
            await hub.publish_checked(env, end)
        except Spoken:
            continue
        ended += 1
    return ended


__all__ = ["GRACE", "OPEN", "RANK", "SCHEMA", "SWEEP_SECONDS", "TERMINAL", "advance", "executor", "expire"]
