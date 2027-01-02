"""Which process is this session's daemon, answered by the kernel.

A pid is not an identity. `daemon.pid` outlives the process that wrote it —
SIGKILL, an OOM kill and a reboot all leave the file exactly where it was —
and the kernel hands the same number out again afterwards. So «the pid in the
file is alive» has meant «some unrelated process exists» often enough to do
damage: `collab status` reported a listener that had been dead for days, and
`stop_orphans`, which runs unprompted from both `host` and `join`, sent
SIGTERM and then SIGKILL to whatever had inherited the number. A
`wsl --shutdown` makes that likely rather than unlikely, because the pid
counter restarts at 1 while the stale files in the repo survive.

An advisory `flock`, taken once and held for the daemon's whole life, answers
the question the pid file only pretended to. The kernel releases it when the
process ends by whatever route, so there is no stale state to reason about and
no cleanup path to get wrong — which is the point, since every case that hurt
was a case where the cleanup path never ran.

It is also the exclusion the daemon never had. Two starts racing for one
session both used to succeed; the second overwrote the first's pid file, and
then the loser's teardown deleted the *winner's* pid file on its way out,
leaving a daemon that was streaming happily and invisible to everything that
looks for one.

The two halves of this are not portable in the way the intuition suggests, so
it is written down here. `flock(2)` is POSIX, so the lock is the MORE portable
half and is expected to hold at full strength on macOS and the BSDs — expected,
not measured: what has been measured is ext4 and WSL2's 9p mount over /mnt/c,
where exclusion held and the lock was free the instant its holder was
SIGKILLed. Nobody has run this on macOS or on NFS. The start time in
`started_at` is the half that certainly degrades, because it comes from /proc,
which macOS does not have; there it falls back to `ps` and answers only to the
second.

Which leaves three platforms and three different answers. Linux has both
halves. macOS has the lock and loses everything that reads /proc: `started_at`
drops to `ps` and one-second precision, `is_zombie` can no longer tell a
process that has exited from one still running, and `environ` cannot be read
at all — so `provably_ours` never reaches its third arm there, and an orphan
from before the lock existed leaks instead of being signalled. That is the
direction to fail in, and `collab daemon stop` clears it. Windows has neither
half: no `fcntl`, so two daemons for one session both used to acquire, both
with `enforced` False, and nothing said so. `acquire` refuses there rather
than limping on, and the refusal says to run under WSL 2 instead.

That refusal is NOT the filesystem that will not lock, which still starts and
still records `enforced` False. An unusual mount is not a reason to refuse
somebody a session; a platform with no locking primitive at all is, because
there is then nothing left to be right or wrong about.

What happens without /proc is pinned by tests that patch `_HAVE_PROC` to
False on Linux. That is SIMULATED, not measured: it walks the branches macOS
would walk, on a kernel that is not macOS. Nobody has run this on a Mac.

So `started_at` is the weaker, second answer throughout: it is what remains
when a filesystem cannot lock, and what reads a pid file written by an older
collab. It is not the guarantee. The lock is.

AND THE LOCK IS TRUSTED ABSOLUTELY WHEN IT SAYS FREE. `taken()` returning
False is taken as proof that no daemon is running, and everything above rests
on that one assumption. A filesystem that REPORTS a successful flock without
enforcing it — the classic NFS-without-a-lock-daemon and SMB failure — breaks
it silently and in the worst direction: a live daemon reads as dead, and a
second one starts on top of it. There is no way to detect that from here, and
`enforced` does not catch it either, because such a filesystem says yes. It is
written down so that whoever meets it recognises it rather than debugging it.
"""

from __future__ import annotations

import contextlib
import errno
import os
import re
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

try:                                        # not on Windows
    import fcntl
except ImportError:                         # pragma: no cover - POSIX only here
    fcntl = None                            # type: ignore[assignment]

LOCK_FILE = "daemon.lock"
#: The number of the descriptor that holds the lock, for the program that comes in this one's place (`DaemonLock.hand_on`).
HANDED_ON = "COLLAB_LOCK_HANDED_ON"
HUB_LOCK_FILE = "hub.lock"

#: flock's way of saying somebody else has it. Anything else it raises is a
#: filesystem that cannot lock, which is a different answer entirely.
_BUSY = {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK}

#: Decided once. Falling back to `ps` whenever a /proc read failed would spawn
#: a subprocess for every dead pid in a directory scan, and `watchers()` scans
#: on every heartbeat.
#:
#: On a machine that has no /proc at all the fallback is not avoided but
#: permanent, so the cost is worth stating rather than discovering: one `ps`
#: per LIVE watcher every STATUS_HEARTBEAT seconds. `watchers()` asks whether
#: the pid is alive first, so a dead one costs nothing, which is the case that
#: comment was written about.
_HAVE_PROC = os.path.isdir("/proc/self")

