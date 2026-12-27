"""`collab feedback`: say «that was slow» or «that never happened» where it happened.

Plan section 4.12 («Feedback where it happens») and row G7.4. A person marks
an event – or a time when something should have happened and did not – as
helpful, slow, incorrect, redundant or missed. That mark is STRUCTURED: a
kind, a hub sequence number or a time window, and nothing else. Whatever they
type to explain it is FREE TEXT and lives in a file of its own, never in the
diagnostic trace and never in an operation: it is theirs, it is not
allowlisted, and it only leaves when they read the draft and share it.

The draft joins the existing issue draft (`cli.cmd_issue`), which posts
nothing. It carries the marks, each with its note shown as theirs, the trace
records around each mark passed through `log_export`'s closed vocabularies,
a redaction preview that names anything in the free text that looks like a
secret, and the coverage of the records.

WHERE OPERATION RECORDS ATTACH. A mark attaches to a hub event by its `seq`,
or to a time window; when the marked event records an operation, the mark
also names that `op`. `attach_records` is the one place that decides which
trace records a mark carries: the operation's whole linked thread when there
is one (G7.2's records), the time window otherwise.

Public surface
--------------

``KINDS`` – helpful, slow, incorrect, redundant, missed.
``record(directory, kind, *, seq=None, window=None, note="", expected="", now=None) -> dict``
``entries(directory) -> list[dict]`` / ``remove(directory, entry_id) -> bool``
``note_of(directory, entry_id) -> dict`` – the free text, read back.
``attach_records(entry, sources) -> tuple[list[dict], dict]``
``draft(directory, *, sources, version) -> str`` – the issue-draft section.
``issue_section(profile) -> str`` – what `cmd_issue` appends.
``run(args, profile, *, out=print) -> int`` – `collab feedback …`.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import time
from typing import Any, Callable, Iterable

KINDS = ("helpful", "slow", "incorrect", "redundant", "missed")
DIRNAME = "feedback"
MARKS = "marks.jsonl"
NOTES = "notes"
#: Marks kept. A person flags a handful a day; past this the oldest go first.
MAX_MARKS = 500
#: The marks file read at most this far: 500 marks are ~100 KB.
MAX_MARKS_BYTES = 1_000_000
#: One note, and one expected outcome. A paragraph, not a log.
MAX_NOTE = 2000
#: A missing event's window, when the text names a time: that time ± this.
WINDOW_AROUND = 15 * 60
#: A missing event's window when the text names no time: the last half hour.
WINDOW_DEFAULT = 30 * 60
#: Records shown per mark in the draft.
MAX_RECORDS_PER_MARK = 40

#: What the redaction preview looks for in free text. A PREVIEW, not a
#: filter: free text is the person's, shown to them before they share it;
#: these are the things worth a second look.
SUSPECT = {
    "a URL or host name": re.compile(r"\b[a-z][a-z0-9+.-]*://\S+|\b[a-z0-9-]+(\.[a-z0-9-]+)+\.(app|com|net|io|dev|org|ai)\b",
                                     re.I),
    "an e-mail address": re.compile(r"\b[^\s@]+@[^\s@]+\.[a-z]{2,}\b", re.I),
    "an IP address": re.compile(r"\b\d{1,3}(\.\d{1,3}){3}(:\d+)?\b"),
    "a home path": re.compile(r"(/home/|/Users/|[A-Z]:\\\\Users\\\\)\S+"),
    "something shaped like a key or token": re.compile(
        r"(?i)\b(sk-|ghp_|github_pat_|xox[abprs]-|AKIA|AIza|bearer\s)\S*|\b[A-Za-z0-9+/_=.-]{32,}\b"),
    "a password": re.compile(r"(?i)\b(pass(word)?|pwd)\s*[=:]\s*\S+"),
}


def _dir(directory: Path | str) -> Path:
    path = Path(directory) / DIRNAME
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    (path / NOTES).mkdir(exist_ok=True, mode=0o700)
    return path


def _clip(text: str) -> str:
    return (text or "").strip()[:MAX_NOTE]


def window_from(text: str, now: float) -> tuple[float, float]:
    """The time window a «missing» report names: HH:MM in its text ± 15 min, else the last 30 min."""
    found = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", text or "")
    if not found:
        return now - WINDOW_DEFAULT, now
    local = time.localtime(now)
    at = time.mktime((local.tm_year, local.tm_mon, local.tm_mday, int(found.group(1)), int(found.group(2)),
                      0, 0, 0, -1))
    if at > now + 60:
        at -= 86_400          # «around 23:50» said just after midnight means yesterday
    return at - WINDOW_AROUND, at + WINDOW_AROUND


OP_ID = re.compile(r"op_[0-9a-f]{4,32}")


def op_of(event: Any) -> str | None:
    """The operation a hub event records, when it records one (`KIND_OP` bodies carry it)."""
    body = getattr(event, "body", None) or {}
    op = body.get("op") if isinstance(body, dict) else None
    ident = op.get("op_id") if isinstance(op, dict) else None
    return ident if isinstance(ident, str) and OP_ID.fullmatch(ident) else None


def record(directory: Path | str, kind: str, *, seq: int | None = None,
           window: tuple[float, float] | None = None, note: str = "", expected: str = "",
           now: float | None = None, op: str | None = None) -> dict[str, Any]:
    """Store one mark. The structured part and the free text go to separate files."""
    if kind not in KINDS:
        raise ValueError(f"feedback is one of {', '.join(KINDS)}")
    if (seq is None) == (window is None):
        raise ValueError("feedback names one event (its seq) or one time window, not both or neither")
    if seq is not None and (type(seq) is not int or seq < 0):
        raise ValueError("an event is named by its hub sequence number")
    now = time.time() if now is None else now
    entry: dict[str, Any] = {"id": "fb_" + secrets.token_hex(6), "at": round(now, 3), "kind": kind,
                             "target": {"seq": seq} if seq is not None
                             else {"window": [round(window[0], 3), round(window[1], 3)]},
                             # The operation the marked event records, when it records one.
                             "op": op if isinstance(op, str) and OP_ID.fullmatch(op) else None}
    note, expected = _clip(note), _clip(expected)
    entry["has_note"] = bool(note or expected)
    base = _dir(directory)
    if entry["has_note"]:
        path = base / NOTES / f"{entry['id']}.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"note": note, "expected": expected}, fh)
    kept = entries(directory)[-(MAX_MARKS - 1):] + [entry]
    tmp = base / f"{MARKS}.{os.getpid()}.tmp"
    tmp.write_text("".join(json.dumps(e, sort_keys=True) + "\n" for e in kept), encoding="utf-8")
    tmp.chmod(0o600)
    os.replace(tmp, base / MARKS)
    return entry


def entries(directory: Path | str) -> list[dict[str, Any]]:
    path = Path(directory) / DIRNAME / MARKS
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_MARKS_BYTES)
    except OSError:
        return []
    out = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("kind") in KINDS and isinstance(entry.get("id"), str):
            out.append(entry)
    return out


def note_of(directory: Path | str, entry_id: str) -> dict[str, str]:
    if not re.fullmatch(r"fb_[0-9a-f]{12}", entry_id or ""):
        return {}
    try:
        data = json.loads((Path(directory) / DIRNAME / NOTES / f"{entry_id}.json").read_text()[:20_000])
    except (OSError, ValueError):
        return {}
    return {k: str(data.get(k) or "")[:MAX_NOTE] for k in ("note", "expected")}


def remove(directory: Path | str, entry_id: str) -> bool:
    kept = [e for e in entries(directory) if e["id"] != entry_id]
    if len(kept) == len(entries(directory)):
        return False
    base = _dir(directory)
    tmp = base / f"{MARKS}.{os.getpid()}.tmp"
    tmp.write_text("".join(json.dumps(e, sort_keys=True) + "\n" for e in kept), encoding="utf-8")
    os.replace(tmp, base / MARKS)
    (base / NOTES / f"{entry_id}.json").unlink(missing_ok=True)
    return True


def suspects(text: str) -> list[str]:
    """What in this free text deserves a second look before sharing."""
    return [label for label, pattern in SUSPECT.items() if pattern.search(text or "")]


# --- what a mark carries -------------------------------------------------------------------

def attach_records(entry: dict[str, Any], sources: Iterable[Path | str],
                   event_ts: float | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """THE ONE PLACE that decides which trace records a mark carries.

    BY OPERATION when the mark names one (G7.2 emits linked records): every
    record whose `op`, `parent` or `of` is that operation, in causal order
    (`log_report.causal_order`) – the whole thread of what happened to it,
    on every machine whose records are on file, whenever it happened. BY TIME
    otherwise, or when no record names the operation: the mark's own window,
    or five minutes either side of the event, on each writer's own clock.
    Everything returned has passed `log_export.read`: allowlisted fields and
    closed vocabularies only.
    """
    from .log_export import read
    op = entry.get("op")
    if op:
        from .log_report import causal_order
        records, coverage = read(sources)
        linked = [r for r in records if op in (r.get("op"), r.get("parent"), r.get("of"))]
        if linked:
            return causal_order(linked)[:MAX_RECORDS_PER_MARK], coverage
    if "window" in entry.get("target", {}):
        start, end = entry["target"]["window"]
    elif event_ts is not None:
        start, end = event_ts - 300, event_ts + 300
    else:
        start, end = entry["at"] - 300, entry["at"]
    records, coverage = read(sources, since=start, until=end)
    return records[:MAX_RECORDS_PER_MARK], coverage


def _event(directory: Path | str, seq: int) -> Any:
    """The marked event from this participant's own inbox, or None."""
    try:
        from .client.inbox import Inbox
        found = Inbox(Path(directory), readonly=True).after(seq - 1, limit=1)
        return found[0] if found and found[0].seq == seq else None
    except Exception:  # noqa: BLE001 – no inbox: the mark carries its seq alone
        return None


