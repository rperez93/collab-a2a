"""`collab logs report`: what the trace records say happened, from files alone.

Plan section 4.12 («Local report»), row G7.3 and scenario 16. No model, no
running session, no network: the input is the same allowlisted records an
export holds (`log_export.read`), from one machine's diagnostics or from
exports several machines made.

THE RULES THE REPORT KEEPS
--------------------------

* **Never subtract two machines' clocks.** Durations are each process's own
  monotonic `dur_ms`. Order inside one process is its `lseq`; across
  processes it comes only from causal links – the same `op`, a `parent`, a
  hub sequence number (`seq`/`hub_seq`) – and records with no link between
  them stay unordered. `ts` is used for one thing only: the `--since` window,
  on each writer's own clock.
* **Every claim is computable from the input.** What the input cannot settle
  is said, in each finding and in the coverage section: missing events are
  gaps, not silence.
* **Retried operations are a subset of outcomes**, never a fourth outcome.
* **A wait of class `dependency` – a healthy long test – is listed and never
  ranked as a problem.**
* **Model turns that changed nothing are «candidates to investigate, not
  proof of waste»**, and token use is «unknown» wherever it was not recorded.

Public surface
--------------

``report(sources, *, since_seconds=None, now=None) -> Report``
``build(records, coverage) -> Report`` – the same from records already read.
``Report.text`` – the report as printed; ``Report.data`` – the same as data.
``causal_order(records) -> list[dict]`` – a linear extension of the causal
order, unrelated records in a stable but meaningless order.
``run(paths, *, since_seconds=None, out=print) -> int`` – `collab logs report`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import statistics
import time
from pathlib import Path
from typing import Any, Callable, Iterable

from .orchestration_schema import TRACE_TURN_OUTCOMES, WAIT_CLASSES

#: Events that close an operation successfully. A launch that started is a
#: launch done; a goal is done when completed; a wake when its reply is seen.
SUCCESS_EVENTS = ("goal.completed", "first_reply.seen", "launch.started", "op.completed", "wake.delivered")
#: How old a quota reading may be at dispatch before it is worth a finding.
#: Plan 4.12's proposed change: «refuse readings older than 120 s».
QUOTA_AGE_LIMIT_S = 120
#: Waits shorter than this are not findings on their own.
FINDING_MIN_MS = 30_000


@dataclass
class Finding:
    title: str
    impact_ms: int
    evidence: list[str]
    likely: str
    alternatives: list[str]
    change: str
    test: str
    cannot_tell: str

    def lines(self, rank: int) -> list[str]:
        return [f"#{rank} {self.title}{' ' * 4}impact {_dur(self.impact_ms)}",
                f"   evidence {'; '.join(self.evidence)}",
                f"   likely: {self.likely}",
                f"   alternatives: {'; '.join(self.alternatives)}",
                f"   change: {self.change}",
                f"   test: {self.test}",
                f"   cannot tell from logs: {self.cannot_tell}"]


@dataclass
class Report:
    data: dict[str, Any]
    findings: list[Finding] = field(default_factory=list)
    text: str = ""


def _dur(ms: float | int) -> str:
    ms = int(ms)
    if ms < 1000:
        return f"{ms} ms"
    if ms < 60_000:
        return f"{ms / 1000:.1f} s"
    minutes, seconds = divmod(round(ms / 1000), 60)
    return f"{minutes}m{seconds:02d}"


def _proc_key(record: dict[str, Any]) -> tuple[str, str]:
    return (str(record.get("mach", "?")), str(record.get("inst", "?")))


# --- causal order --------------------------------------------------------------------

def causal_order(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A linear extension of «happened before» built from links, never from clocks.

    Edges: each process's records in `lseq` order; a hub record carrying
    `seq` S before every other process's record carrying `seq`/`hub_seq` S
    (the hub committed it, then they read it). Within those constraints the
    order is (mach, inst, lseq) – stable, and not a claim.
    """
    import heapq
    nodes = sorted(records, key=lambda r: (_proc_key(r), r.get("lseq", 0)))
    index = {id(r): i for i, r in enumerate(nodes)}
    after: dict[int, list[int]] = {i: [] for i in range(len(nodes))}
    indegree = [0] * len(nodes)

    def edge(a: int, b: int) -> None:
        after[a].append(b)
        indegree[b] += 1

    for i in range(1, len(nodes)):
        if _proc_key(nodes[i]) == _proc_key(nodes[i - 1]):
            edge(i - 1, i)
    hub_at: dict[int, int] = {}
    for i, r in enumerate(nodes):
        if r.get("proc") == "hub" and isinstance(r.get("seq"), int):
            hub_at.setdefault(r["seq"], i)
    for i, r in enumerate(nodes):
        seq = r.get("hub_seq", r.get("seq"))
        if r.get("proc") != "hub" and isinstance(seq, int) and seq in hub_at:
            edge(hub_at[seq], i)
    ready = [i for i in range(len(nodes)) if indegree[i] == 0]
    heapq.heapify(ready)
    out = []
    while ready:
        i = heapq.heappop(ready)
        out.append(nodes[i])
        for j in after[i]:
            indegree[j] -= 1
            if indegree[j] == 0:
                heapq.heappush(ready, j)
    if len(out) < len(nodes):
        # A cycle: forged or broken links (a record labelled `hub` inside
        # another process's sequence can make one). The rest is appended in
        # the stable order, in one pass – rebuilding a set per node made this
        # quadratic on exactly the input a forger controls.
        placed = {id(o) for o in out}
        out += [n for n in nodes if id(n) not in placed]
    return out