#: A probe holds its shared lock for microseconds and a daemon holds its
#: exclusive one for a lifetime, but EWOULDBLOCK looks the same either way. So
#: an acquire that met a probe at the wrong instant announced that another
#: daemon already held the session and exited, leaving nothing running at all:
#: 1,396 wrongly refused starts in 20,000 against a busy prober, measured
#: across separate PROCESSES, and 55 in 300 against three spinning threads,
#: which is what the test here does and is the harsher of the two.
#:
#: HOW LONG TO WAIT, and the word is «wait» rather than «retry» — that is the
#: correction. Retrying is sampling: forty non-blocking attempts five
#: milliseconds apart, each an instant that either found the lock free or did
#: not. It survived three spinning probers on an idle machine and it does not
#: survive a busy one, because probers that are being descheduled hold their
#: shared locks across the gaps, and every sample can land inside one. Measured
#: at eight probers with forty CPU burners alongside: one to three refusals in
#: 300, every one of them having spent the whole sampling budget.
#:
#: A blocking `LOCK_EX` is not a sample. The kernel queues the request and
#: wakes it the moment the last shared holder lets go, before a prober can ask
#: again — so a probe in flight is something to stand behind rather than
#: something to race. The deadline is what keeps that from being a hang, and it
#: is the only thing this constant now decides.
#:
#: A quarter of a second. A genuine holder never lets go inside it, so a real
#: second daemon is still refused; and a start-up that has already spent longer
#: than this importing itself spends it once, at most, and only when something
#: really is contending.
ACQUIRE_WAIT = 0.25


class UnsupportedPlatform(RuntimeError):
    """No locking primitive here at all, so there is nothing to exclude with.

    A different fault from a filesystem that will not lock, and the two are
    kept apart deliberately: that one is met with `enforced` False and a
    session that runs anyway, because an unusual mount should not cost
    somebody their session. This one is met with a refusal, because with no
    `flock` two daemons for one session both come up, both stream the feed,
    and the pid file names whichever of them wrote it last.
    """


#: Said wherever that refusal surfaces. The version is part of the
#: instruction rather than decoration: WSL 2 runs a real Linux kernel, so the
#: `flock` and the /proc this module reasons about are the genuine ones. WSL 1
#: translates syscalls instead, and nobody here has measured what it does with
#: either.
UNSUPPORTED_PLATFORM = (
    "collab needs POSIX file locking to keep two daemons off one session, "
    "and this platform has none. Run collab under WSL 2 or later."
)


def locking_available() -> bool:
    """Is there a locking primitive on this platform at all?

    A function rather than a constant read at import, so that the Windows
    shape can be reached by patching `fcntl` away — which is the only way this
    branch is exercised on the machines collab is developed on.
    """
    return fcntl is not None


def lock_path(root: Path | str) -> Path:
    return Path(root) / LOCK_FILE