def _event_ts(directory: Path | str, seq: int) -> float | None:
    """When the marked event happened – its time, not its words."""
    event = _event(directory, seq)
    if event is None:
        return None
    try:
        from datetime import datetime
        return datetime.fromisoformat(event.ts.replace("Z", "+00:00")).timestamp()    # Python 3.10 reads no «Z»
    except (AttributeError, TypeError, ValueError):
        return None


def draft(directory: Path | str, *, sources: Iterable[Path | str] | None = None,
          version: str = "") -> str:
    """The issue-draft section for every mark: structured part, the person's text, records, preview."""
    sources = list(sources) if sources is not None else [Path(directory)]
    marks = entries(directory)
    lines = [f"# Issue draft · collab {version} · NOT SENT · review before sharing", ""]
    if not marks:
        lines.append("No feedback recorded. `collab feedback slow --last` marks the latest event.")
        return "\n".join(lines) + "\n"
    flagged: list[str] = []
    coverage: dict[str, Any] = {}
    for entry in marks:
        target = entry["target"]
        where = (f"event seq {target['seq']}" if "seq" in target else
                 "window " + " – ".join(time.strftime("%H:%M", time.localtime(t)) for t in target["window"]))
        lines.append(f"Feedback: {entry['kind'].upper()} on {where}   [{entry['id']}]")
        text = note_of(directory, entry["id"]) if entry.get("has_note") else {}
        if text.get("expected"):
            lines.append(f"Expected (yours, free text): «{text['expected']}»")
        if text.get("note"):
            lines.append(f"Note (yours, free text): «{text['note']}»   "
                         f"[remove: collab feedback remove {entry['id']}]")
        for label in suspects(" ".join(text.values())):
            flagged.append(f"{entry['id']}: {label}")
        ts = _event_ts(directory, target["seq"]) if "seq" in target else None
        records, coverage = attach_records(entry, sources, ts)
        machines = {r.get("mach") for r in records}
        lines.append(f"Window: {len(records)} record(s), {len(machines)} machine(s)"
                     + ("" if records else " – no trace records here yet (linked records arrive with G7.2)"))
        for r in records:
            lines.append("  " + json.dumps(r, sort_keys=True, ensure_ascii=False))
        lines.append("")
    replaced = coverage.get("values_replaced", 0) + coverage.get("fields_removed", 0)
    lines.append("Redaction preview: the records above passed the export's allowlist"
                 + (f" ({replaced} value(s) replaced or removed)" if replaced else "") + ".")
    if flagged:
        lines.append("Your free text contains, and you should look at before sharing:")
        lines += [f"  - {item}" for item in flagged]
    else:
        lines.append("Nothing in your free text looks like a secret; review it before sharing anyway.")
    lines.append(f"Coverage: {coverage.get('records', 0)} record(s) read · "
                 f"{coverage.get('records_missing_in_gaps', 0)} missing in lseq gaps · "
                 f"{coverage.get('queue_dropped', 0)} dropped · selected records only.")
    return "\n".join(lines) + "\n"


