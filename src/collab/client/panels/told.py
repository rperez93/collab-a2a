"""CONVERSATION in a person's words: what was said, and once, in words, what collab recorded of the work.

Each recorded operation was a row of its own with its id: of fifteen rows on the first screen of a goal none was something
that somebody had said («requested intake.clarify (op_0dcdd38f)», «reported launch op_2952f906 reserved»). So here:

- a message is as it always was;
- an operation that tells a person something is said as one would say it, WITHOUT its id, behind the name of whoever did
  it, which has a column of its own;
- one that only carries another along (`CARRIED`) has no row. TIMELINE, on key `4`, has every one, each with its id;
- WHAT NEEDS SOMEBODY ALWAYS HAS A ROW: blocked, stopped, sent back, cancelled, paused, a launch that did not happen;
- A KIND WITH NO WORDS HERE KEEPS THE LINE IT HAD. Left out, whatever the next version records would be on no screen.

WHOSE WORDS ARE WHOSE. A name in a sentence goes through `names.label`, and what a person or an agent wrote stands in “…”,
cut, on one line, with every such mark inside it made another: neither can go on in collab's voice.
"""
from __future__ import annotations

from typing import Any

from . import Context, visible

#: No row: what it leads to is said by another, or stands in a panel of its own. A launch by the join, a reviewer by TEAM,
#: a request's claim by the question or the goal that follows, a goal's delivery by its line under GOAL and `goal show`.
CARRIED = frozenset({"launch.request", "wake.request", "intake.claim", "intake.ready", "goal.ack", "review.assign",
                     "budget.reserve", "budget.settle", "budget.release"})
#: A launch or a wake that goes as it should. Any other state of one is said: it is where somebody has to look.
AS_IT_SHOULD = frozenset({"requested", "reserved", "started", "joined", "attached", "submitted", "acknowledged"})
WORDS = 160
SKIP = ""


def _quote(value: Any, limit: int = WORDS) -> str:
    """Somebody's words, or "" for none."""
    from ...names import words
    return words(value, limit)


def _with(text: str, *words: Any) -> str:
    return ": ".join([text, *(w for w in map(_quote, words) if w)])


