"""The reasoning contract, the Python side (R3.6): a turn in, an outcome out, never executed.

The WIRE is the contract's own (`orchestration_schema`, plan 4.9): JSON lines
over a process's stdio — the daemon writes a `turn`, the reasoner answers
`progress` lines and one `result` (or an `error`), each checked by
`validate_reasoner_message`, each proposed action by `validate_action`,
closed to the operation specs so a reply can no more name a command than a
peer can. This module is the Python around that wire: what a caller asks
(`Turn`), what it gets back (`Outcome`), the one method every reasoner has
(`Reasoner.run`), the three bounds on reading a process (`read_turn`), and a
simulator a test can script (`FakeReasoner`). It is kept apart from the
worker's reply parser and imports nothing from `worker_runtime` (the plan:
«Keep orchestration schemas separate from the existing worker reply parser»).

NOTHING IN A REPLY IS EVER EXECUTED OR EVALUATED. Actions are typed REQUESTS;
the CALLER — the review loop, the ladder, the responder — revalidates each
against current state before it dispatches anything, because state may have
moved during the turn. The `reason` text and every string in an action are
DATA: print them only through `Outcome.said()` (the contract's display rule,
`orchestration_schema.shown`).

AN OUTCOME, NEVER AN EXCEPTION. Malformed, oversized and late output is
discarded and counted as one failed turn (4.9):

* `ok` — a valid `result` for this turn within the deadline, every action in
  `turn.allowed`;
* `malformed` — anything else that arrived: bad JSON, a `result` for another
  request, an action outside the spec, MORE than `MAX_ACTIONS`, or ONE action
  outside `turn.allowed` (the whole turn: partial acceptance is how one is
  smuggled through);
* `oversized` — one line past `MAX_REASONER_LINE` (64 KiB), the turn's own
  included (it is then not sent), or the whole output past
  `MAX_REASONER_OUTPUT` (256 KiB);
* `silent` — not a byte before the deadline; `late` — output, but no result
  before it;
* `refused` — the reasoner said `error` (its `code` is the class, the
  worker's own exit classes); `auth` — that error was `auth`, which holds that
  participant only; `unavailable` — the process could not start or ended
  without answering;
* `cut` — the answer came to our own limit of output tokens and is lost. Paid
  for, and no fault of the CLI's: the next turn does not wait for it.

USAGE the provider did not report is `"unknown"` — never 0 and never omitted:
the budget (R3.7) charges an unknown turn IN FULL until its window expires.
A turn that was never sent says so (`Outcome.sent`), and costs nothing.

THE THREE BOUNDS (CLAUDE.md, «Always measure»): a cap on one line (memory: a
megabyte with no newline is never buffered past the cap), a cap on the whole
exchange (CPU), and the deadline enforced while NOTHING arrives — the read
runs on a thread and the caller watches the clock, because a blocking read
cannot enforce a deadline by itself. WRITING the turn is under the same clock:
a child that never reads leaves the pipe full, and a plain write then waited
for as long as the child lived (review R6-9: 8 s on a 1 s deadline). The process runs in its OWN process
group, and the group is ended on every outcome, an interrupted caller
included.

NOT HERE: a provider adapter (`claude --print` and the rest — the daemon
lane's, once it factors the bounded process I/O out of `worker_runtime`),
prompts, token accounting (R3.7), and any model call.
"""

from __future__ import annotations

import json
import math
import os
import queue
import resource
import select
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from ..orchestration_schema import (MAX_ACTIONS, MAX_REASONER_LINE, MAX_REASONER_OUTPUT,
                                    REASONER_DEADLINE_MS, REASONER_VERSION, Invalid, shown,
                                    validate_reasoner_message)

#: Why a turn is asked — CLOSED. A caller that needs a new reason adds it here,
#: with its test, never ad hoc.
REASONS: dict[str, str] = {
    "review.finding": "R3.1/R3.4 the review loop: findings that need judgment, batched",
    "debate.stall": "R3.5 debate: the summary of a stalled discussion",
    "intake.refine": "R3.13 the orchestrator refining a free-text request",
    "goal.decompose": "R3.12 decomposing a goal into assignments",
    "question.answer": "M5.2 `collab ask --explain`: a person's question, answered from rows of the record",
}

#: The two reasons whose turn is answered in words, with the rows they rest on: a person's question, and the
#: summary of a debate (`debate_summary`).
QUESTION, STALL = "question.answer", "debate.stall"
IN_WORDS = frozenset({QUESTION, STALL})

