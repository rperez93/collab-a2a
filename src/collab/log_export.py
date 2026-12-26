"""`collab logs export`: the v2 trace records of one or more sessions, bounded and allowlisted.

Plan section 4.12 and row G7.5. What leaves this machine is what a maintainer
asked to see and nothing else: the version-2 trace records (`diagnostics.trace`),
each re-checked against the SAME allowlist the writer applied
(`orchestration_schema.TRACE_FIELDS`), merged from as many session
diagnostics directories – or earlier exports – as were named, and capped at
`MAX_EXPORT_BYTES`.

WHY CHECK AGAIN ON THE WAY OUT. The writer filters, but the files on disk
are older than the writer that reads them, may have been written by another
build, and are plain text anybody can append to. An export is the one place
the promise «events, never content» is made to someone else, so it is kept
here by construction rather than inherited:

* only `v: 2` records; version-1 lines (`diagnostics.log`) are read for their
  coverage markers – `dropped`, `lost`, `cap_reached`, `cap_dropped` – and
  never exported;
* only allowlisted fields, only scalar values, `who` only as a pseudonym,
  ids only in their own shape, and free-form values only from each field's
  CLOSED VOCABULARY (`VOCABULARY`) – anything else becomes «other», counted;
* sources are named «source 1, 2 …», never by path.

Pseudonyms (`pp_N`) are left as they are: they are session-scoped by
construction (`diagnostics.pseudonym`), so they link a session's records to
one another and to nothing outside it.

COVERAGE IS PART OF EVERY EXPORT, in its first line: per process instance,
the gaps in `lseq` (records written and not on file, or not exported), the
queue's dropped markers, lost writes, capped days, how many records were
left out to keep under the cap and how many fields were removed. An export
that silently lacked records would read as «nothing happened».

Public surface
--------------

``export(sources, *, since=None, until=None, limit=MAX_EXPORT_BYTES) -> Export``
    ``sources`` are diagnostics directories, session directories holding one,
    or export files. ``since``/``until`` are Unix seconds on the WRITING
    machine's clock – a window, never an ordering.

``Export.text`` – JSON lines: a header ``{"collab_export": 1, "coverage": …}``
then the records, grouped by process instance in ``lseq`` order.
``Export.records`` / ``Export.coverage`` – the same, as data.

``read(sources, …) -> tuple[list[dict], dict]`` – the allowlisted records and
the coverage, for `log_report`, which reads exactly what an export holds.

``run(paths, *, since_seconds=None, output=None, out=print) -> int``
    The `collab logs export` entry point for cli.py.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import json
from pathlib import Path
import re
import time
from typing import Any, Callable, Iterable

from .orchestration_schema import TRACE_FIELDS

#: The whole export, header included. Plan 4.12 «export bounded at 2 MB».
MAX_EXPORT_BYTES = 2_000_000
#: One line read from a file. A v2 record is at most 1 KiB at the writer
#: (`diagnostics.TRACE_RECORD_MAX`); v1 records are a few hundred bytes. A
#: line past this is damage or forgery and is skipped, counted.
MAX_LINE = 4096
#: One file. A day file is capped at 5 MB by the writer
#: (`diagnostics.DAY_CAP_BYTES`); reading stops a little past that.
MAX_FILE_BYTES = 6_000_000
#: Files per source: seven retained days, with room for exports and strays.
MAX_FILES = 64
#: Records held in memory while merging, across all sources.
MAX_RECORDS = 200_000
#: Sources per export.
MAX_SOURCES = 32

#: Fields whose values are identifiers, each with its own shape.
ID_SHAPES = {
    "op": re.compile(r"op_[0-9a-f]{4,32}"), "parent": re.compile(r"op_[0-9a-f]{4,32}"),
    "child": re.compile(r"op_[0-9a-f]{4,32}"), "of": re.compile(r"op_[0-9a-f]{4,32}"),
    "who": re.compile(r"pp_[0-9]{1,6}"), "issuer": re.compile(r"pp_[0-9]{1,6}"),
    "mach": re.compile(r"m_[0-9a-f]{2,32}"), "inst": re.compile(r"i_[0-9a-f]{2,32}"),
}
#: FREE-FORM FIELDS ARE CHECKED AGAINST CLOSED VOCABULARIES, never a pattern.
#: The first version accepted any «class» of a small alphabet and refused
#: credential-shaped runs; the second review got a public ngrok host, an API
#: host, an address with a port, a user name, a file name, `pwd=hunter2`, an
#: AWS secret and a JWT through it unchanged. A pattern cannot make an open
#: set safe, so each field may hold only values its writers can emit, and
#: anything else becomes «other», counted.
#:
#: Where the vocabulary lives: in `orchestration_schema`, beside
#: `TRACE_FIELDS`, so the writer and this reader hold one set. The events,
#: stages and decision factors there were written from the trace format's
#: design before any writer emitted a record; a writer that needs a new word
#: adds it there first.
from .orchestration_schema import (AGENT_KINDS, DISPATCH_STATES, ERROR_CLASSES, KINDS as OP_KINDS,
                                   LAUNCH_STATES, TRACE_EVENTS, TRACE_PROCS,
                                   TRACE_ERROR_CLASSES, TRACE_REASON_FACTORS as REASON_FACTORS, TRACE_STAGES, TRACE_TURN_OUTCOMES,
                                   WAIT_CLASSES, WAKE_REASONS)

VOCABULARY: dict[str, frozenset[str]] = {
    "event": TRACE_EVENTS,
    "stage": TRACE_STAGES,
    "proc": TRACE_PROCS,
    "error_class": TRACE_ERROR_CLASSES,
    "wait": frozenset(WAIT_CLASSES),
    "outcome": frozenset({"ok", *LAUNCH_STATES, *DISPATCH_STATES, *TRACE_TURN_OUTCOMES}),
    "kind": frozenset({*AGENT_KINDS, *OP_KINDS}),
    "profile": frozenset(AGENT_KINDS),
    "trigger": frozenset({*WAKE_REASONS, "human_request"}),
    "verification": frozenset({"pending"}),
    "phase": frozenset(),
}
#: `build` is open by nature, so it gets a shape of its own: a version number.
BUILD = re.compile(r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}(?:(?:a|b|rc|\.dev|\.post)[0-9]{1,4})?")
#: The words a reason's factor may be paired with: `profile:codex`, `skill:review`.
REASON_VALUES = frozenset({*AGENT_KINDS, *WAKE_REASONS})
OTHER = "other"


def _reason(value: str) -> str | None:
    """`factor[:value]` tokens joined by commas, each from the vocabulary; else None."""
    tokens = value.split(",")
    if not 0 < len(tokens) <= 8:
        return None
    for token in tokens:
        factor, _, word = token.partition(":")
        if factor not in REASON_FACTORS or (word and word not in REASON_VALUES):
            return None
    return value


def vocabulary_value(name: str, value: str) -> str | None:
    """The value if this field's vocabulary allows it, else None."""
    if name == "build":
        return value if BUILD.fullmatch(value) else None
    if name == "reason":
        return _reason(value)
    allowed = VOCABULARY.get(name)
    return value if allowed is not None and value in allowed else None
