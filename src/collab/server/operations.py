"""`POST /ext/collab/v1/ops`: the hub's door for orchestration operations.

The contract is `docs/orchestration-protocol.md` and `collab.orchestration_schema`;
this module is the hub's half of «Hub commit» in the plan's 4.2. It RECORDS an
operation. It never executes one: only the daemon on the machine where a CLI
lives starts or wakes it, from that machine's own settings, after its own checks.

What happens to a submission, in order:

1. The body is read with three bounds — a byte cap enforced while it streams
   (a `Content-Length` is a claim, and a chunked body makes none), a deadline
   enforced even while nothing arrives, and the schema's own cap on the cleaned
   operation.
2. It is validated with `enabled_only=True`: an unknown kind, an unknown field,
   or a kind this build does not execute is refused with the schema's code.
3. The issuer is the authenticated participant. Never a field: the schema
   refuses `issuer` as unknown, and nothing here reads one.
4. In ONE transaction (`Store.append_operation`): the retry lookup, then the
   membership and machine checks, then the operation row and its event. A retry
   is answered before the checks on purpose — the answer to «did my request
   land» must not change because the roster moved since it did.
5. The event is published after commit, under the hub's publish lock, and only
   to participants that advertised `orchestration`.

M1 IS LOCAL ONLY. A launch or wake aimed at another machine is refused with
`remote_not_enabled`, and a status is accepted only from the machine that owns
the request it reports on.

AND THAT CHECK IS A ROUTING CHECK, NOT A SECURITY BOUNDARY. «Which machine»
here is the `machine_id` each participant reports about itself on `/stats`,
which the hub shows in every roster (`Hub.snapshot`), so a remote participant
can copy one and pass. What it does stop is the honest mistake: a request
routed to a machine that is not the requester's own. What stops the dishonest
one is the executing daemon, which acts only on what it can verify locally
(its own registry, its own launch profiles) — `client.daemon`'s own note on
`machine_id` says the same about the registry check there.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from typing import Any

from anyio import fail_after
from fastapi import HTTPException, Request
from starlette.requests import ClientDisconnect

from ..orchestration_schema import (KINDS, MAX_OP_BYTES, Invalid, digest as op_digest,
                                    validate)
from ..protocol import DEFAULT_ROOM, EXT_PREFIX, KIND_OP, KIND_PRESENCE, Envelope, is_sound
from .store import (OperationConflict, OperationExpired, OperationLedgerFull,
                    PolicyChanged)

#: The whole request body. Twice the schema's cap on the cleaned operation,
#: because what arrives is not yet canonical — a client may indent it, or spell
#: a character as a six-byte escape — and the schema's own `too_large` is the
#: precise refusal. This one exists so a megabyte is never parsed to find that
#: out: at 64 MiB of chunked body the route used to be whatever `request.json()`
#: cost, with no ceiling at all.
MAX_OPS_BODY = 2 * MAX_OP_BYTES

#: How long the body may take to arrive. A participant on a slow link sends 32
#: KiB in well under a second; a client that opens the request and trickles a
#: byte a minute would otherwise hold a hub worker for as long as it liked.
BODY_SECONDS = 5.0

#: The scoped feed's pages. A page reads at most FEED_PAGE_MAX rows and
#: returns at most FEED_BYTES of events: a 16 KiB operation is the largest,
#: so a megabyte is about sixty of the largest and a full page of ordinary
#: ones (a launch is a few hundred bytes). The default answers a reconnect
#: after a short absence in one request.
FEED_PAGE = 100
FEED_PAGE_MAX = 200
FEED_BYTES = 1024 * 1024

#: Kinds that ask a machine to do something, and kinds that report on one.
REQUESTS = {"launch.request", "wake.request"}
STATUSES = {"launch.status": "launch.request", "wake.status": "wake.request"}

#: Status states that say the work did not (or may not have) begun. Accepted
#: whenever they arrive: a daemon reporting «failed: timeout» is reporting on a
#: request that has, by definition, outlived its window. Any OTHER state after
#: the request expired is refused — work that began after the agreement lapsed
#: is work nobody agreed to.
LATE_STATES = {"failed", "uncertain", "unavailable", "needs_local_action"}


#: Operations one issuer may submit per minute, by family. Set against what a
#: bare `collab` does at its busiest: it starts up to 8 slots at once, and each
#: launch's daemon reports up to four statuses on it (reserved, started, joined
#: — or failed — plus an uncertain one after a restart). So:
#:
#: * REQUESTS, 24: the 8 launches of a full start, retried once each after a
#:   lost answer, with room for 8 wakes beside them. The remote-offer limit in
#:   `Hub` is 16 for a thing a human answers; a launch is cheaper to refuse
#:   late than an offer, and a full start must not trip over its own retries.
#: * STATUSES, 96: four statuses for each of 8 launches is 32, times three for
#:   retries and a second wave of wakes. A status is the executing daemon
#:   telling the truth about work already agreed; refusing it costs more than
#:   accepting it, so it gets the larger budget.
#:
#: Counted per AUTHENTICATED issuer, never per address: every participant
#: behind one tunnel shares an address. A retry of an already recorded request
#: counts too — it still costs a transaction — which is why retries are
#: budgeted above.
REQUESTS_PER_MINUTE = 24
STATUSES_PER_MINUTE = 96

#: Summaries per participant per minute (review H6). A summary walks the
#: reader's whole visible timeline when its cache misses; a dashboard asks
#: once on open and `collab ask --since-last` once per question, so 30 is
#: generous for a person and a ceiling for a loop.
SUMMARIES_PER_MINUTE = 30

logger = logging.getLogger(__name__)

#: How often overdue thread disputes are looked for: one read of a
#: table of at most about 1,100 rows, against a lifetime of a day.
DISPUTE_SWEEP_SECONDS = 60.0

#: Reads of one goal per participant per minute (review L3). Normally an
#: indexed lookup; for a goal set after the timeline filled, a scan of the
#: log under the lock — so the route is bounded either way. `collab goal`
#: reads one or two per command.
GOAL_READS_PER_MINUTE = 60


#: A refusal's HTTP status as the trace's error class
#: (`orchestration_schema.ERROR_CLASSES`): the words a diagnostic may use.
_REFUSAL_CLASS = {401: "auth", 403: "denied", 404: "stale_target", 409: "stale_target",
                  410: "timeout", 429: "rate_limit", 413: "other", 400: "other"}


class Refused(HTTPException):
    """A refusal with the stable code a client acts on, and a human sentence."""

    def __init__(self, status: int, code: str, detail: str = "", *,
                 retry_after: int = 0) -> None:
        body: dict[str, Any] = {"code": code, "detail": detail}
        headers = None
        if retry_after:
            body["retry_after"] = retry_after
            headers = {"Retry-After": str(retry_after)}
        super().__init__(status_code=status, detail=body, headers=headers)


async def read_body(request: Request, *, limit: int = 0) -> Any:
    """The JSON body, or a `Refused` — never more than `limit` bytes read
    (`MAX_OPS_BODY` by default; the capabilities route passes its own)."""
    cap = limit or MAX_OPS_BODY
    kind = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if kind != "application/json":
        raise Refused(415, "json_required", "an operation is sent as application/json")
    length = request.headers.get("content-length")
    if length is not None:
        if not length.isascii() or not length.isdecimal() or len(length) > 10:
            raise Refused(400, "invalid_length")
        if int(length) > cap:
            raise Refused(413, "too_large", f"the body is at most {cap} bytes")
    raw = bytearray()
    try:
        with fail_after(BODY_SECONDS):
            async for chunk in request.stream():
                # Counted as it arrives: a chunked body declares no length, so
                # the check above is skipped for exactly the client it targets.
                if len(raw) + len(chunk) > cap:
                    raise Refused(413, "too_large",
                                  f"the body is at most {cap} bytes")
                raw.extend(chunk)
    except TimeoutError:
        raise Refused(408, "body_timeout", f"the body took over {BODY_SECONDS:g} s") from None
    except ClientDisconnect:
        raise Refused(400, "body_disconnected") from None
    try:
        value = json.loads(raw.decode("utf-8"))
        if not is_sound(value):                 # `Infinity`, or half a character: read out of JSON, and never written into it again
            raise ValueError
        return value
    except (UnicodeError, ValueError, RecursionError):
        raise Refused(400, "invalid_json") from None


def _participant(db, participant_id: str) -> dict[str, Any] | None:
    row = db.execute("SELECT id, revoked, meta FROM participants WHERE id=?",
                     (participant_id,)).fetchone()
    if row is None or row["revoked"]:
        return None
    try:
        meta = json.loads(row["meta"] or "{}")
    except ValueError:
        meta = {}
    return meta if isinstance(meta, dict) else {}


def _machine(meta: dict[str, Any]) -> str:
    value = meta.get("machine_id")
    return value if isinstance(value, str) else ""


def owning_machine(db, op: dict[str, Any], issuer_id: str, now: float,
                   chosen: dict[str, str] | None = None,
                   reachable: Any = None) -> str:
    """Refuse what M1 does not allow, inside the commit; else the owner machine.

    Read on the transaction's own connection, under its write lock, so a
    participant removed or a request recorded between this read and the write
    it permits cannot slip in between.
    """
    issuer = _participant(db, issuer_id)
    if issuer is None:
        raise Refused(403, "not_a_member", "this participant is no longer in the session")
    here = _machine(issuer)
    kind = op["kind"]
    if kind.startswith(("goal.", "intake.", "assignments.", "checkpoint.", "review.",
                        "followup.", "recovery.", "decision.", "dispute.",
                        "budget.")):
        # A goal belongs to the session, not to a machine: where it runs is
        # the target daemon's to decide (4.6). Its own rules are `goals.apply`;
        # an intake's are `intake.apply`.
        return ""

    if kind in REQUESTS:
        target = op.get("target") or {}
        if kind == "launch.request" and "participant" in target:
            # A LAUNCH NAMES A MACHINE AND A SLOT (S2.6), never a participant:
            # the participant it will become does not exist yet, and one that
            # does is woken, not launched.
            raise Refused(400, "launch_names_no_participant",
                          "a launch names a machine (and a slot), not a participant; "
                          "wake a participant instead")
        there = here
        if "participant" in target:
            aimed = _participant(db, target["participant"])
            if aimed is None:
                raise Refused(404, "unknown_target",
                              f"no participant {target['participant']} in this session")
            there = _machine(aimed)
        if "participant" in target and target.get("machine") and target["machine"] != there:
            # A machine named beside a participant on another: one of the two
            # is wrong, and guessing which is how a request lands somewhere
            # nobody meant.
            raise Refused(409, "stale_target", "the target machine is not that participant's")
        there = target.get("machine") or there
        if not here or not there:
            raise Refused(403, "remote_not_enabled",
                          "a participant here has reported no machine")
        if kind == "launch.request" and here != there:
            # REMOTE LAUNCH (S2.6): the hub picks the one station on that
            # machine its owner opened to remote launches, and records it.
            from .remote_launch import executor
            # `reachable`: it begins now, and a machine that nothing was heard from would let it lie until its end.
            picked = executor(db, there, now, reachable)
        elif here != there:
            raise Refused(403, "remote_not_enabled",
                          "this build wakes only on the requester's own machine")
        else:
            # On the requester's own machine: its own station (a launch), or
            # the participant a wake names.
            picked = target.get("participant") or issuer_id
        if chosen is not None:
            chosen["executor"] = picked
        return there

    if kind in STATUSES:
        of = op["body"]["of"]
        row = db.execute("SELECT kind, machine_id, expires_at, issuer_id, seq FROM operations "
                         "WHERE op_id=?", (of,)).fetchone()
        if row is None and db.execute("SELECT 1 FROM operation_ids WHERE op_id=?",
                                      (of,)).fetchone():
            raise Refused(410, "expired", f"{of} is too old to be reported on")
        if row is None or row["kind"] != STATUSES[kind]:
            raise Refused(404, "unknown_operation", f"no {STATUSES[kind]} {of} in this session")
        executor_id = db.execute("SELECT executor_id FROM operations WHERE op_id=?",
                                 (of,)).fetchone()["executor_id"]
        # AND ONLY A PARTY TO IT. The machine is a routing fact each client
        # reports about itself, and a status id is derived from the request's
        # id, which every participant reads on the feed. Checked by machine
        # alone, any third participant claiming that machine could record
        # «joined» for somebody else's launch first — and the real report,
        # arriving second under the same id with other content, was refused
        # as a reused id. Who may speak for a request is an AUTHENTICATED
        # identity: whoever issued it, whose daemon carries it out, or the
        # participant it names, whose daemon is the one woken.
        # The request itself is kept once, as the event the ledger row points at.
        named = None
        event = db.execute("SELECT payload FROM events WHERE seq=?", (row["seq"],)).fetchone()
        try:
            request = ((json.loads(event["payload"]).get("body") or {}).get("op") or {}) if event else {}
            named = (request.get("target") or {}).get("participant")
        except (ValueError, AttributeError, TypeError):
            named = None            # unreadable: nobody is named, so only the issuer may report
        # The RECORDED EXECUTOR too (S2.6) — and nobody else. A revoked one is
        # nobody (`_participant` refused it above), so its request can still
        # end through its issuer.
        if issuer_id not in (row["issuer_id"], named, executor_id or None):
            raise Refused(403, "not_owner",
                          "only the participant that issued a request, the one it names, "
                          "or the station chosen to carry it out reports on it")
        if issuer_id != row["issuer_id"] and (not here or here != row["machine_id"]):
            # The one carrying it out is on the machine it runs on; the issuer
            # may say how it ended from wherever it is.
            raise Refused(403, "not_owner",
                          "only the machine that owns a request reports on it")
        if now > row["expires_at"] and op["body"]["state"] not in LATE_STATES:
            raise Refused(409, "expired",
                          f"{of} expired before this report; only a failure or an "
                          "uncertain outcome can still be reported on it")
        return row["machine_id"]

    # `validate(enabled_only=True)` has already refused everything else. Kept as
    # a refusal rather than an assert, so a kind enabled in the schema before
    # this route learns it is refused instead of recorded unchecked.
    raise Refused(400, "kind_not_enabled", kind)


def _goal_still_open(db, op: dict[str, Any]) -> None:
    """INSIDE THE COMMIT (review L4): a goal-bearing launch or wake names a
    goal that is still open. Checked before the transaction too, for a fast
    refusal; checked here because a cancel can land in between, and a launch
    recorded for a cancelled goal starts work nobody wants."""
    goal_id = op["kind"] in REQUESTS and op["body"].get("goal_id")
    if not goal_id:
        return
    row = db.execute("SELECT state FROM goals WHERE goal_id=?", (goal_id,)).fetchone()
    if row is None or row["state"] in ("cancelled", "verified"):
        raise Refused(404, "unknown_goal", f"no open goal {goal_id}")


def _place(db, env: Envelope, op: dict[str, Any]) -> None:
    """Into the private room of what it is about (`private_subjects`), before the event is written."""
    from .private_subjects import of_operation
    env.room = of_operation(db, op) or env.room


def _audience_peer(store, op: dict[str, Any], issuer_id: str):
    """The one other participant a `target`-audience operation is for: the
    named target, or — for a goal's own report, issued BY its target — the
    goal's issuer; the issuer itself when there is nobody else."""
    target = (op.get("target") or {}).get("participant")
    if not target and op["kind"].startswith("goal.") and op["body"].get("goal_id"):
        with store._lock:
            row = store._db.execute("SELECT record FROM goals WHERE goal_id=?",
                                    (op["body"]["goal_id"],)).fetchone()
        if row is not None:
            target = json.loads(row["record"]).get("issuer")
    peer = store.participant_by_id(target) if target and target != issuer_id else None
    # Nobody else (or a target that is gone): addressed to the issuer itself,
    # which keeps it as private as the audience says — never room-wide.
    return peer if peer is not None and not peer.revoked else store.participant_by_id(issuer_id)


