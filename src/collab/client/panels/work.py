"""Who works on which goal, as far as the events THIS viewer received say it.

TEAM said «activity unknown» of an agent that had just reported progress on a goal, and «idle · waiting to be woken» of
another that was working on one: a goal's own events were read for the goal's panel alone.

NOTHING IS INFERRED. Each word here is one event's, with the time of it, and a viewer who was not shown the event is told
nothing: a report goes to the goal's holder and to whoever set it (`operations`, audience «target»), and it is no panel's
business to say on a third screen that there was one.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import Context, visible

#: A stage as its holder reported it, in the words of a row that already names the goal.
STAGES = {"started": "started", "working": "working", "blocked": "BLOCKED", "stopped": "STOPPED",
          "finished_anyway": "finished, though it was taken back", "uncertain": "not known to have reached it"}
#: What needs somebody to look, wherever it is drawn.
WANTS = ("BLOCKED", "STOPPED", "sent back", STAGES["uncertain"])


GIVEN = "given, not begun"


@dataclass(slots=True)
class Goal:
    id: str
    holder: str = ""            # the participant's id; "" where no event has named one
    objective: str = ""
    word: str = GIVEN
    ts: str = ""                # of its last event, as the hub wrote it: read as a time only for the few that are drawn
    nth: int = 0                # which of the events that was: the later word is the one that stands

    @property
    def at(self) -> float:
        from ...goal_evidence import _when
        return _when(self.ts) or 0.0

    @property
    def over(self) -> bool:
        return self.word in ("verified", "cancelled")


def goals(ctx: Context) -> dict[str, Goal]:
    """Every goal that an event here names, as the last of them left it. Read once for each frame that is laid out."""
    found = ctx.__dict__.get("_goals")
    if found is None:
        found = {}
        for nth, env in enumerate(visible(ctx)):
            if env.kind == "op" and isinstance(env.body, dict):
                _step(found, env, nth)
        ctx.__dict__["_goals"] = found
    return found


def _step(found: dict[str, Goal], env: Any, nth: int) -> None:
    op, outcome = env.body.get("op"), env.body.get("outcome")
    kind = op.get("kind") if isinstance(op, dict) else None
    if not isinstance(kind, str) or not kind.startswith("goal."):
        return
    body = op.get("body") if isinstance(op.get("body"), dict) else {}
    outcome = outcome if isinstance(outcome, dict) else {}
    goal_id, result = outcome.get("goal_id") or body.get("goal_id"), outcome.get("result")
    if not isinstance(goal_id, str) or not goal_id:
        return
    goal = found.get(goal_id) or Goal(goal_id)
    if kind in ("goal.set", "goal.revise"):
        if result != "committed":
            return                                      # kept aside as a proposal: the goal is as it was
        target = op.get("target") if isinstance(op.get("target"), dict) else {}
        if isinstance(target.get("participant"), str):
            goal.holder = target["participant"]
        if isinstance(body.get("objective"), str):
            goal.objective = body["objective"]
        goal.word = GIVEN if kind == "goal.set" or not goal.ts else "changed, not begun again"
    elif kind == "goal.progress":
        stage = body.get("stage")
        if not isinstance(stage, str) or stage not in STAGES or result == "late_evidence":
            return
        goal.holder, goal.word = env.sender_id or goal.holder, STAGES[stage]
    elif kind == "goal.complete" and result == "reported":
        goal.holder, goal.word = env.sender_id or goal.holder, "reported, waits for verification"
    elif kind == "goal.verify" and result in ("verified", "rejected"):
        goal.word = "verified" if result == "verified" else "sent back"
    elif kind == "goal.cancel" and result == "cancelled":
        goal.word = "cancelled"
        for part in outcome.get("parts") if isinstance(outcome.get("parts"), list) else []:
            if isinstance(part, dict) and isinstance(part.get("goal_id"), str) and part["goal_id"] in found:
                found[part["goal_id"]].word = "cancelled"
    elif kind == "goal.release":
        goal.holder, goal.word = "", "released, nobody has it"
    else:
        return                                          # delivered, cut into parts: nobody's work moved
    goal.ts, goal.nth = str(env.ts or ""), nth
    found[goal_id] = goal


def of(ctx: Context, participant_id: Any) -> Goal | None:
    """The goal this participant last had a word about, unless the hub's own snapshot says it is over."""
    snapshot = ctx.snapshot.get("goal")
    mine = [g for g in goals(ctx).values() if g.holder and g.holder == participant_id and not g.over
            and not (isinstance(snapshot, dict) and snapshot.get("id") == g.id and snapshot.get("state") in ("verified", "cancelled"))]
    return max(mine, key=lambda g: g.nth, default=None)


def words(goal: Goal) -> str:
    """«goal: The invoice total … · working, said 06:16»."""
    from ...activity import at_clock
    objective = " ".join(goal.objective.split())
    named = f"goal: {objective[:79] + '…' if len(objective) > 80 else objective}" if objective else f"goal {goal.id[:40]}"
    clock = at_clock(goal.at)
    return f"{named} · {goal.word}" + (f", said {clock}" if clock else "")


def standing(goal: dict[str, Any]) -> tuple[str, str]:
    """(how the goal of the snapshot stands, tone), by the hub's own word for it. ("", "accent") where it gives none."""
    state, stage = goal.get("state"), goal.get("stage")
    if state == "verified":
        return "VERIFIED", "good"
    if state == "reported":
        return "reported, waits for verification", "accent"
    if state == "active":
        word = STAGES.get(stage, "not begun") if isinstance(stage, str) else "not begun"
        return word, "warn" if word in WANTS else "accent"
    return "", "accent"
