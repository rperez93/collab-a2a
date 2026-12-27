"""How each goal and each request stands, and who is at it: THE ONE SOURCE of that for every panel.

TEAM said «activity unknown» of an agent that had just reported progress on a goal: a goal's own events were read for the
goal's panel alone. Then TEAM and CONVERSATION read the events and the goal's line and TASKS the hub's snapshot, which the
daemon fetches every few seconds and an event never waits for: one screen said «not begun» and «working, said 07:50» of one
goal (2026-12-27). So both are read here, THE LATER OF THE TWO STANDS, by the hub's own numbering – `seq`, up to which a
snapshot holds everything – and every place says the word that `Goal.word` gives.

NOTHING IS INFERRED. Each word is one event's or the snapshot's, an event's with its time; and a viewer who was not shown an
event is told nothing of it: what a private room or a direct event holds is not said on a third screen
(`panels.private_to_others`). A request's events go to its two parties alone, so nobody else reads that one is being settled.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ... import unheard
from . import Context, visible

#: A stage as its holder reported it.
STAGES = {"started": "started", "working": "working", "blocked": "BLOCKED", "stopped": "STOPPED",
          "finished_anyway": "finished, though it was taken back", "uncertain": "not known to have reached its agent"}
BUSY = ("started", "working")
REPORTED = "reported, waits for verification"
#: What needs somebody to look, wherever it is drawn.
WANTS = ("BLOCKED", "STOPPED", "sent back", "nobody has it", STAGES["uncertain"])


@dataclass(slots=True)
class Goal:
    id: str
    holder: str = ""            # the participant's id; "" where no event has named one
    asker: str = ""             # on whose behalf it was given: whose request it came from, or who set it; "" unknown
    objective: str = ""
    checks: list[str] = field(default_factory=list)
    revision: Any = None
    state: str = "active"       # the hub's two words for it (`server/goals.py`)
    stage: str = ""
    aside: str = ""             # what an event says beyond those two, while they stand as it left them
    ts: str = ""                # of its last event, as the hub wrote it; "" where the snapshot is the later
    seq: int = 0
    set_seq: int = 0            # of the event that set it

    @property
    def at(self) -> float:
        from ...goal_evidence import _when
        return _when(self.ts) or 0.0

    @property
    def over(self) -> bool:
        return self.state in ("verified", "cancelled")

    @property
    def word(self) -> str:
        if self.over:
            return self.state.upper()
        return self.aside or (REPORTED if self.state == "reported" else STAGES.get(self.stage, "not begun"))

    @property
    def tone(self) -> str:
        return "good" if self.state == "verified" else "warn" if self.word in WANTS else "accent"


@dataclass(slots=True)
class Request:
    """One that somebody settles before it is work. ITS WORDS ARE NOT HERE, and whose it is only as its parties read it."""
    id: str
    holder: str = ""
    asker: str = ""
    word: str = ""              # "" while nobody is at it
    ts: str = ""
    seq: int = 0

    at = Goal.at


def goals(ctx: Context) -> dict[str, Goal]:
    """Every goal that an event here names or the snapshot shows, as it stands now. Read once for each frame laid out."""
    return _read(ctx)[0]


def _read(ctx: Context) -> tuple[dict[str, Goal], dict[str, Request], set[str]]:
    found = ctx.__dict__.get("_work")
    if found is None:
        found = ctx.__dict__["_work"] = ({}, {}, set())
        for env in visible(ctx):
            if env.kind == "op" and isinstance(env.body, dict):
                _step(*found, env)
        _reconcile(ctx, found[0])
    return found


def _snapshot_seq(ctx: Context) -> float:
    """Up to which event the snapshot holds everything; a hub that does not say is taken at its word for all of them."""
    seq = ctx.snapshot.get("seq")
    return seq if type(seq) is int else float("inf")


def _reconcile(ctx: Context, found: dict[str, Goal]) -> None:
    hub = ctx.snapshot.get("goal")
    if not isinstance(hub, dict) or not isinstance(hub.get("id"), str) or not isinstance(hub.get("state"), str):
        return
    stage = hub.get("stage") if isinstance(hub.get("stage"), str) else ""
    goal = found.setdefault(hub["id"], Goal(hub["id"], state=hub["state"], stage=stage))
    if isinstance(hub.get("objective"), str) and not goal.objective:
        goal.objective = hub["objective"]
    if goal.seq <= _snapshot_seq(ctx) and (goal.state, goal.stage) != (hub["state"], stage):
        # AN EVENT THAT WAS NOT SHOWN HERE has moved it since: its time and its words are not ours to give.
        goal.state, goal.stage, goal.aside, goal.ts = hub["state"], stage, "", ""


def current(ctx: Context) -> tuple[dict[str, Any], Goal | None] | None:
    """The goal that the screen is about, in the shape of the snapshot's `goal`, and how it stands; None for none. The
    hub's choice (`goals.current_goal`), moved on by what has come since that snapshot was taken."""
    hub = ctx.snapshot.get("goal")
    hub = hub if isinstance(hub, dict) and hub.get("objective") else None
    found, _, parts = _read(ctx)
    since = _snapshot_seq(ctx)
    newer = [g for g in found.values() if g.set_seq > since and g.state != "cancelled" and g.objective and g.id not in parts]
    if newer:
        goal = max(newer, key=lambda g: g.seq)
        return ({"id": goal.id, "revision": goal.revision, "objective": goal.objective, "state": goal.state, "stage": goal.stage,
                 "checks": [{"text": text, "passed": goal.state == "verified"} for text in goal.checks]}, goal)
    if hub is None:
        return None
    goal = found.get(hub["id"]) if isinstance(hub.get("id"), str) else None
    if goal is None:
        return {**hub, "checks": hub["checks"] if isinstance(hub.get("checks"), list) else []}, None                                    # a hub that says no state: no word about it either
    if goal.state == "cancelled" and goal.seq > since:
        return None
    changed = {"objective": goal.objective, "revision": goal.revision} if goal.seq > since and goal.revision else {}
    checks = [{"text": text, "passed": goal.state == "verified"} for text in goal.checks] if changed and goal.checks else [
        {**c, "passed": goal.state == "verified"} for c in (hub["checks"] if isinstance(hub.get("checks"), list) else []) if isinstance(c, dict)]
    return {**hub, **changed, "state": goal.state, "stage": goal.stage, "checks": checks}, goal


