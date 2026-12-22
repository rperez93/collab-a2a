"""Who may do what, by session mode: the plan's 4.3 matrix, as data (S2.2).

ONE TABLE AND ONE QUESTION. Every route that changes shared work — the task
routes, batch and project mutations, operations, and who may read a thread
binding — asks `allowed(action, actor, mode, subject)`; none of them carries
its own copy of the rule. A permission written in two places is two
permissions, and the second one is the one nobody updated.

THREE MODES, and the first is not a mode anybody chooses:

* `legacy` — a session with no policy record, which is every session created
  before this build. It keeps exactly the behaviour it had: the routes' own
  pre-M2 checks decide, with the same status codes and the same words. An old
  session is never reinterpreted under rules its participants did not join
  under; it changes only when somebody upgrades it on purpose.
* `shared` — the default for a NEW session (`session.create_session` writes
  it). Planning rights are everyone's: a guest has the host's.
* `single` — single-orchestrator mode: one named participant plans; the rest
  propose. It is a new option, distinct from legacy, never a reading of it.

THE RULES a row may use, and nothing else:

`any`            every current participant
`owner`          the task's current owner (`subject.owner_id`)
`independent`    anyone but the task's owner and its reporter
`released`       only once the former owner has released it (no silent transfer)
`orchestrator`   the session's designated orchestrator
`orch_or_human`  the orchestrator, or a verified human gesture
`human`          a verified human gesture — NEVER a token, NEVER a payload flag
`setter_human`   a verified gesture by the human who set the current mode
`host_human`     a verified gesture by the host's human
`self`           only the participant the thing belongs to
`selected`       the peer the tie-break rule selects (4.4)
`deferred`       not decided in this build (host transfer is M6): refused

`human`, `setter_human` and `host_human` are satisfied only by `Actor.human`,
which a route sets from a verified control-surface proof bound to the exact
operation (see the binding proposed for S2.9). Until that exists nothing sets
it, so those rows refuse in shared and single mode — which is the safe
direction, and why mode changes have no route yet.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

MODES = ("legacy", "shared", "single")

#: The matrix. Each row: plan wording → (shared, single). Kept in the plan's
#: order so a reader can hold the two side by side.
MATRIX: dict[str, tuple[str, str]] = {
    # Chat, direct message, propose a plan
    "plan.propose": ("any", "any"),
    # Set, revise or cancel a goal in policy scope
    "goal.change": ("any", "orchestrator"),
    # Claim, release own, hand off own task
    "task.claim": ("any", "any"),
    "task.release_own": ("owner", "owner"),
    "task.handoff_own": ("owner", "owner"),
    # Report a result or failure: current owner, against the claimed revision
    "task.report": ("owner", "owner"),
    # Verify and close a task: an independent reviewer on that revision
    "task.verify": ("independent", "independent"),
    # Cancel a task
    "task.cancel": ("any", "orchestrator"),
    # Reassign another's task: propose freely; transfer only after release
    "task.reassign": ("released", "released"),
    # Request a launch or wake; the target machine decides
    "launch.request": ("any", "orchestrator"),
    # Pause or resume shared assignments
    "assignments.pause": ("any", "orch_or_human"),
    # Break a tie
    "tie.break": ("selected", "orchestrator"),
    # Change session policy or mode
    "policy.change": ("human", "setter_human"),
    # Revoke a participant, rotate the invite
    "participant.revoke": ("host_human", "host_human"),
    "invite.rotate": ("host_human", "host_human"),
    # Let agents enter from other members' machines, or no longer (S2.6): who may
    # come in is the host's, whoever else may change the rest of the policy
    "agents.admit": ("host_human", "host_human"),
    # Let another machine keep a copy of the whole session (4.11, H6.2)
    "standby.enrol": ("host_human", "host_human"),
    # Hand the whole session to that machine, both being there (4.11, H6.3)
    "session.handoff": ("host_human", "host_human"),
    # Promote a standby (4.11, M6)
    "standby.promote": ("deferred", "deferred"),
    # Change someone's settings, layout, tools, credentials, launch profiles
    "settings.change": ("self", "self"),
}

#: Every operation kind the contract defines, mapped to the row that governs
#: it. `test_a_guest_has_the_hosts_planning_rights` requires every kind in
#: `orchestration_schema.KINDS` to appear here, so a kind cannot be enabled
#: without somebody deciding who may issue it. Statuses, acknowledgements and
#: results are the executing machine's own reports: their check is ownership
#: of the request (`operations.owning_machine`), so they map to `self`.
OPERATION_ACTIONS: dict[str, str] = {
    "launch.request": "launch.request", "wake.request": "launch.request",
    "launch.status": "settings.change", "wake.status": "settings.change",
    "intake.create": "plan.propose", "intake.claim": "plan.propose",
    "intake.clarify": "plan.propose", "intake.respond": "plan.propose",
    "intake.ready": "plan.propose", "intake.cancel": "plan.propose",
    "goal.set": "goal.change", "goal.revise": "goal.change", "goal.cancel": "goal.change",
    "goal.split": "goal.change",
    "goal.verify": "task.verify",
    "goal.ack": "settings.change", "goal.progress": "settings.change",
    "goal.complete": "settings.change", "goal.release": "settings.change",
    "task.propose": "plan.propose", "task.claim": "task.claim", "task.update": "task.report",
    "task.report": "task.report", "task.verify": "task.verify",
    "task.release": "task.release_own", "task.handoff": "task.handoff_own",
    "task.cancel": "task.cancel",
    "checkpoint.promise": "settings.change", "review.assign": "plan.propose",
    "review.finding": "plan.propose", "followup.sent": "plan.propose",
    # Whose issue it is to end is `review.resolve`'s own check, in the commit.
    "review.resolve": "plan.propose",
    "recovery.attempt": "plan.propose",
    # A decision is recorded by the selected tie-breaker; it is REOPENED by
    # anybody who brings new evidence (4.4: «reopen if the p95 check fails»
    # — the one who ran the check), so reopening is a proposal, not a tie.
    "decision.record": "tie.break", "decision.reopen": "plan.propose",
    # Opening a dispute decides nothing, nor who will.
    "dispute.open": "plan.propose",
    # Reserving a turn spends the asker's own allowance; what a reservation came
    # to is its holder's to say, and the ledger finds it by its holder.
    "budget.reserve": "plan.propose", "budget.settle": "settings.change",
    "budget.release": "settings.change",
    "policy.set": "policy.change", "mode.set": "policy.change",
    "assignments.pause": "assignments.pause", "assignments.resume": "assignments.pause",
    "delegate.request": "launch.request", "delegate.cancel": "launch.request",
    "delegate.result": "settings.change",
    "layout.propose": "plan.propose",
}


@dataclass(frozen=True)
class Actor:
    """Who is asking. `human` is set ONLY by a route that verified a human
    gesture bound to this exact operation; a token proves participation and
    nothing more (4.3 «Human identity»)."""

    id: str
    is_host: bool = False
    human: bool = False


@dataclass(frozen=True)
class Policy:
    """The session's current mode record. `revision` 0 is legacy (no record)."""

    mode: str = "legacy"
    revision: int = 0
    orchestrator_id: str = ""
    set_by: str = ""
    set_at: float = 0.0
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Decision:
    ok: bool
    code: str = ""
    reason: str = ""

    def __bool__(self) -> bool:
        return self.ok


