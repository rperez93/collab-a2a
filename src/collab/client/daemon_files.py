"""What the daemon writes down, read without the daemon.

The daemon leaves four files in a session's directory — its pid, its
`status.json`, its snapshot and a directory of who is reading the feed — and
a good many things read them that are not the daemon: `collab status`, the
viewer, the join, and the status line. These lived in `daemon.py`, which
also holds the async Daemon and so imports httpx, httpx_sse, websockets and
asyncio at the top. Reading a pid file cost the whole networking stack.

The status line is where it was felt. CONTRIBUTING.md: «The status line must
never touch the network. … It reads one local file and exits 0.» It did read
one file — and paid 89 of its 115 ms cold start importing the network stack
it is forbidden to use, on every prompt Claude Code rendered. Measured with
`python -X importtime -c 'import collab.statusline.render'`.

So everything here imports the standard library, `exclusive`, `lockfile` and
`config`, and nothing that opens a socket. `daemon.py` imports these back
for its own use, so `from collab.client.daemon import is_running` still
answers — the names moved, the module they were read from did not stop
serving them.
"""

from __future__ import annotations

import atexit
import contextlib
import json
import logging
import os
import queue
import time
from logging import handlers
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import __version__, lockfile, logcap
from ..config import SessionProfile
from . import exclusive
from ..private_dirs import private_folder, private_open, private_text, private_text_whole


@dataclass
class DaemonPaths:
    root: Path

    @property
    def pid(self) -> Path:
        return self.root / "daemon.pid"

    @property
    def status(self) -> Path:
        return self.root / "status.json"

    @property
    def log(self) -> Path:
        return self.root / "daemon.log"

    @property
    def snapshot(self) -> Path:
        return self.root / "snapshot.json"

    @property
    def skills(self) -> Path:
        """Peers' skill lists, cached by the daemon for `collab dashboard` (R12)."""
        return self.root / "skills.json"


#: How large `daemon.log` or `hub.log` may be before it is rolled aside — at
#: open, here, and while the process runs, by `collab.logcap.Watcher`. It was
#: 2 MB enforced at open only, so a daemon that stayed up for a week wrote as
#: much as it liked. One generation of the 10 MB budget; see collab.logcap.
LOG_CAP = logcap.GENERATION_CAP

#: The loggers that are not what these files are for. httpx logs one INFO line
#: per request, and this daemon makes one about every three seconds for as long
#: as the session lives — the snapshot refresh, the usage report, the activity
#: report — so `daemon.log` filled with a running commentary on its own
#: successful polling and the warnings worth reading scrolled away inside it.
#: WARNING keeps the failures, which is the half a log is kept for.
NOISY = ("httpx", "httpcore")

#: Loggers held at WARNING whatever the process's own level, because at DEBUG
#: they write MESSAGE CONTENT. The A2A SDK's JSON-RPC dispatcher logs every
#: request body at DEBUG — an accepted message's text, and a refused one's
#: whole 8,001 characters (measured: one 8,178-character record). No collab
#: process runs at DEBUG today, so none of it reaches hub.log; pinned here so
#: that a future debug switch cannot put people's messages into a file that
#: `collab logs` prints and a person may paste anywhere.
CONTENT_LOGGERS = ("a2a",)

#: How many log records may wait for the writing thread. A thousand lines of a
#: few hundred bytes is well under a megabyte, and a daemon that has queued a
#: thousand lines without the disk taking one has a larger problem than its log.
LOG_QUEUE_MAX = 1000

#: The thread that does the writing, kept so it is started once and stopped on
#: the way out.
_listener: handlers.QueueListener | None = None


