"""`collab logs report` from files alone: causal order, real findings, and what it cannot know.

Plan 4.12, row G7.3, scenario 16. The fixture is the plan's two synthetic
traces on two machines – a successful remote review wake and a delayed retry
with a suppressed duplicate – plus a healthy twenty-minute test. The faults:
ordering machines by their clocks; blaming a healthy long test; calling a
missing record a failure (or nothing at all); counting a retry as an extra
outcome; claiming model-turn or token figures that were never recorded.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from collab import log_report as R
from collab.log_export import read

T0 = 1766000500.0
MACH = {"a": "m_a3a3a3a3", "b": "m_b7b7b7b7"}
INST = {("a", "dashboard"): "i_a0000001", ("a", "daemon"): "i_a0000002", ("a", "hub"): "i_a0000003",
        ("b", "station"): "i_b0000001", ("b", "daemon"): "i_b0000002"}
OK, RETRY, DUP, CHILD, SLOWTEST = "op_aaaa1111", "op_7f3a9c21", "op_91c00000", "op_84210000", "op_bbbb2222"


def rec(m, proc, lseq, event, op, skew=0.0, **fields):
    return {"v": 2, "ts": T0 + lseq + (skew if m == "b" else 0), "proc": proc, "pid": 1000 + len(proc),
            "inst": INST[(m, proc)], "build": "2.9.0", "mach": MACH[m], "lseq": lseq, "event": event,
            "op": op, **fields}


def fixture(skew: float = 0.0) -> list[dict]:
    """The 4.12 traces as records. `skew` moves machine b's clock; nothing may depend on it."""
    s = skew
    success = [
        rec("a", "dashboard", 101, "intent.received", OK, trigger="human"),
        rec("a", "daemon", 550, "schedule.chosen", OK, dur_ms=4, reason="skill:review,capacity_ok", outcome="ok"),
        rec("a", "daemon", 551, "op.submitted", OK, dur_ms=38, outcome="ok"),
        rec("a", "hub", 9001, "op.recorded", OK, seq=1902),
        rec("b", "station", 77, "op.received", OK, s, hub_seq=1902),
        rec("b", "station", 78, "launch.started", OK, s, dur_ms=2840, reason="profile:codex", outcome="ok"),
        rec("b", "daemon", 12, "thread.bound", OK, s, dur_ms=310, outcome="ok"),
        rec("a", "hub", 9010, "goal.recorded", CHILD, parent=OK, seq=1911),
        rec("b", "daemon", 13, "goal.stored", CHILD, s, parent=OK, hub_seq=1911),
        rec("b", "daemon", 14, "goal.submitted", CHILD, s, parent=OK, dur_ms=95),
        rec("b", "daemon", 40, "first_useful", CHILD, s, parent=OK, dur_ms=41200, wait="provider"),
        rec("b", "daemon", 96, "goal.completed", CHILD, s, parent=OK, evidence=3, verification="pending",
            outcome="ok"),
    ]
    retry = [
        rec("a", "daemon", 600, "schedule.chosen", RETRY, quota_age_s=240, used_pct=96, reason="capacity_ok"),
        rec("a", "hub", 9101, "op.recorded", RETRY, seq=2002),
        rec("b", "station", 177, "op.received", RETRY, s, hub_seq=2002),
        rec("b", "station", 178, "launch.failed", RETRY, s, attempt=1, dur_ms=600, error_class="rate_limit",
            retry_in_ms=90000, outcome="failed"),
        rec("b", "station", 179, "wait", RETRY, s, dur_ms=90000, wait="quota_reset"),
        rec("a", "daemon", 610, "suppressed_duplicate", DUP, of=RETRY, issuer="pp_2"),
        rec("b", "station", 180, "launch.started", RETRY, s, attempt=2, dur_ms=2910, quota_age_s=1, outcome="ok"),
        rec("a", "daemon", 611, "first_reply.seen", RETRY, elapsed_since_intent_ms=134000),
    ]
    healthy = [
        # The plan's vocabulary names no «test» event: a healthy long test is
        # a wait of class dependency, then the goal it belonged to completes.
        rec("b", "daemon", 200, "wait", SLOWTEST, s, dur_ms=1_200_000, wait="dependency", outcome="ok"),
        rec("b", "daemon", 201, "goal.completed", SLOWTEST, s, outcome="ok"),
    ]
    return success + retry + healthy


COVERAGE = {"sources": 2, "records": 22, "records_missing_in_gaps": 0, "queue_dropped": 0, "lost": 0,
            "cap_dropped": 0, "capped_days": 0}


def _report(records, coverage=None):
    return R.build(records, dict(coverage or COVERAGE))


# --- order --------------------------------------------------------------------------------

