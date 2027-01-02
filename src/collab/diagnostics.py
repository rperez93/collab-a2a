"""An optional record of what the daemon and the hub actually did.

Everything else in collab reports the PRESENT: `status.json` says what is true
now, `collab check` says what is wrong now, the roster says who is here now. So
the one question nobody can answer is what happened an hour ago — the feed
dropped and came back, the wake tried twice and gave up, the daemon restarted
— and that is precisely the question a bug report is made of. Without it the
report is «it stopped working», and the answer is «what was it doing».

Three rules, and the second is why this ships off.

**It is off unless somebody turns it on.** A log nobody asked for, written for
the life of every session, is a file that grows on somebody's disk to answer a
question they may never ask. `collab config diagnostics on` is a decision, and
it reaches the daemon and hub already running on the next tick.

**It records events, never content.** Not one line of a message, not a
participant's name, not an invite or a token, not a URL with a hostname in it,
and no path under the reader's home directory — those become `~/…`. What is
left is the SHAPE of what happened: at this time, this process, this event, and
a handful of small classified fields. That is enough to see a wake failing
every two minutes or a feed dropping hourly, and it is not enough to
reconstruct anything anybody said. The rule is kept at both ends: the callers
pass classifications rather than free text, and `_safe` below scrubs whatever
does arrive.

**It never raises and never blocks.** It is called from a daemon heartbeat, an
exception handler and a shutdown path, and a diagnostic that can take down the
process it is diagnosing is worse than no diagnostic at all.

Version 2 (plan 4.12) adds LINKED records through `trace`: the same file,
queue and writer, a `v: 2` key old readers ignore, and the fields that let one
operation be followed across processes — an instance and its own sequence, a
pseudonymous machine and participant, causal `op`/`parent` links and a locally
measured duration. Those are opt-in on top of the record (`tracing_enabled`),
allowlisted field by field, and folded into a count when they are healthy
repeats. Every day file is capped (`DAY_CAP_BYTES`), and what the record failed
to keep — queue overflow, a full disk, the cap — is counted in `status()` and
said on the disk as soon as the disk will take it (`coverage`).

The daemon and the hub write to the same file — one per day, in the session's
own directory — distinguished by `proc`. One short line appended with `O_APPEND`
is written atomically by the kernel, which is what makes two processes on one
file safe here; a longer record, or one written in pieces, would not be.
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import re
import threading
import time
from collections import deque
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

#: Where the files live, under the session directory.
DIRNAME = "diagnostics"

#: How long a day's file is kept. A week covers «it broke over the weekend»,
#: which is the longest gap between a fault and somebody sitting down to report
#: it, and it bounds the disk this costs at seven files.
RETAIN_DAYS = 7

#: How often the sweep runs while a process is up, on top of once at start. A
#: session left open for a fortnight would otherwise keep every file it ever
#: wrote, because deletion only ever happened at a start it never had.
SWEEP_EVERY = 86_400.0

#: How often memory is sampled. Five minutes is enough to see a leak over an
#: afternoon and few enough lines that a week of them is still readable.
MEMORY_EVERY = 300.0

#: A hard cap on any one string that reaches a record. The fields here are
#: classifications, so nothing legitimate comes close; the cap is for the day
#: somebody passes something that is not.
MAX_FIELD = 200

#: How many fields one record may carry, for the same reason.
MAX_FIELDS = 20

#: `scheme://host` — the part of a URL that says WHERE, which is the part that
#: identifies a machine, a tunnel or a person. The scheme is kept because
#: «https» versus «http» is occasionally the fault itself.
_URL = re.compile(r"\b([a-z][a-z0-9+.-]*)://[^\s\"']*")

#: How many records may wait in memory for the writer. Five hundred is some
#: minutes of a busy daemon and a few tens of kilobytes; past it the oldest go,
#: because a queue that grows without limit while the disk is unwritable turns
#: the fault it was reporting into a larger one.
BUFFER_MAX = 500

#: How long a record may sit in that queue before it is written anyway. The
#: writer wakes on every record, so this is the ceiling on a quiet process
#: rather than the usual case.
FLUSH_EVERY = 5.0

#: How long `flush` waits for the disk. Bounded because it runs on a shutdown
#: path, and a diagnostic that hangs the shutdown it is describing is worse
#: than an incomplete file.
FLUSH_WAIT = 2.0

#: How much may go into one `write`. Small enough that a short write is not a
#: thing to reason about, and cut at line boundaries so a record is never in
#: two pieces — see `_chunks`.
WRITE_CAP = 8192

#: Events whose caller WAITS for the disk. Not «events that matter»: the writer
#: is notified on every record and `FLUSH_EVERY` is only the ceiling for a
#: process that has gone quiet, so an ordinary record is on its way to the disk
#: immediately either way. What this adds is the wait for confirmation, and the
#: only reason to pay for that is that the process may not exist a moment later.
#:
#: So: the one record whose process is genuinely leaving, and nothing else.
#: `error` was taken out first and `crash` followed it, for the same reason and
#: with the same measurement behind it. A crash is not always a death: both
#: `_log_crash` call sites in the daemon are inside the heartbeat, on the event
#: loop, and both are explicitly survivable — «the rest carries on». Waiting
#: there cost 2.001 seconds of blocked event loop per exception, measured, and
#: it fired exactly when the disk was misbehaving.
#:
#: The paths that really are about to die flush for themselves: `run_daemon`
#: and `hub_main` both call `flush` after recording the crash they are about to
#: re-raise. That is where the knowledge lives — the writer cannot tell a
#: survivable exception from a fatal one, and the caller always can.
URGENT = frozenset({"stop"})

#: The largest a day file may grow before ordinary records stop being written
#: to it. Set against what a week of this costs on the worst session seen: a
#: busy daemon and hub together wrote about 1.1 MB of v1 records in a day, and
#: the detailed v2 trace roughly doubles the record count. Five megabytes is
#: twice that with room to spare, so a healthy day never meets it; a day that
#: does is a loop writing the same thing forever, and seven of them (35 MB) is
#: still a sum nobody has to be asked about. The retention rule alone bounded
#: the NUMBER of files and nothing bounded their size.
DAY_CAP_BYTES = 5_000_000

#: What failures and slow operations may still add to a day file that has met
#: `DAY_CAP_BYTES`. They are the records a report is made of, so a flood of
#: healthy repeats must not be what silences them, but they are not allowed to
#: grow the file without limit either: a crash loop is also a flood.
PRIORITY_ALLOWANCE = 512_000

#: The largest one v2 trace record may be, encoded. The record is a dozen
#: classified fields; the 4.12 example is about 330 bytes. A record past this
#: is carrying something it should not — a list, a long string a caller passed
#: by mistake — and is dropped and counted rather than cut, because a cut
#: record is one somebody would read as complete.
TRACE_RECORD_MAX = 1024

#: The longest string one trace field may hold. Every legitimate trace value is
#: a class, an id or a short label; eighty characters is a generous ceiling for
#: those and keeps twelve fields well inside `TRACE_RECORD_MAX`.
TRACE_FIELD_MAX = 80

#: A trace whose caller measured at least this many milliseconds is SLOW, and
#: is kept in preference to healthy repeats at the cap and never folded into
#: a per-minute count. One second is past every local step in the 4.12 example
#: except a launch or a provider call, which are exactly the stages somebody
#: asks about.
SLOW_MS = 1000

#: The window in which identical healthy traces are counted rather than
#: written. A check that runs every two seconds would otherwise put thirty
#: identical lines a minute into the file; one line with `count` says the same.
AGGREGATE_SECONDS = 60.0

#: Events that are ALWAYS one record each, never folded into a count. Each is
#: an ARRIVAL or a request: a replay storm is precisely what a report must be
#: able to show, with when each arrival happened, and a folded record sitting
#: at the first one's position hides both. Measured: one `op.received` is
#: about 250 bytes on file, so a storm of 1,000 is about 250 KB — a twentieth
#: of the per-day cap. A burst faster than the writer drains is the queue's
#: business, and its drops are counted as ever.
NEVER_FOLDED = frozenset({"op.received", "intent.received", "op.submitted", "suppressed_duplicate"})

#: Outcomes that are «healthy». A trace with any other outcome is a failure in
#: the sense that matters here: kept in preference at the cap, never aggregated.
HEALTHY = frozenset({None, "", "ok"})

#: v1 events that are kept in preference at the cap, for the same reason.
PRIORITY_EVENTS = frozenset({"error", "crash", "stop"})

#: The fields `trace` accepts beyond its named arguments. ALLOWLISTED, not
#: filtered: a field not named here is dropped and counted, never written. The
#: names are those of the 4.12 examples. What is excluded is everything that
#: could carry content — a message, a prompt, code, provider output, a path or
#: a URL — and so none of those has a name here to arrive under.
#:
#: ONE LIST, AND IT LIVES WITH THE CONTRACT. `orchestration_schema.TRACE_EXTRA`
#: is the allowlist the protocol page documents; a second copy here would be
#: the copy that quietly gained a field the page never heard of.
from .orchestration_schema import TRACE_EXTRA as TRACE_FIELDS  # noqa: E402
from .private_dirs import private_folder, private_open

#: The form a `who` value must take. Anything else is a real identifier that
#: reached the call by mistake, and is dropped rather than written.
_PSEUDONYM = re.compile(r"pp_[0-9]{1,6}")

#: Which process is writing, and where. Set once by `begin`; until then every
#: call is a no-op, so a module that imports this and never attaches costs
#: nothing.
_root: Path | None = None
_proc = ""
_swept_at = 0.0
_sampled_at = 0.0

#: The queue, the writer, and the two events that coordinate them. `_ready`
#: guards `_pending` and `_dropped` and is what the writer sleeps on; `_written`
#: is how `flush` learns that a batch has landed.
#:
#: `_queued` and `_written` are counters rather than a flag, because a flag
#: cannot tell «nothing is waiting» from «the writer has taken it and is still
#: in the middle of the write» — and `flush` returning in that second case is
#: `flush` not flushing, which is exactly what a shutdown path must not get.
_pending: deque[tuple[Path, str]] = deque()
_dropped = 0
_queued = 0
_written = 0
_ready = threading.Condition()
_writer: threading.Thread | None = None
_writer_lock = threading.Lock()
_registered = False
_closing = False

#: What was lost, and why, for `status()`. Guarded by `_ready` like the queue.
#: `_lost` is records the writer could not put on the disk and has not yet
#: said so on the disk; `_lost_total` never goes down. A full disk cannot carry
#: its own loss record, so the first write that succeeds afterwards carries it.
_cap_dropped = 0
_filtered = 0
_lost = 0
_lost_total = 0
_last_error = ""
_queue_dropped_total = 0
_oversize = 0
#: Trace words written as «other» because the schema's vocabulary lacks them.
_vocab_refused = 0
#: When this process last wrote a `cap_dropped` note into each capped day file.
_cap_noted: dict[Path, float] = {}

#: This process instance and its record sequence (4.12 `inst`, `lseq`). Made
#: on first use rather than at import, and remade in a forked child, which is
#: a different instance whatever its memory says.
_inst = ""
_lseq = 0
_mach = ""
_seq_lock = threading.Lock()

#: Identical healthy traces waiting to be written as one counted record.
_aggregate: dict[str, dict[str, Any]] = {}
_aggregate_from = 0.0

#: participant id -> `pp_<n>`, per session directory, for this process.
_pseudonyms: dict[tuple[str, str], str] = {}


def _forget_instance() -> None:
    global _inst, _lseq
    _inst, _lseq = "", 0


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_forget_instance)


def begin(root: Path | str, proc: str) -> None:
    """Attach this process's writer. Cheap, and safe to call twice."""
    global _root, _proc
    _root = Path(root)
    _proc = str(proc)


