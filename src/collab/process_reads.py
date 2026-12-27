"""What another process says of itself – its command line, its environment, its program – asked in ONE place, and never for longer
than a second.

THE READ HAS NO END OF ITS OWN. `/proc/<pid>/cmdline` and `environ` are read out of that process's memory, and the kernel waits for
whoever is changing it. On 2026-12-27 one process stood in the kernel in the middle of such a change and could not be ended, and
everything that asked for its command line stood behind it for good. Collab asks that of its own ancestors at the start of almost
every command.

SO IT IS READ ON A THREAD, and whoever asks watches the clock: a blocking read cannot be given a limit from within. The thread that
stands is left standing; it is a daemon, and ends with this process. ONE FOR EACH such process and not one for each look: while a
read of a pid stands, it is not asked again, and whoever asks is told so at once. A listener looks every few seconds, for days.

ONLY WHERE A READ CAN STAND. Of a process that stood in the kernel with its memory locked, `cmdline`, `environ` and `maps` stood, and `stat`,
`comm`, `cwd`, `exe` and `fd` did not (tried with a file system that never answers, 2026-12-27): those are read as any file is.

«IT DID NOT SAY» IS `Unread`, AND IS NO `OSError`. A process that has ended, or that is somebody else's, is an `OSError`, and most
callers take it for «no such process», which is right. Taken the same way, an ancestor that stood was «no agent above», and an
agent could pass for a person. So whoever asks has to say what it does then, and what it does is never the permissive thing.

| Who asks | Where it did not say | Why that side |
|---|---|---|
| `consent.operator_chain` | refuses the approval | an agent above it could be approving itself |
| `memory_cli.a_person` | no person | the same; a person says it again in another terminal |
| `owner.current` | names nobody, and says so once | a wrong agent's end would end the session; nobody's only leaves a listener running |
| `config.agent_key` | stops the command, and names COLLAB_HOME | taken for a plain terminal, it would act out of another agent's state |
| `owner.nobody_above` | False: somebody may be | it is what the two above rest on, process 1 with them |
| `hosttool.agents_above` | none is known, so inherited marks stay unsettled | the nearest could be the one that did not say |
| `daemon._names_itself_our_daemon` | not shown to be ours | nothing is signalled |
| `station._listener_pid` | not verified | nothing is signalled |
| `exclusive.started_at`, where there is no `/proc` | `NOT_SAID`, which is empty | a listener, a hub, a tunnel is then not signalled, and not taken for dead either |
| `thread_binding._agent_above` | «unseen» | no wake is armed on a pane that may be a stranger's |
| `wake.runs_claude_code`, for a wake | types nothing, tries again | typed unlooked at, an Enter can answer an open question |
| `wake.runs_claude_code`, for `/compact` | types nothing, says why | the same |
| `compaction.is_claude_code`, for a fresh session | types nothing; the room and the agent are told | `/clear` typed into Claude Code takes work that nobody gave up |
| `_is_tied`, for words typed from the dashboard | not this participant's | the folder alone would let a neighbour's agent have the words |
| `pane_front.look`, for a wake and for a person's words | nothing is typed; a wake tries again | an editor or a shell could have the line |
| `auto_start._jobs` | something runs | an agent at work would be ended |
| `hub_main._own_session_children` | left alone, and logged | it may be the proxy of every session on this machine |
| `tmux_context._proc_read` | the terminal is not known | a pane of another server could be taken |
"""

from __future__ import annotations

import contextlib
import contextvars
import os
import shlex
import stat
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Iterator

#: How long a process may take to say it. MEASURED on 2026-12-27 (14 processors, load 9, 5,000 reads of one command line): the read
#: alone 0.03 ms, with its thread 0.3 ms, the worst of 15,000 3.1 ms; so a second is some 300 times the worst. `together` is for
#: whoever asks a whole chain, which almost every command does, `collab status` fifteen times: with it and its memory of a second that
#: command takes 146.4 ms where it took 145.9 with bare reads, and 249 for 181 with a thread for each.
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


#: What is read out of the other's memory, and so can stand.
STANDS = frozenset({"cmdline", "environ"})

_LOCK = threading.Lock()
#: What `together` has read, for whoever asks within it.
_HELD: contextvars.ContextVar[dict[tuple[Any, ...], Any] | None] = contextvars.ContextVar("collab_read_together", default=None)
#: The last whole answer, and when: `together`, `remembered`.
_LAST: list[tuple[float, dict[tuple[Any, ...], Any]]] = [(0.0, {})]
_STANDING: dict[tuple[Any, ...], _Asked] = {}
_PS: dict[str, float] = {"until": 0.0}


def _fetch(proc: Path, pid: int, what: str, limit: int, mine: bool) -> bytes:
    """The read itself. No link is followed, and nothing but a file is read: a test's own folder may hold a FIFO."""
    path = proc / str(pid) / what
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as stream:
        if mine:
            details = os.fstat(stream.fileno())
            if not stat.S_ISREG(details.st_mode) or details.st_uid != os.getuid():
                raise OSError("it is not a file of this user's")
        return stream.read(limit)


def _answer(key: tuple[Any, ...], asked: _Asked) -> None:
    """On the thread: the read, and whoever waits is told."""
    try:
        asked.found = _fetch(Path(key[0]), *key[1:])
    except BaseException as exc:                              # noqa: BLE001 – whoever asked is given it
        asked.fault = exc
    with _LOCK:
        if _STANDING.get(key) is asked:
            del _STANDING[key]
    asked.done.set()