def test_causal_order_follows_links_and_ignores_every_clock():
    """The hub's commit comes before the station reading it, whatever either clock says."""
    for skew in (0.0, -10_800.0, 10_800.0):
        order = [(r["mach"], r["lseq"]) for r in R.causal_order(fixture(skew))]
        assert order.index((MACH["a"], 9001)) < order.index((MACH["b"], 77))      # seq 1902
        assert order.index((MACH["a"], 9010)) < order.index((MACH["b"], 13))      # seq 1911
        assert order.index((MACH["b"], 77)) < order.index((MACH["b"], 78)) < order.index((MACH["b"], 96))
    assert R.causal_order(fixture(0.0)) != [] and \
        [(r["mach"], r["lseq"]) for r in R.causal_order(fixture(0.0))] == \
        [(r["mach"], r["lseq"]) for r in R.causal_order(fixture(-10_800.0))]


def test_a_skewed_clock_changes_nothing_in_the_report():
    """Three hours of skew on machine b: the same report, word for word."""
    assert _report(fixture(0.0)).text == _report(fixture(-10_800.0)).text == _report(fixture(7_200.0)).text


# --- what happened ---------------------------------------------------------------------------

def test_outcomes_count_retries_as_a_subset_and_duplicates_apart():
    """Three operations, all succeeded; one of them retried; the duplicate is not an operation."""
    report = _report(fixture())
    assert report.data["operations"] == {"total": 3, "success": 3, "failed": 0, "incomplete": 0, "retried": 1}
    assert report.data["duplicates"] == [{"op": DUP, "of": RETRY, "issuer": "pp_2"}]
    assert "Operations 3 (success 3, failed 0, incomplete 0) · 1 retried" in report.text


def test_stage_latency_has_median_p95_and_n_and_waits_are_classified():
    report = _report(fixture())
    # Both attempts' launches and the refused one: 600, 2840, 2910 ms.
    assert report.data["latency"]["launch"] == {"median_ms": 2840, "p95_ms": 2910, "n": 3}
    assert report.data["latency"]["transport"] == {"median_ms": 38, "p95_ms": 38, "n": 1}
    assert report.data["blocked"] == {"quota_reset": 90_000, "provider": 41_200, "dependency": 1_200_000}


def test_the_delayed_retry_is_the_top_finding_with_evidence_a_change_and_a_test():
    """Quantified (the 90 s wait), referenced by op and lseq, and honest about what logs cannot settle."""
    finding = _report(fixture()).findings[0]
    assert finding.title == "Investigate launch delays after older quota readings"
    assert finding.impact_ms == 90_000
    assert f"{RETRY} lseq 178–180 ({MACH['b']})" in finding.evidence[0] and f"lseq 600 ({MACH['a']})" in finding.evidence[0]
    assert "240 s old" in finding.evidence[1] and "96%" in finding.evidence[1]
    assert "120 s" in finding.change and finding.test and finding.alternatives
    assert "provider" in finding.cannot_tell


def test_the_suppressed_duplicate_is_identified_with_both_issuers():
    titles = {f.title: f for f in _report(fixture()).findings}
    dup = titles["Two orchestrators asked for the same work"]
    assert f"{DUP} suppressed as a duplicate of {RETRY} (issuer pp_2)" in dup.evidence


def test_a_delayed_wake_is_quantified_from_its_own_duration():
    titles = {f.title: f for f in _report(fixture()).findings}
    wake = titles["A wake waited on the provider before its first useful output"]
    assert wake.impact_ms == 41_200 and CHILD in wake.evidence[0]


def test_the_healthy_long_test_is_listed_and_never_ranked():
    """Twenty minutes of a passing test is the work, not a problem."""
    report = _report(fixture())
    assert all(SLOWTEST not in " ".join(f.evidence) for f in report.findings)
    assert "Dependency waits (healthy, not ranked)" in report.text and SLOWTEST in report.text


def test_model_turns_and_tokens_are_unknown_until_recorded():
    """No turn or token records: the report says unknown, never zero."""
    text = _report(fixture()).text
    assert "Model turns: no turn records on file – unknown" in text
    assert "Tokens  unknown" in text


def test_turns_with_no_action_are_candidates_not_proof():
    records = fixture() + [rec("a", "daemon", 700 + i, "turn.done", RETRY, stage="turn",
                               outcome="no_action" if i % 2 else "action") for i in range(6)]
    report = _report(records)
    assert {k: report.data["turns"][k] for k in ("recorded", "total", "actions", "no_action", "failed", "tokens_unknown")} == {
        "recorded": True, "total": 6, "actions": 3, "no_action": 3, "failed": 0, "tokens_unknown": 6}
    assert "candidates to investigate, not proof of waste" in report.text


# --- what is missing ---------------------------------------------------------------------------

def test_a_missing_closing_record_is_a_gap_not_a_failure_and_findings_say_so():
    """Drop goal.completed and two station records: incomplete, a gap line, and «cannot tell» names it."""
    records = [r for r in fixture() if not (r["event"] == "goal.completed")
               and not (r["mach"] == MACH["b"] and r["lseq"] in (179,))]
    coverage = {**COVERAGE, "records_missing_in_gaps": 1}
    report = _report(records, coverage)
    assert any("goal submitted, no goal.completed on file" in g for g in report.data["gaps"])
    assert report.data["operations"]["failed"] == 0
    assert "Gap:" in report.text and "1 missing in lseq gaps" in report.text
    gap_finding = next(f for f in report.findings if f.title.startswith("An operation's outcome is missing"))
    assert "a gap, not a failure" in gap_finding.cannot_tell and "missing in lseq gaps" in gap_finding.cannot_tell


