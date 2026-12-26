"""`collab logs export`: bounded, allowlisted on the way out, pseudonyms intact, coverage stated.

Plan 4.12 and row G7.5. The faults: a secret that reached a diagnostics
file – through an old build, a v1 record, or a free-form field – leaving in an
export; an export that grows without bound; an export that silently lacks
records and so reads as «nothing happened»; a source named by its path.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from collab import log_export as X

#: The second review's probes (F9): each passed the old «class» pattern unchanged.
LEAKED = ["abc-123.ngrok-free.app", "api.openai.com", "10.1.2.3:8080", "user=alice.smith", "alice.smith",
          "payroll_2026.xlsx", "pwd=hunter2", "wJalrXUtnFEMI+K7MDENG+bPxRfiCYEXAMPLEKEY",
          "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig"]
FREE_FORM = ["build", "error_class", "event", "kind", "outcome", "phase", "proc", "profile", "reason",
             "stage", "trigger", "verification", "wait"]
SECRETS = LEAKED + ["sk-live-4f9a8b7c6d5e4f3a2b1c", "ghp_0123456789abcdefghijklmnopqrstuv", "hunter2-password",
           "Bearer eyJhbGciOiJIUzI1NiJ9", "/home/perez/private/notes.txt", "https://intra.example.com/x?t=1",
           "perez@example.com", "AKIAABCDEFGHIJKLMNOP", "please review my secret plan"]


def _v2(lseq, event="launch.started", inst="i_a1b2c3d4", mach="m_b7b7b7b7", **fields):
    return {"v": 2, "ts": 1766000000.0 + lseq, "proc": "station", "pid": 4411, "inst": inst,
            "build": "2.9.0", "mach": mach, "lseq": lseq, "event": event,
            "op": "op_7f3a9c21", **fields}


def _write(directory: Path, rows, name="2026-12-17.jsonl"):
    (directory / "diagnostics").mkdir(parents=True, exist_ok=True)
    with open(directory / "diagnostics" / name, "a") as fh:
        for row in rows:
            fh.write((row if isinstance(row, str) else json.dumps(row)) + "\n")
    return directory


def test_seeded_secrets_in_v1_and_v2_lines_never_leave(tmp_path):
    """Every way a secret could sit in a file – v1 fields, unknown v2 fields, allowed fields – stays home."""
    v1 = [{"ts": 1766000000.0, "proc": "daemon", "pid": 1, "event": "error", "text": s, "path": s}
          for s in SECRETS]
    v1.append({"ts": 1766000001.0, "proc": "daemon", "pid": 1, "event": "lost", "records": 3,
               "error": SECRETS[0]})
    v2 = [_v2(1, reason="profile:codex", who="pp_4", dur_ms=2840, outcome="ok")]
    for i, secret in enumerate(SECRETS, start=2):
        v2.append(_v2(i, reason=secret, trigger=secret, message=secret, who=secret, op=secret,
                      prompt=secret, kind=secret))
    source = _write(tmp_path / "s1", v1 + v2)
    result = X.export([source])
    for secret in SECRETS:
        assert secret not in result.text, secret
    assert str(tmp_path) not in result.text
    first = next(r for r in result.records if r["lseq"] == 1)
    assert first["reason"] == "profile:codex" and first["who"] == "pp_4" and first["dur_ms"] == 2840
    assert result.coverage["fields_removed"] + result.coverage["values_replaced"] >= len(SECRETS) * 6
    assert result.coverage["lost"] == 3 and result.coverage["last_error"] == "other"
    assert result.coverage["v1_lines"] == len(v1)


def test_only_allowlisted_fields_and_scalar_values_are_exported(tmp_path):
    """The writer's allowlist, applied again: whatever an older build wrote, only TRACE_FIELDS leave."""
    from collab.orchestration_schema import TRACE_FIELDS
    source = _write(tmp_path / "s", [_v2(1, extra_field="x", nested={"a": 1}, listed=[1, 2],
                                         reason={"text": "a dict"}, dur_ms="12", wait="provider")])
    record = X.export([source]).records[0]
    assert set(record) <= TRACE_FIELDS
    assert record["wait"] == "provider" and "reason" not in record and "dur_ms" not in record


