"""What one reasoning turn asks, whether it may be asked, and what its answer is still worth (R3.7, plan 4.4).

WHAT IS PUT TO A MODEL: a goal's finding that the follow-up ladder sends to a
person, and nothing else. The ladder needs no model before that; and a debate is
in words, so it is never judged from pointers. Its summary has a turn of its own that
is given the words (`debate_summary`). The person is told all the same.

WHAT THE TURN HOLDS (`batch`): for each finding the goal, the evidence pointers
and who could take it – ids and figures. ONE THING IS SOMEBODY'S WORDS, the goal's
objective: cut to `OBJECTIVE_MAX` characters and cleaned of what a screen or a
reader could be fooled by. It is data and the prompt says so, but that is not what
protects anybody. What does is that the reasoner has no tools and can only answer
with typed actions, which are judged here again.

BEFORE IT IS ASKED (`preflight`): ONE TOKEN FOR EACH BYTE of our text. That is the
only count no tokenizer passes; ids and JSON take more tokens a character than prose
does, and three bytes a token was a guess. On top comes what the CLI puts in front,
which we never see and which differs by a factor of two and more: `CLI_TOKENS`, measured
with one paid turn each. `over_cap` is the check on it: a turn that reports more input
than its cap means that the number was wrong, and no other is asked until a person has
seen that. A CLI whose own prompt leaves nothing of the cap is asked nothing (`room`).

AFTER IT (`revalidate`): the state may have moved while the model thought. An action
is worth something only if what it was decided on still stands, to the revision.

WHAT WAITS (`Queue`): with the budget spent, findings are kept once each, on their
newest evidence, and the oldest that blocks work is put to a person as text.

PURE: no clock, no disk, no network, no settings, no model. The prompt's text comes
from whoever would send it (`cli_reasoner.prompt`), handed in.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..protocol import scrub
from .followup import HUMAN, Person
from .reasoner import QUESTION, Outcome, Turn
from .review_loop import MAX_FINDINGS, Finding

#: What each CLI's own prompt is taken to be. ONE PAID TURN EACH, 2026-12-22, with 2,026
#: bytes of ours (docs/settings.md has the table): claude reported 4,422 input tokens in
#: all and codex 8,803, so their own part was at most 3,916 and 8,297, were ours as few as
#: a token for four bytes. A seventh more on top, for a release that says a little more.
CLI_TOKENS = {"claude": 4_500, "codex": 9_500}

OBJECTIVE_MAX = 500
QUESTION_MAX = 300
EVIDENCE_MAX, CANDIDATES_MAX, TASKS_MAX = 4, 4, 4

FOLLOWUP, HANDOFF = "followup.sent", "task.handoff"

#: The conditions that mean work is stopped, and not only quiet.
BLOCKERS = ("holder_blocked", "holder_stopped", "holder_unreachable", "goal_unheld")

#: Why an action is worth nothing now. CLOSED: it is what the log says.
CODES = ("ok", "not_allowed", "subject_gone", "revision_moved", "evidence_moved", "stage_changed", "promised",
         "holder_changed", "target_gone", "target_not_heard_from", "not_a_candidate")

Key = tuple[str, str, int]


@dataclass(frozen=True)
class Case:
    """One finding as the turn sees it, and as the state stood when it was asked."""

    finding: Finding
    why: str                                                # the ladder's reason for a person
    goal: Mapping[str, Any]                                 # as `GET /goals/{id}` serves it
    candidates: tuple[str, ...] = ()                        # who could take it, the scheduler's order
    tasks: tuple[Mapping[str, Any], ...] = ()               # its holder's: id, owner_id, updated_at
    since: float = 0.0                                      # when it was first queued

    @property
    def key(self) -> Key:
        return (self.finding.subject, self.finding.condition, self.finding.evidence_revision)


@dataclass(frozen=True)
class State:
    """The same things, read again after the turn. An id that is missing is gone."""

    goals: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    tasks: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    people: Mapping[str, Person] = field(default_factory=dict)


@dataclass(frozen=True)
class Batch:
    turn: Turn | None = None
    cases: tuple[Case, ...] = ()
    #: Too large even alone: a turn will never hold it, so a person has it and no turn.
    never: tuple[Case, ...] = ()


def worth_a_turn(finding: Finding, do: str) -> bool:
    return do == HUMAN and finding.subject_kind == "goal" and not finding.about.private


def whole(text: str) -> str:
    """With a mark for each half of a character, which the hub takes in a text and nobody can send."""
    return "".join("\ufffd" if "\ud800" <= ch <= "\udfff" else ch for ch in text)


def _said(case: Case) -> dict[str, Any]:
    goal, found = case.goal, case.finding
    report = goal.get("report") if isinstance(goal.get("report"), Mapping) else {}
    evidence = [{k: e[k] for k in ("id", "kind", "result") if isinstance(e.get(k), str)}
                for e in report.get("evidence") or [] if isinstance(e, Mapping)]
    words = goal.get("objective")
    return {"goal": {"id": found.subject, "revision": goal.get("revision"), "state": goal.get("state"),
                     "stage": goal.get("stage") or "", "holder": goal.get("holder") or "",
                     "objective": whole(scrub(words)[:OBJECTIVE_MAX]) if isinstance(words, str) else ""},
            "condition": found.condition, "evidence_revision": found.evidence_revision, "why": case.why,
            "evidence": evidence[-EVIDENCE_MAX:],
            # HOW OLD ITS EVIDENCE WAS when it arrived, where it waited out a cut on its holder's machine.
            **({"report_waited_s": report["held_s"]} if type(report.get("held_s")) is int and report["held_s"] > 0 else {}), "candidates": list(case.candidates[:CANDIDATES_MAX]),
            # NO REVISION OF A TASK. Its is the time it last changed, a number with a fraction,
            # and an action's is an integer: a model that was shown one gave it back, as it
            # should, and the contract refused every handoff there could be (found by the
            # first paid turns, 2026-12-22). `revalidate` compares it here instead.
            "tasks": [{"id": t["id"], "owner": t.get("owner_id")} for t in case.tasks[:TASKS_MAX]]}


def preflight(text: str, input_tokens: int, own_tokens: int) -> int:
    """How many tokens of the cap are left, by the count above; negative: do not ask."""
    return input_tokens - own_tokens - len(text.encode("utf-8", "surrogatepass"))


def _asked(chosen: Sequence[Case], request_id: str, state_version: int, output_tokens: int) -> Turn:
    # A handoff of a task can only be proposed where there is a task and somebody to take it.
    allowed = {FOLLOWUP} | ({HANDOFF} if any(c.tasks and c.candidates for c in chosen) else set())
    return Turn(request_id, "review.finding", state_version, {
        "findings": [_said(c) for c in chosen],
        "question": "For each finding: ask one question, hand a task on, or leave it to the person who has been told?"},
        frozenset(allowed), output_tokens=output_tokens)


def room(prompt: Callable[[Turn], str], input_tokens: int, own_tokens: int) -> int:
    """How many tokens a turn has for findings at all, after the CLI's own prompt and the
    text that every turn has."""
    return preflight(prompt(_asked((), "rq_0", 0, 1000)), input_tokens, own_tokens)


def batch(cases: Iterable[Case], request_id: str, state_version: int, *, prompt: Callable[[Turn], str],
          input_tokens: int, output_tokens: int, own_tokens: int) -> Batch:
    """The turn for the oldest cases that fit, in that order. The rest wait for the next."""
    def asked(chosen: Sequence[Case]) -> Turn:
        return _asked(chosen, request_id, state_version, output_tokens)
    chosen: list[Case] = []
    never: list[Case] = []
    for case in sorted(cases, key=lambda c: (c.since, c.key)):
        if preflight(prompt(asked([*chosen, case])), input_tokens, own_tokens) >= 0:
            chosen.append(case)
        elif preflight(prompt(asked([case])), input_tokens, own_tokens) < 0:
            never.append(case)
        else:
            break                                           # not a smaller one before an older one
    return Batch(asked(chosen) if chosen else None, tuple(chosen), tuple(never))


def _promises(goal: Mapping[str, Any]) -> set[tuple[Any, ...]]:
    """What its holder has promised, and kept. Not whether one is overdue: that changes with the
    time alone, and is the finding itself."""
    found = goal.get("promises") if isinstance(goal.get("promises"), (list, tuple)) else ()
    return {(str(p.get("evidence_kind")), str(p.get("due_at")), p.get("kept") is True) for p in found if isinstance(p, Mapping)}


def question(asked: str, rows: Sequence[tuple[int, str]], request_id: str, *, prompt: Callable[[Turn], str],
             input_tokens: int, output_tokens: int, own_tokens: int, reason: str = QUESTION) -> tuple[Turn | None, tuple[int, ...]]:
    """The turn for a person's question about the record, or for the summary of a debate (`reason`), and the
    seqs of the rows it holds: the newest that fit, in their order. (None, ()) where not one does.

    `rows`: (seq, its line) as `collab ask` prints them, which is what the asker may read."""
    def made(chosen: Sequence[tuple[int, str]]) -> Turn:
        return Turn(request_id, reason, max((seq for seq, _ in chosen), default=0), {
            "question": whole(scrub(asked)[:QUESTION_MAX]), "rows": [{"seq": seq, "line": whole(scrub(line))} for seq, line in chosen]},
            frozenset(), output_tokens=output_tokens)
    chosen: list[tuple[int, str]] = []
    for row in reversed(rows):
        if preflight(prompt(made([row, *chosen])), input_tokens, own_tokens) < 0:
            break
        chosen.insert(0, row)
    return (made(chosen), tuple(seq for seq, _ in chosen)) if chosen else (None, ())


def over_cap(outcome: Outcome, input_tokens: int) -> bool:
    """The provider counted more input than the turn may have: `CLI_TOKENS` is too low."""
    used = outcome.usage.get("input") if isinstance(outcome.usage, Mapping) else None
    return isinstance(used, (int, float)) and used > input_tokens


def revalidate(action: Mapping[str, Any], cases: Iterable[Case], after: State) -> str:
    """One of `CODES`: may this action still be considered, as things stand now?

    NOT permission to do it: the hub and the session's policy have their own say."""
    body = action.get("body") if isinstance(action.get("body"), Mapping) else {}
    if action.get("kind") == FOLLOWUP:
        case = next((c for c in cases if body.get("subject_kind") == "goal" and c.key == (
            body.get("subject"), body.get("condition"), body.get("evidence_revision"))), None)
        target = action.get("target") if isinstance(action.get("target"), Mapping) else {}
        to = target.get("participant")
        task: Mapping[str, Any] | None = None
        named = {*(case.candidates[:CANDIDATES_MAX] if case else ()), (case.goal.get("holder") if case else "") or ""} - {""}
    elif action.get("kind") == HANDOFF:
        case, task = next(((c, t) for c in cases for t in c.tasks[:TASKS_MAX] if t["id"] == body.get("task_id")), (None, None))
        to, named = body.get("to"), set(case.candidates[:CANDIDATES_MAX]) if case else set()
    else:
        return "not_allowed"
    if case is None:
        return "not_allowed"                                # about something the turn was not given
    goal = after.goals.get(case.finding.subject)
    if not isinstance(goal, Mapping) or goal.get("state") not in ("active", "reported"):
        return "subject_gone"
    if (goal.get("revision"), goal.get("state")) != (case.goal.get("revision"), case.goal.get("state")):
        return "revision_moved"
    if goal.get("evidence_seq") != case.finding.evidence_revision:
        return "evidence_moved"                             # news: the finding itself may be over
    # WHAT ITS HOLDER SAYS WITHOUT EVIDENCE moves neither of those (R10C-10), and is news too.
    if (goal.get("stage") or "") != (case.goal.get("stage") or ""):
        return "stage_changed"
    if _promises(goal) != _promises(case.goal):
        return "promised"
    if (goal.get("holder"), goal.get("assignment")) != (case.goal.get("holder"), case.goal.get("assignment")):
        return "holder_changed"
    if task is not None:
        now = after.tasks.get(task["id"])
        if not isinstance(now, Mapping):
            return "subject_gone"
        if now.get("owner_id") != task.get("owner_id"):
            return "holder_changed"
        if now.get("updated_at") != task.get("updated_at"):
            return "revision_moved"
    if to not in named:
        return "not_a_candidate"
    person = after.people.get(to)
    if person is None or person.removed or person.present is False:
        return "target_gone"
    # ITS HOLDER IS STILL ASKED (`followup._whom`); somebody new is not given it while nothing comes from them.
    return "target_not_heard_from" if person.unheard is not None and to != case.goal.get("holder") else "ok"


