"""The trace records of one launch or wake, written where each step happens (G7.2).

Plan 4.12's linked records: one operation is one thread of records across
processes, joined by its `op` id — `intent.received` and `op.submitted` in the
CLI that made the request, `op.received`, `thread.bound`, `wait` and
`launch.started` / `launch.failed` in the station, `suppressed_duplicate`
wherever a repeat was answered from the record, and `first_reply.seen` in the
issuing daemon when the new agent first speaks. `op.recorded` is the hub's.

Each duration is the WRITING process's own monotonic clock; no two clocks are
ever subtracted. Every word is from `orchestration_schema`'s trace vocabulary
(`diagnostics.trace` writes «other» for anything else, and counts it).

Nothing here costs anything while `diagnostics_trace` is off: every function
ends in `diagnostics.trace`, whose first act is the cached setting check.

THE CROSS-PROCESS EDGE is the hub's sequence number. `submit_op` answers
`{"operation": {"seq": S, …}}`; the CLI's `op.submitted` carries it as
`hub_seq`, and so does the station's `op.received` (the CLI and the
forwarding daemon both hand it over — the daemon has it as the op event's
own `seq`). The hub's `op.recorded` carries `seq` S, and `log_report`
orders every record with `hub_seq` S after it. Without it, records from two
processes share an op id and nothing else, and stay unordered.

`who` (a session pseudonym) is left unset by every emitter here: nothing that
reads these records needs to know which participant acted yet, and an id
that is not needed is not written.
"""
from __future__ import annotations

import time
from typing import Any

from .. import diagnostics


def since(began: float) -> int:
    return int((time.monotonic() - began) * 1000)


def begin_cli(profile: Any, op: dict[str, Any]) -> float:
    """Attach this CLI process to the session's record and write `intent.received`.

    The CLI writes beside its daemon, in the session's own diagnostics
    directory, as proc `dashboard` — the process a person types into. Returns
    the monotonic start for `submitted`.
    """
    try:
        if diagnostics._root is None:
            from .daemon_files import DaemonPaths
            diagnostics.begin(DaemonPaths(profile.dir).root, "dashboard")
    except Exception:                                         # noqa: BLE001
        pass
    diagnostics.trace("intent.received", op=op["op_id"], stage="intent", trigger="human_request",
                      kind=op.get("kind"))
    return time.monotonic()


def hub_seq_of(answer: Any) -> int | None:
    """The hub's sequence number for a recorded operation, from `submit_op`'s answer."""
    operation = answer.get("operation") if isinstance(answer, dict) else None
    seq = operation.get("seq") if isinstance(operation, dict) else None
    return seq if isinstance(seq, int) and not isinstance(seq, bool) and seq > 0 else None


def submitted(op: dict[str, Any], began: float, outcome: str, *, error_class: str | None = None,
              hub_seq: int | None = None) -> None:
    diagnostics.trace("op.submitted", op=op["op_id"], stage="op", dur_ms=since(began),
                      outcome=outcome, error_class=error_class, kind=op.get("kind"), hub_seq=hub_seq)


def received(op: dict[str, Any], *, hub_seq: int | None = None) -> None:
    diagnostics.trace("op.received", op=op["op_id"], stage="op", kind=op.get("kind"), hub_seq=hub_seq)


def duplicate(op_id: str, *, of: str, kind: str | None = None) -> None:
    """A repeat answered from the record: its own record id, linked to the original."""
    from ..orchestration_schema import new_op_id
    diagnostics.trace("suppressed_duplicate", op=new_op_id(), of=of, kind=kind)


def refused(op: dict[str, Any], state: str, error_class: str = "") -> None:
    diagnostics.trace("launch.failed", op=op["op_id"], stage="launch", outcome=state or "failed",
                      error_class=error_class or None, kind=op.get("kind"))


def bound(op_id: str, dur_ms: int) -> None:
    """The new participant enrolled: its own identity in the session."""
    diagnostics.trace("thread.bound", op=op_id, stage="thread", dur_ms=dur_ms, outcome="ok")


def waited(op_id: str, wait: str, dur_ms: int) -> None:
    diagnostics.trace("wait", op=op_id, wait=wait, dur_ms=dur_ms)


def started(op_id: str, dur_ms: int, *, profile: str = "", attempt: int = 1) -> None:
    diagnostics.trace("launch.started", op=op_id, stage="launch", dur_ms=dur_ms, outcome="ok",
                      profile=profile or None, attempt=attempt,
                      reason=f"profile:{profile}" if profile else None)


def failed(op_id: str, dur_ms: int, state: str, error_class: str = "", *, attempt: int = 1) -> None:
    diagnostics.trace("launch.failed", op=op_id, stage="launch", dur_ms=dur_ms,
                      outcome=state or "failed", error_class=error_class or None, attempt=attempt)


def reply_seen(op_id: str, dur_ms: int | None = None) -> None:
    diagnostics.trace("first_reply.seen", op=op_id, stage="goal", outcome="ok", dur_ms=dur_ms)
