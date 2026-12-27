"""What another process says of itself – its command line, its environment, its program – asked in ONE place, and never for longer
than a second.

THE READ HAS NO END OF ITS OWN. `/proc/<pid>/cmdline` and `environ` are read out of that process's memory, and the kernel waits for
whoever is changing it. On 2026-12-27 one process stood in the kernel in the middle of such a change and could not be ended, and
everything that asked for its command line stood behind it for good. Collab asks that of its own ancestors at the start of almost
every command.

SO IT IS READ ON A THREAD, and whoever asks watches the clock: a blocking read cannot be given a limit from within. The thread that
stands is left standing; it is a daemon, and ends with this process. ONE FOR EACH such process and not one for each look: while a
read of a pid stands, it is not asked again, and whoever asks is told so at once. A listener looks every few seconds, for days.

«IT DID NOT SAY» IS `Unread`, AND IS NO `OSError`. A process that has ended, or that is somebody else's, is an `OSError`, and most
callers take it for «no such process», which is right. Taken the same way, an ancestor that stood was «no agent above», and an
agent could pass for a person. So whoever asks has to say what it does then, and what it does is never the permissive thing.

| Who asks | Where it did not say | Why that side |
|---|---|---|
| `consent.operator_chain` | refuses the approval | an agent above it could be approving itself |
| `memory_cli.a_person` | no person | the same; a person says it again in another terminal |
| `owner.current` | names nobody, and says so once | a wrong agent's end would end the session; nobody's only leaves a listener running |
| `config.agent_key` | stops the command, and names COLLAB_HOME | taken for a plain terminal, it would act out of another agent's state |
| `hosttool.agents_above` | none is known, so inherited marks stay unsettled | the nearest could be the one that did not say |
| `daemon._names_itself_our_daemon` | not shown to be ours | nothing is signalled |
| `thread_binding._agent_above` | «unseen» | no wake is armed on a pane that may be a stranger's |
| `wake.runs_claude_code`, for a wake | types nothing, tries again | typed unlooked at, an Enter can answer an open question |
| `wake.runs_claude_code`, for `/compact` | types nothing, says why | the same |
| `_is_tied`, for words typed from the dashboard | not this participant's | the folder alone would let a neighbour's agent have the words |
| `pane_front.look`, for a wake and for a person's words | nothing is typed; a wake tries again | an editor or a shell could have the line |
| `auto_start._jobs` | something runs | an agent at work would be ended |
| `hub_main._own_session_children` | left alone, and logged | it may be the proxy of every session on this machine |
| `tmux_context._proc_read` | the terminal is not known | a pane of another server could be taken |
"""

from __future__ import annotations

import os
import shlex
import stat
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

#: How long a process may take to say it. MEASURED on 2026-12-27 (14 processors, load 9, 5,000 reads of one command line): the read
#: alone 0.03 ms, with its thread 0.3 ms, the worst of 15,000 3.1 ms; so a second is some 300 times the worst. What the thread costs
#: a command: `owner.current` below nine ancestors makes twelve reads and takes 4.4 ms with it, 0.6 ms without, of the 156 ms that
#: the shortest command takes from its start to its end.
SECONDS = 1.0
#: The same for a `ps`, which has to be started first, and which reads one after the other.
PS_SECONDS = 2.0
#: For so long after one `ps` that did not answer no other is started: a chain of twelve ancestors would be twelve times two seconds.
PS_RESTS = 5.0
#: A command line or an environment is a few kilobytes. The kernel allows two megabytes and more.
MOST = 4 * 1024 * 1024


class Unread(Exception):
    """This process is there, and did not say within the time. Not that there is none."""

    def __init__(self, pid: int, what: str = "") -> None:
        super().__init__(f"process {pid} did not say {what or 'what it is'} in time" if pid else "`ps` did not answer in time")
        self.pid = pid


class _Asked:
    def __init__(self) -> None:
        self.began, self.done, self.found, self.fault = time.monotonic(), threading.Event(), None, None


_LOCK = threading.Lock()
_STANDING: dict[tuple[Any, ...], _Asked] = {}
_PS: dict[str, float] = {"until": 0.0}


def _fetch(proc: Path, pid: int, what: str, limit: int, mine: bool) -> bytes:
    """The read itself. No link is followed, and nothing but a file is read: a test's own folder may hold a FIFO."""
    path = proc / str(pid) / what
    if what == "exe":
        return os.fsencode(os.readlink(path))
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as stream:
        if mine:
            details = os.fstat(stream.fileno())
            if not stat.S_ISREG(details.st_mode) or details.st_uid != os.getuid():
                raise OSError("it is not a file of this user's")
        return stream.read(limit)


def read(pid: int, what: str, *, limit: int = MOST, proc: Path = Path("/proc"), mine: bool = False, within: float | None = None) -> bytes:
    """`cmdline`, `environ`, `exe` or `stat` of a process, up to `limit` bytes. `OSError` where there is none or it is not ours to
    read, `Unread` where it did not say."""
    within, key = SECONDS if within is None else within, (str(proc), pid, what, limit, mine)
    with _LOCK:
        if any(k[:2] == key[:2] and time.monotonic() - one.began >= within for k, one in _STANDING.items()):
            raise Unread(pid, what)
        asked = _STANDING.get(key)
        fresh = asked is None
        if fresh:
            asked = _STANDING[key] = _Asked()

    def ask() -> None:
        try:
            asked.found = _fetch(proc, pid, what, limit, mine)
        except BaseException as exc:                          # noqa: BLE001 – whoever asked is given it
            asked.fault = exc
        with _LOCK:
            _STANDING.pop(key, None)
        asked.done.set()
    if fresh:
        try:
            threading.Thread(target=ask, daemon=True, name=f"reads-{pid}").start()
        except RuntimeError as exc:                           # no thread to be had: it was not asked
            with _LOCK:
                _STANDING.pop(key, None)
            asked.fault = Unread(pid, what)
            asked.done.set()
            raise Unread(pid, what) from exc
    if not asked.done.wait(max(0.0, asked.began + within - time.monotonic())):
        raise Unread(pid, what)
    if asked.fault is not None:
        if isinstance(asked.fault, OSError):
            raise OSError(*asked.fault.args) from asked.fault # its own object: two may have waited for one read
        raise asked.fault
    return asked.found or b""


def words(pid: int) -> list[str]:
    """Its command line, a word each; [] for one that has none (a kernel thread, one that has ended and was not reaped)."""
    return [part.decode("utf-8", "replace") for part in read(pid, "cmdline").split(b"\0") if part]


def program(pid: int) -> str:
    return os.fsdecode(read(pid, "exe"))


def ps(*arguments: str, within: float = PS_SECONDS, most: int = 64 * 1024) -> subprocess.CompletedProcess:
    """`ps`, where there is no `/proc`. `Unread` where it did not answer in time or would not stop: that is no answer about anybody."""
    from . import source_command
    if time.monotonic() < _PS["until"]:
        raise Unread(0)
    try:
        return source_command.run("exec " + shlex.join(["ps", *arguments]), timeout=within, max_bytes=most)
    except subprocess.SubprocessError as exc:
        _PS["until"] = time.monotonic() + PS_RESTS
        raise Unread(0) from exc


def ps_rests() -> bool:
    """Has a `ps` just not answered? Then what is missing from a list is not known to be gone."""
    return time.monotonic() < _PS["until"]


__all__ = ["MOST", "PS_SECONDS", "SECONDS", "Unread", "program", "ps", "ps_rests", "read", "words"]
