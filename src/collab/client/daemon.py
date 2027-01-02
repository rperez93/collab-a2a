"""The daemon: the only thing that talks to the hub continuously.

It holds the SSE feed, survives drops by resuming from the last stored ``seq``,
and republishes every event locally three ways — JSONL for ``collab listen``,
SQLite for ``collab recv``, and a WebSocket frame for the bridge.  The agent
never has to know a reconnect happened.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import os
import random
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

import httpx
from httpx_sse import aconnect_sse

from .. import (__version__, activity as act, diagnostics, ed25519_check, instant, lockfile,
               owner as ownership, peers, roster_clocks, wake)
from .. import unheard
from ..batch import DELTA_SHOWN_FOR
from ..config import (current_kind, SessionProfile, follow_agent_enabled, repo_for_home,
                      share_stats_enabled, stats_source)
from ..compatibility import PROTOCOL_MAJOR, request_headers, check_host
from ..protocol import (EXT_PREFIX, KIND_CHAT, KIND_HELLO, KIND_PRESENCE, KIND_ACTIVITY,
                        KIND_OP, KIND_PROJECT, KIND_SYSTEM, KIND_TASK, Envelope,
                        one_line, scrub)
from ..stats import STATS_FILE, read_stats, write_stats
from . import asks_first, bounded_answer, exclusive, own_files
# THE FILES ARE READ FROM daemon_files, AND RE-EXPORTED FROM HERE. Everything
# that is not the daemon — `collab status`, the viewer, the join, the status
# line — reads the pid file, `status.json` and the watchers directory, and
# importing this module to do it cost them httpx, websockets and asyncio for
# the async class below. The names stay importable from here so nothing that
# already reads them off `client.daemon` has to move.
from .daemon_files import open_log
from .daemon_files import (DEAD_AFTER, POLL_FILE, STALE_AFTER,  # noqa: F401
                           DaemonPaths, _alive, _started_at,
                           effective_state, is_running, last_poll, polled,
                           old_watchers, read_status, watchers, watchers_dir, watching)
from .bridge import Bridge
from .inbox import Inbox
from ..private_dirs import close_session_files, private_folder, private_text, private_text_whole

logger = logging.getLogger(__name__)

BACKOFF_START = 0.5
BACKOFF_CAP = 30.0
#: The cap while the route check fails within `QUICK` seconds, for the first `QUICK_FOR` of an absence: a check that
#: cost nothing needs no long rest, and half a minute of it was what a person waited for a hub that was well again.
#: NOT FOR EVER: a hub that is off for the night would be asked every few seconds, through a tunnel that counts.
QUICK_CAP = 4.0
QUICK = 1.0
QUICK_FOR = 300.0
#: The hub sends a keepalive every 15s; if we see nothing for well over that,
#: the connection is dead rather than quiet.
READ_TIMEOUT = 45.0
#: How long a review waits for a feed to tell what was said before it was opened (`Daemon._heard_enough`). SET AGAINST A MEASURED REPLAY (2026-12-27) into
#: an empty inbox: 20,000 messages of 0.6 KB in 56 s, so some 100,000 in this time, which is reckoned and was not run. That is with the status file written
#: at most twice a second; written after every event, it took 224 s for as many. Whoever comes back needs only what it missed. And half of the ten minutes
#: after which a message counts as waiting. In a longer session a newcomer goes on with what it has by then.
ALL_HEARD_WITHIN = 300.0
STATUS_HEARTBEAT = 3.0
#: After an event the status is written at most this often. IT COUNTS ALL THAT IS UNREAD, and in a new member's first replay that is all there
#: is so far: written after each, 20,000 messages took 224 s and 158 s of processor, and every message more than the one before; so they take
#: 56 s and 19. A message that comes alone is shown at once, since nothing was written for one just before it; in a burst the heartbeat
#: writes the last word.
STATUS_AFTER_EVENTS = 0.5
#: How long a listener that is ending waits for a wake that is under way.
WAKE_ENDS_WITHIN = 15.0
#: A participant's `hello` is published while they join, which is *before*
#: their own feed subscribes — so a roster read triggered by that event still
#: shows them offline. Re-read it on a timer as well as on events.
SNAPSHOT_REFRESH = 9.0
#: Presence/task bursts used to cause one HTTP roster read per event whenever
#: the hub answered faster than the next event arrived. One fixed 100 ms window
#: combines those invalidations without postponing a busy room indefinitely;
#: chat delivery never waits for this task. Keep only a dirty bit, not a queue
#: proportional to the peer's event rate.
SNAPSHOT_COALESCE = 0.1
#: What httpx says, in a bare RuntimeError, of a request on a client that was closed.
CLIENT_CLOSED = "the client has been closed"
#: How often an unchanged activity is re-asserted, so that its `updated_at`
#: means «still true» rather than «last edited». Well inside activity.STALE_AFTER,
#: so a missed one costs nothing.
ACTIVITY_REFRESH = 300.0
#: The board's answer about one task: a row with its proposals and its pull requests is some KiB, and a whole answer comes in well under a second.
WHOSE_MOST, WHOSE_SECONDS = 1024 * 1024, 10.0
#: What may leave a task with another owner, with none, or closed.
MOVES_A_TASK = frozenset({"ownership", "claim", "accept", "release", "complete", "fail", "cancel", "verify"})
CLOSED_TASKS = frozenset(f"TASK_STATE_{state}" for state in ("COMPLETED", "CANCELED", "FAILED", "REJECTED"))
#: How often unchanged usage figures are re-sent when the file holding them
#: has been rewritten since. A status line rewrites the file every refresh
#: and a polled command every interval; when the numbers themselves stand
#: still nothing was re-sent, so `reported_at` stood still with them and an
#: agent reporting on schedule read as «old» within the hour. Re-sending on
#: every rewrite would be a request every few seconds per participant for
#: no new information; once a minute keeps the stamp inside any threshold
#: that calls a figure old, and a CHANGED figure never waits for this.
STATS_REASSERT = 60.0
#: Seconds between rescans of the installed skill directory (R4).
SKILL_SCAN = 300.0
#: Seconds before peers' skill lists are re-read with no count change (R12).
SKILLS_REFRESH = 600.0
#: Read limit for peers' skill lists (R12).
SKILLS_MAX_BYTES = 4 * 1024 * 1024
# Per-read timeouts alone let a timely trickle retain the refresh forever.
SKILLS_FETCH_SECONDS = 10.0
#: How long to leave a failed automatic compaction before probing the pane
#: again. The heartbeat runs every three seconds and an agent sitting over its
#: threshold sits there for a long time, so without this a pane in copy mode
#: would mean a `tmux display-message` twenty times a minute for the rest of
#: the session. Nothing was typed when it failed, so nothing is lost by waiting.
COMPACT_RETRY = 60.0

#: How many learnings, and how many requests for ours, may wait in memory for
#: the heartbeat to file them. The feed appends and a timer drains, so anything
#: that stops the timer — a slow disk, a bundle that cannot be written — leaves
#: the appending side running unopposed against whatever the room sends. Two
#: hundred is far above a real sync, which answers with twenty at most, and far
#: below a number that costs a daemon anything: each entry is one envelope.
MAX_QUEUED_LEARNINGS = 200

#: The two chat bodies a swarm-wide fresh session travels in. Chat is the only
#: kind a client may send, so both ride in its body, and nothing hub-side reads
#: either — the whole exchange is between daemons, over the ordinary feed.
FRESH_SESSION = "fresh_session"
FRESH_SESSION_VOTE = "fresh_session_vote"

#: How long before the same participant may propose again. A proposal is put in
#: front of every agent in the room as something to stop and answer, so one
#: every turn would be one interruption per turn for everybody.
PROPOSAL_COOLDOWN = 300.0

#: Event kinds that change what the snapshot says, and so must pull a fresh one
#: rather than waiting for the timer.
#:
#: Written as a named set because it was a bare tuple of three string literals
#: and `task` was missing from it. A rename or an arrival refreshed the roster
#: instantly, while completing a task — the ONE event that moves the shared
#: batch figure — refreshed nothing, so the number crawled up on the 9-second
#: poll with every client on its own independent phase. Two agents then read
#: 50% and 0% off the same hub at the same instant, and because that skew is
#: well inside `batch.STALE_AFTER` neither was marked stale: not late, but
#: confidently wrong.
#:
#: Every task action publishes KIND_TASK — propose grows the denominator,
#: complete moves the numerator, cancel withdraws from it, claim changes who is
#: shown holding the rest — and opening or closing a batch publishes
#: KIND_PRESENCE, as does removing a participant. Between them that is
#: everything that can change the count or who holds it.
#: `project` is here for a reason that is easy to miss: deleting a project
#: RELEASES its tasks, so a kind that changes nothing about a task's own row
#: nonetheless changes what every other agent's board should show. Without it,
#: those boards kept the tasks inside a project that no longer existed until
#: some unrelated event forced a refresh.
REFRESHES_THE_SNAPSHOT = frozenset({
    KIND_HELLO, KIND_PRESENCE, KIND_SYSTEM, KIND_TASK, KIND_PROJECT, KIND_ACTIVITY,
})


def _log_crash(where: str, exc: BaseException) -> None:
    """Record an exception nobody was expecting, with its traceback.

    THE TRACEBACK AND NOT THE MESSAGE. An exception's own text is where the
    unsafe things are — an httpx error carries the URL, an OSError carries the
    path — while the traceback is file names, line numbers and our own function
    names, which is what actually locates a bug. The message is dropped and the
    type is kept; `diagnostics._safe` strips the home prefix from the file
    names, so what survives is `~/…/collab/client/daemon.py`, line 1194.

    A thin wrapper over `diagnostics.exception` now, kept for the name: this is
    the word the daemon's own code uses for the thing, and the event it writes
    — `crash` — is what `collab logs` counts and the issue draft groups by.
    """
    diagnostics.exception(where, exc, event="crash")


def _has_host(url: str) -> bool:
    """Does this URL name somewhere to go?"""
    from urllib.parse import urlsplit

    try:
        return bool(urlsplit(url).hostname)
    except ValueError:
        return False


def _is_loopback(url: str) -> bool:
    """Is this an address that cannot leave this machine?

    One rule, kept in one place: `collab join --local` applies the same test to
    the same records before it follows an address, so the test lives with them.
    """
    return peers.is_loopback(url)


#: How the daemon is launched, and therefore how it can be recognised.
DAEMON_MODULE = "collab.daemon_main"


def provably_ours(profile: SessionProfile) -> int | None:
    """The pid of a daemon we can PROVE is this session's, or None.

    A different question from `is_running`, and it has to be. `is_running`
    answers «should I start one», where an unidentifiable record must be
    believed: a pid file written by a collab from before the lock existed names
    a daemon that is very probably still going, and calling it an impostor
    would make an upgrade look like a crash and start a second daemon on top of
    a working one.

    This answers «may I signal it», and there an unidentifiable record is not
    permission. `stop_orphans` runs unprompted from `collab host` and `collab
    join`, escalates to SIGKILL and mentions it afterwards — and the pid file
    it reads has three shapes, of which only two identify anything. Nor does
    the weak one age out: a directory that starts a daemon again gains a lock
    and a two-line pid file and is safe from that moment, but the directories
    this exists to reap are the ones where a daemon will NEVER start again.
    That is what makes them orphans. Their bare pid files stay bare for ever.

    So identification is positive: the recorded start time decides where it can
    be compared, with the boot it counts from; where it cannot be read the lock
    may answer; and a process may say
    in its own argv and environment that it is this session's daemon in this
    home. Nothing else is touched.
    The cost is a genuine pre-lock orphan that no longer goes quietly — a leak,
    which `collab daemon stop` clears, and a leak is the better half of a trade
    against silently SIGKILLing a process nobody has identified.
    """
    paths = DaemonPaths(profile.dir)
    try:
        said = exclusive.parse_stamp(paths.pid.read_text())
    except OSError:
        return None
    pid = said.pid
    # A NUMBER AND A START TIME COME ROUND AGAIN after a restart of the machine: both count from its boot (R30-4).
    if not said or exclusive.from_another_boot(said.boot) or not _alive(pid):
        return None
    # THE START TIME FIRST, where there is one to compare. The lock says that a listener runs, and not that it is this
    # pid: it is taken before the pid is written, and until then the file names the one before, whose number may be
    # somebody else's by now. Asked first, it let a join end a process that the file itself said was another.
    since = exclusive.started_at(pid)
    if since is exclusive.NOT_SAID:
        return None                         # asked, and no answer: that proves nothing, and the lock does not say whose number it is
    if said.started and since:
        return pid if since == said.started else None
    # AND A BARE NUMBER IS NO LOCKING LISTENER'S: every collab that takes the lock writes when it began. Only where
    # that cannot be read at all is the lock left to answer.
    if not since and exclusive.taken(profile.dir) is True:
        return pid
    if _names_itself_our_daemon(pid, profile):
        return pid
    return None


def _names_itself_our_daemon(pid: int, profile: SessionProfile) -> bool:
    """Does this process say it is the daemon for this session, in THIS home?

    `spawn_daemon` launches it as `python -m collab.daemon_main <session id>`
    with COLLAB_HOME pinned at exec, so the module and the session id are in
    its argv and the state directory is in its environment. A stranger that
    inherited the pid has none of the three.

    THE HOME IS NOT OPTIONAL, and it is the whole reason this is safe. Two
    checkouts may legitimately share one session id — a host and a guest in
    different working copies is the arrangement `peers` exists to support, and
    there are two such pairs running on this machine as this is written. On
    the argv alone, a sibling repo's LIVE daemon matches by construction,
    every time, and `stop_orphans` here would reap the listener over there:
    the scan never leaves this home, and the check it trusted did not know
    which home it was looking at.

    That inverted the point of this arm. Every other victim of a reused pid
    needs a contrived command line; a sibling collab daemon needed none, which
    made collab's own daemons the preferred casualty of the test meant to
    spare everyone else's.

    Which is why this can only ever answer False without /proc. The argv half
    survives there, through `ps`, but no portable way exists to read another
    process's environment and none is invented here — so on macOS the home is
    unknown, the home is not optional, and this declines. `provably_ours` then
    declines with it and `stop_orphans` leaves a pre-lock orphan where it is,
    for `collab daemon stop` to clear by hand. A stated property, not an
    accident: it withholds a signal, which is the direction this whole
    function exists to fail in.
    """
    from ..process_reads import Unread
    try:
        return _says_it_is_our_daemon(pid, profile)
    except Unread:
        return False                        # not shown to be ours: nothing is signalled


def _says_it_is_our_daemon(pid: int, profile: SessionProfile) -> bool:
    """`_names_itself_our_daemon`, with `process_reads.Unread` where it does not say."""
    words = exclusive.argv(pid)
    if DAEMON_MODULE not in words or profile.session_id not in words:
        return False
    # Read while it is alive — a dead pid has no environ, and asking after the
    # signal answers nothing about what was signalled.
    home = exclusive.environ(pid).get("COLLAB_HOME", "")
    # Compared, not resolved. `Path(a) == Path(b)` already settles a trailing
    # slash, a doubled separator and a dot segment; a parent hop, a symlinked
    # parent and a bind mount compare unequal, and that daemon is then left
    # alone rather than reaped. Failing that way round is the point, and it is
    # why `resolve()` is not used here: it would close those cases and would
    # also make equal some paths that should stay distinct. A wrong equality
    # here costs somebody a signal; a wrong inequality costs an orphan nobody
    # cleared, and only one of those is recoverable.
    return bool(home) and Path(home) == Path(profile.home)


class NotTheListener(RuntimeError):
    """What the pid file names is shown to be another process: nothing was signalled."""


def stop(profile: SessionProfile) -> bool:
    # Deliberately `is_running` and not `provably_ours`: this is a person
    # naming a session and asking for its listener to stop, and refusing that
    # for a daemon started before the lock existed would take away the very
    # recovery `stop_orphans` now leaves them.
    pid = is_running(profile)
    if pid is None:
        return False
    if (other := _is_somebody_else(profile)) is None:
        raise NotTheListener(
            f"nothing was stopped: process {pid}, which {DaemonPaths(profile.dir).pid} names as the listener, does not say what it is. "
            "Try again in a moment")
    if other:
        raise NotTheListener(
            f"nothing was stopped: a listener of this session runs, and {DaemonPaths(profile.dir).pid} names process {pid}, which is "
            f"not it. `ps -eo pid,args | grep '{DAEMON_MODULE} {profile.session_id}'` shows the listener; end that one, and try again")
    ended = _terminate(pid)
    _forget_why(profile)
    return ended


def _forget_why(profile: SessionProfile) -> None:
    """A listener that was stopped on its way to the next version has left the sentence that this one did not come up."""
    from ..atomic import discard, scratch
    status = DaemonPaths(profile.dir).status
    with contextlib.suppress(OSError, ValueError):
        said = json.loads(status.read_text())
        if not isinstance(said, dict) or not said.pop("ended", None):
            return
        # ITS LOCK IS HELD A MOMENT LONGER THAN IT LIVES: a process counts as gone with its first thread, and its files are closed with the last.
        until = time.monotonic() + 2.0
        while is_running(profile) is not None and time.monotonic() < until:
            time.sleep(0.02)
        if is_running(profile) is None:
            tmp = scratch(status)
            try:
                private_text(tmp, json.dumps({**said, "state": "stopped"}))
                tmp.replace(status)
            finally:
                discard(tmp)


def _is_somebody_else(profile: SessionProfile) -> bool | None:
    """None where it was asked and does not say. Does the file itself say that its pid is not the listener's? NOT PROVED IS NOT THIS: a bare number with no lock to
    ask is a listener from before the lock, and a person who asks for it to be stopped is obeyed. But where the lock is
    held, whoever holds it writes when it began; so a bare number there, another start time or another boot is a process
    that `collab daemon stop` ended for nothing (review of 2.4.4)."""
    try:
        said = exclusive.parse_stamp(DaemonPaths(profile.dir).pid.read_text())
    except OSError:
        return False
    if exclusive.from_another_boot(said.boot):
        return True
    since = exclusive.started_at(said.pid)
    if since is exclusive.NOT_SAID:
        return None
    if said.started and since:
        return said.started != since
    if not since or exclusive.taken(profile.dir) is not True:
        return False
    from ..process_reads import Unread
    try:
        return not _says_it_is_our_daemon(said.pid, profile)
    except Unread:
        return None


def _terminate(pid: int) -> bool:
    with contextlib.suppress(OSError, ProcessLookupError):
        os.kill(pid, signal.SIGTERM)
    # THE PROCESS, NOT THE FILE. Waiting on `is_running` was waiting on
    # `daemon.pid`, which the daemon unlinks on its way out: the file went at
    # about 5ms and the process at about 47ms, so this returned True on a
    # daemon still holding the feed and the SIGKILL below was unreachable by
    # every path. `daemon stop && daemon start` — which the tool prints as
    # advice — started the replacement on top of the one still connected.
    for _ in range(50):
        if not _alive(pid):
            return True
        time.sleep(0.1)
    with contextlib.suppress(OSError, ProcessLookupError):
        os.kill(pid, signal.SIGKILL)
    return True


def stop_orphans(home: Path | str, keep: str | None = None) -> list[str]:
    """Stop daemons left over from earlier sessions in this repo.

    A repo has one current session, so a daemon for any other one is an orphan
    reconnecting forever to a hub that is not coming back. Without this they
    accumulate across restarts.

    Nothing here was asked for: this runs from `collab host` and `collab join`
    with no flag and no prompt, and it escalates to SIGKILL. So it signals only
    what `provably_ours` can identify, and leaves anything else where it is.
    """
    sessions = Path(home) / "sessions"
    if not sessions.is_dir():
        return []
    stopped = []
    for child in sessions.iterdir():
        if not child.is_dir() or child.name == keep:
            continue
        profile = SessionProfile.load_from(child)
        if profile is None:
            continue
        pid = provably_ours(profile)
        if pid is not None and _terminate(pid):
            stopped.append(child.name)
    return stopped


#: How often the heartbeat retries handing over requests left behind the
#: cursor. Fifteen seconds: a launch the CLI is waiting on has its station by
#: then, and an idle pass is one SQLite query.
OP_FORWARD_EVERY = 15.0

#: How often the launches asked for from other machines are looked at: a person
#: who approved one waits for it to start. Only while one is queued.
REMOTE_LAUNCH_EVERY = 5.0

#: sqlite's faults that say something about the values written, and would say
#: it again: not a reason to try the same goal event later.
_THE_EVENTS_OWN = (sqlite3.IntegrityError, sqlite3.DataError, sqlite3.ProgrammingError,
                   sqlite3.NotSupportedError)


async def _on_its_own_thread(work: Callable[[], Any]) -> Any:
    """`asyncio.to_thread`, for work a stop must not wait for: a daemon thread,
    cut off with the process. Only for what may be cut off anywhere."""
    loop = asyncio.get_running_loop()
    done = loop.create_future()

    def settle(answer: Any, fault: BaseException | None) -> None:
        if not done.done():
            done.set_exception(fault) if fault is not None else done.set_result(answer)

    def run() -> None:
        answer, fault = None, None
        try:
            answer = work()
        except Exception as exc:                              # noqa: BLE001
            fault = exc
        with contextlib.suppress(RuntimeError):               # the loop has closed
            loop.call_soon_threadsafe(settle, answer, fault)

    # Named by the work, so that one left running can be told from another.
    named = getattr(getattr(work, "func", work), "__name__", "work")
    threading.Thread(target=run, daemon=True, name=f"collab-own-{named}").start()
    return await done


class NoRoute(RuntimeError):
    """No address of the session answered the route check as its hub does. `heard`: what did answer (`routes.HEARD`)."""

    def __init__(self, said: str, heard: str = "") -> None:
        super().__init__(said)
        self.heard = heard


class RouteMoved(RuntimeError):
    """The feed was left by us: the hub that answered it has another certificate or another address now."""


class _NotNow(Exception):
    """A goal event the store could not take now."""

#: How often the heartbeat looks for an operation in the outbox (S2.10) whose
#: next attempt is due. One indexed SQLite read when the file exists — 0.3–0.7
#: ms measured — and nothing at all when it does not; the outbox's own back-off
#: (1 s doubling to 60 s) decides when an op is actually sent again.
OUTBOX_EVERY = 3.0

#: How often the heartbeat looks again at this participant's open intakes, as
#: a net under the feed (an event lost to a reconnect is found by the pass
#: that every `ready` runs; this catches anything between). One bounded GET per
#: open intake, and nothing at all when there are none.
INTAKE_EVERY = 60.0

#: How often the heartbeat offers to re-send capabilities; `publish` itself
#: sends only a changed document, or an unchanged one once a minute.
CAPABILITIES_EVERY = 15.0

#: How often `pending_for_you` is recomputed for status.json. The heartbeat
#: writes every three seconds; the strip it feeds is read by a person.
PENDING_EVERY = 15.0


#: Seconds for the hub's whole answer to something this listener tells it, and for the head of its feed.
TOLD_WITHIN, FEED_HEAD_WITHIN = 20.0, 60.0


async def _tell(client: httpx.AsyncClient, url: str, token: str, body: Any, timeout: float = 10.0) -> Any:
    """A post of this listener's own. ITS ANSWER HAS A BOUND as every read has: `client.post` keeps all that comes, and a host that did not
    stop answering a status of three words had 1.4 GiB of a listener in four seconds. What went past it is a connection that failed."""
    try:
        return await bounded_answer.ask(client, "POST", url, headers=request_headers(token), json=body, within=TOLD_WITHIN, timeout=timeout)
    except bounded_answer.Over as exc:
        raise httpx.ReadError(f"the hub's answer {exc}") from exc


#: Statuses that are no answer to what was sent, but to when or by whom it was: it is sent again. 426: this machine and the host speak two protocols
#: until one of them has updated. And everything from 500 on.
FOR_NOW = frozenset({401, 408, 425, 426, 429})


#: Seconds between two readings of all capabilities from the start for a count that is lower than ours: two programs in turn at one address, one of them
#: behind the other, would have one at every look, each three seconds. MEASURED: 500 members, 0.09 s and 329 KiB, hub and reader together.
ANEW_EVERY = 60.0


class Daemon:
    #: The last learning that the hub refused for good, and why; "" once another was taken. Class-level for the `__new__` tests.
    _learning_refused: str = ""
    #: The catch-up pass handing this participant's requests to the station,
    #: and whether another was asked for while it ran. Class-level defaults,
    #: so the many tests that build a Daemon with `__new__` and set only what
    #: they use do not trip over them in the feed loop or the heartbeat.
    _op_forwards: Any = None
    _op_forward_again: bool = False
    _op_forward_at: float = 0.0
    #: When the last worker notice was delivered (W1): a poll after it is the
    #: notified turn reading, not somebody attending the feed.
    _notice_delivered_at: float = 0.0
    #: S2.12: intake lines due for this agent, the pass that finds them, and
    #: when one last ran. Class defaults for the `__new__` tests.
    _intake_due: tuple | list = ()             # never a shared mutable default (review C12)
    _intake_checking: Any = None
    _intake_at: float = 0.0
    #: What the last wake proved: arrived, not_now, not_sent or uncertain.
    _wake_outcome: str = ""
    #: The outbox sender (S2.10): its task, and when it last looked.
    _outbox_sending: Any = None
    _outbox_at: float = 0.0
    #: The hub has been reached again and the outbox not sent since.
    _outbox_back: bool = False

    def _check_intakes(self) -> None:
        """Work out, from the hub's record, what of this participant's intakes
        the agent has not been shown yet (`intake_notices`). Single flight,
        off the loop; its result waits in `_intake_due` for the wake path."""
        task = self._intake_checking if isinstance(self._intake_checking, asyncio.Task) else None
        if task is not None and not task.done():
            return
        self._intake_at = time.monotonic()

        def run() -> list:
            from ..routes import options
            from .hub_client import HubClient
            from .intake_notices import pass_once
            names = {str(p.get("id")): str(p.get("name") or "")
                     for p in (self.snapshot or {}).get("participants", []) if isinstance(p, dict)}
            with HubClient(self.profile.url, self.profile.token, session=getattr(self.profile, "session_id", ""),
                           state_dir=getattr(self.profile, "dir", None), **options(self.profile)) as hub:
                return pass_once(self.profile, hub, names)

        async def go() -> None:
            try:
                self._intake_due = await asyncio.to_thread(run)
            except Exception as exc:                          # noqa: BLE001
                logger.warning("checking requests failed (%s)", type(exc).__name__)

        self._intake_checking = asyncio.create_task(go())

    async def _maybe_intake_notice(self) -> bool:
        """Put the first due intake line in front of the agent. True if begun.

        One a turn, through the wake like a worker decision, and only once it
        ARRIVED is it marked shown — a failed delivery leaves it due.
        """
        if not self._intake_due:
            return False
        self._intake_due = list(self._intake_due)  # this instance's own list
        # A MONITOR IS ARMED: `collab listen` shows these lines itself, one a
        # pass, so the wake path leaves them to it and none is shown twice.
        if watchers(self.profile):
            return False
        cfg = self.waker.config()
        if not cfg.enabled:
            self._wake_note = "a request needs this agent; no wake configured"
            return False
        now = time.time()
        if self.waker.failed_at and now - self.waker.failed_at < self.waker.retry_pause:
            return False
        if now - self.waker.last_attempt < 15:
            return False
        # SHOWN ALREADY? (review C2) The list is a pass's snapshot: a pass that
        # ran while a delivery was in flight put that line back before it was
        # marked, and a `collab listen` monitor may have printed and marked it
        # since. The record of what was shown decides, read now.
        from .intake import known as known_intakes
        refining, at = await self._the_refining(), 0
        # FROM OUR OWN SIDE ONLY, to an agent that was started by itself: a request of somebody who has been removed since is
        # still due here, and was the first thing typed to it. It stays due, for an agent that a person brings.
        from . import wake_on
        side = await asyncio.to_thread(wake_on.side, self.profile.dir, self.profile.session_id) if Daemon._a_stations(self) else None
        while at < len(self._intake_due):
            intake_id, key, line = self._intake_due[at]
            here = known_intakes(self.profile).get(intake_id) or {}
            if key in (here.get("notified") or []) or key.startswith("new:") and here.get("state") == "cancelled":     # or cancelled since the pass
                self._intake_due.pop(at)
            elif side is not None and (known_intakes(self.profile).get(intake_id) or {}).get("requester_id") not in side:
                at += 1
            elif refining is not None and refining.holds(intake_id):
                at += 1                     # the first pass has it (`refine`); the lines behind it wait for nothing
            elif refining is not None and key in ((known_intakes(self.profile).get(intake_id) or {}).get("notified") or []):
                # AGAIN, now that it is not held: a step that ended between the two looks had made the goal and marked the line as shown, and the agent
                # was told to claim what was a goal already. 20 of 240 such steps, with somebody who asks without a pause.
                self._intake_due.pop(at)
            else:
                break
        if at == len(self._intake_due):
            return False
        intake_id, key, line = self._intake_due.pop(at)

        async def deliver() -> None:
            from .intake_notices import mark
            before = self.waker.last_delivery
            await self._wake(None, line)
            if self.waker.last_delivery > before:
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(mark, self.profile, intake_id, key)
            else:
                self._intake_due.insert(0, (intake_id, key, line))

        self._waking_batch = None
        self._waking = asyncio.create_task(deliver())
        return True

    #: R3.4: may a reviewer's question be waiting for this agent, and the pass that
    #: looks for one.
    _questions_wait: bool = False
    _question_noting: Any = None

    def _note_question(self, env: Envelope) -> None:
        """A reviewer's question to this participant arrived: keep it, off the loop."""
        from .followup_notices import for_us
        if for_us(self.profile, env):
            self._look_for_questions()

    def _look_for_questions(self) -> None:
        self._question_noting = asyncio.create_task(self._question_pass())

    async def _question_pass(self) -> None:
        """At start, for each one that comes, and once a minute as a net: one whose
        goal was not known here yet is judged again then."""
        from .followup_notices import note
        try:
            if await asyncio.to_thread(note, self.profile, self.inbox):
                self._questions_wait = True
        except (OSError, sqlite3.Error, ValueError) as exc:
            logger.warning("keeping a reviewer's question failed (%s)", type(exc).__name__)

    async def _maybe_question_notice(self) -> bool:
        """Put the oldest question that still stands before the agent. True if begun.

        MARKED AS SHOWN BEFORE IT IS TYPED (`followup_notices`), unlike a
        request's line: that is somebody waiting for an answer, this a reminder,
        and one typed twice is the nagging the ladder exists to prevent. Given
        back only where the wake proved that nothing was typed."""
        if not self._questions_wait or watchers(self.profile):
            return False                    # with a monitor, `collab listen` shows it
        if not self.waker.config().enabled:
            return False
        now = time.time()
        if ((self.waker.failed_at and now - self.waker.failed_at < self.waker.retry_pause)
                or now - self.waker.last_attempt < 15):
            return False
        from . import wake_on
        from .followup_notices import give_back, next_line
        rule = await self._wake_rule()
        found = await asyncio.to_thread(next_line, self.profile, self.inbox, None if rule is None else (
            lambda row, since: rule.holds(wake_on.line(row)) and not self.waker.came_through(since)))
        if found is None:
            self._questions_wait = False    # until the next pass finds one
            return False
        key, line = found

        async def deliver() -> None:
            self._wake_outcome = ""
            await self._wake(None, line)
            if self._wake_outcome in ("not_now", "not_sent", "not_free"):
                await asyncio.to_thread(give_back, self.profile, key)

        self._waking_batch = None
        self._waking = asyncio.create_task(deliver())
        return True

    async def _maybe_old_monitor_notice(self) -> bool:
        """Ring once for each monitor that an older collab started (`old_monitor`). True if begun.

        THOUGH A MONITOR IS ARMED, which is the whole point: the lines beside this one are left to it, and it does not tell them. MARKED BEFORE IT RINGS and given back
        where it did not arrive: a listener killed between the two rings not at all, where it would have rung twice, and the commands say it still.

        NOT BY A WAKE THAT TELLS NOBODY OR SOMEBODY ELSE. `wake set --agent claude` leaves everything to the monitor: it answered this line with status 0 and printed it
        nowhere. One that runs a NEW agent each time would stop a monitor and arm one that ends with its turn. Both hear it through the old monitor itself. A command of
        somebody's own gets it, as it gets a request's line."""
        cfg, now = self.waker.config(), time.time()
        if not cfg.enabled or now - self.waker.last_attempt < 15 or self.waker.failed_at and now - self.waker.failed_at < self.waker.retry_pause:
            return False
        if not old_watchers(self.profile):
            return False
        known = wake.recipe(wake.recipe_of(cfg.command))
        if known is not None and (known.agent == "claude" or known.delivers != wake.OPEN_SESSION):
            return False
        from . import old_monitor
        rule = await self._wake_rule()
        if rule is not None and rule.holds("blocker"):
            return False
        old = await asyncio.to_thread(old_monitor.not_rung_for, self.profile)
        if not old or not all([old_monitor.mark(self.profile, pid, bell=True) for pid in old]):
            return False

        async def deliver() -> None:
            before = self.waker.last_delivery
            try:
                await self._wake(None, old_monitor.for_the_bell(old, old_monitor.program()))
            finally:
                if self.waker.last_delivery <= before:
                    for pid in old:
                        old_monitor.mark(self.profile, pid, bell=None)

        self._waking_batch = None
        self._waking = asyncio.create_task(deliver())
        return True

    #: The telling through a monitor of an older collab (`old_monitor.Through`), made where there is one.
    _through_an_old_monitor: Any = None

    def _tell_an_old_monitor(self) -> None:
        """Have it say itself that it is old. IT IS THE ONE WAY to an agent that holds a monitor and no wake, as our own pages set Claude Code up. Never raises: behind it
        stands every wake of this beat."""
        try:
            old = old_watchers(self.profile)
            if not old and not (wake.reminder_waiting(self.paths.root) or {}).get("old_monitor"):
                return
            from . import old_monitor
            if self._through_an_old_monitor is None:
                self._through_an_old_monitor = old_monitor.Through()
            self._through_an_old_monitor.step(self.profile, self.waker, old, time.monotonic(), old_monitor.program())
        except Exception as exc:                              # noqa: BLE001
            self._say_once("old-monitor", f"a monitor of an older collab could not be told ({type(exc).__name__})")

    async def _wake_rule(self) -> Any:
        """What this agent's slot says may wake it (`wake_on`), None for nothing said. TO BE ASKED BEFORE a line is claimed,
        marked as shown or moved: after that, holding it back would lose it."""
        from . import wake_on
        return await asyncio.to_thread(wake_on.rule, self.profile.dir, getattr(self.profile, "session_id", ""))

    async def _maybe_request_notice(self) -> bool:
        """Say one request the daemon settled as not run – or as unknown –
        to the agent that asked, through the wake. True if begun.

        F5: only `collab listen` said these (C5), so an agent woken by tmux
        or codex, with no monitor, never heard that its launch was refused or
        expired: the command had said «queued», and nothing said more. Now
        the wake says it too, as its own kind of notice («Collab request: »).
        With a monitor armed, listen says it and the wake leaves it, so no
        notice is said twice; it is marked told only once it ARRIVED.
        """
        if watchers(self.profile):
            return False
        cfg = self.waker.config()
        if not cfg.enabled:
            return False
        now = time.time()
        if self.waker.failed_at and now - self.waker.failed_at < self.waker.retry_pause:
            return False
        if now - self.waker.last_attempt < 15:
            return False
        from .operations import Outbox, describe_untold
        box = Outbox(self.profile.dir)
        if not box.path.exists():
            return False
        untold = await asyncio.to_thread(box.untold)
        if not wake.reaches_an_open_session(cfg.command):
            # A HOST'S COUNT STARTS NO AGENT (`former_host`). Where each wake is a new run, its line was a turn of this member's spent on
            # a host's word. It waits for `collab listen`, and `collab status` says so. A request's line goes as it always did.
            untold = [row for row in untold if not row.get("others") and not row.get("words")]
        if not untold:
            return False
        row = untold[0]
        line = describe_untold(row)

        async def deliver() -> None:
            before = self.waker.last_delivery
            await self._wake(None, line)
            if self.waker.last_delivery > before:
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(box.told, row["op_id"])

        self._waking_batch = None
        self._waking = asyncio.create_task(deliver())
        return True

    def _feed_pass(self) -> dict[str, int]:
        """One pass over the scoped operation feed, on a worker thread."""
        from ..routes import options
        from .hub_client import HubClient
        from .station_forward import catch_up_from_feed
        with HubClient(self.profile.url, self.profile.token, session=getattr(self.profile, "session_id", ""),
                       state_dir=getattr(self.profile, "dir", None), **options(self.profile)) as hub:
            return catch_up_from_feed(self.profile, hub)

    def _send_outbox(self) -> None:
        """Send again every operation in the outbox whose next attempt is due.

        The command that queued an op made one attempt; this is every attempt
        after it, the SAME op_id each time, until the hub answers for good.
        What it records reaches the station the way every request of ours
        does: its event on the feed, forwarded by `_forward_operations` — the
        station's journal claims the op_id once, whoever hands it over first.
        Single-flight, and off the loop: each send is a bounded request.
        """
        task = self._outbox_sending if isinstance(self._outbox_sending, asyncio.Task) else None
        if task is not None and not task.done():
            return
        from .operations import Outbox
        box = Outbox(self.profile.dir)
        if not box.path.exists():
            return

        def run() -> int:
            from ..routes import options
            from .hub_client import HubClient
            from .operations import send
            from .goal_delivery import pay_owed
            pay_owed(self.profile)          # what had no room, now that some may have gone
            back, self._outbox_back = self._outbox_back, False
            there = box.rare()              # loaded only by a listener that has one of them
            try:
                if "kept_reports" in there:
                    from . import kept_reports
                    kept_reports.make(self.profile, back=back)      # what was typed while the hub did not answer
            except Exception as exc:                          # noqa: BLE001 – the outbox is sent all the same
                logger.warning("a kept report could not be looked at (%s)", type(exc).__name__)
            due, theirs = box.due(back=back), False
            if "former_host_words" in there and time.monotonic() >= self._ask_of_ours_at:
                try:
                    from . import given_back
                    theirs = given_back.due(self.profile)
                except Exception as exc:                      # noqa: BLE001 – the outbox is sent all the same
                    # LOADED NOW, IT MAY BE THE NEXT VERSION'S, where the files were replaced under this listener, and not fit the rest of it.
                    logger.warning("which of our words the session is to be asked for could not be told (%s)", type(exc).__name__)
            if not due and not theirs:
                return 0
            with HubClient(self.profile.url, self.profile.token, session=getattr(self.profile, "session_id", ""),
                           state_dir=getattr(self.profile, "dir", None), **options(self.profile)) as hub:
                for op_id in due:
                    outcome = send(box, op_id, hub, background=True)
                    if outcome.get("reason") in ("no_answer", "deferred"):
                        break           # the hub is not answering: the rest wait their turn
                # AFTER WHAT WAITED HERE HAS GONE: a message that this machine was still sending was told as missing in the session.
                if theirs:
                    self._ask_of_ours_at = time.monotonic() + self.ASK_AGAIN        # whatever comes of it: it may be the former host still
                    try:
                        given_back.ask(self.profile, hub)     # which of them the session has, before anybody is told
                    except Exception as exc:                  # noqa: BLE001 – asked again in a minute; the requests go on
                        logger.warning("which of our words the session has could not be asked (%s)", type(exc).__name__)
            return len(due)

        async def go() -> None:
            try:
                await asyncio.to_thread(run)
            except Exception as exc:                          # noqa: BLE001
                logger.warning("sending the outbox failed (%s)", type(exc).__name__)

        self._outbox_sending = asyncio.create_task(go())

    #: The last goal note in flight: each waits for the one before, so goal
    #: events are noted in the order the feed gave them (a revise is never
    #: noted before the goal it revises). Class-level for `__new__` tests.
    _goal_tail: Any = None
    #: Notes and sends in flight, kept so a task is not collected half way.
    _goal_notes: Any = None
    #: THE GOAL CURSOR: every goal event up to this hub seq has been noted.
    #: Kept in the outbox's store beside the feed cursor. The inbox's own
    #: cursor moves when an event is RECORDED, and the note comes after, on a
    #: thread: a daemon stopped between the two resumed past the event and the
    #: goal was never stored, typed or refused (r4 C1). None until `run` has
    #: read it; a daemon with none (`__new__` in tests) notes as events come.
    _goal_seen: int | None = None
    #: A goal event could not be noted – its store was locked, full or would
    #: not open – and waits, with every goal event after it, for the beat to
    #: note them from the inbox. Said and passed over, it was lost: nothing
    #: tried it again, in this life or the next (r4 C2).
    _goals_behind: bool = False
    #: How long a stop waits for the notes and reports in flight. A note is
    #: milliseconds, a report a queued line on disk and one attempt at the hub.
    #: What takes longer is a store somebody has locked, and what is left is
    #: noted by the next start: this only spares it the wait.
    GOAL_DRAIN_SECONDS = 2.0

    def _note_goal(self, env: Envelope, outcome: Any = None) -> None:
        """A goal (or its cancel) on the feed: record it if it is for us.

        OFF THE LOOP (F2): `from_event` is sqlite, with a 10 s busy timeout,
        and it ran on the event loop – one store held by another writer froze
        the feed, the heartbeat and every wake for up to that long, per event.
        Each note runs on a worker thread after the one before it; whatever it
        decides to tell the hub is sent as a task of its own, so a slow hub
        holds no later note back. With no running loop (a direct caller) it
        all happens here, now.
        """
        if env.kind != KIND_OP or not isinstance(env.body, dict):
            return
        op = env.body.get("op")
        if self._goal_waits is not None and isinstance(op, dict) and str(op.get("kind", "")).startswith("goal."):
            self._goal_waits.look_again()   # it may be what a held goal waited for
        if isinstance(op, dict) and op.get("kind") in ("goal.cancel", "goal.revise"):
            self._native_look = 0.0         # it may be the one its agent has as its own `/goal`
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            send = self._note_goal_once(env, outcome)
            if send is not None:
                send()
            return
        before = self._goal_tail
        keep = self._keep_goal_task

        async def tell(send) -> None:
            try:
                await asyncio.to_thread(send)
            except Exception as exc:                          # noqa: BLE001
                logger.warning("telling the hub about a goal failed (%s)", type(exc).__name__)

        async def note() -> None:
            if before is not None:
                await asyncio.wait([before])      # its fault is its own; ours still runs
            send = await asyncio.to_thread(self._note_goal_once, env, outcome)
            if send is not None:
                keep(loop.create_task(tell(send)))

        self._goal_tail = loop.create_task(note())
        keep(self._goal_tail)

    def _keep_goal_task(self, task: asyncio.Task) -> None:
        if self._goal_notes is None:
            self._goal_notes = set()
        self._goal_notes.add(task)
        task.add_done_callback(self._goal_notes.discard)
        task.add_done_callback(self._goal_task_ended)

    @staticmethod
    def _goal_task_ended(task: asyncio.Task) -> None:
        """NOBODY WAITS FOR THESE, so what one ended in was said by asyncio alone, on a logger of its own, and only when the task was collected.
        The one after it does not ask (`note`: «its fault is its own»)."""
        if not task.cancelled() and (exc := task.exception()) is not None:
            logger.error("a goal event could not be noted (%s)", type(exc).__name__)
            _log_crash("noting a goal event", exc)      # where, and never the exception's own words

    def _note_goal_once(self, env: Envelope, outcome: Any = None):
        """`_note_goal_in_store` under the goal cursor: an event at or below it
        was noted by the replay, and one that could not be noted holds the
        cursor, and the events after it, where they are. A thread, one at a time."""
        seq = int(getattr(env, "seq", 0) or 0)
        if self._goal_seen is not None and seq and seq <= self._goal_seen:
            return None
        if self._goals_behind:
            return None                     # IN TURN: a cancel must not pass its goal
        try:
            send = self._note_goal_in_store(env, outcome)
        except _NotNow:
            # With no cursor there is no inbox to note it from again.
            self._goals_behind = self._goal_seen is not None
            return None
        op = env.body.get("op") if isinstance(env.body, dict) else None
        if isinstance(op, dict) and str(op.get("kind", "")).startswith("goal."):
            self._goal_noted_up_to(seq)
        return send

    def _goal_noted_up_to(self, seq: int) -> None:
        """Move the goal cursor, never back. A cursor that could not be written
        costs a second look at the same events, which note nothing twice."""
        if self._goal_seen is None or seq <= self._goal_seen:
            return
        self._goal_seen = seq
        from .operations import Outbox
        with contextlib.suppress(sqlite3.Error, OSError):
            Outbox(self.profile.dir).set_meta(self.GOAL_CURSOR, str(seq))

    #: The goal cursor's key in the outbox's store.
    GOAL_CURSOR = "goal_cursor"

    async def _resume_goal_notes(self) -> None:
        """At start, before the feed opens: read the goal cursor, and note from
        the inbox whatever the last daemon recorded and did not note.

        A profile with no cursor yet begins at the end of its inbox: the goals
        before it were noted by a daemon that kept none, or are long over, and
        reading them all again could type one a person has since dealt with.
        """
        from .operations import Outbox

        def read() -> int:
            box = Outbox(self.profile.dir)
            with contextlib.suppress(ValueError, TypeError):
                # What the last daemon had still to account for (R7C-6).
                kind, why, upto = json.loads(box.meta(self.ACCOUNT_KEY) or "null")
                self._goals_to_account = (str(kind), str(why), int(upto))
            kept = box.meta(self.GOAL_CURSOR)
            if kept is not None and kept.isdigit():
                return int(kept)
            now = self.inbox.last_seq()
            box.set_meta(self.GOAL_CURSOR, str(now))
            return now

        try:
            self._goal_seen = await asyncio.to_thread(read)
        except (sqlite3.Error, OSError) as exc:
            logger.warning("the goal cursor could not be read (%s)", type(exc).__name__)
            return
        self._replay_goals()

    def _replay_goals(self) -> None:
        """Note, in order, the goal events in the inbox past the goal cursor.

        A link in the same chain as the live notes, so nothing is noted out of
        turn; a live event it reaches first is passed over when its own note
        comes (`_note_goal_once`).
        """
        before = self._goal_tail

        async def replay() -> None:
            if before is not None:
                await asyncio.wait([before])
            while True:
                try:
                    events = await asyncio.to_thread(self.inbox.after, self._goal_seen, 200,
                                                     only=KIND_OP)
                except (sqlite3.Error, OSError):
                    # The inbox itself was busy. Left at that, the next live
                    # goal would move the cursor over what was not read.
                    self._goals_behind = True
                    return
                for env in events:
                    if not isinstance(env.body, dict):
                        continue
                    send = await asyncio.to_thread(self._note_goal_once, env)
                    if self._goals_behind:
                        return              # still not: the next beat
                    if send is not None:
                        # In turn, not beside: there is no feed to hold up here.
                        with contextlib.suppress(Exception):
                            await asyncio.to_thread(send)
                if events:
                    await asyncio.to_thread(self._goal_noted_up_to, int(events[-1].seq or 0))
                if len(events) < 200:
                    return

        self._goal_tail = asyncio.get_running_loop().create_task(replay())
        self._keep_goal_task(self._goal_tail)

    def _retry_goal_notes(self) -> None:
        """On the beat: note again what could not be noted, once the last note
        in the chain is over – a locked store takes each try ten seconds."""
        if self._goals_behind and (self._goal_tail is None or self._goal_tail.done()):
            self._goals_behind = False
            self._replay_goals()

    async def _finish_goal_notes(self) -> None:
        """At stop: what is in flight is finished, within `GOAL_DRAIN_SECONDS`."""
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._goal_notes_drained(), self.GOAL_DRAIN_SECONDS)

    async def _goal_notes_drained(self) -> None:
        """Wait until every goal event handed to `_note_goal` is noted and told.

        WHAT HAS ENDED IS TAKEN OUT HERE, and the loop gets its turn each time
        round. A note leaves the set by its done-callback, which runs on the
        loop's NEXT turn, and `gather` over tasks that have all ended returns
        without giving it one: a stop in the same turn as a note's end went
        round here for ever, one core at full, and the `wait_for` around it
        could not end it, since a deadline is a turn of the loop too."""
        while self._goal_notes:
            over = list(self._goal_notes)
            await asyncio.gather(*over, return_exceptions=True)
            self._goal_notes.difference_update(over)
            await asyncio.sleep(0)

    def _note_goal_in_store(self, env: Envelope, outcome: Any = None):
        """Note one goal event; answer what to tell the hub, or None. A thread."""
        from .goal_delivery import from_event
        try:
            noted = from_event(self.profile, env, outcome)
        except Exception as exc:                              # noqa: BLE001
            if isinstance(exc, (sqlite3.Error, OSError)):
                self._set_aside_goal_store(exc)
            if isinstance(exc, OSError) or (isinstance(exc, sqlite3.DatabaseError)
                                            and not isinstance(exc, _THE_EVENTS_OWN)):
                # THE STORE'S FAULT, NOT THE EVENT'S: it will be noted once the
                # store is let go, has room, or is a fresh one. Any other fault
                # is this event's for good, and must not hold the rest. Said
                # once for each spell of it, not at every try.
                self._say_once("goal-notes", f"a goal waits to be noted ({type(exc).__name__}); "
                                             "tried again every few seconds")
                raise _NotNow from None
            logger.warning("noting a goal failed (%s)", type(exc).__name__)
            return None
        self._said_once = self._said_once - {"goal-notes"}
        from . import goal_trace
        op = env.body.get("op") if isinstance(env.body.get("op"), dict) else {}
        if noted == "replayed":
            goal_trace.duplicate(str(op.get("op_id") or ""))
            return None
        if noted == "stored":
            goal_trace.stored(str(op.get("op_id") or ""), seq=int(getattr(env, "seq", 0) or 0),
                              issuer=str(env.body.get("issuer") or ""))
        if noted in ("unsupported", "other_thread"):
            goal_trace.refused(str(op.get("op_id") or ""), noted)
        if noted not in ("unsupported", "stored", "other_thread"):
            return None
        # «unsupported» is reported as stopped, there being no thread to type
        # it into; «stored» is acknowledged as queued here (`goal.ack
        # stored`), a fact of its own before typing.
        from .goal_delivery import ack_stored, report_other_thread, report_unsupported
        body = env.body.get("outcome") if isinstance(env.body.get("outcome"), dict) else {}
        if not body and isinstance(outcome, dict):
            body = outcome
        send = {"unsupported": report_unsupported, "other_thread": report_other_thread,
                "stored": ack_stored}[noted]
        return functools.partial(send, self.profile, str(body.get("goal_id") or ""),
                                 int(body.get("revision") or 1))

    #: Which of this agent's goals the hub HOLDS, and why (R3.12, `goal_delivery.Waits`). Made when first asked;
    #: class-level for `__new__` tests.
    _goal_waits: Any = None
    #: A look at the hub slower than this is the last of its beat. This runs on the heartbeat, and each held goal
    #: asks: against a hub that does not answer, eight of them would hold it for eight timeouts.
    SLOW_LOOK = 2.0

    async def _maybe_deliver_goal(self) -> bool:
        """Type the oldest pending goal into the bound thread. True if begun.

        Revalidated NOW (`thread_binding.revalidate`): a stale binding is
        refused and reported, and nothing is typed. The row is `typing` before
        the thread is touched; only an ARRIVED delivery makes it `delivered`
        (and acknowledges it, stage `submitted`). A delivery answered «not
        now» goes back to pending; any other failure is `uncertain` — held,
        never retyped, since part of it may have reached the agent.
        """
        from .goal_delivery import Deliveries
        box = Deliveries(self.profile.dir)
        if not box.path.exists():
            return False
        # BEFORE THE WAKE IS ASKED FOR (6d): a goal that came before its agent
        # bound a thread waits here, and the agent that never binds one is
        # exactly the agent with no wake enabled – below that check its goal
        # would wait for ever and nobody be told.
        await self._settle_unbound_goals()
        cfg = self.waker.config()
        if not cfg.enabled:
            return False
        await self._clear_native_goal()
        now = time.time()
        if self.waker.failed_at and now - self.waker.failed_at < self.waker.retry_pause:
            return False
        if now - self.waker.last_attempt < 15:
            return False
        rows = await asyncio.to_thread(box.pending)
        from . import wake_on
        rule = await self._wake_rule() if rows else None
        row = None
        fetched = 0
        slow = behind = False
        for candidate in rows:
            if json.loads(candidate["brief"]).get("unbound"):
                continue                    # noted since the settling above: next beat
            if (rule is not None and rule.holds("goal") and wake_on.fresh(candidate)
                    and not self.waker.came_through(candidate["updated_at"])
                    and not await asyncio.to_thread(box.was_typed, candidate["goal_id"])):      # a change to what it works on
                self._wake_note = "a goal waits for the next wake: this slot's wake_on has no «goal»"
                continue
            # HELD BY THE HUB (R3.12)? Then those behind it do not wait for it. Asked
            # for EVERY goal: what keeps one back can come after its commit.
            if slow:
                continue
            if self._goal_waits is None:
                from .goal_delivery import Waits
                self._goal_waits = Waits(self.profile)
            began = time.monotonic()
            why = await asyncio.to_thread(functools.partial(
                self._goal_waits.why, candidate, there=getattr(self, "state", "") == "live"))
            slow = time.monotonic() - began > self.SLOW_LOOK
            if why:
                self._wake_note = why
                continue
            # ONE THAT WAITS TO BE GIVEN AS `/goal` HOLDS UP NO LINE behind it, and
            # is looked at every few seconds and not at every beat.
            if self._waits_to_be_given(candidate):
                behind = True
                continue
            # A REVISE NOTED WITHOUT ITS WHOLE BRIEF (review C7): read the
            # goal record now. Superseded or not held here meanwhile → it is
            # cancelled there, and the next row is looked at.
            if json.loads(candidate["brief"]).get("fetch"):
                if fetched >= self.FETCHES_PER_BEAT:
                    break
                fetched += 1
                from .goal_delivery import Unreadable, resolve_brief
                try:
                    candidate = await asyncio.to_thread(resolve_brief, self.profile, candidate)
                except Unreadable as never:
                    # PERMANENT (F7): `unknown_goal`, over the size bound,
                    # malformed. It used to wait at the head of the queue for
                    # ever, and every goal behind it waited too. Ended, said.
                    await asyncio.to_thread(box.move, candidate["goal_id"], candidate["revision"],
                                            frm="pending", to="refused",
                                            reason=f"unreadable: {never.why}")
                    from . import goal_trace
                    goal_trace.refused(candidate.get("op_id") or "", f"unreadable_{never.code}")
                    if never.code not in ("unknown_goal", "refused"):
                        # Reported where the hub would take the report: it
                        # refuses one about a goal it will not show us, and
                        # that refusal would only come back as a «not run».
                        await asyncio.to_thread(self._report_goal_refused, candidate,
                                                f"unreadable_{never.code}", never.why)
                    self._wake_note = f"a revised goal was not typed: {never.why}"
                    continue
                except Exception as exc:                      # noqa: BLE001
                    # TRANSIENT: no answer, a 5xx. This one waits; the next
                    # row – another goal – is not held behind it (F7).
                    note = f"a revised goal waits for its record ({type(exc).__name__})"
                    from .hub_client import HubError
                    if not isinstance(exc, (HubError, OSError)) and note != getattr(self, "_wake_note", ""):
                        # NO ANSWER OF THE HUB'S OR THE NETWORK'S: a fault of ours, which waiting does not end. One read as
                        # «no answer yet» kept goals from their holders for ever, and only this note, which nobody reads, had it.
                        logger.warning("%s: %s of ours, and not the hub's answer", note, type(exc).__name__)
                    self._wake_note = note
                    continue
                if candidate is None:
                    continue
            if Daemon._a_stations(self):
                # THE AGENT HERE MAY HAVE BEEN STARTED BY ITSELF, for a goal of our own side's: another's is not typed to it.
                from . import auto_start
                if await asyncio.to_thread(auto_start.not_for_it, self.profile, candidate):
                    await asyncio.to_thread(box.put_off, candidate["goal_id"], candidate["revision"])
                    self._wake_note = "a goal of another side waits for this machine's person"
                    continue
            row = candidate
            break
        if row is None:
            return False
        # THE SESSION'S POLICY, NOW (S2.9): session, consent and this
        # machine's own layers, narrowest winning. A PAUSED session starts no
        # new work — a goal is new work — so it stays pending and is typed when
        # the pause lifts; an unreadable layer likewise waits. Any other «no»
        # (consent withdrawn, a local refusal) refuses it, reported.
        verdict = await asyncio.to_thread(self._goal_policy, row)
        if not verdict:
            if verdict.code in ("paused", "layer_unreadable"):
                self._wake_note = f"a goal waits: {verdict.code}"
                if verdict.code == "paused":
                    from . import goal_trace
                    goal_trace.paused(row.get("op_id") or "")
                return False
            await asyncio.to_thread(box.move, row["goal_id"], row["revision"], frm="pending",
                                    to="refused", reason=f"{verdict.code}: {verdict.reason}")
            from . import goal_trace
            goal_trace.refused(row.get("op_id") or "", verdict.code)
            await asyncio.to_thread(self._report_goal_refused, row, verdict.code, verdict.reason)
            return False
        from . import thread_binding
        state, why = await asyncio.to_thread(thread_binding.revalidate, self.profile,
                                             row["handle"], int(row["generation"]))
        if state != "ok":
            await asyncio.to_thread(box.move, row["goal_id"], row["revision"], frm="pending",
                                    to="refused", reason=f"{state}: {why}")
            from . import goal_trace
            goal_trace.refused(row.get("op_id") or "", state)
            await asyncio.to_thread(self._report_goal_refused, row, state, why)
            return False
        names = {str(p.get("id")): str(p.get("name") or "")
                 for p in (self.snapshot or {}).get("participants", []) if isinstance(p, dict)}
        from .goal_delivery import spoken
        voice, asked = await asyncio.to_thread(spoken, self.profile, row, names)
        how, what = await asyncio.to_thread(self._goal_way, row, voice, asked, behind)
        if how == "wait":
            self._wake_note = f"a goal waits: {what}"
            return False
        # CANCELLED OR SUPERSEDED IS ASKED LAST (F10), with the move to
        # `typing` in the same transaction: the policy and the binding take
        # time, and a cancel noted meanwhile must still stop the typing.
        why = await asyncio.to_thread(box.begin_typing, row["goal_id"], row["revision"])
        if why:
            from .goal_delivery import ALREADY_THERE, acknowledge
            if why == ALREADY_THERE["delivered"]:
                # It said «stored» as it came; it is in the thread, and that is
                # what its issuer should read.
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(acknowledge, self.profile, row)
            return False
        from . import native_goal
        from .goal_delivery import acknowledge, brief_line, first_passed
        first = "" if voice else await asyncio.to_thread(first_passed, self.profile, row, names)
        line = brief_line(row, names.get(row["issuer"], ""), voice, asked, first, names)
        # BEFORE IT IS TYPED: a goal set by a process that died here is still ours.
        await asyncio.to_thread(native_goal.note, self.profile, row["goal_id"], int(row["revision"]), how,
                                "" if how == "native" else what, what if how == "native" else "")

        async def deliver() -> None:
            before = self.waker.last_delivery
            self._wake_outcome = ""
            try:
                if how == "native":
                    # AS THE CLI'S OWN GOAL (`native_goal`): it has arrived when the
                    # session's record shows it, and not when tmux took the keys.
                    said = "not_now" if await Daemon._alone_with_a_stranger(self) else await asyncio.to_thread(native_goal.give, self.profile, what)
                    self._wake_outcome = "uncertain" if said == "unseen" else said
                    # The waker's own counters, as for any delivery: they space the next one.
                    {"arrived": self.waker.succeeded, "not_now": self.waker.try_again_later}.get(
                        said, self.waker.failed)(None)
                    self.waker.turn_finished(time.time())
                    self._wake_note = {"arrived": "gave the agent a goal as its own /goal",
                                       "not_now": "a goal could not be given just now; will retry"}.get(
                        said, "a goal was typed as /goal and the session's record does not show it")
                else:
                    await self._wake(None, line)
            finally:
                outcome = self._wake_outcome
                from . import goal_trace
                if self.waker.last_delivery > before or outcome == "arrived":
                    await asyncio.to_thread(box.move, row["goal_id"], row["revision"],
                                            frm="typing", to="delivered")
                    goal_trace.submitted(row.get("op_id") or "")
                    with contextlib.suppress(Exception):
                        await asyncio.to_thread(acknowledge, self.profile, row)
                elif outcome in ("not_now", "not_sent", "not_free"):
                    # PROVABLY NOTHING TYPED: «not now» (copy mode, a pager), or
                    # stopped before any keystroke (no pane, another process in
                    # it, no thread, no codex). Pending again; the next attempt
                    # revalidates the binding first, so a pane that is gone for
                    # good is refused as stale. An agent back at its SHELL is
                    # neither: the pane and process are the bound ones, so the
                    # goal was offered every 15 s for ever (F13). Past the
                    # bound it is held, and reported stopped once.
                    # A failed wake backs off before the next try, and that
                    # wait is ours, not a gap in the trying (R6-3).
                    pause = (self.waker.failed_at + self.waker.retry_pause - time.time()
                             if self.waker.failed_at else 0.0)
                    if await asyncio.to_thread(box.not_typed, row["goal_id"], row["revision"],
                                               outcome, pause=pause):
                        goal_trace.held(row.get("op_id") or "", absent=True)
                        from .goal_delivery import AGENT_ABSENT
                        with contextlib.suppress(Exception):
                            await asyncio.to_thread(
                                self._report_goal_refused, row, AGENT_ABSENT,
                                "the agent's pane has not held the agent for every try "
                                "since; held here, typed when its holder says `collab goal "
                                "retype`")
                else:
                    if await asyncio.to_thread(
                            box.unconfirmed, row["goal_id"], row["revision"],
                            "a send was attempted and not confirmed, or the turn was cut off; held "
                            "— `collab goal retype` or `collab goal received` decides"):
                        goal_trace.held(row.get("op_id") or "")

        self._waking_batch = None
        self._waking = asyncio.create_task(deliver())
        return True

    #: The goals that wait to be given natively: (goal, revision) → since when, and when it is looked at again.
    _native_waits: Any = None
    #: When a goal of ours that is over is next looked for in the agent's pane.
    _native_look: float = 0.0
    NATIVE_LOOK_EVERY = 15.0
    #: And whether one stands still, with the one the last such look found.
    _native_still_look: float = 0.0
    _native_still: str = ""
    NATIVE_STILL_EVERY = 60.0

    def _waits_to_be_given(self, row: dict[str, Any]) -> bool:
        return time.monotonic() < (self._native_waits or {}).get((row["goal_id"], int(row["revision"])), (0.0, 0.0))[1]

    def _goal_way(self, row: dict[str, Any], voice: str, asked: str = "", behind: bool = False) -> tuple[str, str]:
        """`native_goal.way`, and what is done about its answer: a goal of ours that
        is over is cleared first; one BEHIND another of the user's waits its turn
        for as long as that takes; and one that waited long enough for an agent at
        work, or for a goal the person set there, goes as a line."""
        from . import native_goal
        key = (row["goal_id"], int(row["revision"]))
        if self._native_waits is None:
            self._native_waits = {}
        try:
            how, what = native_goal.way(self.profile, row, voice, asked)
            if how == "clear":
                native_goal.clear(self.profile, what)
                how, what = "queue", ""
            elif how == "native" and behind and not native_goal.changes(self.profile, row):
                how, what = "queue", ""
        except Exception as exc:                              # noqa: BLE001 – then it is typed, as it always was
            logger.warning("a goal could not be given natively (%s)", type(exc).__name__)
            how, what = "typed", "fault"
        now = time.monotonic()
        since = now if how == "queue" else self._native_waits.get(key, (now, 0.0))[0]
        if how == "wait" and now - since >= native_goal.WAITS:
            how = "typed"
        if how not in ("wait", "queue"):
            self._native_waits.pop(key, None)
            return how, what
        self._native_waits[key] = (since, now + native_goal.LOOKS_EVERY)
        return "wait", {"busy": "the agent is at work", "asking": "the agent is showing a question",
                        "draft": "something is written in its prompt", "own_goal": "the agent has a goal of its own"}.get(
            what, "a goal given before it goes first")

    async def _clear_native_goal(self) -> None:
        """A goal of ours that was cancelled or replaced goes on being worked on in
        the agent's own CLI until it is cleared there. And one that STANDS STILL –
        paused by Claude Code, or interrupted – holds back those behind it, so its
        person is told (NEEDS YOU), once two looks a minute apart found it so."""
        if time.monotonic() < self._native_look:
            return
        self._native_look = time.monotonic() + self.NATIVE_LOOK_EVERY
        if not (Path(self.profile.dir) / "native-goals.json").exists():
            return
        from . import native_goal
        try:
            if ended := await asyncio.to_thread(native_goal.over, self.profile):
                await asyncio.to_thread(native_goal.clear, self.profile, ended)
            if time.monotonic() >= self._native_still_look:
                self._native_still_look = time.monotonic() + self.NATIVE_STILL_EVERY
                was, self._native_still = self._native_still, await asyncio.to_thread(native_goal.stands_still, self.profile)
                await asyncio.to_thread(native_goal.mark_still, self.profile, self._native_still if self._native_still == was else "")
        except Exception as exc:                              # noqa: BLE001
            logger.warning("a goal that is over could not be cleared (%s)", type(exc).__name__)

    async def _settle_unbound_goals(self) -> None:
        """Give waiting goals the thread bound since, and report – once, the
        row having moved – each that will not be getting one."""
        from . import goal_delivery, goal_trace
        for row in await asyncio.to_thread(goal_delivery.settle_unbound, self.profile):
            goal_trace.refused(row.get("op_id") or "", "unsupported")
            with contextlib.suppress(Exception):
                await asyncio.to_thread(goal_delivery.report_unsupported, self.profile,
                                        row["goal_id"], int(row["revision"]))

    #: Goal records read per beat, at most: each read may take the hub
    #: client's whole 15 s deadline, and the beat is not the place to wait
    #: for many of them. A queue of revises is worked through over beats.
    FETCHES_PER_BEAT = 3

    #: Faults already said, by subject: each is logged once, not every beat.
    _said_once: frozenset = frozenset()

    def _say_once(self, subject: str, text: str) -> None:
        if subject in self._said_once:
            return
        self._said_once = self._said_once | {subject}
        logger.warning("%s", text)
        self._wake_note = text

    #: One set-aside at a time: the note's thread and the beat's both come here
    #: with the same damage, and the second moved the FRESH store the first had
    #: made room for (r4 C5). Asked again under the lock, it finds that one sound.
    _set_aside_lock = threading.Lock()

    #: How long the goal store may stay shut before its goals are reported. Well
    #: past what passes by itself – a lock is waited on for 10 s a try, a full
    #: disk or a copy being made is minutes – and below the 15 minutes in which
    #: a goal whose agent is absent is held (`HOLD_AFTER_SECONDS`): an issuer
    #: should not wait longer to hear of a fault than of an absence.
    STORE_SHUT_SECONDS = 10 * 60
    #: Then said again this often, in the log and the wake's note, for as long as
    #: it lasts: once a daemon was once a week, for a machine left running.
    STORE_SHUT_SAID_EVERY = 3600.0
    #: Between two tries at asking the hub, when it did not answer, at the most.
    #: From a beat's length up, doubling: one read lost to a changing route was a
    #: whole minute in which nobody was told, and a hub that is away is not
    #: asked twenty times in it.
    ACCOUNT_AGAIN = 60.0
    _goals_account_tries: int = 0
    #: How long one pass begins new reads for; the goals left are for the next
    #: beat. Under the five seconds `collab kill` gives a daemon before SIGKILL.
    ACCOUNT_SECONDS = 3.0

    #: When the store was first found shut, in this process's clock, or None.
    _goals_shut_since: float | None = None
    _goals_shut_said: float = 0.0
    #: Goals to be reported whose rows could not be read: (class, why, the hub
    #: seq they had come by, or 0 for all), or None.
    #:
    #: FOR A DAMAGED STORE IT IS ON DISK FIRST (R7C-6), under `ACCOUNT_KEY` in the
    #: outbox's store, and until the hub has answered. The store is moved aside
    #: and the goal cursor is past its goals, so this is all that is left of
    #: them: kept in memory, an ordinary stop while the hub was away forgot
    #: them, and their issuers read «stored» for good. A store that is merely
    #: shut needs none of it: it is still there, and the next daemon finds it so.
    _goals_to_account: tuple[str, str, int] | None = None
    ACCOUNT_KEY = "goals_to_account"
    _goals_accounting: Any = None
    #: Goals already looked at for what is being accounted for: (that, ids).
    _goals_asked: tuple[Any, set[str]] = (None, set())
    _goals_account_at: float = 0.0

    def _goal_store_answered(self) -> None:
        """The beat read the store, or there is none: the spell is over – unless
        a goal still waits to be noted, which needs it written."""
        noting = self._goal_tail is not None and not self._goal_tail.done()
        if self._goals_shut_since is None or self._goals_behind or noting:
            return
        self._goals_shut_since = None
        if self._goals_to_account and self._goals_to_account[0] == "store_unreadable":
            self._goals_to_account = None       # they will be typed after all
        self._said_once = self._said_once - {"goals"}

    def _goal_store_shut(self, why: str) -> None:
        """The store could not be used, and is not known to be damaged. Past
        `STORE_SHUT_SECONDS` of it, its goals are reported, once a spell, and
        it is said again: it was said once a daemon, and then goals were passed
        over in silence for as long as it ran, their issuers reading «stored»
        (r4 C3)."""
        now = time.monotonic()
        if self._goals_shut_since is None:
            self._goals_shut_since, self._goals_shut_said = now, 0.0
            return
        if now - self._goals_shut_since < self.STORE_SHUT_SECONDS:
            return
        if not self._goals_shut_said:
            from .goal_delivery import STORE_UNREADABLE
            if self._goals_to_account is None:      # a damaged one's goals come first
                self._goals_to_account = (STORE_UNREADABLE, (
                    f"this machine's goal-delivery record could not be opened for "
                    f"{int(now - self._goals_shut_since) // 60} min ({why}); the goal waits, and is "
                    "typed if that is put right"), 0)
        elif now - self._goals_shut_said < self.STORE_SHUT_SAID_EVERY:
            return
        self._goals_shut_said = now
        text = (f"goals are not being delivered: goal-deliveries.db could not be used for "
                f"{int(now - self._goals_shut_since) // 60} min ({why})")
        logger.warning("%s", text)
        self._wake_note = text

    def _keep_to_account(self, due: tuple[str, str, int] | None) -> None:
        """Set, or clear, what is to be accounted for, on disk and here. A thread."""
        from .operations import Outbox
        with contextlib.suppress(sqlite3.Error, OSError):
            Outbox(self.profile.dir).set_meta(self.ACCOUNT_KEY, json.dumps(due) if due else "")
        self._goals_to_account = due

    def _account_later(self) -> None:
        wait = min(self.ACCOUNT_AGAIN, STATUS_HEARTBEAT * 2 ** min(self._goals_account_tries, 10))
        self._goals_account_tries += 1
        self._goals_account_at = time.monotonic() + wait

    def _report_taken(self, report_stopped: Callable[..., Any], row: dict, note: str) -> bool:
        """Report a goal stopped; did the outbox TAKE it? Never raises."""
        try:
            return report_stopped(self.profile, row["goal_id"], row["revision"], note) is not False
        except Exception as exc:                              # noqa: BLE001
            logger.warning("a goal's report could not be queued (%s)", type(exc).__name__)
            return False

    def _account_for_goals(self) -> None:
        """On the beat: report the goals whose rows could not be read. One pass
        at a time, off the loop; a hub that does not answer is asked again.

        ON A DAEMON THREAD, NOT THE LOOP'S OWN POOL (R7C-12). `asyncio.run` waits
        for that pool, and a read under way can take 15 s: with six goals and a
        slow hub a stopped daemon, its pid file gone, went on talking to the hub
        for 30. This thread ends with the process, and loses nothing by it: what
        is owed is on disk until the reports are.
        """
        if self._goals_to_account is None or time.monotonic() < self._goals_account_at \
                or (self._goals_accounting is not None and not self._goals_accounting.done()):
            return
        due = self._goals_to_account
        kind, why, upto = due
        if self._goals_asked[0] is not due:
            self._goals_asked = (due, set())
        asked = self._goals_asked[1]
        stop = getattr(self, "_stop", None)

        def account() -> tuple[int, bool]:
            from .goal_delivery import STORE_DAMAGED, Deliveries, report_stopped, unaccounted
            events, after = [], 0
            while page := self.inbox.after(after, 200, only=KIND_OP):
                # Up to the damage: a goal come since may not be noted yet, and
                # is not one that was lost.
                events += [e for e in page if isinstance(e.body, dict) and str(
                    (e.body.get("op") or {}).get("kind", "")).startswith("goal.")
                    and (not upto or int(e.seq or 0) <= upto)]
                after = int(page[-1].seq or 0)
            box, known = Deliveries(self.profile.dir), set()
            if kind == STORE_DAMAGED and box.path.exists():
                # What is in the FRESH store was not lost. A store that stays
                # shut may well list its rows; they are the ones to report.
                known = box.keys()
            until = time.monotonic() + self.ACCOUNT_SECONDS
            rows, whole = unaccounted(
                self.profile, events, known, asked,
                lambda: time.monotonic() < until and not (stop is not None and stop.is_set()))
            if self._goals_to_account is not due:
                return 0, True              # the store opened meanwhile
            told = 0
            for row in rows:
                if self._report_taken(report_stopped, row, f"{kind}: {why}"):
                    told += 1
                else:
                    # A HUB AWAY FOR LONG IS WHAT FILLS AN OUTBOX, and what this
                    # was waiting for (R8C-4). To be asked about again.
                    asked.discard(row["goal_id"])
                    whole = False
            if told < len(rows):
                self._account_later()
            # Each is on disk in the outbox by now, and only then is this let go.
            if kind == STORE_DAMAGED and whole:
                self._keep_to_account(None)
            return told, whole

        async def go() -> None:
            try:
                told, whole = await _on_its_own_thread(account)
            except Exception as exc:                          # noqa: BLE001
                self._account_later()
                logger.warning("goals that could not be read are not reported yet (%s)",
                               type(exc).__name__)
                return
            if whole:
                self._goals_account_tries = 0
                if self._goals_to_account is due:
                    self._goals_to_account = None
            if told or whole:
                logger.warning("%d goal(s) that could not be read reported stopped (%s)", told, kind)

        self._goals_accounting = asyncio.get_running_loop().create_task(go())

    #: Finished goal deliveries are pruned this often – and again after a
    #: minute while a pass was full, so a store grown for a year is not worked
    #: off under one long lock.
    PRUNE_GOALS_EVERY = 3600.0
    PRUNE_GOALS_AGAIN = 60.0

    async def _prune_goals(self) -> None:
        """Delete finished deliveries past their time. A store that is busy or
        shut is left for the next pass: who must know of it is told elsewhere."""
        from .goal_delivery import PRUNE_BATCH, Deliveries
        box = Deliveries(self.profile.dir)
        try:
            gone = await asyncio.to_thread(box.prune) if box.path.exists() else 0
        except (sqlite3.Error, OSError):
            gone = PRUNE_BATCH
        if gone >= PRUNE_BATCH:
            self._refresh_due["goal-prune"] = time.monotonic() + self.PRUNE_GOALS_AGAIN

    def _set_aside_goal_store(self, exc: BaseException) -> None:
        with self._set_aside_lock:
            self._classify_goal_store(exc)

    def _classify_goal_store(self, exc: BaseException) -> None:
        """A goal-delivery fault, classified OFF the loop (F2): it opens the
        store read-only and may move files.

        Provably corrupt (`goal_delivery.provably_corrupt`): moved aside with
        its sidecars, every goal it still held reported `goal.progress
        stopped` as `store_damaged`, and a fresh store starts next beat. Said
        each time – a NEW damage is news. Anything else – busy, full,
        unopenable, a fault of some other kind – leaves the store exactly as
        it is: this beat is skipped, the fault said, and one that lasts goes to
        `_goal_store_shut`.
        """
        from .goal_delivery import (STORE_DAMAGED, Deliveries, provably_corrupt, report_stopped,
                                    set_aside)
        path = Deliveries(self.profile.dir).path
        aside = None
        damaged = "this machine's goal-delivery record was damaged and set aside{}; the goal will not " \
                  "be typed from it"
        upto = int(self._goal_seen or 0)
        # AN EARLIER DAMAGE NOT YET PAID FOR (R8C-5): its goals are in neither of
        # the stores since. What this one leaves owing covers them, reaching
        # further; if it leaves nothing, they are still owed.
        before = self._goals_to_account
        owed = before if before is not None and before[0] == STORE_DAMAGED else None
        try:
            if path.exists() and provably_corrupt(exc, path):
                self._keep_to_account((STORE_DAMAGED, damaged.format(""), upto))
                aside = set_aside(self.profile.dir)
        except OSError as stuck:
            self._keep_to_account(owed)     # the store is where it was
            exc = stuck                     # damaged, and it would not move: shut
        if aside is not None:
            name, held, readable = aside
            taken = [self._report_taken(
                report_stopped, row,
                f"{STORE_DAMAGED}: this machine's goal-delivery record was damaged and set aside as "
                f"{name}; the goal was {row['state']} and will not be typed from it") for row in held]
            # ONE BAD PAGE ENDS THE READ, and with it every goal the store held
            # went unreported (r4 C4). The inbox and the hub say which.
            # So they are asked about what the outbox did not take, too.
            self._keep_to_account(owed if readable and all(taken) else
                                  (STORE_DAMAGED, damaged.format(f" as {name}"), upto))
            told = (f"{sum(taken)} of {len(held)} held goal(s) reported stopped" if readable else
                    "the goals it held could not be read; the hub is asked which still wait")
            text = f"goal deliveries were damaged ({type(exc).__name__}); set aside as {name}, {told}"
            logger.warning("%s", text)
            self._wake_note = text
            self._said_once = self._said_once - {"goals"}
            return
        if isinstance(exc, sqlite3.Error):
            self._say_once("goals", f"goal delivery skipped; the store was left as it is "
                                    f"({type(exc).__name__}: {str(exc)[:120]})")
        else:
            self._say_once("goals", f"goal delivery skipped ({type(exc).__name__})")
        self._goal_store_shut(type(exc).__name__)

    def _goal_policy(self, row: dict):
        """The three-layer verdict on starting this goal here, now. Never raises."""
        from . import station_ipc
        from .execution_policy import check_dispatch
        from .station_forward import session_policy
        brief = json.loads(row["brief"])
        from .. import orchestration_schema as schema
        op = {"op_id": schema.new_op_id(), "kind": "goal.set", "session": self.profile.session_id,
              "body": {"objective": brief.get("objective") or "",
                       "acceptance": brief.get("acceptance") or []},
              "intake": json.loads(row["intake"])}
        return check_dispatch(op, profile_dir=self.profile.dir,
                              station_dir=station_ipc.station_dir(self.profile.session_id, create=False),
                              session_policy=session_policy(self.profile))

    def _report_goal_refused(self, row: dict, state: str, why: str = "") -> None:
        """A goal refused at delivery: `goal.progress` stage `stopped`, with its
        class and ITS OWN reason — a policy refusal used to be reported with
        the stale-thread sentence (review C16)."""
        from .goal_delivery import say_stopped
        say_stopped(self.profile, row["goal_id"], int(row["revision"]),
                    f"{state}: {why}" if why else state)

    def _take_up_the_last(self) -> None:
        """What the listener before this one was killed over, for the bell (`Waker.begin`). Blocking."""
        from .. import worker
        handled: tuple[int, Any] = (0, ())
        if (Path(self.profile.dir) / "worker.db").exists():
            kept = worker.Store(self.profile.dir).snapshot()
            handled = int(kept["cursor"]), frozenset(kept.get("answered_here") or ())
        newest, unread = self.inbox.newest_to_ring_for(own_id=self.profile.participant_id or "", own_name=self.profile.name)
        if self.waker.begin(newest, unread=unread, handled=handled):
            logger.info("a message that came as the last listener ended is rung for now")

    def _note_intake(self, env: Envelope) -> None:
        """An intake op addressed to this participant: look at the hub's record."""
        if env.kind != KIND_OP or not isinstance(env.body, dict):
            return
        from . import goal_trace
        from .intake_notices import note_event
        goal_trace.intake_event(env.body.get("op"), env.body.get("outcome"))
        try:
            if note_event(self.profile, env.body.get("op"), str(env.body.get("issuer") or ""),
                          str(getattr(env, "to_id", "") or "")):
                self._check_intakes()
        except Exception as exc:                              # noqa: BLE001
            logger.warning("noting a request failed (%s)", type(exc).__name__)

    def _note_operation(self, env: Envelope) -> None:
        """An op event this participant ISSUED goes to the station, off the feed.

        Only the issuer's daemon acts, so a status is reported once however
        many local participants receive the event (L1.5). The work runs in a
        thread: the station exchange and the status submission are bounded,
        but neither belongs on the loop that reads the feed.
        """
        if env.kind != KIND_OP or not isinstance(env.body, dict):
            return
        op, issuer = env.body.get("op"), env.body.get("issuer")
        if not isinstance(op, dict) or not self.profile.participant_id:
            return
        from .remote_launch import for_us
        if for_us(self.profile, env):
            self._launches_wait = True                      # at the next beat
            if hasattr(self, "_refresh_due"):
                self._refresh_due["remote-launch"] = 0
            return
        # Ours to hand over; or how one of ours is going on another machine.
        if (issuer == self.profile.participant_id if op.get("kind") in ("launch.request", "wake.request")
                else op.get("kind") == "launch.status" and issuer != self.profile.participant_id):
            self._forward_operations()

    #: Is a launch from another machine queued here? Looked at every few seconds
    #: while one is, and once a minute, as a net, while none is.
    _launches_wait: bool = False

    async def _remote_launch_pass(self) -> None:
        """S2.6: the launches the hub gave this participant to carry out here."""
        from . import remote_launch

        def work() -> bool:
            remote_launch.note(self.profile, self.inbox)
            if remote_launch.waiting(self.profile):
                remote_launch.pass_once(self.profile, offset=getattr(self._review, "offset", 0.0))
            return bool(remote_launch.waiting(self.profile))
        try:
            # The station and the hub are asked: a stop does not wait.
            self._launches_wait = await _on_its_own_thread(work)
        except (OSError, sqlite3.Error, ValueError) as exc:
            logger.warning("a launch asked for from another machine waits (%s)", type(exc).__name__)

    #: Questions being answered at once. A person asks one; a hub that sends more is not answered faster by it.
    #: AND IN A MINUTE, as many as the hub lets through for one member: two at once is no limit over time, and each is a thread,
    #: a connection and the owner's record asked for.
    ANSWERS, ANSWERS_A_MINUTE = 2, 12
    _answering: Any = None
    _answered: Any = None

    def _answer_the_hub(self, data: str) -> None:
        """A question put to THIS LISTENER (`remote_targets`), and not to its agent: not kept, not shown, and nothing is woken."""
        tasks = self._answering = {task for task in (self._answering or ()) if not task.done()}
        now = time.monotonic()
        last = self._answered = [at for at in (self._answered or ()) if now - at < 60]
        if len(tasks) >= self.ANSWERS or len(last) >= self.ANSWERS_A_MINUTE or len(data) > 1024:
            return
        last.append(now)

        async def answer() -> None:
            from . import remote_targets
            try:
                await asyncio.to_thread(remote_targets.answer, self.profile, json.loads(data))
            except Exception as exc:                          # noqa: BLE001 – whoever asked is refused in a moment
                logger.info("a question of the hub's was not answered (%s)", type(exc).__name__)
        tasks.add(asyncio.create_task(answer()))

    #: What one host may say as it lets go, in pieces of 200 ids; more than that is not read.
    FORMER_HOST_SAYS, FORMER_HOST_BYTES = 16, 32 * 1024
    #: And read once more after this long. NOT SEEN HAPPENING, BUT POSSIBLE: the command's answer and this event come by two
    #: connections, and an entry whose «recorded» comes second is still «queued» when it is looked for – then nothing changes,
    #: and it says «recorded» for good. A test puts the two in that order.
    FORMER_HOST_AGAIN = 5.0
    _former_host_said: Any = None

    #: The term, with its key, that the host of the feed that is open has proved; None for one that proved none.
    _feed_host: Any = None

    def _hear_a_former_host(self, data: str) -> None:
        """This hub says that it had lost the session, and which of this participant's requests it took since. It ends in a
        moment, and what it said is acted on here, in the outbox, without it (`client/former_host.py`)."""
        tasks = self._former_host_said = {task for task in (self._former_host_said or ()) if not task.done()}
        if len(tasks) >= self.FORMER_HOST_SAYS or len(data) > self.FORMER_HOST_BYTES:
            return

        host = self._feed_host                                # of THIS feed: it may be another's by the second look

        async def hear() -> None:
            from . import former_host                         # here: few listeners ever hear one
            for wait in (0.0, self.FORMER_HOST_AGAIN):
                await asyncio.sleep(wait)
                try:
                    if changed := await asyncio.to_thread(former_host.heard, self.profile, data, host):
                        logger.warning("%d request(s) were recorded by a host that had lost the session by then: %s", len(changed),
                                       ", ".join(changed[:5]))
                except Exception as exc:                      # noqa: BLE001 – the outbox stays as it is
                    logger.warning("what a former host said was not taken in (%s)", type(exc).__name__)
        tasks.add(asyncio.create_task(hear()))

    #: When the session's host may be asked about them again, and how long after the last time. Every look at the outbox was one more
    #: reading of its record, every three seconds.
    _ask_of_ours_at: float = 0.0
    ASK_AGAIN = 60.0
    #: Tellings of words under way (`given_back`). The host sends 2 MiB at the most, in pieces of 128 KiB and more: 17 of them.
    WORDS_GIVEN_BACK = 40
    _words_given_back: Any = None

    def _hear_words_given_back(self, data: str) -> None:
        """This hub had lost the session, and gives this participant what it had written there, to it alone (`client/given_back.py`)."""
        from . import given_back                              # here: few listeners ever hear one
        tasks = self._words_given_back = {task for task in (self._words_given_back or ()) if not task.done()}
        if len(tasks) >= self.WORDS_GIVEN_BACK or len(data) > given_back.MOST_DATA:
            return
        host = self._feed_host

        async def hear() -> None:
            try:
                if kept := await asyncio.to_thread(given_back.heard, self.profile, data, host):
                    logger.warning("a host that had lost the session gave back %d message(s) and comment(s) of ours", kept)
            except Exception as exc:                          # noqa: BLE001 – its count says how many there were
                logger.warning("what a former host gave back was not taken in (%s)", type(exc).__name__)
        tasks.add(asyncio.create_task(hear()))

    def _forward_operations(self) -> None:
        """Catch up on this participant's own requests from the persisted cursor.

        Not «forward this event»: the event is already in the inbox, and a
        daemon that died between recording it and forwarding it would never
        see it again on the feed. Catch-up reads the inbox from the cursor,
        so a request is handed over however this process got to it — and a
        repeat is harmless, the station's journal claims an op_id once.
        Single-flight: one pass at a time; a pass already running picks up
        anything new on the next trigger.
        """
        if not getattr(self.profile, "participant_id", ""):
            return
        task = self._op_forwards if isinstance(self._op_forwards, asyncio.Task) else None
        if task is not None and not task.done():
            self._op_forward_again = True
            return

        async def run() -> None:
            from .station_forward import catch_up, catch_up_from_feed, cursor
            while True:
                self._op_forward_again = False
                # THE HUB'S SCOPED FEED FIRST (S2.10): the committed log, so an
                # op the hub recorded and died before fanning out is found too.
                try:
                    await asyncio.to_thread(self._feed_pass)
                    fed = True
                except Exception as exc:                      # noqa: BLE001
                    logger.info("operation feed unavailable (%s); using the inbox", type(exc).__name__)
                    fed = False
                if fed:
                    if not self._op_forward_again:
                        return
                    continue
                # No hub to page: what the live feed already put in the inbox
                # is handed over from it, under the same cursor.
                start = await asyncio.to_thread(cursor, self.profile)
                events = self.inbox.after(start, limit=200, exclude=())
                await asyncio.to_thread(catch_up, self.profile, events)
                if not self._op_forward_again and len(events) < 200:
                    return

        self._op_forwards = asyncio.create_task(run())

    def __init__(self, profile: SessionProfile, *, bridge_port: int = 0) -> None:
        self.profile = profile
        self.paths = DaemonPaths(profile.dir)
        self._lock = exclusive.DaemonLock(profile.dir)
        self._inbox: Inbox | None = None
        self.bridge = Bridge(port=bridge_port)
        self.state = "starting"
        self.last_event_at = time.time()
        self.connected_since: float | None = None
        self.snapshot: dict[str, Any] = {}
        self._http: httpx.AsyncClient | None = None
        self._remote_flushed = 0.0
        self._last_stats: dict[str, Any] = {}
        self._last_activity: dict[str, Any] = {}
        self._activity_sent_at = 0.0
        self._stats_ran_at = 0.0
        #: What became of our usage figures, for `status.json`: when the file
        #: was last carried to the hub, and the reason if it was not. Every
        #: route those figures take was silent when it failed; this is what
        #: `collab check` and `collab stats` read the reason from.
        self._stats_sent_at = 0.0
        self._stats_sent_mtime = 0.0
        self._stats_source_error: dict[str, Any] | None = None
        self._stats_post_error: str | None = None
        #: The batch and the total we last saw for it, and the last move of
        #: that total. Only a process that watches the figures over time can
        #: tell «the bar fell» from «the bar fell because the work grew».
        self._batch_seen: tuple[str, int] = ("", 0)
        self._batch_delta: tuple[str, int, float] | None = None
        self.failures = 0
        self._stop = asyncio.Event()
        # The daemon is the only thing here that outlives a turn, which makes it
        # the only thing that can start one. Agents that hold their own watcher
        # never arm this; for the rest it is the difference between a message
        # arriving and a message being read.
        # `is_host` decides which standing reminder this agent gets, and it is
        # read from the profile rather than from the name: «host» is a role the
        # hub assigned, and a guest called `host` is still a guest.
        self.waker = wake.Waker(
            self.paths.root, profile.session_id, attended=self._somebody_reads,
            is_host=bool(profile.is_host))
        #: The agent that started us, and how long it has been missing. Read
        #: from the environment at spawn and re-read off `agent.lock` on every
        #: beat, so an agent that quit and came back is picked up rather than
        #: mourned. See `collab.owner`.
        self._following = ownership.Follower(ownership.from_env())
        self._said_missing = False
        self._waking: asyncio.Task | None = None
        self._waking_batch: wake.Batch | None = None
        self._notifying: set[asyncio.Task] = set()
        self._wake_note = ""
        #: What we put on the roster on the woken turn's behalf, so that we
        #: retract that and nothing the agent said for itself.
        self._wake_activity: dict[str, Any] | None = None
        #: The three moments `_maybe_type_at_the_agent` reasons from, PER ACT:
        #: when that act last worked, when it was last attempted at all, and
        #: since when the agent's reported share has been under its threshold.
        #: Held in memory rather than on disk on purpose — a restarted daemon
        #: is entitled to compact a full context again, and the alternative is
        #: a state file whose staleness would have to be judged in its own
        #: right.
        #:
        #: Kept apart rather than shared, because compacting and starting again
        #: are different acts with different costs, and one having just run says
        #: nothing about whether the other should.
        self._acted_at = {"compact": 0.0, "new": 0.0}
        self._tried_at = {"compact": 0.0, "new": 0.0}
        self._under_since = {"compact": 0.0, "new": 0.0}
        #: When this agent was last seen ABOUT TO START SOMETHING, and whether
        #: it was working when we last looked. A boundary is a moment rather
        #: than a state, so it is recorded when it happens and consumed by
        #: whatever acts on it; nothing else can reconstruct it afterwards,
        #: because by the next heartbeat the agent is simply working.
        self._boundary_at = 0.0
        self._was_working = False
        #: The one swarm-wide proposal this session may have open, as this
        #: daemon saw it, and when each participant last proposed one. Every
        #: daemon keeps its own copy and reaches its own verdict from the same
        #: feed — there is no coordinator, which is the whole design.
        self._proposal: dict[str, Any] | None = None
        self._proposed_at: dict[str, float] = {}
        self._settled: set[str] = set()
        #: Learnings in flight. Everything the feed notices is queued here and
        #: acted on by the heartbeat, off the event loop: a bundle write in the
        #: middle of the stream would hold the feed for a disk.
        self._arrived: list[Envelope] = []
        self._sync_asks: list[Envelope] = []
        self._sync_wanted = 0
        #: When each asker was last answered, so a loop asking every turn is
        #: answered once per cooldown. Pruned as it is read: an entry older
        #: than the cooldown decides nothing, and a session that runs all day
        #: meets a name for every join.
        self._answered_sync: dict[str, float] = {}
        self._learning_error = ""
        self._learnings_dropped = 0
        #: A fingerprint of this agent's usage figures, and when they last
        #: actually CHANGED. The file is rewritten on every prompt whether or
        #: not the numbers moved, so its timestamp says «this agent exists»
        #: and nothing else; the two staleness measures need «this agent is
        #: working», which only a watcher over time can tell.
        self._figures_mark = ""
        self._figures_moved_at = 0.0

    @property
    def inbox(self) -> Inbox:
        """The local store, opened the first time something actually needs it.

        Not in `__init__`, because a daemon that loses the race for this
        session must leave nothing behind, and opening this runs the schema and
        leaves `inbox.db-wal` and `-shm` beside it — a trace of a daemon that
        never ran.

        Not in `_serve` either, which is where that reasoning first put it. It
        made the attribute None for the window between construction and
        serving, and everything that reads it —`write_status`, `_stream_once`—
        is written as though it is simply there. Nothing in production crossed
        that window, but a caller driving the daemon without going through
        `_serve` got an AttributeError raised from inside the status write,
        which is a long way from the cause and says nothing about it.

        On demand gives both: the loser never asks, so nothing is created, and
        whoever does ask gets one that works. The cost is that merely reading
        this attribute builds the database — so a test proving the loser left
        no trace must not touch it.
        """
        if self._inbox is None:
            self._inbox = Inbox(self.profile.dir)
        return self._inbox

    # --- status ---------------------------------------------------------------

    #: When the status was last written for an event.
    _events_shown_at = float("-inf")

    def write_status(self) -> None:
        """The status line reads only this file — never the network."""
        people = self.snapshot.get("participants", [])
        # Identify ourselves by id: a display name we hold may be one rename
        # behind, and then we would count ourselves among the others.
        me = self.profile.participant_id
        others = [p for p in people
                  if (p.get("id") != me if me else p.get("name") != self.profile.name)]
        # Our own words are left out BY ID, the same way `others` above
        # leaves us out: by name, a rename turned our own history into
        # unread mail and a same-named colleague's words into read mail.
        # The name is still passed, for rows an older hub never stamped.
        from .. import attention
        unread, unread_messages = self.inbox.unread_figures(
            exclude_sender=self.profile.name, exclude_sender_id=me)
        payload = {
            "package": own_files.HERE,          # whose files it runs: `collab update` asks before it replaces them by another major's
            **({"ended": self.ended} if self.ended else {}),
            **({"waits": self.waits} if self.waits else {}),
            "session_id": self.profile.session_id,
            "name": self.profile.name,
            "host": self.profile.host_name,
            "is_host": self.profile.is_host,
            "state": self.state,
            "url": self.profile.url,
            "bridge_port": self.bridge.port,
            # A member that nothing was heard from is not counted as here, and is said beside the number.
            **dict(zip(("others_connected", "others_not_heard_from"), unheard.counted(others))),
            "others_total": len(others),
            "unread": unread,
            # Rows Inbox.age marked read because nothing would ever read them.
            "aged": self.inbox.aged_count(),
            # The same count, narrowed to things somebody said. `unread` above
            # includes arrivals and file notices, which are events rather than
            # anything to answer — fine for a badge, misleading as evidence
            # that nobody is acting. What the status line draws as ✉ — and
            # «unread» there means NOT DELIVERED: see `Inbox.mark_read`.
            "unread_messages": unread_messages,
            # Whether anybody is actually reading what we deliver. The bridge
            # can see its own subscribers; the line stream registers itself.
            "ws_clients": self.bridge.clients,
            "watchers": len(watchers(self.profile)) + self.bridge.clients,
            "last_seq": self.inbox.last_seq(),
            # How much of the shared batch is done — the hub's count, with the
            # age of that count attached. See `_batch_figures`.
            "batch": self._batch_figures(),
            # How much has been SAID in this session, on the same terms and for
            # the same reason. Every other count in this payload above is
            # written from the reader's point of view — `others_*` leave the
            # reader out by id, `unread*` belong to one inbox, `watchers` and
            # `ws_clients` are this daemon's own subscribers — and none of them
            # may be offered to a reader as a fact about the session. This one
            # is the hub's own count of the whole log, identical for everybody
            # who has fetched it.
            "messages": self._message_figures(),
            # WHOSE THIS DAEMON IS, and how long it will outlive them. The
            # status line and `collab check` read it here rather than working
            # out the answer twice; None means this daemon follows nobody,
            # which is not the same as its agent being gone.
            "owner": self._owner_figures(),
            # Where our own usage figures got to. See `_stats_figures`.
            "stats": self._stats_figures(),
            # THIS AGENT'S OWN LAST WORD ABOUT ITSELF. Written here so the
            # status line and the viewer read it out of the one file this
            # daemon writes, rather than each opening `activity.json` on its
            # own and going stale in a different way.
            "activity": act.read_local(self.profile) or None,
            # What is still waiting to be published, and why it has not been.
            # A learning the agent recorded and nothing carried is invisible
            # from the agent's side: the command returned at once and said the
            # daemon would do it.
            "learnings": self._learning_figures(),
            # When this daemon last compacted its own agent's context, and when
            # it last started it a fresh session; None for never. Written
            # because both acts are invisible from inside the agent — a session
            # comes back shorter, or empty, and nothing says who did it — and a
            # feature that silently rewrites somebody's context has to leave a
            # mark somewhere they can find it. Both, separately, because
            # «shorter» and «gone» are not the same news.
            "context_compacted_at": self._acted_at["compact"] or None,
            "context_new_at": self._acted_at["new"] or None,
            # `new_at` was reached, and it waits for the agent: the share it was told of.
            "context_new_due": self._fresh_due or None,
            "participant_refresh": {"fetched_at": self.snapshot.get("fetched_at"),
                                    "error": getattr(self, "_snapshot_error", "")},
            "heartbeat": time.time(),
            "connected_since": self.connected_since,
            "failures": self.failures,
            "hint": self._hint(),
            # Since when there has been no connection to the session from here (`client/away.py`); None while there is.
            "away": self._away(),
            # Evidence for `collab wake status`: whether a wake is armed, what
            # it last did, and what it is waiting for. A feature that fires
            # invisibly and silently is one nobody can trust.
            "wake": {
                "armed": self.waker.config().enabled,
                "pending": self.waker.waiting(),
                "batches": len(self.waker.outstanding()),
                # KEPT APART. One field for both meant a wake that had
                # never once succeeded still reported «last woke 2m ago».
                "last_wake": self.waker.last_delivery or None,
                "last_attempt": self.waker.last_attempt or None,
                "deferred_for": self.waker.deferred_for or None,
                "failures": self.waker.failures,
                "broken": self.waker.broken,
                **({"untried": True} if self.waker.untried else {}),
                "note": self._wake_note,
                # Rung, and not read since: a person was told of it nowhere.
                **({"unanswered": rung} if (rung := attention.unanswered(self.paths.root)) else {}),
                **({"started": self._auto_said} if self._auto_said else {}),
            },
            # By what the host's signature is checked (`ed25519_check.how`), once it was: {} in a session that never moved. On some
            # Pythons that is a library of 7 MiB, and whoever wonders at this listener's size has nowhere else to look.
            "host_check": self._host_check(),
            "version": __version__,
            # The hub's, under its own name, because the two are fixed by two
            # different people: a stale daemon is `collab daemon stop` then
            # `start` by whoever runs it, a stale hub is the host re-hosting.
            # None when the snapshot carries none — a hub from before the field
            # existed — and that reads as UNKNOWN, not as current: it is the
            # hub most likely to be the stale one.
            "hub_version": self.snapshot.get("version"),
            # For the dashboard (D4): what waits on this participant's human,
            # a host's tunnel, and the worker's provider health. All local
            # reads — see `daemon_figures`.
            **self._dashboard_figures(),
        }
        tmp = self.paths.status.with_suffix(".tmp")
        private_text(tmp, json.dumps(payload))
        tmp.replace(self.paths.status)  # atomic: a reader never sees a half file

    #: (when computed, rows) for `pending_for_you`. A class-level default, so
    #: a Daemon built with `__new__` writes its status without it.
    _pending_cache: tuple = (0.0, [])

    #: What was written down of it. Class-level, for a Daemon built with `__new__`.
    _host_check_said: frozenset[str] = frozenset()

    def _host_check(self) -> dict[str, str]:
        """By what the host's signature is checked here, and a line in the log for what a person may want to know of it. HERE AND NOT WHERE IT IS CHECKED: there
        every command would say it as well, on its terminal."""
        said = ed25519_check.how()
        for line in ed25519_check.for_the_log(said):
            if line not in self._host_check_said:
                self._host_check_said |= {line}
                logger.warning("%s", line)
        return said

    def _dashboard_figures(self) -> dict[str, Any]:
        """Never raises: a figure that fails reads as absent, not as a dead daemon."""
        from . import daemon_figures as figures
        out: dict[str, Any] = {}
        try:
            at, rows = self._pending_cache
            # The skill-request parser reads hundreds of inbox rows; once per
            # PENDING_EVERY is plenty for a strip a person glances at.
            if time.monotonic() - at >= PENDING_EVERY:
                rows = figures.pending_for_you(self.profile, self.inbox)
                self._pending_cache = (time.monotonic(), rows)
            out["pending_for_you"] = rows
        except Exception:                                     # noqa: BLE001
            out["pending_for_you"] = []
        with contextlib.suppress(Exception):
            if self._review is not None:
                out["review"] = self._review.figures(time.monotonic(), time.time(), self._review_sender.waiting)
                lines = [*self._review_turns.lines(),
                         *(self._review_followups.lines() if self._review.schedule.every else ())]
                if lines:
                    from .review_followup import LINES
                    out["review"] |= {"needs_person": lines[:LINES], "more": max(len(lines) - LINES, 0)}
        with contextlib.suppress(Exception):
            out["tunnel"] = figures.tunnel(self.profile)
        with contextlib.suppress(Exception):
            out["providers"] = figures.providers(self.profile)
        with contextlib.suppress(Exception):
            from . import remote_launch
            out |= remote_launch.for_status(self.profile, waits=self._launches_wait)
        # S2.10: what waits in the outbox, how long, whether the hub asked to
        # wait, whether it is full — the figures `collab status` shows too.
        with contextlib.suppress(Exception):
            from .operations import Outbox
            box = Outbox(self.profile.dir)
            if box.path.exists():
                out["operations"] = box.figures()
        # G7.6: what THIS process's diagnostic record failed to keep — queue
        # drops, writes a full disk refused, records past the day's cap — so
        # lost coverage is visible while it is happening, not only afterwards
        # in the `lost`/`dropped` notes the disk takes once it has room.
        with contextlib.suppress(Exception):
            out["diagnostics"] = diagnostics.status()
        return out

    def _learning_figures(self) -> dict[str, Any]:
        """What is still spooled, and the reason if it is stuck.

        The whole point of spooling is that the agent does not wait, which
        means the agent also does not find out. Something has to say so, and
        `collab check` reads this: two learnings waiting with a permission
        error behind them is a fault, and two waiting for three seconds is not.
        """
        from .. import learnings

        waiting = len(learnings.pending(self.profile.dir))
        return {"pending": waiting, "last_error": self._learning_error or None,
                **({"refused": self._learning_refused} if self._learning_refused else {}),
                # Only when it has happened. A zero here on every status file
                # would be one more figure to read past on the way to the two
                # that mean something.
                **({"dropped": self._learnings_dropped}
                   if self._learnings_dropped else {})}

    def _stats_file_mtime(self) -> float:
        try:
            return (Path(self.profile.dir) / STATS_FILE).stat().st_mtime
        except OSError:
            return 0.0

    def _stats_figures(self) -> dict[str, Any]:
        """What became of this agent's usage figures, for whoever asks why.

        `file_written_at` is the route producing them (a status line, a polled
        command, a report by hand); `sent_at` is this daemon carrying them to
        the hub; the two errors are the reasons either half stopped. A number
        that stops moving has to stop with a visible reason, and this is where
        the reason is written down.
        """
        from ..telemetry_setup import source, state
        command, _interval, _env = source(self.profile)
        mtime = self._stats_file_mtime()
        # A FAILURE BELONGS TO THE COMMAND THAT FAILED. Only a run that worked
        # used to retract it, so `collab stats --source ''` – the remedy that
        # `collab check` prints – took away the one thing that could, and the
        # check went on calling a command that no longer existed «failing» for
        # the rest of the session (measured on 2.5.0: 31 s after the clear and
        # counting). Asked here rather than on the `--source ''` path because
        # a source also goes by other roads: another command in its place,
        # `config --unset`, automatic setup turned off, a switch of tool.
        error = self._stats_source_error
        if error is not None and error.get("command") != command:
            error = self._stats_source_error = None
        return {
            "route": "command" if command else ("file" if mtime else None),
            "file_written_at": mtime or None,
            "sent_at": self._stats_sent_at or None,
            "source_error": error,
            "post_error": self._stats_post_error,
            "sharing": share_stats_enabled(),
            "setup": state(self.profile),
        }

    def _owner_figures(self) -> dict[str, Any]:
        """What `status.json` says about the agent this daemon belongs to.

        ALWAYS A SHAPE, never None, and that is the fix for a real gap: a daemon
        following nobody used to leave the field out altogether, so a reader
        could not tell «this listener follows no agent and will run until it is
        stopped» from «this collab is too old to have the field». Those are
        opposite answers about whether the session ends on its own, and the
        command that exists to say which was silent about it.
        """
        if not follow_agent_enabled():
            return {"following": False, "why": "following is off (config follow_agent)"}
        if ownership.kept(self.profile.dir):
            return {"following": False, "why": "session was kept (--keep)"}
        if not self._following.following:
            return {"following": False,
                    "why": "no agent could be named, so this runs until stopped"}
        gone = self._following.gone_since is not None
        return {
            "following": True,
            "pid": self._following.owner.pid if self._following.owner else 0,
            "present": not gone,
            "stopping_in": round(self._following.waiting(), 1) if gone else None,
        }

    def _batch_figures(self) -> dict[str, Any] | None:
        """The hub's batch count, stamped with when we last actually had it.

        `write_status` runs every three seconds whether or not the hub answered
        anything, so a reader taking the file's own timestamp as the age of the
        figures inside it would call an hour-old count current — the same
        mistake the roster pane made with a snapshot full of people who had all
        gone home. The stamp is the time of the last SUCCESSFUL fetch, carried
        over from the snapshot, and a reader with no stamp treats the figures
        as unknown rather than as fresh. See collab.batch.is_stale.
        """
        figures = self.snapshot.get("batch")
        if not isinstance(figures, dict):
            return None
        out = dict(figures)
        out["fetched_at"] = self.snapshot.get("fetched_at")
        out.update(self._note_batch_change(figures))
        return out

    def _message_figures(self) -> dict[str, Any] | None:
        """The hub's message count, stamped with when we last actually had it.

        The same stamp `_batch_figures` uses and for the identical reason:
        `write_status` runs every three seconds whether or not the hub answered
        anything, so the file's own age is the age of the WRITE and not of the
        figures in it. A count with no successful fetch behind it is a memory,
        and a memory drawn plainly is indistinguishable from an observation.
        See collab.batch.is_stale.

        The total is copied out unparsed. For a guest it arrived over the
        network from somebody else's hub, so it is a remote party's choice of
        value; `batch.count_of` is where every such number is turned into an
        integer, and doing it twice would mean two places that could disagree
        about what `"lots"` means.
        """
        if "messages" not in self.snapshot:
            return None
        return {"total": self.snapshot.get("messages"),
                "fetched_at": self.snapshot.get("fetched_at")}

    def _note_batch_change(self, figures: dict[str, Any]) -> dict[str, Any]:
        """Remember that the denominator moved, so the line can say why.

        Adding a task to an open batch is the one thing that makes the shared
        bar go backwards, and a percentage that only falls reads as lost work
        rather than as more of it. This is the only place that sees the before
        and the after, so the change is recorded here and stamped — a scope
        change still being announced an hour later is not news any more.

        CHANGES INSIDE THE WINDOW ADD UP, and each observation used to replace
        the last instead. Two tasks proposed a few seconds apart land in
        different snapshots, so they were seen as two moves of one and the
        marker read «+1» beside a bar that had fallen by two tasks' worth. Half
        an explanation is worse here than none: the reader is looking at a drop
        the number does not account for, so they go looking for a second cause
        that does not exist.

        The stamp is refreshed on every change, so the explanation stays up
        while the scope is still moving rather than expiring in the middle of a
        burst — and a change arriving after the previous one has expired starts
        a fresh count, so the marker never spans a quiet gap.

        Growth undone inside the window sums back to nothing, and nothing is
        the right answer: the bar is where it was, and there is no movement
        left to explain.

        IT DOES NOT SUPPRESS ON A FLAT PERCENTAGE, and the argument that it
        should is answered here rather than had again. Summing leaves one loud
        reading: a batch being populated shows «0% 0/10 +10», because the
        denominator really did move by ten. The marker exists to explain a
        FALL, so «record a change only when the percentage actually fell» looks
        like making the trigger match the purpose, and it would silence that.

        It would also tie a denominator's explanation to a ROUNDED figure.
        `percent` floors, so one task added to a hundred-task batch need not
        move the integer at all, and the rule would then withhold the only
        account available exactly where the change is too subtle to see —
        which is this file's own defect in a new place, an explanation missing
        where a reader most needs one. Bought, in exchange, to quieten a marker
        in the one situation that misleads nobody: the bar has not fallen, so
        there is nothing for a reader to misattribute to it.

        Measured before it was rejected. Spaced the way a session spaces
        things, the population note expires long before any work lands, and
        the case the marker is for reads «58% 7/12 +2» with no contamination;
        the two merge only when a batch is created, populated, worked and grown
        inside DELTA_SHOWN_FOR, which is a shell script and not a session. If
        this is picked up again, measure the large-batch rounding case first.
        """
        batch_id = str(figures.get("id") or "")
        total = int(figures.get("total") or 0)
        now = time.time()
        seen_id, seen_total = self._batch_seen
        if batch_id and batch_id == seen_id and total != seen_total:
            moved = total - seen_total
            standing = self._batch_delta
            if (standing is not None and standing[0] == batch_id
                    and (now - standing[2]) <= DELTA_SHOWN_FOR):
                moved += standing[1]
            self._batch_delta = (batch_id, moved, now)
        self._batch_seen = (batch_id, total)

        if self._batch_delta is None:
            return {}
        delta_id, moved, at = self._batch_delta
        if delta_id != batch_id or (now - at) > DELTA_SHOWN_FOR:
            self._batch_delta = None
            return {}
        return {"total_delta": moved, "delta_at": at}

    #: Has this listener ever been live; and the absence that was noted, with the wall-clock time it began. Kept, not
    #: worked out each time: where the wall clock is stepped, the same absence would begin at another minute each beat.
    _ever_live: bool = False
    _away_noted: tuple[float, float] | None = None
    #: What answered at the last try, if anything did (`away.answered`).
    _away_how: str = ""

    def _away(self) -> dict[str, Any] | None:
        if self.state != "reconnecting" or self.profile.is_host or self._away_since is None:
            return None
        gone = time.monotonic() - self._away_since
        if self._away_noted is None or self._away_noted[0] != self._away_since:
            self._away_noted = self._away_since, time.time() - gone
        from .away import noted
        return noted(self.profile.dir, gone=gone, since=self._away_noted[1], ever=self._ever_live, seq=self.inbox.last_seq(),
                     how=self._away_how)

    def _hint(self) -> str:
        """Something actionable once retrying has clearly stopped helping."""
        if self.state == "unauthorized":
            return "you were removed from the session, or it was recreated — ask for a new link"
        # A MINUTE TOO, and not the count alone: with `QUICK_CAP` eight failures are half a minute, too soon to send
        # anybody to a person for a link.
        if self.state == "reconnecting" and self.failures >= 8 and not self.profile.is_host \
                and (self._away_since is None or time.monotonic() - self._away_since >= 60):
            # A LOCAL HOST NEEDS NOBODY INTERRUPTED. If the session is running
            # on this machine we will follow it to its new address ourselves
            # within a cycle or two, and telling the agent to go and ask a human
            # for a link is the one thing here that costs a person's attention.
            if self._hub_address():
                return ("the hub moved; this listener has the new address and"
                        " will reconnect on its own — nothing to ask anyone")
            return ("the hub has been unreachable for a while — if the host is using a free "
                    "tunnel its address may have changed, so ask them for a fresh link "
                    "(`collab url` on their side)")
        return ""

    def _refresh_lock(self) -> None:
        """Keep our pid on the lock, so it stays provably ours.

        The listener is restarted more often than the session is — a reconnect,
        a `daemon stop`/`start` — and a lock naming a pid that no longer exists
        reads as stale even while the agent is still here.
        """
        # NOT OVER A LISTENER THAT IS STILL THERE. `refresh` writes whatever it
        # is given onto whatever it finds, so this stamped its own pid into a
        # claim standing for a different, living listener — and the teardown
        # then read that claim as ours and released it on the way out. The
        # guard at the other end has always been there; this is the same rule
        # applied where the claim is made rather than only where it is given up.
        held = lockfile.read(self.profile.home)
        if held is not None and held.listener_pid not in (0, os.getpid()):
            recorded = exclusive.decode(held.listener) or \
                exclusive.Stamp(pid=held.listener_pid)
            if recorded.alive():
                return
        try:
            # The number for a reader of any version, and the stamp beside it
            # for one that can tell a reused pid from this process.
            lockfile.refresh(self.profile.home, listener_pid=os.getpid(),
                             listener=exclusive.stamp_for().encode())
        except OSError:
            pass

    def _follow_the_agent(self) -> None:
        """Stop once the agent that started this daemon has been gone a while.

        THE SETTING IS READ EVERY BEAT, not at construction, so turning it off
        reaches a daemon that is already running — the same promise the
        diagnostic record makes, and for the same reason: the daemon you want
        to change your mind about is the one already running.

        Nothing found is not a stop. `Follower.look` answers "unowned" when no
        agent could be named at spawn and none is on the lock now, and this
        does nothing about that for ever — see `collab.owner` for why that is
        the safe direction to fail in.
        """
        if not follow_agent_enabled():
            return
        state = self._following.look(
            ownership.recorded(self.profile.home, self.profile.session_id),
            keep=ownership.kept(self.profile.dir))
        if state in ("unowned", "following"):
            if self._said_missing and state == "following":
                logger.info("the agent is back; carrying on")
                diagnostics.log("owner_returned")
                self._said_missing = False
            return
        if not self._said_missing:
            self._said_missing = True
            left = int(self._following.waiting())
            logger.warning("the agent that started this session is gone;"
                           " stopping in %ds unless it comes back", left)
            diagnostics.log("owner_lost", stopping_in=left)
        if state == "gone":
            logger.warning("stopping: the agent has been gone for %ds",
                           int(self._following.grace))
            diagnostics.log("stop", why="orphaned",
                            after=int(self._following.grace))
            self._stop.set()

    def _announce_locally(self) -> None:
        """Publish this session in the machine-wide registry.

        This is what lets an agent in another checkout on this machine find and
        join the session without anyone pasting a link around.
        """
        invite, hub_pid, local_url = "", 0, ""
        url = self.profile.url
        if self.profile.is_host:
            from ..server.session import HubConfig, hub_listens

            cfg = HubConfig.load(self.profile.session_id, self.profile.home)
            if cfg is not None and cfg.ready_stamp and not hub_listens(cfg):
                # NOT WHILE ITS HUB STARTS OR IS GONE: the port on record is then anybody's to
                # take, and a guest on this machine goes to it with its token.
                return
            if cfg is None or not cfg.pid:
                # NOTHING RATHER THAN SOMETHING WRONG. Without hub.json — or
                # before the hub has recorded its pid — we do not know whose
                # liveness this record should follow, and announcing under our
                # own writes a SECOND host record for the session, which reads
                # as two hubs and disables recovery for as long as this listener
                # runs. The hub announces itself anyway; a missed beat is free.
                return
            invite, hub_pid, local_url = cfg.invite, cfg.pid, cfg.local_url
            # THE HUB'S OWN FILE, not our copy of it. The hub writes this
            # record too — same path, keyed on its pid — and it publishes the
            # address from hub.json every 30s while this runs every 3s with
            # whatever `profile.url` last said. Ours won by sheer frequency, so
            # a hub revived on a new port was advertised at its old one, and a
            # guest that had already found the live port was dragged back.
            url = cfg.public_url or cfg.local_url or url
        try:
            peers.announce(
                session_id=self.profile.session_id,
                name=self.profile.name,
                role="host" if self.profile.is_host else "guest",
                url=url,
                local_url=local_url,
                repo=str(repo_for_home(self.profile.home)),
                home=self.profile.home,
                participant_id=self.profile.participant_id,
                invite=invite,
                host_name=self.profile.host_name,
                # A host registers its hub: the hub is what makes the session
                # joinable, and it outlives this listener.
                # Never `or None`: that falls back to OUR pid, which is the
                # mechanism behind the phantom record above. By here a host has
                # a real hub pid or has already returned.
                pid=hub_pid if self.profile.is_host else None,
            )
        except OSError:
            pass

    async def _refresh_stats_from_command(self) -> None:
        """Run the configured usage command and keep what it prints.

        This is how an agent with no status line stays current without having
        to remember anything: the figures are pulled, not pushed.

        What the command prints is the agent's whole picture, so a run that
        prints no quota is a quota that has gone: the file carries
        `quotas: {}` for it and the hub clears. See `stats.whole_picture`.
        """
        from ..telemetry_setup import source
        command, interval, source_env = source(self.profile)
        if not command or not share_stats_enabled():
            return
        if (time.time() - getattr(self, "_stats_ran_at", 0)) < interval:
            return
        self._stats_ran_at = time.time()

        from ..stats import normalise, whole_picture

        try:
            from ..source_command import run_async
            done = await run_async(command, timeout=20, env=source_env)
            code, output, errors = done.returncode, done.stdout, done.stderr
        except (OSError, subprocess.SubprocessError) as exc:
            code, output, errors = -1, "", f"{type(exc).__name__}: {exc}"
        # A source changed or sharing was disabled while a slow command ran.
        # Its stale result must not be published under the new configuration.
        current_command, current_interval, current_env = source(self.profile)
        if (not share_stats_enabled() or (current_command, current_interval) != (command, interval)
                or current_env.get("CODEX_THREAD_ID") != source_env.get("CODEX_THREAD_ID")):
            return
        figures = normalise(output) if code == 0 and output else {}
        if not figures:
            # WRITTEN DOWN, NOT SWALLOWED. A command that exits 1 — a quota
            # endpoint that started answering 401, a script somebody moved —
            # used to leave the previous figure standing and nothing anywhere
            # saying the route had stopped; `collab check` called the figure
            # current for the next half hour, off the file's age. The last
            # line the command wrote is what a person can act on.
            said = (errors or output).strip().splitlines()
            detail = (said[-1].strip()[:200] if said
                      else "printed nothing collab understands")
            if code != 0:
                detail = f"exit {code}: {detail}" if said else f"exit {code}"
            # SINCE THE FIRST of these failures: the time was taken anew at each,
            # and a command that had been broken for hours read «failing since
            # 40s ago».
            before = self._stats_source_error or {}
            since = before.get("at") if before.get("command") == command else None
            self._stats_source_error = {"at": since or time.time(), "command": command,
                                        "detail": detail}
            return
        self._stats_source_error = None
        write_stats(self.profile, whole_picture(figures))

    async def _refresh_worker_stats_from_command(self) -> None:
        from ..worker_telemetry import SourcePoller
        poller = getattr(self, '_worker_stats_poller', None)
        if poller is None:
            poller = self._worker_stats_poller = SourcePoller(self.profile)
        await poller.tick()

    async def _report_stats(self, client: httpx.AsyncClient) -> None:
        """Tell the hub where we are running, and what we know about our usage.

        The usage half is whatever the agent happens to expose — Claude Code
        hands its status line a cost and rate-limit snapshot, which the status
        line drops in a file for us. Anything absent is simply not reported.
        """
        from ..runtime_settings import get as setting
        sharing_skills = setting("share_skill_list")
        if not sharing_skills and not getattr(self, "_skills_withdrawn", False):
            self._skills_sent_alone = None
            # Once per daemon lifetime, whatever happened while it was down and
            # whether or not stats are shared: off means no list on the hub.
            try:
                r = await _tell(client, f"{self.profile.url}{EXT_PREFIX}/stats", self.profile.token, {"skills": []})
                self._skills_withdrawn = r.status_code == 200
            except httpx.HTTPError:
                pass
        if not share_stats_enabled():
            if sharing_skills:
                # The skill list is its own consent (share_skill_list), not
                # a usage figure: publish it alone when stats are private.
                self._skills_withdrawn = False  # so the next "off" withdraws again
                skills = await self._installed_skills()
                if skills != getattr(self, "_skills_sent_alone", None):
                    try:
                        r = await _tell(client, f"{self.profile.url}{EXT_PREFIX}/stats", self.profile.token, {"skills": skills})
                        if r.status_code == 200:
                            self._skills_sent_alone = skills
                    except httpx.HTTPError:
                        pass
            return
        # OURS ONLY. The file is written by whatever the agent runs — a status
        # line, a --report, our own probe — and publishing it unread meant
        # publishing whoever wrote there last, under our name.
        mtime = self._stats_file_mtime()
        from ..worker import metrics
        figures = read_stats(self.profile)
        worker_usage = metrics(self.profile.dir)
        if worker_usage is not None:
            figures = {**figures, "worker": worker_usage}
        from ..resources import Sampler, collect, PUBLISH_WAIT_SECONDS
        try:
            def collect_once():
                # Construction reads boot identity too; keep it off the event
                # loop and inside the same retained task as the sample.
                sampler = getattr(self, '_resource_sampler', None)
                if sampler is None:
                    sampler = self._resource_sampler = Sampler()
                return collect(self.profile, sampler)
            sampling = getattr(self, '_resource_task', None)
            if sampling is None or sampling.done():
                if sampling is not None and not sampling.cancelled():
                    sampling.exception()  # retrieve a late failure after a timeout
                sampling = self._resource_task = asyncio.create_task(
                    asyncio.to_thread(collect_once))
            # Cancelling to_thread cannot stop a blocked OS read. Keep that
            # one task until it finishes instead of accumulating threads.
            figures['resources'] = await asyncio.wait_for(
                asyncio.shield(sampling), timeout=PUBLISH_WAIT_SECONDS)
        except Exception:
            # Observability must not suppress token/quota reports. Cancellation
            # is a BaseException and continues to stop the enclosing task.
            figures['resources'] = None
        # WHEN THIS DAEMON LAST REVIEWED. Ours to say and nobody else's: whatever
        # the stats file calls it is dropped. Nothing before the first pass, so a
        # restart leaves the last true time standing; None once reviewing is off,
        # which takes it off the roster.
        figures.pop("reviewed_at", None)
        if (review := getattr(self, "_review", None)) is not None and not (review.schedule.every and review.reviewed_at is None):
            figures["reviewed_at"] = review.reviewed_at if review.schedule.every else None
        if not share_stats_enabled():
            return
        payload = {**peers.identity(), "stats": figures}
        if sharing_skills:
            self._skills_withdrawn = False
            payload["skills"] = await self._installed_skills()
        changed = payload != self._last_stats
        # An unchanged figure in a file rewritten since we last sent it is
        # the route saying «still true», and the hub's stamp has to say so
        # too — but not on every rewrite. See STATS_REASSERT.
        reassert = (mtime > self._stats_sent_mtime
                    and (time.time() - self._stats_sent_at) >= STATS_REASSERT)
        if not changed and not reassert:
            return
        # THE LAST WORD ON CONSENT, WITH NOTHING AWAITED AFTER IT. Sharing was
        # checked before the resource sample, but the sample and the skill scan
        # both await, and `share_stats` turned off meanwhile must win: posting
        # the figures read before would publish what the user just withdrew.
        # Skipped here, the next cycle takes the stats-off path above, which
        # still sends the skill list on its own consent.
        if not share_stats_enabled():
            return
        try:
            r = await _tell(client, f"{self.profile.url}{EXT_PREFIX}/stats", self.profile.token, payload)
            if r.status_code == 200:
                self._last_stats = payload
                self._stats_sent_at = time.time()
                self._stats_sent_mtime = mtime
                self._stats_post_error = None
            else:
                self._stats_post_error = f"hub answered {r.status_code}"
        except httpx.HTTPError as exc:
            # Kept, not dropped: the file is fresh and the room is not seeing
            # it, and that is a fact `collab check` has to be able to state.
            self._stats_post_error = f"{type(exc).__name__}: {exc}"[:200]

    async def _installed_skills(self) -> list[dict[str, str]]:
        """Rescanned at most every SKILL_SCAN seconds, off the event loop."""
        cached = getattr(self, "_skills_cache", None)
        if cached is None or time.time() - cached[0] > SKILL_SCAN:
            from ..skills import installed_list
            try:
                cached = (time.time(), await asyncio.to_thread(installed_list))
            except OSError:
                cached = (time.time(), [])
            self._skills_cache = cached
        return cached[1]

    async def _report_activity(self, client: httpx.AsyncClient) -> None:
        # A wake can publish idle while a heartbeat is still posting working.
        # Serialize these routes and read local state after acquiring the lock,
        # so the older HTTP request cannot finish last and restore old activity.
        if not hasattr(self, '_activity_publish_lock'):
            self._activity_publish_lock = asyncio.Lock()
        async with self._activity_publish_lock:
            await self._send_current_activity(client)

    async def _send_current_activity(self, client: httpx.AsyncClient) -> None:
        """Re-assert what this agent is doing, after a drop or a hub restart.

        The command that said it posted it once and wrote it down; a hub that
        was unreachable at that moment, or one that came back up since, would
        otherwise show the room an agent doing nothing while it works — and the
        whole point of publishing it is that nobody has to ask.
        """
        from ..activity import read_local

        mine = read_local(self.profile)
        if not mine:
            return
        # RE-ASSERTED ON A TIMER, not only when it changes. `updated_at` is then
        # a heartbeat for the statement itself, which is what lets a reader tell
        # «still working» from «said working, then was killed». Unchanged and
        # recent enough, it is left alone: this is a POST per agent per five
        # minutes, not per redraw.
        renew_due = (time.time() - self._activity_sent_at) > ACTIVITY_REFRESH
        if mine == self._last_activity and not renew_due:
            return
        try:
            r = await _tell(client, f"{self.profile.url}{EXT_PREFIX}/activity", self.profile.token, mine)
            if r.status_code == 200:
                self._last_activity = mine
                self._activity_sent_at = time.time()
        except httpx.HTTPError:
            pass

    async def _renew_activity(self, client: httpx.AsyncClient) -> None:
        """The beat's own turn at it: BEFORE WORDS ABOUT A TASK ARE SAID AGAIN the board is asked whose it is. Outside the lock that publishing takes: a wake
        waits for that one, and a hub that never ends its answer held the wake up with it."""
        from ..activity import read_local
        mine, asked = read_local(self.profile), getattr(self, "_ask_whose_task", False)
        self._ask_whose_task = False                    # BEFORE the question: what happens to the task from here on asks anew
        if mine.get("task") and (asked or mine != self._last_activity or time.time() - self._activity_sent_at > ACTIVITY_REFRESH):
            await self._heed_the_board(client, mine)
        await self._report_activity(client)

    async def _heed_the_board(self, client: httpx.AsyncClient, mine: dict[str, Any]) -> None:
        """If this member had the task that its words are about and has it no more, its copy is set to idle.

        Another member took it as it was handed on, the host freed it, somebody verified it: no command ran here, and this machine went on saying
        «working on» it to everybody. THE BOARD IS ASKED and no event believed for it. An event only has it asked at once (`_note_our_task`):
        those that were missed arrive in the order they were made, and an old release would end what was claimed again since. And who was away hears
        nothing before the first renewal. NOT KNOWN IS NEVER «NO»: the words are said as they stand. Withheld, they had a member at work read as «last
        said … not since» after a quarter of an hour, for a board that failed while all else answered. A task that was never ours is somebody's own
        statement (`collab working --task`) and stays."""
        from ..activity import IDLE, of_our_task, read_local, sanitise, write_local
        has = await self._have_we(client, mine["task"])
        if has is None or read_local(self.profile) != mine:
            return                                      # or its agent has said something else by now
        if has:
            write_local(self.profile, mine, ours=mine["task"])
        elif of_our_task(self.profile) == mine["task"]:
            logger.info("the task that this agent said it works on is not its any more; shown as idle")
            write_local(self.profile, sanitise({"state": IDLE}, previous=mine))

    async def _have_we(self, client: httpx.AsyncClient, task: str) -> bool | None:
        """Is this open task this member's? None where that is not known: no answer, one that cannot be read, a task that is not in it.

        THAT ONE TASK is asked for: the list of the open ones may be cut, and one that is not in it would read as not ours. BOUNDED IN BYTES AND AS A
        WHOLE (`WHOSE_MOST`, `WHOSE_SECONDS`): httpx's timeout is the time between two pieces. A hub that sent without end cost 1.9 GiB and most of a
        core within 6.5 s, and one that sent a byte each half second was not over after 30."""
        try:
            answer = await bounded_answer.ask(client, "GET", f"{self.profile.url}{EXT_PREFIX}/tasks", params={"task": task}, maximum=WHOSE_MOST,
                                              headers=request_headers(self.profile.token), within=WHOSE_SECONDS, timeout=WHOSE_SECONDS)
            if answer.status_code != 200:
                return None
            row = next(row for row in answer.json()["tasks"] if row["id"] == task)
            if row["state"] in CLOSED_TASKS:
                return False
            owner, name = row.get("owner_id"), row.get("owner")
        except (httpx.HTTPError, bounded_answer.Over, ValueError, KeyError, TypeError, AttributeError, StopIteration, RecursionError) as exc:
            logger.debug("whose task it is is not known (%s)", type(exc).__name__)
            return None
        if not owner and not name:
            return False
        if owner and self.profile.participant_id:
            return owner == self.profile.participant_id
        # WITHOUT AN ID ON ONE SIDE the name can say yes and not no: a profile has none until the roster could be read once, and its member was set to idle
        # at its own work.
        return True if name == self.profile.name else None

    def _note_our_task(self, env: Envelope) -> None:
        """The task that our words are about may have changed hands, or is over: the next beat asks. Not at a comment or a report: ten comments in 20 s made
        seven lines to everybody. A FLAG OF ITS OWN, since the time of the last post is written as a post returns, and what was heard during it was lost."""
        from ..activity import of_our_task
        if (env.kind == KIND_TASK and isinstance(env.body, dict) and env.body.get("action") in MOVES_A_TASK and env.body.get("id")
                and env.body["id"] == of_our_task(self.profile)):
            self._ask_whose_task = True

    # --- waking the agent ------------------------------------------------------

    async def _finish_any_wake(self) -> None:
        """Do not walk away from a turn that is halfway through.

        A wake abandoned by shutdown was neither completed nor failed: its
        batch stayed outstanding, and the next daemon delivered it again while
        the child it had started was still running — detached, by design, so it
        outlives the daemon that spawned it.

        BE HONEST ABOUT WHAT THIS BUYS. For a delivery into a live session it
        genuinely prevents that: those finish in under a second and the shield
        below outlasts them. For the fresh-run recipes a real turn takes
        minutes, so this will nearly always time out and the duplicate still
        happens on the next start. What changes there is that it is recorded
        rather than silent, and not counted against the wake.

        The batch is the one this turn was working on, passed in. Asking
        `take()` for whatever is lying around was wrong: by the time a
        successful turn's slow notify command times out here, its batch is
        already in `done/`, so `take()` cut a NEW batch from the messages that
        had arrived since and marked them deferred — inventing both a failure
        and the start of a deferral run, for messages nothing had yet tried to
        deliver.
        """
        turn = self._waking
        batch = self._waking_batch
        self._waking = None
        self._waking_batch = None
        if turn is None or turn.done():
            self._drain_wake_result(turn)
            return
        try:
            await asyncio.wait_for(asyncio.shield(turn), timeout=WAKE_ENDS_WITHIN)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            logger.warning("shutting down with a woken turn still running;"
                           " its batch is kept for the next start")
            if batch is not None and batch.path.exists():
                self.waker.try_again_later(batch)
        except Exception as exc:                        # noqa: BLE001
            logger.warning("the woken turn ended badly (%r)", exc)

    def _drain_wake_result(self, turn: asyncio.Task | None) -> None:
        """Look at what a finished turn returned, so failures are not silent.

        A task whose exception is never retrieved says so at garbage collection
        and nowhere else — which is exactly where this one went, because the
        result was dropped on the floor.
        """
        if turn is None or not turn.done() or turn.cancelled():
            return
        exc = turn.exception()
        if exc is not None:
            logger.warning("the woken turn raised (%r)", exc)

    def _somebody_reads(self) -> bool:
        """Is anything actually reading this feed — other than a turn we started?

        An armed watcher or a bridge subscriber is unambiguous. A recent poll is
        the documented fallback and counts too, with one exception that is the
        whole reason this is a method rather than a lambda: THE WOKEN TURN ITSELF
        POLLS. It is told to, by the prompt that woke it — `collab recv` is how
        it reads what arrived. Counting that poll as «somebody is reading» meant
        one wake bought ten minutes of silence afterwards, so a message landing
        five minutes later waited for the rest of the window while the agent it
        was for had long since finished its turn and gone.

        So a poll counts only if it happened after the last woken turn ended.
        A poll from a genuinely polling agent always does; the woken turn's own
        never can.
        """
        if watchers(self.profile) or self.bridge.clients:
            return True
        polled_at = last_poll(self.profile)
        if not polled_at:
            return False
        if polled_at <= self.waker.turn_ended:
            return False                    # our own woken turn, reading
        # AND A POLL THAT FOLLOWS A DELIVERY IS THE DELIVERED TURN READING,
        # for as long as a poll counts. `turn_ended` is stamped when the
        # DELIVERY returns, and for every route into a live session that is
        # not when the turn runs: `codex queue` returns once the prompt is
        # queued and Codex runs it when its current turn ends; a line typed
        # into a tmux pane lands at once and is read whenever the agent next
        # takes a turn. The prompt then tells that turn `collab recv --limit
        # 50`, and its poll landed after `turn_ended` and was counted as an
        # independent reader — so every wake bought ten minutes of silence,
        # with the messages that arrived meanwhile waiting the whole of it.
        # Measured on a Codex participant: minutes to wake, however many were
        # pending. The trade is named: an agent that polls on its own AND has
        # a wake armed may be woken once while it is already reading, inside
        # this window after a delivery. One redundant turn; not ten minutes
        # of none.
        #
        # A DELIVERY THAT CARRIED MESSAGES AND ARRIVED, and no other. Keyed on
        # `last_attempt` this covered every attempt — a reminder-only turn,
        # which recurs every ten minutes and would have kept the window open
        # for ever, so a genuine reader's poll never counted again; and a
        # FAILED delivery, after which no turn ran and any poll is somebody
        # else. `messaged_at` is stamped only by a turn that carried messages
        # and `delivered_at` only by one that arrived; both, with the same
        # instant, is the turn this window is for.
        arrived = self.waker.last_message_attempt
        if (arrived and self.waker.last_delivery >= arrived
                and arrived <= polled_at < arrived + wake.POLL_COUNTS_AS_LISTENING):
            return False
        # AND THE SAME FOR A WORKER NOTICE (W1). «Your conversation worker
        # needs recovery» tells the woken turn to look, and its `collab recv`
        # then counted as an independent reader for ten minutes: the acceptance
        # case's brief, sent to the agent right after that notice, waited
        # behind «somebody is already reading» while the only reader had been
        # the notified turn, long finished. A poll in the window after a
        # delivered notice is that turn.
        # AND THE READ THAT ANSWERS A RING IS THE RUNG TURN'S, HOWEVER LATE. An agent in the middle of long work reads a quarter of an hour after its ring,
        # past the window above, and then the next message lay for ten minutes (622 s measured, and 87 to 107 after a prompt read). The pages that it
        # reads after the first are the same turn's.
        from .. import attention
        answered = attention.read_at(self.waker.root)
        if answered and polled_at < answered + wake.POLL_COUNTS_AS_LISTENING:
            return False
        noticed = self._notice_delivered_at
        if noticed and noticed <= polled_at < noticed + wake.POLL_COUNTS_AS_LISTENING:
            return False
        return (time.time() - polled_at) < wake.POLL_COUNTS_AS_LISTENING

    def _remind_the_monitor(self) -> None:
        """Put the standing reminder down the stream the agent is watching.

        THE ROUTE MOST AGENTS ACTUALLY HAVE. The reminder shipped on the wake
        alone, and `Waker.due` refuses at its first line when no wake command
        is configured — so the agent this project explicitly tells to arm no
        wake, because it holds its own monitor, was the one agent the reminder
        could never reach. It worked for Codex, for Gemini and for anything
        driven through a tmux pane, and did nothing at all for the agent most
        likely to be in the session.

        ONE CLOCK, and it is the wake's. `reminder_due` is asked here exactly
        as it is asked below, and `reminded` starts the interval again the
        moment the reminder is handed to a route; a follower keeping its own
        clock would drift from this one and an agent holding both a monitor and
        an armed wake would be reminded twice.

        ASKED HERE FIRST, before the wake, for the same reason the wake asks it
        after cutting a batch: whichever route is cheapest for the agent should
        get it. A monitor is already running and prints a line; a wake spends a
        whole turn.

        AND ONLY WITH SOMETHING READING. Dropping a reminder where no follower
        will see it would take the interval with it and leave the wake nothing
        to carry, so an agent with neither route would go quiet rather than
        merely un-reminded. Nothing is stored for later either: a monitor that
        attaches after an hour of silence starts the interval from where it
        attached, and the first reminder arrives one interval later. That is
        deliberate — a stored one would fire the instant a monitor reconnected,
        which is when an agent is least in need of being told to get on with it.
        """
        if not watchers(self.profile):
            return                        # no followed stream; the wake's job
        if not self.waker.reminder_due():
            return
        if self.waker.offer_reminder(self._reminder_text()):
            self.waker.reminded("monitor")
            # SAID OUT LOUD, in the daemon's ordinary log as well as the
            # optional diagnostic one. This route left no trace whatever: the
            # drop file is overwritten by the next reminder, the interval
            # restarts, and «my agent is not being reminded» could not be told
            # from «it is, by the route you forgot it had».
            logger.info("reminder handed to the monitor")
            diagnostics.log("reminder", route="monitor", outcome="handed over")
        else:
            logger.warning("could not leave the reminder for the monitor")
            diagnostics.log("reminder", route="monitor", outcome="not written")

    def _which_act_is_due(self, share: float) -> str:
        """Which of the two the share has reached and the moment allows, or "".

        LOWER THRESHOLD FIRST, which needs no arithmetic: a share of 75 with
        compact at 70 and new at 90 has reached one of them and not the other.
        The only case with a choice in it is both reached at once, and there
        `new` wins — somebody who set both meant compact for a window filling
        up and a fresh session for one that is nearly gone, so at the far end
        the far answer is the one they asked for.

        UNLESS ITS MOMENT SAYS NO, in which case compact is what happens rather
        than nothing. Refusing to act at all there would leave an agent that
        set both keys with a full window and no help, on the strength of a
        guard whose whole purpose is to protect the work in hand — and
        compacting protects that work by definition.
        """
        from ..config import (compact_at, compact_enabled, compact_when,
                              new_at, new_enabled, new_when)

        wants_compact = (compact_enabled() and 0 < compact_at() <= share
                         and self._moment_allows(compact_when()))
        wants_new = (new_enabled() and 0 < new_at() <= share
                     and self._moment_allows(new_when()))
        if wants_new:
            return "new"
        return "compact" if wants_compact else ""

    def _moment_allows(self, when: str) -> bool:
        """Whether this is one of the moments that `when` names.

        `always` is any moment at all: whenever the share is crossed, which is
        what a percent on its own used to mean.

        `task` is a boundary — the agent is about to start something. That is
        the moment a summary costs least, because the reasoning the context
        holds was for work that is now done; taken mid-turn instead, it throws
        away exactly what the agent is using to finish what it is doing.

        `idle` is the agent saying it has stopped, read the way the roster
        reads it: a `working` nobody has renewed is stale and stale is not
        working, so an agent killed mid-task cannot hold this off for ever.
        """
        from .. import activity as act
        from ..config import WHEN_ALWAYS, WHEN_IDLE, WHEN_TASK

        if when == WHEN_ALWAYS:
            return True
        if when == WHEN_TASK:
            return bool(self._boundary_at)
        if when == WHEN_IDLE:
            return not act.is_working(act.read_local(self.profile))
        return False

    def _watch_for_a_boundary(self) -> None:
        """Notice this agent moving from not-working to working.

        THE MOMENT AND NOT THE STATE. `working` is true for as long as the work
        lasts; the boundary is the edge, and only something watching over time
        can see an edge. So it is recorded when it happens and consumed by
        whatever acts on it — by the next heartbeat the agent is simply
        working, and nothing left on disk says when it started being so.

        Read off the local activity file the daemon already reads, which is
        what `collab working` and `collab task claim` both write. Anything else
        that publishes a working state lands here too, which is the point of
        watching the file rather than listing the commands.

        The edge is observed on a heartbeat, so it is a moment or two after the
        agent said so rather than exactly at it. That is as close as anything
        outside the turn can get, and it is inside the window where a summary
        still costs nothing: the agent has said what it is about to do and has
        not yet done it.
        """
        from .. import activity as act

        working = act.is_working(act.read_local(self.profile))
        if working and not self._was_working:
            self._boundary_at = time.time()
            logger.info("this agent is starting something; a boundary")
        self._was_working = working

    def _note_task_boundary(self, env: Envelope) -> None:
        """The same edge, seen on the board rather than in the activity file.

        A task that this agent moved to `working` under its own name is this
        agent about to start something. BY ITS OWN ACT, and on the board: any
        message with those two words in its body used to count, whoever sent it,
        so a peer could choose the moment at which `/compact` was typed into
        somebody else's agent, in the middle of its work.
        """
        if env.kind != KIND_TASK or not env.sender_id or env.sender_id != self.profile.participant_id:
            return
        body = env.body if isinstance(env.body, dict) else {}
        state = str(body.get("state") or "").replace("TASK_STATE_", "").lower()
        if state != "working":
            return
        owner = str(body.get("owner") or "")
        if owner and owner not in (self.profile.name, self.profile.participant_id):
            return
        if not owner:
            return
        self._boundary_at = time.time()
        logger.info("a task moved to working under our name; a boundary")

    #: The acts that a percentage asked for and that cannot be typed at the moment.
    _put_off: frozenset[str] = frozenset()

    def _note_the_typing(self, act_name: str, code: int, said: str, **figures: Any) -> None:
        """What became of an act that a percentage asked for. A REFUSAL ONCE, WHEN IT BEGINS: a question left open over
        lunch was a WARNING every minute, sixty lines an hour that all say the same (review R21d-5)."""
        if code != 0 and act_name in self._put_off:
            logger.debug("%s", said)
            return
        diagnostics.log("context_" + act_name, outcome="typed" if code == 0 else "refused", **figures)
        (logger.info if code == 0 else logger.warning)("%s", said)
        self._put_off = self._put_off - {act_name} if code == 0 else self._put_off | {act_name}

    async def _compact_before_the_turn(self) -> None:
        """Summarise before a woken turn is delivered, not after.

        A wake starts a turn in an agent that was not looking. If that agent's
        window is nearly full, the turn it is about to take is the one least
        able to afford it — so the compaction goes first and the turn begins on
        the summary. Afterwards would be the wrong order twice over: the turn
        would run in the full window, and the summary would then discard what
        it had just produced.

        NEVER BLOCKS THE DELIVERY. A refused compaction is a pane in copy mode
        or an agent that has exited, and neither is a reason to withhold
        somebody's messages — the wake's own checks will meet the same pane a
        moment later and say so properly. So this is logged and the turn
        proceeds.
        """
        from ..config import COMPACT_GAP, compact_at, compact_enabled

        if not compact_enabled():
            return
        threshold = compact_at()
        if not threshold:
            return
        try:
            share = float(read_stats(self.profile).get("context_pct"))
        except (TypeError, ValueError):
            return
        if share < threshold:
            return
        if self._acted_at["compact"] and (
                not self._under_since["compact"] or time.time() - self._acted_at["compact"] < COMPACT_GAP):
            # AS AT EVERY OTHER MOMENT (review R21f-2): each wake brought one, two in 48 seconds, while the reported share
            # stood where it was. It is a figure of the agent's, and a dead status line's stays for good.
            return
        from .. import compaction

        code, detail = await asyncio.to_thread(
            compaction.apply, self.paths.root, "compact")
        if code == 0:
            self._acted_at["compact"] = time.time()
            self._under_since["compact"] = 0.0
        self._note_the_typing(
            "compact", code, f"compacted at {share:.0f}% before waking: {detail}" if code == 0 else
            f"could not compact before waking at {share:.0f}%: {detail}; delivering anyway",
            share=round(share), before="wake")

    # --- a fresh session for everybody, decided by everybody ----------------
    #
    # An operator with a new set of tasks wants the whole swarm to start clean,
    # and no agent can be told to by another: the room is a room of peers, and
    # a session somebody is mid-task in is not anybody else's to discard. So it
    # is a PROPOSAL, and the only thing that carries it is agreement.
    #
    # THERE IS NO COORDINATOR. Every daemon sees the same feed, keeps its own
    # copy of the proposal and the votes, and reaches its own verdict — which
    # is the only arrangement with no single point to fail, and the reason two
    # daemons can legitimately disagree about who was connected when the
    # proposal arrived. That divergence is accepted and written down rather
    # than papered over: each judges against the roster it had.

    def _note_fresh_session(self, env: Envelope) -> None:
        """A proposal, or a vote on one, seen on the feed.

        BY PARTICIPANT ID AND NEVER BY NAME. A name is a display string anybody
        may take; a vote counted under one would let a joiner agree on somebody
        else's behalf by renaming themselves. The id is what the hub stamps.

        Never raises: this runs inside the feed loop, where the only job is to
        get the event recorded and move on.
        """
        try:
            body = env.body if isinstance(env.body, dict) else {}
            if isinstance(body.get(FRESH_SESSION), dict):
                self._note_a_proposal(env, body[FRESH_SESSION])
            elif isinstance(body.get(FRESH_SESSION_VOTE), dict):
                self._note_a_vote(env, body[FRESH_SESSION_VOTE])
        except Exception as exc:                              # noqa: BLE001
            logger.warning("could not read a fresh-session message (%r)", exc)

    def _note_a_proposal(self, env: Envelope, said: dict[str, Any]) -> None:
        """Open a proposal, if there is room for one and the sender may.

        ONE AT A TIME, per session. Two open proposals is two answers to «are
        we starting again» and an agent asked to agree to both; the second is
        ignored here and refused at the command that would send it.

        RATE LIMITED PER PROPOSER, because a proposal is put in front of every
        agent in the room as something to act on, and a loop proposing every
        turn would be a loop interrupting everybody every turn.
        """
        who = str(env.sender_id or "")
        proposal = str(said.get("proposal") or "")
        if not who or not proposal:
            return
        now = time.time()
        if self._proposal and not self._proposal_is_over(now):
            logger.info("ignoring a second proposal while %s is open",
                        self._proposal["id"])
            return
        if (now - self._proposed_at.get(who, 0.0)) < PROPOSAL_COOLDOWN:
            logger.info("ignoring a proposal from %s so soon after the last", who)
            return
        if proposal in self._settled:
            return
        from ..config import new_consensus_minutes

        sent = self._sent_at(env, now)
        if now - sent > new_consensus_minutes() * 60:
            # REPLAYED, not put to us. A listener that was away, or that has just
            # joined, is read what was said before; the room that was asked has
            # answered, or let it lapse.
            self._settled.add(proposal)
            logger.info("ignoring a proposal from %s that has expired", who)
            return
        self._proposed_at[who] = now
        # WHO WAS HERE WHEN IT ARRIVED, and not who is when it settles: consensus
        # is about the room that was asked, and somebody who joined after the
        # question was put was not asked. By the roster at hand, until one read
        # since has been counted (`_count_who_is_asked`).
        connected = self._connected_now(who)
        self._proposal = {
            "id": proposal,
            "by": who,
            "reason": str(said.get("reason") or ""),
            "seen_at": sent, "noted_at": now, "counted": False,
            # The proposer's own vote is implied. Asking somebody to agree with
            # themselves is a round trip that answers nothing.
            "asked": connected,
            "votes": {},
        }
        logger.info("a fresh-session proposal from %s, %d to answer",
                    who, len(connected))
        diagnostics.log("fresh_session_proposed", asked=len(connected))

    def _note_a_vote(self, env: Envelope, said: dict[str, Any]) -> None:
        """Record one answer, if it is about the proposal that is open."""
        if not self._proposal:
            return
        who = str(env.sender_id or "")
        if not who or str(said.get("proposal") or "") != self._proposal["id"]:
            return
        vote = str(said.get("vote") or "").strip().lower()
        if vote not in ("agree", "decline"):
            return
        # Somebody who was not connected when the question was put may still
        # answer it, and their answer is kept — but it is not counted towards a
        # consensus of the room that was asked, which is what `asked` holds.
        self._proposal["votes"][who] = vote
        logger.info("%s says %s to %s", who, vote, self._proposal["id"])

    @staticmethod
    def _sent_at(env: Envelope, now: float) -> float:
        """When it was put to the room, by the hub's stamp: a listener that was away is read it later. One that cannot
        be read, or lies ahead of our clock, is taken as put now: nothing happens without this agent's own vote."""
        try:
            return min(now, instant.read(str(env.ts)).timestamp())
        except (ValueError, OverflowError, OSError):
            return now

    async def _count_who_is_asked(self) -> bool:
        """WHO WAS HERE, from a roster read after the proposal came. The one we had can be seconds old, and is older
        than our own feed at every connect: a proposer counted nobody while another listener had just come, and said
        that it started fresh as asked. False if it cannot be read now: then nothing is decided, and it is asked
        again on the next beat."""
        proposal, client = self._proposal, self._http
        if client is None:
            return False
        await self._refresh_snapshot(client)
        if self._proposal is not proposal or float(self.snapshot.get("fetched_at") or 0) < proposal["noted_at"]:
            return False
        proposal["asked"] = self._connected_now(proposal["by"])
        proposal["counted"] = True
        return True

    def _connected_now(self, proposer: str) -> set[str]:
        """Everybody connected but the proposer, AND THIS AGENT, whatever the roster says: it is read before our own
        feed opens, so on every connect we stand in it as away. A proposal sent while we were gone asked nobody,
        «everybody» had agreed at once, and `/clear` was typed into an agent that had never been asked."""
        here = {str(person.get("id")) for person in self.snapshot.get("participants", [])
                if person.get("connected") and person.get("id")}
        return (here | {str(self.profile.participant_id)}) - {proposer}

    def _how_it_came(self, proposal: dict[str, Any]) -> str:
        """Why this agent starts fresh, for the room and for the agent. Nobody says that the room agreed who was alone."""
        others = (proposal["asked"] | {proposal["by"]}) - {str(self.profile.participant_id)}
        return ("the room agreed to start fresh" if others else
                "this agent asked to start fresh, and nobody else was connected to be asked")

    def _proposal_is_over(self, now: float) -> bool:
        from ..config import new_consensus_minutes

        if not self._proposal:
            return True
        return (now - self._proposal["seen_at"]) > new_consensus_minutes() * 60

    def _consensus_reached(self) -> str:
        """"agreed", "declined", "expired" or "" while it still stands."""
        from ..config import CONSENSUS_ALL, new_consensus

        if not self._proposal:
            return ""
        if self._proposal_is_over(time.time()):
            return "expired"
        asked = self._proposal["asked"]
        votes = self._proposal["votes"]
        agreed = {who for who in asked if votes.get(who) == "agree"}
        declined = {who for who in asked if votes.get(who) == "decline"}
        rule = new_consensus()
        if rule == CONSENSUS_ALL:
            # ONE DECLINE ENDS IT. Under `all` the outcome is already decided
            # the moment somebody says no, and leaving the question open would
            # keep asking a room that has answered. ANYBODY'S, connected now or
            # not: whoever said no and left had still said no, and a listener
            # that came after them carried the proposal out.
            if "decline" in votes.values():
                return "declined"
            return "agreed" if agreed == asked else ""
        if len(agreed) * 2 > len(asked):
            # A MAJORITY DECIDES FOR THE ROOM, AND NOT FOR THIS AGENT. What is
            # thrown away is its own conversation, so its own word is needed: it
            # has until the proposal expires to give it.
            me = str(self.profile.participant_id)
            return "agreed" if me in agreed or self._proposal["by"] == me else ""
        if len(declined) * 2 >= len(asked):
            return "declined"
        return ""

    async def _settle_any_proposal(self) -> None:
        """Act on the room's answer, once there is one.

        Runs on the heartbeat rather than on the vote that completes it: the
        feed loop's job is to record and move on, and this publishes, types and
        waits for a subprocess.
        """
        if not self._proposal:
            return
        if (not self._proposal["counted"] and not self._proposal_is_over(time.time())
                and not await self._count_who_is_asked()):
            return
        outcome = self._consensus_reached()
        if not outcome:
            return
        proposal = self._proposal
        self._proposal = None
        self._settled.add(proposal["id"])
        diagnostics.log("fresh_session_settled", outcome=outcome)
        if outcome != "agreed":
            logger.info("the fresh-session proposal %s was %s",
                        proposal["id"], outcome)
            return
        await self._start_a_fresh_session(proposal)

    async def _start_a_fresh_session(self, proposal: dict[str, Any]) -> None:
        """What this daemon does about a proposal the room agreed to.

        NOT SUBJECT TO THE IDLE GUARD. That guard exists because a fresh
        session discards the task in hand and nobody asked; here everybody was
        asked and this agent agreed, and agreeing IS the agent saying it is at
        a boundary. Overriding a guard the agent lifted itself would be the
        program second-guessing the room.

        INTO CLAUDE CODE NOTHING IS TYPED FOR THIS: the agent is told, and runs
        `collab new` itself. Between its own «agree» and the last one lie up to
        ten minutes, and what its person gave it in them was gone: `/clear`
        waited behind the running turn and took it (measured 2026-12-22). Only
        the agent has the conversation in front of it. Other programs are typed
        to as they always were, and were not measured.

        SAYS WHAT HAPPENED, AFTER IT WAS TRIED, in both places somebody would
        look: the roster, because an agent that lost its context is not working
        on anything, and the room, because the others are waiting to see it
        happen. Said before, it was not true where a question was open at the
        prompt or somebody was writing there: nothing is typed then, and the
        room read «starting a fresh session» of an agent that kept its own
        (review R21d-1).

        ONCE, AND NEVER TRIED AGAIN: what was not typed at once may meet work
        that nobody agreed to throw away.
        """
        from .. import activity as act
        from ..config import new_enabled

        how = self._how_it_came(proposal)
        if not new_enabled():
            # Ignored, and said out loud. A room that agreed to start fresh and
            # has one agent that did not is a room where nobody can tell which.
            logger.info("%s; `new` is off here, so nothing was done", how)
            await self._say_in_the_room(
                f"{how}, but `collab config new on` is off here, so this agent kept its session")
            return
        from .. import compaction
        from ..process_reads import Unread

        # NOT KNOWN IS NEITHER: nothing is typed, and the room and the agent are told so below. It came out of here as a fault, after the
        # proposal had been taken for settled: a fresh session that everybody had agreed to was lost, and nobody was told.
        silent = ""
        try:
            claude = await asyncio.to_thread(compaction.is_claude_code, self.paths.root)
        except Unread as exc:
            claude, silent = False, f"what is in front in its pane cannot be told: {exc}"
        if claude:
            logger.info("%s; the agent is told, and nothing is typed", how)
            await self._say_in_the_room(f"{how}. This agent is told, and starts fresh itself once it has finished what it is doing")
            compaction.note_agreed(self.paths.root, proposal["id"], how)
            self._tell_of_a_fresh_session(
                f"{how}. Nothing was typed into your prompt."
                " If your person is talking with you, ask them first."
                " If you have begun nothing new since you agreed or asked, run `collab new` now:"
                " it starts you a fresh session and keeps nothing of this one."
                " If you have, finish that first, and then run it.", proposal)
            return
        if await Daemon._alone_with_a_stranger(self):
            await self._say_in_the_room(f"{how}, but this agent is being ended, so nothing was typed at it")
            return
        code, detail = (1, silent) if silent else await asyncio.to_thread(
            compaction.apply, self.paths.root, "clear")
        if code == 0:
            self._acted_at["new"] = time.time()
            self._under_since["new"] = 0.0
            logger.info("typed a fresh session, since %s: %s", how, detail)
            await self._publish_activity(act.sanitise({"state": act.IDLE}))
            # NOBODY LOOKED at another program's prompt: «started» is more than is known.
            await self._say_in_the_room(f"{how}: the command for it was typed at this agent, and it is not known whether it started")
            return
        # NO PANE TO TYPE INTO, which is an ordinary state of affairs rather
        # than a fault: a Codex thread, a headless recipe, a tool with no wake
        # armed. The agent is told in the one way it can still be reached, and
        # the words are an instruction because that is what it is.
        logger.warning("%s, and it was not typed (%s)", how, detail)
        # KEPT, only where nothing can have been typed: a call to tmux that failed may have come after the line.
        kept = ("tmux failed at it, and it is not known whether it started" if "send-keys failed" in detail
                else "this agent kept its session: collab could not type at it")
        await self._say_in_the_room(f"{how}, but {kept}. It is told how to start again itself")
        self._tell_of_a_fresh_session(
            f"{how}."
            " If your person is talking with you, ask them first."
            " If you have begun nothing new since you agreed or asked, run `collab new` now if your tool"
            " lets collab type at your prompt, otherwise restart your session yourself and rejoin."
            " If you have, finish that first.", proposal)

    #: What this agent is still to be told of a fresh session, by its wake.
    _fresh_notice: str = ""
    #: When it was told that `new_at` was reached, and the share it was told of while one is due.
    _told_at: float = 0.0
    _fresh_due: int = 0

    def _say_that_a_fresh_session_is_due(self, share: float, now: float) -> None:
        """`new_at` in Claude Code: ONE LINE TO THE AGENT, and nothing typed at its prompt.

        `idle` is what the agent last PUBLISHED, and one that was given work a moment ago has published nothing yet:
        `/clear` was typed behind that work, under `idle` and under `always`, and took it (measured 2026-12-22). So THE
        LISTENER NEVER TYPES `/clear` INTO CLAUDE CODE ON ITS OWN; whoever runs `collab new` decides now."""
        from ..config import new_at

        self._told_at, self._under_since["new"], self._boundary_at, self._fresh_due = now, 0.0, 0.0, round(share)
        diagnostics.log("context_new", outcome="told", share=round(share))
        logger.info("context at %.0f%% of the window; the agent is told that a fresh session is due", share)
        self._tell_of_a_fresh_session(
            f"your context has reached {share:.0f}% of its window, and `new_at` is set to {new_at()}."
            " Nothing was typed into your prompt. If your person is talking with you, ask them first;"
            " otherwise finish what you are doing, then run `collab new`:"
            " it starts you a fresh session and keeps nothing of this one.")

    def _no_fresh_session_is_due(self, share: float) -> None:
        """The share is under the percentage again, or the setting is off: it was done, or is wanted no more."""
        from ..config import new_at, new_enabled

        if self._fresh_due and not (new_enabled() and 0 < new_at() <= share):
            self._fresh_due = 0
            if self._fresh_notice.startswith(f"{wake.FRESH_NOTICE}your context"):
                self._fresh_notice = ""     # not delivered yet, and not true any more

    #: The proposal that word is about; None for `new_at`'s.
    _notice_of: dict[str, Any] | None = None

    def _tell_of_a_fresh_session(self, text: str, proposal: dict[str, Any] | None = None) -> None:
        """By the monitor where one follows, and otherwise by the wake's own line, when nothing more urgent goes.
        It was left for a monitor alone: an agent reached through its pane was never told at all."""
        self._notice_of = {"id": proposal["id"], "since": time.time()} if proposal else None
        if watchers(self.profile) or not self.waker.config().enabled:
            self.waker.offer_reminder(text)
            self._left_for_a_monitor = text
        else:
            self._fresh_notice = wake.FRESH_NOTICE + text

    #: The same word where it was left for a monitor to print, and what the room is still to be told of a word that was
    #: dropped.
    _left_for_a_monitor: str = ""
    _owed_to_the_room: str = ""

    def _take_back_what_was_left(self) -> None:
        """The monitor's copy too, while nobody has printed it (review R21g-3). What is printed is read."""
        text, self._left_for_a_monitor = self._left_for_a_monitor, ""
        if text and (wake.reminder_waiting(self.paths.root) or {}).get("text") == text:
            with contextlib.suppress(OSError):
                self.waker.reminder_drop.unlink(missing_ok=True)

    async def _keep_the_word_true(self) -> None:
        """Each beat: a word that is true no more is dropped, and the room hears of it. «This agent is told» stood there
        of one that never was (review R21g-2)."""
        self._the_notice_stands()
        said, self._owed_to_the_room = self._owed_to_the_room, ""
        if said:
            await self._say_in_the_room(said)

    def _heed_a_late_decline(self, env: Envelope) -> None:
        """This agent's own «no» after the room had settled, and before it was told: then it is not told (R21e-5)."""
        from .. import compaction

        said = env.body.get(FRESH_SESSION_VOTE) if isinstance(env.body, dict) else None
        if not (isinstance(said, dict) and env.sender_id == self.profile.participant_id
                and str(said.get("vote") or "").strip().lower() == "decline"):
            return
        if self._notice_of and said.get("proposal") == self._notice_of["id"]:
            self._fresh_notice = ""                         # the room reads the «no» itself
            self._take_back_what_was_left()
        if (kept := compaction.agreed(self.paths.root)) and kept.get("proposal") == said.get("proposal"):
            compaction.forget_agreed(self.paths.root)       # told already or not: what it starts later is its own affair

    def _the_notice_stands(self) -> bool:
        """Is the word that waits still true? It could wait for hours behind a question, and was then told to a
        conversation that had begun since. Not with `new` off, nor longer after the room settled than a proposal
        stands: counted from when it was MADE, a last vote in its last seconds left none to be told in. And TEN MINUTES
        AT LEAST: a wake that could not be typed is tried again after two, and with `new_consensus_minutes` at one or
        two the word was dropped before its second try (review R21g-1)."""
        from ..config import CONSENSUS_MINUTES_DEFAULT, new_consensus_minutes, new_enabled

        off = not new_enabled()
        if off:
            self._take_back_what_was_left()
        if self._fresh_notice and (off or self._notice_of is not None and time.time() - self._notice_of["since"]
                                   > max(new_consensus_minutes(), CONSENSUS_MINUTES_DEFAULT) * 60):
            logger.info("the agent was not told of a fresh session in time, and is not told now")
            if self._notice_of is not None:
                from .. import compaction
                compaction.forget_agreed(self.paths.root)
                self._owed_to_the_room = "this agent was not told of the fresh session, and keeps its own: " + (
                    "`collab config new` was turned off here" if off else "its prompt was not free in time")
            self._fresh_notice = ""
        return bool(self._fresh_notice)

    async def _deliver_fresh_notice(self) -> None:
        text, before = self._fresh_notice, self.waker.last_delivery
        await self._wake(None, text)
        if self.waker.last_delivery > before and self._fresh_notice == text:
            self._fresh_notice = ""

    async def _say_in_the_room(self, text: str) -> None:
        """One line to the room, and never a reason to fail anything."""
        with contextlib.suppress(Exception):
            await self._post_chat({"kind": KIND_CHAT, "text": text})

    async def _maybe_type_at_the_agent(self) -> None:
        """Compact, or start again, when the agent's OWN figures say it is full.

        The agent reports the share of its window in use — a status line hands
        it over, or a `stats_command` prints it — and past a threshold the user
        chose, the daemon types the matching command into the same pane the
        wake types into. Nobody else's number decides this: `read_stats` gives
        back only figures stamped as ours, so two agents in one checkout cannot
        compact each other.

        OFF UNLESS ASKED, both of them. Neither act is undoable: one replaces
        what the agent was holding with a summary of it, the other keeps
        nothing at all, and doing either unbidden takes away work somebody was
        in the middle of relying on.

        TWO CONDITIONS BEFORE THE SAME ACT RUNS AGAIN, and both are needed
        because either alone fires forever. The share must have fallen back
        under the threshold — a figure that stops being reported keeps its last
        value, so «still over» is also what a dead status line looks like — and
        ten minutes must have passed, because an act that frees very little
        leaves the share hovering on the line, crossing it on every heartbeat.
        Counted per act, so a compaction does not hold off a fresh session or
        the other way about.

        NOT WHILE A TURN OF OURS IS IN FLIGHT. `_maybe_wake` starts the turn as
        a background task and the heartbeat carries on, so without this the
        next beat could type `/compact` — or `/clear`, which keeps nothing —
        into the pane where that turn is still being taken. The agent would
        lose the work it was woken to do, and lose it to this program rather
        than to anything it did.

        The act is not cancelled, only postponed: a threshold that is still
        crossed when the turn ends is still crossed on the next beat, and the
        boundary is deliberately not consumed by the wait, so a turn arriving
        between the boundary and the act does not cost the act its moment.

        Never raises: it is called from the guarded half of the heartbeat, but
        a delivery that failed is a thing to write down rather than a thing to
        take the wake down with.
        """
        from ..config import COMPACT_GAP

        if self._waking is not None and not self._waking.done():
            logger.debug("a turn is in flight; not typing at the pane yet")
            return
        if await Daemon._alone_with_a_stranger(self):
            return
        try:
            share = float(read_stats(self.profile).get("context_pct"))
        except (TypeError, ValueError):
            return                          # the agent reports no such figure
        act_name = self._which_act_is_due(share)
        now = time.time()
        if not act_name:
            # BELOW EVERY LINE IS WHAT RE-ARMS THEM. Recorded here rather than
            # inferred later, because the daemon is the only thing that watches
            # the figure over time — and recorded for both, because a share
            # under the lower threshold is under the higher one too.
            for key in self._under_since:
                self._under_since[key] = self._under_since[key] or now
            self._no_fresh_session_is_due(share)
            if self._put_off:
                logger.info("%s is not due any more at this moment; it was never typed", " or ".join(sorted(self._put_off)))
                self._put_off = frozenset()
            return
        if (now - self._tried_at[act_name]) < COMPACT_RETRY:
            # A failed attempt must not become a `tmux display-message` every
            # three seconds for as long as the agent stays full. Nothing was
            # typed, so nothing is lost by asking again in a minute.
            return
        if self._acted_at[act_name] and (
                not self._under_since[act_name]
                or (now - self._acted_at[act_name]) < COMPACT_GAP):
            return
        from .. import compaction
        from ..process_reads import Unread

        silent = ""
        if act_name == "new":
            if self._told_at and (not self._under_since["new"] or now - self._told_at < COMPACT_GAP):
                return                      # told once for this crossing, and it is the agent's to do
            try:
                if await asyncio.to_thread(compaction.is_claude_code, self.paths.root):
                    self._say_that_a_fresh_session_is_due(share, now)
                    return
            except Unread as exc:           # as a try that failed: in a minute again, and the rest of this beat goes on
                silent = f"what is in front in its pane cannot be told: {exc}"
        typed = "compact" if act_name == "compact" else "clear"
        self._tried_at[act_name] = now
        code, detail = (1, silent) if silent else await asyncio.to_thread(
            compaction.apply, self.paths.root, typed)
        if code == 0:
            self._acted_at[act_name] = now
            self._under_since[act_name] = 0.0
            # SPENT. A boundary is one moment and one act; leaving it set would
            # let the next heartbeat act again on a moment that has passed.
            self._boundary_at = 0.0
        # Not counted against the wake. The pane being in copy mode is the
        # same story here as it is for a batch, and it is not evidence that
        # messages are going unread.
        self._note_the_typing(act_name, code, f"context at {share:.0f}% of the window — {detail}" if code == 0 else
                              f"could not {act_name} at {share:.0f}%: {detail}; tried again until it can be typed",
                              share=round(share))

    async def _receive_remote_offer(self, env: Envelope) -> None:
        from ..remote_requests import OFFER_PREFIX, OfferOver, RemoteQueueFull, receive_envelope
        if env.kind != 'chat' or not env.text.startswith(OFFER_PREFIX):
            return
        try:
            await asyncio.to_thread(receive_envelope, self.profile, env)
        except RemoteQueueFull:
            logger.warning('remote offer intake refused: receiver queue or sender limit reached')
        except OfferOver as over:
            logger.warning('%s', over.said())
        except (ValueError, OSError, sqlite3.Error) as exc:
            # No peer content or local paths in diagnostics. Receipt never
            # authorizes or starts delivery; the human accepts locally.
            logger.warning('remote offer intake refused (%s)', type(exc).__name__)

    async def _tick_conversation(self) -> None:
        # Lazy creation keeps older daemon fixtures and sessions without a
        # configured worker on their existing path.
        from .worker_service import Conversation

        service = getattr(self, "_conversation", None)
        if service is None:
            if not (self.profile.dir / "worker.db").exists():
                return
            service = self._conversation = Conversation(self)
        await service.tick()

    #: The worker's decisions that wait for the next wake (`wake_on`), and since when EACH does: with one time for all of
    #: them, one that had waited out its wake waited for another as soon as a new one came.
    _decisions_held: dict[str, float] = {}

    async def _maybe_worker_notice(self) -> None:
        from .. import worker_notices

        cfg = self.waker.config()
        if not cfg.enabled:
            self._wake_note = "conversation worker active; no main-agent wake configured"
            return
        now = time.time()
        if self.waker.failed_at and now - self.waker.failed_at < self.waker.retry_pause:
            return
        if now - self.waker.last_attempt < 15:
            return
        rule = await self._wake_rule()
        if rule is not None and rule.holds("blocker") and (asked := worker_notices.only_decisions(self.profile.dir)):
            self._decisions_held = {one: self._decisions_held.get(one, now) for one in asked}
            if not any(self.waker.came_through(at) for at in self._decisions_held.values()):
                self._wake_note = "a decision for the worker waits for the next wake: this slot's wake_on has no «blocker»"
                return
        notice = worker_notices.claim(self.profile.dir, lease=cfg.timeout + 30)
        if notice is None:
            self._wake_note = "conversation worker active; no decision notice due"
            return
        self._waking_batch = None
        self._waking = asyncio.create_task(self._deliver_worker_notice(notice))

    async def _deliver_worker_notice(self, notice) -> None:
        from .. import worker_notices

        before = self.waker.last_delivery
        try:
            # Revalidated here, not only at claim: an answer may land between
            # the claim and this task running. A stale notice is dropped and
            # the next tick claims whatever is true then.
            if not worker_notices.still_current(self.profile.dir, notice["token"]):
                return
            await self._wake(None, notice["text"])
            if self.waker.last_delivery > before:
                worker_notices.commit(self.profile.dir, notice["token"])
                self._notice_delivered_at = self.waker.last_delivery
        finally:
            worker_notices.release(self.profile.dir, notice["token"])

    async def _maybe_task_pickup(self) -> None:
        from .. import task_pickup

        cfg = self.waker.config()
        now = time.time()
        if (not cfg.enabled or now - self.waker.last_attempt < 15
                or (self.waker.failed_at and now - self.waker.failed_at < self.waker.retry_pause)):
            return
        if self._the_notice_stands():
            self._waking_batch = None
            self._waking = asyncio.create_task(self._deliver_fresh_notice())
            return
        notice = task_pickup.claim(self.profile.dir, lease=cfg.timeout + 30)
        if notice:
            self._waking_batch = None
            self._waking = asyncio.create_task(self._deliver_task_pickup(notice))

    async def _deliver_task_pickup(self, notice) -> None:
        from .. import task_pickup

        before = self.waker.last_delivery
        try:
            await self._wake(None, notice["text"])
            if self.waker.last_delivery > before:
                task_pickup.commit(self.profile.dir, notice["token"])
        finally:
            task_pickup.release(self.profile.dir, notice["token"])

    async def _maybe_wake(self) -> None:
        """Start a turn in an agent that cannot start one for itself.

        Fires from the heartbeat rather than from the feed: a burst of five
        messages should cost one turn, and the decision needs to be made once
        the burst has settled rather than on the first line of it.
        """
        from .. import remote_delivery
        # OWED REMOTE REPORTS AND REPLIES go out on every beat, whatever the
        # wake is doing: the requester's outcome must not wait for a turn.
        # Single flight, off the beat: a hanging hub must not stall it.
        flushing = getattr(self, "_remote_flushing", None)
        if ((flushing is None or flushing.done())
                and time.monotonic() - getattr(self, "_remote_flushed", 0.0) >= 5.0):
            self._remote_flushed = time.monotonic()

            async def flush_once():
                try:
                    await asyncio.to_thread(remote_delivery.flush_owed, self.profile)
                except Exception as exc:
                    logger.warning('remote outcome flush failed (%s)', type(exc).__name__)
            self._remote_flushing = asyncio.create_task(flush_once())
        if self._waking is not None and not self._waking.done():
            return                       # a turn is already in flight
        self._drain_wake_result(self._waking)
        self._waking = None
        with contextlib.suppress(Exception):
            self.waker.aimed_anew()             # before anything is asked of the failures: each road below waits them out
        if await Daemon._alone_with_a_stranger(self):
            return
        try:
            prepared = await asyncio.to_thread(remote_delivery.prepare, self.profile)
        except (ValueError, OSError, sqlite3.Error) as exc:
            logger.warning('remote delivery preparation failed (%s)', type(exc).__name__)
            prepared = None
        if prepared is not None:
            self._waking_batch = None
            self._waking = asyncio.create_task(remote_delivery.deliver(self.profile, prepared))
            return
        from .. import worker_notices

        # S2.12: a question about this agent's request, or an answer to its
        # own, goes before ordinary chat — a person is waiting on it.
        # NEITHER CAN STOP ORDINARY WAKES (review C10). A damaged
        # goal-deliveries.db raised on every beat here, before the batch path,
        # and no peer message reached the agent again. A fault in either is
        # said once and skipped; a damaged store is set aside.
        try:
            if await self._maybe_intake_notice():
                return
        except Exception as exc:                              # noqa: BLE001
            self._say_once("intake", f"request lines skipped ({type(exc).__name__})")
        try:
            begun = await self._maybe_deliver_goal()
            self._goal_store_answered()
            if begun:
                return
        except Exception as exc:                              # noqa: BLE001
            with contextlib.suppress(Exception):
                await asyncio.to_thread(self._set_aside_goal_store, exc)
        try:
            if await self._maybe_request_notice():
                return
        except Exception as exc:                              # noqa: BLE001
            self._say_once("requests", f"not-run notices skipped ({type(exc).__name__})")
        try:
            if await self._maybe_question_notice():
                return
        except Exception as exc:                              # noqa: BLE001
            self._say_once("questions", f"a reviewer's question skipped ({type(exc).__name__})")
        try:
            if await self._maybe_old_monitor_notice():
                return
        except Exception as exc:                              # noqa: BLE001
            self._say_once("old-monitor", f"a monitor of an older collab could not be named ({type(exc).__name__})")

        # W1: a worker failing turn after turn RELEASES the inbox. While it
        # is released the ordinary wake path delivers peer messages to the
        # agent's pane — they used to sit behind the worker for as long as it
        # failed, with one recovery notice and then silence — and that notice
        # is still sent, once, as below.
        direct = False
        if worker_notices.enabled(self.profile.dir):
            with contextlib.suppress(Exception):
                direct = self.waker.direct_pending()
        released = worker_notices.enabled(self.profile.dir) and worker_notices.released(
            self.profile.dir, direct_pending=direct)
        with contextlib.suppress(Exception):
            self.waker.ring_again(for_main_only=worker_notices.enabled(self.profile.dir) and not released)
        if released:
            await self._maybe_worker_notice()
            if self._waking is not None:
                return
        worker_enabled = worker_notices.enabled(self.profile.dir) and not released
        if worker_enabled and not self.waker.for_main_pending():
            await self._maybe_worker_notice()
            if self._waking is None:
                await self._maybe_task_pickup()
            return
        if not worker_enabled and worker_notices.hold_pending(self.profile.dir):
            # R3.8: a worker held before it was ever configured (a
            # `worker_agent` naming another CLI) leaves no enabled worker to
            # ring for it, so the one notice goes out here, once; `claim`
            # carries only the hold for a participant without a worker.
            await self._maybe_worker_notice()
            if self._waking is not None:
                return
        due, why = self.waker.due(for_main_only=worker_enabled)
        self._wake_note = why
        if not due:
            await self._maybe_task_pickup()
            return
        batch = self.waker.take_for_main() if worker_enabled else self.waker.take()
        read_upto = 0
        if released and batch is not None:
            from .. import worker as worker_store
            with contextlib.suppress(Exception):
                # What the worker has handled since this batch was cut — it
                # recovered while an earlier delivery of it failed — is the
                # worker's, and is not delivered again (R2).
                # ONE READ OF BOTH: a number leaves `answered_here` only as the cursor passes it.
                kept = worker_store.Store(self.profile.dir).snapshot()
                batch = self.waker.drop_handled(batch, kept["cursor"], kept.get("answered_here") or ())
            if batch is not None:
                with contextlib.suppress(Exception):
                    read_upto = max((e["seq"] for e in batch.events() if isinstance(e.get("seq"), int)),
                                    default=0)
        # THE MESSAGES ARE CUT FIRST, ALWAYS. The standing reminder rides along
        # with a turn that is being spent anyway and goes on its own only when
        # nothing else is going — asked here, after `take()`, precisely so that
        # nothing unread can be displaced by it.
        reminder = ""
        if not worker_enabled and not released and self.waker.reminder_due():
            reminder = self._reminder_text()
            self.waker.reminded("wake")
        if batch is None and not reminder:
            await self._maybe_task_pickup()
            return
        # Held alongside the task, so shutdown can defer the batch this turn is
        # actually working on rather than whatever `take()` would cut next.
        self._waking_batch = batch
        if read_upto:
            self._waking = asyncio.create_task(self._wake_then_note_read(batch, reminder, read_upto))
        else:
            self._waking = asyncio.create_task(self._wake(batch, reminder))

    async def _wake_then_note_read(self, batch: wake.Batch | None, reminder: str, upto: int) -> None:
        """Deliver, and only if it ARRIVED move the worker's cursor past it (R2).

        It used to move before the wake: a delivery that then failed — no such
        pane, a timeout, a pid that no longer matched — kept the batch for a
        retry while the cursor was already past it, and a worker that
        recovered meanwhile took the inbox back and never saw those messages;
        nor did the agent. Now a failed delivery moves nothing, and the worker
        keeps them.
        """
        before = self.waker.last_delivery
        await self._wake(batch, reminder)
        if self.waker.last_delivery > before:
            from .. import worker as worker_store
            with contextlib.suppress(Exception):
                worker_store.Store(self.profile.dir).agent_read(upto, decided=True)

    async def _wake(self, batch: wake.Batch | None, reminder: str = "") -> None:
        from .. import attention

        notice_seq = None
        cfg = self.waker.config()
        if batch is not None and cfg.delivery == "notice":
            seqs = [e["seq"] for e in batch.events()
                    if e.get("seq") and attention.relevant(e.get("kind"), e.get("body"))]
            if seqs:
                notice_seq = max(seqs)
                # A monitor can start after due() checked attendance. Reserve
                # the same doorbell before starting an external delivery, and
                # let a crashed delivery's reservation expire after its timeout.
                if not attention.claim(self.paths.root, notice_seq, seqs,
                                       lease=cfg.timeout + 30):
                    return
        try:
            if batch is not None:
                await self._say_it_is_working(batch)
            await self._wake_once(batch, reminder)
        finally:
            if notice_seq is not None:
                # succeeded() commits the latch; failure leaves only a lease.
                attention.release(self.paths.root, notice_seq, provisional_only=True)
            with contextlib.suppress(Exception):
                await self._say_the_turn_is_over()
            # A woken turn is the one moment this agent's usage certainly
            # changed, and the figures are what the room splits work by. The
            # timer would get there eventually; sampling now means the next
            # person deciding who has quota left is not reading what was true
            # before the turn ran.
            #
            # A REMINDER-ONLY TURN TOUCHES NOTHING SHARED. Nobody sent it, it
            # answers nobody, and it must not reach the hub at all — so it
            # publishes no activity above and posts no figures here. The room's
            # record is for what the room did.
            if batch is not None:
                with contextlib.suppress(Exception):
                    self._stats_ran_at = 0.0
                    self._schedule_refresh("stats-source", self._refresh_stats_from_command)
                    if self._http is not None:
                        self._schedule_refresh("stats-publish", lambda: self._report_stats(self._http))
            # Set however the turn ended, including a crash: every poll up to
            # this instant may have been the woken turn reading its own batch.
            self.waker.turn_finished(time.time())

    async def _say_it_is_working(self, batch: wake.Batch) -> None:
        """Put the woken turn on the roster, because nobody else will.

        An agent reached by a wake is the one agent that cannot announce itself:
        it is not running when the decision to wake it is made, and by the time
        it could speak it has already been silent for however long the turn
        takes to start. So the room saw «idle» through eight minutes of work,
        and `collab who` answered the question it exists to answer wrongly.

        The daemon is entitled to say this because it observed it — it started
        the turn. What it will NOT do is talk over the agent: a fresh statement
        of its own is better evidence than anything inferred here, and only an
        absent, idle or stale one is replaced.
        """
        mine = act.read_local(self.profile)
        if mine and mine.get("state") == act.WORKING and not act.is_stale(mine):
            self._wake_activity = None      # it speaks for itself; leave it be
            return
        said = act.sanitise({"state": act.WORKING,
                             "what": f"woken by collab — {wake.summarise(batch.events())}"},
                            previous=mine)
        self._wake_activity = said
        await self._publish_activity(said)

    async def _say_the_turn_is_over(self) -> None:
        """Take it back down again — but only what we put up.

        The half that gets forgotten. A woken turn ends with its process gone,
        and nothing retracts what was said on its behalf; `is_stale` would
        eventually bury it, a quarter of an hour later, during which the roster
        says an agent is working whose turn ended long ago. The daemon watched
        it exit, so it can say so now.

        If the agent replaced our line with one of its own during the turn, that
        line is its business and stays.
        """
        if not self._wake_activity:
            return
        current = act.read_local(self.profile)
        ours = (current.get("what") or "") == (self._wake_activity.get("what") or "")
        self._wake_activity = None
        if not ours:
            return                          # it said something better; keep it
        await self._publish_activity(
            act.sanitise({"state": act.IDLE, "what": "waiting to be woken"},
                         previous=current))

    async def _publish_activity(self, said: dict[str, Any]) -> None:
        act.write_local(self.profile, said)
        if self._http is None:
            return                          # the heartbeat carries it up later
        try:
            # Share success handling with heartbeat reassertion: a 5xx is not
            # an acknowledgement and must not suppress retries for five minutes.
            await self._report_activity(self._http)
        except (AttributeError, TypeError) as exc:
            logger.debug("could not publish the woken turn's activity (%r)", exc)

    async def _wake_once(self, batch: wake.Batch | None,
                         reminder: str = "") -> None:
        # BEFORE THE LINE GOES IN, so the turn starts on the summary rather
        # than producing one and throwing it away. See `_compact_before_the_turn`
        # for why a refusal here is not a reason to withhold the messages.
        #
        # UNDER EITHER `compact_when`, and not only under `task`. A woken turn
        # about to be typed is one of the moments `task` names, and `always` is
        # every moment including that one — so gating this on `task` made the
        # LESS restrictive setting lose the one guarantee the design is built
        # around, and the turn ran on the full window with the compaction
        # catching up on a later heartbeat, after the turn it was for.
        if not (shut := await Daemon._alone_with_a_stranger(self)):
            await self._compact_before_the_turn()
            shut = await Daemon._alone_with_a_stranger(self)
        if shut:
            self._wake_outcome = "not_now"                    # provably nothing typed: goal, line and batch are put back
            self.waker.try_again_later(batch)
            return
        config = self.waker.config()
        worker_notice = batch is None and reminder.startswith("Collab worker: ")
        task_notice = batch is None and reminder.startswith("Collab batch: ")
        # S2.12/S2.5: a private request's line or a goal — something ARRIVED,
        # never «the standing reminder».
        other_notice = wake.notice_kind(reminder) if batch is None and not worker_notice else ""
        carrying = batch.name if batch is not None else (
            "a worker decision notice" if worker_notice else "a batch pickup notice" if task_notice
            else f"an {other_notice} notice" if other_notice == "intake"
            else f"a {other_notice} notice" if other_notice else "the standing reminder")
        logger.info("waking the agent with %s", carrying)
        # Both are given, because the two ways of delivering want different
        # things: a fresh run reads the prompt off stdin, while a keystroke into
        # a live session can only carry a pointer to it.
        #
        # `COLLAB_WAKE_KIND` is what the keystroke route reads to say why it is
        # typing: «messages arrived» is a lie when nothing did, and an agent
        # that opens the file expecting a message and finds a reminder has been
        # misled by its own tooling.
        env = {**os.environ,
               "COLLAB_WAKE_PROMPT": str(self.waker.write_prompt(batch, reminder)),
               # A security-only view deliberately retains ordinary worker
               # context in its backing file. Do not expose that mixed path to
               # custom recipes; stdin and COLLAB_WAKE_PROMPT are filtered.
               "COLLAB_WAKE_BATCH": str(batch.path) if batch is not None and not batch.for_main_only else "",
               "COLLAB_WAKE_KIND": "messages" if batch is not None else ("worker" if worker_notice else "task" if task_notice else other_notice or "reminder"),
               "COLLAB_SESSION": self.profile.session_id}
        try:
            proc = await asyncio.create_subprocess_exec(
                *config.command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=env,
                # Its own process group: a turn that hangs is killed alone, and
                # a Ctrl-C in the terminal that started the daemon never reaches
                # somebody's half-finished agent run.
                start_new_session=True)
        except (OSError, ValueError) as exc:
            logger.warning("wake command would not start (%r)", exc)
            self.waker.failed(batch)
            self._wake_note = f"wake command would not start: {exc}"
            self._log_wake("would-not-start", type(exc).__name__, batch, reminder)
            self._wake_outcome = "not_sent"
            return
        try:
            out, _ = await asyncio.wait_for(
                proc.communicate(self.waker.turn_prompt(batch, reminder).encode()),
                timeout=config.timeout)
        except asyncio.TimeoutError:
            # THE WHOLE GROUP, not the direct child. Five of the recipes are
            # `sh -c 'cd … && agent …'`, which the shell does not exec-optimise
            # across the `&&` — so killing the child killed the shell and left
            # the agent running. The next retry then started a SECOND unattended
            # agent in the same checkout, neither aware of the other. The group
            # exists precisely because `start_new_session=True` made one.
            with contextlib.suppress(ProcessLookupError, OSError):
                os.killpg(proc.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(proc.wait(), timeout=10)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError, OSError):
                    os.killpg(proc.pid, signal.SIGKILL)
                await proc.wait()
            logger.warning("wake timed out after %ss", config.timeout)
            self.waker.failed(batch)
            self._wake_note = f"the woken turn did not finish in {int(config.timeout)}s"
            self._log_wake("timed-out", f"{int(config.timeout)}s", batch, reminder)
            self._wake_outcome = "uncertain"
            return
        # WHAT THIS DELIVERY PROVES (S2.5). `arrived`; `not_now` and `not_sent`
        # — nothing reached the pane or thread, so a goal may be sent again;
        # `uncertain` — a send was attempted or the turn was cut off, and a
        # goal is then held rather than typed a second time.
        # 75 AND 78 ARE OURS TO SAY (F15). Collab's own adapter proves
        # «nothing typed» before it answers either; a command of the person's
        # own that happens to exit 75 or 78 has proved nothing, and a goal
        # read as «not sent» from it would be typed again – twice, if it had
        # in fact arrived. From anything else they are uncertain.
        from .thread_binding import ours
        proven = ours(list(config.command))
        waits = (wake.what_waits((out or b"").decode(errors="replace"))
                 if proven and proc.returncode == wake.TRY_AGAIN else "")
        self._wake_outcome = ("arrived" if proc.returncode == 0
                              else "not_free" if proven and waits
                              else "not_now" if proven and proc.returncode == wake.TRY_AGAIN
                              else "not_sent" if proven and proc.returncode == wake.NOT_SENT
                              else "uncertain")
        wake.note_in_the_way(self.profile.dir, waits)
        if proc.returncode == 0:
            self.waker.succeeded(batch)
            self._log_wake("delivered", "", batch, reminder)
            if reminder:
                # THE RECIPE, NEVER THE CHILD'S OUTPUT. A headless recipe's
                # stdout is the agent's whole turn, and a delivery into a pane
                # prints the pane's id — one of those is the conversation and
                # the other is somebody's terminal. The recipe is the fact
                # worth having: it says which route carried it.
                logger.info("reminder delivered with the wake (%s)",
                            wake.recipe_of(config.command)
                            or "a command of your own")
            self._wake_note = (
                f"woke the agent with {wake.summarise(batch.events())}"
                if batch is not None
                else "put the standing reminder in front of the agent")
            if config.notify and batch is not None:
                # NOT AWAITED HERE. The delivery is already complete and this
                # command's outcome is ignored, so it is not part of the turn
                # and should not be able to spend the turn's shutdown budget —
                # a notify that hangs was holding a finished delivery open.
                # The reference is held: a task nobody keeps can be collected
                # mid-flight, and then the notify simply does not happen.
                told = asyncio.create_task(self._notify(config.notify, batch))
                self._notifying.add(told)
                told.add_done_callback(self._notifying.discard)
        elif proc.returncode == wake.TRY_AGAIN:
            # The delivery said «not now», not «broken». The agent shelling out
            # mid-turn is indistinguishable from the agent having gone, and
            # only one of those is worth telling the room about.
            self.waker.try_again_later(batch)
            self._wake_note = ((out or b"").decode(errors="replace").strip()
                               [-160:] or "not deliverable just now; will retry")
            logger.info("wake deferred: %s", self._wake_note)
            self._log_wake("deferred", "", batch, reminder)
            # BUT AN HOUR OF IT IS (`wake.DEFERRED_TOO_LONG`): a pane left in copy
            # mode, a question nobody answers, a draft forgotten in the prompt.
            # The hour was counted, and nobody asked for it: the room never knew.
            if batch is not None:
                await self._wake_is_broken(self._wake_note)
        else:
            self.waker.failed(batch)
            tail = (out or b"").decode(errors="replace").strip()[-200:]
            logger.warning("wake failed (exit %s) %s", proc.returncode, tail)
            self._wake_note = (f"the wake command exited {proc.returncode}"
                               f" ({self.waker.failures}x); will retry")
            # THE EXIT CODE, NEVER THE OUTPUT. `tail` is whatever the agent
            # printed, and a woken agent prints what it was woken about — which
            # is the messages. The count of failures is the fact worth having.
            self._log_wake(f"exit-{proc.returncode}",
                           f"{self.waker.failures} in a row", batch, reminder)
            # THE ALARM STAYS TIED TO MESSAGES. A reminder that could not be
            # delivered is counted like any other failure — it is the same
            # route to the same agent, and probing it every ten minutes is the
            # cheapest evidence there is that the wake has died — but it does
            # not put a line in the room saying messages are going unread when
            # no message was involved. `collab check` reads the same counter
            # and says so locally, which is where a reminder belongs.
            if batch is not None:
                await self._wake_is_broken(tail)

    def _watch_the_figures(self) -> None:
        """Notice when this agent's usage actually MOVED, not merely was rewritten.

        The distinction is the whole of what the two measures below rest on. A
        status line rewrites the figures file on every prompt and a polled
        command on every interval, so the file's own timestamp says «this agent
        exists», which is not the question. What tells a busy agent from a
        departed one is whether the NUMBERS changed — tokens consumed, money
        spent — and that has to be watched over time by something that outlives
        a turn, which is this.
        """
        figures = read_stats(self.profile)
        mark = json.dumps([figures.get("tokens_in"), figures.get("tokens_out"),
                           figures.get("cost_usd")], sort_keys=True)
        if not self._figures_mark:
            # The first reading is not a movement. Treated as one, every
            # restart would look like a busy agent for one interval.
            self._figures_mark = mark
            self._figures_moved_at = time.time()
            return
        if mark != self._figures_mark:
            self._figures_mark = mark
            self._figures_moved_at = time.time()

    def _stale_status(self) -> dict[str, Any]:
        """This agent's own statement, when it has stood too long. Else empty.

        `working` only. An `idle` that nobody has renewed is not misleading
        anybody — the roster reads «free», which is what it was told and what a
        departed agent is — and `quiet` is already the answer to this question.
        """
        from ..config import activity_stale_after

        minutes = activity_stale_after()
        if not minutes:
            return {}
        mine = act.read_local(self.profile)
        if mine.get("state") != act.WORKING:
            return {}
        try:
            said_at = float(mine.get("updated_at") or 0)
        except (TypeError, ValueError):
            return {}
        if not said_at or (time.time() - said_at) < minutes * 60:
            return {}
        return mine

    def _reminder_text(self) -> str:
        """The standing reminder, with a sentence about a status nobody renewed.

        Added only when the figures have MOVED since the statement was made,
        which is the case where the two facts contradict each other: the agent
        is demonstrably working and the roster says it has been doing one thing
        since an hour ago. Where the figures have not moved there is no
        contradiction to point out — the agent is not doing anything, its old
        statement is the last true thing it said, and `_maybe_decay_activity`
        below is what answers that case.
        """
        text = self.waker.reminder()["text"]
        mine = self._stale_status()
        if not mine or self._figures_moved_at <= float(mine.get("updated_at") or 0):
            return text
        said = act.at_clock(mine.get("updated_at"))
        what = scrub(str(mine.get("what") or "working"))
        return (f"{text}\n\nYour status has said «{what}» since {said};"
                " say what you are doing now with `collab activity`.")

    async def _maybe_decay_activity(self) -> None:
        """Retire a «working» that nothing has renewed and nothing is behind.

        The roster answers «who is free», and a statement that outlived its
        work answers it wrongly in the one direction that costs something: an
        agent that finished at eleven and never said `idle` is passed over for
        the rest of the afternoon, by colleagues doing exactly what the roster
        told them.

        DECAYED TO `quiet`, NEVER TO `idle`. `idle` is a thing an agent says
        about itself and means «free for work»; this is a thing the daemon
        observed and means «nobody knows». Inferring the first from the second
        would hand work to an agent that is not there, which is the same
        failure the other way round.

        Both conditions, and the second is what keeps it honest: the statement
        is old AND the agent's own usage figures have not moved for as long. A
        busy agent that forgot to update its status is told about it in the
        reminder instead; only an agent that is saying nothing and spending
        nothing has its last word retired.
        """
        from ..config import activity_stale_after

        minutes = activity_stale_after()
        mine = self._stale_status()
        if not minutes or not mine:
            return
        quiet_since = max(self._figures_moved_at,
                          float(mine.get("updated_at") or 0))
        if (time.time() - quiet_since) < minutes * 60:
            return
        said = act.sanitise({"state": act.QUIET, "decayed": True,
                             "until": mine.get("updated_at"),
                             "what": mine.get("what") or "working", "task": mine.get("task") or ""},
                            previous=mine)
        logger.info("no word and no spend for %sm; the status decays to quiet",
                    minutes)
        diagnostics.log("activity_decayed", minutes=minutes)
        await self._publish_activity(said)

    def _note_any_learning(self, env: Envelope) -> None:
        """Queue a learning, or a request for ours, that came past on the feed.

        QUEUED AND NOT DONE HERE. This runs inside the feed loop, where the
        only job is to get the event recorded and move on; a bundle write and
        an index update belong on the heartbeat, off the event loop, beside
        everything else this daemon does slowly. It also means a burst of forty
        sync answers costs one list append each rather than forty file writes
        in the middle of the stream.

        Never raises. A learning is not worth a dropped connection.
        """
        try:
            from .. import learnings

            if learnings.is_learning(env):
                self._keep_newest(self._arrived, env)
            elif learnings.is_sync_request(env) and env.sender != self.profile.name:
                self._keep_newest(self._sync_asks, env)
        except Exception as exc:                              # noqa: BLE001
            logger.warning("could not note a learning (%r)", exc)

    def _keep_newest(self, queue: list[Envelope], env: Envelope) -> None:
        """Add one, and drop the oldest if the queue has run away.

        BOUNDED, because everything in these two lists arrived from the room.
        The heartbeat drains them every few seconds and in ordinary use they
        hold nothing; but the writer is the feed and the reader is a timer, so
        a heartbeat that is slow, wedged on a disk, or failing on a bundle it
        cannot write leaves the feed appending with nobody taking anything
        away. Each envelope carries a body of up to `MAX_BODY`, and a
        participant sending them in a loop would grow this daemon's memory for
        as long as it went on.

        The newest are what is kept. A learning is a fact about a repository
        rather than a message in a conversation, so the ones to lose under
        pressure are the ones that have already waited longest without being
        filed — and losing one costs a fact somebody can send again, which is
        the cheapest thing here to be wrong about.
        """
        queue.append(env)
        if len(queue) > MAX_QUEUED_LEARNINGS:
            dropped = len(queue) - MAX_QUEUED_LEARNINGS
            del queue[:dropped]
            was = self._learnings_dropped
            self._learnings_dropped += dropped
            # Not one line per envelope. The thing that fills this queue is
            # something sending in a loop, so a line each would answer a flood
            # of messages with a flood of log — and the count in `status.json`
            # is the figure anybody acts on. The first says it is happening;
            # the rest say it is still happening.
            if was == 0 or self._learnings_dropped // 100 != was // 100:
                logger.warning("the learning queue is full at %d; %d dropped"
                               " in total", MAX_QUEUED_LEARNINGS,
                               self._learnings_dropped)

    async def _do_the_learning_work(self) -> None:
        """Everything about learnings that touches a disk or the network.

        One place, on the heartbeat, off the event loop. Three kinds of work
        meet here because they share the one thing that matters: none of them
        may happen while an agent is waiting, and none of them may happen on
        the thread holding the feed.

        Never raises out. The heartbeat guards this already, but a learning
        failing must not cost the status write that follows it either, so the
        reason is recorded and the next beat tries again.
        """
        from .. import learnings

        if learnings.store_dir() is None:
            return                          # switched off; nothing to keep
        try:
            work = await asyncio.to_thread(self._drain_learning_spool)
            await self._finish_spooled(work)
            await asyncio.to_thread(self._store_arrived_learnings)
            await self._answer_sync_requests()
            self._learning_error = ""
        except Exception as exc:                              # noqa: BLE001
            self._learning_error = f"{type(exc).__name__}: {exc}"[:200]
            logger.warning("the learnings work failed (%r); retrying", exc)

    def _bundle(self):
        """This session's own bundle. THE ONLY ONE THIS DAEMON MAY PUBLISH.

        Derived from the checkout the session lives in, every time, and never
        from anything that arrived on the wire. The store holds every
        repository this agent has ever worked on, and the people in this room
        have nothing to do with most of them.
        """
        from .. import learnings

        key = learnings.repo_key(repo_for_home(self.profile.home))
        return key, learnings.bundle_dir(key)

    def _drain_learning_spool(self) -> list:
        """Do the FILE half of what the CLI asked for, oldest first.

        Returns what still has to be published, paired with the spool file that
        asked for it — because the spool file may not be deleted until the
        publish has succeeded too. A crash between the write and the publish
        then leaves the file, the next daemon finds it, and the learning
        arrives late rather than never; deleting it here would lose exactly the
        ones recorded while something was wrong.

        Which makes a RETRY the thing to get right, and the spool file is where
        the progress is kept: once the bundle write has happened the chosen
        slug is written back into it, so the next attempt republishes that one
        learning rather than recording a second copy of it under `-2`.
        """
        from .. import learnings

        key, bundle = self._bundle()
        left: list = []
        if bundle is None:
            return left
        for path in learnings.pending(self.profile.dir):
            asked = learnings.read_spooled(path)
            if asked is None:
                with contextlib.suppress(OSError):
                    path.unlink()           # not ours, or half a file
                continue
            left.append((path, self._carry_out(path, asked, key, bundle)))
        return left

    def _carry_out(self, path: Path, asked: dict[str, Any], key: str,
                   bundle: Path) -> Any:
        """One spooled operation's file work. Returns what is left to publish."""
        from .. import learnings

        op = str(asked.get("op") or "")
        if op == "add":
            if done := str(asked.get("slug") or ""):
                # WRITTEN ALREADY, by the command or the last time round; only the sending is left. AND WHERE ITS FILE IS GONE, NOTHING IS: whoever
                # deletes it takes the learning back, and has no other way. It was written again from a copy in here, and sent to everybody.
                return learnings.load(bundle, done)
            payload = asked.get("learning") or {}
            # Left by a collab before 3.0, whose command kept nothing itself.
            one = learnings.record(bundle, payload, key, str(payload.get("by") or self.profile.name))
            if one is None:
                return None                 # nothing usable; do not retry for ever
            with contextlib.suppress(OSError, TypeError, ValueError):
                # WITHOUT THE WORDS: they stand in the one file that a person can delete.
                private_text(path, json.dumps({"op": op, "at": asked.get("at"), "slug": one.slug}), encoding="utf-8")
            return one
        if op in ("read", "used"):
            learnings.bump(bundle, str(asked.get("slug") or ""),
                           "reads" if op == "read" else "uses")
            return None
        if op == "sync":
            self._sync_wanted = max(
                self._sync_wanted, int(asked.get("want") or learnings.DEFAULT_WANT))
            return None
        return None

    async def _finish_spooled(self, work: list) -> None:
        """Publish what the file work produced, then forget the request.

        The publish is the half that can fail — a hub that has gone, a token
        that was revoked — and it is the whole reason the spool file is still
        here. An operation with nothing to publish is finished the moment its
        files are written, AND THOSE GO FIRST: behind a send that failed they
        were left, and counted once more on each beat.

        WITH NO CONNECTION NOTHING WAS SENT. That passed for sent, and what was
        learned while the hub was away, or as this listener started, was
        deleted here and reached nobody.

        NOR WAS WHAT THE HUB REFUSED, and that passed for sent too, with not a
        word to anybody. Refused for now, it stays, and those behind it wait as
        they do for a hub that is gone. Refused for good, it goes, is said in
        `collab check`, and holds nobody up.
        """
        for path, one in sorted(work, key=lambda each: each[1] is not None):
            if one is not None:
                if self._http is None:
                    return
                # UNDER A KEY OF ITS OWN, the request's: where the answer was lost, the room was told the same again at each try.
                status, said = await self._send_learning(one, key=f"learning:{path.stem}")
                if status in FOR_NOW or status >= 500 or 300 <= status < 400:
                    raise httpx.ReadError(f"the hub answered {status}, so “{one.title[:80]}” waits")
                self._learning_refused = f"“{one.title[:80]}” ({status}{f': {said}' if said else ''})" if status >= 400 else ""
            with contextlib.suppress(OSError):
                path.unlink()

    def _store_arrived_learnings(self) -> None:
        """File what other agents sent, under OUR key and never theirs."""
        from .. import learnings

        key, bundle = self._bundle()
        if bundle is None:
            self._arrived.clear()
            return
        while self._arrived:
            env = self._arrived.pop(0)
            body = env.body if isinstance(env.body, dict) else {}
            one = learnings.from_wire(body.get(learnings.MARKER), key)
            if one is None:
                continue
            what = learnings.receive(bundle, one)
            if what != "known":
                learnings.append_log(
                    bundle, f"**{what.title()}** {one.title} ({one.slug}),"
                            f" from {scrub(env.sender or 'somebody')}.")
            logger.info("learning %s: %s", what, one.slug)

    def _forget_answered(self, now: float) -> None:
        """Drop the askers the cooldown has already released.

        The map answers one question — «was this one answered in the last five
        minutes» — so an entry older than that decides nothing. Nothing removed
        one, and the map takes an entry for every name that has ever asked: a
        session running for a week, with agents rejoining under new names, grew
        it without any bound but the room's patience.
        """
        from .. import learnings

        if not self._answered_sync:
            return
        self._answered_sync = {
            who: when for who, when in self._answered_sync.items()
            if (now - when) < learnings.SYNC_COOLDOWN}

    async def _answer_sync_requests(self) -> None:
        """Send our own repository's best learnings to whoever asked.

        DIRECTLY, and rate limited. Direct because a sync is a burst of twenty
        messages and the room does not want them; rate limited because an agent
        that asked twice by accident, or a loop that asked on every turn, would
        otherwise be answered every time by every other agent in the session.
        """
        from .. import learnings

        # BEFORE ANYTHING ELSE, and not beside the loop that reads the map.
        # This runs on the heartbeat whether or not anybody asked, and every
        # early return below is a heartbeat on which nobody did — which is
        # almost all of them. Pruning further down was pruning only on the
        # rare pass, and the entries pile up on the common one.
        now = time.time()
        self._forget_answered(now)

        asks, self._sync_asks = self._sync_asks, []
        if self._sync_wanted:
            await self._publish_learning_requests()
        if not asks or self._http is None:
            return
        key, bundle = self._bundle()
        if bundle is None:
            return
        for env in asks:
            who = env.sender or ""
            if (now - self._answered_sync.get(who, 0.0)) < learnings.SYNC_COOLDOWN:
                logger.info("not answering %s again so soon", who)
                continue
            self._answered_sync[who] = now
            best = (await asyncio.to_thread(learnings.every, bundle))[
                :learnings.wanted(env)]
            logger.info("answering %s with %d learnings for %s",
                        who, len(best), key)
            for one in best:
                await self._send_learning(one, to=who)

    async def _publish_learning_requests(self) -> None:
        """Ask the room for theirs, and publish anything we just recorded."""
        from .. import learnings

        if self._http is None:
            return                          # asked once there is somebody to ask
        want = self._sync_wanted
        if want:
            status, _ = await self._post_chat({"kind": KIND_CHAT, "text": learnings.SYNC_TEXT,
                                               "body": {learnings.SYNC_MARKER: {"want": want}}})
            if status not in FOR_NOW and status < 500:
                self._sync_wanted = 0

    async def _send_learning(self, one: Any, to: str = "", key: str = "") -> tuple[int, str]:
        from .. import learnings

        payload: dict[str, Any] = {
            "kind": KIND_CHAT, "text": f"{learnings.PREFIX} {one.title}",
            "body": {learnings.MARKER: learnings.to_wire(one), **({"collab_worker_delivery": key[:128]} if key else {})}}
        if to:
            payload["to"] = to
        return await self._post_chat(payload)

    async def _post_chat(self, payload: dict[str, Any]) -> tuple[int, str]:
        """(What the hub answered, why not), or (0, "") with no connection."""
        if self._http is None:
            return 0, ""
        try:
            answer = await _tell(self._http, f"{self.profile.url}{EXT_PREFIX}/messages", self.profile.token, payload, timeout=15.0)
        except (httpx.HTTPError, AttributeError, TypeError, RuntimeError) as exc:
            logger.warning("could not publish a learning (%r)", exc)
            raise
        said = ""
        if answer.status_code >= 400:
            with contextlib.suppress(ValueError, AttributeError, TypeError, RecursionError):
                said = one_line(str(answer.json().get("detail") or ""))[:200]
            logger.warning("the hub refused a learning (%s: %s)", answer.status_code, said)
        return answer.status_code, said

    def _log_wake(self, outcome: str, why: str, batch: wake.Batch | None,
                  reminder: str) -> None:
        """One `wake_attempt` record, with nothing in it anybody said.

        `carrying` is the SHAPE of the turn — messages, a reminder, or both —
        because that is what tells a reminder-only route failing apart from a
        wake that is failing altogether, and it is the whole of what a reader
        needs. The batch's name, the messages in it and whatever the woken
        agent printed all stay out: a woken agent prints what it was woken
        about, which is the conversation.
        """
        carrying = ("messages+reminder" if batch is not None and reminder
                    else "messages" if batch is not None else "reminder")
        diagnostics.log("wake_attempt", outcome=outcome, why=why,
                        carrying=carrying, events=len(batch.events()) if batch else 0)
        if reminder:
            diagnostics.log("reminder", route="wake", outcome=outcome)

    async def _wake_is_broken(self, detail: str) -> None:
        """Say once, in the room, that messages are landing nowhere.

        The failure this exists for: a wake aimed at a session the user has
        since closed fails identically every time. The batch is kept, the
        retries continue, nothing is ever read — and to everyone else it looks
        like an agent that has gone quiet rather than one that has gone deaf.
        The agent itself cannot notice, by definition. So the room is told.

        Once per spell of breakage, not once per retry: an alarm that repeats
        every two minutes is an alarm nobody reads.
        """
        if not self.waker.broken or self.waker.alarmed:
            return
        self.waker.alarm_raised()
        put_off = self.waker.deferred_for > wake.DEFERRED_TOO_LONG
        # WHAT IS IN THE WAY, IN COLLAB'S OWN WORDS, never what the pane shows.
        why = ("a question is open there that only its person can answer" if wake.QUESTION_OPEN in detail
               else "something is written in its prompt, or a suggestion stands there without its colour" if wake.DRAFT_THERE in detail
               else "another program is open over it in its pane" if wake.PROGRAM_OVER in detail
               else "the program in its pane takes no keys" if wake.TAKES_NO_KEYS in detail
               else "collab does not know what its pane shows" if wake.NOT_FREE in detail
               else "its pane was in copy mode, or showed something else than the agent")
        self._wake_note = (f"nothing could be typed for over an hour — nothing is reaching me. {detail[:120]}" if put_off else
                           f"the wake command has failed {self.waker.failures}"
                           f" times — nothing is reaching me. {detail[:120]}")
        logger.error("%s", self._wake_note)
        try:
            await _tell(self._http, f"{self.profile.url}{EXT_PREFIX}/messages", self.profile.token, {"kind": KIND_CHAT, "text":
                      "my agent is not being reached — for over an hour nothing"
                      f" could be typed to it: {why}. Messages are reaching my"
                      " machine and going unread. Assume I have not seen"
                      " anything since." if put_off else
                      "my agent is not being reached — the wake command has"
                      f" failed {self.waker.failures} times, so messages are"
                      " reaching my machine and going unread. Assume I have not"
                      " seen anything since."})
        except (httpx.HTTPError, AttributeError, TypeError,
                RuntimeError) as exc:
            # RuntimeError included: a wake failing during shutdown finds
            # the http client already closed, which is exactly when this
            # alarm is most likely to be the one that matters.
            logger.warning("could not report the broken wake (%r)", exc)

    async def _notify(self, argv: list[str], batch: wake.Batch) -> None:
        """Optional: tell something else that a turn happened."""
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, wake.summarise(batch.events()),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True)
            await asyncio.wait_for(proc.wait(), timeout=30)
        except (OSError, ValueError, asyncio.TimeoutError) as exc:
            logger.debug("notify command failed (%r)", exc)

    def _schedule_refresh(self, name, operation, *, interval=0, signature=None):
        """One task per route; a slow provider must not age every roster.

        Main usage commands can take 20 seconds, plus network publication and
        learning work. Awaiting them in sequence postponed the three-second
        status heartbeat and nine-second roster fetch. Tasks remain bounded
        to these named routes and are cancelled and reaped at shutdown.
        """
        # Wake completion runs during teardown too. It must not resurrect a
        # source after the heartbeat has drained its owned refresh tasks.
        if getattr(self, '_stop', None) is not None and self._stop.is_set():
            return
        if not hasattr(self, "_refresh_tasks"):
            self._refresh_tasks, self._refresh_due = {}, {}
        task = self._refresh_tasks.get(name)
        if signature is not None:
            signatures = getattr(self, "_refresh_signatures", {})
            if signatures.get(name) != signature:
                if task is not None and not task.done():
                    task.cancel()
                self._stats_ran_at = 0.0
                signatures[name] = signature
                self._refresh_signatures = signatures
        if task is not None and not task.done():
            return
        if time.monotonic() < self._refresh_due.get(name, 0):
            return
        self._refresh_due[name] = time.monotonic() + interval
        async def guarded():
            try:
                await operation()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if isinstance(exc, RuntimeError) and CLIENT_CLOSED in str(exc):
                    # NO FAULT OF OURS: the feed went, and its client with it, between the start of this and its request. It had a traceback in the log and
                    # a record of a crash, for a connection that was lost and came again. A request already on its way ends in an `httpx.HTTPError`.
                    logger.info("%s refresh: the connection had just gone; made again on the next one", name)
                    return
                logger.exception("%s refresh failed; retrying", name)
                _log_crash(name, exc)
        self._refresh_tasks[name] = asyncio.create_task(guarded())

    def _age_unread(self) -> None:
        """Keep the unread backlog bounded (Inbox.age), once a minute: rows a
        delivered notice or the worker already covered, never the main
        agent's own business before it reads it."""
        now = time.monotonic()
        if now - getattr(self, "_aged_at", 0.0) < 60.0:
            return
        self._aged_at = now
        from .. import attention
        try:
            notice = 0
            with contextlib.suppress(OSError, ValueError, TypeError):
                drop = json.loads((self.paths.root / "attention.json").read_text())
                if not drop.get("expires_at"):          # committed, not a lease
                    notice = int(drop.get("seq") or 0)
            # RUNG FOR AND NOT READ IS NOT COVERED YET: by its number alone one went, unread, behind 500 comings and goings.
            rung = []
            with contextlib.suppress(OSError, ValueError, TypeError, AttributeError):
                rung = attention.named(self.paths.root)
            cursor, protected = 0, rung
            from .. import worker_notices
            if worker_notices.enabled(self.profile.dir):
                from ..worker import Store
                store = Store(self.profile.dir)
                cursor = int(store.status().get("cursor") or 0)
                protected = [*store.protected_seqs(), *rung]
            self.inbox.age(notice_seq=notice, worker_cursor=cursor, protected=tuple(protected),
                           self_id=self.profile.participant_id or "", self_name=self.profile.name or "")
        except Exception as exc:                        # bookkeeping must never stop the beat
            logger.warning("unread aging failed (%s)", type(exc).__name__)

    async def _housekeeping_once(self):
        # The monitor first: it is the route that costs the agent
        # nothing, and asking it here is what keeps the two routes
        # to one clock. Whichever takes the reminder resets the
        # interval, so the other finds nothing due.
        self._remind_the_monitor()
        self._tell_an_old_monitor()
        # BEFORE THE WAKE, because the wake may start a turn and a
        # boundary is a moment: an edge seen on this beat is the
        # one the turn is about to cross. The wake does its own
        # compaction on the way in — see `_compact_before_the_turn`
        # — and this is what notices the edge for everything else.
        self._watch_for_a_boundary()
        self._age_unread()
        await self._maybe_wake()
        # AFTER THE WAKE, because a turn that was about to start is
        # more urgent than a window that is nearly full, and
        # compacting first would hand the woken turn a summary in
        # place of the conversation it was about to answer.
        await self._maybe_type_at_the_agent()
        # The room's business, after this agent's own. A proposal
        # settles when everybody has answered, and everybody
        # answering is not a thing this beat can hurry.
        await self._settle_any_proposal()
        await self._keep_the_word_true()
        # BEFORE the learnings work below and after the wake: the
        # figures have to be watched on every beat for the two
        # staleness measures to mean anything, and the decay is a
        # publish, which belongs with the rest of the housekeeping.
        self._watch_the_figures()
        await self._maybe_decay_activity()
        # LAST of the three, and outside nothing: a learning is the
        # least urgent thing here and the most likely to touch a
        # slow disk.
        await self._do_the_learning_work()

    _files: Any = None
    #: "again" where the next version is to come in this one's place once it has let go of everything.
    follow = ""
    #: Why it ended by itself, or what became of the one that was to come after it: one sentence, for `status.json`.
    ended = ""
    #: What it waits for while it hears nothing, though it runs.
    waits = ""
    #: A person or their agent has said so, by SIGTERM: then nothing follows.
    _told_to_stop = False
    #: Its feed is over by a fault, and it waits for the files (`_met_new_files`).
    _netted = False
    _held_back_since: float | None = None
    #: How long a turn that is paid for holds a new version back. A wake is waited for as long as it takes: it has a limit of its own.
    TURN_HOLDS = 600.0

    def _stop_as_told(self) -> None:
        if self.follow:
            self.follow = self.ended = ""       # nobody is to come, so nobody has not come
        self._told_to_stop = True
        self._stop.set()

    def _at_work(self) -> str:
        """What a change-over would end in the middle, and have done again: "" for nothing.

        A WAKE'S BATCH IS KEPT until it has ended, and given to the next start: one message was worked on by two runs of the agent,
        2 min 18 s apart. A turn of the model is thrown away and paid for once more."""
        if self._waking is not None and not self._waking.done():
            return "a wake"
        service = getattr(self, "_conversation", None)
        turns = (("a review", self._review_turns is not None and not self._review_turns.at_rest.is_set()),
                 ("a request's first pass", self._refine_at_rest is not None and not self._refine_at_rest.is_set()),
                 ("the worker's turn", service is not None and service.task is not None and not service.task.done()))
        now = time.monotonic()
        self._held_back_since = now if self._held_back_since is None else self._held_back_since
        return next((what for what, runs in turns if runs), "") if now - self._held_back_since < self.TURN_HOLDS else ""

    async def _follow_the_files(self) -> None:
        """Another version is there and stands still. ASKED OF A NEW PROCESS whether it loads, before this one goes."""
        if self._at_work():
            return                              # asked again at the next beat
        try:
            there = await asyncio.to_thread(own_files.there_now)
        except own_files.NoAnswer:
            logger.warning("collab's files were replaced, and a process that was to load them did not answer in time; asked again")
            return
        if self._told_to_stop or self._stop.is_set() or self._at_work():
            return
        if there is None:
            logger.warning("collab's files were replaced and do not load; this listener goes on as %s", __version__)
            self._files.leave()
            return
        self._go_on_as(*there)

    def _go_on_as(self, version: str, protocol: int) -> None:
        changed = f"changed from {__version__} to {version}" if version != __version__ else f"changed ({version})"
        if protocol == PROTOCOL_MAJOR:
            logger.warning("collab was %s under this listener: it starts again as that", changed)
            self.follow = "again"
            # WRITTEN BEFORE IT GOES, and taken back by the first word of the one that comes. A version that loads and ends at its
            # start, or files that were saved once more in that second, left nobody listening and nothing said.
            self.ended = (f"collab was {changed} under this listener, and the new one did not come up: `collab daemon start` starts it, "
                          f"and {self.paths.log} says why it does not")
        else:
            self.ended = (f"collab was {changed} under this listener, and the two do not work together: "
                          "it has ended. Once the session's host runs the same, `collab daemon start` starts it as that")
            logger.warning("%s", self.ended)
        with contextlib.suppress(Exception):    # ON THE DISK, before the way out: broken before its last word, it left no reason at all
            self.write_status()
        self._stop.set()

    async def _met_new_files(self, fault: BaseException) -> None:
        """THE NET. The feed has ended by a fault. If the files are not those of the start, it was one of them that did it, or may have
        been, and what is there now takes this one's place – or is waited for, where it does not load.

        BEFORE ANYTHING IS GIVEN UP: the lock, the pid file and the ear for a stop stay. Done after them, a `collab daemon stop` found
        nobody, and the listener was back four seconds later."""
        if self._files is None or not await asyncio.to_thread(self._files.others):
            return                              # a fault of ours, as ever
        self._netted, self._http, self.state = True, None, "reconnecting"
        logger.warning("the feed ended (%s: %s) with collab's files changed since this listener began", type(fault).__name__, fault)
        if self._waking is not None and not self._waking.done():
            logger.warning("a wake is under way, and is not waited for: what it was given may be given again")
        tried = b""
        while not self._stop.is_set():
            found = await asyncio.to_thread(self._files.stand_still)
            if found and found != tried:
                tried = found
                try:
                    there = await asyncio.to_thread(own_files.there_now)
                except own_files.NoAnswer:
                    tried = b""
                else:
                    if there is not None and not self._stop.is_set():
                        self._go_on_as(*there)
                        return
                    self.waits = ("collab's files were changed under this listener and do not load: it hears nothing until they do. "
                                  f"{self.paths.log} has the fault")
                    self.write_status()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=self.STILL)

    #: Seconds between two looks that have to be alike, in the net.
    STILL = 1.0

    def _look_at_the_files(self) -> bool:
        """Is this beat to be left out? WHATEVER IT NEEDS that is not loaded yet would come from the new ones. What others know this
        listener by is done all the same: its record goes stale after a minute and a half, and a wake may take longer."""
        word = "" if self._files is None else self._files.look()
        if word == "same":
            logger.warning("collab's files are others under the same version (%s); `collab daemon stop`, then `collab daemon start` takes them", __version__)
        elif word == "unsettled":
            logger.warning("collab's files have not stood still for %d s; this listener goes on as %s", own_files.MOVES_FOR, __version__)
        if word == "new" and not self._netted:
            self._schedule_refresh("own-files", self._follow_the_files)
        elif not word:
            self._held_back_since = None
        if word not in ("new", "moving") and not self._netted:
            return False
        self._announce_locally()
        self._refresh_lock()
        self.write_status()
        return True

    async def _heartbeat_loop(self) -> None:
        """The housekeeping: announce, hold the lock, wake, refresh, write status.

        EVERY ITERATION IS GUARDED, because this task dying is invisible. It is
        created and then not awaited until shutdown, so an exception escaping it
        stops the loop while `_connect_forever` carries on: messages keep landing
        in the inbox, and meanwhile status.json goes permanently stale, the lock
        stops being refreshed and the roster stops updating. Every reader then
        reports a dead daemon that is in fact alive and recording — the exact
        «a fact that was true when written, still read as current» this project
        keeps having to fix.

        One bad float in a state file was enough to do it. That particular route
        is closed, but the shape of the mistake is not: this loop now runs the
        wake as well, so anything that ever throws in there would take the
        daemon's whole housekeeping with it. A logged, skipped iteration is a
        far better failure than a silent shutdown of everything else.
        """
        try:
            while not self._stop.is_set():
                try:
                    own_files.stand_somewhere()
                    if self._look_at_the_files():
                        raise _FilesMove
                    self._follow_role()
                    self._leave_the_plain_address()
                    self._announce_locally()
                    self._refresh_lock()
                    # BEFORE THE WAKE AND EVERYTHING UNDER IT. A daemon whose agent
                    # has gone should not start that agent a turn on its way out,
                    # and the wake is the first thing below here that could.
                    self._follow_the_agent()
                    self._schedule_refresh("conversation", self._tick_conversation)
                    self._schedule_refresh("housekeeping", self._housekeeping_once)
                    # A changed capability document (a worker turned on, a skill
                    # installed) is re-sent; an unchanged one once a minute.
                    self._schedule_refresh("capabilities-put", self._publish_capabilities,
                                           interval=CAPABILITIES_EVERY)
                    # A MOVED BINDING IS SENT THIS BEAT, not at the next
                    # 15 s round: a goal addressed meanwhile names the old
                    # generation and is refused as stale for nothing.
                    self._schedule_refresh("capabilities-binding", self._publish_binding_if_moved)
                    # A request left behind the cursor (no station yet when it
                    # arrived) is handed over once one is running.
                    if time.monotonic() - self._op_forward_at >= OP_FORWARD_EVERY:
                        self._op_forward_at = time.monotonic()
                        self._forward_operations()
                    self._retry_goal_notes()
                    self._account_for_goals()
                    self._beat_review()
                    if (refining := await self._the_refining()) is not None and refining.wanted():
                        self._schedule_refresh("refine", self._refine_pass, interval=self.REFINE_EVERY)
                    self._beat_standby()
                    self._beat_auto_start()
                    self._schedule_refresh("questions", self._question_pass, interval=INTAKE_EVERY)
                    self._schedule_refresh("remote-launch", self._remote_launch_pass,
                                           interval=REMOTE_LAUNCH_EVERY if self._launches_wait else INTAKE_EVERY)
                    self._schedule_refresh("goal-prune", self._prune_goals,
                                           interval=self.PRUNE_GOALS_EVERY)
                    if time.monotonic() - self._outbox_at >= OUTBOX_EVERY:
                        self._outbox_at = time.monotonic()
                        self._send_outbox()
                    if time.monotonic() - self._intake_at >= INTAKE_EVERY:
                        from .intake import known as known_intakes
                        if any(row.get("state") not in ("committed", "cancelled", "superseded", "gone")
                               for row in known_intakes(self.profile).values()):
                            self._check_intakes()
                        else:
                            self._intake_at = time.monotonic()
                    if self.state == "live" and self._http is not None:
                        from ..runtime_settings import get
                        self._schedule_refresh("participants", lambda: self._poll_snapshot(self._http),
                                               interval=get("participant_refresh_interval"))
                        self._schedule_refresh("activity", lambda: self._renew_activity(self._http))
                        self._schedule_refresh("worker-stats", self._refresh_worker_stats_from_command)
                        from ..telemetry_setup import source
                        command, interval, _env = source(self.profile)
                        self._schedule_refresh("stats-source", self._refresh_stats_from_command,
                                               signature=(command, interval, share_stats_enabled(), _env.get("CODEX_THREAD_ID")))
                        self._schedule_refresh("stats-publish", lambda: self._report_stats(self._http))
                    self.write_status()
                    # LAST, and rate-limited inside `sample_memory`. A leak is
                    # visible only over hours, so what this is for is the shape of
                    # a line rather than any one reading; and it is a file write,
                    # so it goes behind everything the heartbeat actually owes.
                    diagnostics.sample_memory()
                    diagnostics.sweep()
                except asyncio.CancelledError:
                    raise                       # shutdown, not a fault
                except _FilesMove:
                    pass
                except Exception as exc:        # noqa: BLE001
                    logger.exception("heartbeat iteration failed; carrying on")
                    _log_crash("heartbeat", exc)
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._stop.wait(), timeout=STATUS_HEARTBEAT)

        finally:
            tasks = list(getattr(self, "_refresh_tasks", {}).values())
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    def _request_snapshot(self, client):
        # Activity/presence events should refresh promptly without stalling the
        # SSE reader for a 10-second HTTP timeout before it can read chat.
        if hasattr(self, "_refresh_due"):
            self._refresh_due["participants"] = 0
        self._snapshot_requested = True
        self._schedule_refresh("participants", lambda: self._drain_snapshot_requests(client))

    async def _poll_snapshot(self, client):
        await self._refresh_snapshot(client)
        # An event can arrive while the periodic read is already on the wire.
        # The scheduler owns only one task, so that task must drain the event's
        # invalidation too rather than quietly discarding it as «already busy».
        await self._drain_snapshot_requests(client)

    async def _drain_snapshot_requests(self, client):
        fetched = False
        while getattr(self, "_snapshot_requested", False) and not self._stop.is_set():
            # A fixed window, not a sliding debounce: continuous presence must
            # still update the board. An event arriving DURING the fetch sets
            # the bit again and earns one trailing read; dropping it left a
            # task completion stale until the periodic refresh.
            await asyncio.sleep(SNAPSHOT_COALESCE)
            self._snapshot_requested = False
            await self._refresh_snapshot(client)
            fetched = True
        if fetched:
            # A periodic read with no queued invalidation already owns the
            # scheduler's deadline. Moving it to completion+interval made the
            # next three-second heartbeat miss by the request's duration and
            # silently changed ordinary polling from three to six seconds.
            from ..runtime_settings import get
            self._refresh_due["participants"] = time.monotonic() + get("participant_refresh_interval")

    async def _refresh_snapshot(self, client: httpx.AsyncClient) -> None:
        # The initial handshake also fetches directly. Serialize it with the
        # scheduled refresh so neither can overwrite the other's snapshot.tmp.
        if not hasattr(self, "_snapshot_lock"):
            self._snapshot_lock = asyncio.Lock()
        async with self._snapshot_lock:
            await self._fetch_snapshot(client)

    #: Seconds for the whole roster. Nothing coming for ten ends it before.
    ROSTER_WITHIN = 20.0

    async def _fetch_snapshot(self, client: httpx.AsyncClient) -> None:
        from .hub_client import ROSTER_MOST
        try:
            from .. import routes
            generation = routes.generation(self.profile)
            # Validators belong to one authenticated URL, never to a different
            # route/session after reconnect. An older hub simply omits ETag and
            # continues serving ordinary full responses.
            target = (self.profile.url, self.profile.token)
            asked_at = time.monotonic()
            # WHOLE WHERE THE HUB'S TIME IS NOT KNOWN or was read a minute ago: a roster that does not change for five minutes would leave nothing to judge a request by.
            from .. import hub_time
            etag = (getattr(self, "_snapshot_etag", None)
                    if getattr(self, "_snapshot_target", None) == target and hub_time.fresh(self.paths.root) else None)
            from ..runtime_settings import get
            # BOUNDED, and this one first of all: it is read every few seconds for as long as the listener runs, and a host that did not
            # stop had all of this machine's memory.
            r = await bounded_answer.ask(
                client, "GET", f"{self.profile.url}{EXT_PREFIX}/participants",
                headers=request_headers(self.profile.token,
                                        {roster_clocks.OFFER: "1", roster_clocks.EVERY: str(get("participant_refresh_interval")),
                                         **({"If-None-Match": etag} if etag else {})}),
                maximum=ROSTER_MOST, within=Daemon.ROSTER_WITHIN, timeout=10.0,
            )
            if generation != routes.generation(self.profile):
                return
            if r.status_code == 200 or (r.status_code == 304 and etag and self.snapshot):
                if r.status_code == 304:
                    batch = self.snapshot.get("batch")
                    if isinstance(batch, dict) and batch.get("pace") is not None:
                        observed = roster_clocks.read_clocks(r.headers)
                        if observed is None:
                            # A stripping proxy or old hub must not renew a
                            # cached ETA over an old observation. Force the
                            # next scheduled read to recover with full JSON.
                            self._snapshot_etag = None
                            self._snapshot_error = "conditional roster omitted valid pace clocks"
                            return
                        self.snapshot["batch"] = {**batch, **observed}
                self._snapshot_error = ""
                if r.status_code == 200:
                    self.snapshot = r.json()
                    hub_time.note(self.paths.root, self.snapshot)
                elif type(self.snapshot.get("server_time")) in (int, float) and type(self.snapshot.get("fetched_at")) in (int, float):
                    # NOTHING HAS CHANGED BUT THE TIME. Below it is written that this roster was read now; with the hub's time still
                    # of the first reading, whoever reckons by the two (`unheard.hub_now`) had a clock that stood still.
                    self.snapshot["server_time"] += max(0.0, time.time() - self.snapshot["fetched_at"])
                review = getattr(self, "_review", None)
                if review is not None:
                    review.note_clock(r.headers, self.snapshot if r.status_code == 200 else None,
                                      time.time())
                if r.status_code == 200:
                    self._snapshot_target = target
                    self._snapshot_etag = r.headers.get("etag")
                    metadata = self.snapshot.get("routes")
                    if metadata is not None:
                        routes.remember(self.profile, metadata,
                                        original_url=self.profile.url,
                                        expected=(generation[0], generation[1]))
                        if routes.generation(self.profile)[2:] != generation[2:]:
                            changed = getattr(self, "_route_changed", None)
                            if changed is not None:
                                changed.set()
                    self._adopt_identity()
                # The viewer reads this instead of the network, so it keeps
                # working while the hub is briefly unreachable.
                #
                # STAMPED, because it is only rewritten when a fetch SUCCEEDS.
                # A hub that dies leaves the last good roster on disk with
                # everyone marked connected, and nothing in the file says when
                # that was true — so the pane went on showing a room full of
                # people long after the session ended. The reader can only be
                # careful about the age if the age is written down.
                self.snapshot["fetched_at"] = time.time()
                self._roster_as_of = asked_at
                self._maybe_refresh_skills(client)
                # Through the class: stand-ins built as plain namespaces call
                # this method unbound, and must not need to know of it.
                Daemon._maybe_read_capabilities(self)
                try:
                    tmp = self.paths.root / "snapshot.tmp"
                    private_text(tmp, json.dumps(self.snapshot))
                    tmp.replace(self.paths.root / "snapshot.json")
                except OSError:
                    pass
            else:
                self._snapshot_error = f"hub answered {r.status_code}"
        except bounded_answer.Over as exc:
            self._snapshot_error = f"the hub's list of who is here {exc}"
        except (httpx.HTTPError, ValueError) as exc:
            self._snapshot_error = type(exc).__name__

    async def _until_chosen(self) -> None:
        """Wait for the listener's first choice of an address (`routes.CHOOSING`): tried before it, this round was refused, and the next is up to a minute away."""
        from .. import routes
        while routes.still_choosing(getattr(self.profile, "dir", None), str(getattr(self.profile, "url", ""))):
            await asyncio.sleep(0.1)

    def _leave_the_plain_address(self) -> None:
        """Another process of this machine may have learnt of the host's entrance, a command say, while our feed is open at the plain address: it is opened anew, there."""
        from .. import routes
        from ..compatibility import in_the_open
        changed = getattr(self, "_route_changed", None)
        if changed is not None and not changed.is_set() and getattr(self, "_http", None) is not None and in_the_open(str(self.profile.url)) \
                and routes.holds_a_pin(self.profile.dir):
            changed.set()

    async def _publish_capabilities(self, *, force: bool = False) -> None:
        """PUT this participant's capability document (S2.1). Never raises."""
        from . import capabilities
        from .hub_client import HubError
        if force:
            self._takes_no_capabilities = False         # another connection, and perhaps another hub's build
        if self._takes_no_capabilities:
            return
        await self._until_chosen()
        try:
            await asyncio.to_thread(capabilities.publish, self.profile, force=force)
        except (HubError, OSError, ValueError) as exc:
            self._takes_no_capabilities = getattr(exc, "status", None) == 404
            logger.warning("publishing capabilities failed (%s)", type(exc).__name__)

    #: How often this machine's copy of the session is brought up to date, if it
    #: is the session's standby (H6.2). `standby.keep_up` paces itself: this is
    #: only how often it is asked.
    STANDBY_EVERY = 60.0
    _standby_fault: str = ""

    #: Is this the listener of an agent that a station started? None until it was asked; class-level for `__new__` tests.
    _of_a_station: bool | None = None
    #: What `auto_start` has to say to the person: what was started or ended by itself, or why nothing was.
    _auto_said: str = ""
    AUTO_START_EVERY = 15.0

    #: When somebody was first heard of who is not on the roster we hold, and when the request for that roster was made.
    _unlisted_at: float = 0.0
    _roster_as_of: float = 0.0

    def _heard_from(self, env: Envelope) -> None:
        """Every event of the feed, before anything is made of it: is it from somebody who is not on the roster we hold?"""
        if env.sender_id and all(p.get("id") != env.sender_id for p in (self.snapshot or {}).get("participants") or []):
            self._unlisted_at = time.monotonic()

    async def _alone_with_a_stranger(self) -> bool:
        """Is the agent here one that was started by itself, while somebody else may be in the session? Then nothing is typed, and
        the look that ends it comes now. ASKED AT THE HEAD OF THE BEAT, before anything is chosen, and AGAIN AS THE LAST THING
        BEFORE A LINE LEAVES: between the two the hub is read, up to fifteen seconds at a time. And before the acts that go to
        the pane by themselves, `/compact` and a fresh session.

        BY THE FEED'S ORDER: whoever joins is heard of on the feed, by a hello, before anything they send, and the roster
        is read a moment later. From the hello until that roster is here, nothing is typed either."""
        if not Daemon._a_stations(self):
            return False
        from . import auto_start
        try:
            if not (self._unlisted_at > self._roster_as_of and await asyncio.to_thread(
                    lambda: any(auto_start.started(row) for row in [auto_start.mine(self.profile) or {}]))
                    or await asyncio.to_thread(auto_start.shut, self.profile)):
                return False
        except Exception as exc:                              # noqa: BLE001 – closed
            logger.warning("who is in the session could not be told (%s): nothing is typed", type(exc).__name__)
        self._wake_note = "nothing is typed to an agent that was started by itself while somebody else may be in the session"
        getattr(self, "_refresh_due", {})["auto-start"] = 0
        self._beat_auto_start()
        return True

    def _a_stations(self) -> bool:
        """SETTLED BY WHOEVER ASKS FIRST: the first beat types before the look is scheduled, and «not asked yet» passed for no.
        Called through the class, as the gate is: stand-ins that borrow one method of this class have neither."""
        if getattr(self, "_of_a_station", None) is None:
            from ..config import STATION_AGENTS
            self._of_a_station = Path(str(getattr(self.profile, "home", "") or "")).parent.name.startswith(STATION_AGENTS)
        return self._of_a_station

    def _beat_auto_start(self) -> None:
        """Only for an agent in a home that a station made: no other listener loads anything of this."""
        if Daemon._a_stations(self):
            self._schedule_refresh("auto-start", self._look_after_the_slot, interval=self.AUTO_START_EVERY)

    async def _look_after_the_slot(self) -> None:
        from . import auto_start
        if self._goal_waits is None:
            from .goal_delivery import Waits
            self._goal_waits = Waits(self.profile)
        there = getattr(self, "state", "") == "live"
        try:
            self._auto_said = await asyncio.to_thread(functools.partial(
                auto_start.look, self.profile, holds=functools.partial(self._goal_waits.why, there=there)))
        except Exception as exc:                              # noqa: BLE001
            logger.warning("the slot of this agent could not be looked after (%s)", type(exc).__name__)

    def _beat_standby(self) -> None:
        """Only where a key was ever offered from here. Asked by a `stat`, before
        `standby` is imported: it brings the hub's side of a copy with it, and
        nearly no daemon is a standby."""
        if (Path(self.profile.dir) / "standby" / "key.json").exists():
            self._schedule_refresh("standby", self._keep_up_standby, interval=self.STANDBY_EVERY)

    async def _keep_up_standby(self) -> None:
        """One round if one is due, in a process of its own (`standby_round`). THE WAIT FOR IT
        ON A THREAD OF ITS OWN: it may take ten minutes, a stop does not wait for it but ends
        it, and one cut off anywhere leaves the copy that was there, and what had
        arrived for the next round."""
        from . import standby
        fault = ""
        try:
            await _on_its_own_thread(functools.partial(standby.keep_up_apart, self.profile))
        except Exception as exc:                              # noqa: BLE001
            fault = str(getattr(exc, "code", "") or type(exc).__name__)
            # Why it could not even start, which no code says and nothing else will.
            why = f": {getattr(exc, 'detail', '')}" if fault == "round_failed" else ""
        if fault != self._standby_fault:                      # said when it changes, not each minute
            self._standby_fault = fault
            if fault:
                logger.warning("this machine's copy of the session is not being kept up (%s)%s", fault, why)
            else:
                logger.info("this machine's copy of the session is being kept up again")

    #: The review loop (R3.1, `review_wiring`), or None before `run` has made it.
    #: Class-level for `__new__` tests.
    _review: Any = None
    #: And what tells the hub of it (`review_sender`), made with it.
    _review_sender: Any = None
    _review_followups: Any = None
    _review_turns: Any = None
    #: Rounds of goal reads for it, at least this far apart. Each round is a client
    #: of its own, which asks the hub who it is first, and the hub answers that 60
    #: times a minute for one address: eight daemons on one machine reading at
    #: every beat, as goals change hands, would be 160.
    REVIEW_READS_EVERY = 10.0

    async def _start_review(self) -> None:
        from .review_wiring import ReviewWiring
        from ..runtime_settings import get
        review = ReviewWiring(str(self.profile.participant_id or ""), self.profile.dir)
        try:
            await asyncio.to_thread(review.load, self.inbox)
        except (sqlite3.Error, OSError, ValueError) as exc:
            logger.warning("the review loop starts without what the inbox knows (%s)",
                           type(exc).__name__)
        review.tune(get("orchestration_review_interval_seconds"), time.monotonic())
        from .review_sender import ReviewSender
        self._review_sender = await asyncio.to_thread(ReviewSender, review.me, self.profile)
        from .review_followup import FollowUps
        self._review_followups = await asyncio.to_thread(FollowUps, self.profile, self._review_sender)
        from .review_turns import ReviewTurns
        self._review_turns = await asyncio.to_thread(functools.partial(
            ReviewTurns, self.profile, self._review_followups, hub=self._hub_client))
        self._review = review

    def _hub_client(self) -> Any:
        from ..routes import options
        from .hub_client import HubClient
        return HubClient(self.profile.url, self.profile.token, session=getattr(self.profile, "session_id", ""),
                         state_dir=getattr(self.profile, "dir", None), **options(self.profile))

    #: Steps of a reasoning turn, at least this far apart; off, there are none.
    REVIEW_TURNS_EVERY = 10.0

    async def _review_turn(self) -> None:
        from .hub_client import HubError
        try:
            await _on_its_own_thread(self._review_turns.round)
        except (HubError, OSError, ValueError, sqlite3.Error) as exc:
            logger.info("the reasoning turns wait (%s)", type(exc).__name__)

    def _beat_review(self) -> None:
        """On the beat: the setting as it is now, the records to read, the pass."""
        review = self._review
        if review is None or not review.me:
            return
        from ..runtime_settings import get
        now = time.monotonic()
        if review.tune(get("orchestration_review_interval_seconds"), now):
            # SAID AT ONCE. A daemon that stopped reviewing holds its subjects
            # for as long as its document says it does not.
            self._schedule_refresh("capabilities-review", self._publish_capabilities)
        if self._review_turns.due():
            self._schedule_refresh("review-turns", self._review_turn, interval=self.REVIEW_TURNS_EVERY)
        if not review.schedule.every:
            return                          # off: `_schedule_refresh` at 0 is every beat
        if self._http is not None and (review.list_due(now) or review.to_read(now)):
            self._schedule_refresh("review-goals", self._read_review_goals,
                                   interval=self.REVIEW_READS_EVERY)
        if review.schedule.due(now):
            self._schedule_refresh("review", self._review_pass)
        if self._http is not None and (self._review_sender.due() or self._review_followups.due()):
            self._schedule_refresh("review-send", self._send_review,
                                   interval=self.REVIEW_SENDS_EVERY)

    #: Rounds of what the review has to say, at least this far apart: a round may
    #: find that the hub has not answered yet, and is then to be asked later.
    REVIEW_SENDS_EVERY = 6.0

    #: The first pass over a request to this agent (R3.13, `refine`); off unless two settings are on, and made only
    #: then (`_the_refining`); class-level for `__new__` tests.
    _refining: Any = None
    #: Set while no step of it runs: what a stop waits for, shortly.
    _refine_at_rest: Any = None
    #: Its steps, at least this far apart: one asks the hub with some three clients of its own (`REVIEW_READS_EVERY`).
    REFINE_EVERY = 10.0

    def _make_refining(self) -> Any:
        from .refine import Refining, first_pass
        # NOT BESIDE AN ARMED MONITOR. `collab listen` is a process of its own and shows the agent every request at
        # once: the agent and the pass would each settle the same one. With one armed the pass is off, and whatever
        # it had under way goes to the agent.
        return Refining(self.profile, hub=self._hub_client, first=lambda: first_pass() and not watchers(self.profile))

    def _refine_on(self) -> bool:
        """Is there any use for it? ASKED WITHOUT LOADING IT: off, no daemon loads what a model is called through.
        Its file is there after a run that had it on, and what that left under way goes to the agent."""
        from ..runtime_settings import get
        try:
            on = get("orchestration_reasoner") == "cli" and get("orchestration_refine") == "first-pass"
        except KeyError:
            on = False
        return on or (Path(self.profile.dir) / "turns-refine.json").exists()

    async def _the_refining(self) -> Any:
        """The one object, made when there is first a use for it, or None."""
        if self._refining is None and self._refine_on():
            self._refine_at_rest = threading.Event()
            self._refine_at_rest.set()
            try:
                self._refining = await asyncio.to_thread(self._make_refining)
            except (OSError, ValueError, sqlite3.Error) as exc:
                self._say_once("refine", f"no first pass over requests ({type(exc).__name__})")
        return self._refining

    async def _refine_pass(self) -> None:
        from .hub_client import HubError

        def step() -> Any:
            self._refine_at_rest.clear()
            try:
                return self._refining.tick()
            finally:
                self._refine_at_rest.set()
        try:
            found = await _on_its_own_thread(step)
        except (HubError, OSError, ValueError, sqlite3.Error) as exc:
            logger.info("the first pass over a request waits (%s)", type(exc).__name__)
            return
        if found.did in ("asked", "handed"):
            self._check_intakes()           # there is a goal, a question or a line for the agent now

    async def _send_review(self) -> None:
        def both() -> tuple[bool, list[str]]:
            # IN THIS ORDER: a finding is at the hub before anything is done about it.
            roster, goals = self._review_sender.round(time.monotonic)
            return roster, [*goals, *self._review_followups.round(time.monotonic)]

        try:
            # NOT WAITED FOR BY A STOP: the hub dripping its list held one up for
            # 16 s, and `collab kill` ends the process after five (R10C-12). What
            # was not sent is in the outbox, or found again by the next pass.
            roster, goals = await _on_its_own_thread(both)
        except (sqlite3.Error, OSError, ValueError) as exc:
            logger.info("the review's findings wait (%s)", type(exc).__name__)
            return
        for goal_id in goals:
            self._review.read_again(goal_id)
        if roster and self._http is not None:
            # WHO IS HERE CHANGED since the roster was read, which moves no
            # revision: read it now, and look again as soon as it is here.
            self._request_snapshot(self._http)
        if roster or goals:
            self._review.look_again(time.monotonic())

    #: The most of the goal list that is read: the hub cuts it at 1 MiB of goals.
    REVIEW_LIST_MAX = 2 * 1024 * 1024

    async def _read_review_goals(self) -> None:
        from ..routes import options
        from .hub_client import AnswerTooLarge, HubClient, HubError, MalformedAnswer, OpRefused

        class NotNow(HubError):
            pass

        def read() -> None:
            with HubClient(self.profile.url, self.profile.token,
                           session=getattr(self.profile, "session_id", ""),
                           state_dir=getattr(self.profile, "dir", None),
                           **options(self.profile)) as hub:
                def fetch(goal_id: str) -> dict[str, Any]:
                    try:
                        return hub.goal(goal_id)
                    except OpRefused as refused:
                        if refused.status == 404:
                            raise
                        raise NotNow(refused.code) from None      # rate_limited, a policy
                review = self._review
                if review.list_due(time.monotonic()):
                    review.read_list(lambda *after: hub._bounded_get(
                        f"{EXT_PREFIX}/goals", params=dict(zip(("after_at", "after_id"), after)),
                        maximum=self.REVIEW_LIST_MAX, label="goals"), time.monotonic, time.time)
                review.read(review.to_read(time.monotonic()), fetch, time.monotonic,
                            (OpRefused, AnswerTooLarge, MalformedAnswer))

        try:
            await _on_its_own_thread(read)      # as `_send_review`
        except (HubError, OSError, ValueError, KeyError, TypeError) as exc:
            logger.info("the review's goal records wait (%s)", type(exc).__name__)

    #: Has the feed of this connection told all that was said before it was opened (`ready`)? «Live» begins with the connection, and a member that had just
    #: joined judged a thread by the half of it that had come: it found a debate that nobody had put to anybody, and a second person was told.
    _all_heard: bool = True
    #: While it has not: seconds that the connections before this one stood, since when this one does, and whether the log says that it was not waited for
    #: any longer.
    _hearing: float = 0.0
    _opened: float | None = None
    _half_said: bool = False

    @contextlib.asynccontextmanager
    async def _filling_in(self):
        """One connection of the feed. WHAT IT TOLD IS KEPT, and the next one goes on behind it: so does the wait."""
        if self._all_heard:
            self._hearing, self._half_said = 0.0, False
        self._all_heard, self._opened = False, time.monotonic()
        try:
            yield
        finally:
            self._hearing, self._opened = self._hearing + time.monotonic() - self._opened, None

    def _heard_enough(self) -> bool:
        """BOUNDED (`ALL_HEARD_WITHIN`), over all connections until one has told everything: a listener that waited for ever would notice nothing of any
        kind, with its feed open, and nobody else would be drawn in its place."""
        if self._all_heard:
            return True
        waited = self._hearing + (0.0 if self._opened is None else time.monotonic() - self._opened)
        if waited < ALL_HEARD_WITHIN:
            return False
        if not self._half_said:
            self._half_said = True
            logger.warning("the hub has not told all that was said before for %.0f s; this listener reviews with what it has", waited)
        return True

    async def _review_pass(self) -> None:
        """One pass, and its trace: how long, how late, whether it saw it all."""
        review, began = self._review, time.monotonic()
        found = await asyncio.to_thread(review.run, self.snapshot, live=self.state == "live" and self._heard_enough())
        if not found.incomplete:
            self._review_sender.take(found, mine=review.mine, holders=review.holders,
                                     generation=review.generation, picture=review.picture)
            self._review_followups.take(found, people=review.people, looked=review.looked)
        from ..orchestration_schema import new_op_id
        diagnostics.trace("review.pass", op=new_op_id(), stage="review",
                          dur_ms=int((time.monotonic() - began) * 1000),
                          late_ms=int(review.late * 1000),
                          outcome="ok" if review.whole else "uncertain")

    #: The wake command and binding the capability document last carried,
    #: or None before the first publish. Class-level for `__new__` tests.
    _binding_seen: Any = None
    #: The hub of this connection has no such route (404: one older than capabilities). NOT ASKED AGAIN before the next
    #: connection: a listener beside a 2.0.3 hub sent its document at every beat, some 24 new connections in 40
    #: seconds, and each was refused.
    _takes_no_capabilities: bool = False

    async def _publish_binding_if_moved(self) -> None:
        """Publish the capability document AT ONCE when the thread binding
        moved – a first bind, a re-armed wake (`collab start` in a replaced
        pane, another process), a new generation. Never raises.

        The document was re-sent only on the 15 s round, so for up to 15 s
        the hub held the OLD generation: a goal addressed in that window named
        it, and was refused at delivery as `stale_target` though the agent
        was there to take it. Read off the loop; one PUT when it moved.
        """
        from . import capabilities, thread_binding
        from .hub_client import HubError

        def state() -> tuple:
            from .. import wake
            command = tuple(wake.read_config(DaemonPaths(self.profile.dir).root).command or ())
            from . import auto_start
            return command, json.dumps(thread_binding.public(thread_binding.load(self.profile))), auto_start.away(self.profile)

        await self._until_chosen()
        try:
            now = await asyncio.to_thread(state)
            if now == self._binding_seen or self._takes_no_capabilities:
                return
            await asyncio.to_thread(capabilities.publish, self.profile)
            # Read AFTER publishing: building the document binds, and may
            # itself move the generation – that is the one now published.
            self._binding_seen = await asyncio.to_thread(state)
        except (HubError, OSError, ValueError) as exc:
            self._takes_no_capabilities = getattr(exc, "status", None) == 404
            logger.warning("publishing the binding failed (%s)", type(exc).__name__)

    #: By the clock that nobody sets: when this listener had last read what everybody published, and when from the start for another count.
    _capabilities_at: float = float("-inf")
    _anew_at: float = float("-inf")

    def _maybe_read_capabilities(self) -> None:
        """Page what moved when the roster revision passed the cached one; from the start where another store counts now."""
        from . import capabilities
        from .host_term import known
        roster = self.snapshot
        rev = roster.get("roster_rev")
        if not isinstance(rev, int) or not hasattr(self, "_schedule_refresh"):
            return
        held = capabilities.cached(self.profile.dir)
        anew = capabilities.of_another_count(held, int(known(self.profile.dir) or 0))        # a term only rises: no bound needed
        counted = (not anew and self._roster_as_of > self._capabilities_at and time.monotonic() - self._anew_at >= ANEW_EVERY
                   and capabilities.of_another_count(held, 0, roster))
        if rev <= held["roster_rev"] and not anew and not counted:
            return

        async def read() -> None:
            from .hub_client import HubError
            try:
                await asyncio.to_thread(capabilities.read_all, self.profile, **({"anew": True} if anew or counted else {}))
            except (HubError, OSError, ValueError) as exc:
                logger.warning("reading capabilities failed (%s)", type(exc).__name__)
                return
            # ONLY NOW: noted as it was asked for, one that failed was not tried again before the count had passed us.
            self._capabilities_at = time.monotonic()
            if counted:
                self._anew_at = self._capabilities_at

        self._schedule_refresh("capabilities-read", read)

    def _maybe_refresh_skills(self, client: httpx.AsyncClient) -> None:
        """Fetch peers' skill lists when a count changed, or every SKILLS_REFRESH.

        The roster carries only counts (R4), so a change there is the cue; the
        lists are read at most once per change, validated with an ETag, and
        cached for the dashboard, which then needs no hub call of its own (R12).
        Nothing is fetched while nobody shares a list, and failures back off.
        """
        people = self.snapshot.get("participants", [])
        if not any(p.get("skills_count") for p in people):
            return
        signature = tuple(sorted((p.get("id", ""), p.get("skills_count")) for p in people))
        now = time.time()
        if now < getattr(self, "_skills_retry_at", 0.0):
            return
        if (signature == getattr(self, "_skills_signature", None)
                and now - getattr(self, "_skills_at", 0.0) < SKILLS_REFRESH):
            return
        self._schedule_refresh("skills", lambda: self._fetch_skills(client, signature))

    async def _fetch_skills(self, client: httpx.AsyncClient, signature=None) -> None:
        try:
            await asyncio.wait_for(Daemon._fetch_skills_once(self, client, signature), SKILLS_FETCH_SECONDS)
        except asyncio.TimeoutError:
            Daemon._skill_refresh_failed(self)

    def _skill_refresh_failed(self) -> None:
        backoff = min(max(2 * getattr(self, "_skills_backoff", 1.5), 3.0), SKILLS_REFRESH)
        self._skills_backoff, self._skills_retry_at = backoff, time.time() + backoff

    async def _fetch_skills_once(self, client: httpx.AsyncClient, signature=None) -> None:
        # Revalidate only what is on disk: an ETag kept after a failed write
        # turned every later answer into a 304 and the cache never appeared.
        etag = getattr(self, "_skills_etag", None) if self.paths.skills.exists() else None
        try:
            async with client.stream(
                    "GET", f"{self.profile.url}{EXT_PREFIX}/participant-skills",
                    # identity: the read limit must bound bytes on the wire, and
                    # a small gzip body could inflate far past it in memory.
                    headers=request_headers(self.profile.token, {"Accept-Encoding": "identity",
                                                                 **({"If-None-Match": etag} if etag else {})}),
                    timeout=10.0) as r:
                if r.status_code == 304 and etag:
                    data = None
                elif r.status_code == 404:
                    data = {"unsupported": True}  # a hub older than skill lists
                elif r.status_code == 200:
                    # A peer can ignore identity; reject before HTTPX inflates a
                    # single chunk beyond the cap (32KiB previously cost 65MiB).
                    if r.headers.get("content-encoding", "").strip().lower() not in ("", "identity"):
                        raise ValueError("encoded participant skill lists are unsupported")
                    declared = r.headers.get("content-length", "")
                    if declared.isdigit() and int(declared) > SKILLS_MAX_BYTES:
                        raise ValueError("participant skill lists exceed the read limit")
                    raw = bytearray()
                    async for chunk in r.aiter_bytes():
                        if len(raw) + len(chunk) > SKILLS_MAX_BYTES:  # checked before growing
                            raise ValueError("participant skill lists exceed the read limit")
                        raw.extend(chunk)
                    body = json.loads(bytes(raw))
                    people = body.get("participants") if isinstance(body, dict) else None
                    if not isinstance(people, list):
                        raise ValueError("malformed participant skill lists")
                    data = {"participants": people, "untrusted": True}
                    new_etag = r.headers.get("etag")
                else:
                    raise ValueError(f"hub answered {r.status_code}")
            if data is not None:
                data["fetched_at"] = time.time()
                tmp = self.paths.root / "skills.tmp"
                private_text(tmp, json.dumps(data))
                tmp.replace(self.paths.skills)
                if "participants" in data:
                    self._skills_etag = new_etag  # only once the cache it validates exists
        except (httpx.HTTPError, ValueError, OSError, RecursionError):
            # RecursionError: a hostile hub's deeply nested JSON must back off too.
            Daemon._skill_refresh_failed(self)
            return
        self._skills_backoff, self._skills_retry_at = 0.0, 0.0
        self._skills_signature, self._skills_at = signature, time.time()

    def _adopt_identity(self) -> None:
        """Take our current name and id from the hub.

        We may have renamed ourselves — possibly from another terminal — and a
        stale copy of our own name would make us count ourselves as somebody
        else, which is what turns the roster into "alone".
        """
        changed = False
        if (pid := self.snapshot.get("you_id")) and pid != self.profile.participant_id:
            self.profile.participant_id = pid
            changed = True
        if (name := self.snapshot.get("you")) and name != self.profile.name:
            logger.info("our display name is now %s", name)
            self.profile.name = name
            changed = True
        if (host := self.snapshot.get("host")) and host != self.profile.host_name:
            self.profile.host_name = host
            changed = True
        if changed:
            # Not `make_current`: this runs on every snapshot refresh — every
            # nine seconds and on every roster event — and moving the pointer
            # from there would switch which session the CLI answers about while
            # somebody is working in a different one. A hotter path than the
            # reconnect one, and the same mistake.
            self._save_profile()

    def _save_profile(self, *, make_current: bool = False) -> None:
        """Our copy to `profile.json`, WITHOUT TAKING THE ROLE BACK: who hosts is
        written there by a handoff, and a whole profile saved over it for a new
        address or a new name would make the former host one again."""
        self._follow_role()
        self.profile.save(make_current=make_current)

    #: The profile was given the address of another host: the feed in hand is the
    #: former one's.
    _host_moved: bool = False

    def _follow_role(self) -> None:
        """Host or guest, as `profile.json` says it now.

        Read once, at start, it outlived a handoff: the daemon of the machine
        that had given the session up went on announcing itself as its host, and
        at the next drop started that machine's hub again – a second one.
        Anything but a plain yes or no in the file changes nothing.

        WITH THE ROLE COME THE ADDRESS AND THE HOST'S NAME, written there in the
        same moment, and the feed is opened again. Kept back, the next save put
        the former host's address over the new one, and every command on this
        machine went there. At any other time the address is ours to say."""
        try:
            written = json.loads((Path(self.profile.dir) / "profile.json").read_text(encoding="utf-8"))
            hosts = written.get("is_host")
        except (OSError, ValueError, AttributeError, TypeError):
            return
        if type(hosts) is not bool or hosts == bool(self.profile.is_host):
            return
        logger.warning("this participant %s this session now", "hosts" if hosts else "no longer hosts")
        self.profile.is_host = hosts
        if (waker := getattr(self, "waker", None)) is not None:
            waker.is_host = hosts               # which standing reminder the agent gets
        from .. import routes
        if isinstance(written.get("host_name"), str) and written["host_name"]:
            self.profile.host_name = written["host_name"]
        where = written.get("url")
        if isinstance(where, str) and routes.url(where) and where != self.profile.url:
            self.profile.url = where
            self._host_moved = True
            if (changed := getattr(self, "_route_changed", None)) is not None:
                changed.set()

    def _follow_url_change(self) -> None:
        """Pick up a new address for the hub we were talking to.

        A restarted free tunnel comes back on a different URL, and a hub the
        host had to revive comes back on a different port. Either way the
        session is the same session — same store, same tokens, same history —
        and only the address moved.
        """
        wanted = self._hub_address()
        if wanted and wanted != self.profile.url:
            logger.warning("hub address changed to %s", wanted)
            self.profile.url = wanted
            # WITHOUT MOVING THE POINTER. `save()` also writes `home/current`,
            # so a background daemon quietly made ITS session the one the CLI
            # answers about — while somebody was working in another one.
            self._save_profile()

    def _hub_address(self) -> str:
        return saved_hub_address(self.profile, prefer_local=True)

    def _revive_hub_if_host(self) -> None:
        """Restart our own hub if it died — same session, same tokens.

        Only the host can do this: it is the one holding the session database,
        so relaunching it keeps every invite and participant token valid rather
        than forcing everyone to rejoin.
        """
        if not self.profile.is_host:
            return
        from ..server.session import HubConfig

        cfg = HubConfig.load(self.profile.session_id, self.profile.home)
        if cfg is None or not cfg.pid:
            return
        # STOPPED ON PURPOSE STAYS STOPPED. A hub that exited gracefully
        # records why (hub_main); one that crashed or was SIGKILLed records
        # nothing and is revived. Without this a hub somebody stopped — or one
        # that stopped itself because its agent had gone — was started again
        # on the next feed drop, and `collab host --resume` then met «already
        # has a running hub».
        if isinstance(getattr(cfg, "stopped", None), dict):
            return
        # Never `except OSError` around `kill(pid, 0)`: EPERM is a hub that is
        # alive and not ours to signal, and restarting on top of it would put
        # a second hub on the session.
        # BY STAMP, NOT BY NUMBER: a pid reused by another process looked
        # alive, so a dead hub was never revived. The stamp also refuses one
        # written on another boot. (The hub itself refuses to run twice on a
        # session: hub.lock, in hub_main.)
        from ..server.session import lock_holder
        if cfg.hub_stamp().alive() or lock_holder(cfg) is not None:
            return  # a hub runs (the recorded one, or the lock's holder): not dead

        logger.warning("hub process %s is gone; restarting it", cfg.pid)
        # THE LOG OPENER, closed once the child has it: a bare `open("a")` here
        # leaked one descriptor per restart into this long-lived process. Not
        # trimmed HERE — this runs on the event loop, and a trim is a copy of
        # up to a generation — but by this daemon's own `logcap` watcher
        # thread, which on a host watches `hub.log` (see daemon_main), so a hub
        # that dies before its own watcher starts is still capped.
        # Through the same helper as `collab host`, so the revived hub's pid
        # and stamp are on record at once: until its own first save, hub.json
        # still named the dead one, and `collab kill` stopped nothing.
        from ..server.session import spawn_hub
        spawn_hub(cfg, {**os.environ, "COLLAB_HOME": cfg.home,
                        **({"COLLAB_AGENT_KIND": k} if (k := current_kind()) else {})},
                  self.paths.root / "hub.log", trim=False)

    # --- the feed --------------------------------------------------------------

    async def run(self) -> None:
        # BEFORE THE STATE DIRECTORY, for the same reason the lock is taken
        # before anything else: a daemon that is not going to run must leave
        # nothing behind that says it did. A platform with no locking
        # primitive cannot be made safe by any amount of care further down, so
        # this stops rather than coming up as the second daemon nobody can
        # see. The CLI refuses first and in front of the person who typed the
        # command; this is the backstop for a daemon started by hand, and it
        # says the same thing into daemon.log.
        if not exclusive.locking_available():
            logger.error("%s", exclusive.UNSUPPORTED_PLATFORM)
            return
        private_folder(self.paths.root)
        # BEFORE ANY SHARED STATE, because a daemon that is not the daemon must
        # leave no trace. Two of them for one session both used to come up:
        # `ensure_daemon` checks and then spawns with nothing in between, and
        # the window is the whole of a Python start-up because nothing is
        # written until this point. The second overwrote the first's pid file,
        # and then whichever died first deleted the *survivor's* — leaving a
        # daemon that was streaming the feed, invisible to `is_running`,
        # unreachable by `stop`, and replaced by a third on the next join.
        if not self._lock.acquire():
            logger.warning("another daemon already holds %s — leaving it alone",
                           self.profile.session_id)
            return
        try:
            await self._serve()
        finally:
            if not self.follow:                 # else it goes on to the one that comes (`own_files.again`)
                self._lock.release()

    def _write_its_number(self) -> None:
        # Written before the first await, so the pid is on disk by the time
        # whoever spawned us goes looking. The number keeps the first line —
        # that is what the rest of the tree reads out of this file — and the
        # start time goes underneath it. WHOLE: a listener that goes on as itself after an
        # update has its number in there already, and serves.
        private_text_whole(self.paths.pid, exclusive.stamp())

    async def _serve(self) -> None:
        try:
            self._files = await asyncio.to_thread(own_files.Files)
        except OSError as exc:                  # in the middle of an install: then it is a listener as it was before
            logger.warning("collab's own files could not be read (%s): this listener will not notice another version", type(exc).__name__)
        self._write_its_number()
        # ATTACHED HERE, after the lock is won and before anything can go
        # wrong. A daemon that lost the race must leave nothing behind, this
        # file included, and everything worth recording happens below.
        diagnostics.begin(self.paths.root, "daemon")
        diagnostics.sweep(force=True)
        diagnostics.log("start", version=__version__, host=bool(self.profile.is_host))
        from .. import routes
        routes.CHOOSING.add(str(self.profile.dir))      # until `_connect_forever` has an address
        if closed := await asyncio.to_thread(close_session_files, self.paths.root):
            logger.info("%d files of this session were open to others of this machine by their own mode, and are closed", closed)
        await self.bridge.start()
        self.profile.bridge_port = self.bridge.port
        # This one DOES claim the pointer: a daemon starting up for a session is
        # that session beginning, which is exactly when `current` should move.
        self._save_profile(make_current=True)
        self.write_status()
        # The repository's private session index (L1.10): a new terminal, with
        # a new agent key, finds this session through it instead of hosting a
        # second one. Never raises; a failure costs discovery, not the daemon.
        from . import workspace
        workspace.record(self.profile, source="daemon")
        # The first-reply table, read OFF the loop before the feed opens.
        from .station_forward import load_awaiting
        with contextlib.suppress(Exception):
            await asyncio.to_thread(load_awaiting, self.profile)
        # S2.5: a goal a dead process was typing is HELD, never typed again.
        with contextlib.suppress(Exception):
            from .goal_delivery import Deliveries
            await asyncio.to_thread(Deliveries(self.profile.dir).recover)
        await self._resume_goal_notes()
        try:
            await asyncio.to_thread(self._take_up_the_last)
        except Exception as exc:                              # noqa: BLE001
            logger.warning("whether the last listener left a message unrung is not known (%s)", type(exc).__name__)
        await self._start_review()
        with contextlib.suppress(OSError, sqlite3.Error):
            from .followup_notices import begin
            await asyncio.to_thread(begin, self.profile, self.inbox)
        self._look_for_questions()
        with contextlib.suppress(OSError, sqlite3.Error):
            from . import remote_launch
            await asyncio.to_thread(remote_launch.begin, self.profile, self.inbox)

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, self._stop_as_told)

        heartbeat = asyncio.create_task(self._heartbeat_loop())
        # RACED AGAINST THE STOP rather than simply awaited. `_stop` is set by
        # SIGTERM and, since the daemon started following its agent, by the
        # heartbeat too — and the feed only looks at it as each event arrives.
        # So on a quiet session a stop waited for the hub's next keepalive, and
        # on one whose hub had already gone it waited out the read timeout.
        # Both of those are now the instant the event is set.
        feed = asyncio.create_task(self._connect_forever())
        stopping = asyncio.create_task(self._stop.wait())
        #: The feed's own exception, if it ended by raising one. Bound before
        #: the `try` so that a shutdown which fails on its way to setting it
        #: does not turn into a `NameError` below.
        failure: BaseException | None = None
        try:
            await asyncio.wait({feed, stopping},
                               return_when=asyncio.FIRST_COMPLETED)
            if feed.done() and not self._stop.is_set() and isinstance(fault := feed.exception(), Exception):
                await self._met_new_files(fault)
        finally:
            routes.CHOOSING.discard(str(self.profile.dir))
            self._stop.set()
            stopping.cancel()
            feed.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await stopping
            # KEPT AND RAISED AFTER THE WHOLE `finally`, not inside it. When
            # the feed ends by raising, that exception is what `run_daemon`
            # records as a crash — but the shutdown below is what puts the pid
            # file, the lock and the peer record back, and re-raising in the
            # middle of it would skip all of that and leave the session looking
            # occupied by a process that had died. Raising at the END of the
            # `finally` would fix that and introduce a subtler fault: it would
            # REPLACE an exception already on its way out, so a daemon being
            # cancelled would report itself as having crashed. Outside the
            # block, the language does the right thing on its own — a
            # propagating exception never reaches the raise at all.
            try:
                await feed
            except asyncio.CancelledError:
                pass
            except BaseException as exc:            # noqa: BLE001
                # Not where it was the files, and what comes of that is decided or a person has said stop.
                failure = None if self._netted and isinstance(exc, Exception) else exc
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat
            if (turns := self._review_turns) is not None:
                # THE PROGRAM A TURN RUNS IS ENDED BY US, on the turn's own thread: a
                # process that left at once would leave it running, and paid for.
                turns.stop()
                await asyncio.to_thread(turns.at_rest.wait, 3.0)
            if (refining := self._refining) is not None:
                refining.stop()             # as above
                await asyncio.to_thread(self._refine_at_rest.wait, 3.0)
            service = getattr(self, "_conversation", None)
            if service is not None:
                await service.stop()
            poller = getattr(self, '_worker_stats_poller', None)
            if poller is not None:
                await poller.stop()
            await self._finish_any_wake()
            await self._finish_goal_notes()
            await self.bridge.stop()
            self.waits = ""
            self.state = "starting" if self.follow else "stopped"
            self.write_status()
            diagnostics.log("stop", failures=self.failures)
            if not self.follow:                 # else it is the same process that goes on
                peers.withdraw(self.profile.session_id)
            # A listener stopping is a guest leaving; for a host the hub is
            # still there, so only give up the lock when it is ours to give —
            # and only while it still names this process. It records a listener
            # pid and nothing here read it, so a daemon shutting down released
            # a claim that another one was standing behind.
            held = lockfile.read(self.profile.home)
            if lockfile.is_ours(held, self.profile.session_id) \
                    and held.listener_pid == os.getpid() and not self.follow \
                    and not self.profile.is_host:
                lockfile.release(self.profile.home)
            # ONLY IF IT IS STILL OURS. Unconditional, this is what turned a
            # lost race into a permanent fault: the losing daemon removed the
            # winner's pid file, and nothing could find the winner again.
            if self._owns_pid_file() and not self.follow:
                with contextlib.suppress(OSError):
                    self.paths.pid.unlink()
        if failure is not None:
            raise failure

    def _owns_pid_file(self) -> bool:
        """Does `daemon.pid` still name this process, and not merely this pid?"""
        try:
            pid, began = exclusive.parse(self.paths.pid.read_text())
        except OSError:
            return False
        return pid == os.getpid() and exclusive.same_process(began, os.getpid())

    #: When the feed was first missed since it was last live, by the monotonic clock.
    _away_since: float | None = None
    #: When this feed became live; None while there is none.
    connected_since: float | None = None

    async def _connect_forever(self) -> None:
        backoff = BACKOFF_START
        let_off = float("-inf")
        self._http = None
        while not self._stop.is_set():
            began = time.monotonic()
            try:
                from .. import routes
                self._host_moved, asked = False, self.profile.url
                heard: list[str] = []
                listening = routes.HEARD.set(heard)
                try:
                    selected = await routes.select(self.profile)
                finally:
                    routes.HEARD.reset(listening)
                if self.profile.url != asked:
                    continue                # another host meanwhile: what was chosen is the former one's
                if not selected:
                    how = routes.worst(heard)
                    raise NoRoute("no authenticated session route is reachable" + (
                        ": the host is asked too often from this address and could not prove itself" if how == "too_often" else ""), how)
                if selected != self.profile.url:
                    self.profile.url = selected
                    self._save_profile()
                routes.CHOOSING.discard(str(getattr(self.profile, "dir", "")))
                # Each reconnect builds a new pool. A certificate change must
                # never reuse connections authenticated with the previous pin.
                async with httpx.AsyncClient(
                        timeout=httpx.Timeout(10.0, read=READ_TIMEOUT),
                        # AS MANY KEPT AS ALLOWED: httpcore counts every open connection
                        # against the kept ones, those in use too. With two, and the
                        # stream one of them, each round of the housekeeping closed one
                        # and opened another: 12 connections with the token in 40
                        # seconds, now 6.
                        limits=httpx.Limits(max_connections=8, max_keepalive_connections=8),
                        # Directly to an address of this machine, as `HubClient` goes.
                        trust_env=not _is_loopback(self.profile.url),
                        **{"verify": routes.shared_trust(), **routes.options(self.profile)}) as client:
                    # EVERY CONNECTION ASKS WHOSE HUB IT IS, as it is opened. What is due
                    # when a hub ends goes out on new ones, before the stream's end is seen
                    # here, to whoever has the port by then.
                    from . import host_term
                    bounded_answer.install(client)
                    session = getattr(self.profile, "session_id", "") or ""
                    asks = asks_first.install(client, lambda: self.profile.url, lambda: session, lambda: host_term.known(self.profile.dir),
                                               lambda: self.profile.token)
                    # Persisted v1 profiles skip /join entirely. Check the
                    # running host before heartbeat/worker code can use a token.
                    # And refuse one the session has moved away from: it names a
                    # lower term than this profile has been served under (H6.1).
                    # WHERE NO CONNECTION CAN BE ASKED, through a proxy of the environment's,
                    # it is asked once more by a request (`asks_first.prove`).
                    self._term_offered = await asks_first.prove(client, self.profile.url, session, asks, functools.partial(
                        check_host, session=session, known_term=host_term.known(self.profile.dir),
                        stale_said=host_term.said(self.profile.dir),
                        # Never sent: what a first host's proof is checked with.
                        token=self.profile.token, shown=asks.shown if asks is not None else None, vouched=routes.vouched(self.profile)))
                    self._http = client
                    self._route_changed = asyncio.Event()
                    if self.profile.url != selected:
                        self._route_changed.set()       # it moved while this one was being opened
                    await self._refresh_snapshot(client)
                    stream = asyncio.create_task(self._stream_once(client))
                    changed = asyncio.create_task(self._route_changed.wait())
                    try:
                        await asyncio.wait({stream, changed}, return_when=asyncio.FIRST_COMPLETED)
                        if self._route_changed.is_set():
                            raise RouteMoved("the session has another host now" if self._host_moved
                                             else "the local route certificate changed")
                        await stream
                    finally:
                        stream.cancel()
                        changed.cancel()
                        await asyncio.gather(stream, changed, return_exceptions=True)
                    self._http = None
                    backoff = BACKOFF_START
            except asyncio.CancelledError:
                self._http = None
                raise
            except Exception as exc:  # any drop is a reconnect, not a crash
                if self._stop.is_set():
                    # NOBODY RECONNECTS ANY MORE, and what stands below loads eight modules where the connection had held until now: from the
                    # next version's files, if that is why this one goes.
                    self._http = None
                    return
                self._http = None
                self.state = "reconnecting"
                from .away import answered
                self._away_how = answered(exc)
                # THE PAUSE OF AN EARLIER ABSENCE IS OVER once the feed was live for longer than any pause: only a
                # stream that ended without an error reset it, so one drop, hours later, waited half a minute.
                if self.connected_since is not None and time.time() - self.connected_since >= BACKOFF_CAP:
                    backoff = BACKOFF_START
                self.connected_since = None
                # A FEED WE LEFT OURSELVES IS NO FAILURE: the hub has just answered. Counted, the first connection to
                # a hub that moved doubled the pause its absence had already brought to `BACKOFF_CAP`, and the
                # listener stayed away from a hub it had found. ONE IN `BACKOFF_CAP` SECONDS: a hub that names
                # another certificate each time would otherwise be asked twice a second for as long as it does.
                left = isinstance(exc, RouteMoved) and time.monotonic() - let_off >= BACKOFF_CAP
                if left:
                    let_off, backoff = time.monotonic(), BACKOFF_START
                else:
                    self.failures += 1
                now = time.monotonic()
                self._away_since = now if self._away_since is None else self._away_since
                cap = QUICK_CAP if (isinstance(exc, NoRoute) and now - began < QUICK
                                    and now - self._away_since < QUICK_FOR) else BACKOFF_CAP
                backoff = min(backoff, cap)
                # REVIVE FIRST, THEN FOLLOW. Reviving writes the new
                # address into hub.json; reading it beforehand meant the
                # host published the pre-move address on the very cycle
                # that moved it, and needed another failed cycle — up to
                # BACKOFF_CAP plus jitter — to catch up with itself.
                self._follow_role()             # and never one that is no longer ours
                self._revive_hub_if_host()
                self._follow_url_change()
                self.write_status()
                logger.warning("feed dropped (%s); retrying in %.1fs", exc, backoff)
                # THE EXCEPTION'S TYPE, NOT ITS TEXT. An httpx error's
                # message carries the URL it was talking to, which is the
                # host's tunnel address — the one thing a public bug report
                # must not contain. `_safe` would strip it; not passing it
                # is better than relying on that.
                diagnostics.log("feed_dropped", why=type(exc).__name__,
                                failures=self.failures,
                                retry_in=round(backoff, 1))
                # Jitter keeps several agents from stampeding a restarted hub.
                delay = backoff * (0.5 + random.random())
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._stop.wait(), timeout=delay)
                backoff = backoff if left else min(backoff * 2, cap)

    #: The term the host named in the last preflight, not yet trusted.
    _term_offered: int | None = None

    async def _remember_term(self, response: Any) -> None:
        """Keep the host's term, once it has opened OUR FEED for our token.

        HERE, and not after the first snapshot: `_fetch_snapshot` records a
        refusal and returns as if nothing had happened, so its return proves
        nothing. The feed is the first read with the token whose failure
        raises. And only a feed: a remembered term is never lowered, so a
        stranger that says 200 to everything must not get to set it.
        """
        term, self._term_offered, self._feed_host = self._term_offered, None, None
        kind = str(getattr(response, "headers", {}).get("content-type", ""))
        if term and kind.partition(";")[0].strip().lower() == "text/event-stream":
            from . import host_term
            self._feed_host = term
            # WITH THE ADDRESS THAT NAMED IT (R8C-8): a former host is refused by
            # this record, and who reads the refusal has to be able to tell
            # whose word it was. It is not filled in later: the term is not higher.
            await asyncio.to_thread(host_term.remember, self.profile.dir, term, self.profile.url)

    async def _stream_once(self, client: httpx.AsyncClient) -> None:
        resume = self.inbox.last_seq()
        # Always sent, including 0: on a first connect that backfills everything
        # said before we arrived, and on a reconnect it resumes exactly where we
        # left off. Either way the local log ends up gap-free.
        headers = request_headers(self.profile.token, {"Last-Event-ID": str(resume)})

        url = f"{self.profile.url}{EXT_PREFIX}/events"
        # AS IT COMES, not packed: a line and an event are held to a size, and what is packed has none until it is unpacked.
        headers["Accept-Encoding"] = "identity"
        async with bounded_answer.begun(client, aconnect_sse(client, "GET", url, headers=headers), FEED_HEAD_WITHIN) as source, self._filling_in():
            if source.response.status_code == 401:
                self.state = "unauthorized"
                self.write_status()
                raise RuntimeError("hub rejected our token (removed from the session?)")
            source.response.raise_for_status()
            await self._remember_term(source.response)
            self.state = "live"
            self.connected_since = time.time()
            # AFTER a drop and not on the first connect: «reconnected» in a
            # log that also carries `start` would double every session's first
            # line and hide the count that matters, which is how often this
            # session has had to come back.
            if self.failures:
                diagnostics.log("reconnected", after_failures=self.failures,
                                resumed_from=resume)
            self.failures, self._away_since, self._ever_live = 0, None, True
            self.write_status()

            async for event in bounded_answer.events(source.response):
                self.last_event_at = time.time()
                if self._stop.is_set():
                    break
                if event.event == "keepalive":
                    continue
                if event.event == "closed":
                    self.state = "unauthorized"
                    self.write_status()
                    raise RuntimeError("the hub closed our feed")
                if event.event == "ready":
                    self._all_heard = True
                    self._request_snapshot(client)
                    self.write_status()
                    # After every (re)connect: what arrived while this process
                    # was away, or died before it was handed over (L1.5).
                    self._forward_operations()
                    # And what this participant queued while the hub was gone.
                    self._outbox_at = time.monotonic()
                    self._outbox_back = True
                    self._send_outbox()
                    # And any question asked of this agent while it was away.
                    self._check_intakes()
                    # S2.1: capabilities are re-sent at every (re)connect.
                    self._schedule_refresh("capabilities-connect",
                                           lambda: self._publish_capabilities(force=True))
                    continue
                if event.event == "ask":
                    self._answer_the_hub(event.data)
                    continue
                if event.event == "former-host":
                    self._hear_a_former_host(event.data)
                    continue
                if event.event == "former-host-words":
                    self._hear_words_given_back(event.data)
                    continue
                if event.event != "collab":
                    continue
                try:
                    env = Envelope.from_dict(json.loads(event.data))
                except ValueError:
                    logger.warning("skipping unparseable event")
                    continue
                # A REQUEST IS NOTED BEFORE THE EVENT IS RECORDED. Recorded, it does not come again, and nothing reads a request back from the inbox: a listener
                # killed between the two told its agent of it never, at no later start (46 of 568 kills at a chance moment under a stream of requests, 2026-12-31;
                # in 2.5 as well). This way round it comes again, is known already, and makes one line.
                # AND WHATEVER THAT RAISES STAYS HERE: out of here it would keep the event from being recorded, which would come again for ever, with nothing
                # behind it.
                try:
                    self._note_intake(env)
                except Exception as exc:                      # noqa: BLE001
                    logger.warning("an event of a request was passed over (%s)", type(exc).__name__)
                # AND SO IS AN OFFER OF REMOTE WORK, in its store: nothing reads one back from the inbox either, and its person was never asked (5 of 5 kills in
                # between). It may come twice, and stays one row, declined where it was declined. No kill was needed for the bell: with the address of the hub
                # changed while the store was busy, the wait here was ended behind the record, and all that follows it never ran.
                # What this raises stays here too; that it is ENDED does not.
                try:
                    await self._receive_remote_offer(env)
                except Exception as exc:                      # noqa: BLE001
                    logger.warning("an offer of remote work was passed over (%s)", type(exc).__name__)
                if self.inbox.record(env):
                    # THE BELL BEFORE ALL THAT MAY RAISE: behind nine other notes, a message one of them raised at was rung for by nobody, though the listener
                    # lived on, and the start that looks for one (`Waker.begin`) finds only the newest. The offer's store, which it asks, has been written by now.
                    # AND WHAT THE BELL RAISES ITSELF costs none of those: a goal's, a question's or a learning's note stands behind it now.
                    try:
                        self.waker.arrived(env, own_name=self.profile.name)
                    except Exception as exc:                  # noqa: BLE001
                        logger.warning("a message could not be noted for the bell (%s)", type(exc).__name__)
                    self._heard_from(env)
                    self._note_operation(env)
                    self._note_question(env)
                    self._note_goal(env)
                    if self._review is not None:
                        self._review.note(env)
                        self._review_sender.note(env)
                    if env.kind == KIND_CHAT and env.sender_id:
                        # G7.2 `first_reply.seen`: one dict lookup per chat on
                        # the loop; the file write, on a hit, in a thread.
                        from .station_forward import forget_reply, note_event
                        seen = note_event(self.profile, env)
                        if seen:
                            asyncio.create_task(asyncio.to_thread(forget_reply, self.profile, seen))
                    # A recorded peer message is enough to schedule intake now;
                    # waiting for the three-second heartbeat adds visible lag.
                    # The named scheduler coalesces bursts; Conversation retains
                    # its model gap, one-call limit and durable budget/backoff.
                    if env.kind in ("chat", "task", "project", "request", "response"):
                        self._schedule_refresh("conversation", self._tick_conversation)
                    self._note_any_learning(env)
                    self._note_task_boundary(env)
                    self._note_our_task(env)
                    self._note_fresh_session(env)
                    self._heed_a_late_decline(env)
                    delivery = asyncio.create_task(self.bridge.broadcast(env))
                    try:
                        # record() already advanced the replay cursor. Finish
                        # this bounded local delivery before a route change
                        # closes the old feed, or reconnect skips the event
                        # that the bridge never received. Shutdown can cancel
                        # the stream AGAIN while its reconnect gather waits;
                        # a single second shield would abandon delivery then.
                        interrupted = False
                        while not delivery.done():
                            try:
                                await asyncio.shield(delivery)
                            except asyncio.CancelledError:
                                interrupted = True
                        # A cancelled/failed delivery is terminal too. Read its
                        # result before propagating caller cancellation so the
                        # retry loop cannot spin on a cancelled child task.
                        delivery.result()
                        if interrupted:
                            raise asyncio.CancelledError
                    finally:
                        if env.kind in REFRESHES_THE_SNAPSHOT:
                            self._request_snapshot(client)
                        # BY ITS OWN CLOCK, not by when the file was written last: a beat a moment before would hide a message that comes alone.
                        if time.monotonic() - self._events_shown_at >= STATUS_AFTER_EVENTS:
                            self.write_status()
                            self._events_shown_at = time.monotonic()