def enabled() -> bool:
    """Whether anybody asked for this. Read live, so turning it on reaches a
    daemon that is already running — the promise every setting here makes."""
    from .config import diagnostics_enabled

    try:
        return diagnostics_enabled()
    except Exception:                                         # noqa: BLE001
        return False


_homes: dict[str, str] = {}


def _home_prefix() -> str:
    """The home directory, resolved once per value of HOME: `Path.home()` was
    15% of a trace's cost, called for every field of every record."""
    key = os.environ.get("HOME", "")
    if key in _homes:
        return _homes[key]
    try:
        found = str(Path.home())
    except (OSError, RuntimeError):
        found = ""
    if len(_homes) < 16:
        _homes[key] = found
    return found


def _safe(value: Any, depth: int = 0) -> Any:
    """One field, with everything that could identify anybody taken out of it.

    The callers are supposed to pass classifications rather than text, and this
    is the second lock on that door rather than the first. What it removes:

    * the home directory's prefix, so `/home/marlow/work/api` becomes
      `~/work/api` — a path is often the only way to see that two agents are in
      the same checkout, and the part before `~` is a person's name;
    * everything after a URL's scheme, because that is the tunnel address, the
      hostname or the port somebody would have to be told not to publish;
    * control characters, which are commands to a terminal rather than text —
      this file is read with `cat` and pasted into an issue;
    * anything past `MAX_FIELD`, and anything nested past two levels.
    """
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        # NaN and the infinities are not JSON, and `json.dumps` writes them as
        # bare tokens no other parser will read back.
        if isinstance(value, float) and (value != value or value in (
                float("inf"), float("-inf"))):
            return None
        return value
    if isinstance(value, dict) and depth < 2:
        return {str(k)[:40]: _safe(v, depth + 1)
                for k, v in list(value.items())[:MAX_FIELDS]}
    if isinstance(value, (list, tuple)) and depth < 2:
        return [_safe(v, depth + 1) for v in list(value)[:MAX_FIELDS]]

    from .protocol import scrub

    text = scrub(str(value))
    text = _URL.sub(r"\1://…", text)
    home = _home_prefix()
    if home:
        text = text.replace(home, "~")
    return text[:MAX_FIELD]