# --- sections -------------------------------------------------------------------------

def _root(op: str, parents: dict[str, str]) -> str:
    seen = set()
    while op in parents and op not in seen:
        seen.add(op)
        op = parents[op]
    return op


def _operations(records: list[dict[str, Any]]) -> dict[str, Any]:
    parents = {r["op"]: r["parent"] for r in records if r.get("op") and r.get("parent")}
    duplicates = [r for r in records if r.get("event") == "suppressed_duplicate"]
    dup_ops = {r.get("op") for r in duplicates}
    by_root: dict[str, list[dict[str, Any]]] = {}
    for r in records:
        if r.get("op") and r["op"] not in dup_ops:
            by_root.setdefault(_root(r["op"], parents), []).append(r)
    # WHAT NO OPERATION CAME OF IS NONE: a worker's turn, a choice that went to a person, a look at the goals. Each has an
    # id of its own and nothing that closes it, and was reported as an operation left incomplete.
    by_root = {root: rows for root, rows in by_root.items() if not all(_aside(r) for r in rows)}
    outcomes, why = {}, {}
    retried = set()
    for root, rows in by_root.items():
        outcomes[root], why[root] = _account(rows)
        attempts = {r.get("attempt") for r in rows if isinstance(r.get("attempt"), int)}
        if len(attempts) > 1 or max(attempts or {1}) > 1:
            retried.add(root)
    counts = {k: sum(1 for v in outcomes.values() if v == k) for k in ("success", "failed", "incomplete")}
    return {"total": len(outcomes), **counts, "retried": len(retried & set(outcomes)),
            "outcomes": outcomes, "groups": by_root, "duplicates": duplicates,
            "gaps": [f"{root}: {why[root]}" for root in sorted(outcomes) if outcomes[root] == "incomplete"]}


def _aside(record: dict[str, Any]) -> bool:
    return (record.get("event") in ("turn.ended", "schedule.chosen", "review.pass")
            or (record.get("event") == "wait" and record.get("stage") == "review"))


#: Outcomes that end an operation unsuccessfully. `uncertain` is not one: it
#: is unproven either way, so an operation whose latest word is uncertain is
#: incomplete, and said so.
FAILED_OUTCOMES = ("failed", "unavailable", "needs_local_action")