#: Outcome statuses.
OK, MALFORMED, OVERSIZED, SILENT, LATE, REFUSED, AUTH, UNAVAILABLE, CUT = (
    "ok", "malformed", "oversized", "silent", "late", "refused", "auth", "unavailable", "cut")

#: Default output budget per turn (4.4, `orchestration_turn_output_tokens`).
OUTPUT_TOKENS = 1000

#: Bytes per token for the adapter-free preflight bound: conservative, so the
#: caller's 8,000-token input budget is never under-counted.
BYTES_PER_TOKEN = 3


@dataclass(frozen=True)
class Turn:
    """What a caller asks. `context` is POINTERS — a goal id and revision,
    evidence ids, the open question — never transcripts (4.9: «Context is the
    minimum»)."""

    request_id: str
    reason: str
    state_version: int
    context: dict[str, Any]
    allowed: frozenset[str]
    deadline_ms: int = REASONER_DEADLINE_MS
    output_tokens: int = OUTPUT_TOKENS

    def wire(self) -> dict[str, Any]:
        """The `turn` message, held to the contract a real adapter meets."""
        if self.reason not in REASONS:
            raise Invalid("unknown_reason", self.reason[:40])
        return validate_reasoner_message({
            "v": REASONER_VERSION, "type": "turn", "request_id": self.request_id,
            "state_version": self.state_version, "deadline_ms": self.deadline_ms,
            "reason": self.reason, "context": self.context,
            "limits": {"output_tokens": self.output_tokens, "actions": MAX_ACTIONS}})

    def line(self) -> bytes:
        return json.dumps(self.wire(), separators=(",", ":")).encode() + b"\n"

    def input_tokens_bound(self) -> int:
        """A conservative upper bound on the turn's input tokens, for the
        caller's preflight against its budget, until a verified tokenizer."""
        return math.ceil(len(self.line()) / BYTES_PER_TOKEN)


@dataclass(frozen=True)
class Outcome:
    status: str
    actions: tuple[dict[str, Any], ...] = ()
    reason: str = ""
    usage: Any = "unknown"
    wall: float = 0.0
    cpu: float = 0.0
    bytes_read: int = 0
    progress: int = 0
    detail: str = ""
    #: False when NOTHING of the turn left this machine: the process did not
    #: start, or the turn was past the line cap. Such a turn is released from
    #: the budget (`budget.release`), not settled as unknown and charged.
    sent: bool = True
    #: To a question about the record: {"text", "cites"}. Words of a model, to be cleaned
    #: before they are shown; whoever sent the rows checks that each cited one was among them.
    answer: dict[str, Any] | None = None
    #: To a debate's summary: what in the messages spoke to the model (`debate_summary`), cleaned and cut. HERE AND NOT IN
    #: `answer`, so that it is known of an answer that was thrown away too.
    aside: str = ""

    @property
    def ok(self) -> bool:
        return self.status == OK

    def said(self) -> str:
        """The reasoner's reason, CLEANED for display — the only form a caller
        should print. The raw `reason` is data, not text to show."""
        return shown(self.reason)


class Reasoner(Protocol):
    def run(self, turn: Turn) -> Outcome: ...


# --- reading a reasoner process, bounded ---------------------------------------

def _reader(stream, out: queue.Queue, stop: threading.Event) -> None:
    """Split the stream into lines, never holding more than one line's cap:
    a line past it is reported and the reading stops — a megabyte with no
    newline costs `MAX_REASONER_LINE`, not a megabyte."""
    fd = stream.fileno()
    line, total = bytearray(), 0
    try:
        while not stop.is_set():
            chunk = os.read(fd, 65536)
            if not chunk:
                out.put(("eof", total))
                return
            total += len(chunk)
            if total > MAX_REASONER_OUTPUT:
                out.put(("oversized", f"output past {MAX_REASONER_OUTPUT} bytes"))
                return
            while chunk:
                cut = chunk.find(b"\n")
                part = chunk if cut < 0 else chunk[:cut]
                if len(line) + len(part) > MAX_REASONER_LINE:
                    out.put(("oversized", f"a line past {MAX_REASONER_LINE} bytes"))
                    return
                line.extend(part)
                if cut < 0:
                    break
                out.put(("line", bytes(line), total))
                line.clear()
                chunk = chunk[cut + 1:]
    except OSError:
        out.put(("eof", total))


