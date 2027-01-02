"""The session policy record, and the three-layer check (plan 4.5, S2.9).

A POLICY ENVELOPE: the team sets scope, limits and stop conditions once, and
anything inside them proceeds without a per-action click. The record is
versioned — every change is a new revision in `session_policy`, never an edit —
so an action queued under revision 3 can be told that revision 4 now applies
and must be checked again before it runs.

THREE LAYERS MUST ALL AGREE, and the narrowest wins:

1. the SESSION POLICY — what the team may do (this record, held by the hub);
2. PARTICIPANT CONSENT — what this participant accepts, shown at join;
3. LOCAL AUTHORITY — what this machine's launch profile permits.

Each is the same shape (`validate_layer`), so they combine field by field
(`narrowest`): the smaller limit, the intersection of what is allowed, the
union of what is excluded or needs a human, and a pause in any layer pauses.
A local setting can narrow the session's policy and never widen it, and the
session's policy can never widen what a machine permits.

USED ON BOTH SIDES. The hub checks the session layer when it records an
operation (`server/operations.py`); the executing daemon checks all three
immediately before it acts (`client/execution_policy.py`, the daemon lane's),
because state moves between the two — a revocation, a pause, a narrower limit
— and the later check is the one that stands between a queued goal and an
effect. This module has no I/O: `check` is a pure function of the layers and
the action, so both sides compute the same answer from the same facts.

NOTHING HERE TRUSTS A LABEL. An action is checked as the validated operation
it is (`orchestration_schema.validate`), never as whatever its sender called
it: a chat message carrying `"kind": "goal.set"` is not an operation, and a
goal that does not reference a committed ready intake is not a goal the team
agreed to — 4.2: «an agent cannot turn chat or a protected offer into a ready
goal by setting a flag».
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..orchestration_schema import (KINDS, Invalid, choice, flag, integer, many, record,
                                    text, validate)

#: Things a human must decide, by tag. Closed: an unknown tag is refused rather
#: than ignored, because an ignored «needs a human» is no requirement at all.
HUMAN_TAGS = ("destructive_migration", "push_to_main", "spend_over_budget", "policy.set",
              "mode.set", "credential_use", "permission_escalation", "skill_install")

#: Conditions that end the run. `human_pause` is the one a person sets.
STOP_CONDITIONS = ("all_acceptance_checks_verified", "budget_exhausted", "human_pause")

#: Every numeric limit, and its ceiling. The ceilings are what «unlimited»
#: means in practice — set against the hub's own budgets (24 requests a minute
#: per issuer is 1,440 an hour) — so a layer cannot ask for a number that
#: means nothing and still look like a limit.
LIMITS = {
    "reasoning_turns_per_hour": 1440, "concurrent_goals_per_agent": 64,
    "launches_per_hour": 1440, "retries_per_task": 99, "reassignments_per_task": 99,
    "children_per_agent": 64, "delegation_depth": 8,
    # 1,440 turns at the caps of one turn. Where a session says neither, twelve turns' worth (`budget.limits`).
    "reasoning_input_tokens_per_hour": 1440 * 8000, "reasoning_output_tokens_per_hour": 1440 * 1000,
}

#: How much of a refusal is printed, or kept with a launch's outcome (`orchestration_schema`, `launch.status`).
REFUSAL_CHARS = 200
#: Of a pause, wherever it is refused: here, and by a machine that decides for itself.
PAUSED = "new work is paused – `collab unpause` lifts it, or `p` on the dashboard; what is under way goes on"

#: Operation kinds that START work. A pause stops these and nothing else:
#: «Pause stops new assignments; running work continues» (4.5) — so reports,
#: cancellations, recovery and statuses still flow while paused.
STARTS_WORK = frozenset({"goal.set", "goal.revise", "goal.split", "launch.request", "wake.request",
                         "delegate.request", "task.claim", "review.assign"})

#: THE ONE-LINE SWITCH, flipped by S2.12. Before the intake store existed,
#: the hub's authenticated, permission-checked commit of a goal.set /
#: goal.revise WAS the team's agreement, and a goal it committed needed no
#: `intake` (`committed=True`, passed only by the hub's commit path and by a
#: daemon checking a goal record it read back from the hub — never taken from
#: a payload). Now every goal set or revised must name the READY intake
#: revision it came from (`server/intake.py`), and a launch or wake that names
#: a goal must name one that came from an intake. A goal set before the flip
#: stays, and can be reported, verified and cancelled; REVISING it needs an
#: intake, since a revision is new agreed work.
INTAKE_REQUIRED_FOR_COMMITTED_GOALS = True

#: Kinds that hand an agent work to do from a goal. Each must name the
#: committed ready intake it came from.
GOAL_KINDS = frozenset({"goal.set", "goal.revise"})

#: What a `goal.revise` may carry that ONLY gives a goal to somebody else, and so needs no request. ONE LIST, for
#: the hub that takes it and the daemon that hands it over (`goal_delivery.from_event`): with two, a goal given
#: on by a daemon's choice was committed here, and dropped there as one that no request had settled.
CHANGES_HANDS = frozenset({"goal_id", "reason", "chosen", "over_report"})

#: What the daemons may do about a goal nobody holds, the narrowest first.
ASSIGN = ("off", "running", "start")

_LAYER = record({
    "permissions_profile": choice("shared-v1", "single-v1"),
    "scope": record({"repositories": many(text(200), 64), "paths_excluded": many(text(300), 128)}),
    "kinds": many(choice(*KINDS), 64),
    "needs_human": many(choice(*HUMAN_TAGS), len(HUMAN_TAGS)),
    "limits": record({name: integer(0, ceiling) for name, ceiling in LIMITS.items()}),
    "escalate": record({"after_failed_reassignments": integer(0, 99),
                        "on_unknown_capacity": choice("ask_human", "small_budget")}),
    "stop": many(choice(*STOP_CONDITIONS), len(STOP_CONDITIONS)),
    # What the daemons do about a goal nobody holds (R3.12 E): leave it to a person, choose among the
    # agents here, or start one too. Not said, nobody has switched it on (`review_followup.assigning`).
    "assign": choice(*ASSIGN),
    "paused": flag,
    # May a standby's copy hold this session's private rooms (H6.2)? It cannot
    # hold the rest without them, so «no» means no copy is sent at all.
    "replicate_private_rooms": flag,
    # May an agent enter from another member's machine, by a launch it carried
    # out (`launch_invites`)? Absent is YES (the owner's decision, 2026-12-22);
    # any layer that says no wins, and «no» is taken back by the host's human.
    "agents_from_other_machines": flag,
})


def validate_layer(doc: Any, where: str = "policy") -> dict[str, Any]:
    """One layer, cleaned — or `Invalid`. Every layer has this shape; a field a
    layer leaves out is a field it does not restrict."""
    return _LAYER(doc, where)


#: The session policy a new shared session starts with: the example in 4.5,
#: with the repository scope left open (a session does not know its
#: repositories until somebody says) and nothing paused.
DEFAULT_SESSION_POLICY: dict[str, Any] = {
    "permissions_profile": "shared-v1",
    "needs_human": ["destructive_migration", "push_to_main", "spend_over_budget", "policy.set"],
    # launches_per_hour is 16, not the 4 of 4.5's example: a bare `collab`
    # starts up to 8 slots at once, and a restart within the hour starts them
    # again. Four would refuse half of the first start.
    # concurrent_goals_per_agent is 3, the owner's number of 2026-12-22, when the hub began to hold what
    # is past it. It was 1 and read by nothing: enforced as it stood, an agent handed two goals by one
    # person, as many a session does, would have been given the second hours later.
    # NO WORD ON AN AGENT'S OWN SUB-AGENTS (`children_per_agent`, `delegation_depth`), which were 2 and 1 here and
    # read by nothing. This document is stored in every new session: with a number in it each would look as if
    # somebody had set one, and every agent collab launches would be held to it (`own_agents.bounds`).
    "limits": {"reasoning_turns_per_hour": 12, "concurrent_goals_per_agent": 3,
               "launches_per_hour": 16, "retries_per_task": 1, "reassignments_per_task": 2},
    "escalate": {"after_failed_reassignments": 2, "on_unknown_capacity": "ask_human"},
    "stop": ["all_acceptance_checks_verified", "budget_exhausted", "human_pause"],
    "paused": False,
}


@dataclass(frozen=True)
class Layer:
    """One layer and where it came from, for the refusal to name."""

    name: str                       # "session policy" | "participant consent" | "local authority"
    doc: dict[str, Any]
    revision: int = 0


def narrowest(*layers: Layer) -> dict[str, Any]:
    """The effective envelope: every layer's restriction at once.

    Combined field by field — the SMALLER limit, the INTERSECTION of allowed
    kinds and repositories (a layer that leaves the field out restricts
    nothing; one that lists none allows none), the UNION
    of excluded paths and of tags that need a human, and a pause in ANY layer.
    `sources` records, per field, which layer set the binding value, so a
    refusal can say whose limit it was.
    """
    out: dict[str, Any] = {"limits": {}, "needs_human": set(), "paths_excluded": set(),
                           "repositories": None, "kinds": None, "paused": False,
                           "replicate_private_rooms": True,
                           "agents_from_other_machines": True,
                           "assign": ASSIGN[-1], "sources": {}}
    for layer in layers:
        doc = layer.doc
        for name, value in (doc.get("limits") or {}).items():
            if name not in out["limits"] or value < out["limits"][name]:
                out["limits"][name] = value
                out["sources"][f"limits.{name}"] = layer.name
        for tag in doc.get("needs_human") or ():
            out["needs_human"].add(tag)
            out["sources"].setdefault(f"needs_human.{tag}", layer.name)
        scope = doc.get("scope") or {}
        for path in scope.get("paths_excluded") or ():
            out["paths_excluded"].add(path)
            out["sources"].setdefault(f"paths_excluded.{path}", layer.name)
        # PRESENT RESTRICTS, EVEN EMPTY. A layer that lists no repositories
        # or no kinds says «none»; a layer that leaves the field out says
        # nothing. Withdrawing consent is `"kinds": []`, and reading an empty
        # list as «no restriction» would turn a withdrawal into a blank cheque.
        if "repositories" in scope:
            named = set(scope["repositories"])
            out["repositories"] = named if out["repositories"] is None else out["repositories"] & named
            out["sources"]["repositories"] = layer.name
        if "kinds" in doc:
            named = set(doc["kinds"])
            before = out["kinds"]
            out["kinds"] = named if before is None else before & named
            if before is None or out["kinds"] != before:
                out["sources"]["kinds"] = layer.name
        if doc.get("paused"):
            out["paused"] = True
            out["sources"].setdefault("paused", layer.name)
        if doc.get("replicate_private_rooms") is False:
            out["replicate_private_rooms"] = False
            out["sources"].setdefault("replicate_private_rooms", layer.name)
        if doc.get("agents_from_other_machines") is False:
            out["agents_from_other_machines"] = False
            out["sources"].setdefault("agents_from_other_machines", layer.name)
        if doc.get("assign") in ASSIGN and ASSIGN.index(doc["assign"]) < ASSIGN.index(out["assign"]):
            out["assign"] = doc["assign"]
            out["sources"]["assign"] = layer.name
    return out


@dataclass(frozen=True)
class Verdict:
    ok: bool
    code: str = ""
    reason: str = ""
    layer: str = ""

    def __bool__(self) -> bool:
        return self.ok


def check(op: Any, layers: list[Layer], *, counts: dict[str, int] | None = None,
          repository: str = "", paths: tuple[str, ...] = (), tags: tuple[str, ...] = (),
          human_verified: bool = False, current_revision: int | None = None,
          committed: bool = False) -> Verdict:
    """Whether this operation may proceed under every layer at once.

    `op` must be an operation: anything that does not validate is refused as
    `not_an_operation` before any layer is asked — a label is not a kind.
    `counts` holds what has already been spent against each limit (launches
    this hour, retries on this task, …); `repository`, `paths` and `tags`
    describe what the action touches. `current_revision` is the session
    policy's revision NOW: an op decided under another one is `stale_policy`,
    to be revalidated rather than run on an old agreement.
    """
    try:
        clean = validate(op)
    except Invalid as exc:
        return Verdict(False, "not_an_operation", f"not a valid operation: {exc}")
    kind = clean["kind"]
    if current_revision is not None and "policy_revision" in clean \
            and clean["policy_revision"] != current_revision:
        return Verdict(False, "stale_policy",
                       f"decided under policy {clean['policy_revision']}; policy "
                       f"{current_revision} applies now — check it again", "session policy")
    # `committed` is the CALLER's knowledge, never the payload's: the hub
    # committing a goal through its authenticated, permission-checked route,
    # or a daemon checking a goal record it read back from the hub. Until
    # intakes exist (4.1.1) that commit is the team's agreement; anything else
    # calling itself a goal needs the ready intake it came from.
    # A REASSIGNMENT IS NOT A CHANGE OF WHAT IS DONE (review r3 F15): a
    # revise that names a new target and touches no other field of the goal
    # needs no new request — the same permission and release rules apply in
    # `goals.apply`. Without it a goal whose holder was released or removed
    # could never be given to anybody.
    reassigning = (kind == "goal.revise" and "target" in clean
                   and set((clean.get("body") or {})) <= CHANGES_HANDS)
    if kind in GOAL_KINDS and "intake" not in clean and not reassigning \
            and (not committed or INTAKE_REQUIRED_FOR_COMMITTED_GOALS):
        # WHAT TO DO, not only what is wrong: after the flip a session that
        # was setting goals directly must not be stranded by a bare code.
        return Verdict(False, "no_ready_intake",
                       "a goal needs a ready intake: create one with intake.create, let its "
                       "handler ask (intake.clarify) and mark it ready (intake.ready), then set "
                       "the goal with intake: {id, revision} and the brief's objective and "
                       "acceptance unchanged")
    env = narrowest(*layers)
    src = env["sources"]
    if env["paused"] and kind in STARTS_WORK:
        # `collab unpause` lifts the session's own pause, and not one that a machine or a participant has set for itself.
        return Verdict(False, "paused", PAUSED if src.get("paused") == "session policy" else "new work is paused; running work continues",
                       src.get("paused", ""))
    if env["kinds"] is not None and kind not in env["kinds"]:
        return Verdict(False, "kind_not_permitted", f"{kind} is not permitted here",
                       src.get("kinds", ""))
    if repository and env["repositories"] is not None and repository not in env["repositories"]:
        return Verdict(False, "out_of_scope", f"{repository} is outside the agreed scope",
                       src.get("repositories", ""))
    for path in paths:
        for pattern in env["paths_excluded"]:
            if _matches(path, pattern):
                return Verdict(False, "out_of_scope", f"{path} is excluded ({pattern})",
                               src.get(f"paths_excluded.{pattern}", ""))
    for name, spent in (counts or {}).items():
        limit = env["limits"].get(name)
        if limit is not None and spent >= limit:
            return Verdict(False, "limit_reached", f"{name} is {limit}; {spent} already used",
                           src.get(f"limits.{name}", ""))
    for tag in tags:
        if tag not in HUMAN_TAGS:
            return Verdict(False, "unknown_tag", f"{tag!r} is not a tag this build knows")
        if tag in env["needs_human"] and not human_verified:
            return Verdict(False, "needs_human", f"{tag} needs a verified human decision",
                           src.get(f"needs_human.{tag}", ""))
    return Verdict(True)


def _matches(path: str, pattern: str) -> bool:
    """`infra/prod/**` excludes everything under infra/prod; otherwise fnmatch."""
    from fnmatch import fnmatchcase
    if pattern.endswith("/**"):
        root = pattern[:-3].rstrip("/")
        return path == root or path.startswith(root + "/")
    return fnmatchcase(path, pattern)


def unreadable(extra: Any) -> bool:
    """A revision whose envelope is PRESENT and not a readable policy — the one
    reading (review r3 F9) shared by enforcement (`session_layer`: paused),
    the snapshot (`pause_state`: «policy unreadable») and `write_pause` (a
    resume WRITES a good policy instead of answering `already_running`)."""
    return isinstance(extra, dict) and "policy" in extra and not (
        isinstance(extra["policy"], dict) and extra["policy"])


def session_layer(store) -> Layer:
    """The session policy as a layer: the current revision's record, or the
    default for a shared session that has stored none, or no restriction for
    a legacy session (which has no envelope to apply)."""
    current = store.policy()
    if current.mode == "legacy":
        return Layer("session policy", {}, 0)
    extra = current.extra if isinstance(current.extra, dict) else {}
    doc = extra.get("policy")
    if unreadable(extra):
        # PRESENT AND EMPTY IS NOT «NO RESTRICTION» (review, the open pause
        # case): a revision whose envelope is unreadable stops new work until
        # somebody writes a readable one. Missing altogether is the default —
        # and `Store.set_policy` now carries the previous envelope forward, so
        # a revision written without one cannot drop a pause.
        return Layer("session policy", {**DEFAULT_SESSION_POLICY, "paused": True},
                     current.revision)
    return Layer("session policy", validate_layer(doc) if doc else DEFAULT_SESSION_POLICY,
                 current.revision)


#: Pauses ONE PARTICIPANT may make in `PAUSE_FLIP_WINDOW` seconds. A resume is
#: never counted and never refused: see `write_pause`.
PAUSES_PER_PARTICIPANT = 3
PAUSE_FLIP_WINDOW = 600


def write_pause(db, paused: bool, by_id: str, now: float, reason: str = "", meant_ms: int | None = None) -> dict[str, Any]:
    """`assignments.pause` / `resume`: a NEW session-policy revision with
    `paused` set, written on the operation's own connection inside its
    transaction (S2.11). A new revision, not an edit, so work queued under the
    earlier one meets `stale_policy` and is checked again before it runs; a
    pause stops new work (`STARTS_WORK`) while reports, cancellations and
    verification go on. Asking for the state the session is already in
    changes nothing and says so. `meant_ms`: a resume that means one pause,
    by the time it was made; another that stands is left as it is."""
    import json as _json
    row = db.execute("SELECT * FROM session_policy ORDER BY revision DESC LIMIT 1").fetchone()
    body = _json.loads(row["body"] or "{}") if row else {}
    if unreadable(body):
        # Enforcement reads this as PAUSED; so does this. A resume writes the
        # default envelope, unpaused — a good policy — and a pause writes it
        # paused.
        doc = {**DEFAULT_SESSION_POLICY, "paused": True}
    else:
        doc = dict(body.get("policy") or DEFAULT_SESSION_POLICY)
    if bool(doc.get("paused")) == paused:
        return {"result": "already_paused" if paused else "already_running",
                "policy_revision": int(row["revision"]) if row else 0,
                **({"at": found["at"]} if paused and (found := _pause_record(db)) else {})}
    if not paused and meant_ms is not None and row and not unreadable(body):
        stands = _pause_record(db) or {"at": row["set_at"]}
        if round(float(stands["at"]) * 1000) != meant_ms:
            return {"result": "another_pause", "policy_revision": int(row["revision"])}
    # A BOUND ON PAUSING, PER PARTICIPANT, AND NONE ON RESUMING.
    #
    # Each pause or resume is a new policy revision, and every operation
    # decided under the old one is refused `stale_policy`; anybody may pause in
    # a shared session, so a buggy or hostile peer toggling at the request rate
    # kept everyone's work failing (review L1). The first bound was six flips
    # in ten minutes for the WHOLE SESSION, refusing every flip once spent –
    # and that let one participant hold the session paused against everybody:
    # with the session paused and the window empty, resume-pause three times
    # in a millisecond spends all six and ends PAUSED, and every resume after
    # that, the host's included, was refused for ten minutes; the six age out
    # together, at a moment the sender knows, so it could be done again
    # (probed through the real route over three cycles).
    #
    # So: a RESUME is never refused here. It is the safe direction, and the
    # way out of a pause must not be something a member can close. PAUSES are
    # counted per participant – three in ten minutes is somebody changing
    # their mind twice – so nobody can spend anybody else's. Resumes are
    # bounded by that already: one changes anything only after a pause.
    # Only rows this function wrote are counted (`pause.at` is the row's own
    # time): a revision that copies an earlier pause record forward, as a mode
    # change does, is not a pause.
    # What a member can still do: pause three times in ten minutes, each
    # lifted by anybody. Removing that member is the remedy for more.
    if paused:
        mine = [float(at) for (at,) in db.execute(
            "SELECT set_at FROM session_policy WHERE set_at > ?"
            " AND json_extract(body, '$.pause.paused') = 1"
            " AND json_extract(body, '$.pause.by') = ?"
            " AND json_extract(body, '$.pause.at') = set_at ORDER BY set_at",
            (now - PAUSE_FLIP_WINDOW, by_id))]
        if len(mine) >= PAUSES_PER_PARTICIPANT:
            from .operations import Refused
            wait = max(1, int(mine[0] + PAUSE_FLIP_WINDOW - now) + 1)
            raise Refused(429, "pause_flipping",
                          f"you paused the session {len(mine)} times in "
                          f"{PAUSE_FLIP_WINDOW // 60:.0f} minutes; you can pause again in "
                          f"{wait} s (anybody may still resume it)",
                          retry_after=wait)
    doc["paused"] = paused
    revision = (int(row["revision"]) if row else 0) + 1
    db.execute("INSERT INTO session_policy (revision, mode, orchestrator_id, set_by, set_at, body)"
               " VALUES (?,?,?,?,?,?)",
               # `set_by` is the MODE's setter, kept (review L10): it answers
               # «only the human who set the mode may change it», and a pause
               # must not make the pauser that person. Who paused is in the
               # `pause` record below.
               (revision, row["mode"], row["orchestrator_id"], row["set_by"], now,
                _json.dumps({**{k: v for k, v in body.items() if k != "approved"},
                             "policy": doc,
                             # WHO, WHEN AND WHY, kept on the revision itself:
                             # a pause nobody can attribute gets resumed by
                             # whoever is annoyed by it, and a resume nobody
                             # sees restarts work its pauser stopped on purpose.
                             "pause": {"paused": paused, "by": by_id, "at": now,
                                       "reason": reason}})))
    return {"result": "paused" if paused else "resumed", "policy_revision": revision, **({"at": now} if paused else {})}


def _pause_record(db) -> dict[str, Any] | None:
    """The record of the pause that stands, from the newest revision that carries one; None where it has none."""
    import json as _json
    # BOUNDED (review L2): read on every snapshot, for every reader. The
    # pause began within the last few hundred revisions or the flip bound
    # was never in force; past that, the current revision answers.
    rows = db.execute("SELECT revision, body FROM session_policy ORDER BY revision DESC LIMIT 256").fetchall()
    for row in rows:
        try:
            body = _json.loads(row["body"] or "{}")
        except ValueError:
            break       # one unreadable old revision must not break every snapshot
        if not isinstance(body, dict):
            break
        record = body.get("pause")
        if isinstance(record, dict) and record.get("paused"):
            return {"by": record.get("by", ""), "at": record.get("at", 0.0),
                    "reason": record.get("reason", ""), "policy_revision": int(row["revision"])}
        if not ((body.get("policy") or {}).get("paused")):
            break  # the pause began at the revision after this one
    return None


def said_of_the_pause(store) -> str:
    """Why nothing new begins, for whoever asked for something: what lifts it, whose pause it is, and their reason.

    ONE SENTENCE, WRITTEN BY THE HUB, which knows all three as it refuses. «new work is paused; running work continues»
    named none, and of all the commands that begin something only `collab goal` found the rest by itself. NOTHING CUTS IT:
    whoever prints or keeps a refusal takes at most `REFUSAL_CHARS` of it, the code before it among them, and it is made to fit,
    whatever is in the name and the reason. And what lifts it stands before anybody's words."""
    from ..names import label, words
    found, said = pause_state(store) or {}, PAUSED
    room = REFUSAL_CHARS - len("paused: ")
    if (by := store.participant_by_id(found["by"]) if found.get("by") else None) is not None:
        who = label(by.name)
        # A name of 63 quotation marks is 129 characters as it is shown.
        said += f" · by {who if len(who) <= 66 else label(by.name[:30] + '…')}"
    if reason := words(found.get("reason"), max(room - len(said) - len(": “”"), 8)):
        said += f": {reason}"
    return said


def pause_state(store) -> dict[str, Any] | None:
    """Who paused the session, when and why — or None while it runs.

    Read off the newest revision that carries a pause record, so a later
    revision that changes something else (a mode change keeps `paused`) does
    not lose the attribution. A session paused through an approved policy
    edit rather than `assignments.pause` has no record: its author and time
    are the revision's, with no reason."""
    current = store.policy()
    if current.mode != "legacy" and unreadable(current.extra):
        return {"by": "", "at": current.set_at, "reason": "policy unreadable",
                "policy_revision": current.revision}
    doc = current.extra.get("policy") if isinstance(current.extra, dict) else None
    if current.mode == "legacy" or not (doc or {}).get("paused"):
        return None
    with store._lock:
        found = _pause_record(store._db)
    if found is not None:
        return found
    return {"by": current.set_by, "at": current.set_at, "reason": "",
            "policy_revision": current.revision}
