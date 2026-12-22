"""An agent may enter the session from another member's machine, by one launch and no other way (S2.6).

A station brings an agent in with its host's own invite, and a guest's machine has none: a launch there ended
`unavailable`, its owner's own `collab bring` included. So the hub gives the EXECUTOR of a recorded launch an
invite for it – one use, two minutes – unless the session's policy says no (`agents_from_other_machines: false`).
ABSENT IS YES: any member may bring agents in from its own machine, and what holds it is not a permission but what
follows here – announced before it enters, marked, counted to whoever asked, never independent of whoever brought it in, and
removable with it. The host's human closes it, and opens it again, with the enrolled key.

WHAT IT IS BOUND TO is on its row: the launch, the executor, the machine, the agent's kind and one name. A joiner
SAYS its name, kind and machine, so those stop a mix-up and not a liar. What stops a liar is that the code went
to the executor alone, that the launch must still be open when it is used, and that it is used once.

EVERY CONDITION IS ASKED TWICE, when the invite is given and again inside the transaction that adds the member
(`_stands`): a launch cancelled, a switch turned off, an executor removed or a `remote-launch` closed in between
leaves an invite that admits nobody. Rotating the session's link retires these too.

THE ROOM IS TOLD FIRST (`announcement`), and if that cannot be recorded nobody enters.

WHO BROUGHT WHOM (`launched`) is written by the hub in that same transaction and can be said by no joiner. It is on
the roster, `kick` reads it, and `parties` does: a member and whoever carried it in are ONE PARTY where somebody
independent is asked for. A machine that is not honest could otherwise hold a goal, review it and verify it.

What this gives a dishonest member is in docs/security.md: agents that outlive its own removal.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from typing import Any, Callable

from fastapi import Request

#: Long enough for the station to start `collab join` (its `JOIN_SECONDS` is 60) after one failed try.
LIVES = 120.0

#: Times one launch may ask: a lost answer, and a join that failed.
ASKS = 3

#: Requests a minute from one participant, granted or not, before anything is read.
ASKS_PER_MINUTE = 6

SCHEMA = """
CREATE TABLE IF NOT EXISTS launch_invites (
    op_id       TEXT PRIMARY KEY,
    code_hash   TEXT NOT NULL UNIQUE,
    executor_id TEXT NOT NULL,
    machine_id  TEXT NOT NULL,
    agent_kind  TEXT NOT NULL,
    name        TEXT NOT NULL,
    expires_at  REAL NOT NULL,
    asks        INTEGER NOT NULL,
    used        INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS launched (
    participant_id TEXT PRIMARY KEY,
    op_id          TEXT NOT NULL,
    asked_by       TEXT NOT NULL,
    executor_id    TEXT NOT NULL,
    machine_id     TEXT NOT NULL,
    at             REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS launched_by_host (
    participant_id TEXT PRIMARY KEY,
    op_id          TEXT NOT NULL,
    asked_by       TEXT NOT NULL,
    executor_id    TEXT NOT NULL,
    at             REAL NOT NULL
);
"""


def _refused(status: int, code: str, detail: str) -> Exception:
    from .operations import Refused
    return Refused(status, code, detail)


def _allowed_by(store) -> tuple[Any, Callable[[str], bool], int | None]:
    """(the policy, may this participant ask for launches, how many an hour), or a refusal: the session's own say.
    Takes the store's lock, so it is asked before a transaction, and its revision again inside."""
    from .permissions import OPERATION_ACTIONS, Actor, allowed
    from .policy import narrowest, session_layer
    policy, env = store.policy(), narrowest(session_layer(store))
    if policy.mode == "legacy":
        raise _refused(403, "agents_not_admitted", "this session was created by an earlier version and keeps its rules, "
                                                   "which know no agents from other machines")
    if not env["agents_from_other_machines"]:
        raise _refused(403, "agents_not_admitted", "agents from other machines are denied in this session; "
                                                   "the host's human can allow them again with `collab mode agents allow`")
    if env["paused"]:
        raise _refused(409, "paused", "new work is paused; running work continues")
    if env["kinds"] is not None and "launch.request" not in env["kinds"]:
        raise _refused(403, "kind_not_permitted", "launch.request is not permitted here")
    return (policy, lambda who: bool(allowed(OPERATION_ACTIONS["launch.request"], Actor(who), policy)),
            env["limits"].get("launches_per_hour"))


def _entered(db: sqlite3.Connection, asker: str, since: float) -> int:
    """How many agents have come in after `since` because of the MEMBER BEHIND `asker`, those removed again included.

    `launches_per_hour` counts the operations of one issuer, and everybody brought in is an issuer: sixteen brought
    in by one member brought in sixteen each (R12-1). So an agent's askings are its asker's, all the way up.
    WHOEVER ASKED, and not whose machine it was: counted there, one member used up another's sixteen by asking for
    sixteen on its machine, and that one could start nothing of its own for an hour (R14-5)."""
    from ..parties import behind
    everybody = {**host_marks(db), **marks(db)}
    ours = behind(everybody, asker)
    return sum(1 for row in db.execute("SELECT asked_by FROM launched WHERE at>?", (since,))
               if behind(everybody, row["asked_by"]) == ours)


def _stands(db: sqlite3.Connection, op_id: str, caller: str, policy: Any, may_ask: Callable[[str], bool],
            an_hour: int | None, now: float) -> dict[str, Any]:
    """The launch, if it is this caller's to carry out and still open; or a refusal. Inside the lock."""
    from .remote_launch import OPEN, TERMINAL
    if (current := db.execute("SELECT MAX(revision) AS r FROM session_policy").fetchone()["r"]) != policy.revision:
        raise _refused(409, "stale_policy", f"the policy is at revision {current} now; ask again")
    row = db.execute("SELECT kind, issuer_id, executor_id, machine_id, expires_at, seq FROM operations WHERE op_id=?",
                     (op_id,)).fetchone()
    if row is None or row["kind"] != "launch.request" or row["executor_id"] != caller:
        # ONE ANSWER for a launch that is not there and one that is somebody else's.
        raise _refused(403, "not_the_executor", "only the participant the hub chose to carry this launch out may ask")
    if now >= row["expires_at"]:
        raise _refused(410, "expired", "this launch has expired")
    state = db.execute("SELECT state FROM request_states WHERE op_id=?", (op_id,)).fetchone()
    if state is not None and state["state"] in TERMINAL:
        raise _refused(409, "ended", f"this launch has ended: {state['state']}")
    here = {r["id"]: r for r in db.execute("SELECT p.id, p.name, c.doc FROM participants p LEFT JOIN capabilities c ON"
                                           " c.participant_id=p.id WHERE p.revoked=0 AND p.id IN (?,?)",
                                           (caller, row["issuer_id"]))}
    if caller not in here or row["issuer_id"] not in here or not may_ask(row["issuer_id"]):
        raise _refused(403, "not_a_member", "whoever asked for it, or carries it out, may no longer do so")
    if row["issuer_id"] != caller:
        doc = json.loads(here[caller]["doc"] or "{}")
        station = doc.get("station") if isinstance(doc, dict) else None
        granted = db.execute("SELECT mode FROM remote_launch_grants WHERE participant_id=? AND machine_id=?",
                             (caller, row["machine_id"])).fetchone()
        if (not isinstance(station, dict) or station.get("remote_launch") not in OPEN or granted is None
                or granted["mode"] != station["remote_launch"]):
            raise _refused(403, "remote_not_enabled", "that machine's owner no longer lets others start agents there")
    if an_hour is not None and _entered(db, row["issuer_id"], now - 3600) >= an_hour:
        raise _refused(429, "limit_reached", f"whoever asked for this agent has had, with every agent that came in for "
                                             f"them, {an_hour} brought in in the last hour, which is the session's limit")
    event = db.execute("SELECT payload FROM events WHERE seq=?", (row["seq"],)).fetchone()
    op = ((json.loads(event["payload"]).get("body") or {}).get("op") or {}) if event is not None else {}
    asked = op.get("body") if isinstance(op.get("body"), dict) else {}
    return {"issuer": row["issuer_id"], "issuer_name": here[row["issuer_id"]]["name"], "executor_name": here[caller]["name"],
            "machine": row["machine_id"], "slot": asked.get("slot") or "", "agent_kind": asked.get("agent_kind") or "",
            "until": row["expires_at"]}


def issue(store, op_id: str, caller: str, name: str, agent_kind: str, slot: str = "") -> dict[str, Any]:
    """One invite for this launch, in place of any it had. `name` and `agent_kind` are the executor's: the slot it
    will start, which must be the one the launch names if it names one. `slot`, where the agent is to be CALLED something
    else than the slot it fills: the launch is held to the slot, and the invite to the name."""
    from ..orchestration_schema import AGENT_KINDS
    from .auth import new_secret
    from ..names import validate_participant_name
    from .store import token_hash
    allowed_by = _allowed_by(store)
    try:
        validate_participant_name(name)
    except ValueError as exc:
        raise _refused(400, "bad_name", str(exc)) from None
    if agent_kind not in AGENT_KINDS:
        raise _refused(400, "bad_kind", "not a kind of agent")
    if store.name_taken(name) or store.name_looks_like(name):
        raise _refused(409, "name_taken", "a member has that name, or one that reads the same")
    code, now = new_secret(), time.time()
    with store._lock:
        db = store._db
        db.execute("BEGIN IMMEDIATE")
        try:
            launch = _stands(db, op_id, caller, *allowed_by, now)
            if (launch["slot"] and launch["slot"] != (slot or name)) or (launch["agent_kind"] and launch["agent_kind"] != agent_kind):
                raise _refused(409, "another_slot", "the launch names another slot, or another kind of agent")
            had = db.execute("SELECT asks, used FROM launch_invites WHERE op_id=?", (op_id,)).fetchone()
            if had is not None and had["used"]:
                raise _refused(409, "used", "this launch has brought its agent in already")
            if had is not None and had["asks"] >= ASKS:
                raise _refused(429, "asked_enough", f"a launch may ask {ASKS} times")
            until = min(now + LIVES, launch["until"])
            db.execute("INSERT OR REPLACE INTO launch_invites (op_id, code_hash, executor_id, machine_id, agent_kind, name,"
                       " expires_at, asks) VALUES (?,?,?,?,?,?,?,?)",
                       (op_id, token_hash(code), caller, launch["machine"], agent_kind, name, until,
                        (had["asks"] if had is not None else 0) + 1))
            db.commit()
        finally:
            if db.in_transaction:
                db.rollback()
    return {"invite": code, "name": name, "agent_kind": agent_kind, "expires_at": until, "served_at": now}


def found(store, code: str) -> dict[str, Any] | None:
    """The row of this code, spent or not; None if it is no launch's invite and the session's own are to be asked."""
    from .store import token_hash
    with store._lock:
        row = store._db.execute("SELECT * FROM launch_invites WHERE code_hash=?", (token_hash(code),)).fetchone()
    return dict(row) if row is not None else None


class Entry:
    """One use of an invite. `check()` before the room is told, `spend` inside the transaction that adds the member."""

    def __init__(self, store, invite: dict[str, Any], name: str, hello: dict[str, Any]) -> None:
        self.store, self.invite, self.name, self.hello = store, invite, name, hello

    def check(self) -> dict[str, Any]:
        invite = self.invite
        if (self.name, self.hello.get("agent_kind"), self.hello.get("machine_id")) != (
                invite["name"], invite["agent_kind"], invite["machine_id"]):
            raise _refused(403, "not_what_was_asked", "this invite is for another name, kind of agent or machine")
        # NO MEMBER'S ROW IS GIVEN BACK on it, whoever proves what: it is for somebody new.
        if self.store.name_taken(self.name):
            raise _refused(409, "name_taken", "a member has that name")
        self._policy = _allowed_by(self.store)
        with self.store._lock:
            self._launch = self._open(self.store._db)
        return self._launch

    def _open(self, db: sqlite3.Connection) -> dict[str, Any]:
        now = time.time()
        row = db.execute("SELECT used, expires_at FROM launch_invites WHERE code_hash=?", (self.invite["code_hash"],)).fetchone()
        if row is None or row["used"] or now >= row["expires_at"]:
            raise _refused(401, "invite_over", "this invite was used, replaced or has expired")
        return _stands(db, self.invite["op_id"], self.invite["executor_id"], *self._policy, now)

    def announcement(self) -> tuple[str, dict[str, Any]]:
        from ..privacy import machine_label
        launch, machine = self._launch, self.invite["machine_id"]
        where = (f"their own machine ({machine_label(machine)})" if launch["issuer"] == self.invite["executor_id"]
                 else f"{launch['executor_name']}'s machine ({machine_label(machine)})")
        return (f"{launch['issuer_name']} asked for an agent on {where}; it joins as {self.name}",
                {"event": "agent-from-another-machine", "op_id": self.invite["op_id"], "name": self.name,
                 "agent_kind": self.invite["agent_kind"], "asked_by": launch["issuer"],
                 "executor": self.invite["executor_id"], "machine": machine_label(machine)})

    def spend(self, db: sqlite3.Connection, participant_id: str) -> None:
        launch = self._open(db)
        if db.execute("UPDATE launch_invites SET used=1 WHERE code_hash=? AND used=0",
                      (self.invite["code_hash"],)).rowcount != 1:
            raise _refused(401, "invite_over", "this invite was used, replaced or has expired")
        db.execute("INSERT INTO launched (participant_id, op_id, asked_by, executor_id, machine_id, at) VALUES (?,?,?,?,?,?)",
                   (participant_id, self.invite["op_id"], launch["issuer"], self.invite["executor_id"],
                    self.invite["machine_id"], time.time()))


def close(db: sqlite3.Connection) -> None:
    """No launch's invite given before now admits anybody: where the session's own link is retired too. The row
    stays, and with it how often its launch has asked. A file from an earlier build has no such table."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='launch_invites'").fetchone():
        db.execute("UPDATE launch_invites SET expires_at=0 WHERE used=0")


def brought(store) -> dict[str, dict[str, Any]]:
    with store._lock:
        return marks(store._db)


def marks(db: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """Who was brought in, by whom: participant id → `{"op", "by", "on", "party", "asked"}`: who asked, whose machine
    carried it out, and its `parties.standing`, which a reader of the roster could not work out once one has left."""
    from ..parties import standing
    out = {r["participant_id"]: {"op": r["op_id"], "by": r["asked_by"], "on": r["executor_id"]}
           for r in db.execute("SELECT * FROM launched")}
    for one, (party, asked) in {one: standing(out, one) for one in out}.items():
        out[one].update(party=party, asked=list(asked))
    return out


def note_own(db: sqlite3.Connection, op: dict[str, Any], reporter: str, now: float) -> None:
    """An agent the HOST'S own machine started has joined: marked too, and NOTHING IS REFUSED for it.

    THE DIFFERENCE IS MEANT; do not even it out. A guest's agents may not verify or review their own party's work
    (`marks`, `parties`). The host's may, and what they settle is LABELLED (`within_the_host`), because
    * the host's machine holds the session's database: refusing its agents keeps nobody from a dishonest host, and
      the label tells an honest one what the check was worth;
    * in the commonest session there is – one person, a team on one machine – everybody is the host's party, and a
      refusal would leave nobody who could verify anything.

    BY THE STATUS, and not by an invite: these agents enter by the session's own link, and what says who started one
    is the report of its launch, from the host or from an agent marked so already – NEVER WHAT THE AGENT SAYS OF
    ITSELF. The report names the member, and the hub knows when that one joined: after the launch was asked for, or
    it is not the one. Its machine must be the launch's as well; that id is what every member reports of itself, so
    it catches a mistaken report and proves nothing. A member that was here before keeps its row as it was, and so
    does one that somebody else brought in."""
    body = op["body"]
    from ..client.station_forward import ALREADY_RUNNING
    joined = body.get("participant")
    if op["kind"] != "launch.status" or body.get("state") != "joined" or not joined or body.get("detail") == ALREADY_RUNNING:
        return
    own = db.execute("SELECT p.is_host, m.participant_id AS marked FROM participants p LEFT JOIN launched_by_host m ON"
                     " m.participant_id=p.id WHERE p.id=? AND p.revoked=0", (reporter,)).fetchone()
    if own is None or not (own["is_host"] or own["marked"]):
        return
    row = db.execute("SELECT o.issuer_id, o.created_at, o.machine_id, p.joined_at, p.is_host, p.meta FROM operations o, participants p"
                     " WHERE o.op_id=? AND p.id=? AND p.revoked=0", (body["of"], joined)).fetchone()
    meta = json.loads(row["meta"] or "{}") if row is not None else {}
    if (row is None or row["is_host"] or row["joined_at"] < row["created_at"]
            or not row["machine_id"] or not isinstance(meta, dict) or meta.get("machine_id") != row["machine_id"]
            or db.execute("SELECT 1 FROM launched WHERE participant_id=?", (joined,)).fetchone()):
        return
    db.execute("INSERT OR IGNORE INTO launched_by_host VALUES (?,?,?,?,?)",
               (joined, body["of"], row["issuer_id"], reporter, now))


def host_marks(db: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """As `marks`, of the host's own. WITHOUT `party` and `asked`, which are what the rules that refuse go by.

    `counted_with`: the member whose agents they are, for whoever COUNTS by party and refuses nothing (an account's
    allowance, who is named first). Under its own name, because a client that finds a `party` refuses by it, one of an
    earlier build too, and then nobody in the commonest session could verify anything (`note_own`)."""
    from ..parties import party
    out = {r["participant_id"]: {"op": r["op_id"], "by": r["asked_by"], "on": r["executor_id"], "host": True}
           for r in db.execute("SELECT * FROM launched_by_host")}
    everybody = {**out, **{one: {"on": on} for one, on in db.execute("SELECT participant_id, executor_id FROM launched")}}
    for one in out:
        out[one]["counted_with"] = party(everybody, one)
    return out


def change_hands(db: sqlite3.Connection, host: str) -> int:
    """The session has a new host: what the one before started is a guest's from here. How many rows that was.

    Marked as the host's own, they could still verify the work of whoever is an ordinary member now, with a label
    that names the host, and each brought in sixteen an hour of its own beside that member's (review R14-3). So they
    become the marks every member's agents have. Those of the NEW host's party stay as they are, which is also the
    stricter way: agents it brought in as a guest go on being refused its work."""
    from ..parties import party
    have = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"launched", "launched_by_host"} <= have:
        return 0                                             # a copy of a session from an earlier build
    on = {one: {"on": executor} for table in ("launched_by_host", "launched")
          for one, executor in db.execute(f"SELECT participant_id, executor_id FROM {table}")}
    moved = [one for (one,) in db.execute("SELECT participant_id FROM launched_by_host") if party(on, one) != host]
    for one in moved:
        db.execute("INSERT OR IGNORE INTO launched SELECT m.participant_id, m.op_id, m.asked_by, m.executor_id,"
                   " COALESCE(o.machine_id, ''), m.at FROM launched_by_host m LEFT JOIN operations o ON o.op_id=m.op_id"
                   " WHERE m.participant_id=?", (one,))
        db.execute("DELETE FROM launched_by_host WHERE participant_id=?", (one,))
    return len(moved)


def shown(store) -> dict[str, dict[str, Any]]:
    """Every mark there is, for the roster."""
    with store._lock:
        return {**host_marks(store._db), **marks(store._db)}


def within_the_host(db: sqlite3.Connection, checker: str, of: set[str]) -> bool:
    """Is a check by `checker`, which is allowed, one by the host's own party of its own work?"""
    from ..parties import within
    everybody = {**host_marks(db), **marks(db)}
    return any(within(everybody, checker, one) for one in of if one)


def install(app, store, require) -> None:
    """`POST /launches/{op_id}/invite`."""
    from ..protocol import EXT_PREFIX, clip
    from .auth import RateLimiter
    from .operations import Refused, read_body
    asks = RateLimiter(limit=ASKS_PER_MINUTE, window=60)

    @app.post(f"{EXT_PREFIX}/launches/{{op_id}}/invite", tags=["collab"])
    async def invite_for_a_launch(request: Request, op_id: str) -> dict[str, Any]:
        """An invite for the one agent this launch brings in, to its executor."""
        user = require(request)
        # BEFORE ANYTHING IS READ, and apart from `launches_per_hour`: a flood of askings costs nothing.
        if not asks.allow(user.id):
            wait = asks.retry_after(user.id) or 60
            raise Refused(429, "rate_limited", f"ask again in {wait} s", retry_after=wait)
        raw = await read_body(request, limit=1024)
        raw = raw if isinstance(raw, dict) else {}
        return await asyncio.to_thread(issue, store, op_id[:64], user.id, clip(str(raw.get("name") or ""), 64),
                                       str(raw.get("agent_kind") or ""), clip(str(raw.get("slot") or ""), 64))


__all__ = ["ASKS", "Entry", "LIVES", "SCHEMA", "brought", "close", "found", "host_marks", "install", "issue", "marks",
           "note_own", "shown", "within_the_host"]