class Teller:
    """`line(env)`: the row's words; None for today's own line; `SKIP` for no row. One for each frame that is laid out."""

    def __init__(self, ctx: Context) -> None:
        from .work import goals
        self.names = {p["id"]: str(p["name"]) for p in ctx.snapshot.get("participants") or []
                      if isinstance(p, dict) and isinstance(p.get("id"), str) and p.get("name")}
        self.goals = goals(ctx)
        #: This viewer's own repository: whoever joins from it is not said to come from somewhere.
        self.repo = next((p.get("repo") for p in ctx.snapshot.get("participants") or []
                          if isinstance(p, dict) and p.get("id") == ctx.me_id), None)
        #: Whom a launch or a wake was for, by its operation: its outcome names the operation alone.
        self.meant: dict[str, str] = {}
        #: The policy revisions that a pause or its lifting made, of those whose operation is here to be said.
        self.pauses: set[int] = set()
        for env in visible(ctx):
            op = env.body.get("op") if env.kind == "op" and isinstance(env.body, dict) else None
            if isinstance(op, dict) and op.get("kind") in ("assignments.pause", "assignments.resume"):
                done = env.body.get("outcome")
                # ONLY ONE THAT DID SOMETHING: a pause of a paused session is answered with the revision that stands, which
                # another act made, and the line of that act had no row any more.
                if isinstance(done, dict) and done.get("result") in ("paused", "resumed") and type(done.get("policy_revision")) is int:
                    self.pauses.add(done["policy_revision"])
            if isinstance(op, dict) and op.get("kind") in ("launch.request", "wake.request") and isinstance(op.get("op_id"), str):
                body = op.get("body") if isinstance(op.get("body"), dict) else {}
                target = op.get("target") if isinstance(op.get("target"), dict) else {}
                self.meant[op["op_id"]] = self.name(target.get("participant")) if op["kind"] == "wake.request" else \
                    self.word(body.get("slot") or body.get("agent_kind") or "")

    @staticmethod
    def word(name: Any) -> str:
        from ...names import label
        return label(name) if isinstance(name, str) and name else ""

    def name(self, participant: Any, env: Any = None) -> str:
        """A participant's name; "" for nobody, and «someone» for one that neither the roster nor the event names."""
        if not isinstance(participant, str) or not participant:
            return ""
        from ...protocol import named_in
        found = self.names.get(participant) or (named_in(env).get(participant) if env is not None else "")
        return self.word(found) or "someone who is not here"

    def goal(self, goal_id: Any) -> str:
        """«the goal» while there is one, and which of them where there are several."""
        if len(self.goals) < 2 or not isinstance(goal_id, str):
            return "the goal"
        known = self.goals.get(goal_id)
        from ...protocol import scrub
        return f"the goal {_quote(known.objective, 48) if known and known.objective else scrub(goal_id)[:40]}"

    def line(self, env: Any) -> str | None:
        if not isinstance(env.body, dict):
            return None
        if env.kind == "hello":
            repo = env.body.get("repo")
            focus = _quote(env.body.get("focus"), 80)
            return "joined" + (f" from {self.word(repo)}" if repo and repo != self.repo else "") + (f": {focus}" if focus else "")
        if env.kind == "task":
            return self.task(env.body)
        if env.kind == "presence" and type(env.body.get("policy_revision")) is int and env.body["policy_revision"] in self.pauses:
            # ONE ACT, ONE ROW. The hub says a pause twice, as the operation and, for whoever reads no operations, as a line to
            # everybody. The operation's row stays: it says what stops, and is loud. Alone, the hub's line has its row.
            return SKIP
        if env.kind != "op":
            return None
        op = env.body.get("op") if isinstance(env.body.get("op"), dict) else {}
        kind = op.get("kind")
        if not isinstance(kind, str):
            return None
        if kind in CARRIED:
            return SKIP                                 # whatever its fields hold
        body = op.get("body") if isinstance(op.get("body"), dict) else {}
        outcome = env.body.get("outcome") if isinstance(env.body.get("outcome"), dict) else {}
        if kind in ("launch.status", "wake.status"):
            return self.launch(kind, body)
        if kind.startswith("intake."):
            return self.request(kind, body, env)
        if kind.startswith("goal."):
            return self.of_a_goal(kind, op, body, outcome, env)
        if kind.startswith("assignments.") and outcome.get("result") in ("already_paused", "already_running", "another_pause"):
            return SKIP                                 # nothing was paused by it, or lifted: «lifted the pause» stood there for one that was not
        if kind == "assignments.pause":
            return _with("PAUSED the session: no new goal, launch or wake", body.get("reason"))
        if kind == "assignments.resume":
            return _with("lifted the pause", body.get("reason"))
        if kind == "dispute.open":
            return _with("asks that a disagreement be decided", body.get("question"))
        if kind == "decision.record":
            return _with("decided", body.get("chosen"), body.get("rationale"))
        return None

    def launch(self, kind: str, body: dict[str, Any]) -> str | None:
        state = body.get("state")
        if not isinstance(state, str):
            return None
        if state in AS_IT_SHOULD:
            return SKIP
        who = self.meant.get(body.get("of") if isinstance(body.get("of"), str) else "") or "an agent"
        verb = "start" if kind == "launch.status" else "wake"
        how = {"failed": f"could not {verb} {who}", "unavailable": f"could not {verb} {who}: it cannot be started here",
               "uncertain": f"cannot tell whether {who} was {'started' if verb == 'start' else 'woken'}",
               "needs_local_action": f"needs somebody at that machine to {verb} {who}"}.get(state)
        if how is None:
            return None
        from ...orchestration_schema import ERROR_CLASSES
        why = body.get("class")
        return _with(how + (f" ({why.replace('_', ' ')})" if isinstance(why, str) and why in ERROR_CLASSES and why != "other" else ""), body.get("detail"))

    def request(self, kind: str, body: dict[str, Any], env: Any) -> str | None:
        """Told to its two parties alone, by the hub (`operations`, audience «intake»). What was asked for is not in the event."""
        if kind == "intake.create":
            who = self.name(env.to_id, env) if env.to_id and env.to_id != env.sender_id else "the team"
            return f"asked {who} again, in other words" if body.get("supersedes") else f"asked {who} for something"
        if kind == "intake.clarify":
            return _with("asked", body.get("question"))
        if kind == "intake.respond":
            return _with("answered", body.get("answer"))
        if kind == "intake.cancel":
            return _with("withdrew the request", body.get("reason"))
        return None

    def of_a_goal(self, kind: str, op: dict[str, Any], body: dict[str, Any], outcome: dict[str, Any], env: Any) -> str | None:
        from ...protocol import _chose
        target = op.get("target") if isinstance(op.get("target"), dict) else {}
        holder, result = target.get("participant"), outcome.get("result")
        goal = self.goal(outcome.get("goal_id") or body.get("goal_id"))
        whom = "" if not holder else "themselves" if holder == env.sender_id else self.name(holder, env)
        if result in ("conflict", "dispute"):
            return f"would have changed {goal}, and somebody else had: that is kept aside until it is settled"
        if kind == "goal.set" and result == "committed":
            return _with("set a goal" + (f" for {whom}" if whom else ", which nobody has yet"), body.get("objective"))
        if kind == "goal.revise" and result == "committed":
            if isinstance(outcome.get("chosen"), dict):
                return f"{goal} was {_chose(outcome['chosen'], body.get('chosen'))}"
            if isinstance(body.get("objective"), str) or isinstance(body.get("acceptance"), list):
                return _with(f"changed {goal}" + (f", now for {whom}" if whom else ""), body.get("objective"), body.get("reason"))
            return _with(f"gave {goal} to {whom}", body.get("reason")) if whom else None
        if kind == "goal.split" and isinstance(outcome.get("parts"), list):
            left = [p for p in outcome["parts"] if isinstance(p, dict) and p.get("did") != "cancelled"]
            return f"cut {goal} into {len(left)} parts"
        if kind == "goal.cancel" and result == "cancelled":
            parts = len(outcome["parts"]) if isinstance(outcome.get("parts"), list) else 0
            return _with(f"CANCELLED {goal}" + (f" and its {parts} part{'' if parts == 1 else 's'}" if parts else ""), body.get("reason"))
        if kind == "goal.progress":
            stage = body.get("stage")
            said = {"started": f"began {goal}", "working": f"is working on {goal}", "blocked": f"is BLOCKED on {goal}",
                    "stopped": f"STOPPED on {goal}", "finished_anyway": f"finished {goal}, though it had been taken back",
                    "uncertain": f"cannot tell whether {goal} reached its agent"}.get(stage if isinstance(stage, str) else "")
            late = " – after it had changed hands" if result == "late_evidence" else ""
            return None if said is None else _with(said + late, body.get("note"))
        if kind == "goal.complete" and result == "reported":
            from ...protocol import scrub
            shown = [f"{e['kind']} {scrub(str(e.get('id') or ''))[:12]}" for e in body.get("evidence") or []
                     if isinstance(e, dict) and e.get("kind") in ("commit", "test", "pr", "review")] \
                if isinstance(body.get("evidence"), list) else []
            return f"reported {goal} done" + (f" ({', '.join(shown[:3])})" if shown else "")
        if kind == "goal.verify" and result in ("verified", "rejected"):
            from ...parties import LABEL
            did = f"verified {goal}" if result == "verified" else f"REJECTED what was reported of {goal}: it goes on"
            return _with(did + (f" ({LABEL})" if outcome.get("same_machine") is True else ""), body.get("note"))
        if kind == "goal.release":
            return _with(f"let go of {goal}: nobody has it now", body.get("reason"))
        return None

    def task(self, body: dict[str, Any]) -> str | None:
        """Without the id where the title says which; whatever has no words here keeps its line, state and id."""
        title, action = _quote(body.get("title"), 80), body.get("action")
        if not title or not isinstance(action, str):
            return None
        if action == "verify":
            from ...parties import LABEL
            did = {"verified": "verified the task", "rejected": "REJECTED what was reported of the task"}.get(str(body.get("result")))
            return None if did is None else f"{did} {title}" + (f" ({LABEL})" if body.get("same_machine") is True else "")
        did = {"propose": "proposed the task", "claim": "took the task", "report": "reported on the task", "complete": "reported on the task",
               "fail": "FAILED the task", "cancel": "CANCELLED the task", "release": "let go of the task"}.get(action)
        if did is None:
            return None
        from ...protocol import short_state
        state = short_state(str(body.get("state") or "")) if action in ("report", "complete") else ""
        return f"{did} {title}" + (f": {state.replace('_', ' ')}" if state else "")


#: By how `Teller` begins what somebody has to look at.
_LOUD = ("PAUSED", "CANCELLED", "REJECTED", "FAILED", "STOPPED", "is BLOCKED", "could not", "cannot tell", "needs somebody", "would have")


def loud(line: Any) -> bool:
    return isinstance(line, str) and line.startswith(_LOUD)


def shown(ctx: Context) -> tuple[list[Any], dict[int, str]]:
    """The events that have a row in CONVERSATION, and the words of those that have words here, by their number."""
    teller, events, words = Teller(ctx), [], {}
    for env in visible(ctx):
        line = teller.line(env)
        if line == SKIP:
            continue
        events.append(env)
        if line is not None:
            words[id(env)] = line
    return events, words