ALLOW = Decision(True)


def rule(action: str, mode: str) -> str:
    """The rule a row applies in a mode; `legacy` for a legacy session."""
    if mode not in MODES:
        raise ValueError(f"unknown session mode {mode!r}")
    if mode == "legacy":
        return "legacy"
    shared, single = MATRIX[action]
    return shared if mode == "shared" else single


def allowed(action: str, actor: Actor, policy: Policy,
            subject: dict[str, Any] | None = None) -> Decision:
    """Whether `actor` may do `action` now. `subject` carries what the rule
    needs about the thing acted on: `owner_id`, `reporter_id`, `released`,
    `owner_of` (for `self`), `selected_id`.

    In a legacy session this always allows: the route's own pre-M2 check is
    what decides there, unchanged, and answering here as well would be a
    second rule for the same thing.
    """
    if action not in MATRIX:
        raise KeyError(f"no permission row for {action!r}")
    subject = subject or {}
    how = rule(action, policy.mode)
    if how in ("legacy", "any"):
        return ALLOW
    if how == "owner":
        owner = subject.get("owner_id") or ""
        return ALLOW if owner and owner == actor.id else Decision(
            False, "not_owner", "only the task's current owner may do that")
    if how == "independent":
        involved = {subject.get("owner_id") or "", subject.get("reporter_id") or ""} - {""}
        if actor.id in involved:
            return Decision(False, "not_independent",
                            "a task is verified by someone other than whoever did or reported it")
        from ..parties import independent
        launched = subject.get("launched") or {}
        return ALLOW if all(independent(launched, actor.id, one) for one in involved) else Decision(
            False, "not_independent",
            "a task is not verified by an agent brought in by, or for, whoever did or reported it")
    if how == "released":
        return ALLOW if subject.get("released") else Decision(
            False, "not_released",
            "another's task changes hands only after its owner releases it — silence "
            "does not authorise a second writer")
    if how == "orchestrator":
        return ALLOW if actor.id and actor.id == policy.orchestrator_id else Decision(
            False, "not_orchestrator", "in single-orchestrator mode only the orchestrator "
            "may do that; propose it instead")
    if how == "orch_or_human":
        return ALLOW if (actor.id == policy.orchestrator_id or actor.human) else Decision(
            False, "not_orchestrator", "only the orchestrator or a human may do that")
    if how == "human":
        return ALLOW if actor.human else Decision(
            False, "human_required", "this needs a verified human gesture, not a token")
    if how == "setter_human":
        return ALLOW if actor.human and actor.id == policy.set_by else Decision(
            False, "human_required", "only the human who set the mode may change it")
    if how == "host_human":
        return ALLOW if actor.human and actor.is_host else Decision(
            False, "human_required", "only the host's human may do that")
    if how == "self":
        return ALLOW if actor.id and actor.id == subject.get("owner_of") else Decision(
            False, "not_yours", "nobody but that user may change it")
    if how == "selected":
        return ALLOW if actor.id and actor.id == subject.get("selected_id") else Decision(
            False, "not_selected", "only the selected peer may break this tie")
    if how == "deferred":
        return Decision(False, "not_available", "not available in this build")
    raise ValueError(f"unknown rule {how!r}")


def may_verify(actor: Actor, policy: Policy, task: dict[str, Any],
               review: dict[str, Any], launched: dict[str, Any] | None = None) -> Decision:
    """Who may verify this task's report. THE ONE FUNCTION R3.2 NARROWS.

    In M2 there is no reviewer assignment, so «independent assigned reviewer»
    is read as its first half: anyone but the task's owner and its reporter.
    When R3.2 assigns reviewers, this is where «and is the assigned one» is
    added — the route and the tests ask here and nowhere else.
    """
    return allowed("task.verify", actor, policy,
                   {"owner_id": task.get("owner_id") or "",
                    "reporter_id": review.get("reported_by") or "", "launched": launched})
