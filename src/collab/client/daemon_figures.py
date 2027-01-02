"""Three things the dashboard reads from the daemon's `status.json`.

`pending_for_you` — what is waiting on THIS participant's human: skill requests
(ordinary and strong) addressed to it, and remote prompts or goals waiting for
receiver consent. `tunnel` — for a host, whether its public address is up, as
`hub.json` says and how old that is. `providers` — the conversation worker's
last provider failure, by class, and when.

ALL LOCAL. The status line and the dashboard read `status.json` and never the
network, so nothing here makes a network call: skill requests are read from the
local inbox through the same parser `collab skills requests` uses, remote
offers from the receiver's own private queue, the tunnel from `hub.json`, the
worker from `worker.db`. Each is cheap, and the daemon also rate-limits the
first, the only one that reads hundreds of rows.

Content-free where it can be: a request is its kind, id, who asked, when, when
it expires and its state — never the arguments or the prompt.
"""
from __future__ import annotations

import shutil
import time
from calendar import timegm
from pathlib import Path
from typing import Any

#: How many recent events are searched for skill requests: the same window
#: `collab skills requests` reads from the hub.
SKILL_WINDOW = 500

#: How long an answered request is still shown, with its answer, before it
#: leaves the strip: long enough to see that it was handled.
ANSWERED_FOR = 600.0

#: Remote offer states that still need the human; the rest are answers.
_OFFER_WAITING = ("pending", "approving")


def _epoch(ts: Any) -> float | None:
    try:
        return float(timegm(time.strptime(str(ts), "%Y-%m-%dT%H:%M:%SZ")))
    except (ValueError, TypeError, OverflowError):
        return None


#: What `_skill_requests` looks at: the requests, and the answers of both strengths (`strong_skill_response` has the second in it).
_OF_SKILLS = ("skill_request", "skill_response")


class _LocalHistory:
    """`client.history(limit)` answered by what was read already."""

    def __init__(self, events: list) -> None:
        self.events = events

    def history(self, limit: int = SKILL_WINDOW) -> list:
        return self.events


def pending_for_you(profile: Any, inbox: Any, *, now: float | None = None) -> list[dict[str, Any]]:
    """Requests waiting for this participant's human, and recently answered ones."""
    now = time.time() if now is None else now
    out: list[dict[str, Any]] = []
    try:
        # NOT FROM `cli`, which has the same names: it is 1.4 MiB for good (`skill_requests`).
        from ..skill_requests import SKILL_REQUEST_TTL, _skill_requests
        # NOT ALL FIVE HUNDRED: they were read and made into events, twice and both at once, for every status that is written, and nearly none has to do with a
        # skill: 1.3 MiB of small objects and 10 ms of processor every three seconds, and a listener keeps the room for the most it ever needed.
        events = inbox.holding(_OF_SKILLS, SKILL_WINDOW)
        asked = {env.seq: _epoch(env.ts) for env in events}
        for item in _skill_requests(_LocalHistory(events), profile):
            at = asked.get(item.get("seq"))
            state = item.get("state", "pending")
            if state not in ("pending", "throttled") and (at is None or now - at > ANSWERED_FOR):
                continue
            row = {"kind": "skill_request", "id": item["id"], "from": item.get("from", ""),
                   "asked_at": at, "state": state, "strength": item.get("strength", "ordinary")}
            if at is not None:
                row["expires_at"] = at + SKILL_REQUEST_TTL
            out.append(row)
    except Exception:                                         # noqa: BLE001
        pass
    try:
        from ..remote_requests import Inbox as Offers
        offers = Offers(profile.dir)
        if offers.path.exists():
            # NOT BY THIS MACHINE'S CLOCK: read with it, every status let what still waited expire on one that is ahead (`hub_time`).
            for offer in offers.list():
                state = str(offer.get("state") or "")
                updated = float(offer.get("created_at") or 0)
                if state not in _OFFER_WAITING and now - updated > ANSWERED_FOR:
                    continue
                out.append({"kind": f"remote_{offer.get('kind') or 'request'}",
                            "id": str(offer.get("id") or ""), "from": str(offer.get("sender_id") or ""),
                            "asked_at": offer.get("created_at"), "expires_at": offer.get("expires_at"),
                            "state": "pending" if state in _OFFER_WAITING else state})
    except Exception:                                         # noqa: BLE001
        pass
    return out[:32]