class DaemonLock:
    """One session's daemon slot, held open for the process's life.

    The fd is opened once and never reopened. `flock` belongs to the open file
    description rather than to the descriptor, so closing any duplicate of it
    would drop the lock while the daemon carried on believing it held one.
    """

    def __init__(self, root: Path | str, *, name: str = LOCK_FILE) -> None:
        # `name`: the same exclusion for another one-per-session process (the
        # hub takes HUB_LOCK_FILE), in the same directory without colliding.
        self.path = Path(root) / name
        self._fd: int | None = None
        #: Whether the kernel took the lock, or we merely asked and carried
        #: on. It does NOT mean the lock is being enforced: a filesystem
        #: that reports a successful flock without enforcing one — NFS with
        #: no lock daemon, SMB — sets this True while excluding nobody.
        #: There is no way to tell from in here; see the module docstring.
        self.enforced = False

    @property
    def held(self) -> bool:
        return self._fd is not None

    def acquire(self) -> bool:
        """Claim the slot. False means another daemon already has it.

        A filesystem that cannot lock returns True with `enforced` False:
        losing the exclusion is bad, refusing to run a session because the
        state directory lives on a share is worse. Callers that need to know
        whether the answer is trustworthy read `enforced`; the daemon does not
        need to, because either way it is the one running.

        A platform with no locking primitive at all raises
        `UnsupportedPlatform` instead, which is the other half of that same
        judgement rather than a contradiction of it.
        """
        if self._fd is not None:
            return True
        # Windows, where there is no lock to take and no second opinion to
        # fall back on. This used to return True with `enforced` False and say
        # nothing, so both daemons for a session came up and whichever wrote
        # the pid file last owned it. Refusing is the only honest answer left;
        # the filesystem that merely will not lock is the branch below, and it
        # still runs.
        if fcntl is None:
            raise UnsupportedPlatform(UNSUPPORTED_PLATFORM)
        if self._take_over(os.environ.pop(HANDED_ON, "")):
            return True
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError:
            self.enforced = False
            return True                     # unwritable state dir: still serve
        got = self._flock(fd)
        if got is False:
            # NOT CLOSED HERE. `_flock` owns the descriptor once it has one:
            # on a refusal it may have handed it to a wait that is still inside
            # the syscall, and closing a descriptor another thread is blocked
            # in `flock` on is undefined — the lock can be granted afterwards,
            # on a number the kernel has since given to a different file.
            return False
        self._fd, self.enforced = fd, got is True
        self._write_pid()
        return True

    def hand_on(self) -> dict[str, str]:
        """For `exec`: the lock goes with the descriptor, which the next program is told of by its environment.

        A FLOCK BELONGS TO THE OPEN FILE and outlives the program that took it. Given back and taken again, it was nobody's for
        0.13 to 0.17 s: a stop typed then was answered «was not running», and the same process was back a moment later."""
        if self._fd is None or not self.enforced:
            return {}
        os.set_inheritable(self._fd, True)
        return {HANDED_ON: str(self._fd)}

    def _take_over(self, said: str) -> bool:
        """The descriptor that the program before this one held it by; False for whatever is not that."""
        try:
            fd = int(said)
            there, ours = os.fstat(fd), os.stat(self.path)
        except (ValueError, OSError):
            return False
        if (there.st_dev, there.st_ino) != (ours.st_dev, ours.st_ino) or self._try_once(fd) is not True:
            return False
        os.set_inheritable(fd, False)               # nothing that this one starts holds it on
        self._fd, self.enforced = fd, True
        self._write_pid()
        return True

    def _flock(self, fd: int) -> bool | None:
        """True if we took it, False if it is somebody's, None if we cannot ask.

        Asked twice, and the two questions are different. The first is
        non-blocking and answers the ordinary case — nothing is contending, the
        lock is free, one syscall and no thread. It also separates «somebody
        has it» from «this filesystem cannot lock», which only a non-blocking
        attempt can do: a blocking one on a filesystem with no locking would
        hang instead of failing.

        The second WAITS. `taken` holds a shared lock for the instant it takes
        to ask its question, and a daemon starting into that instant used to
        stand down for a session nobody holds. Sampling for a gap between
        probes is what that instant defeats; queueing behind them is not, and
        the kernel does the queueing.

        OWNS THE DESCRIPTOR from here on. On False the wait may still be
        running, in which case the descriptor belongs to it and the caller must
        not touch it — see `_wait_for_it`.
        """
        got = self._try_once(fd)
        if got is not False:
            return got
        return self._wait_for_it(fd)

    @staticmethod
    def _try_once(fd: int) -> bool | None:
        """The lock right now, without waiting for it."""
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError as exc:
            if exc.errno not in _BUSY:
                return None                 # a filesystem that cannot lock
            return False

    def _wait_for_it(self, fd: int) -> bool:
        """Queue behind whoever has it, and give up after `ACQUIRE_WAIT`.

        The blocking `flock` runs in a thread because there is no portable way
        to put a deadline on the syscall itself: `alarm` is process-wide and
        single-threaded, and a signal handler installed by a library that other
        people's code imports is not a thing to reach for.

        WHICH LEAVES THE DESCRIPTOR, and it is the whole of the care here. A
        thread blocked in `flock` on a descriptor somebody else closes is
        undefined: the lock may still be granted afterwards, on a number the
        kernel has since handed to a different file. So the descriptor is not
        shared. Up to the deadline it is ours and the waiter is merely running
        in it; past the deadline it is the waiter's, and the waiter closes it —
        which releases whatever it was granted, since a `flock` lives on the
        open file description and dies with the last descriptor naming it.

        The waiter unlocks the instant it wakes into an abandoned wait, so a
        probe arriving in that window sees a lock held for one syscall by
        somebody who is not a daemon. That window is one syscall wide against
        the fifth of a second the old sampling could spend being wrong, and
        closing it entirely would need a cancellable `flock`, which POSIX does
        not have.
        """
        done = threading.Event()
        guard = threading.Lock()
        #: None while nobody has decided; then "won", "failed" or "abandoned".
        #: WHOEVER WRITES IT TAKES THE DESCRIPTOR WITH IT. Read and written
        #: under `guard`, because the interesting instant is the one where the
        #: wait succeeds and the deadline expires together — and a handover
        #: settled by two unsynchronised flags loses the lock there: the waiter
        #: believing it won and the caller believing it gave up leaves an
        #: exclusive lock held by a process that has just reported it has none.
        state: dict[str, str | None] = {"outcome": None}

        def wait() -> None:
            got = True
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
            except OSError:
                # We already know this filesystem locks — the try above came
                # back EWOULDBLOCK — so anything from here is «did not get it»
                # rather than «cannot ask», which is the safe way round: the
                # other answer would start a second daemon unenforced.
                got = False
            with guard:
                mine = state["outcome"] is not None
                if not mine:
                    state["outcome"] = "won" if got else "failed"
            done.set()
            if mine:
                # Abandoned while we were in the syscall, so the descriptor is
                # ours to put back. Unlocked first and at once: until this
                # returns, a probe would read a daemon that is not there.
                with contextlib.suppress(OSError):
                    fcntl.flock(fd, fcntl.LOCK_UN)
                with contextlib.suppress(OSError):
                    os.close(fd)

        # A daemon thread, so a caller that gave up and is on its way out is
        # never held open by a wait on a lock a live daemon is keeping.
        threading.Thread(target=wait, daemon=True,
                         name="collab-lock-wait").start()
        done.wait(ACQUIRE_WAIT)
        with guard:
            outcome = state["outcome"]
            if outcome is None:
                state["outcome"] = "abandoned"
        if outcome == "won":
            return True
        if outcome is None:
            return False                    # the waiter has the descriptor now
        with contextlib.suppress(OSError):  # "failed": nobody else will
            os.close(fd)
        return False

    def release(self) -> None:
        """Give the slot up. The file stays; only the lock on it was ours.

        Unlinking it would be the same mistake in a new place: by the time a
        dying daemon got there the next one may already hold a lock on that
        inode, and removing the name it opened leaves two daemons each locking
        a file the other cannot see.
        """
        fd, self._fd = self._fd, None
        self.enforced = False
        if fd is None:
            return
        if fcntl is not None:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
        with contextlib.suppress(OSError):
            os.close(fd)

    def note(self, text: str) -> None:
        """Replace the lock file's body with `text`, through the held fd (the
        flock is on the open file, not its content). The hub writes its Stamp
        here, so the lock itself says which process runs the session."""
        if self._fd is None:
            return
        # WRITE, THEN CUT: truncating first left an empty file for a reader to
        # find (lead gate on #205: 45,924 empty reads in 59,075). The new body
        # goes over the old, then the length is set to it.
        body = f"{text}\n".encode()
        with contextlib.suppress(OSError):
            os.pwrite(self._fd, body, 0)
            os.ftruncate(self._fd, len(body))

    def _write_pid(self) -> None:
        """Put the pid in the body, for whoever opens the file to look.

        Nothing reads it — the lock is the fact — but a lock file that says
        nothing about who holds it is a bad thing to find in a state directory.
        """
        if self._fd is None:
            return
        with contextlib.suppress(OSError):
            os.ftruncate(self._fd, 0)
            os.pwrite(self._fd, f"{os.getpid()}\n".encode(), 0)