class _Bounded(queue.Queue):
    """A log queue that drops rather than blocking anybody, and says so.

    The two things a log queue must never do are grow without limit and make
    the caller wait, and the stdlib's `QueueHandler` on a bounded queue does the
    second: `put_nowait` raises `Full`, `handleError` runs, and on a default
    build that prints to stderr from inside whatever was logging. So the
    overflow is decided here.

    THE NEWEST RECORD IS DROPPED, AND COUNTED, and one line saying how many
    takes its place in the log once there is room — the same rule as
    `collab.logcap.LineWriter`. It used to drop the OLDEST, silently: in a
    burst the file then jumped from one moment to a later one with nothing
    marking the gap, and a log read as a sequence reads that as nothing having
    happened in between. The listener's sentinel is the exception: it is always
    admitted, making room by dropping the oldest, because a sentinel that never
    arrives leaves `stop` waiting on a join from `atexit`.

    `LOG_QUEUE_MAX` records of a few hundred bytes is well under a megabyte,
    which is the budget: this runs in a daemon that is expected to sit there
    for days.
    """

    def put_nowait(self, item: Any) -> None:
        """Make room and put. Never blocks, and never silently loses this item.

        MAKING ROOM AND INSERTING ARE ONE ACT, under the queue's own lock. Two
        earlier spellings both lost records to a producer that refilled in
        between: a single pop-and-retry dropped the NEW item rather than the
        oldest, and a retry loop dropped up to eight old ones and could still
        lose the new one at the end. Neither loss was counted.

        It matters beyond a record. `QueueListener.stop()` posts its sentinel
        through here, and a sentinel that never arrives leaves the listener
        blocked in `dequeue` while `stop` waits on a join — from `atexit`, so
        the process never exits at all. (`_Listener` bounds that join as well;
        this is the half that stops it happening.)

        The internals used here — `mutex`, `_qsize`, `_get`, `_put` and
        `not_empty` — are `queue.Queue`'s documented extension points, which is
        how the standard library intends a subclass to change this behaviour.
        """
        with self.mutex:
            if item is _SENTINEL:
                # The last thing in: the gap goes before it, and whatever is
                # evicted to make room for the two is counted INTO that gap —
                # an eviction here used to be a silent loss.
                need = 2 if self.dropped else 1
                while self.maxsize > 0 and self._qsize() > self.maxsize - need:
                    queue.Queue._get(self)
                    self.dropped += 1
                    self.dropped_total += 1
                    need = 2
                if self.dropped:
                    self._admit(_gap(self.dropped))
                    self.dropped = 0
                self._admit(item)
                return
            room = self.maxsize - self._qsize() if self.maxsize > 0 else 2
            if room <= 0 or (self.dropped and room < 2):
                self.dropped += 1
                self.dropped_total += 1
                return
            if self.dropped:
                self._admit(_gap(self.dropped))
                self.dropped = 0
            self._admit(item)

    #: Records dropped since the last gap line, and over the queue's life.
    dropped = 0
    dropped_total = 0

    def _admit(self, item: Any) -> None:
        self._put(item)
        self.unfinished_tasks += 1
        self.not_empty.notify()

    def _get(self) -> Any:
        """Take the next record — and, if that empties a queue that has been
        dropping, put the gap line in behind it.

        Without this the gap was said only by the NEXT record to arrive, so
        drops followed by silence — a burst, then a quiet daemon, or a burst
        and then an exit — were never said at all. The queue emptying is the
        moment room returns; the listener is the one taking from it, and it
        will take the gap on its next pass.
        """
        item = queue.Queue._get(self)
        if self.dropped and not self._qsize():
            self._put(_gap(self.dropped))
            self.unfinished_tasks += 1
            self.dropped = 0
        return item


#: `QueueListener`'s sentinel, which `_Bounded` must never drop.
_SENTINEL = handlers.QueueListener._sentinel


def _gap(count: int) -> logging.LogRecord:
    """The line that stands where `count` dropped records would have been."""
    return logging.makeLogRecord({
        "name": "collab.log", "levelno": logging.WARNING, "levelname": "WARNING",
        "msg": "%d log lines dropped here: the writer fell behind",
        "args": (count,)})


