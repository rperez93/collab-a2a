"""A participant daemon's half of a launch or wake: hand it to the station, report back.

The hub records `launch.request` and `wake.request` and delivers them, as op
events, to participants that advertised orchestration. It executes nothing. On
the machine that owns the request, the ISSUER's own daemon — exactly one
process, so the status is reported once — forwards the operation to this
user's station over its private socket, and submits the resulting
`launch.status` / `wake.status` with its own token.

The station decides; this only carries. It never starts the station either: a
daemon has no terminal to hand it, and a station started without one could
launch nothing. No station running is reported as `unavailable`.

REPLAYS ARE EXPECTED. A reconnecting feed replays op events, so the same
operation reaches this code again. The station answers a repeated op_id from
its journal without acting; the status op_id is DERIVED from the request's, so
the hub answers the repeated status from its ledger; and the brief, the one
thing that is not naturally idempotent, is sent at most once per request,
remembered in `station-briefs.json`.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: Request op_ids whose brief was delivered, kept per participant. A request
#: lives at most `orchestration_schema.TTL_MAX`; 512 is far past what one
#: participant issues in that time.
MAX_BRIEFS = 512

STATUS_OF = {"launch.request": "launch.status", "wake.request": "wake.status"}


def status_op_id(request_op_id: str) -> str:
    """The same status op_id for the same request, from any retry or replay."""
    return "op_" + hashlib.sha256(f"status:{request_op_id}".encode()).hexdigest()[:32]


def status_operation(op: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    from .. import orchestration_schema as schema
    body: dict[str, Any] = {"of": op["op_id"], "state": result.get("state") or "failed"}
    if body["state"] not in schema.LAUNCH_STATES:
        body["state"] = "failed"
    if result.get("participant_id"):
        body["participant"] = str(result["participant_id"])
    if result.get("class") in schema.ERROR_CLASSES:
        body["class"] = result["class"]
    if result.get("detail"):
        body["detail"] = str(result["detail"])[:200]
    return schema.validate({"op_id": status_op_id(op["op_id"]), "kind": STATUS_OF[op["kind"]],
                            "session": op["session"], "body": body}, enabled_only=True)


def _briefs_path(profile) -> Path:
    return Path(profile.dir) / "station-briefs.json"


def _briefed(profile) -> list[str]:
    try:
        data = json.loads(_briefs_path(profile).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [x for x in data if isinstance(x, str)] if isinstance(data, list) else []


def _remember_brief(profile, op_id: str) -> None:
    from ..atomic import discard, scratch
    done = [x for x in _briefed(profile) if x != op_id][-(MAX_BRIEFS - 1):] + [op_id]
    path = _briefs_path(profile)
    tmp = scratch(path)
    try:
        tmp.write_text(json.dumps(done))
        tmp.chmod(0o600)
        tmp.replace(path)
    finally:
        discard(tmp)


def forward(profile, op: dict[str, Any], issuer: str) -> dict[str, Any] | None:
    """Forward one request this participant issued; report its status. Never raises.

    Returns the station's result, or None when this daemon is not the one to
    act (another participant issued it, or it is not a request).
    """
    from .. import orchestration_schema as schema
    from ..protocol import KIND_CHAT, Envelope
    from .hub_client import HubClient, HubError
    from .station_ipc import StationClient, StationError, StationNotRunning, StationRefused
    if not isinstance(op, dict) or op.get("kind") not in STATUS_OF:
        return None
    if not profile.participant_id or issuer != profile.participant_id:
        return None
    try:
        op = schema.validate(op, enabled_only=True)
    except schema.Invalid:
        return None
    if op["session"] != profile.session_id:
        return None
    try:
        result = StationClient.connect(profile.session_id).execute(op, issuer_id=issuer)
    except StationNotRunning:
        result = {"op_id": op["op_id"], "state": "unavailable", "class": "other",
                  "detail": "no station is running on this machine"}
    except StationRefused as exc:
        result = {"op_id": op["op_id"], "state": "failed", "class": "denied", "detail": str(exc)}
    except (StationError, OSError) as exc:
        result = {"op_id": op["op_id"], "state": "uncertain", "class": "other",
                  "detail": f"the station did not answer ({type(exc).__name__})"}
    try:
        status = status_operation(op, result)
        with HubClient(profile.url, profile.token) as hub:
            with contextlib.suppress(HubError):
                hub.submit_op(status)
            brief = op["body"].get("brief") or ""
            target = result.get("participant_id") or ""
            if (brief and target and result.get("state") == "joined"
                    and op["op_id"] not in _briefed(profile)):
                # As a direct message, so the target's existing waker types
                # its one pointer line. No new typing code anywhere.
                hub.send(Envelope(kind=KIND_CHAT, text=brief, sender=profile.name,
                                  to=result.get("name") or None, to_id=target))
                _remember_brief(profile, op["op_id"])
    except (HubError, OSError, ValueError) as exc:
        logger.warning("reporting %s failed (%s)", op["kind"], type(exc).__name__)
    return result