def taken(root: Path | str, *, name: str = LOCK_FILE) -> bool | None:
    """Is a live daemon holding this session's slot?

    Asked by trying the lock and giving it straight back, never by reading
    anything: only the kernel knows, and it is right about precisely the cases
    a file is wrong about — the holder was killed outright, or the machine
    rebooted underneath it.

    SHARED, and that is the whole of it. Probing with an EXCLUSIVE lock made
    every prober exclude every other prober, so two of them asking at once —
    which is a status line and a watch pane, not a rare event — each reported
    a daemon that was the other one asking: 7,978 phantom answers in 60,000,
    13.3%, on a lock file no daemon had ever held. That figure is from separate
    PROCESSES and is the one to quote. The tests here reproduce the same effect
    with threads, because flock is scoped to the open file description and two
    threads opening the file separately contend exactly as two processes do —
    which is convenient, and not the measurement. Worse than a wrong answer, because
    `is_running` returns the recorded pid whenever this says held, so a phantom
    short-circuited the start-time check and brought back a pid that had
    already been ruled out. A shared lock excludes nothing but the exclusive
    one a daemon holds, which is the only thing being asked about.

    None means the question cannot be answered here: no lock file at all, so no
    daemon of this generation has run in this directory, or a filesystem with
    no locking. The caller falls back to the pid then, rather than concluding
    that nothing is running and starting a second daemon on top of the first.
    """
    if fcntl is None:
        return None
    try:
        fd = os.open(Path(root) / name, os.O_RDONLY)
    except OSError:
        return None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError as exc:
            return True if exc.errno in _BUSY else None
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)


def argv(pid: int) -> list[str]:
    """How a process describes ITSELF, rather than how a file describes it.

    /proc/<pid>/cmdline where there is a /proc, and bounded wide
    `ps -ww -o command=` where there is not — macOS, the BSDs. The fallback
    caps the whole exchange at 2 seconds/64 KiB and rejects failed or oversized
    output, but still reconstructs words by whitespace. It cannot recover
    original argument boundaries or quoting: this remains an approximate ps
    description rather than the kernel's exact argv. It may lose a match or
    split one argument into words resembling several arguments.

    Safe wherever it is used as an extra condition on a signal: it can withhold
    permission but never grant it, so where it cannot be read nothing is
    signalled that would not have been signalled anyway. It does not carry the
    weight `started_at` does and must not be given it.

    [] IS «NONE», AND `process_reads.Unread` IS «IT DID NOT SAY»: one that is
    there and does not answer within a second. Whoever looks for an agent above
    it must not take the second for the first.
    """
    from .. import process_reads
    if not _HAVE_PROC:
        said = _ps_argv(pid)
        if not said and process_reads.ps_rests():
            raise process_reads.Unread(pid, "its command line")
        return said
    try:
        return process_reads.words(pid)
    except OSError:
        return []