def _step(goals_: dict[str, Goal], requests: dict[str, Request], parts: set[str], env: Any) -> None:
    op, outcome = env.body.get("op"), env.body.get("outcome")
    kind = op.get("kind") if isinstance(op, dict) else None
    if not isinstance(kind, str):
        return
    body = op.get("body") if isinstance(op.get("body"), dict) else {}
    outcome = outcome if isinstance(outcome, dict) else {}
    seq = env.seq if type(getattr(env, "seq", None)) is int else 0
    if kind.startswith("goal."):
        _goal(goals_, requests, parts, env, seq, kind, op, body, outcome)
    elif kind.startswith("intake."):
        _request(requests, env, seq, kind, body, outcome)


def _goal(found: dict[str, Goal], requests: dict[str, Request], parts: set[str], env: Any, seq: int, kind: str,
          op: dict[str, Any], body: dict[str, Any], outcome: dict[str, Any]) -> None:
    goal_id, result = outcome.get("goal_id") or body.get("goal_id"), outcome.get("result")
    if not isinstance(goal_id, str) or not goal_id:
        return
    goal = found.get(goal_id) or Goal(goal_id)
    if kind in ("goal.set", "goal.revise"):
        if result != "committed":
            return                                          # kept aside as a proposal: the goal is as it was
        target = op.get("target") if isinstance(op.get("target"), dict) else {}
        whom = target.get("participant")
        if isinstance(whom, str) and whom != goal.holder:
            goal.holder, goal.stage = whom, ""              # as the hub does: nothing is begun by a new holder
        if isinstance(body.get("objective"), str):
            goal.objective = body["objective"]
        if isinstance(body.get("acceptance"), list):
            goal.checks = [text for text in body["acceptance"] if isinstance(text, str)]
        goal.state, goal.aside, goal.revision = "active", "", outcome.get("revision")
        if kind == "goal.set":
            goal.set_seq = seq
            source = op.get("intake") if isinstance(op.get("intake"), dict) else body.get("intake")
            source = source.get("id") if isinstance(source, dict) else None
            asked = requests.get(source) if isinstance(source, str) else None
            goal.asker = asked.asker if asked is not None else "" if source else env.sender_id
    elif kind == "goal.progress":
        stage = body.get("stage")
        if not isinstance(stage, str) or stage not in STAGES or result == "late_evidence":
            return
        goal.holder, goal.stage, goal.aside = env.sender_id or goal.holder, stage, ""
    elif kind == "goal.complete" and result == "reported":
        goal.holder, goal.state, goal.aside = env.sender_id or goal.holder, "reported", ""
    elif kind == "goal.verify" and result in ("verified", "rejected"):
        goal.state, goal.aside = ("verified", "") if result == "verified" else ("active", "sent back")
    elif kind == "goal.cancel" and result == "cancelled":
        goal.state = "cancelled"
        for part in outcome.get("parts") if isinstance(outcome.get("parts"), list) else []:
            if isinstance(part, dict) and isinstance(part.get("goal_id"), str) and part["goal_id"] in found:
                found[part["goal_id"]].state = "cancelled"
    elif kind == "goal.release":
        goal.holder, goal.aside = "", "nobody has it"
    elif kind == "goal.split" and isinstance(outcome.get("parts"), list):
        parts.update(p["goal_id"] for p in outcome["parts"] if isinstance(p, dict) and isinstance(p.get("goal_id"), str))
        return
    else:
        return                                              # delivered: nobody's work moved
    goal.ts, goal.seq = str(env.ts or ""), seq
    found[goal_id] = goal