def test_the_export_is_bounded_at_two_megabytes_and_keeps_failures_first(tmp_path):
    """Thirty thousand records: under 2 MB, every failure and slow record kept, the rest counted out."""
    rows = []
    for i in range(1, 30_001):
        failing = i % 1000 == 0
        rows.append(_v2(i, event="launch.failed" if failing else "check.ok",
                        outcome="failed" if failing else "ok", reason="rate_limit" if failing else "fine",
                        dur_ms=5 if not failing else 600, quota_age_s=240, used_pct=96))
    # Five day files of 6,000 records: each under the writer's 5 MB day cap,
    # as real files are.
    for day in range(5):
        source = _write(tmp_path / "big", rows[day * 6000:(day + 1) * 6000], name=f"2026-12-1{day}.jsonl")
    result = X.export([source])
    assert result.coverage["files_truncated"] == 0
    assert len(result.text.encode()) <= X.MAX_EXPORT_BYTES
    assert result.coverage["left_out_for_size"] > 0
    assert sum(1 for r in result.records if r.get("outcome") == "failed") == 30
    header = json.loads(result.text.splitlines()[0])
    assert header["collab_export"] == 1 and header["coverage"]["left_out_for_size"] == result.coverage["left_out_for_size"]


def test_two_machines_merge_with_their_pseudonyms_as_they_are(tmp_path):
    """Records from two sources interleave by instance and lseq; pp_N is never rewritten."""
    a = _write(tmp_path / "a", [_v2(i, inst="i_aaaaaaaa", mach="m_a3a3a3a3", who="pp_2") for i in (1, 2, 3)])
    b = _write(tmp_path / "b", [_v2(i, inst="i_bbbbbbbb", mach="m_b7b7b7b7", who="pp_2") for i in (77, 78)])
    result = X.export([a, b, a])                   # a named twice: counted once
    keys = [(r["mach"], r["lseq"]) for r in result.records]
    assert keys == [("m_a3a3a3a3", 1), ("m_a3a3a3a3", 2), ("m_a3a3a3a3", 3), ("m_b7b7b7b7", 77), ("m_b7b7b7b7", 78)]
    assert {r["who"] for r in result.records} == {"pp_2"}
    assert result.coverage["duplicates"] == 3 and result.coverage["sources"] == 3


def test_coverage_names_gaps_drops_caps_and_damaged_lines(tmp_path):
    """What is NOT in the export is said: lseq holes, queue drops, capped days, bad lines."""
    rows = [_v2(i) for i in (1, 2, 5, 6, 9)]
    rows += [{"ts": 1766000000.0, "proc": "station", "pid": 1, "event": "dropped", "records": 12},
             {"ts": 1766000000.0, "proc": "station", "pid": 1, "event": "cap_reached"},
             {"ts": 1766000001.0, "proc": "station", "pid": 1, "event": "cap_dropped", "records": 40},
             "{not json", "x" * 5000]
    cov = X.export([_write(tmp_path / "s", rows)]).coverage
    assert cov["lseq_gaps"] == {"m_b7b7b7b7/i_a1b2c3d4": [[3, 4], [7, 8]]}
    assert cov["records_missing_in_gaps"] == 4
    assert cov["queue_dropped"] == 12 and cov["capped_days"] == 1 and cov["cap_dropped"] == 40
    assert cov["malformed_lines"] == 1 and cov["oversize_lines"] == 1


def test_an_export_read_back_as_a_source_carries_its_coverage(tmp_path):
    """Merging an export from another machine keeps that machine's drop counts."""
    other = X.export([_write(tmp_path / "remote", [_v2(1, mach="m_b7b7b7b7"),
                                                   {"ts": 1.0, "proc": "d", "pid": 1, "event": "dropped",
                                                    "records": 7}])])
    received = tmp_path / "remote-export.jsonl"
    received.write_text(other.text)
    mine = _write(tmp_path / "local", [_v2(1, inst="i_cccccccc", mach="m_a3a3a3a3")])
    merged = X.export([mine, received])
    assert {r["mach"] for r in merged.records} == {"m_a3a3a3a3", "m_b7b7b7b7"}
    assert merged.coverage["queue_dropped"] == 7


def test_the_window_filters_on_each_writers_own_clock(tmp_path):
    """--since selects records; it never reorders them."""
    source = _write(tmp_path / "s", [_v2(i) for i in range(1, 11)])
    result = X.export([source], since=1766000005.0)
    assert [r["lseq"] for r in result.records] == [5, 6, 7, 8, 9, 10]


def test_records_from_the_real_writer_survive_the_export(tmp_path, monkeypatch):
    """What diagnostics.trace writes is exactly what export keeps: no field the writer allowed is lost."""
    from collab import diagnostics
    monkeypatch.setattr(diagnostics, "enabled", lambda: True)
    monkeypatch.setattr(diagnostics, "tracing_enabled", lambda: True)
    diagnostics.begin(tmp_path, "station")
    try:
        diagnostics.trace("launch.started", op="op_7f3a9c21", attempt=1, stage="launch", dur_ms=2840,
                          trigger="human_request", reason="profile:codex", outcome="ok", wait="provider")
        diagnostics.trace("launch.failed", op="op_7f3a9c21", attempt=1, outcome="failed",
                          error_class="rate_limit", retry_in_ms=90000)
        diagnostics.flush()
    finally:
        diagnostics.close()
        diagnostics._root = None
    records = X.export([tmp_path]).records
    events = {r["event"]: r for r in records}
    assert events["launch.started"]["reason"] == "profile:codex" and events["launch.started"]["dur_ms"] == 2840
    assert events["launch.failed"]["error_class"] == "rate_limit"