def _account(rows: list[dict[str, Any]]) -> tuple[str, str]:
    """(success | failed | incomplete, why) for one operation – ONE account, from its LATEST word.

    A goal submitted and never completed is incomplete whatever came before
    it. Otherwise the last record in causal order that says how something
    ended decides: a launch that started and then failed is a failure, a
    failure followed by a successful retry is a success.
    """
    events = {r.get("event") for r in rows}
    if "goal.submitted" in events and "goal.completed" not in events:
        return "incomplete", "goal submitted, no goal.completed on file"
    verdict = None
    for r in causal_order(rows):
        outcome = r.get("outcome")
        if outcome in FAILED_OUTCOMES or r.get("event") == "launch.failed":
            verdict = "failed"
        elif r.get("event") in SUCCESS_EVENTS and outcome in (None, "", "ok"):
            verdict = "success"
        elif r.get("event") == "turn.ended" and outcome in TRACE_TURN_OUTCOMES:
            verdict = "success"         # the operation that asked for the turn's budget: the turn was had
        elif outcome == "ok" and str(r.get("event", "")).endswith(".completed"):
            verdict = "success"
    if verdict is None:
        return "incomplete", "no closing event on file"
    return verdict, ""


def _stage(record: dict[str, Any]) -> str:
    if record.get("stage"):
        return str(record["stage"])
    event = str(record.get("event", ""))
    if event in ("op.submitted", "op.received"):
        return "transport"
    return event.split(".", 1)[0]


