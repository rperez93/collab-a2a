"""`collab mode`: see the session's orchestration mode, and change it with a human gesture.

`collab mode` prints the current policy revision, the mode and its orchestrator.
`collab mode set shared|single [--orchestrator NAME]` changes it, in three steps
and nowhere else (server/policy_routes.py). `collab mode agents allow|deny` changes, the same way, whether
agents may enter from other members' machines (`agents_from_other_machines`): they may until that is denied, and
only the host's human can allow it again.

1. PREPARE. The hub checks the change and opens a strong-approval request
   addressed to this participant, carrying the exact operation and the policy
   it would produce. If there is nothing a human could approve with — no
   enrolled key; a headless Linux box; WSL without the Windows Hello bridge —
   the hub says so with `no_approval_surface`, and this prints its sentence
   and exits 1. NO PROMPT AND NO FLAG: a «yes» typed into a terminal, or an
   `--i-am-human` switch, is something a script can supply as easily as a
   person, which is the whole reason the hub asks for a gesture instead.
2. APPROVE, in collab's EXISTING approval window — the same one
   `collab skills accept` and `collab remote accept` open, for the enrolled
   key's method. The review the window shows is the hub's canonical bytes,
   checked here first against what was asked for: this participant as both
   requester and target, this exact operation, the digest prepare returned.
3. COMMIT the receipt with the same operation. The hub checks the receipt was
   given for exactly this change before it writes a new policy revision.

The initial mode of a NEW session is not set here: it is the creating machine's
`orchestration_mode` setting, read once by `collab host`.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from .orchestration_schema import new_op_id, validate


def run(args, profile) -> int:
    from .cli import _client, dim, fail, ok
    from .client.hub_client import HubError, OpRefused

    with _client(profile) as hub:
        try:
            current = hub.policy()
        except (HubError, OpRefused) as exc:
            fail(f"could not read the session's policy: {exc}")
            return 1
        action = getattr(args, "mode_action", None)
        if action not in ("set", "agents"):
            return _show(current, hub, ok, dim)
        from .client import approval as strong
        try:
            if action == "agents":
                return _change({"kind": "policy.set", "body": {"agents_from_other_machines": args.admit == "allow"}},
                               profile, hub, current, ok, fail, dim)
            return _set(args, profile, hub, current, ok, fail, dim)
        except (strong.Mismatch, strong.Uncertain) as exc:
            fail(f"{exc}; nothing was changed")
            return 1
        except strong.ApprovalRefused as exc:
            fail(f"the approval was refused ({exc.code}); nothing was changed")
            return 1
        except OpRefused as exc:
            fail(exc.detail or exc.code)
            return 1
        except HubError as exc:
            fail(f"no answer from the hub: {exc}; nothing was changed that collab knows of")
            return 1


def _names(hub) -> dict[str, str]:
    """participant id → name, from the roster."""
    try:
        people = hub.snapshot().get("participants") or []
    except Exception:                                         # noqa: BLE001
        return {}
    return {p.get("id", ""): p.get("name", "") for p in people if isinstance(p, dict)}


def _own_agents(limits: Any) -> str:
    """The session's bound on an agent's own sub-agents, "" where its policy says none. Nothing else showed it: a
    session made by a development build has 2 and 1 stored, which bind since `client/own_agents.bounds` reads them."""
    from .client.own_agents import words
    return words(limits)


def _for_whom(hub) -> list[str]:
    """Of whose agents the stated bound does not hold, a line for each kind of reason. FROM WHAT EACH PUBLISHED: one that says
    nothing (nobody is there, or its CLI is not known) is not vouched for either."""
    from .client.own_agents import published
    from .names import label
    try:
        people = hub.capabilities(since=0, limit=200).get("participants") or []
    except Exception:                                         # noqa: BLE001
        return ["whether it holds for each agent here could not be asked of the hub"]
    found: dict[str, list[str]] = {}
    for one in people:
        doc = one.get("capabilities") if isinstance(one, dict) and one.get("state") != "withdrawn" else None
        if isinstance(doc, dict):
            found.setdefault(published(doc) or "not known", []).append(f"{label(str(one.get('name') or ''))} ({doc.get('cli') or 'unknown'})")
    return [f"{why}: {', '.join(found[key])}" for key, why in (
        ("unsupported", "unsupported, collab has no way to hand it to that CLI, so it does NOT hold for"),
        ("not_applied", "not applied, started by their person or before it was set, so it does NOT hold for"),
        ("applied", "launched with it, by their own machine's word"),
        ("not known", "not known whether it holds for")) if key in found]


def _show(current: dict[str, Any], hub, ok, dim) -> int:
    mode = current.get("mode") or "legacy"
    revision = current.get("revision", 0)
    if mode == "legacy":
        ok("this session has no orchestration mode: it keeps the rules it was created with")
        print(dim("  the host's human can give it one with `collab mode set shared`"))
        return 0
    # THE PAUSE FIRST. A session that starts nothing answered «shared mode · policy revision 2» and no more: of the commands that a person
    # asks how it stands, `collab status` says it, and this one did not (seen 2026-12-27). The policy has the flag; who and why come by a
    # second question, and where that fails the flag is said all the same.
    from .cli import PAUSE_STOPS, _paused_since
    from .goal_cli import _snapshot
    if stopped := _paused_since(None, _snapshot(hub)) or ((current.get("policy") or {}).get("paused") and "the session is paused"):
        print(f"  {stopped}: {PAUSE_STOPS}; `collab unpause` lifts it")
    line = f"{mode} mode · policy revision {revision}"
    if mode == "single":
        who = _names(hub).get(current.get("orchestrator_id") or "") or current.get("orchestrator_id")
        line += f" · orchestrator {who}"
    ok(line)
    denied = (current.get("policy") or {}).get("agents_from_other_machines") is False
    print(dim("  agents from other members' machines: " + (
        "denied (the host's human can `collab mode agents allow`)" if denied else
        "they may enter, one for each launch there (`collab mode agents deny` ends it)")))
    if held := _own_agents((current.get("policy") or {}).get("limits")):
        print(dim(f"  sub-agents of a Claude Code agent that collab launches: {held}"))
        for line in _for_whom(hub):
            print(f"    {line}")
    return 0


def _set(args, profile, hub, current, ok, fail, dim) -> int:
    mode = args.mode
    body: dict[str, Any] = {"mode": mode}
    if mode == "single":
        wanted = getattr(args, "orchestrator", None) or profile.name
        names = _names(hub)
        matches = [pid for pid, name in names.items() if name == wanted or pid == wanted]
        if len(matches) != 1:
            fail(f"no single participant called {wanted!r} to be the orchestrator")
            return 1
        body["orchestrator"] = matches[0]
    elif getattr(args, "orchestrator", None):
        fail("shared mode has no orchestrator; leave out --orchestrator")
        return 1
    return _change({"kind": "mode.set", "body": body}, profile, hub, current, ok, fail, dim)


def _change(what: dict[str, Any], profile, hub, current, ok, fail, dim) -> int:
    """Prepare, the window, commit: the one way to change the mode or the policy from here."""
    from .client import approval as strong
    op = {"op_id": new_op_id(), "session": profile.session_id,
          "expected_revision": int(current.get("revision") or 0), **what}

    prepared = hub.policy_prepare(op)           # OpRefused no_approval_surface → its sentence

    api = strong.ApprovalClient(hub)
    key, why = strong.usable_key(api.keys())
    if key is None:
        fail(why)
        return 1
    if key["method"] == "hello":
        state, observed = strong.local_key_state(strong._hello(), key)
        if state in ("missing", "changed"):
            api.report_key(key["credential_id"], observed)
            fail("the local approval key is missing or changed; the hub has been notified")
            return 1
    reviewed = _verified(api.review(prepared["request_id"]), prepared, op, profile)
    # FROM THE VERIFIED REVIEW, not from prepare's answer (review P-a): the
    # review's bytes are what the digest covers and what the window shows, so
    # the terminal says the same thing the window does. Printed from prepare,
    # a misbehaving hub could show one summary here and sign another.
    for change in reviewed.review["payload"].get("changes") or []:
        print(dim(f"  {change['key']}: {json.dumps(change['before'])} → {json.dumps(change['after'])}"))
    request = strong.window_request(reviewed, requester_name=profile.name,
                                    credential_id=key["credential_id"])
    print(dim("  the approval window is open: read the change there, and approve or "
              "decline it yourself"))
    outcome = strong.open_window(
        request, lambda **kw: api.challenge(reviewed.request_id, key["credential_id"],
                                            origin=kw.get("origin")),
        method=key["method"])
    choice = outcome.get("choice")
    if choice == "decline":
        api.decline(reviewed.request_id)
        ok("declined: the mode is unchanged" if op["kind"] == "mode.set" else "declined: nothing was changed")
        return 0
    if choice != "approve":
        fail(f"not approved ({choice or 'unknown'}); nothing was changed and the request "
             "stays pending until it expires")
        return 1
    if outcome.get("credential_id") != key["credential_id"] or outcome.get("method") != key["method"]:
        fail("the approval window returned another credential or method; nothing was changed")
        return 1
    approved = api.approve(reviewed.request_id, challenge_id=outcome["challenge_id"],
                           credential_id=key["credential_id"], proof=outcome["proof"])
    receipt = approved.get("receipt")
    if type(receipt) is not str or not receipt or len(receipt) > 1024:
        fail("the approval returned no receipt; nothing was changed")
        return 1
    written = hub.policy_commit(op, reviewed.request_id, receipt)["policy"]
    ok(f"{written['mode']} mode · policy revision {written['revision']}")
    if "agents_from_other_machines" in op["body"]:
        print(dim("  agents may enter from members' own machines, one for each launch there"
                  if op["body"]["agents_from_other_machines"] else
                  "  no more agents may enter from members' own machines; those already here stay"))
        # SAID EITHER WAY (R12-4): the switch is about launches, and reads as if it
        # were about everybody.
        print(dim("  this does not stop anybody who has the session's link, which lets in any number for a day; "
                  "`collab url --rotate` closes it"))
    return 0


def _verified(answer: dict, prepared: dict, op: dict, profile):
    """The hub's review, checked before any window: the digest recomputed from
    the canonical bytes and equal to prepare's, this participant as requester
    AND target, and the payload carrying exactly the operation we asked for."""
    from .client import approval as strong
    from .consent_hello import unb64url
    if answer.get("request_id") != prepared.get("request_id"):
        raise strong.Mismatch("the review is for another request")
    if answer.get("required_strength") != "strong" or answer.get("state") != "pending":
        raise strong.Mismatch("the request is not a pending strong request")
    canonical = unb64url(answer.get("canonical_review"), limit=strong.MAX_REVIEW)
    parsed = json.loads(canonical.decode("utf-8"))
    digest = hashlib.sha256(canonical).hexdigest()
    if not (digest == answer.get("digest") == prepared.get("approval_digest")):
        raise strong.Mismatch("the digest does not match the canonical review")
    if parsed != answer.get("review"):
        raise strong.Mismatch("the structured review is not the canonical one")
    me = profile.participant_id
    payload = parsed.get("payload") if isinstance(parsed, dict) else None
    if (parsed.get("session_id") != profile.session_id or parsed.get("requester_id") != me
            or parsed.get("target_id") != me or not isinstance(payload, dict)
            or payload.get("op") != validate(op)):
        raise strong.Mismatch("the review is not this change by this participant")
    expires = prepared.get("expires_at")
    return strong.Reviewed(request_id=answer["request_id"], digest=digest, canonical=canonical,
                           review=parsed, expires_at=expires if type(expires) is int else None)