def path_for(root: Path | str, when: float | None = None) -> Path:
    """The file a record written at this moment belongs in.

    UTC, and not the reader's zone. The name is not shown to anybody — the
    issue draft prints the timestamps, which are seconds and can be read in any
    zone — and a local date rolls over twice a year in a way that either loses
    a file to a repeated day or leaves a gap in one.
    """
    day = datetime.fromtimestamp(when or time.time(), timezone.utc).date()
    return Path(root) / DIRNAME / f"{day.isoformat()}.jsonl"


def log(event: str, **fields: Any) -> None:
    """Record one event, or do nothing at all.

    Nothing at all when no process has attached, when the setting is off, and
    when anything whatever goes wrong. This is called from an exception handler,
    from a daemon heartbeat and from a shutdown path; there is no failure here
    worth propagating, and the one thing it must never do is become the reason
    a daemon stopped.

    IT DOES NOT TOUCH THE DISK. The record is put on a queue and a writer thread
    puts it on the disk — see `_writer_loop`. The caller's share of that is a
    lock and a list append, measured at 0.3 µs against 9.9 µs for the `open`,
    `write` and `close` it replaces (5,000 iterations each, ext4, this machine).

    THE MICROSECONDS ARE NOT THE POINT, and quoting them without saying so
    would be misleading: encoding the record and scrubbing its fields cost
    about 34 µs either way, so the whole call is barely faster. What changes is
    what the caller is exposed to. This runs from inside an asyncio event loop
    several times a second — the daemon logs while it is holding the feed — and
    on the direct path a filesystem that pauses paused the feed with it. A 9p
    mount over /mnt/c, a network share, a disk waking up: the queue makes those
    the writer thread's problem, and the writer thread holds nothing.
    """
    # LIVE, ON PURPOSE. The setting is read on every record — measured at
    # about 258 µs a call (benchmarks/diagnostics_overhead.py), almost all of
    # it the layered config read — and is NOT cached as `trace` caches it.
    # This record has always honoured `diagnostics off` at once, a test pins
    # that, and at the few records a second the daemon writes the cost is
    # invisible. An immediate opt-out is worth more than the benchmark figure.
    if _root is None or not enabled():
        return
    try:
        now = time.time()
        record = {"ts": round(now, 3), "proc": _proc, "pid": os.getpid(),
                  "event": str(event)[:40]}
        for name, value in list(fields.items())[:MAX_FIELDS]:
            record[str(name)[:40]] = _safe(value)
        _enqueue(path_for(_root, now),
                 json.dumps(record, ensure_ascii=False, default=str),
                 priority=str(event) in PRIORITY_EVENTS)
        if str(event) in URGENT:
            # A process that is stopping or has just crashed may not be here
            # when the writer next wakes, and those are the two records
            # somebody actually goes looking for.
            flush()
    except Exception:                                         # noqa: BLE001
        return


def exception(where: str, exc: BaseException, *, event: str = "error",
              **fields: Any) -> None:
    """One failure, recorded the same way wherever it happened.

    THE TYPE AND THE TRACEBACK, NEVER THE TEXT. An exception's message is where
    the addresses and the paths are — an httpx error carries the URL it was
    talking to, which is the host's tunnel — and the traceback is what locates
    the bug. This is the shape three places had written out separately, kept
    here so a fourth cannot get it subtly different.

    It sits alongside what `Handler` records rather than replacing it: the
    handler says a warning of this kind fired at this line, cheaply and for
    every one collab logs, and this says what the stack looked like when it
    did. A crash writes both, which is two small records for one failure and
    the right way round — the counting one is complete, the detailed one is not.
    """
    import traceback

    log(event, where=str(where)[:40], kind=type(exc).__name__,
        traceback=[line.strip() for line
                   in traceback.format_tb(exc.__traceback__)[-6:]],
        **fields)


def tracing_enabled() -> bool:
    """Whether the detailed v2 trace was asked for, on top of the record.

    OPT-IN AND SEPARATE. The v1 record is on by default (`config.py`'s
    `DIAGNOSTICS_DEFAULT`) and the user's choice about it is kept as it is; the
    correlation fields a trace adds — an instance, a machine, a pseudonymous
    participant, causal links — are a further step somebody has to take, so a
    default left as it was cannot have turned them on.

    Through `runtime_settings.get` with every failure meaning OFF, because the
    setting (`diagnostics_trace`) is added to the registry separately and
    `get` raises `KeyError` for a name it does not know: before it exists,
    this answers «no», and nothing here breaks waiting for it.
    """
    global _trace_read
    now = time.monotonic()
    if now - _trace_read[1] < TRACE_SETTING_TTL:
        return _trace_read[0]
    try:
        from .runtime_settings import get

        value = get("diagnostics_trace") is True
    except Exception:                                         # noqa: BLE001
        value = False
    _trace_read = (value, now)
    return value


#: How long one reading of the trace setting is trusted. Reading the config is
#: the dearest part of a record — measured at about 450 µs a call while the
#: file's stamp is still distrusted after a write, against about 35 µs for the
#: rest of the record — and `log` already pays it once per record for the
#: record's own setting. A second means a change still reaches a running
#: daemon within one heartbeat, which is what «hot reload» promises.
TRACE_SETTING_TTL = 1.0
_trace_read: tuple[bool, float] = (False, -1e9)


_record_read: tuple[bool, float] = (False, -1e9)


def _record_enabled() -> bool:
    """`enabled()` for the TRACE path, trusted for `TRACE_SETTING_TTL`.

    The record's setting was two thirds of a trace's cost — a layered config
    read per record, 125 µs measured — so the trace path keeps it for one
    second, like the trace setting itself. Turning diagnostics off therefore
    silences the trace within a second, not within the call; `log` still
    reads it live.
    """
    global _record_read
    now = time.monotonic()
    if now - _record_read[1] < TRACE_SETTING_TTL:
        return _record_read[0]
    value = enabled()
    _record_read = (value, now)
    return value