NUMERIC = ("v", "ts", "pid", "lseq", "count", "attempt", "dur_ms", "seq", "hub_seq", "retry_in_ms",
           "quota_age_s", "used_pct", "evidence", "elapsed_since_intent_ms", "tokens_in", "tokens_out")
#: The v1 events that describe what is NOT on file (`diagnostics.coverage`).
COVERAGE_EVENTS = ("dropped", "lost", "cap_reached", "cap_dropped")
#: Records the writer keeps first when it must drop; kept first here too.
SLOW_MS = 1000


@dataclass
class Export:
    records: list[dict[str, Any]]
    coverage: dict[str, Any]
    text: str = ""


def _day_file(path: Path) -> bool:
    """Named as the writer names its files – `diagnostics.path_for`: the UTC day,
    `YYYY-MM-DD.jsonl`, and nothing else. The writer's own sweeper uses the same
    test to tell its files from anybody else's."""
    if path.suffix != ".jsonl" or not path.is_file():
        return False
    try:
        date.fromisoformat(path.stem)
    except ValueError:
        return False
    return len(path.stem) == 10


def _files(source: Path) -> list[Path]:
    """The trace files a source names.

    A FILE is read as given: a day file someone copied, or an earlier export.
    A DIRECTORY is read for DAY FILES ONLY, and `<source>/diagnostics/` first.
    The first version took the first directory holding any `*.jsonl` and
    looked at the source itself before its `diagnostics/`. A session
    directory holds `inbox.jsonl` – the participant's received messages, text
    and all – so `collab logs report` and `export` with no path read the
    inbox, counted its lines as version 1, and never reached the hub's, the
    daemon's or the command's records beside it: every launch looked like the
    station's alone (found by the command-line acceptance test, case 6b).
    """
    if source.is_file():
        return [source]
    for candidate in (source / "diagnostics", source):
        if candidate.is_dir():
            found = sorted(p for p in candidate.glob("*.jsonl") if _day_file(p))
            if found:
                return found[-MAX_FILES:]
    return []


