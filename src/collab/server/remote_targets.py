"""«Which targets may I name on your machine?», asked of a member's listener and answered to whoever asked (S2.7, A6).

A remote request names its target in advance: the session it is to be delivered to. Whoever sent one had to guess that name,
and learnt it from the refusal of a request that had guessed wrong. So the name can be asked for. NOTHING ELSE CHANGES: the
sender still names the target, the receiver still reviews the request and approves it with their key, and an answer here
permits nothing.

WHO MAY ASK: a member of a session in which that machine's owner lets others start agents WITH NO QUESTION EACH TIME
(`remote_launch_grants`, mode `allow`, by their enrolled key), whom the session's own policy lets ask for a launch. In mode `ask` nobody is trusted beforehand, and nobody is
told. Asked here so that no listener is bothered in vain, and again by the listener itself, which has the last word: its
machine's own setting (`client/remote_targets.py`).

ONE REFUSAL FOR EVERYTHING ELSE, in the same words: no such member, not trusted, nobody there, a listener that does not know
the question, one that says no, no answer in time. Which of them it was would say more than the asker is entitled to.

THE HUB KEEPS NOTHING OF IT. The question goes to the open feeds of that one member as an event of a name of its own (`ask`),
with no number: it is in no history and moves no reader's place, and a listener that does not know it passes over it. The
answer is handed to the read that waits for it and is gone.
"""
from __future__ import annotations

import asyncio
import json
import secrets
import sqlite3
import time
from typing import Any

from fastapi import Request

#: How long the listener has for its answer. It asks this hub for its owner's yes, three seconds at most, and reads two files.
ANSWERS_WITHIN = 6.0
#: Questions a member may ask in a minute, and that may be put to one member in it: a person asks once and then writes.
ASKS_PER_MINUTE, ASKED_PER_MINUTE = 6, 12
#: Questions open at once in the whole session. Each is a waiting request and some hundred bytes.
OPEN = 32
#: Bytes of an answer: `remote_requests.MAX_TARGET_NAMES` names of 200 characters.
BYTES = 2048

NOT_TOLD = ("that member's machine tells no target names here: ask them which one to name. A request that names another is refused when they "
            "review it, and they are told then which name to give you")


def _trusts(db: sqlite3.Connection, asker: str, of: str) -> bool:
    """Does the owner of the machine that `of` is on let members start agents there without being asked each time?"""
    from .remote_launch_grants import owner_of
    if asker == of or db.execute("SELECT 1 FROM participants WHERE id=? AND revoked=0", (asker,)).fetchone() is None:
        return False
    row = db.execute("SELECT meta FROM participants WHERE id=? AND revoked=0", (of,)).fetchone()
    try:
        meta = json.loads(row["meta"] or "{}") if row is not None else {}
    except ValueError:
        return False
    machine = meta.get("machine_id") if isinstance(meta, dict) else None
    if not isinstance(machine, str) or not machine:
        return False
    owner = owner_of(db, machine)
    return bool(owner) and db.execute("SELECT 1 FROM remote_launch_grants WHERE participant_id=? AND machine_id=? AND mode='allow'",
                                      (owner, machine)).fetchone() is not None


def install(app: Any, hub: Any, store: Any, require: Any) -> None:
    from ..config import remote_delivery_enabled
    from ..protocol import EXT_PREFIX
    from ..remote_requests import MAX_TARGET_NAMES, target_names
    from .auth import RateLimiter
    from .operations import Refused, read_body
    from .permissions import OPERATION_ACTIONS, Actor, allowed
    from .policy import narrowest, session_layer
    path = f"{EXT_PREFIX}/remote-targets"
    asks, asked = RateLimiter(limit=ASKS_PER_MINUTE, window=60), RateLimiter(limit=ASKED_PER_MINUTE, window=60)
    #: Question id → (who was asked, where the answer is waited for).
    waiting: dict[str, tuple[str, asyncio.Future]] = {}

    def trusts(asker: str, of: str) -> bool:
        # AND WHOM THE SESSION LETS ASK FOR A LAUNCH: with one orchestrator it is that one alone, and a member who was refused
        # the launch was told the name. Not so in a pause, which ends in a while and takes nobody's trust. Before the lock,
        # which `policy` takes too; and not by `launch_invites._allowed_by`, which knows no session of an earlier version.
        policy = store.policy()
        if not allowed(OPERATION_ACTIONS["launch.request"], Actor(asker), policy):
            return False
        if policy.mode != "legacy":
            env = narrowest(session_layer(store))
            if not env["agents_from_other_machines"] or env["kinds"] is not None and "launch.request" not in env["kinds"]:
                return False
        with store._lock:
            return _trusts(store._db, asker, of)

    @app.get(path, tags=["collab"])
    async def names(request: Request, to: str = "") -> dict[str, Any]:
        """The names a remote request to member `to` may be aimed at, from that member's own listener."""
        user = require(request)
        if not asks.allow(user.id):
            wait = asks.retry_after(user.id) or 60
            raise Refused(429, "rate_limited", f"ask again in {wait} s", retry_after=wait)
        no = Refused(409, "targets_not_told", NOT_TOLD)
        to = to[:200]
        if not remote_delivery_enabled() or len(waiting) >= OPEN or not await asyncio.to_thread(trusts, user.id, to) or not asked.allow(to):
            raise no
        question = "tq_" + secrets.token_hex(12)
        answer: asyncio.Future = asyncio.get_running_loop().create_future()
        waiting[question] = (to, answer)
        try:
            if not await hub.ask(to, {"what": "remote-targets", "id": question, "by": user.id}):
                raise no
            found = await asyncio.wait_for(answer, ANSWERS_WITHIN)
        except asyncio.TimeoutError:
            raise no from None
        finally:
            waiting.pop(question, None)
        # TAKEN BACK MEANWHILE, or whoever asked was removed: then this answer is nobody's.
        if found is None or not await asyncio.to_thread(trusts, user.id, to):
            raise no
        return {"to": to, "targets": found}

    @app.post(path + "/{question}", tags=["collab"])
    async def answered(request: Request, question: str) -> dict[str, Any]:
        """The answer of the one member that was asked: the names, or null for «not told»."""
        user = require(request)
        raw = await read_body(request, limit=BYTES)
        found = target_names(raw.get("targets")) if isinstance(raw, dict) else None
        if not isinstance(raw, dict) or set(raw) != {"targets"} or found is None and raw["targets"] is not None:
            raise Refused(400, "invalid_targets", f"targets is null, or at most {MAX_TARGET_NAMES} names")
        to, answer = waiting.get(question[:64], ("", None))
        if answer is None or to != user.id or answer.done():
            raise Refused(404, "unknown_question", "nobody waits for this answer")
        answer.set_result(found)
        return {"taken": True}


__all__ = ["ANSWERS_WITHIN", "ASKED_PER_MINUTE", "ASKS_PER_MINUTE", "BYTES", "NOT_TOLD", "install"]
