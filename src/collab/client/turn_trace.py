"""The trace record of one model turn, and of one choice of who has work next (G7.7).

ONE FOR A TURN, whatever became of it: written where a turn's reservation is SETTLED (`paid_turn.Paid._end`), which
happens once for each, for one that a dead listener left open as well; and where a conversation worker's attempt ends
(`worker_service.Conversation._log_turn`). A turn of which nothing left this machine is no turn and has none. NEVER TWO:
the end is on disk before the record is written, so a process that dies just between them leaves none.

WHAT IT CAME TO, AS THE MODEL ANSWERED IT, in one word: `action`, it proposed or said something; `no_action`, it answered
and there was nothing in it; `failed`, with the class of the failure; `uncertain`, nobody was there to see. NOT what
became of a proposal: that is in `worker.log`, by kind. So `no_action` is a call to look into, and no proof of waste.

NO WORD OF ANYBODY'S: ids, figures and the vocabulary of `orchestration_schema`. `op` is the operation that asked for the
turn's budget, whose own record the hub writes, so the two are one thread. Costs nothing while `diagnostics_trace` is off.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import diagnostics

#: A worker's attempt, by the word its line in `worker.log` has. `skipped-local` called no model.
_WORKER = {"output": "action", "no-op": "no_action", "cancelled": "uncertain", "invalid": "failed", "failed": "failed"}


def _ended(op: str, outcome: str, *, seconds: Any = None, error: str = "", used: Any = None, attempt: int | None = None) -> None:
    from ..orchestration_schema import TRACE_ERROR_CLASSES
    figures = used if isinstance(used, dict) else {}
    tokens = {name: int(figures[key]) for name, key in (("tokens_in", "input"), ("tokens_out", "output"))
              if type(figures.get(key)) in (int, float) and figures[key] >= 0}
    diagnostics.trace("turn.ended", op=op, stage="turn", outcome=outcome, attempt=attempt,
                      dur_ms=None if seconds is None else seconds * 1000,
                      error_class=(error if error in TRACE_ERROR_CLASSES else "other") if outcome == "failed" else None, **tokens)


def paid(profile: Any, op_id: str, outcome: Any) -> None:
    """A reserved turn is over. `outcome`: the reasoner's, None where nobody saw how it ended. Never raises."""
    try:
        if not diagnostics.tracing_enabled():
            return
        from ..orchestration_schema import new_op_id
        from .reasoner import AUTH, CUT, LATE, REFUSED, SILENT
        if diagnostics._root is None:                       # `collab ask --explain` asks in a process of its own
            from .daemon_files import DaemonPaths
            diagnostics.begin(DaemonPaths(profile.dir).root, "dashboard")
        op_id = op_id or new_op_id()
        if outcome is None:
            _ended(op_id, "uncertain")
        elif outcome.ok:
            _ended(op_id, "action" if outcome.actions or outcome.answer else "no_action", seconds=outcome.wall, used=outcome.usage)
        else:
            error = {AUTH: "auth", LATE: "timeout", SILENT: "timeout", CUT: "cut", REFUSED: outcome.detail}.get(outcome.status, "other")
            _ended(op_id, "failed", seconds=outcome.wall, error=error, used=outcome.usage)
    except Exception:                                         # noqa: BLE001 – a record is never worth a turn
        pass


def worker(phase: str, outcome: str, *, seconds: float, usage: Any = (), kind: str = "", op: str = "", attempt: int = 0) -> None:
    """A conversation worker's attempt is over. Never raises. `phase` «reserved»: no provider was started. `op`: the
    operation it was an attempt at, which each retry of the turn has too (`worker.Store.reserve_turn`)."""
    try:
        if phase == "reserved" or outcome not in _WORKER or not diagnostics.tracing_enabled():
            return
        from ..orchestration_schema import new_op_id
        from ..telemetry import number
        used: dict[str, float] = {}
        said = [figures for figures in usage if isinstance(figures, dict)]
        # INPUT IS ALL OF IT: the cached part is kept beside it, not within. But where an answer names no input, the
        # rest would pass for the whole, and then none is told.
        for key, first, more in (("input", "tokens_in", ("tokens_cached", "tokens_cache_write")), ("output", "tokens_out", ())):
            if said and all(number(figures.get(first)) is not None for figures in said):
                used[key] = sum(number(figures.get(name)) or 0 for figures in said for name in (first, *more))
        _ended(op or new_op_id(), _WORKER[outcome], seconds=seconds, error=kind, used=used, attempt=attempt or None)
    except Exception:                                         # noqa: BLE001
        pass


def chosen(op_id: str, choice: Any, first: Any, seconds: float) -> None:
    """The scheduler was asked who has a goal next (`scheduler.choose`), and `first` has it, or, with None, a person was told
    instead. Never raises.

    With nobody able, why: what kept them out, as classes, never who. A figure that is missing or old is `stale_quota`,
    which more quota does not mend. With somebody able and a person told all the same, the choice is the person's."""
    try:
        codes = {reason.code for row in choice.others for reason in row.reasons}
        why = [name for name, found in (("skill_missing", codes & {"no_skill", "skill_withdrawn", "skills_unknown", "skills_private", "skills_stale"}),
                                        ("stale_quota", bool(choice.unsure))) if found]
        left = getattr(first, "quota_left", None)
        diagnostics.trace("schedule.chosen", op=op_id, stage="schedule", dur_ms=seconds * 1000,
                          outcome="ok" if first is not None else "needs_local_action" if choice.ranked else "unavailable",
                          reason="capacity_ok" if first is not None or choice.ranked else ",".join([*why, "no_capacity"]),
                          used_pct=None if left is None else int(min(max(100 - left, 0), 100)))
    except Exception:                                         # noqa: BLE001
        pass


__all__ = ["chosen", "paid", "worker"]