def _writer(stream, line: bytes, deadline: float, stop: threading.Event) -> None:
    """Send the turn without ever blocking past the deadline, then close the
    stream: a reasoner that waits for the end of its input gets it.

    Non-blocking and polled, not a plain write on a thread: that thread would
    stay stuck in the write for as long as anything held the pipe's other end,
    a grandchild that left the process group included."""
    fd = stream.fileno()
    try:
        os.set_blocking(fd, False)
        ready = select.poll()
        ready.register(fd, select.POLLOUT)
        rest = memoryview(line)
        while rest and not stop.is_set() and time.monotonic() < deadline:
            if ready.poll(50):
                try:
                    rest = rest[os.write(fd, rest):]
                except BlockingIOError:
                    continue
    except OSError:
        pass                # it closed its input: what it answers, if anything, decides
    finally:
        try:
            stream.close()
        except OSError:
            pass


def _end_group(proc: subprocess.Popen) -> None:
    """End the whole process group the turn ran in — its children too — and
    reap the leader. Never by name or pattern: only the group this module
    started (`start_new_session`)."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _classify(message: dict[str, Any], turn: Turn) -> Outcome | None:
    """A validated message as an outcome, or None for one that does not end
    the turn (`progress`)."""
    kind = message["type"]
    if message.get("request_id") != turn.request_id:
        return Outcome(MALFORMED, detail=f"a {kind} for another request")
    if kind == "progress":
        return None
    if kind == "error":
        code = message["code"]
        return Outcome(AUTH if code == "auth" else REFUSED, detail=code)
    if kind != "result":
        return Outcome(MALFORMED, detail=f"a {kind} is not an answer")
    actions = tuple(message["actions"])
    outside = sorted({a["kind"] for a in actions} - set(turn.allowed))
    if outside:
        # THE WHOLE TURN: partial acceptance is how one is smuggled through.
        return Outcome(MALFORMED, detail=f"actions outside what was allowed: {', '.join(outside)}")
    said = message.get("answer")
    if (turn.reason in IN_WORDS) != (said is not None):
        return Outcome(MALFORMED, detail="an answer goes with a question, and with nothing else")
    if said is not None and "aside" in said and turn.reason != STALL:
        return Outcome(MALFORMED, detail="only a debate's summary has something set aside")
    if said is not None and not said["cites"]:
        return Outcome(MALFORMED, detail="an answer that cites no row")
    return Outcome(OK, actions=actions, reason=message.get("reason", ""),
                   answer=None if said is None else {k: said[k] for k in ("text", "cites")}, aside=(said or {}).get("aside", ""))


def read_turn(proc: subprocess.Popen, turn: Turn, *, usage: Any = "unknown") -> Outcome:
    """Send the turn, read the answer within the three bounds, and END THE
    PROCESS GROUP on every outcome — an exception or an interrupt included."""
    began = time.monotonic()
    cpu_self = time.process_time()
    deadline = began + turn.deadline_ms / 1000
    out: queue.Queue = queue.Queue()
    stop = threading.Event()
    reader = threading.Thread(target=_reader, args=(proc.stdout, out, stop),
                              name="reasoner-read", daemon=True)
    seen, progress = 0, 0
    result: Outcome | None = None
    try:
        line = turn.line()
        if len(line) > MAX_REASONER_LINE:
            # THE CONTRACT'S LINE CAP HOLDS IN BOTH DIRECTIONS. Context is
            # pointers; a turn this long is carrying something it should not.
            result = Outcome(OVERSIZED, detail=f"the turn is a line past {MAX_REASONER_LINE} "
                                               "bytes; it was not sent",
                             sent=False)
        else:
            threading.Thread(target=_writer, args=(proc.stdin, line, deadline, stop),
                             name="reasoner-write", daemon=True).start()
            reader.start()
        while result is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                result = Outcome(LATE if seen else SILENT,
                                 detail=f"no answer within {turn.deadline_ms} ms")
                break
            try:
                event = out.get(timeout=remaining)
            except queue.Empty:
                continue
            if event[0] == "oversized":
                result = Outcome(OVERSIZED, detail=event[1])
                break
            if event[0] == "eof":
                seen = max(seen, event[1])
                result = Outcome(UNAVAILABLE, detail="the reasoner ended without answering")
                break
            seen = event[2]
            try:
                message = validate_reasoner_message(json.loads(event[1]))
            except (ValueError, Invalid, RecursionError) as exc:
                # RecursionError: brackets nested deep enough, well inside the
                # line cap, exhaust the parser (review R6-8).
                result = Outcome(MALFORMED, detail=str(exc)[:200])
                break
            classified = _classify(message, turn)
            if classified is None:
                progress += 1
                continue
            result = classified
            break
    finally:
        stop.set()
        _end_group(proc)
    wall = time.monotonic() - began
    cpu = time.process_time() - cpu_self
    # `replace`, AND NOT EVERY FIELD BY ITS PLACE: a new one (`aside`) fell out here, and in the CLI's adapter, unseen.
    return replace(result, usage=usage if result.status == OK else "unknown", wall=round(wall, 4), cpu=round(cpu, 4),
                   bytes_read=seen, progress=progress)


# --- the simulator ----------------------------------------------------------------

#: The child a `FakeReasoner` runs: reads the turn, then does what its step
#: says. Kept a separate program so the bounds are tested on a REAL pipe from
#: a REAL process group, not a stub.
_EMITTER = r'''
import json, os, sys, time
step = json.loads(sys.argv[1])
turn = json.loads(sys.stdin.readline() or "{}")
rid = turn.get("request_id", "")
out = sys.stdout.buffer
def say(message):
    out.write((json.dumps(message) + "\n").encode()); out.flush()
if step.get("grandchild"):
    pid = os.fork()
    if pid == 0:
        time.sleep(3600); os._exit(0)
    with open(step["grandchild"], "w") as f:
        f.write(str(pid))
for _ in range(step.get("progress", 0)):
    say({"v": 1, "type": "progress", "request_id": rid, "note": "working"})
time.sleep(step.get("delay", 0))
kind = step["kind"]
if kind == "answer":
    message = {"v": 1, "type": "result", "request_id": rid, "actions": step.get("actions", [])}
    if step.get("reason"):
        message["reason"] = step["reason"]
    if step.get("answer"):
        message["answer"] = step["answer"]
    say(message)
elif kind == "raw":
    out.write(step["raw"].replace("{rid}", rid).encode()); out.flush()
elif kind == "flood":
    # Without newlines: one endless line. With: endless VALID progress lines,
    # so only the cap on the whole output can stop it.
    line = (json.dumps({"v": 1, "type": "progress", "request_id": rid, "note": "y" * 200})
            + "\n").encode()
    chunk = line * 64 if step.get("newline") else b"x" * 65536
    while True:
        out.write(chunk); out.flush()
elif kind == "silence":
    time.sleep(3600)
elif kind == "refuse":
    say({"v": 1, "type": "error", "request_id": rid, "code": step["code"], "detail": "refused"})
elif kind == "crash":
    sys.exit(step.get("code", 1))
time.sleep(step.get("linger", 0))
'''


def answer(actions: list[dict[str, Any]] | None = None, reason: str = "", *,
           usage: Any = None, **extra: Any) -> dict[str, Any]:
    return {"kind": "answer", "actions": actions or [], "reason": reason, "usage": usage, **extra}


def delay(seconds: float, then: dict[str, Any] | None = None) -> dict[str, Any]:
    return {**(then or answer()), "delay": seconds}


def flood(*, newline: bool = False) -> dict[str, Any]:
    return {"kind": "flood", "newline": newline}


def silence() -> dict[str, Any]:
    return {"kind": "silence"}


def malformed(raw: str) -> dict[str, Any]:
    """`raw` is written as is; `{rid}` becomes the turn's request id."""
    return {"kind": "raw", "raw": raw}