def _given(pid: int, what: str, found: bytes | BaseException | None) -> bytes:
    if isinstance(found, Unread):
        raise Unread(pid, what)
    if isinstance(found, OSError):
        raise OSError(*found.args) from found                 # its own object: two may have waited for one read
    if isinstance(found, BaseException):
        raise found
    return found or b""


def read(pid: int, what: str, *, limit: int = MOST, proc: Path = Path("/proc"), mine: bool = False, within: float | None = None) -> bytes:
    """`cmdline`, `environ` or `stat` of a process, up to `limit` bytes. `OSError` where there is none or it is not ours to
    read, `Unread` where it did not say."""
    if what not in STANDS:
        return _fetch(proc, pid, what, limit, mine)
    within, key = SECONDS if within is None else within, (str(proc), pid, what, limit, mine)
    if (held := _HELD.get()) and key in held:
        return _given(pid, what, held[key])
    with _LOCK:
        if _stands(key, within):
            raise Unread(pid, what)
        asked = _STANDING.get(key)
        fresh = asked is None
        if fresh:
            asked = _STANDING[key] = _Asked()
    if fresh:
        try:
            threading.Thread(target=_answer, args=(key, asked), daemon=True, name=f"reads-{pid}").start()
        except RuntimeError as exc:                           # no thread to be had: it was not asked
            with _LOCK:
                _STANDING.pop(key, None)
            asked.fault = Unread(pid, what)
            asked.done.set()
            raise asked.fault from exc
    if not asked.done.wait(max(0.0, asked.began + within - time.monotonic())):
        raise Unread(pid, what)
    return _given(pid, what, asked.fault or asked.found)


def _stands(key: tuple[Any, ...], within: float) -> bool:
    return any(k[:2] == key[:2] and time.monotonic() - one.began >= within for k, one in _STANDING.items())


@contextlib.contextmanager
def together(pids: Iterable[int], *, remembered: float = 0.0) -> Iterator[None]:
    """Within this the command lines of `pids` are read once, and all on ONE thread: a thread for each of twelve questions was nine
    tenths of what `owner.current` cost.

    `remembered`: an answer of the last so many seconds will do. `collab status` asks who runs it fifteen times. NOT FOR WHOEVER APPROVES
    SOMETHING BY IT, and never long: a process keeps its number when the shell that it was becomes the agent. A silence is not kept
    here; `_STANDING` knows of it for as long as it lasts."""
    keys = [("/proc", pid, "cmdline", MOST, False) for pid in dict.fromkeys(pids)]
    found = _HELD.get() or {}
    if not all(key in found for key in keys):                 # or asked already, by whoever asks this
        at, found = _LAST[0]
        if not (remembered and time.monotonic() - at < remembered and all(key in found for key in keys)):
            found = _all_of(keys)
            if not any(isinstance(found.get(key), Unread) for key in keys):
                _LAST[0] = time.monotonic(), found
    token = _HELD.set(found)
    try:
        yield
    finally:
        _HELD.reset(token)


def _all_of(keys: list[tuple[Any, ...]]) -> dict[tuple[Any, ...], Any]:
    """Of those after one that stands nothing is said here: whoever asks for one of them has it read by itself (`read`)."""
    with _LOCK:
        found: dict[tuple[Any, ...], Any] = {key: Unread(key[1]) for key in keys if _stands(key, SECONDS)}
    jobs, over = [(key, _Asked()) for key in keys if key not in found], threading.Event()

    def one_after_the_other() -> None:
        for key, asked in jobs:
            with _LOCK:
                asked.began, _STANDING[key] = time.monotonic(), asked
            _answer(key, asked)
        over.set()
    try:
        threading.Thread(target=one_after_the_other, daemon=True, name="reads-together").start()
    except RuntimeError:                                      # no thread to be had: they were not asked
        return {key: Unread(key[1]) for key in keys}
    # ONE WAIT FOR ALL, where all answer: to be woken for each was half of what was left of the cost.
    over.wait(SECONDS)
    for key, asked in jobs:
        if not asked.done.wait(max(0.0, asked.began + SECONDS - time.monotonic())):
            found[key] = Unread(key[1])
            break
        found[key] = asked.fault or asked.found
    return found


def words(pid: int) -> list[str]:
    """Its command line, a word each; [] for one that has none (a kernel thread, one that has ended and was not reaped)."""
    return [part.decode("utf-8", "replace") for part in read(pid, "cmdline").split(b"\0") if part]


def program(pid: int) -> str:
    """The file it runs. A link, and not its memory: this does not stand."""
    return os.readlink(f"/proc/{pid}/exe")


def ps(*arguments: str, within: float = PS_SECONDS, most: int = 64 * 1024, rests: bool = True) -> subprocess.CompletedProcess:
    """`ps`, where there is no `/proc`. `Unread` where it did not answer in time or would not stop: that is no answer about anybody.

    `rests`: False for a question about ONE process that decides whether it is signalled. Refused because another had not answered, its start
    time was «not known», that was read as «trust the number», and a stranger's was given out as our listener's."""
    from . import source_command
    if rests and time.monotonic() < _PS["until"]:
        raise Unread(0)
    try:
        return source_command.run("exec " + shlex.join(["ps", *arguments]), timeout=within, max_bytes=most)
    except subprocess.SubprocessError as exc:
        if rests:
            _PS["until"] = time.monotonic() + PS_RESTS
        raise Unread(0) from exc


def ps_rests() -> bool:
    """Has a `ps` just not answered? Then what is missing from a list is not known to be gone."""
    return time.monotonic() < _PS["until"]


__all__ = ["MOST", "PS_SECONDS", "SECONDS", "STANDS", "Unread", "program", "ps", "ps_rests", "read", "together", "words"]