def _ps_argv(pid: int) -> list[str]:
    from .. import process_reads
    # COLUMNS=80 truncated even a 95-byte owned daemon command before its
    # module/session markers. The 64 KiB cap is over 200 times the measured
    # 275-byte long-interpreter command. Ask the actual ps host for wide output,
    # but cap the whole exchange: an oversized or stalled response proves no
    # identity. The shared runner bounds both pipes and reaps its own group.
    try:
        out = process_reads.ps("-ww", "-p", str(pid), "-o", "command=")
    except (OSError, process_reads.Unread):
        return []
    return out.stdout.split() if out.returncode == 0 else []


def environ(pid: int) -> dict[str, str]:
    """The environment a process was STARTED with, as the kernel kept it.

    /proc/<pid>/environ, Linux only, and readable only for our own processes.
    It records the exec, so a later `os.environ` change inside that process is
    not reflected here — which is what makes it evidence rather than a report.

    Empty everywhere else, and unlike `argv` there is no second route to it:
    no portable way exists to read another process's environment, `ps` does
    not offer one, and this does not invent one. On macOS it therefore always
    answers {}, which is what makes `provably_ours` decline its third arm
    there. See `_names_itself_our_daemon` for what that costs.

    Must be read while the process is alive; a dead pid has no environ, and
    reading it after signalling something answers nothing about what was
    signalled. `process_reads.Unread` where it is there and does not say.
    """
    if not _HAVE_PROC:
        return {}
    from .. import process_reads
    try:
        raw = process_reads.read(pid, "environ")
    except OSError:
        return {}
    out: dict[str, str] = {}
    for entry in raw.split(b"\0"):
        if not entry or b"=" not in entry:
            continue
        key, _, value = entry.partition(b"=")
        out[key.decode("utf-8", "replace")] = value.decode("utf-8", "replace")
    return out


def is_zombie(pid: int) -> bool:
    """Has this process exited without being reaped yet?

    A zombie keeps its /proc entry and still answers `kill(pid, 0)`, so every
    liveness test here would say yes to a daemon that had already stopped. It
    bites only when the parent is long-lived enough not to reap promptly,
    which is exactly what an agent's shell is.

    Answers False without /proc, which is the pre-existing behaviour restored
    rather than a new one: an unreaped daemon on macOS counts as running until
    somebody reaps it. The lock is what saves that case there — the kernel
    took it back when the process exited, whatever its /proc entry says.
    """
    if not _HAVE_PROC:
        return False
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
            data = fh.read()
        return data[data.rindex(")") + 2:].split()[0] == "Z"
    except (OSError, ValueError, IndexError):
        return False


class _NotSaid(str):
    """Empty, as every start time that could not be read is, and told from those by `is`."""


#: The start time of a process that `ps` was asked for and did not answer about in time. Whoever only asks whether it lives goes on as
#: with any that cannot be read. WHOEVER WOULD SIGNAL IT DOES NOT: a silence is no proof that it is the one on record.
NOT_SAID = _NotSaid()


def started_at(pid: int) -> str:
    """When this process began, or "" if that cannot be established (`NOT_SAID` where it was asked and did not answer).

    On Linux this is field 22 of /proc/<pid>/stat, in clock ticks since boot:
    the one property of a pid that a later process reusing the number cannot
    inherit, and precise enough to settle identity on its own.

    Without /proc — macOS, the BSDs — it is `ps -o lstart=`, a start time to
    the second, so two processes a second apart with the same pid are one
    process as far as it can tell. That is a filter on obvious staleness and a
    diagnosis aid, not proof, and it is said plainly here so that nobody reads
    the Linux guarantee into the macOS one. Little is lost by it: `flock` is
    POSIX and is expected to hold there in full, which makes this the
    fallback's fallback. Expected rather than measured — see the module
    docstring for what has actually been run and where.

    A zombie answers "", and so counts as no process at all.
    """
    if is_zombie(pid):
        return ""
    if _HAVE_PROC:
        try:
            with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
                data = fh.read()
            return data[data.rindex(")") + 2:].split()[19]
        except (OSError, ValueError, IndexError):
            return ""
    return _ps_started_at(pid)


def _ps_started_at(pid: int) -> str:
    from .. import process_reads
    try:
        out = process_reads.ps("-p", str(pid), "-o", "lstart=", rests=False)
    except process_reads.Unread:
        return NOT_SAID
    except OSError:
        return ""
    # Collapsed: `ps` pads the day of the month, so one instant comes back
    # spelled two ways depending on the date, and a stamp that compares unequal
    # to itself is worse than no stamp at all.
    return " ".join(out.stdout.split())