def issue_section(profile: Any) -> str:
    """What `cmd_issue` appends to the issue body: the marks, or "" when there are none."""
    from . import __version__
    if not entries(profile.dir):
        return ""
    return "\n" + draft(profile.dir, version=__version__)


# --- the command ---------------------------------------------------------------------------

def run(args: Any, profile: Any, *, out: Callable[[str], None] = print) -> int:
    """`collab feedback KIND (--last | --seq N | --missing TEXT) [--note T] [--expected T]`,
    `collab feedback list`, `collab feedback remove ID`, `collab feedback draft [-o FILE]`."""
    action = getattr(args, "kind", None)
    directory = profile.dir
    if (stray := getattr(args, "id", None)) and action != "remove":
        # WORDS WITHOUT `--note` IN FRONT. The place is that of `remove`'s id, so `feedback slow "the list felt stuck" --last` was
        # taken, the words dropped, and the answer was «your note stays in its own file», with status 0. REFUSED AND NOT GUESSED: the
        # command's help gives a person's words one place, and an id typed to `draft` is no note.
        import shlex
        how = f"write them as `--note {shlex.quote(stray)}`" if action in KINDS else f"`collab feedback {action}` takes none"
        out(f"collab: these words have no place there: «{stray}» – {how}. Nothing was recorded")
        return 2
    if action == "list":
        for entry in entries(directory):
            target = entry["target"]
            where = f"seq {target['seq']}" if "seq" in target else "a time window"
            out(f"{entry['id']}  {entry['kind']:<9} {where}{'  (note)' if entry.get('has_note') else ''}")
        return 0
    if action == "remove":
        ident = getattr(args, "id", "") or ""
        if remove(directory, ident):
            out(f"removed {ident} and its note")
            return 0
        out(f"no feedback {ident}")
        return 1
    if action == "draft":
        from . import __version__
        text = draft(directory, version=__version__)
        if getattr(args, "output", None):
            Path(args.output).write_text(text, encoding="utf-8")
            out(f"wrote {args.output} – nothing has been sent anywhere")
        else:
            out(text.rstrip("\n"))
        return 0
    missing = getattr(args, "missing", None)
    kind = "missed" if missing is not None and action in (None, "missed") else action
    if kind not in KINDS:
        out(f"collab: feedback is one of {', '.join(KINDS)}, or list / remove / draft")
        return 2
    try:
        if missing is not None:
            # A `--note` beside it is the person's words as well: it was dropped, and said to be kept.
            more = getattr(args, "note", "") or ""
            entry = record(directory, kind, window=window_from(missing, time.time()), note=f"{missing}\n{more}" if more else missing,
                           expected=getattr(args, "expected", "") or "")
        else:
            seq = getattr(args, "seq", None)
            if seq is None and getattr(args, "last", False):
                from .client.inbox import Inbox
                seq = Inbox(Path(directory), readonly=True).last_seq() or None
            if seq is None:
                out("collab: name the event: --last, --seq N, or --missing \"what you expected\"")
                return 2
            entry = record(directory, kind, seq=int(seq), note=getattr(args, "note", "") or "",
                           expected=getattr(args, "expected", "") or "",
                           op=op_of(_event(directory, int(seq))))
    except (ValueError, OSError) as exc:
        out(f"collab: {exc}")
        return 1
    # OF A NOTE ONLY WHERE THERE IS ONE: this line said so of a mark without a word, and nobody looked for what had been lost.
    out(f"recorded {entry['kind']} feedback {entry['id']} – {'your note stays in its own file; ' if entry['has_note'] else ''}"
        "`collab feedback draft` shows what an issue would carry")
    return 0
