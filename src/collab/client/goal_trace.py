"""The trace records of goal delivery and of a refined request (G7.7's half).

Plan 4.12's linked records, written by the RECEIVING daemon (proc «daemon»):

* `goal.stored` – the goal is queued here and `goal.ack stored` sent;
* `goal.submitted` – its typing ARRIVED; `dur_ms` from stored, in this
  process's monotonic clock, pause included;
* `goal.refused` – refused at the moment of typing, `error_class`
  `stale_target`, `denied` (a policy or consent «no») or `other`;
* `goal.held` – held, not typed again: `outcome` `uncertain` (a send that
  may have landed) or `unavailable` (the agent was not in its pane, F13);
* `wait` `dependency` – it waited for a paused session, with how long;
* `suppressed_duplicate` – the feed replayed a goal already stored.

And on each party's daemon, for a refined request: `intake.asked`,
`intake.answered` (with a `wait` `clarification` from the question to its
answer, `parent` the question's op), and `intake.ready`.

EVERY RECORD IS LINKED BY `op`: the op that brought that revision of the goal
(`goal.set`, or the `goal.revise`), kept in its delivery row; for a request,
the intake op itself. IDS, DURATIONS AND CLASSES ONLY. An objective, a check,
a question and an answer never reach a record: nothing here is handed one.

Nothing costs anything while `diagnostics_trace` is off – every function ends
in `diagnostics.trace`, whose first act is the cached setting check – and
nothing here raises.
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any

from .. import diagnostics

#: An op id as the trace accepts it (`log_export.ID_SHAPES`). Anything else
#: – a row from before op ids were kept – writes no record at all rather than
#: one the export would show as «other».
_OP = re.compile(r"op_[0-9a-f]{4,32}")

#: Monotonic marks inside THIS process: when a goal was stored, when it first
#: waited for a pause, when a question was asked. Bounded: a daemon that never
#: sees the end of something must not keep it for ever.
_KEEP = 512
_marks: dict[tuple[str, str], float] = {}
_lock = threading.Lock()


def _mark(kind: str, key: str) -> None:
    with _lock:
        _marks.setdefault((kind, key), time.monotonic())
        while len(_marks) > _KEEP:
            _marks.pop(next(iter(_marks)))


def _since(kind: str, key: str, *, keep: bool = False) -> int | None:
    with _lock:
        began = _marks.get((kind, key)) if keep else _marks.pop((kind, key), None)
    return None if began is None else int((time.monotonic() - began) * 1000)


def _who(participant_id: str) -> str | None:
    try:
        return diagnostics.pseudonym(participant_id) if participant_id else None
    except Exception:                                         # noqa: BLE001
        return None


def _op(op_id: Any) -> str:
    return op_id if isinstance(op_id, str) and _OP.fullmatch(op_id) else ""


# ---- goal delivery -----------------------------------------------------------

def stored(op_id: str, *, seq: int = 0, issuer: str = "") -> None:
    if not (op := _op(op_id)):
        return
    _mark("stored", op)
    diagnostics.trace("goal.stored", op=op, stage="goal", who=_who(issuer),
                      seq=seq if isinstance(seq, int) and seq > 0 else None)


def duplicate(op_id: str) -> None:
    if not (op := _op(op_id)):
        return
    from ..orchestration_schema import new_op_id
    diagnostics.trace("suppressed_duplicate", op=new_op_id(), of=op)


def paused(op_id: str) -> None:
    """The goal waits for a paused session: marked once, said when it ends."""
    if op := _op(op_id):
        _mark("paused", op)


def submitted(op_id: str) -> None:
    if not (op := _op(op_id)):
        return
    waited = _since("paused", op)
    if waited is not None:
        diagnostics.trace("wait", op=op, wait="dependency", dur_ms=waited)
    diagnostics.trace("goal.submitted", op=op, stage="goal", dur_ms=_since("stored", op),
                      outcome="ok")


#: A refusal's class, from the state it was refused with.
def _refusal(state: str) -> str:
    if state.startswith("stale_target") or state == "other_thread":
        return "stale_target"
    if state.startswith("unreadable") or state in ("unsupported",):
        return "other"
    return "denied"


def refused(op_id: str, state: str) -> None:
    if not (op := _op(op_id)):
        return
    _since("stored", op)
    _since("paused", op)
    diagnostics.trace("goal.refused", op=op, stage="goal", outcome="failed",
                      error_class=_refusal(str(state or "")))


def held(op_id: str, *, absent: bool = False) -> None:
    if not (op := _op(op_id)):
        return
    diagnostics.trace("goal.held", op=op, stage="goal",
                      outcome="unavailable" if absent else "uncertain")


# ---- a refined request ---------------------------------------------------------

def intake_event(op: Any, outcome: Any) -> None:
    """`intake.asked` / `intake.answered` / `intake.ready` for one recorded
    intake op on the feed; the clarification wait from question to answer."""
    if not isinstance(op, dict) or not isinstance(outcome, dict):
        return
    op_id, result = _op(op.get("op_id")), outcome.get("result")
    if not op_id:
        return
    body = op.get("body") if isinstance(op.get("body"), dict) else {}
    question = str(body.get("question_id") or "")
    if op.get("kind") == "intake.clarify" and result == "asked":
        diagnostics.trace("intake.asked", op=op_id, stage="intake")
        if question:
            _mark("asked", question)
            _mark("asked_op:" + op_id, question)
    elif op.get("kind") == "intake.respond" and result == "answered":
        diagnostics.trace("intake.answered", op=op_id, stage="intake")
        waited = _since("asked", question) if question else None
        parent = _asked_op(question)
        if waited is not None:
            diagnostics.trace("wait", op=op_id, parent=parent, wait="clarification", dur_ms=waited)
    elif op.get("kind") == "intake.ready" and result == "ready":
        diagnostics.trace("intake.ready", op=op_id, stage="intake")


def _asked_op(question: str) -> str | None:
    with _lock:
        for (kind, key) in list(_marks):
            if key == question and kind.startswith("asked_op:"):
                _marks.pop((kind, key), None)
                return kind.split(":", 1)[1]
    return None


__all__ = ["duplicate", "held", "intake_event", "paused", "refused", "stored", "submitted"]