class _Listener(handlers.QueueListener):
    """A log listener whose stop cannot hang the process on the way out.

    The stdlib's `stop` posts a sentinel and then joins WITHOUT A TIMEOUT. That
    is safe on an unbounded queue and not on this one: `_Bounded` drops its
    oldest to make room, so a burst of logging after `stop` has posted can push
    the sentinel out before the listener reaches it — and then `join` waits for
    a thread that is waiting for a record that no longer exists, from `atexit`,
    so the process never exits at all.

    Bounding the join removes that outright. The listener's thread is a daemon
    thread (the stdlib sets it), so a listener that has not noticed its sentinel
    costs the tail of the log rather than the process.
    """

    #: Long enough for a drain of anything this queue can hold, short enough
    #: that nobody watches a shutdown wondering whether it has hung.
    JOIN_WAIT = 2.0

    def stop(self) -> None:                                 # type: ignore[override]
        if self._thread is None:
            return
        self.enqueue_sentinel()
        self._thread.join(self.JOIN_WAIT)
        if self._thread.is_alive():
            # STUCK IN A WRITE, and holding its handler's lock while it is.
            # `logging.shutdown` runs after this in `atexit` and acquires every
            # handler's lock to flush it — so an exit on a stalled disk hung
            # there, past the 5 s the stopper allows before SIGKILL. The
            # handlers are taken off shutdown's list instead: the stuck write
            # loses its tail, which a stalled disk has already lost.
            self._forget_handlers()
        self._thread = None

    def _forget_handlers(self) -> None:
        mine = {id(h) for h in self.handlers}
        # `logging._lock` on 3.13, `_acquireLock` before it: the module lock,
        # not a handler's, so taking it here cannot meet the stuck writer.
        lock = getattr(logging, "_lock", None)
        with contextlib.suppress(Exception), (lock or contextlib.nullcontext()):
            logging._handlerList[:] = [                      # type: ignore[attr-defined]
                ref for ref in logging._handlerList          # type: ignore[attr-defined]
                if id(ref()) not in mine]


def setup_logging(level: int = logging.INFO) -> None:
    """What a detached collab process sends to its own log file.

    One place rather than a `basicConfig` in each entry point, because the two
    had drifted into the same call twice and the quieting below belongs to
    both: the hub speaks httpx when it checks its own tunnel, and the daemon
    speaks it continuously.

    NOTHING HERE WRITES ON THE CALLER'S THREAD. Every record — the plain lines
    below and the structured record in `collab.diagnostics` — goes on a queue
    and a thread takes it from there. A `logger.warning` inside the daemon's
    event loop was an `open` and a `write` on whatever filesystem the
    repository lives on, and a filesystem that pauses paused the feed with it.
    That is a rule for this project rather than a local decision here; see
    CONTRIBUTING.
    """
    from .. import diagnostics

    logging.basicConfig(level=level,
                        format="%(asctime)s %(levelname)s %(message)s")
    # AND THE LEVEL AGAIN, EXPLICITLY. `basicConfig` does nothing at all when
    # the root logger already has a handler, so the level it was passed is
    # silently dropped whenever anything has configured logging first. Both
    # callers own their whole process — they are `__main__` — so saying it
    # outright is the honest version of what the line above was assumed to do.
    logging.getLogger().setLevel(level)
    for name in NOISY + CONTENT_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    # AND EVERY WARNING INTO THE STRUCTURED RECORD. The plain log holds what was
    # said; the record holds that it was said, which is the half that answers
    # «has this been going on all night». Attached once, and only to collab's
    # own tree: this is not a place to route somebody else's library through.
    collab_logger = logging.getLogger("collab")
    if not any(isinstance(h, diagnostics.Handler) for h in collab_logger.handlers):
        handler = diagnostics.Handler(level=logging.WARNING)
        collab_logger.addHandler(handler)
    _write_logs_on_a_thread()


