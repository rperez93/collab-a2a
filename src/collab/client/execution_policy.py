"""S2.9, the executing side: check every layer immediately before acting.

The hub checks the SESSION policy when it records an operation
(`server/policy.py`). State moves between that moment and the moment a
station acts on it — consent withdrawn, a pause, a narrower local limit — so
the station checks again, all three layers at once, narrowest winning:

1. **session policy** — what the team agreed. The hub's record, carried to the
   station with the operation by the forwarding daemon (from its snapshot) or
   by the CLI. It can only NARROW: `narrowest` takes the smaller of everything,
   so a layer that arrived from elsewhere cannot widen what this machine allows.
2. **participant consent** — what THIS participant accepts. Kept locally, in
   the participant's own `policy-consent.json` (0600), set by its own human;
   withdrawing consent is `{"kinds": []}`.
3. **local authority** — what this machine permits, from this machine's own
   settings: `launch_profiles`, `team`, `delegation_max_children`, and a local
   pause (`policy-local.json` beside the station's journal).

Each layer is validated with `policy.validate_layer` — the same shape the hub
uses — and the decision is `policy.check`, a pure function, so both sides
compute the same answer from the same facts. A layer that cannot be read is a
refusal, never «no restriction»: a consent file a person wrote and this code
could not parse must not be read as consent to everything.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from ..private_dirs import private_folder

CONSENT = "policy-consent.json"
LOCAL = "policy-local.json"

#: The window `launches_per_hour` counts over.
HOUR = 3600.0


class LayerUnreadable(ValueError):
    """A layer exists and is not valid: refuse rather than assume."""


def _load(path: Path, name: str) -> dict[str, Any]:
    from ..server.policy import validate_layer
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise LayerUnreadable(f"{name} cannot be read ({type(exc).__name__})") from exc
    try:
        return validate_layer(json.loads(raw), name)
    except ValueError as exc:
        raise LayerUnreadable(f"{name} is not a valid policy layer: {exc}") from exc


def _save(path: Path, doc: dict[str, Any], name: str) -> dict[str, Any]:
    from ..atomic import discard, scratch
    from ..server.policy import validate_layer
    clean = validate_layer(doc, name)
    private_folder(path.parent)
    tmp = scratch(path)
    try:
        tmp.write_text(json.dumps(clean))
        tmp.chmod(0o600)
        tmp.replace(path)
    finally:
        discard(tmp)
    return clean


def consent_layer(profile_dir: Path | str):
    """This participant's consent, as a `policy.Layer`."""
    from ..server.policy import Layer
    return Layer("participant consent", _load(Path(profile_dir) / CONSENT, "participant consent"))


def set_consent(profile_dir: Path | str, doc: dict[str, Any]) -> dict[str, Any]:
    return _save(Path(profile_dir) / CONSENT, doc, "participant consent")


def local_layer(station_dir: Path | str):
    """What this machine permits, from its own settings and local pause."""
    from ..runtime_settings import get
    from ..server.policy import LIMITS, Layer
    doc = dict(_load(Path(station_dir) / LOCAL, "local authority"))
    children = get("delegation_max_children")
    if children:
        limits = dict(doc.get("limits") or {})
        limits["children_per_agent"] = min(int(children), LIMITS["children_per_agent"],
                                           int(limits.get("children_per_agent", children)))
        doc["limits"] = limits
    return Layer("local authority", doc)


def set_local(station_dir: Path | str, doc: dict[str, Any]) -> dict[str, Any]:
    return _save(Path(station_dir) / LOCAL, doc, "local authority")


def session_layer(policy: dict[str, Any] | None):
    """The session policy as forwarded: `{"revision", "doc"}`, `{"legacy": true}`
    for a session established to have no envelope, or `{"unreadable": why}`.

    ABSENT IS NOT LEGACY (review P1). None — no field handed over — is
    refused as unreadable: «no envelope» must be said, by the one function
    that has established it (`station_forward.session_policy`), so a caller
    that drops the field cannot switch the session layer off.
    """
    from ..server.policy import Layer, validate_layer
    if policy is None or not isinstance(policy, dict):
        raise LayerUnreadable("no session policy was handed to the station with this request")
    if policy.get("legacy") is True and set(policy) == {"legacy"}:
        return None, None
    if policy.get("unreadable"):
        # Could not be found out (review F1): a refusal, never «no envelope».
        raise LayerUnreadable(str(policy["unreadable"])[:160])
    if "doc" not in policy or "revision" not in policy:
        # Neither exact legacy nor a record: `{}`, `{"legacy": 1}` or legacy
        # with extra keys would otherwise read as an EMPTY document at
        # revision 0 — legacy by malformation, which P1 exists to forbid.
        raise LayerUnreadable("the session policy handed over is neither a record nor legacy")
    try:
        doc = validate_layer(policy.get("doc") or {}, "session policy")
        revision = int(policy.get("revision") or 0)
    except (ValueError, TypeError) as exc:
        raise LayerUnreadable(f"the session policy is not valid: {exc}") from exc
    return Layer("session policy", doc, revision), revision


def launches_this_hour(journal, *, now: float | None = None) -> int:
    """Launches whose EFFECT began in the last hour: an entry whose receipt
    names the terminal it opened on (`backend`) or the window it opened.
    Refusals and «already running» answers started nothing and do not count.

    Reads the journal's rows through its own `_in`: the journal has no public
    «since» query yet (asked of the hub lane, which owns the file).
    """
    now = time.time() if now is None else now
    count = 0
    for entry in journal._in("submitted", "acknowledged", "failed", "uncertain"):
        receipt = entry.receipt or {}
        if entry.created_at >= now - HOUR and ("backend" in receipt or "window" in receipt):
            count += 1
    return count


def limits_now(*, station_dir: Path | str, session_policy: dict[str, Any] | None = None) -> dict[str, int]:
    """The limits in force for an agent launched here: of the session's policy and this machine's, the narrowest. {} where
    a layer cannot be read, and then nothing is launched either (`check_dispatch`)."""
    from ..server.policy import narrowest
    try:
        session, _ = session_layer(session_policy)
        return dict(narrowest(*([session] if session is not None else []), local_layer(station_dir))["limits"])
    except LayerUnreadable:
        return {}


def check_dispatch(op: dict[str, Any], *, profile_dir: Path | str | None, station_dir: Path | str,
                   session_policy: dict[str, Any] | None = None, journal: Any = None,
                   launches: int | None = None, repository: str = ""):
    """The three-layer verdict for this operation, now. Never raises."""
    from ..server.policy import Verdict, check
    try:
        layers = []
        session, revision = session_layer(session_policy)
        if session is not None:
            layers.append(session)
        if profile_dir is not None:
            layers.append(consent_layer(profile_dir))
        layers.append(local_layer(station_dir))
    except LayerUnreadable as exc:
        return Verdict(False, "layer_unreadable", str(exc)[:200])
    counts = {}
    if op.get("kind") == "launch.request":
        if launches is not None:
            counts["launches_per_hour"] = launches
        elif journal is not None:
            counts["launches_per_hour"] = launches_this_hour(journal)
    return check(op, layers, counts=counts, repository=repository, current_revision=revision)