def _latency(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    stages: dict[str, list[int]] = {}
    for r in records:
        if isinstance(r.get("dur_ms"), (int, float)) and not r.get("wait") and r.get("event") != "wait":
            stages.setdefault(_stage(r), []).append(int(r["dur_ms"]))
    out = {}
    for stage, values in sorted(stages.items()):
        values.sort()
        p95 = values[min(len(values) - 1, max(0, round(0.95 * len(values)) - 1))]
        out[stage] = {"median_ms": int(statistics.median(values)), "p95_ms": p95, "n": len(values)}
    return out


def _blocked(records: list[dict[str, Any]]) -> dict[str, int]:
    out = {w: 0 for w in WAIT_CLASSES}
    for r in records:
        wait = r.get("wait")
        if wait and isinstance(r.get("dur_ms"), (int, float)):
            key = wait if wait in out else "unclassified"
            out[key] = out.get(key, 0) + int(r["dur_ms"])
    return {k: v for k, v in out.items() if v}


def _turns(records: list[dict[str, Any]]) -> dict[str, Any]:
    turns = [r for r in records if str(r.get("event", "")).startswith("turn.") or r.get("stage") == "turn"]
    if not turns:
        return {"recorded": False}
    def of(*names: str) -> int:
        return sum(1 for r in turns if r.get("outcome") in names)
    # EACH BY ITS OWN WORD: one that failed was counted among those that did something.
    told = [r for r in turns if type(r.get("tokens_in")) is int and type(r.get("tokens_out")) is int]
    no_action, failed = of("no_action", "nothing"), of("failed")
    actions = of("action", "actions", "ok")
    return {"recorded": True, "total": len(turns), "actions": actions, "no_action": no_action, "failed": failed,
            "not_known": len(turns) - actions - no_action - failed,
            "tokens_in": sum(r["tokens_in"] for r in told), "tokens_out": sum(r["tokens_out"] for r in told), "tokens_unknown": len(turns) - len(told)}


def _refs(rows: list[dict[str, Any]]) -> str:
    """«op_7f3a lseq 78–80 (m_b7)» – references a reader can find in the export."""
    by: dict[tuple[str, str], list[int]] = {}
    for r in rows:
        if isinstance(r.get("lseq"), int):
            by.setdefault((str(r.get("op")), str(r.get("mach", "?"))), []).append(r["lseq"])
    parts = []
    for (op, mach), seqs in sorted(by.items()):
        lo, hi = min(seqs), max(seqs)
        parts.append(f"{op} lseq {lo}{'–' + str(hi) if hi != lo else ''} ({mach})")
    return ", ".join(parts)


# --- findings ----------------------------------------------------------------------------

def _findings(ops: dict[str, Any], records: list[dict[str, Any]], coverage: dict[str, Any]) -> list[Finding]:
    found: list[Finding] = []
    gaps = coverage.get("records_missing_in_gaps", 0)
    missing_note = (f"; {gaps} record(s) are missing in lseq gaps, so steps may be absent"
                    if gaps else "")
    stale_ops = []
    for root, rows in ops["groups"].items():
        aged = [r for r in rows if isinstance(r.get("quota_age_s"), (int, float))
                and r["quota_age_s"] > QUOTA_AGE_LIMIT_S]
        quota_waits = [r for r in rows if r.get("wait") == "quota_reset" and isinstance(r.get("dur_ms"), int)]
        refused = [r for r in rows if r.get("error_class") == "rate_limit"]
        if aged and (quota_waits or refused):
            stale_ops.append((root, rows, aged, quota_waits))
    if stale_ops:
        impact = sum(r["dur_ms"] for _root, _rows, _aged, waits in stale_ops for r in waits)
        evidence_rows = [r for _root, rows, _a, _w in stale_ops for r in rows
                         if r.get("quota_age_s") or r.get("wait") == "quota_reset"
                         or r.get("error_class") or str(r.get("event", "")).startswith("launch.")]
        age = max(r["quota_age_s"] for _root, _rows, aged, _w in stale_ops for r in aged)
        # Only what the aged records themselves say – never a reason assumed.
        reasons = sorted({str(r["reason"]) for _root, _rows, aged, _w in stale_ops for r in aged
                          if r.get("reason")})
        used = max((r.get("used_pct") or 0) for _root, _rows, aged, _w in stale_ops for r in aged)
        found.append(Finding(
            title="Investigate launch delays after older quota readings",
            impact_ms=impact,
            evidence=[_refs(evidence_rows), f"{len(stale_ops)} operation(s); reading {age:g} s old, "
                      f"reported usage {used:g}%"],
            likely=f"the quota reading was {age:g} s old when the operation was scheduled"
                   + (f" (recorded reason: {', '.join(reasons)})" if reasons else "")
                   + ", so the launch may have met a limit the scheduler could not see",
            alternatives=["provider throttling unrelated to the quota", "an error in the reading's own age"],
            change=f"refuse quota readings older than {QUOTA_AGE_LIMIT_S} s at dispatch; recheck first",
            test="replay these records with the age limit applied; compare total wait including deferrals, "
                 "completion count and failure rate",
            cannot_tell="whether the provider would have accepted at that usage; add the provider-reported limit"
                        + missing_note))
    for root, rows in ops["groups"].items():
        provider = [r for r in rows if r.get("wait") == "provider" and isinstance(r.get("dur_ms"), int)
                    and r["dur_ms"] >= FINDING_MIN_MS]
        if provider:
            found.append(Finding(
                title="A wake waited on the provider before its first useful output",
                impact_ms=sum(r["dur_ms"] for r in provider),
                evidence=[_refs(provider)],
                likely="the agent's provider was slow to produce a first turn",
                alternatives=["the agent was busy with earlier work", "a delivery delay before the turn began"],
                change="show the provider wait on the dashboard and offer another agent past a threshold",
                test="replay with a provider stub that answers after the recorded delay; check the offer appears",
                cannot_tell="what the provider was doing; only the wait's length is recorded" + missing_note))
    duplicates = ops["duplicates"]
    if duplicates:
        refs = [f"{r.get('op')} suppressed as a duplicate of {r.get('of', '?')} (issuer {r.get('issuer', '?')})"
                for r in duplicates]
        found.append(Finding(
            title="Two orchestrators asked for the same work",
            impact_ms=0,
            evidence=refs,
            likely="two reviewers acted on the same condition before either's operation was visible",
            alternatives=["a retry by one issuer that looked like a second request"],
            change="key the review's findings on the shared issue key before proposing an operation",
            test="replay both issuers' turns concurrently; expect one operation and one suppressed record",
            cannot_tell="whether the second issuer would have chosen differently with the first's record"))
    for gap in ops["gaps"]:
        found.append(Finding(
            title="An operation's outcome is missing from the records",
            impact_ms=0, evidence=[gap],
            likely="the closing record was not written, or not exported",
            alternatives=["the work is still running", "a record was dropped (see coverage)"],
            change="nothing yet – first establish whether the work finished",
            test="export again from the machine that ran it, with its coverage",
            cannot_tell="whether it finished: a missing record is a gap, not a failure" + missing_note))
    return sorted(found, key=lambda f: -f.impact_ms)


# --- the whole report -----------------------------------------------------------------------

def build(records: list[dict[str, Any]], coverage: dict[str, Any]) -> Report:
    ops = _operations(records)
    latency = _latency(records)
    blocked = _blocked(records)
    turns = _turns(records)
    findings = _findings(ops, records, coverage)
    healthy = [r for r in records if r.get("wait") == "dependency"]
    complete = ops["success"] + ops["failed"]
    lines = [
        f"Operations {ops['total']} (success {ops['success']}, failed {ops['failed']}, "
        f"incomplete {ops['incomplete']}) · {ops['retried']} retried"
        f"        complete outcomes {complete}/{ops['total']}"
        f" · {coverage.get('queue_dropped', 0) + coverage.get('lost', 0) + coverage.get('cap_dropped', 0)} "
        f"log records dropped",
        "Stage latency (median / p95, n)   " + (" · ".join(
            f"{stage} {_dur(v['median_ms'])} / {_dur(v['p95_ms'])} ({v['n']})" for stage, v in latency.items())
            or "no durations recorded"),
        "Blocked time                      " + (" · ".join(f"{k} {_dur(v)}" for k, v in blocked.items())
                                                or "no classified waits recorded"),
        (f"Model turns {turns['total']}: actions {turns['actions']}, no-action {turns['no_action']} "
         f"(candidates to investigate, not proof of waste), failed {turns['failed']}, not known {turns['not_known']}") if turns["recorded"]
        else "Model turns: no turn records on file – unknown (they arrive with the reasoner's records)",
        (f"Tokens  {turns['tokens_in']} in, {turns['tokens_out']} out by the providers' own word · unknown for {turns['tokens_unknown']} of those turns")
        if turns["recorded"] else "Tokens  unknown: no turn records on file",
        f"Duplicates suppressed {len(ops['duplicates'])}",
        f"Coverage  {coverage.get('records', len(records))} records from {coverage.get('sources', '?')} "
        f"source(s) · {coverage.get('records_missing_in_gaps', 0)} missing in lseq gaps · "
        f"{coverage.get('queue_dropped', 0)} dropped by the queue · {coverage.get('lost', 0)} lost writes · "
        f"{coverage.get('capped_days', 0)} capped day(s) · order across machines from causal links only",
    ]
    if healthy:
        lines.append("Dependency waits (healthy, not ranked): " + "; ".join(
            f"{r.get('op')} {r.get('event')} {_dur(r.get('dur_ms', 0))}" for r in healthy))
    for gap in ops["gaps"]:
        lines.append(f"Gap: {gap}")
    lines.append("")
    for rank, finding in enumerate(findings, 1):
        lines += finding.lines(rank) + [""]
    if not findings:
        lines.append("No findings: nothing on file is ranked as a problem.")
    data = {"operations": {k: ops[k] for k in ("total", "success", "failed", "incomplete", "retried")},
            "outcomes": ops["outcomes"], "latency": latency, "blocked": blocked, "turns": turns,
            "duplicates": [{"op": r.get("op"), "of": r.get("of"), "issuer": r.get("issuer")}
                           for r in ops["duplicates"]],
            "gaps": ops["gaps"], "coverage": coverage,
            "dependency_waits": [{"op": r.get("op"), "dur_ms": r.get("dur_ms")} for r in healthy]}
    return Report(data, findings, "\n".join(lines).rstrip() + "\n")


def report(sources: Iterable[Path | str], *, since_seconds: float | None = None,
           now: float | None = None) -> Report:
    from .log_export import read
    since = ((now or time.time()) - since_seconds) if since_seconds else None
    records, coverage = read(sources, since=since)
    return build(records, coverage)


def run(paths: list[str], *, since_seconds: float | None = None, out: Callable[[str], None] = print) -> int:
    """`collab logs report [PATH …] [--since 2h]`: print the report. Files only."""
    out(report([Path(p) for p in paths], since_seconds=since_seconds).text.rstrip("\n"))
    return 0