# --- from files alone ----------------------------------------------------------------------------

def _files(tmp_path, records):
    for m in ("a", "b"):
        d = tmp_path / f"machine-{m}" / "diagnostics"
        d.mkdir(parents=True)
        with open(d / "2026-12-17.jsonl", "w") as fh:
            for r in records:
                if r["mach"] == MACH[m]:
                    fh.write(json.dumps(r) + "\n")
    return [tmp_path / "machine-a", tmp_path / "machine-b"]


def test_the_report_is_built_from_two_machines_files_with_no_session(tmp_path):
    """Two diagnostics directories, nothing running: the same report as from memory."""
    sources = _files(tmp_path, fixture())
    from_files = R.report(sources)
    assert from_files.data["operations"] == _report(fixture()).data["operations"]
    assert from_files.findings[0].title == "Investigate launch delays after older quota readings"
    assert from_files.data["coverage"]["sources"] == 2


def test_the_report_reads_an_export_the_other_machine_sent(tmp_path):
    """Machine b's records arrive as its export; machine a's from its own files."""
    from collab.log_export import export
    sources = _files(tmp_path, fixture())
    exported = tmp_path / "b-export.jsonl"
    exported.write_text(export([sources[1]]).text)
    report = R.report([sources[0], exported])
    assert report.data["operations"]["retried"] == 1 and len(report.data["duplicates"]) == 1


def test_seeded_secrets_in_the_files_never_reach_the_report(tmp_path):
    """The report reads through the export's allowlist."""
    records = fixture()
    records[1] = {**records[1], "reason": "sk-live-4f9a8b7c6d5e4f3a2b1c", "message": "the secret plan"}
    text = R.report(_files(tmp_path, records)).text
    assert "sk-live" not in text and "secret plan" not in text


def test_run_prints_the_report(tmp_path):
    said = []
    assert R.run([str(p) for p in _files(tmp_path, fixture())], out=said.append) == 0
    assert said[0].startswith("Operations 3")


# --- the second review's F10–F12 -------------------------------------------------------------

def test_one_operation_has_one_account_a_failure_is_never_also_a_gap():
    """F10: an op that ended unavailable is counted failed and is NOT also «no closing event»."""
    op = "op_cccc3333"
    records = [rec("b", "station", 300, "op.received", op, hub_seq=3000),
               rec("b", "station", 301, "launch.failed", op, outcome="unavailable", error_class="missing_cli")]
    report = _report(records)
    assert report.data["outcomes"][op] == "failed"
    assert not any(op in g for g in report.data["gaps"])
    assert not any(op in " ".join(f.evidence) for f in report.findings
                   if f.title.startswith("An operation's outcome is missing"))


def test_the_latest_outcome_decides_not_any_row():
    """F11: started then failed is a failure; failed then started (a retry) is a success."""
    started_then_failed = [rec("b", "station", 400, "launch.started", "op_dddd4444", outcome="ok"),
                           rec("b", "station", 401, "launch.failed", "op_dddd4444", outcome="failed")]
    failed_then_started = [rec("b", "station", 410, "launch.failed", "op_eeee5555", attempt=1, outcome="failed"),
                           rec("b", "station", 411, "launch.started", "op_eeee5555", attempt=2, outcome="ok")]
    outcomes = _report(started_then_failed + failed_then_started).data["outcomes"]
    assert outcomes == {"op_dddd4444": "failed", "op_eeee5555": "success"}


def test_a_finding_quotes_only_what_its_evidence_rows_hold():
    """F11: no «reason=capacity_ok» unless a record says so; the recorded reason when one does."""
    records = fixture()
    without = [{k: v for k, v in r.items() if not (k == "reason" and r["op"] == RETRY)} for r in records]
    assert "reason" not in _report(without).findings[0].likely
    assert "recorded reason: capacity_ok" in _report(records).findings[0].likely


def test_causal_order_over_ten_thousand_forged_records_with_cycles_is_fast_and_complete():
    """F12: records labelled `hub` inside another process, linking backwards: no hang, nothing lost."""
    import time
    forged = []
    for i in range(10_000):
        proc = "hub" if i % 2 else "station"
        forged.append({"v": 2, "mach": "m_b7b7b7b7", "inst": "i_b0000001", "proc": proc, "lseq": i,
                       "event": "op.received", "op": "op_ffff6666", "seq" if proc == "hub" else "hub_seq":
                       (i // 2) if proc == "hub" else (i // 2 + 1)})
    started = time.monotonic()
    order = R.causal_order(forged)
    assert time.monotonic() - started < 2.0
    assert len(order) == len(forged) and len({id(r) for r in order}) == len(forged)