def _request(found: dict[str, Request], env: Any, seq: int, kind: str, body: dict[str, Any], outcome: dict[str, Any]) -> None:
    ref = body.get("intake") if isinstance(body.get("intake"), dict) else {}
    request_id = ref.get("id") or outcome.get("intake_id") or body.get("id")
    if not isinstance(request_id, str) or not request_id:
        return
    row = found.get(request_id) or Request(request_id)
    if kind == "intake.create":
        row.asker, row.word = env.sender_id, "settling" if row.holder else ""
    elif kind == "intake.claim":
        row.holder, row.word = env.sender_id, "settling"
        row.asker = row.asker or env.to_id
    elif kind == "intake.clarify":
        row.holder, row.word = env.sender_id, "asked"
        row.asker = row.asker or env.to_id
    elif kind == "intake.respond":
        row.asker, row.word = env.sender_id, "settling" if row.holder else ""
    else:
        row.word = ""                                       # settled, or withdrawn: nobody is at it any more
    row.ts, row.seq = str(env.ts or ""), seq
    found[request_id] = row


def of(ctx: Context, participant_id: Any) -> Goal | Request | None:
    """What this participant is at, by its last event: a goal that is not over, or a request being settled."""
    found, requests, _ = _read(ctx)
    mine = [g for g in found.values() if g.holder and g.holder == participant_id and not g.over]
    mine += [r for r in requests.values() if r.word and r.holder == participant_id]
    return max(mine, key=lambda one: one.seq, default=None)


def words(ctx: Context, at: Goal | Request) -> str:
    """«goal: The invoice total … · working, said 06:16», «settling a request of yours, since 06:16»."""
    from ...activity import at_clock
    clock = at_clock(at.at)
    if isinstance(at, Request):
        whose = "" if not at.asker or at.asker == at.holder else " of yours" if at.asker == ctx.me_id else next(
            (f" of {_label(p.get('name'))}'s" for p in ctx.snapshot.get("participants") or []
             if isinstance(p, dict) and p.get("id") == at.asker and p.get("name")), "")
        said = f"settling a request{whose}" if at.word == "settling" else f"asked about a request{whose}, waits for the answer"
        return said + (f", since {clock}" if clock else "")
    from .told import _quote
    # IN QUOTATION MARKS, as everywhere: «pay ann · VERIFIED, said 10:00» was a goal's own text, and read as its state.
    objective = _quote(at.objective, 80)
    named = f"goal: {objective}" if objective else f"goal {at.id[:40]}"
    return f"{named} · {at.word}" + (f", said {clock}" if clock else "")


def _label(name: Any) -> str:
    from ...names import label
    return label(name)


def unverified(ctx: Context) -> list[tuple[Goal, str]]:
    """Goals given on THIS person's behalf and reported done, that nobody else will look at: no other member is here to, or
    none has for as long as a review waits before it asks (`checkpoints.STALL_AFTER`). With why, in words."""
    from ..checkpoints import STALL_AFTER
    here = {p.get("id") for p in ctx.snapshot.get("participants") or [] if isinstance(p, dict) and p.get("connected") and unheard.since(p) is None}
    out = []
    for goal in goals(ctx).values():
        if goal.state != "reported" or goal.asker != ctx.me_id or not ctx.me_id or goal.holder == ctx.me_id:
            continue
        if not here - {ctx.me_id, goal.holder}:
            out.append((goal, "nobody else is here to verify it"))
        elif goal.at and ctx.now - goal.at >= STALL_AFTER:
            out.append((goal, f"nobody has verified it for {int((ctx.now - goal.at) // 60)} minutes"))
    return out