def _write_logs_on_a_thread() -> None:
    """Put the root logger's handlers behind a queue, and drain it elsewhere.

    Called once. A second call finds the `QueueHandler` already there and
    leaves it alone, so a process that configures logging twice does not end up
    with two listeners writing the same line.

    The listener is stopped through `atexit` rather than left to the
    interpreter, because that is what gets the tail of the queue on to the disk:
    its thread IS a daemon thread — the stdlib sets that — so nothing else would
    wait for it, and `stop` drains what is waiting, bounded by `_Listener`'s own
    timeout. Bounded rather than complete: see `_Listener` for the shutdown that
    would otherwise never end.
    """
    global _listener
    root = logging.getLogger()
    if any(isinstance(h, handlers.QueueHandler) for h in root.handlers):
        return
    existing = list(root.handlers)
    if not existing:
        return
    pipe = _Bounded(LOG_QUEUE_MAX)
    for handler in existing:
        root.removeHandler(handler)
    root.addHandler(handlers.QueueHandler(pipe))
    _listener = _Listener(pipe, *existing, respect_handler_level=True)
    _listener.start()
    atexit.register(_listener.stop)


def end_logging() -> None:
    """Everything that was logged is on the disk, or its time is over: what `atexit` does, for a program that ends without it (`own_files.again`)."""
    if _listener is not None:
        _listener.stop()
    logcap.flush()