#: Bytes read per call. Small enough that a line past MAX_LINE is discarded
#: within one or two chunks, large enough that a 6 MB file is ~100 reads.
CHUNK = 65_536


def _lines(path: Path, counts: dict[str, int]) -> Iterable[str]:
    """Lines of at most MAX_LINE bytes, from at most MAX_FILE_BYTES of the file.

    BOUNDED AS THE BYTES ARRIVE, not after. The first version iterated the
    file object, whose readline has no ceiling: a 400 MB file with no newline
    became one 400 MB line held twice over – 794 MB peak RSS in 0.89 s,
    measured by the second review – and was only then counted as truncated.
    Now the file is read in CHUNKs, the file budget is charged per chunk, and
    a line that outgrows MAX_LINE is dropped at once and the rest of it
    skipped up to its newline without being kept. A symlink is followed to
    whatever it names and held to the same budget; a file that grows while it
    is read stops at the budget like any other.
    """
    try:
        fh = open(path, "rb")
    except OSError:
        counts["unreadable_files"] += 1
        return
    with fh:
        budget, held, skipping = MAX_FILE_BYTES, bytearray(), False
        while budget > 0:
            try:
                chunk = fh.read(min(CHUNK, budget))
            except OSError:
                counts["unreadable_files"] += 1
                return
            if not chunk:
                break
            budget -= len(chunk)
            start = 0
            while start < len(chunk):
                newline = chunk.find(b"\n", start)
                piece = chunk[start:] if newline < 0 else chunk[start:newline]
                if skipping:
                    pass
                elif len(held) + len(piece) > MAX_LINE:
                    counts["oversize_lines"] += 1
                    held.clear()
                    skipping = True
                else:
                    held += piece
                if newline < 0:
                    break
                if not skipping:
                    yield bytes(held).decode("utf-8", errors="replace")
                held.clear()
                skipping = False
                start = newline + 1
        if budget <= 0:
            try:
                more = fh.read(1)
            except OSError:
                more = b""
            if more:
                # Past the budget: what is held is half a line, and the rest
                # of the file is not read.
                counts["files_truncated"] += 1
                return
        if held and not skipping:
            yield bytes(held).decode("utf-8", errors="replace")


def clean(record: dict[str, Any], counts: dict[str, int]) -> dict[str, Any] | None:
    """The record as it may leave: allowlisted fields, scalar values, ids in shape, classes only."""
    if record.get("v") != 2 or not isinstance(record.get("event"), str):
        return None
    out: dict[str, Any] = {}
    for name, value in record.items():
        if name not in TRACE_FIELDS:
            counts["fields_removed"] += 1
            continue
        if isinstance(value, bool):
            out[name] = value
        elif name in NUMERIC:
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value == value \
                    and abs(value) < 1e15:
                out[name] = value
            else:
                counts["fields_removed"] += 1
        elif not isinstance(value, str):
            counts["fields_removed"] += 1
        elif name in ID_SHAPES:
            if ID_SHAPES[name].fullmatch(value):
                out[name] = value
            else:
                counts["fields_removed"] += 1
        else:
            kept = vocabulary_value(name, value)
            if kept is None:
                counts["values_replaced"] += 1
                out[name] = OTHER
            else:
                out[name] = kept
    if "event" not in out:
        return None
    return out


def _key(record: dict[str, Any]) -> tuple:
    return (record.get("mach", ""), record.get("inst", ""), record.get("lseq", 0))


def _keep_first(record: dict[str, Any]) -> bool:
    """A failure or a slow record: what the writer keeps first when it must drop."""
    outcome = record.get("outcome")
    return (outcome not in (None, "", "ok")) or (record.get("dur_ms") or 0) >= SLOW_MS \
        or record.get("event") in ("suppressed_duplicate", "wait")