class Queue:
    """Findings that wait for a turn. In memory: a review pass finds again whatever is
    still so, and only `told` has to outlive a restart (`turn_runner` keeps it)."""

    def __init__(self, told: Iterable[Key] = (), *, most: int = MAX_FINDINGS) -> None:
        self._cases: dict[tuple[str, str], Case] = {}
        self.told, self.most, self.dropped = set(told), most, 0

    def __len__(self) -> int:
        return len(self._cases)

    @property
    def cases(self) -> tuple[Case, ...]:
        return tuple(sorted(self._cases.values(), key=lambda c: (c.since, c.key)))

    def offer(self, case: Case, now: float) -> bool:
        """Keep it, once. Newer evidence takes the place of older and starts to wait now;
        the same finding again keeps its place, with the state as it is now. False: full."""
        place = (case.finding.subject, case.finding.condition)
        held = self._cases.get(place)
        if held is not None and held.finding.evidence_revision > case.finding.evidence_revision:
            return True                                     # an old reading that came late
        if held is None and len(self._cases) >= self.most:
            self.dropped += 1                               # found again at the next pass, if it is still so
            return False
        self._cases[place] = replace(case, since=held.since if held is not None and held.key == case.key else now)
        return True

    def keep_only(self, keys: Iterable[Key]) -> None:
        """Forget what the last whole pass did not find any more."""
        wanted = set(keys)
        self._cases = {place: case for place, case in self._cases.items() if case.key in wanted}
        self.told &= wanted

    def take(self, cases: Iterable[Case]) -> None:
        """They were asked: out of the queue, unless their evidence has moved since."""
        for case in cases:
            place = (case.finding.subject, case.finding.condition)
            if place in self._cases and self._cases[place].key == case.key:
                del self._cases[place]

    def blocker(self, now: float) -> tuple[Case, str] | None:
        """The oldest finding that stops work and that nobody was told of while the budget was
        spent, with the text for a person. The caller says it, then calls `was_told`."""
        case = next((c for c in self.cases if c.finding.condition.partition(".")[0] in BLOCKERS and c.key not in self.told), None)
        if case is None:
            return None
        minutes = max(0, int((now - case.since) // 60))
        waits = len(self._cases) - 1
        return case, (f"{scrub(case.finding.subject)[:64]} has waited {minutes} min for a reasoning turn, and the budget is "
                      f"spent: {case.finding.condition.replace('_', ' ')}. Please look at it"
                      + (f"; {waits} more finding{'' if waits == 1 else 's'} wait{'s' if waits == 1 else ''}" if waits else "") + ".")

    def was_told(self, case: Case) -> None:
        self.told.add(case.key)


__all__ = ["BLOCKERS", "Batch", "CLI_TOKENS", "CODES", "Case", "FOLLOWUP", "HANDOFF", "Queue", "State", "batch",
           "over_cap", "preflight", "question", "revalidate", "room", "worth_a_turn"]