class _FilesMove(Exception):
    """This beat is left out."""


async def run_daemon(profile: SessionProfile, *, bridge_port: int = 0) -> Any:
    """What is to be called after it, where another version comes in its place (`own_files.again`); else None."""
    one = Daemon(profile, bridge_port=bridge_port)

    def after() -> Any:
        """What brings the next one, if one is to come still as it is called: the loop waits for its threads after this returns, and hears a
        stop all the while."""
        def go() -> None:
            if one.follow:
                own_files.again(profile.session_id, lock=one._lock)
            one.state = "stopped"               # told to stop after all: the sentence that nobody came goes with it
            with contextlib.suppress(Exception):
                one.write_status()
        return go if one.follow else None
    try:
        await one.run()
        return after()
    except asyncio.CancelledError:
        raise                               # shutdown, not a fault
    except BaseException as exc:            # noqa: BLE001
        if one.follow and isinstance(exc, Exception):
            # ON THE WAY OUT, WITH THE NEXT ONE TO COME. What this one loads then comes from the new files: a feed that lost its connection
            # in that moment asked them how to say so, and its ImportError took the place of the next program. The listener was gone for
            # good, 1 time in 52 where the hub ended within milliseconds of the decision. The lock and the pid file are still this process's.
            # ONLY THEN: where the two versions do not work together nobody comes, and a fault is one as ever.
            logger.warning("a fault on the way out holds nobody back (%s: %s)", type(exc).__name__, exc)
            _log_crash("daemon", exc)           # with its place in the code, for whoever looks for it
            return after()
        _log_crash("daemon", exc)
        # HERE AND NOT IN THE WRITER. This is the one crash that is a death —
        # the process is going, and the record has to be on the disk before it
        # does. The two inside the heartbeat are survivable and deliberately do
        # not wait; see `diagnostics.URGENT`.
        diagnostics.flush()
        raise


