"""Which skill requests wait for this participant, and what became of each.

A MODULE OF ITS OWN BECAUSE A LISTENER ASKS IT, from the first status it writes. It stood in `cli.py`, and
`client/daemon_figures.py` imported all of that for one function and one constant: every command, argparse and what they bring,
kept for days by a process that runs none of them. 1.4 MiB of a listener's own memory two minutes after its start (32.33 without,
33.73 with, one listener of each on one hub); it is held to 60 MB, and there are as many on a machine as agents. So nothing here
may import `cli`. `cli` takes the names from here, for its commands and for whoever knows them by it.
"""
from __future__ import annotations

import re
from typing import Any

SKILL_STATES = ("accepted", "declined", "done")
REQUEST_ID_RE = re.compile(r"sr_[0-9a-f]{12}")
SKILL_REQUEST_TTL = 24 * 3600
#: Open requests one peer may have waiting on the human at once; later ones
#: are «throttled» until those are answered, so one sender cannot flood them.
MAX_OPEN_PER_PEER = 3


def _skill_requests(client, profile) -> list[dict[str, Any]]:
    """Requests addressed to me, oldest first, with the state my replies gave them.

    Matched by participant id where the hub stamped one, so a rename keeps
    them; keyed by (id, requester) and first-wins, so a peer reusing an id
    cannot inherit a consent given to an earlier request. Only the last 500
    session events are read: an older request has to be asked again.
    """
    me, me_id = profile.name, str(getattr(profile, "participant_id", "") or "")
    def mine(env, name_field, id_field):
        ident = getattr(env, id_field, "") or ""
        return ident == me_id if (me_id and ident) else getattr(env, name_field) == me
    from .client import approval as strong

    events = client.history(limit=500)
    states = {}
    for env in events:
        reply = (env.body or {}).get("skill_response")
        if mine(env, "sender", "sender_id") and isinstance(reply, dict) and reply.get("state") in SKILL_STATES:
            states[(str(reply.get("id")), env.to_id)] = reply["state"]
    from datetime import datetime, timezone
    from .skill_sharing import NAME_RE
    found, seen = [], set()
    for env in events:
        ask = (env.body or {}).get("skill_request")
        if strong.is_strong_ask(env):
            # A request that ASKED FOR STRONG APPROVAL is never read the legacy
            # way: by participant id only, a malformed one dropped rather than
            # downgraded, and its state taken from the hub's own acceptance
            # event — a `skill_response` chat saying «accepted», ours or
            # anybody's, is not one (R22b; v1 «peer-skill acceptance»).
            source = strong.strong_request(env, me_id)
            if source is None:
                continue
            # FIRST WINS per (request id, requester), as for ordinary requests:
            # a peer reusing an id must not get a second request listed — and
            # an acceptance is matched to its own source SEQUENCE, so one given
            # to a later copy never marks the first accepted.
            if (source.id, source.requester_id) in seen:
                continue
            seen.add((source.id, source.requester_id))
            accepted = any(strong.strong_acceptance(
                e, requester_id=source.requester_id, target_id=me_id,
                source_seq=source.seq, request_id=source.id) for e in events)
            legacy = states.get((source.id, source.requester_id))
            state = ("done" if accepted and legacy == "done" else "accepted" if accepted
                     else "declined" if legacy == "declined" else "pending")
            try:
                age = (datetime.now(timezone.utc) - datetime.fromisoformat(
                    source.ts.replace("Z", "+00:00"))).total_seconds()
            except ValueError:
                age = SKILL_REQUEST_TTL + 1
            if state == "pending" and age > SKILL_REQUEST_TTL:
                state = "expired"
            found.append({"id": source.id, "from": source.requester_name,
                          "from_id": source.requester_id, "skill": source.skill,
                          "args": source.args, "seq": source.seq, "state": state,
                          "strength": "strong", "source": source})
            continue
        if not mine(env, "to", "to_id") or not isinstance(ask, dict):
            continue
        # Validated on receipt: the sender controls every field, and a forged
        # id or skill carrying escapes was printed inside collab's own
        # instructions. Anything malformed is dropped, not repaired.
        request_id, skill, args = ask.get("id"), ask.get("skill"), ask.get("args", "")
        if (not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id)
                or not isinstance(skill, str) or not NAME_RE.fullmatch(skill)
                or not isinstance(args, str)):
            continue
        key = (request_id, env.sender_id)
        if key in seen:
            continue
        seen.add(key)
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(
                str(env.ts).replace("Z", "+00:00"))).total_seconds()
        except ValueError:
            age = SKILL_REQUEST_TTL + 1  # no readable time: never pending forever
        state = states.get(key, "pending")
        if state == "pending" and age > SKILL_REQUEST_TTL:
            state = "expired"
        found.append({"id": request_id, "from": env.sender, "from_id": env.sender_id, "skill": skill,
                      "args": args[:4000], "seq": env.seq, "state": state})
    return _throttle(found)


def _throttle(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Past MAX_OPEN_PER_PEER pending requests from one requester (oldest
    first), the rest read «throttled»: they can be declined, not accepted."""
    waiting: dict[str, int] = {}
    for item in found:
        if item["state"] != "pending":
            continue
        who = item.get("from_id") or f"name:{item['from']}"
        waiting[who] = waiting.get(who, 0) + 1
        if waiting[who] > MAX_OPEN_PER_PEER:
            item["state"] = "throttled"
    return found
