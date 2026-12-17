"""Changing the session's mode or policy: a human act, proved, never asserted.

4.3: «A participant token proves participation. It does not identify a human
gesture.» So a mode or policy change is two steps, bound to one exact operation:

1. `POST /ext/collab/v1/policy/prepare` with the `mode.set` or `policy.set`
   operation. The hub checks it (shape, revision, who may ask) and opens a
   strong-approval request ADDRESSED TO THE CALLER, carrying that operation and
   its `orchestration_schema.digest`. Nothing changes yet.
2. The caller's human approves on the existing strong-approval surface —
   Windows Hello, or a passkey — through the approval routes that already
   exist (`/approval/requests/{id}/challenge`, then `/approve`). Only a gesture
   with that participant's enrolled key produces a receipt.
3. `POST /ext/collab/v1/policy` with the same operation, the request id and
   the receipt. The hub rebuilds the approval digest from the operation it is
   handed and `consume`s the receipt against it: a receipt for any other
   operation — a different mode, another revision, a changed limit — does not
   match and is refused. Only then is a new policy revision written, checked
   against the expected revision inside the write's own transaction.

WHERE THERE IS NO SURFACE — a headless Linux box, WSL without the Windows
Hello bridge, a participant that never enrolled a key — the prepare step
refuses with `no_approval_surface` and says what is missing. Never a terminal
prompt and never a flag: either would be a way to type «I am a human» that a
script can type too.

«The human who set the mode» (single mode's rule) is the participant whose key
approved it, recorded as `set_by` on the revision it wrote.

The initial mode of a NEW session is not one of these: it is the creating
machine's `orchestration_mode` setting, applied by `create_session` before
anybody else can join.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import Request

from ..orchestration_schema import Invalid, digest as op_digest, validate
from ..protocol import DEFAULT_ROOM, EXT_PREFIX, KIND_PRESENCE, Envelope
from .operations import Refused, read_body
from .permissions import Actor, allowed
from .policy import DEFAULT_SESSION_POLICY, validate_layer
from .store import PolicyChanged

KINDS = ("mode.set", "policy.set")

#: The two bodies are small: a mode, an orchestrator, a policy record whose
#: largest part is 128 excluded paths of at most 300 bytes. 64 KiB is twice
#: that, and is the approval store's own cap on what it will hash and show.
MAX_POLICY_BODY = 64 * 1024


def _token(request: Request) -> str:
    scheme, _, token = (request.headers.get("authorization") or "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def _checked(op_raw: Any, session_id: str, store, user) -> tuple[dict[str, Any], Any]:
    """The operation, cleaned and judged admissible to ASK for; or `Refused`."""
    try:
        op = validate(op_raw)
    except Invalid as exc:
        raise Refused(400, exc.code, exc.detail) from None
    if op["kind"] not in KINDS:
        raise Refused(400, "wrong_kind", "this route changes the mode or the policy only")
    if op["session"] != session_id:
        raise Refused(400, "wrong_session", f"this hub serves {session_id}")
    current = store.policy()
    if op["expected_revision"] != current.revision:
        raise Refused(409, "stale_policy",
                      f"the policy is at revision {current.revision}; decide against that one")
    if op["kind"] == "mode.set":
        body = op["body"]
        if body["mode"] == "single":
            target = store.participant_by_id(body.get("orchestrator") or "")
            if target is None or target.revoked:
                raise Refused(400, "unknown_orchestrator",
                              "single-orchestrator mode names a participant in the session")
        elif body.get("orchestrator"):
            raise Refused(400, "unexpected_orchestrator", "shared mode has no orchestrator")
    else:
        try:
            validate_layer({k: v for k, v in op["body"].items()})
        except Invalid as exc:
            raise Refused(400, exc.code, f"not a policy this build can apply: {exc.detail}") from None
    # WHO MAY ASK, judged as though the gesture will be given: the approval
    # proves a human, and this decides which humans may change it at all.
    # A legacy session is upgraded by the host's human — the one person who
    # held authority over it under the rules it was created with.
    actor = Actor(user.id, is_host=user.is_host, human=True)
    if current.mode == "legacy":
        if not user.is_host:
            raise Refused(403, "human_required",
                          "a session from before this build is upgraded by its host's human")
    else:
        decision = allowed("policy.change", actor, current)
        if not decision:
            raise Refused(403, decision.code, decision.reason)
    return op, current


def _approval_operation(op: dict[str, Any], session_id: str) -> dict[str, Any]:
    """What the human is shown and approves: the exact operation, its digest,
    and plain words for which revision it replaces."""
    return {"subject": op["kind"], "destination": f"session {session_id} policy",
            "authority": f"replaces policy revision {op['expected_revision']}",
            "payload": {"op": op, "op_digest": op_digest(op)}}


def install(app, hub, store, session_id: str, require) -> None:

    @app.post(f"{EXT_PREFIX}/policy/prepare", tags=["collab"])
    async def prepare(request: Request) -> dict[str, Any]:
        user = require(request)
        raw = await read_body(request, limit=MAX_POLICY_BODY)
        op, _ = await asyncio.to_thread(_checked, (raw or {}).get("op") if isinstance(raw, dict) else None,
                                        session_id, store, user)
        core = app.state.approvals
        token = _token(request)
        keys = await asyncio.to_thread(core.keys, token)
        if not keys:
            raise Refused(409, "no_approval_surface", (
                "no strong-approval key is enrolled for this participant, so no human gesture "
                "can confirm this change. Enrol one with `collab consent enrol` on a machine "
                "with Windows Hello or a passkey; a headless Linux session, or WSL without the "
                "Windows Hello bridge, has none"))
        from .approval_store import Rejected
        try:
            made = await asyncio.to_thread(core.create_request, token, target_id=user.id,
                                           operation=_approval_operation(op, session_id))
        except Rejected as exc:
            raise Refused(exc.status, exc.code) from None
        return {"request_id": made["request_id"], "approval_digest": made["digest"],
                "op_digest": op_digest(op), "expires_at": made["expires_at"],
                "next": "approve it on your strong-approval surface, then POST "
                        f"{EXT_PREFIX}/policy with the op, the request_id and the receipt"}

    @app.post(f"{EXT_PREFIX}/policy", tags=["collab"])
    async def commit(request: Request) -> dict[str, Any]:
        user = require(request)
        raw = await read_body(request, limit=MAX_POLICY_BODY)
        if not isinstance(raw, dict) or not isinstance(raw.get("approval_request_id"), str) \
                or not isinstance(raw.get("receipt"), str):
            raise Refused(400, "missing_field", "op, approval_request_id and receipt")
        op, current = await asyncio.to_thread(_checked, raw.get("op"), session_id, store, user)
        from . import approval_challenge as challenges
        from .approval_store import Rejected
        # THE BINDING: the approval digest is rebuilt from the operation in
        # THIS request, exactly as `create_request` built it. A receipt
        # approved for anything else — another mode, another revision — has a
        # different digest, and `consume` refuses it.
        review = challenges.review({**_approval_operation(op, session_id), "api_version": 1,
                                    "session_id": session_id, "requester_id": user.id,
                                    "target_id": user.id})
        try:
            await asyncio.to_thread(app.state.approvals.consume, _token(request),
                                    raw["approval_request_id"], receipt=raw["receipt"],
                                    digest=review.digest)
        except Rejected as exc:
            raise Refused(exc.status, exc.code,
                          "the approval does not cover this exact change") from None
        body = op["body"]
        if op["kind"] == "mode.set":
            mode, orchestrator = body["mode"], body.get("orchestrator") or ""
            policy_doc = (current.extra.get("policy") if isinstance(current.extra, dict) else None) \
                or DEFAULT_SESSION_POLICY
            policy_doc = {**policy_doc, "permissions_profile": f"{mode}-v1"}
        else:
            mode = current.mode if current.mode != "legacy" else "shared"
            orchestrator = current.orchestrator_id
            # A PATCH OF THE CURRENT RECORD, never of the defaults. Built on
            # the defaults, a change to one field quietly reset every other:
            # a paused session came back unpaused (`paused` is not a field of
            # policy.set — pausing is its own operation) and narrowed limits
            # came back wide. Only what the operation names changes.
            base = (current.extra.get("policy") if isinstance(current.extra, dict) else None) \
                or DEFAULT_SESSION_POLICY
            policy_doc = validate_layer({**base, **body})
        try:
            written = await asyncio.to_thread(
                store.set_policy, mode, orchestrator_id=orchestrator, set_by=user.id,
                body={"policy": policy_doc,
                      "approved": {"request_id": raw["approval_request_id"],
                                   "op_id": op["op_id"], "op_digest": op_digest(op)}},
                expected_revision=op["expected_revision"])
        except ValueError:
            # The revision moved after the receipt was consumed. The approval
            # is spent, deliberately: it approved a change to the revision it
            # named, and that revision is gone.
            raise Refused(409, "stale_policy",
                          "the policy changed while this was being approved; decide again") from None
        await hub.publish(Envelope(
            kind=KIND_PRESENCE, sender=user.name, sender_id=user.id, room=DEFAULT_ROOM,
            body={"event": f"set the session to {written.mode} mode (policy revision "
                           f"{written.revision})" if op["kind"] == "mode.set"
                  else f"changed the session policy (revision {written.revision})",
                  "policy_revision": written.revision}))
        return {"policy": {"revision": written.revision, "mode": written.mode,
                           "orchestrator_id": written.orchestrator_id,
                           "set_by": written.set_by}}

    @app.get(f"{EXT_PREFIX}/policy", tags=["collab"])
    async def current(request: Request) -> dict[str, Any]:
        """The current revision, for a daemon to check queued work against."""
        require(request)
        policy = await asyncio.to_thread(store.policy)
        return {"revision": policy.revision, "mode": policy.mode,
                "orchestrator_id": policy.orchestrator_id, "set_by": policy.set_by,
                "set_at": policy.set_at,
                "policy": (policy.extra.get("policy") if isinstance(policy.extra, dict)
                           else None)}


__all__ = ["install", "PolicyChanged"]