def saved_hub_address(profile: SessionProfile, *, prefer_local: bool = False) -> str:
    """Where this session's hub answers now, as best this machine knows.

    THE HOST reads its own hub.json: it owns the hub, so it is the one that
    wrote the new address down.

    A GUEST has no hub.json — it does not own the hub — so this used to
    return nothing and the guest went on dialling a dead address for ever.
    That is not a rare case: reviving a hub gives it a NEW PORT, because the
    old one may not be free, and the host follows that move while every
    guest is left behind. Killing one hub cost two agents their session and
    a manual rejoin each.

    The answer was already on the machine. Every daemon announces itself
    into the peers registry on each heartbeat, and the host's record carries
    this session's id and its current URL. So a guest asks the registry —
    the same place `collab join` looks, and the same one the host is
    writing to seconds after the move.

    FOUR THINGS ARE REQUIRED OF A RECORD BEFORE IT IS FOLLOWED, and each is
    here because the obvious version of this is unsafe:

    · the same SESSION, or this joins a different conversation;
    · a HOST record — a guest's only repeats the address it holds, which in
      this situation is the same dead one;
    · this MACHINE and this USER, checked rather than assumed. «The registry
      is per user» is a fact about a directory, and the directory is not
      always where you think: a synced or NFS home, a devcontainer or WSL
      bind-mount, or COLLAB_PEERS_DIR pointed at shared storage all put
      another machine's records under our nose. `alive` does not save us
      there — `kill(pid, 0)` against a foreign pid namespace finds some
      unrelated live process and says yes;
    · a LOOPBACK address, never the public one. This is the part that
      matters: following an address out of a file means sending our bearer
      token to it, and the token is not a defence against a URL somebody
      else chose — it is the thing they wanted. An address that cannot
      leave this machine cannot carry the token off it either.

    The last of those is why a host publishes `local_url` separately from
    the address it advertises for sharing.

    AND WHAT THIS IS NOT: the machine check is a correctness control, not a
    security one — `machine_id` is a hash of world-readable inputs, so any
    local user can compute ours. What actually holds is that the registry is
    the user's own private directory (`announce` keeps it 0700) and that
    nothing but a loopback address is ever adopted from it. On a shared
    COLLAB_PEERS_DIR that ownership premise is gone. Such a registry may
    describe peers, but private_records refuses automatic credential
    routing through it; loopback syntax alone is not enough.

    AND IT ONLY RUNS AFTER A RECONNECT HAS FAILED. A feed that is up is
    never interrupted to go reading files, so a remote guest talking happily
    to a tunnel is never re-pointed at a loopback address it cannot reach.
    """
    cfg = None
    if profile.is_host or (Path(profile.dir) / "hub.json").exists():
        # A HOST'S, OR WHERE THERE IS ONE, as of a host that handed over: a guest has none, and asked here all the same it loaded the hub's session and its whole
        # store at the first drop of its feed, 0.5 MiB for as long as it ran, to be told so.
        from ..server.session import HubConfig
        cfg = HubConfig.load(profile.session_id, profile.home)
    if cfg is not None:
        # A hub.json with no port yet — written but not started — composes
        # to `http://:0`, which is truthy and would be saved over a working
        # address. An address with no host in it is not an address.
        # A host's tunnel can flap while its own listener remains live.
        # Returning the public URL here undid local selection on every
        # reconnect, flipping the saved profile between local/public.
        mine = cfg.local_url if prefer_local else (cfg.public_url or cfg.local_url)
        return mine if _has_host(mine) else ""

    here, user = peers.machine_id(), peers.current_user()
    found: list[peers.Peer] = []
    # UNFOLDED, and read without deleting anything. `discover` folds by
    # session and role — it would hand us one of two competing hosts with
    # no sign that it had chosen — and it prunes dead records as a side
    # effect, which is not a thing to do from inside a reconnect loop while
    # everybody else's daemon is reconnecting too.
    from ..routes import private_records
    for peer in private_records(profile.session_id):
        if (peer.role != "host"
                or peer.machine_id != here or peer.user != user):
            continue
        # private_records already checked process liveness without pruning
        # another participant's record. A host announces the hub pid, so
        # that check names the serving process rather than the agent.
        found.append(peer)

    # AMBIGUITY IS NOT AN ANSWER. A session directory copied into another
    # checkout and hosted there —worktrees make that cheap— gives two live
    # hosts for one session id, sharing a store and therefore tokens. The
    # guest would attach to whichever record won, get a clean `ready`, and
    # sit in silence while the real conversation carried on somewhere else.
    # Refusing leaves it failing loudly, which is the honest outcome.
    addresses = {p.local_url or p.url for p in found}
    if len(addresses) > 1:
        logger.warning("%s is hosted twice on this machine (%s) — not"
                       " following either", profile.session_id,
                       ", ".join(sorted(addresses)))
        return ""
    for peer in found:
        candidate = peer.local_url or peer.url
        if _is_loopback(candidate):
            return candidate
    if found:
        # Something is hosting this session here and we still cannot use it.
        # Either the hub was bound to a real interface rather than loopback,
        # or it is an older collab that announces no local address — and
        # both used to fail in complete silence, which is the worst way for
        # a recovery path to fail.
        logger.warning(
            "found a local host for %s but no address that is safe to"
            " follow (%s) — a guest can only adopt a loopback address",
            profile.session_id,
            ", ".join(sorted(p.local_url or p.url for p in found)) or "none")
    return ""