def stamp(pid: int | None = None) -> str:
    """What goes in `daemon.pid`: the number, the start time, the boot.

    Three lines rather than one field because the number on its own is what the
    rest of the tree reads out of this file, and a format change should not be
    the thing that breaks `collab kill`. The boot was appended for the same
    reason the start time was, and in the same place — underneath, where a
    reader of either older shape never looks. See `Stamp`.
    """
    pid = os.getpid() if pid is None else pid
    return stamp_for(pid).text()


def parse(text: str) -> tuple[int | None, str]:
    """Read `daemon.pid` in either form: bare pid, or pid and start time.

    Zero and below are read as no pid at all, because every reader of this
    file eventually hands the number to `os.kill`, and there those two do not
    mean what they look like: `kill(0, sig)` signals the caller's ENTIRE
    PROCESS GROUP and `kill(-1, sig)` signals every process the user can
    reach. A truncated write is all it takes to get there, and `collab daemon
    stop` would then take down the terminal it was typed in — which is what a
    pid file of 0 did to a test run here, killing the runner that read it.

    Refused in the parser rather than at each `os.kill`, because everything
    that ends up signalling a daemon — `is_running` and `provably_ours`, and
    `_terminate` through whichever of them handed it the number — reads the
    file through here first, and a new reader is then safe by having been
    written.
    """
    lines = text.splitlines()
    if not lines:
        return None, ""
    try:
        pid = int(lines[0].strip())
    except ValueError:
        return None, ""
    if pid <= 0:
        return None, ""
    return pid, (lines[1].strip() if len(lines) > 1 else "")


def same_process(recorded: str, pid: int, *, may_be_unknown: bool = True) -> bool:
    """Is `pid` still the process the record was written about?

    Says nothing about liveness — that is the caller's question, asked first.

    An empty record is trusted: it was written by a collab from before this
    existed, or on a system where the start time cannot be read. Treating
    those as impostors would make an upgrade look like a crash and leave a
    plainly running daemon unreachable, which is worse than the fault this
    guards against. `may_be_unknown`: False for whoever would signal it, where it did not say when it began.
    """
    began = started_at(pid)
    if began is NOT_SAID and not may_be_unknown:
        return False
    if not recorded or not began:
        return True
    return recorded == began


# --- which boot, and one verdict on a recorded process -------------------------

#: What separates the three parts of an encoded `Stamp`. The ASCII unit
#: separator, chosen because it cannot appear in any of them — see
#: `Stamp.encode` for the colon that could, and did.
SEP = "\x1f"

#: Read once. The boot cannot change under a running process, and every
#: liveness check in the tree would otherwise open a file or spawn `sysctl`.
_boot: str | None = None

#: Where Linux keeps a fresh uuid per boot.
_BOOT_ID = "/proc/sys/kernel/random/boot_id"


def boot_id() -> str:
    """An identifier for the machine's current boot, or "" if there is none.

    THE HALF `started_at` CANNOT COVER, and the reason this exists. Field 22 of
    /proc/<pid>/stat counts clock ticks since boot, so it restarts when the
    machine does — and so does the pid counter. A `wsl --shutdown` hands the
    next boot the same low pid numbers AND the same low tick counts as the last
    one, which is precisely the case the start time was supposed to settle. Two
    processes can then agree on both fields and be nothing to do with each
    other, and the stale file in the repository outlives them both.

    Three routes, and they are NOT equally good. `boot_id` is a uuid minted at
    boot and is conclusive; it is what Linux and WSL 2 both have, so it is the
    answer in practice. `btime` in /proc/stat is a fallback and a weaker one
    than it looks: the kernel derives it as wall clock minus uptime, so a
    machine whose clock is stepped — or a WSL 2 instance coming back from a
    suspend — can report a btime some seconds different from the one it
    reported an hour earlier, WITHIN THE SAME BOOT. `from_another_boot` is what
    absorbs that, with a tolerance; a reboot moves btime by at least the last
    boot's uptime, which is minutes at the very least. macOS has neither route,
    so `kern.boottime` is read through `sysctl` — unmeasured, like everything
    else this module says about macOS.

    "" means the question cannot be answered here, and every reader treats that
    the way `same_process` treats an empty start time: trusted. Refusing to
    identify anything is a worse failure than the one this guards against.
    """
    global _boot
    if _boot is None:
        _boot = _read_boot_id()
    return _boot