def read(sources: Iterable[Path | str], *, since: float | None = None,
         until: float | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Allowlisted v2 records from every source, and what they say about what is missing."""
    counts = {"fields_removed": 0, "values_replaced": 0, "oversize_lines": 0, "malformed_lines": 0, "unreadable_files": 0,
              "files_truncated": 0, "v1_lines": 0, "duplicates": 0, "records_over_limit": 0}
    markers: list[dict[str, Any]] = []
    carried: list[dict[str, Any]] = []
    seen: dict[tuple, dict[str, Any]] = {}
    sources = [Path(s) for s in sources][:MAX_SOURCES]
    for source in sources:
        for path in _files(source):
            for line in _lines(path, counts):
                try:
                    raw = json.loads(line)
                except ValueError:
                    counts["malformed_lines"] += 1
                    continue
                if not isinstance(raw, dict):
                    counts["malformed_lines"] += 1
                    continue
                if "collab_export" in raw:
                    # An earlier export: its coverage travels with it.
                    if isinstance(raw.get("coverage"), dict):
                        carried.append(raw["coverage"])
                    continue
                if raw.get("v") != 2:
                    counts["v1_lines"] += 1
                    if raw.get("event") in COVERAGE_EVENTS:
                        markers.append({k: raw.get(k) for k in ("event", "records", "ts", "proc", "pid",
                                                                "error")})
                    continue
                ts = raw.get("ts")
                if isinstance(ts, (int, float)) and ((since and ts < since) or (until and ts > until)):
                    continue
                record = clean(raw, counts)
                if record is None:
                    counts["malformed_lines"] += 1
                    continue
                key = _key(record)
                if key in seen:
                    counts["duplicates"] += 1
                    continue
                if len(seen) >= MAX_RECORDS:
                    counts["records_over_limit"] += 1
                    continue
                seen[key] = record
    records = sorted(seen.values(), key=_key)
    coverage = _coverage(records, markers, carried, counts, len(sources))
    return records, coverage


def _coverage(records, markers, carried, counts, sources) -> dict[str, Any]:
    from . import diagnostics
    written = diagnostics.coverage(markers)
    error = written.get("last_error") or ""
    written["last_error"] = error if error in ("", *ERROR_CLASSES) else OTHER
    gaps: dict[str, list[list[int]]] = {}
    by_inst: dict[str, list[int]] = {}
    for record in records:
        if isinstance(record.get("lseq"), int) and record.get("inst"):
            by_inst.setdefault(f"{record.get('mach', '?')}/{record['inst']}", []).append(record["lseq"])
    missing = 0
    for inst, seqs in by_inst.items():
        seqs.sort()
        holes = [[a + 1, b - 1] for a, b in zip(seqs, seqs[1:]) if b - a > 1]
        if holes:
            gaps[inst] = holes[:20]
            missing += sum(b - a + 1 for a, b in holes)
    for earlier in carried:
        for name in ("queue_dropped", "lost", "cap_dropped", "capped_days"):
            if isinstance(earlier.get(name), int):
                written[name] = written.get(name, 0) + earlier[name]
    return {"sources": sources, "records": len(records), "instances": len(by_inst),
            "lseq_gaps": gaps, "records_missing_in_gaps": missing,
            "queue_dropped": written["queue_dropped"], "lost": written["lost"],
            "last_error": written["last_error"], "capped_days": written["capped_days"],
            "cap_dropped": written["cap_dropped"], **counts,
            "excluded": "raw messages, prompts, code, credentials, provider output, paths and URLs "
                        "are never recorded; version-1 records are not exported"}


def export(sources: Iterable[Path | str], *, since: float | None = None, until: float | None = None,
           limit: int = MAX_EXPORT_BYTES) -> Export:
    """Merge, re-check and bound. Over the cap, failures and slow records are kept first."""
    records, coverage = read(sources, since=since, until=until)
    lines = {id(r): json.dumps(r, ensure_ascii=False, sort_keys=True) for r in records}
    header_room = 4096
    budget = limit - header_room
    chosen: set[int] = set()
    for record in sorted(records, key=lambda r: not _keep_first(r)):
        size = len(lines[id(record)].encode("utf-8")) + 1
        if size <= budget:
            chosen.add(id(record))
            budget -= size
    kept = [r for r in records if id(r) in chosen]
    coverage = {**coverage, "records": len(kept), "left_out_for_size": len(records) - len(kept)}
    header = json.dumps({"collab_export": 1, "made_at": round(time.time()), "coverage": coverage},
                        ensure_ascii=False, sort_keys=True)
    text = "\n".join([header, *(lines[id(r)] for r in kept)]) + "\n"
    return Export(kept, coverage, text)


def run(paths: list[str], *, since_seconds: float | None = None, output: str | None = None,
        out: Callable[[str], None] = print) -> int:
    """`collab logs export [PATH …] [--since 2h] [-o FILE]`: write or print the export."""
    since = time.time() - since_seconds if since_seconds else None
    result = export([Path(p) for p in paths], since=since)
    if output:
        Path(output).write_text(result.text, encoding="utf-8")
        cov = result.coverage
        out(f"wrote {output}: {cov['records']} records from {cov['sources']} source(s)"
            f"{' · ' + str(cov['left_out_for_size']) + ' left out for size' if cov['left_out_for_size'] else ''}"
            f"{' · ' + str(cov['records_missing_in_gaps']) + ' missing in lseq gaps' if cov['records_missing_in_gaps'] else ''}")
    else:
        out(result.text.rstrip("\n"))
    return 0