def refuse(code: str) -> dict[str, Any]:
    return {"kind": "refuse", "code": code}


def crash(code: int = 1) -> dict[str, Any]:
    return {"kind": "crash", "code": code}


@dataclass
class FakeReasoner:
    """A `Reasoner` that plays a SCRIPT, one step per turn, through a real
    child process in its own process group. `turns` records what it was asked,
    so a test can assert what context was sent."""

    script: list[dict[str, Any]]
    turns: list[Turn] = field(default_factory=list)
    pids: list[int] = field(default_factory=list)

    def run(self, turn: Turn) -> Outcome:
        self.turns.append(turn)
        if not self.script:
            return Outcome(UNAVAILABLE, detail="the script is spent", sent=False)
        step = self.script.pop(0)
        usage = step.pop("usage", None) if step.get("kind") == "answer" else None
        try:
            proc = subprocess.Popen([sys.executable, "-c", _EMITTER, json.dumps(step)],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as exc:
            return Outcome(UNAVAILABLE, detail=type(exc).__name__, sent=False)
        self.pids.append(proc.pid)
        return read_turn(proc, turn, usage=usage if usage is not None else "unknown")


def children_cpu() -> float:
    """CPU the reaped children used, for a test's resource figures."""
    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    return used.ru_utime + used.ru_stime


__all__ = ["AUTH", "CUT", "FakeReasoner", "LATE", "MALFORMED", "OK", "OVERSIZED", "Outcome", "REASONS",
           "REFUSED", "Reasoner", "SILENT", "Turn", "UNAVAILABLE", "answer", "crash", "delay",
           "flood", "malformed", "read_turn", "refuse", "silence"]