def _read_boot_id() -> str:
    try:
        with open(_BOOT_ID, encoding="utf-8") as fh:
            if (value := fh.read().strip()):
                return value
    except OSError:
        pass
    try:
        with open("/proc/stat", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("btime "):
                    return "btime:" + line.split()[1]
    except (OSError, IndexError):
        pass
    try:
        out = subprocess.run(["sysctl", "-n", "kern.boottime"],
                             capture_output=True, text=True, timeout=2, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return " ".join(out.stdout.split())


@dataclass(frozen=True)
class Stamp:
    """A pid, and enough beside it to say whether that pid is still the same one.

    THE ONE ANSWER, and it is one because the tree had three. `daemon.pid` was
    taught to carry a start time and to be read through `same_process`;
    `hub.json` and `agent.lock` were not, and they hold pids that get SIGTERM
    (`session.stop_session`) and pids that decide whether a repository is
    occupied (`lockfile.Lock.held`). So the same stale-pid fault the daemon was
    cured of went on living in the two files nobody had looked at.

    Three fields, and each answers something the one before it cannot:

    * `pid` alone answers nothing. The kernel reuses it.
    * `started` — clock ticks since boot — settles reuse WITHIN a boot.
    * `boot` settles the rest, because ticks-since-boot repeat across one.

    An absent field is trusted rather than treated as a mismatch, exactly as
    `same_process` trusts an empty record: these files are read by collabs
    older and newer than the one that wrote them, and an upgrade that made
    every running process look like an impostor would be the worse fault.
    """

    pid: int = 0
    started: str = ""
    boot: str = ""

    def __bool__(self) -> bool:
        return self.pid > 0

    def same_as(self, other: Stamp | None) -> bool:
        """Do both name one process? Every part has to be there on both sides, the boot with the slack of `alive`.

        By `==` the agent that holds a lock was not the one asking, once the clock had been corrected on a machine
        without a boot uuid: its hook found no session and published nothing."""
        return bool(other is not None and self.pid > 0 and self.pid == other.pid
                    and self.started and self.started == other.started
                    and self.boot and other.boot and not boots_differ(self.boot, other.boot))

    def alive(self) -> bool:
        """Is the process this stamp was written about still running?

        Never «is some process with that number running», which is the question
        every caller thought it was asking and none of them was.

        YES WHERE THAT CANNOT BE TOLD, so that a lock is not taken from one that lives. It is no leave to signal it: see `ours_to_signal`.
        """
        return self._still(may_be_unknown=True)

    def ours_to_signal(self) -> bool:
        """`alive`, for whoever is about to send a signal: no where the process was asked when it began and did not say."""
        return self._still(may_be_unknown=False)

    def _still(self, *, may_be_unknown: bool) -> bool:
        if self.pid <= 0:
            return False
        if from_another_boot(self.boot):
            # Written before the machine restarted. Nothing that number names
            # now has anything to do with what it named then, so this is dead
            # by definition and — the point of the whole exercise — must never
            # be signalled.
            return False
        # IMPORTED HERE, not at the top. `lockfile.process_alive` is the single
        # place that tells ESRCH from EPERM, and a sandbox that cannot signal a
        # peer must not read it as dead; that reasoning belongs in one module,
        # and this one is imported BY that module.
        from ..lockfile import process_alive

        if not process_alive(self.pid):
            return False
        if is_zombie(self.pid):
            return False        # exited, merely not reaped yet
        if not same_process(self.started, self.pid, **({} if may_be_unknown else {"may_be_unknown": False})):
            return False
        # AND STILL THERE AFTER THOSE TWO, which say «cannot tell» of a process whose /proc is gone, and that is read as
        # yes: one reaped just after the first question was alive. A station that stopped asked in that instant, once in
        # sixty, and kept an agent that had ended as one that it could not close (2026-12-23).
        return process_alive(self.pid)

    def text(self) -> str:
        """The three lines that go in `daemon.pid`.

        The pid keeps the first line and the start time the second, because
        that is the file two released versions already read; the boot goes
        underneath, where an older reader will not look and a newer one will.
        """
        return f"{self.pid}\n{self.started}\n{self.boot}\n"

    def encode(self) -> str:
        """One field, for an environment variable or a JSON string.

        SEPARATED BY A CHARACTER THAT CANNOT OCCUR IN THE PARTS. A colon was the
        obvious choice and is the wrong one: `started` is `ps -o lstart=` where
        there is no /proc — "Sun Sep 7 12:00:00 2026" — and `boot` is
        "btime:<seconds>" or macOS's `kern.boottime`, so two of the three fields
        carry colons of their own and no colon-splitting can undo it. The ASCII
        unit separator carries none of that risk: nothing `ps`, `sysctl` or a
        uuid produces contains a control character, and it survives an
        environment variable and a JSON string unchanged.
        """
        return f"{self.pid}{SEP}{self.started}{SEP}{self.boot}"


def stamp_for(pid: int | None = None) -> Stamp:
    """Everything knowable about a process right now, as a Stamp."""
    pid = os.getpid() if pid is None else pid
    return Stamp(pid=pid, started=started_at(pid), boot=boot_id())


def decode(text: str) -> Stamp:
    """Read back what `Stamp.encode` wrote. Junk becomes an empty Stamp.

    SPLIT TWICE AND NO MORE, because two of the three fields contain colons on
    the platforms this was written for. `started` is `ps -o lstart=` where there
    is no /proc — "Sun Sep 7 12:00:00 2026" — and `boot` is either
    "btime:<seconds>" or macOS's `kern.boottime`. An unlimited split truncated
    both: a macOS stamp came back as `started='Sun Sep 7 12'`, `boot='00'`, so
    `alive` saw a boot that did not match and answered False for a process that
    was running perfectly.

    That inverted the whole feature on those platforms: `owner.from_env` decoded
    a live agent as dead, and every daemon and hub stopped itself two minutes
    after starting. It also made the `btime` tolerance inert, since a decoded
    btime boot arrived as the bare word "btime" and `_btime` could not read it.
    """
    text = text or ""
    # THE OLD SPELLING IS STILL READ, BUT ONLY WHERE IT MEANS ANYTHING. 1.40 and
    # 1.41 wrote colons. On Linux — a numeric start time and a uuid boot,
    # neither containing one — that form is unambiguous and is in people's
    # `agent.lock` and `hub.json` right now, so it is read as it was written.
    #
    # ON MACOS THE SAME BYTES ARE NOT A STAMP AT ALL. The start time is
    # `ps -o lstart=` and carries its own colons, so splitting reconstructs a
    # `started` of "Sun Sep  7 12" and a `boot` of the rest — a fabricated value
    # that is not empty and therefore not trusted, but is definitely not this
    # boot either. Read that way it would go on doing exactly what this release
    # is fixing, and worse: `HubConfig._restamp` keeps a stamp with a truthy
    # `started`, so the corruption would never be re-minted, and the sweep would
    # zero a LIVE hub for being "from before the restart".
    #
    # A numeric second field is what tells the two apart, because that is what
    # the Linux form always is. Anything else falls back to the pid alone, which
    # is the floor this module documents everywhere: trust the number, and let
    # the flock and the start time answer for it.
    if SEP in text:
        # BOUNDED, like the branch below. Nothing can put a separator inside a
        # field today, so an unbounded split is correct by luck rather than by
        # rule — and silently dropping the tail of a field on an unexpected
        # separator is the exact fault this whole encoding exists to fix.
        parts = text.split(SEP, 2)
    else:
        parts = text.split(":", 2)
        # AN EMPTY SECOND FIELD IS NOT A CORRUPT ONE. `123::<uuid>` is what a
        # Linux collab wrote for a process whose start time it could not read,
        # and the boot after it is intact and unambiguous — dropping it there
        # would throw away the one field that survives a reboot.
        second = parts[1].strip() if len(parts) > 1 else ""
        if second and not second.isdigit():
            parts = parts[:1]
    try:
        pid = int(parts[0])
    except (ValueError, IndexError):
        return Stamp()
    if pid <= 0:
        return Stamp()          # see `parse` for why a pid of 0 is refused
    started = parts[1] if len(parts) > 1 else ""
    boot = parts[2] if len(parts) > 2 else ""
    return Stamp(pid=pid, started=started, boot=boot)


def parse_stamp(text: str) -> Stamp:
    """Read `daemon.pid` in all three of its shapes: bare, two-line, three."""
    pid, began = parse(text)
    if pid is None:
        return Stamp()
    lines = text.splitlines()
    boot = lines[2].strip() if len(lines) > 2 else ""
    return Stamp(pid=pid, started=began, boot=boot)


#: How far two `btime` readings may differ and still be the same boot. Only the
#: fallback route needs it — see `boot_id` for why a derived boot time drifts —
#: and two minutes is far more drift than a clock step or a suspend produces
#: while being far less than any reboot: the new btime is at least the previous
#: boot's whole uptime away.
BTIME_SLACK = 120


def from_another_boot(recorded: str) -> bool:
    """Was this stamp's boot definitely not the one we are running on?

    DEFINITELY, and the word carries the weight. An empty answer on either side
    is «cannot tell», which is a different thing and must not clear anybody's
    state — and a False here is the safe answer in every case but one: the
    daemon's own `Follower` reads a stamp that is not alive as an agent that
    has gone. So a wrong True costs a running daemon its life, and that is the
    direction this refuses to fail in.
    """
    return boots_differ(recorded, boot_id())


def boots_differ(recorded: str, here: str) -> bool:
    """Do these two texts definitely name two boots?"""
    if not recorded or not here:
        return False
    if recorded == here:
        return False
    then, now = _booted_at(recorded), _booted_at(here)
    if then is not None and now is not None:
        return abs(then - now) > BTIME_SLACK
    return True


def _booted_at(value: str) -> int | None:
    """The second of the boot, out of Linux's `btime:<seconds>` or what macOS prints for `kern.boottime`,
    `{ sec = 1788794192, usec = 0 } Sun Sep  7 05:16:32 2026`; None for any other shape, a uuid above all.

    THE SAME SLACK FOR BOTH: macOS keeps that value beside a clock that can be stepped as well. Compared letter by letter,
    a listener that still ran would have been one of another boot after a correction of one second, and a join would not
    have ended it (review R30c-5). NOT RUN ON macOS: nobody here has one."""
    found = re.match(r"btime:\s*(\d{1,12})$|\{ sec = (\d{1,12}), usec = \d+ \}", value)
    return int(found[1] or found[2]) if found else None