def _no_ngrok() -> bool:
    """As `launch_cli.public_line`, by which the plan was made, asks."""
    return shutil.which("ngrok") is None


def tunnel(profile: Any, *, now: float | None = None) -> dict[str, Any] | None:
    """A host's public address as `hub.json` records it; None for a guest."""
    if not getattr(profile, "is_host", False):
        return None
    now = time.time() if now is None else now
    path = Path(profile.dir) / "hub.json"
    try:
        from ..server.session import HubConfig
        cfg = HubConfig.load(profile.session_id, profile.home)
        age = now - path.stat().st_mtime
    except (OSError, ValueError, TypeError):
        return {"state": "unknown", "age": None}
    if cfg is None:
        return {"state": "unknown", "age": None}
    # WHAT NOBODY ASKED FOR HAS NOT FAILED. Without ngrok on the machine the plan says «none – this session stays on this machine», the hub
    # tries all the same, and HEALTH said «tunnel (proxy): failed» and «public route: UNREACHABLE» on a new person's first
    # screen (2026-12-27). Not where somebody named an address (`--domain`), or where links to one are out: those are missed.
    # AN ADDRESS THAT IS NOT A TUNNEL'S: its owner leads one here by means of their own, and members were told it.
    address = bool(cfg.public_url or cfg.fixed_url)
    never = bool(cfg.tunnel_error) and not address and cfg.domain_from != "flag" and not cfg.root_published and _no_ngrok()
    if cfg.no_tunnel or never or cfg.tunnel in ("", "none"):
        state = "none"
    elif cfg.tunnel_error:
        state = "error"
    elif cfg.public_url:
        state = "up"
    else:
        state = "absent"
    row = {"state": state, "kind": "none" if never else cfg.tunnel or "none", "age": round(age, 1), **({"why": "no_ngrok"} if never else {}),
           **({"address": True} if address else {})}
    if state == "error":
        # The class, never ngrok's own words: they can carry the address.
        row["error"] = str(cfg.tunnel_error).split(":", 1)[0][:40]
    return row


def providers(profile: Any) -> dict[str, Any]:
    """The conversation worker's provider health: last failure class and when."""
    path = Path(profile.dir) / "worker.db"
    if not path.exists():
        return {"worker": None}
    try:
        from ..worker import Store
        state = Store(profile.dir).status()
    except Exception:                                         # noqa: BLE001
        return {"worker": {"state": "unknown"}}
    config = state.get("config") or {}
    error = str(state.get("error") or "")
    worker = {"agent": config.get("agent") or "", "enabled": bool(config.get("enabled")),
              "held": bool(state.get("held")), "state": "ok"}
    if not worker["enabled"] and not worker["held"]:
        # NOTHING THAT IS OFF IS FAILING. For a person at a terminal, who is no coding agent, a worker was never set up, and why stands in its
        # file as an error for whoever asks (`collab worker status`). Taken for a failure it was the first thing that a new person was
        # told to act on: «worker failing; messages wait for it» (a clean machine, 2026-12-27).
        return {"worker": {**worker, "state": "off"} if config else None}
    if state.get("held"):
        worker["state"] = "held"
    elif error:
        worker["state"] = "failing"
        worker["error_class"] = _class_of(error)
        worker["retry_at"] = state.get("retry_at") or None
    worker["failures"] = int(state.get("failures") or 0)
    # W1: who reads peer messages now. «direct» while a failing worker has
    # released the inbox — the dashboard says «worker failing; messages
    # delivered directly», so a person is not told messages are handled.
    failures = worker["failures"]
    if state.get("released"):
        worker["delivery"] = "direct"
        worker["said"] = "worker failing; messages delivered directly"
    elif failures >= 1 and (config or {}).get("enabled"):
        # One failed turn: messages ADDRESSED to the agent already go to it
        # directly; the room's chatter waits for the worker a little longer.
        worker["delivery"] = "direct_to_you"
        worker["said"] = "worker failing; messages to you delivered directly"
    else:
        worker["delivery"] = "worker"
    worker["last_progress"] = state.get("last_progress") or None
    return {"worker": worker}


def _class_of(error: str) -> str:
    """The class in a worker error, never its text (`(rate limit)` and the like)."""
    for name in ("rate limit", "auth", "model", "network", "requires a model", "awaiting delivery"):
        if name in error:
            return name.replace(" ", "_")
    return "other"