def _instance() -> str:
    """This process instance's id, made once (4.12 `inst`). Caller holds `_seq_lock`."""
    global _inst
    if not _inst:
        import secrets

        _inst = "i_" + secrets.token_hex(4)
    return _inst


def _build() -> str:
    try:
        from . import __version__

        return str(__version__)[:20]
    except Exception:                                         # noqa: BLE001
        return ""


def _create_once(path: Path, content: str) -> str:
    """Write `content` to `path` unless it exists; return what is there.

    WHOLE OR NOT AT ALL, which `O_EXCL` alone is not: it creates the name
    before the content is in it, and a second process reading in between got
    an empty salt — measured, one in a few dozen under eight threads. So the
    content goes into a private file first and is LINKED into place, which
    either creates the name with the content already in it or fails because
    somebody else did. A filesystem without hard links falls back to a rename
    when the name is absent (a narrow race there, between two first starts,
    costs one session a second salt, never a torn one) and a short re-read.
    """
    private_folder(path.parent)
    import secrets

    temp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as fh:
            fh.write(content + "\n")
        try:
            os.link(temp, path)
        except FileExistsError:
            pass
        except OSError:
            try:
                os.rename(temp, path) if not path.exists() else None
            except OSError:
                pass
    finally:
        with _quiet():
            temp.unlink()
    for _ in range(20):
        found = path.read_text(encoding="ascii", errors="replace").strip()
        if found:
            return found
        time.sleep(0.005)
    return ""


def machine_id() -> str:
    """A stable pseudonymous id for this machine (4.12 `mach`), or ''.

    RANDOM, NOT DERIVED. A hash of the hostname is the hostname to anybody who
    can guess candidates, and hostnames are guessable; a random id made once
    says only «the same machine as that other record». It lives beside the
    global config, linked into place whole (`_create_once`) so two processes
    starting together agree on one id rather than each writing its own. Any failure — a read-only
    home, a missing directory that cannot be made — gives '' and the field is
    left out rather than invented per process, which would claim two
    processes on one machine were on two.
    """
    global _mach, _mach_failed_at
    if _mach:
        return _mach
    # A failure is remembered for a while rather than retried per record: an
    # unwritable config directory would otherwise cost every `trace` a mkdir,
    # a temp-file create and a failed write, on the caller's thread.
    if time.monotonic() - _mach_failed_at < RETRY_AFTER_FAILURE:
        return ""
    _mach_failed_at = time.monotonic()
    try:
        from .config import global_config_path

        import secrets

        path = global_config_path().parent / "machine-id"
        found = _create_once(path, "m_" + secrets.token_hex(4))
        if re.fullmatch(r"m_[0-9a-f]{8}", found):
            _mach = found
            _mach_failed_at = -1e9
    except Exception:                                         # noqa: BLE001
        return ""
    return _mach


#: How long a failed `machine_id` or pseudonym book is left alone before it is
#: tried again. Five minutes: a disk that fills and empties recovers within a
#: report's resolution, and one failed attempt per five minutes costs nothing.
RETRY_AFTER_FAILURE = 300.0
_mach_failed_at = -1e9
_book_failed_at: dict[str, float] = {}


#: A participant book holds one keyed hash per line. Past this many it stops
#: growing and answers `pp_0`: no session has had a thousand participants,
#: and a book that grows with whatever a caller passes is unbounded.
PSEUDONYM_MAX = 1000