def test_run_writes_a_file_and_says_what_it_holds(tmp_path):
    source = _write(tmp_path / "s", [_v2(1), _v2(3)])
    said = []
    assert X.run([str(source)], output=str(tmp_path / "out.jsonl"), out=said.append) == 0
    assert "2 records from 1 source" in said[0] and "1 missing in lseq gaps" in said[0]
    assert (tmp_path / "out.jsonl").read_text().startswith('{"collab_export": 1')


def test_a_file_past_the_writers_day_cap_is_read_only_that_far_and_said(tmp_path, monkeypatch):
    """A file grown past what the writer allows is damage; reading stops, and coverage says so."""
    monkeypatch.setattr(X, "MAX_FILE_BYTES", 2000)
    source = _write(tmp_path / "s", [_v2(i) for i in range(1, 100)])
    result = X.export([source])
    assert 0 < len(result.records) < 99 and result.coverage["files_truncated"] == 1


@pytest.mark.parametrize("field", FREE_FORM)
def test_every_free_form_field_holds_only_its_vocabulary(tmp_path, field):
    """Each probe in each free-form field is replaced by «other» and counted; nothing of it leaves."""
    rows = [_v2(i, **{field: probe}) for i, probe in enumerate(LEAKED, start=1)]
    result = X.export([_write(tmp_path / field, rows)])
    for probe in LEAKED:
        assert probe not in result.text, (field, probe)
    if field != "event":
        assert {r[field] for r in result.records} == {"other"}
    assert result.coverage["values_replaced"] >= len(LEAKED)


def test_values_the_writers_emit_pass_unchanged(tmp_path):
    """The vocabulary is the writers' own: real classes survive, so the report still has data."""
    row = _v2(1, event="launch.failed", stage="launch", proc="station", build="2.9.0", error_class="rate_limit",
              wait="quota_reset", outcome="failed", kind="codex", profile="codex", trigger="human_request",
              reason="skill:review,capacity_ok", verification="pending")
    record = X.export([_write(tmp_path / "s", [row])]).records[0]
    for name, value in row.items():
        assert record[name] == value, name


# --- F8: the reader is bounded as bytes arrive, measured ------------------------------------

_MEASURE = r"""
import json, resource, sys, time
sys.path.insert(0, sys.argv[1])
from collab import log_export as X
before = resource.getrusage(resource.RUSAGE_SELF)
start = time.monotonic()
result = X.export(sys.argv[2:])
after = resource.getrusage(resource.RUSAGE_SELF)
print(json.dumps({"peak_mib": after.ru_maxrss / 1024, "base_mib": before.ru_maxrss / 1024,
                  "cpu": after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime,
                  "wall": time.monotonic() - start, "records": len(result.records),
                  "coverage": result.coverage}))
"""