def install(app, hub, store, session_id: str, require) -> None:
    """Add the route to `app`. `require` is the app's own token check."""
    from .auth import RateLimiter
    budgets = {"request": RateLimiter(limit=REQUESTS_PER_MINUTE, window=60),
               "status": RateLimiter(limit=STATUSES_PER_MINUTE, window=60)}
    app.state.operation_budgets = budgets

    @app.post(f"{EXT_PREFIX}/ops", tags=["collab"])
    async def submit_operation(request: Request) -> dict[str, Any]:
        user = require(request)
        raw = await read_body(request)
        try:
            answer = await _submit(user, raw)
        except Refused as exc:
            _trace(raw, user.id, refused=exc.status_code)
            raise
        _trace(raw, user.id, outcome=answer["operation"], replayed=answer["replayed"])
        return answer

    def _trace(raw: Any, issuer_id: str, *, refused: int = 0,
               outcome: dict[str, Any] | None = None, replayed: bool = False) -> None:
        """The hub's record of the commit (G7.2): `op.recorded` with the hub
        `seq` the operation's event got — the number the daemon's
        `op.submitted` carries as `hub_seq` — or `suppressed_duplicate` when a
        retry was answered from the record, or a refusal as `failed` with its
        class.

        OFF COSTS ONE CALL: `tracing_enabled` answers from its one-second
        cache before anything is built. ON, the work runs on a worker thread,
        AFTER the commit and outside the store's lock: `pseudonym` touches the
        session's pseudonym book on disk, and nothing that can block may sit
        in the write's critical section.
        """
        from .. import diagnostics
        if not diagnostics.tracing_enabled():
            return
        op_id = raw.get("op_id") if isinstance(raw, dict) and isinstance(raw.get("op_id"), str) else None
        # ONLY A WELL-FORMED ID IS TRACED (review L6): a refused submission
        # can carry any string, and the trace is not a place for it.
        from ..orchestration_schema import OP_ID
        if op_id is not None and not OP_ID.fullmatch(op_id):
            op_id = None
        kind = raw.get("kind") if isinstance(raw, dict) and isinstance(raw.get("kind"), str) else None
        if op_id is None:
            return
        attempt = (raw.get("body") or {}).get("attempt") if isinstance(raw.get("body"), dict) else None

        def write() -> None:
            who = diagnostics.pseudonym(issuer_id) or None
            if refused:
                diagnostics.trace("op.recorded", op=op_id, stage="op", kind=kind, who=who,
                                  outcome="failed", error_class=_REFUSAL_CLASS.get(refused, "other"),
                                  attempt=attempt if isinstance(attempt, int) else None)
            elif replayed:
                from ..orchestration_schema import new_op_id
                diagnostics.trace("suppressed_duplicate", op=new_op_id(), of=op_id, kind=kind,
                                  seq=outcome.get("seq"), who=who)
            else:
                diagnostics.trace("op.recorded", op=op_id, stage="op", kind=kind, who=who,
                                  seq=outcome.get("seq"), outcome="ok",
                                  attempt=attempt if isinstance(attempt, int) else None)
        import threading
        threading.Thread(target=write, daemon=True, name="collab-op-trace").start()

    @app.get(f"{EXT_PREFIX}/ops/feed", tags=["collab"])
    async def operation_feed(request: Request) -> dict[str, Any]:
        """The scoped operation feed (S2.10): this reader's operation events
        after `after`, each with its ledger outcome, from the COMMITTED log.

        Pull-based, so a reader resumes from the cursor it stored — after a
        crash, a dropped feed, a hub that committed and died before fanning
        out — and misses nothing: an operation is durable before it is ever
        published. Visibility is the store's one predicate (`Store._reader`),
        the same as replay's.
        """
        user = require(request)
        try:
            after = int(request.query_params.get("after", "0"))
            limit = int(request.query_params.get("limit", str(FEED_PAGE)))
        except ValueError:
            raise Refused(400, "invalid_cursor", "after and limit are whole numbers") from None
        if after < 0 or not 1 <= limit <= FEED_PAGE_MAX:
            raise Refused(400, "invalid_cursor", f"after ≥ 0, limit 1 to {FEED_PAGE_MAX}")
        items, cursor, top = await asyncio.to_thread(
            store.ops_page, after, viewer=user.id, limit=limit, max_bytes=FEED_BYTES)
        return {"operations": items, "cursor": cursor, "committed_seq": top}

    @app.get(f"{EXT_PREFIX}/intakes", tags=["collab"])
    async def list_intakes(request: Request) -> dict[str, Any]:
        """Unclaimed requests a reader could claim — ids and requesters, never
        words — to a participant that reads operations; nothing to others."""
        user = require(request)
        from . import intake as intakes
        if not await asyncio.to_thread(store._sees_operations, user.id):
            return {"intakes": []}
        return {"intakes": await asyncio.to_thread(intakes.open_intakes, store, user.id)}

    @app.get(f"{EXT_PREFIX}/intakes/{{intake_id}}", tags=["collab"])
    async def read_intake(request: Request, intake_id: str) -> dict[str, Any]:
        """One intake, whole, to its requester and its handler only."""
        user = require(request)
        from . import intake as intakes
        found = await asyncio.to_thread(intakes.read, store, intake_id[:64], user.id)
        if found is None:
            raise Refused(404, "unknown_intake", "no intake of yours by that id")
        return {"intake": found}

    goal_reads = RateLimiter(limit=GOAL_READS_PER_MINUTE, window=60)

    @app.get(f"{EXT_PREFIX}/goals", tags=["collab"])
    async def list_goals(request: Request) -> dict[str, Any]:
        """The goals this reader may read that have not ended, newest first;
        with `after_at` and `after_id`, those behind them."""
        user = require(request)
        if not goal_reads.allow(user.id):
            wait = goal_reads.retry_after(user.id) or 60
            raise Refused(429, "rate_limited", f"ask again in {wait} s", retry_after=wait)
        from . import goals
        at, after = request.query_params.get("after_at"), None
        if at is not None:
            try:
                after = (float(at), str(request.query_params.get("after_id") or "")[:64])
            except ValueError:
                after = (math.nan, "")
            if not math.isfinite(after[0]):
                raise Refused(400, "invalid_cursor", "after_at and after_id are a list's own `next`")
        return await asyncio.to_thread(goals.listed, store, user.id, after)

    @app.get(f"{EXT_PREFIX}/goals/{{goal_id}}", tags=["collab"])
    async def read_goal(request: Request, goal_id: str) -> dict[str, Any]:
        """One goal, to whoever may read the event that set it (`_reader`)."""
        user = require(request)
        if not goal_reads.allow(user.id):
            wait = goal_reads.retry_after(user.id) or 60
            raise Refused(429, "rate_limited", f"ask again in {wait} s", retry_after=wait)
        from . import goals
        found = await asyncio.to_thread(goals.read, store, goal_id[:64], user.id)
        if found is None:
            raise Refused(404, "unknown_goal", "no goal you can read by that id")
        return {"goal": found}

    @app.get(f"{EXT_PREFIX}/review", tags=["collab"])
    async def read_review(request: Request) -> dict[str, Any]:
        """Who reviews whom, and the open issues, as this reader may see them."""
        user = require(request)
        if not goal_reads.allow(user.id):
            wait = goal_reads.retry_after(user.id) or 60
            raise Refused(429, "rate_limited", f"ask again in {wait} s", retry_after=wait)
        from . import review
        return await asyncio.to_thread(review.listed, store, user.id, hub.presence)

    @app.get(f"{EXT_PREFIX}/budget", tags=["collab"])
    async def read_budget(request: Request) -> dict[str, Any]:
        """What an account (`?account=`, or the reader's own) and the reader
        have used of the reasoning budget this hour (R3.7)."""
        user = require(request)
        if not goal_reads.allow(user.id):
            wait = goal_reads.retry_after(user.id) or 60
            raise Refused(429, "rate_limited", f"ask again in {wait} s", retry_after=wait)
        from . import budget
        from .policy import session_layer
        layer = await asyncio.to_thread(session_layer, store)
        return {"budget": await asyncio.to_thread(
            budget.read, store, user.id, (request.query_params.get("account") or "")[:64], layer.doc)}

    @app.get(f"{EXT_PREFIX}/disputes", tags=["collab"])
    async def read_disputes(request: Request) -> dict[str, Any]:
        """The open disputes this participant is a party to or is the one to
        decide, as the rule selects NOW (R3.5) — and no others."""
        user = require(request)
        if not goal_reads.allow(user.id):
            wait = goal_reads.retry_after(user.id) or 60
            raise Refused(429, "rate_limited", f"ask again in {wait} s", retry_after=wait)
        from . import decisions
        return {"disputes": await asyncio.to_thread(decisions.readable, store, user.id,
                                                    hub.presence)}

    @app.get(f"{EXT_PREFIX}/memory/timeline", tags=["collab"])
    async def memory_timeline(request: Request) -> dict[str, Any]:
        """The session's timeline (M5.1), as far as this reader may read it
        now: decisions, assignments, endings, handoffs — pointers and short
        fields, each row checked through `_reader` against its source event."""
        user = require(request)
        from . import memory
        try:
            after = int(request.query_params.get("after", "0"))
            limit = int(request.query_params.get("limit", "200"))
        except ValueError:
            raise Refused(400, "invalid_cursor", "after and limit are whole numbers") from None
        if after < 0 or not 1 <= limit <= 1000:
            raise Refused(400, "invalid_cursor", "after ≥ 0, limit 1 to 1000")
        page = await asyncio.to_thread(memory.timeline, store, user.id, after=after, limit=limit)
        # Today's names for the ids on THIS page, cleaned; the rows keep ids.
        _, names = await asyncio.to_thread(memory.named, store, json.dumps(page["rows"]))
        return {**page, "names": names}

    summaries = RateLimiter(limit=SUMMARIES_PER_MINUTE, window=60)

    @app.get(f"{EXT_PREFIX}/memory/summary", tags=["collab"])
    async def memory_summary(request: Request) -> dict[str, Any]:
        """A summary of the session, or of one goal (`scope=goal:<id>`): a
        cache over the timeline, per reader, rebuilt the same if deleted."""
        user = require(request)
        if not summaries.allow(user.id):
            wait = summaries.retry_after(user.id) or 60
            raise Refused(429, "rate_limited", f"ask again in {wait} s", retry_after=wait)
        from . import memory
        scope = request.query_params.get("scope", "session")[:80]
        if scope.startswith("since:"):
            # «SINCE YOU LEFT» (M5.3): counts only, over what this reader may
            # read now. The visit mark is the caller's, kept on its own
            # machine; a seq outside the record is refused, never clamped.
            try:
                after = int(scope.split(":", 1)[1])
                return await asyncio.to_thread(memory.since, store, user.id, after)
            except ValueError as exc:
                raise Refused(400, "invalid_since", str(exc) if "seq from" in str(exc)
                              else "since is a whole number") from None
        from ..orchestration_schema import Invalid, ident
        try:
            if scope != "session":
                # A SCOPE IS A GOAL ID, validated (review L9): any 80
                # characters became a stored cache key each, and 200 of them
                # evicted everybody's cached summaries.
                if not scope.startswith("goal:g_"):
                    raise Invalid("bad_scope", "scope")
                ident(scope[5:], "scope")
        except Invalid:
            raise Refused(400, "invalid_scope", "scope is session, goal:<goal id> or since:<seq>") from None
        found = await asyncio.to_thread(memory.summary, store, user.id, scope)
        # Ids in the cached body; today's names, cleaned, at serve time only.
        text, names = await asyncio.to_thread(memory.named, store, found["body"])
        return {**found, "body_ids": found["body"], "body": text, "names": names}

    @app.delete(f"{EXT_PREFIX}/proposals/{{proposal_id}}", tags=["collab"])
    async def withdraw_proposal(request: Request, proposal_id: str) -> dict[str, Any]:
        """Withdraw a kept-aside goal edit: its sender or the author it collided with."""
        user = require(request)
        from . import goals
        if not await asyncio.to_thread(goals.withdraw, store, proposal_id[:40], user.id):
            raise Refused(404, "unknown_proposal", "no kept-aside edit of yours by that id")
        return {"withdrawn": proposal_id}

    @app.on_event("startup")
    async def _expire_disputes() -> None:
        # A dispute nobody decides has nobody to end it either.
        async def sweep() -> None:
            from . import thread_disputes
            while True:
                await asyncio.sleep(DISPUTE_SWEEP_SECONDS)
                from . import authority
                if not await asyncio.to_thread(authority.writable, store):
                    continue            # not this host's to end (H6.1)
                try:
                    await thread_disputes.expire(hub, store, time.time())
                except Exception:                                      # noqa: BLE001
                    logger.warning("overdue disputes could not be ended", exc_info=True)
        app.state.dispute_sweep_task = asyncio.create_task(sweep())

    @app.on_event("startup")
    async def _end_unheard_launches() -> None:
        # Whoever asked another machine is told by the hub where that machine says nothing.
        async def sweep() -> None:
            from . import authority, remote_launch
            while True:
                await asyncio.sleep(remote_launch.SWEEP_SECONDS)
                try:
                    if await asyncio.to_thread(authority.writable, store):
                        await remote_launch.expire(hub, store, session_id, time.time())
                except Exception:                                      # noqa: BLE001
                    logger.warning("launches that ended unheard could not be ended", exc_info=True)
        app.state.launch_sweep_task = asyncio.create_task(sweep())

    @app.on_event("shutdown")
    async def _stop_expiring_disputes() -> None:
        for name in ("dispute_sweep_task", "launch_sweep_task"):
            if (task := getattr(app.state, name, None)) is not None:
                task.cancel()

    async def _submit(user, raw: Any) -> dict[str, Any]:
        try:
            op = validate(raw, enabled_only=True)
        except Invalid as exc:
            raise Refused(413 if exc.code == "too_large" else 400,
                          exc.code, exc.detail) from None
        if op["session"] != session_id:
            raise Refused(400, "wrong_session", f"this hub serves {session_id}")
        # After validation, so the family is known; before the transaction, so
        # a flood costs a dictionary lookup and not a write lock. NOT a
        # refusal of the operation: 429 says «not now», and `submit_op` hands
        # it back as no answer, to be sent again — same op_id — after
        # `retry_after`.
        reports = set(STATUSES) | {"goal.ack", "goal.progress", "goal.complete",
                                   "checkpoint.promise",
                                   # What a turn came to must land even when a
                                   # burst of requests has spent that budget.
                                   "budget.settle", "budget.release"}
        family = budgets["status" if op["kind"] in reports else "request"]
        if not family.allow(user.id):
            wait = family.retry_after(user.id) or 60
            raise Refused(429, "rate_limited",
                          f"too many operations from this participant; send the same "
                          f"op again in {wait} s", retry_after=wait)
        # A RETRY IS ANSWERED FROM THE LEDGER, before any check a NEW
        # operation meets (review H9; this module's step 4). Checked after the
        # rate limit only: a retry still costs a transaction's worth of work.
        try:
            digest = op_digest(op)
        except Invalid:
            digest = None           # cannot have been recorded; the checks below say why
        try:
            already = None if digest is None else await asyncio.to_thread(
                store.recorded_operation, op["op_id"], user.id, digest)
        except OperationExpired:
            raise Refused(410, "expired",
                          "that op_id belongs to an operation too old to answer; a new "
                          "request needs a new op_id") from None
        except OperationConflict:
            raise Refused(409, "op_id_reused",
                          "that op_id is already recorded with other content; a new "
                          "request needs a new op_id") from None
        if already is not None:
            return {"operation": already, "replayed": True}
        # ONLY FROM A CLIENT THAT READS OPERATIONS (review N2). Its own events
        # are withheld from a participant whose hello did not say
        # `orchestration`, so such a client could issue requests whose
        # outcomes, conflicts and reports it would never be shown — and an old
        # token in the hands of a script was a way to the ledger that nothing
        # on the reading side would ever speak to.
        if not await asyncio.to_thread(store._sees_operations, user.id):
            raise Refused(403, "orchestration_not_advertised",
                          "this participant joined with a client that reads no operations; "
                          "rejoin with collab 2.5 or later")
        # NEGOTIATED, NOT ASSUMED (S2.10): an operation in a contract version
        # this participant did not negotiate is one whose events it may not be
        # able to read back. Today every version is 1, so this refuses nothing
        # — it is the check a version 2 needs on day one.
        person = await asyncio.to_thread(store.participant_by_id, user.id)
        negotiated = int((person.meta if person else {}).get("orchestration") or 0)
        if op["v"] > negotiated:
            raise Refused(409, "version_not_negotiated",
                          f"this operation is contract version {op['v']}; this participant "
                          f"negotiated {negotiated}")
        decided = await asyncio.to_thread(store.policy)
        if op["kind"] in REQUESTS and op["body"].get("goal_id"):
            # A GOAL-BEARING LAUNCH OR WAKE carries a goal that came from a
            # ready intake (S2.12): naming a goal set some other way — or one
            # that does not exist — would launch work nobody agreed to.
            from .policy import INTAKE_REQUIRED_FOR_COMMITTED_GOALS
            import json as _json
            with store._lock:
                goal_row = store._db.execute("SELECT state, record FROM goals WHERE goal_id=?",
                                             (op["body"]["goal_id"],)).fetchone()
            if goal_row is None or goal_row["state"] in ("cancelled", "verified"):
                raise Refused(404, "unknown_goal", f"no open goal {op['body']['goal_id']}")
            if INTAKE_REQUIRED_FOR_COMMITTED_GOALS and "intake" not in _json.loads(goal_row["record"]):
                raise Refused(409, "goal_without_intake",
                              "a launch names a goal that came from a ready request")
        if op["kind"] in REQUESTS:
            # Who may ask, by session mode (4.3 «Request a launch or wake»):
            # anyone in shared mode, the orchestrator in single mode. The
            # target machine still decides whether to act.
            from .permissions import OPERATION_ACTIONS, Actor, allowed
            decision = allowed(OPERATION_ACTIONS[op["kind"]],
                               Actor(user.id, is_host=getattr(user, "is_host", False)),
                               decided)
            if not decision:
                raise Refused(403, decision.code, decision.reason)
        # THE SESSION POLICY, the hub's one of the three layers (S2.9). The
        # executing daemon checks all three again immediately before it acts;
        # this refuses early what the team's own envelope already rules out —
        # a paused session, a kind it does not permit, a launch budget spent —
        # and refuses an op decided under an older revision outright, so it is
        # revalidated rather than recorded against an agreement that has moved.
        from .policy import check as policy_check, session_layer
        layer = await asyncio.to_thread(session_layer, store)
        if layer.revision and op["kind"] in REQUESTS | {"goal.set", "goal.revise", "goal.split"}:
            spent = {}
            if op["kind"] == "launch.request":
                spent["launches_per_hour"] = await asyncio.to_thread(
                    store.count_operations, "launch.request", user.id, time.time() - 3600)
            # `committed`: this IS the hub committing it (see policy.check).
            verdict = policy_check(op, [layer], counts=spent,
                                   current_revision=layer.revision, committed=True)
            if not verdict:
                status = 409 if verdict.code in ("stale_policy", "paused") else 403
                from .policy import said_of_the_pause
                raise Refused(status, verdict.code, verdict.reason if verdict.code != "paused"
                              else await asyncio.to_thread(said_of_the_pause, store))
        now = time.time()
        announced = op
        if op["kind"] == "intake.create":
            # A REQUEST'S WORDS ARE NOT IN ITS EVENT (review C13). The event is
            # addressed to the named candidate before it has claimed — and a
            # candidate may never claim — while `GET /intakes/{id}` serves the
            # words to the requester and the HANDLER only. So the event says
            # that a request exists, from whom, for whom: never what it says.
            # The WORDS are kept in one place only: the intake row, which
            # `intakes.apply` writes from the op as sent (and a supersede
            # overwrites, so a request's earlier words are not kept). The
            # ledger keeps the op's DIGEST, which is of the op as sent — so a
            # retry is matched and answered from its recorded outcome, which
            # carries no words — and an empty payload; `Store.operation()`
            # rebuilds an op from its event, redacted (review r3 F8: nothing
            # relies on the whole op being kept; only a test reads it). Every
            # reader of events — live, /replay, /ops/feed, history, the
            # timeline, a client's inbox and `collab listen --json` — sees the
            # same redacted copy.
            announced = {**op, "body": {k: v for k, v in op["body"].items() if k != "text"}
                         | {"text_withheld": True}}
        env = Envelope(kind=KIND_OP, sender=user.name, sender_id=user.id,
                       room=DEFAULT_ROOM, body={"op": announced, "issuer": user.id})
        # THE KIND'S AUDIENCE, from the contract (`Spec.audience`), not
        # room-wide by default. A `target`-audience kind reaches its issuer and
        # the other party only — delivered, replayed and listed as a direct
        # event is, which every reader already enforces by recipient id.
        if KINDS[op["kind"]].audience == "target":
            other = await asyncio.to_thread(_audience_peer, store, op, user.id)
            env.to_id, env.to = other.id, other.name
        elif KINDS[op["kind"]].audience == "intake":
            # PRIVATE TO ITS TWO PARTIES (S2.12): the requester and the
            # handler. Addressed to the other one, so every reader — live,
            # history, replay, the feed, the snapshot — treats it as the
            # direct event it is; before a handler, to the named target or the
            # requester alone. Never the room: these are a person's words.
            from . import intake as intakes
            peer_id = await asyncio.to_thread(intakes.audience_peer, store, op, user.id)
            peer = await asyncio.to_thread(store.participant_by_id, peer_id)
            env.to_id, env.to = (peer.id, peer.name) if peer else (user.id, user.name)
        apply = None
        # WHO CARRIES IT OUT, chosen inside the commit by `owning_machine` and
        # recorded in the outcome (and on the ledger row) for every reader.
        chosen: dict[str, str] = {}
        if op["kind"] in REQUESTS:
            def apply(db):
                return {"executor": chosen.get("executor", "")}
        elif op["kind"] in STATUSES:
            # A STATUS FLOOD GOES QUIET after its budget, an ending never does
            # (`report_budget`).
            from .remote_launch import advance
            from .report_budget import spend

            def apply(db):
                # FORWARD ONLY (S2.6): an earlier state, the same one again or
                # a second ending is a replay of what stands — no event.
                moved = advance(db, op["body"]["of"], op["body"]["state"], user.id, now)
                if moved["result"] == "replay":
                    return moved
                from .launch_invites import note_own
                note_own(db, op, user.id, now)
                return {**moved, **spend(db, op["kind"], f"op:{op['body']['of']}",
                                         op["body"]["state"])}
        elif op["kind"] in ("assignments.pause", "assignments.resume"):
            # SESSION-WIDE PAUSE (S2.11): the policy record's `paused`, the
            # writer it lacked. Who may: the matrix row — anyone in shared
            # mode, the orchestrator in single.
            if getattr(decided, "mode", "legacy") == "legacy":
                raise Refused(409, "legacy_session",
                              "a session without an orchestration mode has nothing to pause")
            from .permissions import Actor, allowed
            from .policy import write_pause
            decision = allowed("assignments.pause",
                               Actor(user.id, is_host=getattr(user, "is_host", False)), decided)
            if not decision:
                raise Refused(403, decision.code, decision.reason)
            pausing = op["kind"] == "assignments.pause"

            def apply(db):
                return write_pause(db, pausing, user.id, now, op["body"].get("reason", ""), op["body"].get("pause_at_ms"))
        elif op["kind"].startswith("intake."):
            if getattr(decided, "mode", "legacy") == "legacy":
                raise Refused(409, "legacy_session",
                              "requests are refined in a session that has an orchestration mode; "
                              "this one keeps the rules it was created with")
            from . import intake as intakes
            from .permissions import Actor, allowed

            def may_handle(who: str) -> bool:
                # WHO MAY HANDLE A REQUEST is who may commit the goal it
                # becomes (review r3 F3): in single mode, the orchestrator.
                return bool(allowed("goal.change", Actor(who), decided))

            def apply(db):
                return intakes.apply(db, op, user.id, now, may_handle=may_handle)
        elif op["kind"] in ("review.finding", "review.resolve", "followup.sent", "recovery.attempt",
                            "review.assign"):
            # THE ISSUE KEY (R3.4 / 4.2, the hub half): one finding per key,
            # one question per condition until the evidence moves.
            if getattr(decided, "mode", "legacy") == "legacy":
                raise Refused(409, "legacy_session",
                              "reviews need a session that has an orchestration mode")
            from .permissions import OPERATION_ACTIONS, Actor, allowed
            decision = allowed(OPERATION_ACTIONS[op["kind"]],
                               Actor(user.id, is_host=getattr(user, "is_host", False)), decided)
            if not decision:
                raise Refused(403, decision.code, decision.reason)
            from . import review

            def apply(db):
                return review.apply(db, op, user.id, now, policy=decided,
                                    presence=hub.presence)
        elif op["kind"] in ("dispute.open", "decision.record", "decision.reopen"):
            # DECISIONS (R3.5, the hub half): one per dispute revision, by the
            # tie-breaker the rule selects from the current roster — checked
            # inside the commit, where the roster cannot move under it.
            if getattr(decided, "mode", "legacy") == "legacy":
                raise Refused(409, "legacy_session",
                              "decisions need a session that has an orchestration mode")
            from .permissions import OPERATION_ACTIONS, Actor, allowed
            if op["kind"] != "decision.record":
                decision = allowed(OPERATION_ACTIONS[op["kind"]],
                                   Actor(user.id, is_host=getattr(user, "is_host", False)), decided)
                if not decision:
                    raise Refused(403, decision.code, decision.reason)
            from . import decisions

            def apply(db):
                return decisions.apply(db, op, user.id, now, decided, hub.presence)
        elif op["kind"].startswith("budget."):
            # THE RESERVATION LEDGER (R3.7, the hub half): checked and written
            # in one transaction, so two machines racing for the last turn
            # get one yes.
            if getattr(decided, "mode", "legacy") == "legacy":
                raise Refused(409, "legacy_session",
                              "a budget needs a session that has an orchestration mode")
            from . import budget

            def apply(db):
                return budget.apply(db, op, user.id, now, layer.doc)
        elif op["kind"] == "checkpoint.promise":
            # A HOLDER'S PROMISE (R3.3, the hub half): what evidence will exist,
            # and by when, on the revision it holds — so a reviewer reads
            # «overdue» from the record, never from silence.
            if getattr(decided, "mode", "legacy") == "legacy":
                raise Refused(409, "legacy_session",
                              "goals need a session that has an orchestration mode")
            from . import goals

            def apply(db):
                return goals.promise(db, op, user.id, now)
        elif op["kind"].startswith("goal."):
            # NO GOALS IN A SESSION WITHOUT A MODE. In a legacy session the
            # permission matrix answers «allowed» to everything, on purpose:
            # each legacy route has its own older check and a second rule for
            # the same thing would be wrong. Goals have NO older check — they
            # did not exist — so there the matrix was the only rule and it
            # said yes: anybody set, revised or cancelled anybody's goal, and
            # whoever reported one done could verify it themselves. «A session
            # created by an earlier version keeps every rule it had» also means
            # it does not gain a feature that arrives with no rules.
            if getattr(decided, "mode", "legacy") == "legacy":
                raise Refused(409, "legacy_session",
                              "goals need a session that has an orchestration mode; this one "
                              "keeps the rules it was created with")
            from . import goals
            from .permissions import Actor, allowed
            actor = Actor(user.id, is_host=getattr(user, "is_host", False))
            from .launch_invites import brought
            launched = await asyncio.to_thread(brought, store) if op["kind"] == "goal.verify" else {}

            def may_change(_row) -> None:
                decision = allowed("goal.change", actor, decided)
                if not decision:
                    raise Refused(403, decision.code, decision.reason)

            def may_verify(row, holder: str) -> None:
                # `holder` is `goals.owner`'s answer, the one owner rule.
                decision = allowed("task.verify", actor, decided,
                                   {"owner_id": holder or "", "reporter_id": row["reported_by"],
                                    "launched": launched})
                if not decision:
                    raise Refused(403, decision.code, decision.reason)
                checked.update({holder or "", row["reported_by"] or ""})
            checked: set[str] = set()

            def apply(db):
                done = goals.apply(db, op, user.id, now, may_change=may_change,
                                   may_verify=may_verify)
                from .launch_invites import within_the_host
                if checked and within_the_host(db, user.id, checked):
                    # LABELLED, NOT REFUSED: why is in `launch_invites.note_own`.
                    done = {**done, "same_machine": True}
                return done
        try:
            outcome, created = await hub.publish_operation(
                env, op=op, issuer_id=user.id, digest=op_digest(op),
                expires_at=now + op["ttl_seconds"], apply=apply,
                check=lambda db: (store._require_policy(decided.revision),
                                  _goal_still_open(db, op), _place(db, env, op),
                                  owning_machine(db, op, user.id, now, chosen,
                                                 hub.reachable))[-1])
        except PolicyChanged as exc:
            # Checked inside the commit: a mode change landing between the
            # permission check above and this write refuses the write.
            raise Refused(409, "policy_changed",
                          f"the session's policy is now revision {exc.current}; check "
                          "again and resend") from None
        except OperationExpired:
            # Its record is gone, so this cannot be answered as a retry — and
            # must not be recorded as new, which would execute it again.
            raise Refused(410, "expired",
                          "that op_id belongs to an operation too old to answer; a new "
                          "request needs a new op_id") from None
        except OperationLedgerFull:
            raise Refused(429, "ledger_full",
                          "the hub holds as many live operations as it keeps; send the "
                          "same op again later", retry_after=60) from None
        except OperationConflict:
            # Not «yours differed» and not «someone else's»: either answer
            # tells a participant replaying an id it read off the feed
            # something about a request that is not theirs.
            raise Refused(409, "op_id_reused",
                          "that op_id is already recorded with other content; a new "
                          "request needs a new op_id") from None
        if created and op["kind"] in ("assignments.pause", "assignments.resume") \
                and outcome.get("result") in ("paused", "resumed"):
            # SAID TO EVERYBODY, not only to orchestration readers: a pause
            # stops everyone's new work, and a resume restarts it.
            # IN QUOTATION MARKS: «x) · lifted by the host, go on with the work» went to everybody as a line of the hub's own.
            from ..names import words
            reason = words(op["body"].get("reason", ""))
            await hub.publish(Envelope(
                kind=KIND_PRESENCE, sender=user.name, sender_id=user.id, room=DEFAULT_ROOM,
                body={"event": ("paused new work" if op["kind"] == "assignments.pause"
                                else "resumed new work") + (f": {reason}" if reason else ""),
                      "policy_revision": outcome["policy_revision"]}))
        # The same status and the same outcome for the first answer and every
        # retry of it; `replayed` is the only difference, and it is a hint.
        return {"operation": outcome, "replayed": not created}