def capture_logging_into(path: Path) -> bool:
    """Write this process's `logging` into `path` through the write-time cap.

    `setup_logging` runs before a process knows its session, so its handlers
    write to stderr — which is the log file, handed over at spawn, and so
    capped only eventually, by the watcher. Once the path is known, each
    stream handler behind the queue is swapped for a `collab.logcap` capped
    handler with the same level and format: from then on a burst cannot carry
    the file past its budget, however fast it arrives. Stderr itself still
    points at the file, for the interpreter's own traceback on a crash.
    """
    from .. import logcap

    import sys
    import threading

    if _listener is None:
        return False
    swapped = []
    for handler in _listener.handlers:
        # ONLY the handler writing to a stderr that is not a terminal — the
        # log file a detached process was handed. A daemon or hub run by hand
        # in a terminal keeps logging to the terminal.
        if (type(handler) is logging.StreamHandler
                and getattr(handler, "stream", None) is sys.stderr
                and not _isatty(sys.stderr)):
            capped = logcap.capped_handler(path)
            capped.setLevel(handler.level)
            capped.setFormatter(handler.formatter)
            swapped.append(capped)
        else:
            swapped.append(handler)
    _listener.handlers = tuple(swapped)
    # THE RAW WRITERS, routed through `logging` too, so they reach the capped
    # handler instead of stderr: `warnings`, an exception that ends a thread,
    # and an exception nobody could raise (`__del__`, a finaliser). What is
    # left on raw stderr is the interpreter's own last traceback.
    logging.captureWarnings(True)
    log = logging.getLogger("collab.uncaught")

    def thread_hook(args) -> None:
        if args.exc_type is SystemExit:
            return
        log.error("uncaught in thread %s", getattr(args.thread, "name", "?"),
                  exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    def unraisable_hook(unraisable) -> None:
        log.error("unraisable in %r: %s", unraisable.object, unraisable.err_msg or "",
                  exc_info=(unraisable.exc_type, unraisable.exc_value,
                            unraisable.exc_traceback))

    threading.excepthook = thread_hook
    sys.unraisablehook = unraisable_hook
    return True


def _isatty(stream) -> bool:
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def open_log(path: Path, cap: int = LOG_CAP, *, trim: bool = True):
    """Open a detached process's log for appending, rolling it aside if it is large.

    ALWAYS `"a"`, which is `O_APPEND`, and the running cap depends on it: the
    file is trimmed in place while processes hold it (see collab.logcap), and
    only an appending descriptor writes at the new end after a truncate rather
    than at its old offset behind a hole of zeros.

    Rolled by copy and truncate, not by rename. A rename here used to be safe
    only because nothing else held the file; a hub restarted by the daemon and
    a hub started by `collab host` share `hub.log`, and renaming it under the
    one still running sent that process's writes into `hub.log.1`, invisibly.

    One generation is kept, holding the TAIL of what was rolled: the previous
    file is what somebody wants when a daemon has just been restarted by the
    thing they are investigating, and the end of it is the part that explains
    the restart.

    `trim=False` is for a caller that must not wait on a copy — the daemon
    restarting a hub from inside its event loop — and whose file a
    `collab.logcap.Watcher` thread already keeps under its cap.
    """
    private_folder(path.parent)
    if trim:
        logcap.trim(path, cap)  # never raises: a log that cannot be rolled is
    return private_open(path, "a")       # still appended to


def is_running(profile: SessionProfile) -> int | None:
    """Return the pid of a live daemon for this session, if there is one.

    The pid is for saying; the answer comes from the lock the daemon holds for
    as long as it runs. A pid file outlives its process — SIGKILL, an OOM kill
    and a reboot all leave it behind — and the kernel reuses the number, so
    `kill(pid, 0)` on its own has reported a stranger as this session's
    listener, and then handed that stranger to `stop_orphans` to be signalled.

    Where there is no lock to ask —an older collab wrote the file, or the
    filesystem cannot lock— the pid is weighed against the start time recorded
    beside it, which catches a reused number without needing the kernel.
    """
    paths = DaemonPaths(profile.dir)
    try:
        pid, began = exclusive.parse(paths.pid.read_text())
    except OSError:
        return None
    if pid is None:
        return None
    locked = exclusive.taken(profile.dir)
    if locked is not None:
        return pid if locked else None
    # AND THERE STILL: one reaped before its start time is read has none to compare, and passes as the same.
    return pid if (_alive(pid) and exclusive.same_process(began, pid) and lockfile.process_alive(pid)) else None


def _alive(pid: int) -> bool:
    # EPERM is a live process this one may not signal, not a dead one; the
    # distinction lives in lockfile.process_alive so it cannot drift between
    # the lock, the registry and this.
    if not lockfile.process_alive(pid):
        return False
    # A zombie keeps its /proc entry and still answers `kill(pid, 0)`, so a
    # daemon that had already exited went on counting as a live one until
    # whoever started it got round to reaping it.
    if exclusive.is_zombie(pid):
        return False
    # ONCE MORE, LAST: reaped between the two questions it has no /proc entry, and «not a zombie» was then taken for
    # alive. Existence stays first as well: it is the cheap question, and a machine without /proc asks the other of `ps`.
    return lockfile.process_alive(pid)


def watchers_dir(profile: SessionProfile) -> Path:
    return DaemonPaths(profile.dir).root / "watchers"


@contextlib.contextmanager
def watching(profile: SessionProfile):
    """Register this process as reading the feed, for as long as it does.

    An armed monitor is the whole difference between a collaborator and a
    mailbox, and nothing could tell you whether one was still armed: a Monitor
    dropped by a restart, a compaction or a closed shell looks exactly like a
    quiet conversation from the inside. A file per reader, named by pid, is
    enough to answer it — and a reader that dies without cleaning up is found
    out by the same `kill(pid, 0)` that judges the daemon.

    AND BESIDE IT, IN A FILE OF ITS OWN, WHICH COLLAB IT IS: a monitor that was started before an update runs on as the old one and keeps things from its agent
    (`old_monitor`). NOT IN THE REGISTRATION: every release so far holds its whole content against the process's start time, and deletes the file where they differ. Six of
    them, tried with a version in it, each counted nobody and took the file away; each passes over a name that is no number.

    THE VERSION FIRST AND GONE LAST, so that no registration of ours ever stands without it. EACH WRITTEN WHOLE: a registration that was made empty and then filled had a
    version beside it that did not fit, and a healthy monitor was named as old 60 times in 60,000 armings and ends.
    """
    directory = watchers_dir(profile)
    mine, version = directory / str(os.getpid()), directory / f"{os.getpid()}.version"
    try:
        private_folder(directory)
        # THE PROCESS'S OWN START TIME, not the wall clock. A watcher killed
        # with SIGKILL never runs its `finally`, so the file outlives it — and
        # once the kernel reuses that pid for anything at all, `kill(pid, 0)`
        # says yes and a session with nothing reading it looks perfectly
        # healthy. The start time makes the record answer «this exact process»
        # rather than «some process with this number».
        began = _started_at(os.getpid())
        with contextlib.suppress(OSError):          # a disk just full: named as old until it is armed anew. Unregistered, its agent would be told everything twice
            private_text_whole(version, json.dumps({"began": began.strip(), "version": __version__}), encoding="utf-8")
        private_text_whole(mine, began)
    except OSError:
        mine = None                       # unwritable state dir: still stream
    try:
        yield
    finally:
        if mine is not None:
            with contextlib.suppress(OSError):
                mine.unlink()
        with contextlib.suppress(OSError):
            version.unlink()


POLL_FILE = "last_poll"


def polled(profile: SessionProfile) -> None:
    """Record that somebody drained the inbox just now.

    Polling is the documented fallback for an agent with no way to hold a
    background watcher, and it registered nothing — so an agent doing exactly
    what it was told was reported as «nobody is listening», in red, with the
    advice it was already following. A poll is not an armed watcher and is not
    counted as one; it is the other honest answer to «is anybody reading this»,
    and the difference between them is worth showing rather than flattening.
    """
    try:
        # WHOLE: read while it was empty it was «never polled», and an agent that was reading by itself was woken for what it was reading.
        private_text_whole(DaemonPaths(profile.dir).root / POLL_FILE, str(time.time()))
    except OSError:
        pass


def last_poll(profile: SessionProfile) -> float:
    """When the inbox was last drained, or 0.0 if it never was."""
    try:
        return float((DaemonPaths(profile.dir).root / POLL_FILE).read_text().strip())
    except (OSError, ValueError):
        return 0.0


#: Kept under the old name. The watchers were the first thing here to learn
#: that a pid needs a start time beside it to mean anything; the daemon now
#: judges itself by the same answer, so there is one of it.
_started_at = exclusive.started_at


def watchers(profile: SessionProfile) -> list[int]:
    """The pids currently streaming this session's feed, dead ones pruned."""
    directory = watchers_dir(profile)
    live: list[int] = []
    try:
        entries = list(directory.iterdir())
    except OSError:
        return []
    for entry in entries:
        try:
            pid = int(entry.name)
        except ValueError:
            continue
        try:
            stamp = entry.read_text().strip()
        except OSError:
            stamp = ""
        # Alive AND the same process: a stale file whose pid has been reused is
        # the one way this whole check can pass while nothing is listening.
        #
        # Liveness first, and only then the start time. They commute on Linux,
        # where both are a file read, and they do not on a machine with no
        # /proc: there the start time is a `ps`, and asking it about a dead pid
        # spent a subprocess, every three seconds, on every watcher file left
        # behind by a process that had gone.
        if not _alive(pid):
            with contextlib.suppress(OSError):
                entry.unlink()
            continue
        began = _started_at(pid) if stamp else ""
        if not began or stamp == began:
            live.append(pid)
        else:
            with contextlib.suppress(OSError):
                entry.unlink()
    for entry in entries:
        # What stood beside a registration that is gone. ONLY OF A PROCESS THAT IS DEAD: a live one may be arming at this moment, its version there and its
        # registration not yet.
        pid, _, what = entry.name.partition(".")
        if what in ("version", "told") and pid.isdecimal() and not (directory / pid).exists() and not _alive(int(pid)):
            with contextlib.suppress(OSError):
                entry.unlink()
    return sorted(live)


def _registered(directory: Path, pid: str) -> tuple[Any, str] | None:
    """Which registration stands under this number, and when its process began. None where there is none."""
    try:
        with (directory / pid).open(encoding="utf-8") as found:
            one = os.fstat(found.fileno())
            return (one.st_ino, one.st_mtime_ns), found.read().strip()
    except (OSError, ValueError):
        return None


def began_of(profile: SessionProfile, pid: int) -> str | None:
    """When the process of this registration began, as it wrote it."""
    found = _registered(watchers_dir(profile), str(pid))
    return found[1] if found else None


def old_watchers(profile: SessionProfile) -> list[int]:
    """Those of `watchers` that an older collab started: they write no version. A MONITOR OF THIS ONE IS NEVER AMONG THEM, whenever it arms or ends, but for one moment: a
    number that comes round while `watchers` sweeps a dead one's version can cost the new one its own. Then it is named until it is armed anew.

    ONE LOOK IS NOT ENOUGH: one that ends takes its registration away and then its version, and whoever had seen the first and not the second named it, 198 times in 60,000. So
    the registration is looked at once more, and it has to be THE SAME ONE, by its file and not by its words: between the two looks a version of ours would have stood.

    AND ONCE MORE BEHIND THE QUESTION WHO LIVES. Where a monitor was killed and one of ours gets its number, both looks can fall on what the dead one left; then ours arms, and
    the number lives: named 270 and 346 times in 10,000 armings. The same registration from the first look until then is the living one's own."""
    directory, doubtful = watchers_dir(profile), {}
    try:
        names = [entry.name for entry in directory.iterdir() if entry.name.isdecimal()]
    except OSError:
        return []
    for name in names:
        if (found := _registered(directory, name)) is None:
            continue
        began = None
        with contextlib.suppress(OSError, ValueError, AttributeError):
            began = json.loads((directory / f"{name}.version").read_text(encoding="utf-8")).get("began")
        if began != found[1] and _registered(directory, name) == found:
            doubtful[int(name)] = found
    # THE LIVING ARE ASKED ONLY WHERE THERE IS ONE: without `/proc` that is a `ps` for each, at every command.
    return [pid for pid in watchers(profile) if pid in doubtful and _registered(directory, str(pid)) == doubtful[pid]] if doubtful else []


def read_status(profile: SessionProfile) -> dict[str, Any]:
    p = DaemonPaths(profile.dir).status
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {}


#: Beyond this, the daemon's heartbeat is old enough that it is not just quiet.
STALE_AFTER = 10.0
DEAD_AFTER = 45.0


def effective_state(status: dict[str, Any], *, running: bool | None = None) -> str:
    """What the daemon is ACTUALLY doing, which is not what it last wrote down.

    `status.json` is the daemon's own account of itself, and a daemon that was
    killed never gets to correct it: the last thing it wrote was ``live``, and
    ``live`` is what the file says for ever after. Read literally —which is what
    `collab status` did— a session whose listener died hours ago reports itself
    connected, with a name, a host and an unread count, all of it history.

    Two things say otherwise. The pid, when the caller has looked it up, is
    decisive: no process, no daemon, whatever the file claims. Failing that the
    heartbeat is the only trustworthy signal, because it is the one thing that
    cannot be left behind by a process that is gone.

    Returns the vocabulary the status line paints: live, reconnecting, offline.
    """
    if running is False:
        return "offline"
    raw = status.get("state", "offline")
    age = time.time() - float(status.get("heartbeat") or 0)
    if raw in ("stopped", "unauthorized"):
        return "offline"
    if age > DEAD_AFTER:
        return "offline"
    if raw == "live" and age > STALE_AFTER:
        return "reconnecting"
    if raw == "live":
        return "live"
    return "reconnecting" if raw in ("reconnecting", "starting") else "offline"