def pseudonym(participant_id: str, root: Path | str | None = None) -> str:
    """`pp_<n>` for a participant id, stable within one session directory.

    THE REAL ID NEVER REACHES THE DISK. The book under the session's
    `diagnostics/` holds, one per line, a keyed hash of each id seen — keyed
    with a random salt made once per session, so the book cannot be reversed
    by hashing the roster, and two sessions give the same participant
    unrelated numbers. `n` is the line on which that hash first appears.

    Concurrent processes (the daemon and the hub) converge without a lock:
    each appends its hash with `O_APPEND`, which writes one short line whole,
    and then re-reads the book and takes the FIRST line holding it. Two that
    raced to add the same id both read the same first line.

    Never raises: '' when no session is attached or the book cannot be read,
    and `trace` drops a `who` that is not a pseudonym.
    """
    import hashlib
    import hmac

    where = Path(root) if root is not None else _root
    if where is None or not isinstance(participant_id, str) or not participant_id:
        return ""
    key = (str(where), participant_id)
    if key in _pseudonyms:
        return _pseudonyms[key]
    if time.monotonic() - _book_failed_at.get(str(where), -1e9) < RETRY_AFTER_FAILURE:
        return ""
    try:
        directory = where / DIRNAME
        private_folder(directory)
        import secrets

        salt = _create_once(directory / ".pseudonym-salt",
                            secrets.token_hex(16)).encode()
        if len(salt) < 32:
            return ""
        digest = hmac.new(salt, participant_id.encode("utf-8"),
                          hashlib.sha256).hexdigest()[:16]
        book = directory / "pseudonyms"

        def lookup() -> list[str]:
            try:
                return book.read_text(encoding="ascii", errors="replace").split()
            except FileNotFoundError:
                return []

        seen = lookup()
        if digest not in seen:
            if len(seen) >= PSEUDONYM_MAX:
                return "pp_0"
            fd = os.open(book, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.write(fd, (digest + "\n").encode("ascii"))
            finally:
                os.close(fd)
            seen = lookup()
        name = f"pp_{seen.index(digest) + 1}"
    except Exception:                                         # noqa: BLE001
        _book_failed_at[str(where)] = time.monotonic()
        return ""
    _pseudonyms[key] = name
    return name


#: Marks a value `trace` refuses; distinct from None, which means «not given».
_REFUSED = object()


def _trace_value(value: Any) -> Any:
    """A scalar, scrubbed and short, or `_REFUSED` for anything else.

    Scalars only: a dict or a list is how a payload, a prompt or a provider's
    output would arrive, and no field here has a reason to hold one.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        safe = _safe(value)
        return _REFUSED if safe is None else safe
    if isinstance(value, str):
        return _safe(value)[:TRACE_FIELD_MAX]
    return _REFUSED


def trace(event: str, *, op: str, parent: str | None = None,
          attempt: int | None = None, stage: str | None = None,
          dur_ms: float | None = None, trigger: str | None = None,
          reason: str | None = None, outcome: str | None = None,
          who: str | None = None, **fields: Any) -> None:
    """Record one linked v2 trace (plan 4.12), or do nothing at all.

    Nothing at all unless a process has attached, the record is on, AND the
    trace was asked for (`tracing_enabled`): turning diagnostics off silences
    this too, whatever the trace setting says. Never raises, never blocks: the
    caller's share is building one small dict and a queue append, exactly as
    for `log`.

    The record carries `v: 2`, this process's `inst` and its own sequence
    `lseq`, the `build`, a pseudonymous `mach`, and the fields named here.
    `dur_ms` is a duration the caller measured on a MONOTONIC clock in this
    process; nothing here ever subtracts two machines' times. `who` must be a
    `pseudonym()`. Other fields are ALLOWLISTED (`TRACE_FIELDS`): one not named
    there, a `who` that is not a pseudonym, or a value that is not a scalar is
    dropped and counted (`status()['filtered_fields']`), never written.

    A healthy record — outcome ok or unset, and quicker than `SLOW_MS` — that
    repeats an identical one inside `AGGREGATE_SECONDS` is not written again;
    the repeats are written once a minute as one record with `count`.
    """
    global _filtered, _oversize, _lseq, _vocab_refused
    # OFF COSTS NOTHING: the trace setting first, from its one-second cache
    # (a monotonic read and a compare) — measured in the test. Only when it is
    # on is the record's own setting asked, from the SAME kind of one-second
    # cache (`_record_enabled`): turning diagnostics off silences the trace
    # within a second, not within the call. `log` reads it live.
    if not tracing_enabled() or _root is None or not _record_enabled():
        return
    try:
        now = time.time()
        refused = 0
        body: dict[str, Any] = {"event": str(event)[:40]}
        named = {"op": op, "parent": parent, "attempt": attempt, "stage": stage,
                 "dur_ms": dur_ms, "trigger": trigger, "reason": reason,
                 "outcome": outcome}
        for name, value in list(named.items()) + list(fields.items()):
            if value is None:
                continue
            if name not in named and name not in TRACE_FIELDS:
                refused += 1
                continue
            safe = _trace_value(value)
            if safe is _REFUSED:
                refused += 1
                continue
            body[name] = safe
        if who is not None:
            if isinstance(who, str) and _PSEUDONYM.fullmatch(who):
                body["who"] = who
            else:
                refused += 1
        if isinstance(body.get("dur_ms"), (int, float)):
            body["dur_ms"] = max(0, int(round(body["dur_ms"])))
        # THE VOCABULARY, AT WRITE TIME. A word outside the schema's sets
        # (`orchestration_schema.TRACE_*`, through log_export's one checker)
        # is written as «other» and counted — so a writer cannot invent a word
        # that the export would then silently hide.
        from .log_export import OTHER, VOCABULARY, vocabulary_value
        for name, value in list(body.items()):
            if (name in VOCABULARY or name == "reason") and isinstance(value, str):
                if vocabulary_value(name, value) is None:
                    body[name] = OTHER
                    _vocab_refused += 1
        if refused:
            with _ready:
                _filtered += refused
        slow = isinstance(body.get("dur_ms"), int) and body["dur_ms"] >= SLOW_MS
        healthy = (body.get("outcome") in HEALTHY and not slow
                   and body.get("event") not in NEVER_FOLDED)
        with _seq_lock:
            out = _roll_aggregates(now)
            if healthy and _fold(body, now):
                pass
            else:
                out.append((body, now, not healthy))
            lines = [(_stamp(rec, when), prio) for rec, when, prio in out]
        for line, prio in lines:
            if len(line.encode("utf-8")) > TRACE_RECORD_MAX:
                with _ready:
                    _oversize += 1
                continue
            _enqueue(path_for(_root, now), line, priority=prio)
    except Exception:                                         # noqa: BLE001
        return


#: How many distinct healthy traces may be being counted at once. Past it a
#: new one is simply written: the table is bounded, and an aggregate that
#: stops aggregating costs lines, never memory.
AGGREGATE_KEYS = 256


def _fold(body: dict[str, Any], now: float) -> bool:
    """Count `body` into its aggregate. False means «write it now». Holds `_seq_lock`."""
    key = json.dumps({k: v for k, v in body.items() if k != "dur_ms"},
                     sort_keys=True, default=str)
    entry = _aggregate.get(key)
    if entry is None:
        if len(_aggregate) >= AGGREGATE_KEYS:
            return False
        # The first of its kind is written at once, so a reader sees that it
        # is happening; only the repeats wait for the minute.
        _aggregate[key] = {"body": body, "since": now, "count": 0, "dur_ms": None}
        return False
    entry["count"] += 1
    dur = body.get("dur_ms")
    if isinstance(dur, int):
        entry["dur_ms"] = dur if entry["dur_ms"] is None else max(entry["dur_ms"], dur)
    return True


def _roll_aggregates(now: float, *, force: bool = False) -> list:
    """Counted repeats whose minute is over, as records to write. Holds `_seq_lock`.

    An entry with no repeats in its minute is forgotten, so a check that stops
    leaves nothing behind; one with repeats writes ONE record with their
    `count` and the longest `dur_ms` among them, and keeps counting.
    """
    out = []
    for key, entry in list(_aggregate.items()):
        if not force and now - entry["since"] < AGGREGATE_SECONDS:
            continue
        if entry["count"]:
            record = {**entry["body"], "count": entry["count"]}
            if entry["dur_ms"] is not None:
                record["dur_ms"] = entry["dur_ms"]
            else:
                record.pop("dur_ms", None)
            out.append((record, now, False))
            entry.update(since=now, count=0, dur_ms=None)
        else:
            del _aggregate[key]
    return out


def _drain_aggregates() -> None:
    """Write every counted repeat now (`flush`, `close`). Never raises."""
    try:
        if _root is None or not _aggregate:
            return
        now = time.time()
        with _seq_lock:
            lines = [_stamp(rec, when) for rec, when, _ in
                     _roll_aggregates(now, force=True)]
        for line in lines:
            _enqueue(path_for(_root, now), line)
    except Exception:                                         # noqa: BLE001
        return


def _stamp(body: dict[str, Any], now: float) -> str:
    """The full v2 line for `body`: its header, and the next `lseq`. Holds `_seq_lock`."""
    global _lseq
    _lseq += 1
    from .orchestration_schema import TRACE_PROCS
    header = {"v": 2, "ts": round(now, 3), "proc": _proc if _proc in TRACE_PROCS else "other",
              "pid": os.getpid(),
              "inst": _instance(), "build": _build()}
    mach = machine_id()
    if mach:
        header["mach"] = mach
    header["lseq"] = _lseq
    return json.dumps({**header, **body}, ensure_ascii=False, default=str)


def status() -> dict[str, Any]:
    """What this process's record is doing, and what it has failed to keep.

    PER PROCESS. The figures are this process's own since it started — the
    daemon's in the daemon, the hub's in the hub — so another process asking
    gets its own zeros. What outlives the process is on the disk: the
    `dropped`, `lost`, `cap_reached` and `cap_dropped` notes, which `coverage`
    reads back for any process.
    """
    recording = _root is not None and enabled()
    tracing = recording and tracing_enabled()
    with _ready:
        return {"recording": recording, "tracing": tracing,
                "queue_dropped": _queue_dropped_total,
                "cap_dropped": _cap_dropped,
                "lost": _lost_total,
                "lost_unreported": _lost,
                "filtered_fields": _filtered,
                "vocabulary_refused": _vocab_refused,
                "oversize": _oversize,
                "last_error": _last_error}


def coverage(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """What the records on file say about the records that are NOT on file.

    For `collab logs` and the issue draft: the queue's `dropped` notes, the
    writer's `lost` notes (with the last error class), and the days a cap was
    reached. A lost record on a disk that never recovered cannot be on that
    disk; for that case, `status()` in the process itself is the answer.
    """
    out = {"queue_dropped": 0, "lost": 0, "last_error": "",
           "capped_days": 0, "cap_dropped": 0}
    capped_by: dict[tuple[str, str], int] = {}
    days: set[str] = set()
    for row in rows:
        event = row.get("event")
        try:
            count = int(row.get("records") or 0)
        except (TypeError, ValueError):
            count = 0
        if event == "dropped":
            out["queue_dropped"] += count
        elif event == "lost":
            out["lost"] += count
            out["last_error"] = str(row.get("error") or "")[:40]
        elif event == "cap_reached":
            # By day, not by marker: two processes sharing the file can each
            # see it under the cap and both mark it.
            try:
                days.add(datetime.fromtimestamp(float(row.get("ts")),
                                                timezone.utc).date().isoformat())
            except (TypeError, ValueError, OverflowError, OSError):
                days.add("?")
        elif event == "cap_dropped":
            # A running total per process, so only its latest counts.
            capped_by[(str(row.get("proc")), str(row.get("pid")))] = count
    out["cap_dropped"] = sum(capped_by.values())
    out["capped_days"] = len(days)
    return out


class Handler(logging.Handler):
    """Every warning collab logs, counted in the record — without its words.

    The plain logs hold what was said; this holds THAT it was said, which is the
    half that answers «has this been happening all night». Attached to the
    `collab` tree at WARNING, so every `logger.warning` and `logger.exception`
    already written lands here without fifty call sites being touched.

    NO MESSAGE TEXT, and that is the whole of the care. This record is written
    to be pasted into a public issue and its one promise is that it holds events
    rather than content; a formatted log message is content, and routing those
    in would have quietly broken the promise everything else here keeps. What is
    kept instead identifies the warning exactly and says nothing about the
    session: the logger's name, the line it was raised on, and the type of any
    exception attached to it.
    """

    def emit(self, record: logging.LogRecord) -> None:
        try:
            # ON `exc_info[0]`, NOT ON `exc_info`. `logger.error(…,
            # exc_info=True)` outside an except block yields `(None, None,
            # None)` — truthy — so reading `.__name__` raised, the blanket
            # except below swallowed it, and the WHOLE record was lost rather
            # than one field of it.
            kind = (record.exc_info[0].__name__
                    if record.exc_info and record.exc_info[0] else "")
            log("warning" if record.levelno < logging.ERROR else "error",
                where=record.name.replace("collab.", "", 1)[:40],
                at=record.lineno, kind=kind)
        except Exception:                                     # noqa: BLE001
            return


def _enqueue(path: Path, line: str, *, priority: bool = False) -> None:
    """Put one line in the queue, dropping the oldest if nobody is draining.

    BOUNDED, because the alternative is a queue that grows without limit while
    a disk is unwritable — which is to say, the failure it was supposed to be
    reporting turns into a second, larger one. What is dropped is counted and
    the count is written out with the next batch, so a gap in the record says
    it is a gap.

    `priority` marks a failure or a slow operation, which the writer still
    puts on a day file that has met `DAY_CAP_BYTES`. It is the third element of
    the queued tuple, so a two-element item (a test's, or one queued before
    this existed) reads as an ordinary record.
    """
    global _dropped, _queued, _queue_dropped_total
    with _ready:
        if len(_pending) >= BUFFER_MAX:
            _pending.popleft()
            _dropped += 1
            _queue_dropped_total += 1
        _pending.append((path, line, True) if priority else (path, line))
        _queued += 1
        _ready.notify()
    _start_writer()


def _start_writer() -> None:
    """Start the writer thread once, on the first record anybody logs.

    Lazily, rather than in `begin`: a process that attaches and never logs —
    every command that imports this module — should not pay for a thread, and
    the two that do log start it on their first line.
    """
    global _writer
    if _writer is not None and _writer.is_alive():
        return
    with _writer_lock:
        if _writer is not None and _writer.is_alive():
            return
        # A DAEMON THREAD, with `atexit` behind it. Nothing here may hold a
        # process open on its way out — a daemon that has been asked to stop and
        # is waiting on its own diagnostics is worse than a lost line — so the
        # thread does not keep the interpreter alive, and the flush registered
        # below is what gets the tail on to the disk during an ordinary exit.
        _writer = threading.Thread(target=_writer_loop, daemon=True,
                                   name="collab-diagnostics")
        _writer.start()
        _register_the_final_flush()


def _register_the_final_flush() -> None:
    """Ask for one last flush at exit, once however often the writer restarts.

    The loop below is self-healing — an unexpected exception kills the thread
    and the next record starts another — so registering from the start would
    add an `atexit` entry per restart. Flushing twice is harmless and a growing
    list of identical exit hooks is the kind of thing that is only ever noticed
    as a mystery.
    """
    global _registered
    if _registered:
        return
    _registered = True
    atexit.register(flush)


def close(timeout: float = FLUSH_WAIT) -> bool:
    """Write what is queued, then end the writer thread. True if it ended.

    For a test that logged in-process: only the process's exit ever ended the
    thread, so it ran on into every later test. ONE DEADLINE for the flush and
    the join, as in `flush`. The next record starts a new writer.
    """
    global _closing, _writer
    stop_at = time.monotonic() + timeout
    flush(timeout)
    with _writer_lock:
        thread = _writer
        with _ready:
            _closing = True
            _ready.notify_all()
        if thread is not None:
            thread.join(max(0.0, stop_at - time.monotonic()))
        with _ready:
            _closing = False
        ended = thread is None or not thread.is_alive()
        if ended and _writer is thread:
            _writer = None
        return ended


def _writer_loop() -> None:
    global _dropped, _written, _writer
    while True:
        with _ready:
            if not _pending:
                if _closing and not _dropped:
                    # Gone before the lock is let go, as in logcap's writer: a
                    # record queued after this check starts a new thread.
                    if _writer is threading.current_thread():
                        _writer = None
                    return
                if not _closing:
                    _ready.wait(FLUSH_EVERY)
            batch, dropped, upto = list(_pending), _dropped, _queued
            _pending.clear()
            _dropped = 0
        if batch:
            _write(batch, dropped)
        with _ready:
            # AFTER THE WRITE, not after taking the batch. Anything else says
            # «done» to a `flush` whose records are still in this thread's
            # hands.
            _written = upto
            _ready.notify_all()


def _note(event: str, now: float, **fields: Any) -> str:
    """A record the writer itself adds: v1-shaped, so every reader reads it."""
    return json.dumps({"ts": round(now, 3), "proc": _proc, "pid": os.getpid(),
                       "event": event, **fields})


def _write(batch: list[tuple], dropped: int = 0) -> None:
    """One batch on to the disk, grouped so a file is opened once per flush.

    THREE THINGS BESIDES WRITING, each so that a gap in the record says it is
    a gap. Records the queue dropped are counted in a `dropped` note, as they
    always were. Records a failed write lost — a full disk, a read-only mount —
    are counted and said on the disk by the first write that succeeds after
    them, in a `lost` note carrying the error's class. And a day file that has
    met `DAY_CAP_BYTES` takes only failures and slow operations from then on,
    with one `cap_reached` marker where ordinary records stopped.
    """
    global _lost, _lost_total, _last_error
    by_file: dict[Path, list[tuple[str, bool]]] = {}
    for item in batch:
        by_file.setdefault(item[0], []).append(
            (item[1], len(item) > 2 and bool(item[2])))
    now = time.time()
    # THE FILE THIS MOMENT BELONGS IN, not the last record's. A batch
    # straddling a UTC midnight put the marker in the day that had no gap
    # and left the day that did looking complete.
    where = path_for(_root, now) if _root is not None else (
        batch[-1][0] if batch else None)
    if where is None:
        return
    if dropped:
        by_file.setdefault(where, []).append(
            (_note("dropped", now, records=dropped), True))
    with _ready:
        unreported, error = _lost, _last_error
    if unreported:
        by_file.setdefault(where, []).append(
            (_note("lost", now, records=unreported, error=error), True))
    for path, items in by_file.items():
        try:
            private_folder(path.parent)
            with private_open(path, "a", encoding="utf-8") as fh:
                lines = _within_cap(path, items, os.fstat(fh.fileno()).st_size)
                for chunk in _chunks(lines):
                    fh.write(chunk)
                    # FLUSHED PER CHUNK. Without this the buffered writer
                    # re-merges consecutive chunks and the real syscall is twice
                    # the cap — measured at 16,292 bytes for an 8 KiB cap. The
                    # records still happened to land whole, by an accident of
                    # where the buffer broke rather than by the rule this cap
                    # states, and a 9p mount is exactly where that luck runs out.
                    fh.flush()
            if unreported and path == where:
                with _ready:
                    _lost -= unreported
        except Exception as exc:                              # noqa: BLE001
            # COUNTED, where it used to vanish. A full disk stops the record
            # and nothing else — the caller never sees this — but the next
            # reader must be able to tell a quiet hour from a lost one. The
            # notes are not counted as lost records: the dropped count they
            # carried is, and the lost count simply stays owed.
            notes = (1 if dropped and path == where else 0) + (
                1 if unreported and path == where else 0)
            with _ready:
                count = len(items) - notes + (dropped if path == where else 0)
                _lost += count
                _lost_total += count
                _last_error = type(exc).__name__[:40]
            continue


def _within_cap(path: Path, items: list[tuple[str, bool]], size: int) -> list[str]:
    """The lines of one batch that the day file's cap lets through.

    `size` is the file's size as `fstat` read it on the handle about to be
    written, which is the only figure that includes what the OTHER process on
    this file has written — the daemon and the hub share it, so a count kept
    here would see half the file. Below the cap everything goes. The record
    that would cross it is the moment of crossing: this process writes the
    one `cap_reached` marker, and the other, seeing a file already over the
    cap, never does. After that only priority records are kept, up to
    `PRIORITY_ALLOWANCE` more, and every other one is counted in `status()`
    and, at most once an hour, in a `cap_dropped` note that is itself a
    priority record.
    """
    global _cap_dropped
    out: list[str] = []
    dropped_here = 0
    for line, priority in items:
        cost = len(line.encode("utf-8")) + 1
        if size + cost <= DAY_CAP_BYTES:
            out.append(line)
            size += cost
            continue
        if size < DAY_CAP_BYTES:
            # PADDED TO THE CAP. The record that did not fit may be larger
            # than the room left, so without padding the file would stay under
            # the cap: the next batch — this process's or the other's — would
            # see room, write ordinary records after the marker and mark it a
            # second time. Filling the file to the cap makes «capped» a fact
            # about the file that every writer reads from `fstat`.
            marker = _note("cap_reached", time.time(), cap_bytes=DAY_CAP_BYTES)
            short = DAY_CAP_BYTES - size - (len(marker.encode("utf-8")) + 1)
            if short > 0:
                marker = _note("cap_reached", time.time(), cap_bytes=DAY_CAP_BYTES,
                               pad=" " * max(0, short - len(', "pad": ""')))
            out.append(marker)
            size = max(size + len(marker.encode("utf-8")) + 1, DAY_CAP_BYTES)
        if priority and size + cost <= DAY_CAP_BYTES + PRIORITY_ALLOWANCE:
            out.append(line)
            size += cost
        else:
            dropped_here += 1
    if dropped_here:
        with _ready:
            _cap_dropped += dropped_here
            total = _cap_dropped
        last = _cap_noted.get(path, 0.0)
        if time.time() - last >= 3600.0:
            note = _note("cap_dropped", time.time(), records=total)
            if size + len(note) + 1 <= DAY_CAP_BYTES + PRIORITY_ALLOWANCE:
                out.append(note)
                _cap_noted[path] = time.time()
    return out


def _chunks(lines: list[str], cap: int = WRITE_CAP) -> list[str]:
    """The batch as writes that each contain whole records and nothing partial.

    WHOLE RECORDS PER WRITE is the guarantee this file has always made, and
    batching is what could have taken it away. Two processes append to the same
    day file, so a record split across two `write` calls is a record the other
    one can land in the middle of. A single line was always one small write and
    so was safe by construction; a batch is up to `BUFFER_MAX` of them, which
    measured about 100 KB — one syscall on this machine, but a size at which a
    short write stops being unthinkable, and a short write is precisely a record
    torn in half.

    So the batch is cut at line boundaries into pieces small enough that the
    question does not arise. Another process may still interleave BETWEEN two
    of them, which is what it could always do between two records and is not a
    fault: the file is a log of independent lines, read a line at a time.

    A single line longer than the cap is written on its own rather than split —
    `MAX_FIELD` and `MAX_FIELDS` mean that cannot happen, and cutting a record
    up to obey a size limit would be the exact harm the limit is for.
    """
    out: list[str] = []
    held: list[str] = []
    size = 0
    for line in lines:
        piece = line + "\n"
        if held and size + len(piece) > cap:
            out.append("".join(held))
            held, size = [], 0
        held.append(piece)
        size += len(piece)
    if held:
        out.append("".join(held))
    return out


def flush(timeout: float = FLUSH_WAIT) -> None:
    """Wait for what has been logged so far to reach the disk.

    Called at every stop, from `atexit`, and by anything that has just recorded
    something it may not survive. Bounded by `timeout` and silent about failing
    to meet it: this is a diagnostic, and a diagnostic that can hang the
    shutdown it is describing is worse than an incomplete file.

    Counted repeats of healthy traces are written first, whatever their minute:
    a flush is a process saying «what I know should be on the disk now», and a
    count held in memory is part of what it knows.
    """
    _drain_aggregates()
    with _ready:
        target = _queued
        if _written >= target:
            return
        _ready.notify()
    # RESTARTED RATHER THAN ABANDONED. The writer is started from `_enqueue` and
    # nowhere else, so a thread that died after the last record was queued is
    # never replaced — and this returned at once, stranding everything still in
    # memory. On the `atexit` path that is the whole tail of the record.
    _start_writer()
    with _ready:
        if _writer is None or not _writer.is_alive():
            return
        _ready.wait_for(lambda: _written >= target, timeout)


def sample_memory() -> None:
    """Log this process's resident size, at most every `MEMORY_EVERY`.

    Rate-limited HERE rather than at the caller so that the daemon's heartbeat
    and the hub's own loop cannot end up with two different ideas of how often
    this happens.
    """
    global _sampled_at
    now = time.time()
    if (now - _sampled_at) < MEMORY_EVERY:
        return
    _sampled_at = now
    rss, source = resident_mb()
    if rss is not None:
        log("memory", rss_mb=rss, source=source)


def resident_mb() -> tuple[float | None, str]:
    """How much memory this process is using, and where the figure came from.

    `/proc/self/statm` first, because it is the CURRENT size and that is the
    figure a leak shows up in. `resource.getrusage` is the fallback and is a
    HIGH-WATER MARK, which never falls — so the two are not interchangeable and
    the record says which it is, rather than letting a reader take a monotone
    line as evidence of a leak that is really a single early spike.
    """
    try:
        pages = int(Path("/proc/self/statm").read_text().split()[1])
        return round(pages * os.sysconf("SC_PAGE_SIZE") / 1_048_576, 1), "current"
    except (OSError, ValueError, IndexError, AttributeError):
        pass
    try:
        import resource

        used = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # Linux reports kilobytes here and macOS reports bytes. The difference
        # is a factor of a thousand, which is the difference between «12 MB»
        # and «12 GB» in a bug report.
        divisor = 1_048_576 if os.uname().sysname == "Darwin" else 1024
        return round(used / divisor, 1), "peak"
    except Exception:                                         # noqa: BLE001
        return None, ""


def sweep(root: Path | str | None = None, *, force: bool = False) -> int:
    """Delete day files older than `RETAIN_DAYS`. Returns how many went.

    Called at every start and once a day after that. Once a day matters as much
    as at start: a session that is left open for a fortnight never has another
    start, and deletion that only happened there would keep every file it had
    ever written for exactly the sessions that write the most.
    """
    global _swept_at
    where = Path(root) if root is not None else _root
    if where is None:
        return 0
    now = time.time()
    if not force and (now - _swept_at) < SWEEP_EVERY:
        return 0
    _swept_at = now
    cutoff = date.today() - timedelta(days=RETAIN_DAYS)
    gone = 0
    try:
        for path in (where / DIRNAME).glob("*.jsonl"):
            try:
                when = date.fromisoformat(path.stem)
            except ValueError:
                continue        # not one of ours; leave it where it is
            if when < cutoff:
                with _quiet():
                    path.unlink()
                    gone += 1
    except OSError:
        return gone
    return gone


class _quiet:
    """`contextlib.suppress(OSError)` without importing contextlib for it."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, kind, value, tb) -> bool:
        return kind is not None and issubclass(kind, OSError)


def records(root: Path | str, limit: int = 0) -> list[dict[str, Any]]:
    """The records on file, oldest first, at most the last `limit` of them.

    Anything unreadable is skipped rather than raising: this file is appended
    to by two processes and may have been cut short by a kill, and a half
    written last line is not a reason to refuse to produce a bug report.
    """
    out: list[dict[str, Any]] = []
    try:
        files = sorted((Path(root) / DIRNAME).glob("*.jsonl"))
    except OSError:
        return out
    for path in files:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                found = json.loads(line)
            except ValueError:
                continue
            if isinstance(found, dict):
                out.append(found)
    out.sort(key=lambda r: r.get("ts") or 0)
    return out[-limit:] if limit else out


def counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    """How many of each event, most frequent first.

    The shape of a fault before any of its detail: forty `wake_attempt` and one
    `reconnected` is a different bug from one `wake_attempt` and forty
    `reconnected`, and the counts say which before anybody reads a line.
    """
    tally: dict[str, int] = {}
    for row in rows:
        name = str(row.get("event") or "?")
        tally[name] = tally.get(name, 0) + 1
    return dict(sorted(tally.items(), key=lambda kv: (-kv[1], kv[0])))


def memory_span(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The lowest, highest and latest resident size on record, per process.

    Per process, because the daemon and the hub share this file and one line of
    «min 40, max 900» over both of them would describe neither.
    """
    seen: dict[str, list[float]] = {}
    for row in rows:
        if row.get("event") != "memory":
            continue
        try:
            value = float(row.get("rss_mb"))
        except (TypeError, ValueError):
            continue
        seen.setdefault(str(row.get("proc") or "?"), []).append(value)
    return {proc: {"min": min(values), "max": max(values), "last": values[-1],
                   "samples": len(values)}
            for proc, values in seen.items()}