def _measure(*paths):
    import subprocess
    import sys
    src = str(Path(__file__).resolve().parents[1] / "src")
    done = subprocess.run([sys.executable, "-c", _MEASURE, src, *map(str, paths)], capture_output=True,
                          text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_a_huge_file_with_no_newline_costs_a_bounded_read(tmp_path):
    """400 MB, one «line»: the second review measured 794 MB peak RSS. Now a few MiB and milliseconds.

    Measured here (WSL2, 2026-12-17, two runs, in a fresh process): peak RSS
    grew by 0.0 MiB over the process's own baseline, 0.011–0.012 s CPU and
    wall – the reader stops at the 6 MB file budget and never holds more than
    MAX_LINE of a line.
    """
    flood = tmp_path / "flood" / "diagnostics"
    flood.mkdir(parents=True)
    with open(flood / "2026-12-17.jsonl", "wb") as fh:
        fh.truncate(400 * 1024 * 1024)                     # sparse: 400 MB of zero bytes, no newline
    got = _measure(flood.parent)
    assert got["peak_mib"] - got["base_mib"] < 16, got
    assert got["cpu"] < 1.0 and got["wall"] < 3.0, got
    assert got["coverage"]["files_truncated"] == 1 and got["records"] == 0


def test_a_huge_file_of_valid_lines_and_a_symlink_to_it_are_read_only_to_the_budget(tmp_path):
    """60 MB of real records, and a link to it: both stop at MAX_FILE_BYTES, memory flat.

    Measured here (WSL2, 2026-12-17, two runs): 0.78–0.79 s CPU for the two
    6 MB reads (10,790 records kept after de-duplication), peak RSS 0.0 MiB
    over the process's baseline – bounded by the budget, not by the 60 MB on
    disk.
    """
    real = tmp_path / "real" / "diagnostics"
    real.mkdir(parents=True)
    line = (json.dumps(_v2(1)) + "\n").encode()
    with open(real / "2026-12-17.jsonl", "wb") as fh:
        for i in range(1, 60 * 1024 * 1024 // len(line)):
            fh.write(json.dumps(_v2(i)).encode() + b"\n")
    linked = tmp_path / "linked" / "diagnostics"
    linked.mkdir(parents=True)
    (linked / "2026-12-17.jsonl").symlink_to(real / "2026-12-17.jsonl")
    got = _measure(real.parent, linked.parent)
    assert got["coverage"]["files_truncated"] == 2, got
    assert got["records"] <= X.MAX_FILE_BYTES // len(line) + 1
    assert got["peak_mib"] - got["base_mib"] < 120 and got["cpu"] < 5.0, got


def test_an_overlong_line_is_skipped_to_its_newline_and_the_next_lines_still_read(tmp_path):
    """A 100 KB line across chunk boundaries is dropped whole; the records after it are kept."""
    source = tmp_path / "s"
    _write(source, [_v2(1), "x" * 100_000, _v2(2), "y" * (X.CHUNK * 2 + 7), _v2(3)])
    result = X.export([source])
    assert [r["lseq"] for r in result.records] == [1, 2, 3]
    assert result.coverage["oversize_lines"] == 2


def test_a_file_that_grows_while_it_is_read_stops_at_the_budget(tmp_path, monkeypatch):
    """A writer appending without end cannot keep the reader reading."""
    import threading
    monkeypatch.setattr(X, "MAX_FILE_BYTES", 200_000)
    source = tmp_path / "s"
    path = _write(source, [_v2(1)]) / "diagnostics" / "2026-12-17.jsonl"
    stop = threading.Event()

    def grow():
        with open(path, "ab") as fh:
            n = 2
            while not stop.is_set():
                fh.write((json.dumps(_v2(n)) + "\n").encode())
                fh.flush()
                n += 1

    writer = threading.Thread(target=grow, daemon=True)
    writer.start()
    try:
        import time
        started = time.monotonic()
        result = X.export([source])
        assert time.monotonic() - started < 5
    finally:
        stop.set()
        writer.join(5)
    assert 0 < len(result.records) <= 200_000 // 100


def _session_with_an_inbox(directory: Path, secret: str) -> Path:
    """A session directory as a participant's home holds it: the inbox beside the traces."""
    from collab.protocol import Envelope
    directory.mkdir(parents=True, exist_ok=True)
    received = Envelope(kind="chat", sender="ann", text=secret, room="design", seq=7,
                        body={"event": secret, "note": secret})
    with open(directory / "inbox.jsonl", "w") as fh:
        fh.write(json.dumps(received.to_dict(), ensure_ascii=False) + "\n")
    _write(directory, [_v2(1)])
    return directory


def test_a_session_directory_is_read_for_its_traces_never_its_inbox(tmp_path):
    """The inbox holds message TEXT, and a session directory holds the inbox.

    Before this, a session directory named as a source – which is what `collab
    logs report` and `export` pass when given no path – was read for the FIRST
    directory holding any `*.jsonl`, itself before its `diagnostics/`: the
    inbox was read and the traces beside it were not. Now only the writer's
    day files are read, `diagnostics/` first."""
    secret = "inbox-secret-please-review-my-plan"
    source = _session_with_an_inbox(tmp_path / "s_1", secret)
    (source / "diagnostics" / "notes.jsonl").write_text(json.dumps(_v2(2, reason=secret)) + "\n")
    (source / "feedback").mkdir()
    (source / "feedback" / "marks.jsonl").write_text(json.dumps(_v2(3)) + "\n")
    result = X.export([source])
    assert secret not in result.text
    assert [r["lseq"] for r in result.records] == [1], "only the day file's record"
    assert result.coverage["v1_lines"] == 0, "the inbox was not even read"


def test_an_inbox_line_read_as_a_trace_emits_nothing(tmp_path):
    """What the earlier reader did with the inbox, proved harmless: every inbox
    line is an `Envelope.to_dict()`, which has no top-level `v` and no
    top-level `event`, so each was counted as version 1 and nothing of it –
    no text, no body, no coverage marker – reached an export. Read here as a
    file, which is how the inbox was read then."""
    secret = "inbox-secret-please-review-my-plan"
    source = _session_with_an_inbox(tmp_path / "s_1", secret)
    line = json.loads((source / "inbox.jsonl").read_text())
    assert "v" not in line and "event" not in line, sorted(line)
    result = X.export([source / "inbox.jsonl"])
    assert secret not in result.text
    assert result.records == [] and result.coverage["v1_lines"] == 1
    assert result.coverage.get("last_error", "") == ""
