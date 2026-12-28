"""The station: one process per OS user, machine and session, that starts CLIs.

Plan 4.9 puts it in the process tree beside the hub and the participant
daemons::

    collab station (python -m collab.station_main)   one per OS user, machine and session
    ├ claude   pane %5   stamp(pid, start, boot)    started by station
    └ codex    pane %6   stamp                      started by station

It is the ONLY code path that starts an agent CLI for a team slot. A
participant daemon, the dashboard or `collab bring` asks; the station checks,
reserves the operation in its dispatch journal before any effect, and acts.

WHAT IT IS NOT: anybody's agent. It holds no participant token, has no
worker, and starts nothing until asked. Idle, it is a thread blocked in
`accept` and a main thread blocked on an `Event` — no polling — which is how it
keeps to the plan's budget (4.13: under 0.2% of a core and 40 MB idle).

ONE PER USER, MACHINE AND SESSION, by a `DaemonLock` on `station.lock` in its
private directory (`station_ipc.station_dir`), the same exclusion the
participant daemons and the hub use, on a file that is no participant's.
A second station for the same session finds the lock taken and exits 0.

Its record, `station.json` (0600), says who holds the lock: the pid as a
`Stamp`, the socket path, the session and the build. A record whose stamp is
dead is a station that crashed; its socket file is removed by the next one.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import signal
import threading
import time
from pathlib import Path
from typing import Any

from .. import own_python
from . import station_ipc
from .exclusive import DaemonLock, stamp_for
from .station_ipc import StationRefused
from ..private_dirs import private_folder, private_open, private_text

logger = logging.getLogger(__name__)

LOCK_NAME = "station.lock"


class Station:
    def __init__(self, session_id: str) -> None:
        self.session_id = station_ipc.check_session_id(session_id)
        self.dir = station_ipc.station_dir(session_id)
        self.lock = DaemonLock(self.dir, name=LOCK_NAME)
        self.server: station_ipc.StationServer | None = None
        self.stamp = stamp_for()
        self.started_at = time.time()
        self.terminal: dict[str, Any] | None = None
        self._stopping = threading.Event()
        self._state_lock = threading.Lock()
        self._saving = threading.Lock()                     # one writer of `terminal.json` at a time
        #: Held only while a request is CHECKED and RESERVED — milliseconds —
        #: so a reply always fits the 5 s exchange. The slow part (join, open,
        #: arm) runs on a worker per slot, serialised per slot by `_slot_lock`:
        #: the backend's `open` checks then creates, and two at once for one
        #: slot would both create.
        self._acting = threading.Lock()
        #: Who last asked for a launch: the roster in THEIR home is the newest here (`_called`).
        self.asker = ""
        #: The limits in force at that launch: what bounds the agent's own sub-agents (`own_agents.bounds`).
        self.limits: dict[str, int] = {}
        self._slot_locks: dict[str, threading.Lock] = {}
        #: slot → op_id of the launch a worker of THIS process is carrying out.
        #: In memory on purpose: after a crash nothing is in flight, and the
        #: journal's recover() has already made those launches `uncertain`.
        self._inflight: dict[str, str] = {}
        #: op_id → the answer for a request whose ending the journal would not
        #: take (a full or read-only disk). Without it, the entry would stay
        #: `reserved` under this live station's stamp and every retry would
        #: answer «reserved» for as long as the station lives.
        self._abandoned: dict[str, dict[str, Any]] = {}
        #: One reconciliation at a time: see `reconcile`.
        self._reconciling = threading.Lock()
        self.journal: Any = None
        self.slots = SlotBook(self.dir / "slots.json")
        #: Slots whose listener a restart left running because their agent
        #: could not be seen either way, or whose stop did not take.
        self.listener_left: list[str] = []
        #: Ended by whoever left the session: the listeners of agents that are gone go with it, all but those of
        #: these slots. None: none goes, because nobody leaves, or because it cannot be told which are gone.
        self._spared: set[str] | None = None
        #: The outcome of the last `arrange`, for the dashboard.
        self.layout: dict[str, Any] = {}
        self._layout_seen: Any = None

    # -- lifecycle --------------------------------------------------------------

    def start(self) -> bool:
        """Take the lock, bind the socket, write the record. False: another has it."""
        if not self.lock.acquire():
            return False
        from .. import diagnostics
        # The station's own record (and its v2 trace, when asked for), in its
        # private directory, as proc `station`.
        diagnostics.begin(self.dir, "station")
        from .dispatch_journal import DispatchJournal
        # ONE journal per machine and session, opened by the lock holder: the
        # one-winner guarantee holds per journal FILE, so two daemons
        # forwarding the same operation claim it once, here. Opening it turns
        # a dead station's half-finished launches into `uncertain`.
        self.journal = DispatchJournal(self.dir / "journal")
        # The terminal the last foreground CLI handed over, from before a
        # restart: a station restarted by a daemon or a terminal-less caller
        # is not blind to the windows it opened.
        self.terminal = self._load_terminal()
        self.server = station_ipc.StationServer(self.session_id, self.handle)
        self.server.bind()
        self._write_record()
        self.server.serve_in_background()
        # What a crash left half done: settle launches against the terminal's
        # marks, then stop any listener the station started for a slot that
        # has no running agent. Off the request path; never raises.
        threading.Thread(target=self.recover_after_restart, daemon=True,
                         name="collab-station-recover").start()
        return True

    def recover_after_restart(self) -> None:
        """At START, stop a listener ONLY where reconciliation established that
        there is no agent: no pane for the slot at all, or its pane seen dead.
        A launch it could not see (no drivable terminal) or whose pane runs
        but was never stamped may have an agent at work; its listener is left
        and named in `status()["listener_left"]`."""
        with contextlib.suppress(Exception):
            self.window_gone()                              # a terminal kept by a build that did not note where it was
        settled = self.reconcile()
        with contextlib.suppress(Exception):
            self.listener_left = sorted(set(self.listener_left) | set(
                listeners_left(self, settled={row.get("slot") for row in settled})))

    # -- the terminal ------------------------------------------------------------

    TERMINAL_FILE = "terminal.json"

    def _load_terminal(self) -> dict[str, Any] | None:
        from .terminal_context import TerminalContext
        try:
            path = self.dir / self.TERMINAL_FILE
            data = json.loads(path.read_text(encoding="utf-8"))
            TerminalContext.from_dict(data)
            # Written by a build that did not say when it was handed over: that build wrote it then, and never again.
            data.setdefault("at", path.stat().st_mtime)
        except (OSError, ValueError, TypeError, RecursionError):
            return None
        return data

    def _save_terminal(self) -> None:
        """What is held NOW, one writer at a time. Written as it was when somebody began to look, the terminal that had
        ended came back over the one just handed over, and only a restart would have shown it."""
        from ..atomic import discard, scratch
        path = self.dir / self.TERMINAL_FILE
        with self._saving:
            with self._state_lock:
                terminal = self.terminal
            if terminal is None:
                return
            tmp = scratch(path)
            try:
                private_text(tmp, json.dumps(terminal))
                tmp.replace(path)
            finally:
                discard(tmp)

    def set_terminal(self, terminal: dict[str, Any] | None, *, offers: bool = False) -> tuple[dict[str, Any] | None, str]:
        """Record a handed-over terminal, unless that would blind the station.

        OFF OFFER UNTIL ITS OWNER TYPES `collab remote-launch` AGAIN (`offers`). Every command that starts an agent hands
        its terminal over, and an agent's own `collab bring`, typed in a tmux of its own, put the machine back on offer:
        the next launch from another machine opened in there. Such a terminal is taken, or its own launch would have no
        window, and is `held` from the others.

        A verdict with no automation (or none at all) never replaces a
        drivable terminal: the windows the station opened are still there. A
        DIFFERENT drivable terminal replaces the current one only when no
        slot the station started is alive in the current one — otherwise
        reap and arrange would act through a server that holds none of them,
        and the first server's agents could only end orphaned. Returns the
        terminal now in use and why.
        """
        automated = bool(terminal and terminal.get("automation"))
        with self._state_lock:
            current = dict(self.terminal) if self.terminal else None
        if current and current.get("automation") and not automated:
            return current, "kept: a verdict without automation never replaces a drivable terminal"
        if (current and current.get("automation") and automated and not current.get("gone")
                and terminal.get("socket") != current.get("socket")):
            living = [slot for slot, e in self.slots.all().items()
                      if e.get("started_by") == "station" and self.slots.alive(e)
                      and (e.get("window") or {}).get("socket") == current.get("socket")]
            if living:
                return current, f"kept: {', '.join(sorted(living))} still run in the current terminal"
        if terminal is not None:
            terminal = {**{k: v for k, v in terminal.items() if k not in ("gone", "held")}, "at": time.time()}
        with self._state_lock:
            was = self.terminal or {}
            if terminal is not None and not offers and (was.get("gone") or was.get("held")):
                terminal["held"] = True
            self.terminal = terminal
        if terminal is not None:
            with contextlib.suppress(OSError):
                self._save_terminal()
        return terminal, "recorded"

    def run(self) -> int:
        """Serve until asked to stop. The main thread only waits."""
        if not self.start():
            return 0
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            with contextlib.suppress(ValueError, OSError):
                signal.signal(sig, lambda *_: self._stopping.set())
        try:
            # Not a poll of anything external: one settings read every
            # LAYOUT_EVERY seconds, so a changed `terminal_layout` (a hot
            # setting) reaches windows already open. Measured idle cost stays
            # at 0 CPU ticks over 10 s.
            while not self._stopping.wait(LAYOUT_EVERY):
                self.arrange_if_changed()
            self._stop_what_is_gone()                       # after the answer: each may take seconds
        finally:
            self.shutdown()
        return 0

    def shutdown(self) -> None:
        if self.server is not None:
            self.server.close()
            self.server = None
        with contextlib.suppress(OSError):
            record = station_ipc.read_record(self.session_id)
            if record.get("pid") == os.getpid():
                station_ipc.record_path(self.session_id).unlink()

    def _write_record(self) -> None:
        from .. import __version__
        from ..atomic import discard, scratch
        path = station_ipc.record_path(self.session_id)
        tmp = scratch(path)
        try:
            private_text(tmp, json.dumps({
                "session": self.session_id, "pid": os.getpid(), "stamp": self.stamp.encode(),
                "socket": str(self.server.path if self.server else ""),
                "started_at": self.started_at, "build": __version__,
                "lock_enforced": self.lock.enforced}) + "\n")
            tmp.replace(path)
        finally:
            discard(tmp)

    # -- requests ---------------------------------------------------------------

    def handle(self, request: dict[str, Any]) -> Any:
        op = request.get("op")
        if op == "ping":
            return {"state": "live", "pid": os.getpid(), "session": self.session_id}
        if op == "status":
            if request.get("op_id"):
                return op_status(self, str(request["op_id"]))
            return self.status()
        if op == "set_terminal":
            terminal = request.get("terminal")
            if terminal is not None and not isinstance(terminal, dict):
                raise StationRefused("terminal must be an object or null", "invalid")
            if terminal is not None:
                from .terminal_context import TerminalContext
                try:
                    TerminalContext.from_dict(terminal)
                except ValueError as exc:
                    raise StationRefused(str(exc), "invalid") from exc
            from .tmux_backend import place_of
            offers, placed = request.get("offers") is True, terminal is not None and place_of(terminal.get("place")) is not None
            # ONE LOOK OF THE TWO, never both: with the reconciliation after it that is four seconds of a tmux that hangs,
            # and whoever hands a terminal over waits five.
            if placed and not offers:
                self.window_gone()                          # is the last one still there? Ended unseen, this one took its offer
            terminal, why = self.set_terminal(terminal, offers=offers)
            if terminal is not None and not placed:
                self.window_gone(proved=True)               # while its pane is there: where is it?
                terminal = self.terminal
            reconciled = self.reconcile()
            return {"terminal": terminal, "reconciled": reconciled, "terminal_note": why}
        if op == "window":
            why = self.window_gone()
            return {"gone": bool(why) or self.held(), "why": why}
        if op == "stop":
            # A worker opens its window outside _acting. Reaping its reservation now
            # loses the slot and lets the window appear after a successful stop.
            # Enrolment can outlast the IPC deadline, so let the caller retry.
            with self._acting:
                with self._state_lock:
                    if self._inflight:
                        raise StationRefused("a launch is still in progress, try stopping again when it finishes", "busy")
                reaped, orphaned = reap_owned(self)
                self._stopping.set()  # before another execute can reserve a slot
            return {"state": "stopping", "reaped": reaped, "orphaned": orphaned}
        if op == "end_unused":
            return self.end_unused(listeners=request.get("listeners") is True)
        if op == "execute":
            # REQUIRED (review P1): a request without the field is refused as
            # unreadable by the policy check; legacy is `{"legacy": true}`.
            policy = request.get("session_policy")
            seq = request.get("hub_seq")
            return execute(self, request.get("operation"), str(request.get("issuer_id") or ""),
                           session_policy=policy if isinstance(policy, dict) else None,
                           hub_seq=seq if isinstance(seq, int) and not isinstance(seq, bool) else None,
                           remote="remote" in request,
                           route=request.get("route") if isinstance(request.get("route"), dict) else None)
        if op == "may_start":
            policy = request.get("session_policy")
            return may_start(self, str(request.get("participant") or ""), str(request.get("goal") or ""), policy if isinstance(policy, dict) else None)
        if op == "end_started":
            return end_started(self, str(request.get("participant") or ""), str(request.get("stamp") or ""), str(request.get("why") or ""),
                               joined=str(request.get("joined") or ""))
        if op == "adopt":
            return self.adopt(request)
        raise StationRefused(f"unknown request {str(op)[:40]!r}", "unknown_op")

    def status(self) -> dict[str, Any]:
        """Everything the station can say — and, when its journal cannot be
        read (a full or read-only disk), everything ELSE, with the journal's
        error named: that is exactly when a person needs to look."""
        with self._state_lock:
            terminal = dict(self.terminal) if self.terminal else {}
        out = {"state": "stopping" if self._stopping.is_set() else "live",
               "pid": os.getpid(), "session": self.session_id, "terminal": terminal,
               "slots": self.describe_slots(),
               "layout": dict(self.layout),
               "listener_left": list(self.listener_left),
               "uncertain": [],
               "refused_connections": dict(self.server.refused) if self.server else {}}
        try:
            out["uncertain"] = [e.op_id for e in self.journal.uncertain()] if self.journal else []
        except Exception as exc:                              # noqa: BLE001
            out["journal_error"] = type(exc).__name__
        return out

    # -- the terminal, as the foreground CLI decided it -------------------------

    def backend(self):
        """The backend for the terminal the last CLI handed over, or the in-place one."""
        from .terminal_backend import InPlaceBackend, backend_for
        from .terminal_context import TerminalContext
        with self._state_lock:
            terminal = dict(self.terminal) if self.terminal else None
        if not terminal:
            return InPlaceBackend("no terminal was handed to the station")
        made = backend_for(TerminalContext.from_dict(terminal), session=self.session_id)
        if hasattr(made, "remember"):
            made.remember(terminal.get("place"), terminal.get("at"))
            made.handed = self._which(terminal)
        return made

    @staticmethod
    def _which(terminal: dict[str, Any]) -> tuple[Any, ...]:
        """One hand-over, told from every other: the same pane of the same socket can be another's after a restart."""
        return terminal.get("socket"), terminal.get("pane"), terminal.get("at")

    def held(self) -> bool:
        """Is what the station has now a terminal that only its own machine's launches may use (`set_terminal`)?"""
        with self._state_lock:
            return bool(self.terminal and self.terminal.get("held"))

    def window_gone(self, backend: Any = None, *, proved: bool = False) -> str:
        """Why no window can be opened where the last CLI was, "" if one can or nobody knows. Looks, and keeps what it
        finds beside the terminal: where its session is, for when its pane has gone, and that the session has gone too,
        which takes the machine off offer (`remote_launch.no_window`). Both end with the next terminal handed over.

        OF THE TERMINAL THAT `backend` WAS MADE FROM, and of no other: a launch looks through the one it began with, and
        its owner may hand over the next while the agent is enrolled. The new one was marked as gone for the old one.
        `proved`: the caller has just proved the pane. TAKES UP TO TWO SECONDS where tmux does not answer: not in `_acting`."""
        from .terminal_backend import BackendError, NoWindow, Unplaced
        with self._state_lock:
            terminal = self.terminal
        try:
            backend = self.backend() if backend is None else backend
            if terminal is None or not hasattr(backend, "where"):
                return ""
            if proved:
                backend.proved_at = float("inf")
            found, why = {"place": backend.where()}, ""
        except NoWindow as exc:
            found, why = {"gone": True}, str(exc)
        except Unplaced as exc:
            return str(exc)                                 # nowhere to open one, and no word that its session ended
        except BackendError:
            return ""                                       # it did not answer; nothing is known
        if getattr(backend, "handed", None) not in (None, self._which(terminal)):
            return why
        with self._state_lock:
            kept = {k: v for k, v in terminal.items() if k != "gone"} | found
            if self.terminal is not terminal or kept == terminal:
                return why                                  # another was handed over meanwhile, or nothing is new
            self.terminal = kept
        with contextlib.suppress(OSError):
            self._save_terminal()
        return why

    # -- slots taken by agents that were already running ------------------------

    def adopt(self, request: dict[str, Any]) -> dict[str, Any]:
        """An agent that started collab itself takes its slot. Refused if taken."""
        from .exclusive import decode
        slot = str(request.get("slot") or "")
        participant = str(request.get("participant_id") or "")
        stamp = decode(str(request.get("stamp") or ""))
        from .terminal_backend import valid_name
        if not valid_name(slot) or not participant or not stamp:
            raise StationRefused("adopt needs a slot, a participant id and a process stamp", "invalid")
        if not stamp.alive():
            raise StationRefused("that process is not running", "stale_target")
        with self._acting:
            current = self.slots.get(slot)
            busy = self._inflight.get(slot)
            if busy or (current and current.get("participant_id") != participant
                        and self.slots.alive(current)):
                raise StationRefused(f"slot {slot} is taken by {(current or {}).get('name') or 'another agent'}",
                                     "capacity")
            self.slots.put(slot, {"participant_id": participant, "stamp": stamp.encode(),
                                  "started_by": "attached", "name": str(request.get("name") or "")[:64],
                                  "agent": str(request.get("agent") or "")[:32]})
        return {"slot": slot, "state": "attached", "participant_id": participant,
                "name": str(request.get("name") or "")[:64], "started_by": "attached"}

    # -- reconciliation and reaping --------------------------------------------

    def reconcile(self) -> list[dict[str, Any]]:
        """Settle `uncertain` launches against the terminal's own marks. Never relaunches."""
        # THE STOP FOLLOWS THE SETTLEMENT, whoever makes it. It used to be made
        # only by the start-up recovery, for the slots ITS reconcile settled —
        # and the first request after a restart (`set_terminal`) reconciles too,
        # on another thread. When that one got there first it settled the
        # launch `failed`, recovery found nothing uncertain, and nobody stopped
        # the listener: test_5d's orphan, seen only under load, where the
        # recovery thread starts late. Two at once was worse: one `resolve`
        # raised BadMove and that whole reconcile was dropped. So reconciling
        # is single-flight, and the listener of every slot it settles as «no
        # agent» is stopped there and then.
        lock = getattr(self, "_reconciling", None) or contextlib.nullcontext()
        with lock:
            try:
                settled = reconcile_uncertain(self)
            except Exception as exc:                          # noqa: BLE001
                logger.warning("reconciliation failed (%s)", type(exc).__name__)
                return []
            no_agent = {row["slot"] for row in settled if row.get("outcome") == "failed" and row.get("slot")}
            if no_agent:
                with contextlib.suppress(Exception):
                    with self._acting:
                        stopped, left = stop_orphan_listeners(self, slots=no_agent)
                    self.listener_left = sorted((set(self.listener_left) - set(stopped)) | set(left))
            return settled

    def _unseen(self) -> set[str] | None:
        """Slots with a launch that a crash cut short and of which nothing could be seen since. None WHERE THE
        JOURNAL CANNOT BE READ, which is not «none»: taken for it, a full disk stopped the listener of an agent
        that may be running, and nobody was told."""
        try:
            return {str(e.receipt["slot"]) for e in self.journal.uncertain() if (e.receipt or {}).get("slot")}
        except Exception as exc:                              # noqa: BLE001
            logger.warning("the launches that were cut short cannot be read (%s)", type(exc).__name__)
            return None

    def _stop_what_is_gone(self) -> None:
        if self._spared is not None:
            with contextlib.suppress(Exception):
                stop_orphan_listeners(self, slots=set(self.slots.all()) - self._spared)

    def end_unused(self, *, listeners: bool) -> dict[str, Any]:
        """End, unless an agent that this station started still runs. It closes none, unlike `stop`.

        In the lock in which a launch is reserved, so that none begins between the count and the end: one that
        comes after finds the station ending, and is not taken (`execute`)."""
        self.reconcile()                    # an agent from before a restart may run and not be in its slot yet
        with self._acting:
            with self._state_lock:
                inflight = set(self._inflight)
            agents = [{"slot": slot, "name": entry.get("name", "")} for slot, entry in sorted(self.slots.all().items())
                      if slot in inflight or (entry.get("started_by") == "station" and self.slots.alive(entry))]
            if agents:
                return {"state": "live", "agents": agents}
            unseen = self._unseen()
            self._spared = unseen if listeners else None
            self._stopping.set()
        return {"state": "stopping", "agents": [], "unseen": sorted(unseen or ()), "unread": unseen is None}

    def slot_lock(self, slot: str) -> threading.Lock:
        with self._state_lock:
            return self._slot_locks.setdefault(slot, threading.Lock())

    def describe_slots(self) -> list[dict[str, Any]]:
        """Each slot as the launcher and the dashboard read it.

        `{slot, agent, participant_id, name, state, op_id, identity,
        started_by, class?, detail?}`. `state` is the launch's while one is in
        flight (`reserved`, `started`); afterwards `joined` while its process
        stamp is alive, `attached` for an agent that took its slot itself,
        `orphaned` for a window stop could not close, `uncertain` for a launch
        a crash interrupted, or the recorded failure.
        """
        out = []
        with self._state_lock:
            inflight = dict(self._inflight)
        for slot, entry in sorted(self.slots.all().items()):
            alive = self.slots.alive(entry)
            recorded = entry.get("state", "")
            if entry.get("started_by") == "attached":
                state = "attached" if alive else "exited"
            elif inflight.get(slot) and inflight[slot] == entry.get("op_id"):
                state = recorded or "reserved"
            elif recorded == "orphaned":
                state = "orphaned"
            elif alive:
                state = "joined"
            elif recorded in ("reserved", "started"):
                state = "uncertain"         # a launch nobody is carrying out any more
            elif recorded in ("failed", "needs_local_action", "unavailable", "uncertain"):
                state = recorded
            else:
                state = "exited"
            row = {"slot": slot, "agent": entry.get("agent", ""),
                   "participant_id": entry.get("participant_id", ""), "name": entry.get("name", ""),
                   "state": state, "op_id": entry.get("op_id", ""),
                   "identity": entry.get("window") or {}, "started_by": entry.get("started_by", "station")}
            for key in ("class", "detail"):
                if entry.get(key) and state not in ("joined", "attached"):
                    row[key] = entry[key]
            # Kept for the launcher that read it before `identity` existed.
            row["window"] = (row["identity"] or {}).get("window", "")
            out.append(row)
        return out

    def arrange_if_changed(self, *, force: bool = False) -> None:
        """Apply the `terminal_layout` setting to the windows this station opened."""
        try:
            from ..runtime_settings import get
            backend = self.backend()
            if not getattr(backend, "automation", False):
                return
            layout = (get("terminal_layout") or {}).get(backend.name, "")
            if not layout:
                return
            key = (layout, tuple(sorted(e.get("stamp", "") for e in self.slots.all().values()
                                        if e.get("started_by") == "station" and self.slots.alive(e))))
            if not force and key == self._layout_seen:
                return
            self._layout_seen = key
            outcome = backend.arrange(layout)
            self.layout = {"layout": layout, "done": bool(outcome.done), "reason": outcome.reason,
                           "at": round(time.time(), 3)}
        except Exception as exc:                              # noqa: BLE001
            self.layout = {"layout": "", "done": False, "reason": type(exc).__name__,
                           "at": round(time.time(), 3)}


class SlotBook:
    """The station's record of each slot: who holds it and how to prove it.

    A small JSON file (0600) beside the journal, rewritten whole under the
    station's own lock. It is a record, not authority: every act re-verifies
    the stamp it names, so a stale entry is a refused act, never a wrong one.
    """

    MAX_SLOTS = 32

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}

    def _save(self, data: dict[str, dict[str, Any]]) -> None:
        from ..atomic import discard, scratch
        tmp = scratch(self.path)
        try:
            private_text(tmp, json.dumps(data, sort_keys=True) + "\n")
            tmp.replace(self.path)
        finally:
            discard(tmp)

    def get(self, slot: str) -> dict[str, Any] | None:
        with self._lock:
            return self._load().get(slot)

    def put(self, slot: str, entry: dict[str, Any]) -> None:
        with self._lock:
            data = self._load()
            if slot not in data and len(data) >= self.MAX_SLOTS:
                raise StationRefused("the station holds too many slots", "capacity")
            data[slot] = {**entry, "slot": slot, "updated_at": round(time.time(), 3)}
            self._save(data)

    def call(self, slot: str, names: list[str], members: dict[str, str]) -> str:
        """The name this slot's agent joins by, chosen once and kept with the slot; "" for the slot's own.

        AT ITS FIRST FILLING, UNDER THIS LOCK: two launches at one moment never take one name, and an invite is
        asked for by the very name that then joins. A slot that is started again keeps its name. The first on the
        list that no member has (`members`, id → name, as last read) and no other slot was given – unless that
        slot's participant is gone from the session: then its name is free again."""
        from ..names import key

        def same(name: Any) -> str:
            return key(str(name or "")).casefold()
        with self._lock:
            data = self._load()
            entry = data.get(slot) or {}
            if "called" in entry:
                return str(entry["called"] or "")
            used = {same(name) for name in members.values()} | {
                same(other["called"]) for one, other in data.items() if one != slot and other.get("called")
                and not (members and other.get("participant_id") and other["participant_id"] not in members)}
            chosen = next((name for name in names if same(name) not in used), "")
            if slot not in data and len(data) >= self.MAX_SLOTS:
                raise StationRefused("the station holds too many slots", "capacity")
            data[slot] = {**entry, "slot": slot, "called": chosen, "updated_at": round(time.time(), 3)}
            self._save(data)
            return chosen

    def remove(self, slot: str) -> None:
        with self._lock:
            data = self._load()
            if data.pop(slot, None) is not None:
                self._save(data)

    def all(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return self._load()

    def find_participant(self, participant_id: str) -> dict[str, Any] | None:
        return next((e for e in self.all().values() if e.get("participant_id") == participant_id), None)

    @staticmethod
    def alive(entry: dict[str, Any]) -> bool:
        from .exclusive import decode
        stamp = decode(str(entry.get("stamp") or ""))
        return bool(stamp) and stamp.alive()


# --- launching and waking: the one place an agent CLI is started ----------------------
#
# THE ONLY CODE PATH THAT STARTS AN AGENT CLI FOR A SLOT. `test_only_the_station_
# starts_a_cli.py` holds that structurally (nothing else in the package both
# resolves a launch profile and starts a process) and behaviourally.
#
# The order is the plan's 4.2 «Local execution», and each step is a test:
#   1. validate the operation again (`orchestration_schema.validate`), whatever
#      the forwarding daemon already checked;
#   2. RESERVE it in the journal before any effect — the same op_id again
#      returns what was recorded and starts nothing;
#   3. recheck locally what a peer cannot decide: the slot must be configured
#      ON THIS MACHINE, its mode must allow it, the command comes only from
#      this machine's `launch_profiles`;
#   4. mark `submitted` with the slot in the receipt, so a crash from here on
#      is `uncertain` with enough on file to reconcile — never a blind replay;
#   5. enrol a participant of its own through the session's LOCAL route (its
#      token only in its own 0600 profile), bind its worker to its CLI, open
#      the window, stamp it, arm the existing wake recipe at exactly that pane;
#   6. mark `acknowledged` at once with the receipt.

#: How long the enrolling `collab join` may take: a local route answers in
#: well under a second; the rest is Python's start-up.
JOIN_SECONDS = 60.0

#: How long to wait for the new pane to be running the agent rather than the
#: trampoline, before the wake recipe records what it runs.
SETTLE_SECONDS = 3.0

#: How long a program must have stood in its window, under one name, before its launch is called `joined`. A CLI that refuses
#: its settings is gone within its first moments, and one look right after the window opened found it alive: programs that
#: ended after 0.1, 0.3 and 1 s were «joined» in 45 launches of 45 (tmux 3.4, 2026-12-28), said two seconds after they had
#: gone. A good launch takes this much longer: a median of 1.2 s and not 0.2, the join left out. WHAT IT CANNOT TELL: an
#: agent that ends later is «joined» first and then its slot's `exited`, and so is one that died in a wrapper that lives.
LIVED_SECONDS = 1.0

#: What a child agent may inherit from the station's (already scrubbed)
#: environment. An allowlist: the pane runs under `env -i`, and anything not
#: named here does not reach it — in particular no token and no other slot's
#: identity. Secrets never go in env at all (they would sit on tmux's command
#: line for an instant); the new participant's token is in its 0600 profile.
CHILD_ENV = ("HOME", "PATH", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "SHELL",
             "TMPDIR", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
             "XDG_RUNTIME_DIR", "COLLAB_CONFIG", "COLLAB_STATE_DIR", "COLLAB_PEERS_DIR",
             "COLLAB_NO_WORKER", "PYTHONPATH")


class _Outcome(Exception):
    """A launch or wake that ended without the effect, with the state to report. `needs_invite`: what
    would have been started, if a member that is new to the session could enter from here."""

    def __init__(self, state: str, error_class: str = "", detail: str = "",
                 needs_invite: dict[str, str] | None = None, sentence: str = "") -> None:
        """`sentence`: which of `station_forward.SENTENCES` says it to another machine, which never sees `detail`."""
        super().__init__(detail)
        self.sentence = sentence
        self.state, self.error_class, self.detail, self.needs_invite = state, error_class, detail, needs_invite


def _reply(op_id: str, receipt: dict[str, Any]) -> dict[str, Any]:
    keep = ("state", "participant_id", "class", "detail", "slot", "name", "already_running", "needs_invite", "sentence")
    return {"op_id": op_id, **{k: receipt[k] for k in keep if receipt.get(k) not in (None, "")}}


#: The longest one launch may take on its worker, step by step: the enrolling
#: `collab join` (`JOIN_SECONDS`, which covers its own wait until the new
#: daemon is live — `onboard.DAEMON_READY_TIMEOUT`, 20 s), the window's tmux
#: commands (a few, `tmux_backend.COMMAND_SECONDS` each, at most two opens),
#: and the pane settling before the wake recipe records it (`SETTLE_SECONDS`
#: and the `LIVED_SECONDS` of what came last).
#: Each step is bounded on its own; this is their sum, rounded up, and what a
#: caller polling `status` should wait before calling a `reserved` launch stuck.
LAUNCH_DEADLINE = 90.0

#: How often the idle station rereads `terminal_layout`.
LAYOUT_EVERY = 5.0

#: How long stop waits for a closed window's process to exit before calling
#: the slot orphaned. A killed pane's process is gone in milliseconds; three
#: seconds allows for a CLI that handles SIGHUP slowly.
CLOSE_WAIT = 3.0


def _settle(station: Station, op_id: str, state: str, receipt: dict[str, Any], error_class: str) -> None:
    """Record a request's ending; if the journal will not take it, remember it here."""
    try:
        station.journal.mark(op_id, "uncertain" if state == "uncertain" else "failed",
                             receipt=receipt, error_class=error_class or state)
        station._abandoned.pop(op_id, None)
    except Exception:                                         # noqa: BLE001
        station._abandoned[op_id] = {**receipt, "state": state}


def launches_counted(station: Station, *, now: float | None = None) -> int:
    """Launches this station began in the last hour, or is beginning now.

    Two sources, one set of op_ids (review F2): journal entries whose receipt
    shows the effect began, and the launches in flight in this process, which
    may not have reached that receipt yet. Counted under `_acting`, with the
    reservation that follows it.
    """
    from .execution_policy import HOUR
    now = time.time() if now is None else now
    counted: set[str] = set()
    with contextlib.suppress(Exception):
        for entry in station.journal._in("reserved", "submitted", "acknowledged", "failed", "uncertain"):
            receipt = entry.receipt or {}
            if entry.created_at >= now - HOUR and ("backend" in receipt or "window" in receipt):
                counted.add(entry.op_id)
    with station._state_lock:
        counted.update(station._inflight.values())
    return len(counted)


def op_status(station: Station, op_id: str) -> dict[str, Any]:
    """The CURRENT state of one request, cheaply: its journal entry, and while it
    is in flight its slot's progress. Starts nothing."""
    if op_id in station._abandoned:
        return _reply(op_id, station._abandoned[op_id])
    try:
        entry = station.journal.get(op_id) if station.journal else None
    except Exception as exc:                                  # noqa: BLE001
        return {"op_id": op_id, "state": "unknown", "class": "other",
                "detail": f"the station's journal cannot be read ({type(exc).__name__})"}
    if entry is None:
        return {"op_id": op_id, "state": "unknown"}
    receipt = dict(entry.receipt or {})
    if receipt.get("same_as"):
        # A second request for a slot already being started reports the first.
        return {**op_status(station, receipt["same_as"]), "op_id": op_id}
    if entry.state == "acknowledged":
        return _reply(op_id, receipt or {"state": "joined"})
    if entry.state == "failed":
        return _reply(op_id, {**receipt, "state": receipt.get("state") or "failed",
                              "class": receipt.get("class") or entry.error_class})
    if entry.state == "uncertain":
        return _reply(op_id, {"state": "uncertain", "slot": receipt.get("slot", ""),
                              "detail": "held for resolution; it will not be retried"})
    slot = receipt.get("slot", "")
    current = station.slots.get(slot) if slot else None
    state = (current or {}).get("state") if (current or {}).get("op_id") == op_id else ""
    if state == "joined":
        # The slot reads joined a moment before the journal says the request
        # is done (the layout is applied in between); until it does, the
        # request is still `started`, so a poller never stops early.
        state = "started"
    return _reply(op_id, {"state": state or "reserved", "slot": slot,
                          "participant_id": (current or {}).get("participant_id", ""),
                          "name": (current or {}).get("name", "")})


def execute(station: Station, operation: Any, issuer_id: str, *,
            session_policy: dict[str, Any] | None = None, hub_seq: int | None = None,
            remote: bool = False, route: dict[str, Any] | None = None) -> dict[str, Any]:
    """Check, reserve, reply at once; carry the launch out on a worker.

    The reply is `reserved` (or the immediate answer when there is nothing to
    do, or the refusal when this machine does not allow it) well inside the
    5 s exchange: the slow part is on the slot's worker and its progress is
    read through `status`. The same op_id again returns the CURRENT state.
    """
    from .. import orchestration_schema as schema
    from .dispatch_journal import AlreadyClaimed, DigestMismatch, JournalFull
    try:
        op = schema.validate(operation, enabled_only=True)
    except schema.Invalid as exc:
        raise StationRefused(f"invalid operation: {exc}", "invalid") from exc
    if op["session"] != station.session_id:
        raise StationRefused("the operation is for another session", "wrong_session")
    if op["kind"] not in ("launch.request", "wake.request"):
        raise StationRefused(f"{op['kind']} is reported, not executed", "not_executable")
    from .station_forward import for_this_machine
    if not for_this_machine(op):
        # THE LAST WORD (S2.6), whoever handed it over: a launch for another
        # machine started here is an agent nobody asked for on a machine nobody
        # named. Refused before the journal, so nothing of it is kept.
        raise StationRefused("the request names another machine", "other_machine")
    digest = schema.digest(op)
    op_id = op["op_id"]
    progress: dict[str, Any] = {"slot": ""}
    from . import op_trace
    op_trace.received(op, hub_seq=hub_seq)
    if remote:
        # BEFORE THE LOCK, since it asks the hub: is the owner's yes on record?
        # The setting itself is read again inside.
        from .remote_launch import proof
        shown = proof(station.session_id)
    # AND THIS, which reads outboxes: is it this machine's own side that asks (`own_side`)? What the agent gives to
    # others is its side's from then on.
    side = {}
    if op["kind"] == "launch.request" and not remote:
        from . import own_side
        side = {"side": "own"} if own_side.asked(station.session_id, issuer_id, op) else {}
    # ONE CRITICAL SECTION from the policy check to the slot's reservation
    # (review F2). Run apart, four requests at once could each count 15 of 16
    # launches used, each pass, and make 19. Everything here is fast — no
    # child, no window — so holding the lock keeps every reply within the
    # exchange deadline.
    # TRACES WAIT UNTIL THE LOCK IS LET GO (review E1). A trace may refresh its
    # one-second setting cache — a layered config read — and inside `_acting`
    # that read held every concurrent request on a slow filesystem. So the
    # records decided inside are queued here and written after it.
    deferred: list[tuple[Any, tuple, dict]] = []

    def emit(fn, *args, **kwargs) -> None:
        deferred.append((fn, args, kwargs))

    try:
        with station._acting:
            if station._stopping.is_set():
                raise StationRefused("the station is ending; ask again", "stopping")
            station.asker = issuer_id
            try:
                entry = station.journal.get(op_id)
            except Exception as exc:                              # noqa: BLE001
                return {"op_id": op_id, "state": "failed", "class": "other",
                        "detail": f"the station's journal cannot be read ({type(exc).__name__})"}
            if entry is not None and entry.digest != digest:
                raise StationRefused("this op_id was used for a different operation", "digest_mismatch")
            if entry is not None or op_id in station._abandoned:
                receipt = (entry.receipt or {}) if entry else {}
                refused_before_any_effect = (entry is not None and entry.state == "failed"
                                             and not ({"backend", "window", "home"} & set(receipt)))
                if not refused_before_any_effect:
                    emit(op_trace.duplicate, op_id, of=op_id, kind=op["kind"])
                    return op_status(station, op_id)
                # A REFUSAL is not an outcome to replay. Nothing was started, so
                # the same request asked again («retry with --request») is checked
                # again: the listener may be up now, the slot enabled, the program
                # installed, the pause lifted.
            if remote:
                # THE OWNER'S SETTING, READ NOW (S2.6): turned off since the hub
                # routed this here, or since the daemon queued it, is off.
                from .remote_launch import admits
                if why := admits(station.session_id, op, shown):
                    emit(op_trace.refused, op, "needs_local_action", "denied")
                    return {"op_id": op_id, "state": "needs_local_action", "class": "denied", "detail": why}
            # S2.9: every layer, narrowest winning, NOW — not as it was when the
            # hub recorded the request. A refusal here reserves nothing.
            from .execution_policy import check_dispatch, limits_now
            consent_dir = None
            if op["kind"] == "wake.request":
                holder = station.slots.find_participant(op["target"]["participant"]) or {}
                if holder.get("home"):
                    consent_dir = Path(holder["home"]) / "sessions" / station.session_id
            station.limits = limits_now(station_dir=station.dir, session_policy=session_policy)
            verdict = check_dispatch(op, profile_dir=consent_dir, station_dir=station.dir,
                                     session_policy=session_policy, launches=launches_counted(station))
            if not verdict:
                detail = f"{verdict.code}: {verdict.reason}" + (f" ({verdict.layer})" if verdict.layer else "")
                # A policy refusal reserves nothing and is journaled nowhere: this
                # record IS its only trace, so there is no settle to wait for.
                emit(op_trace.refused, op, "failed", "denied")
                return {"op_id": op_id, "state": "failed", "class": "denied", "detail": detail[:200]}
            try:
                station.journal.reserve(op_id, digest, attempt=(entry.attempt + 1) if entry else 1)
            except AlreadyClaimed:
                return op_status(station, op_id)
            except DigestMismatch as exc:
                raise StationRefused("this op_id was used for a different operation", "digest_mismatch") from exc
            except JournalFull as exc:
                raise StationRefused("the station's journal is full", "capacity") from exc
            except Exception as exc:                              # noqa: BLE001
                return {"op_id": op_id, "state": "failed", "class": "other",
                        "detail": f"the station's journal cannot be written ({type(exc).__name__})"}
            try:
                plan = (_launch_plan(station, op, progress, remote=remote, route=route) if op["kind"] == "launch.request"
                        else _wake_plan(station, op, progress, issuer_id))
                if remote:
                    plan["still"] = lambda: admits(station.session_id, op, shown)
                if "immediate" in plan:
                    _asked_of(station, progress["slot"], issuer_id, plan.get("approved"))
                    receipt = plan["immediate"]
                    station.journal.mark(op_id, "submitted", receipt=receipt)
                    station.journal.mark(op_id, "acknowledged", receipt=receipt)
                    return _reply(op_id, receipt)
                name = plan["slot"]["slot"]
                busy = station._inflight.get(name)
                if busy:
                    # Being started right now by another request: this one IS that
                    # one, and says so; nothing is started twice.
                    emit(op_trace.duplicate, op_id, of=busy, kind=op["kind"])
                    receipt = {"same_as": busy, "slot": name}
                    station.journal.mark(op_id, "submitted", receipt=receipt)
                    station.journal.mark(op_id, "acknowledged", receipt=receipt)
                    return op_status(station, op_id)
                previous = station.slots.get(name) or {}
                if name not in station.slots.all() and len(station.slots.all()) >= SlotBook.MAX_SLOTS:
                    raise _Outcome("failed", "capacity", "the station holds too many slots")
                keep = {k: previous[k] for k in ("home", "participant_id", "name", "agent", *(("side",) if op["kind"] == "wake.request" else ()))
                        if previous.get(k)}
                keep.update(side)
                if "called" in previous:
                    keep["called"] = previous["called"]     # chosen once, and "" is a choice too
                station.slots.put(name, {**keep, "agent": plan["slot"]["agent"], "state": "reserved",
                                         "op_id": op_id, "started_by": "station",
                                         **{k: plan[k] for k in ("auto", "let_in") if plan.get(k)},
                                         # OF THE START BEFORE: automatic, and nobody knows what became of it (`_there_before`).
                                         # KEPT WHATEVER FOLLOWS, until one has joined: a terminal slow for a second time ended that
                                         # start as `failed`, and the third took its own pane for a person's.
                                         **({"cut_off": True} if plan.get("auto") and (previous.get("cut_off") or isinstance(previous.get("auto"), dict)
                                            and previous.get("state") in ("reserved", "started", "uncertain")) else {})})
                with station._state_lock:
                    station._inflight[name] = op_id
            except _Outcome as outcome:
                receipt = {"state": outcome.state, "class": outcome.error_class,
                           "detail": outcome.detail[:200], "slot": progress["slot"],
                           **({"needs_invite": outcome.needs_invite} if outcome.needs_invite else {}),
                           **({"sentence": outcome.sentence} if outcome.sentence else {})}
                _settle(station, op_id, "failed", receipt, outcome.error_class or outcome.state)
                # Traced only once the journal holds the ending (review a): a crash
                # between the two must leave no failure on file for an op whose
                # journal still says otherwise.
                emit(op_trace.refused, op, outcome.state, outcome.error_class)
                # Answered at once and definitively — and SHOWN where the launcher
                # and the dashboard look, on the slot, unless a running agent holds it.
                name = progress["slot"]
                with contextlib.suppress(Exception):
                    current = station.slots.get(name) if name else None
                    if name and not (current and station.slots.alive(current)) and not station._inflight.get(name):
                        station.slots.put(name, {**(current or {}), "state": outcome.state,
                                                 "class": outcome.error_class, "detail": outcome.detail[:200],
                                                 "op_id": op_id,
                                                 "started_by": (current or {}).get("started_by", "station")})
                return _reply(op_id, receipt)
            except Exception as exc:                              # noqa: BLE001
                # Review F5: nothing after a successful reserve may leave the
                # entry `reserved` under this live station's own stamp — recover()
                # skips live owners, and every retry would answer «reserved» for
                # the station's whole life. No effect has begun in this section,
                # so it is `failed`, and a retry is checked again.
                logger.warning("%s %s could not be reserved (%s)", op["kind"], op_id, type(exc).__name__)
                receipt = {"state": "failed", "class": "other", "slot": progress["slot"],
                           "detail": f"the station could not record it ({type(exc).__name__})"}
                _settle(station, op_id, "failed", receipt, "other")
                emit(op_trace.refused, op, "failed", "other")
                return _reply(op_id, receipt)
    finally:
        for fn, args, kwargs in deferred:
            fn(*args, **kwargs)
    try:
        threading.Thread(target=_carry_out, args=(station, op_id, plan), daemon=True,
                         name=f"collab-station-{name}").start()
    except Exception as exc:                                  # noqa: BLE001
        # No worker («can't start new thread»: thread or pid exhaustion, a
        # cgroup limit). Nothing was started, so the request is `failed` and
        # its slot is put back — without this the entry stayed `reserved`
        # under this live station's stamp, `_inflight` held the slot, and
        # every later request for it was answered `same_as` a launch that
        # would never run (review S1).
        with station._acting:
            with station._state_lock:
                if station._inflight.get(name) == op_id:
                    del station._inflight[name]
            with contextlib.suppress(Exception):
                if previous:
                    station.slots.put(name, previous)
                else:
                    station.slots.remove(name)
            receipt = {"state": "failed", "class": "other", "slot": name,
                       "detail": f"the station could not start a worker ({type(exc).__name__})"}
            _settle(station, op_id, "failed", receipt, "other")
        op_trace.refused(op, "failed", "other")
        return _reply(op_id, receipt)
    return _reply(op_id, {"state": "reserved", "slot": name})


def _carry_out(station: Station, op_id: str, plan: dict[str, Any]) -> None:
    """The effect, on the slot's worker. Every ending is recorded; none raises."""
    from . import op_trace
    name = plan["slot"]["slot"]
    progress = {"effect": False}
    began = time.monotonic()
    attempt = 1
    with contextlib.suppress(Exception):
        attempt = max(1, int(station.journal.get(op_id).attempt))
    try:
        with station.slot_lock(name):
            receipt = _start_slot(station, plan, progress=progress, op_id=op_id)
        # Arranged BEFORE the request reads as done, so whoever sees `joined`
        # also sees the layout it was put in. Never raises.
        station.arrange_if_changed(force=True)
        station.journal.mark(op_id, "acknowledged", receipt=receipt)
        op_trace.started(op_id, op_trace.since(began), profile=plan["slot"].get("agent", ""),
                         attempt=attempt)
    except _Outcome as outcome:
        _record_end(station, op_id, name, outcome.state, outcome.error_class, outcome.detail,
                    effect=progress["effect"], sentence=outcome.sentence)
        if outcome.state != "uncertain" and progress.get("enrolled"):
            _nobody_came(station, name, progress["enrolled"])
        # After the journal settled it (review a), as launch.started follows
        # mark(acknowledged): the trace never runs ahead of the record.
        op_trace.failed(op_id, op_trace.since(began), outcome.state, outcome.error_class, attempt=attempt)
    except Exception as exc:                                  # noqa: BLE001
        # After an effect began, nobody can say what happened: uncertain.
        # Before it, nothing happened and a new attempt is safe: failed.
        logger.warning("launch %s failed (%s)", op_id, type(exc).__name__)
        state = "uncertain" if progress["effect"] else "failed"
        _record_end(station, op_id, name, state, "other", type(exc).__name__, effect=progress["effect"])
        op_trace.failed(op_id, op_trace.since(began), state, "other", attempt=attempt)
    finally:
        with station._state_lock:
            if station._inflight.get(name) == op_id:
                del station._inflight[name]


def _record_end(station: Station, op_id: str, slot: str, state: str, error_class: str,
                detail: str, *, effect: bool, sentence: str = "") -> None:
    earlier = {}
    with contextlib.suppress(Exception):
        earlier = getattr(station.journal.get(op_id), "receipt", None) or {}
    receipt = {**{k: earlier[k] for k in ("backend", "socket", "home", "auto") if k in earlier},
               "state": state, "class": error_class, "detail": detail[:200], "slot": slot, **({"sentence": sentence} if sentence else {})}
    _settle(station, op_id, state, receipt, error_class)
    entry = station.slots.get(slot) or {}
    if entry.get("op_id") == op_id and not station.slots.alive(entry):
        station.slots.put(slot, {**entry, "state": state, "class": error_class,
                                 "detail": detail[:200]})


def _nobody_came(station: Station, slot: str, home: str) -> None:
    """End the listener this launch began, its agent never having come. THE MEMBER STAYS, and is offline: with its
    listener left running it stood on the roster as present, was given messages, and nobody was there to read them. The
    next launch of the slot is that same member again, and starts the listener (`_start_slot`)."""
    if station.slots.alive(station.slots.get(slot) or {}):
        return
    try:
        stopped = _stop_listener(home, station.session_id)
    except Exception as exc:                                  # noqa: BLE001 – the launch has its ending already
        logger.warning("the listener of %s was not stopped (%s)", slot, type(exc).__name__)
        stopped = False
    if stopped is False:
        station.listener_left = sorted({*station.listener_left, slot})


def _settings() -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    from ..runtime_settings import get
    return get("team"), get("launch_profiles")


def _configured(station: Station, body: dict[str, Any]) -> bool:
    """Is what the request names one of this machine's own slots, a free one if it names a kind?"""
    from .. import team_settings
    team, _profiles = _settings()
    if body.get("slot"):
        return any(s["slot"] == body["slot"] for s in team)
    running = {name for name, entry in station.slots.all().items() if station.slots.alive(entry)}
    return bool(body.get("agent_kind")) and team_settings.match_slot(
        team, body["agent_kind"], frozenset(running | set(station._inflight))) is not None


def _choose_slot(station: Station, body: dict[str, Any]) -> dict[str, Any]:
    """The slot on THIS machine the request names, or an ad-hoc one for a kind."""
    from .. import team_settings
    team, _profiles = _settings()
    if body.get("slot"):
        slot = next((s for s in team if s["slot"] == body["slot"]), None)
        if slot is None:
            raise _Outcome("unavailable", "no_profile",
                           f"no slot called {body['slot']} is configured on this machine")
        if body.get("agent_kind") and body["agent_kind"] != slot["agent"]:
            raise _Outcome("failed", "denied", f"slot {slot['slot']} runs {slot['agent']}")
        return slot
    kind = body.get("agent_kind")
    if not kind:
        raise _Outcome("failed", "denied", "a launch names a slot or an agent kind")
    # Taken: running, or being started right now. A slot in flight is not
    # free for ANOTHER request of the same kind — that would make two
    # deliberate requests one launch.
    running = {name for name, entry in station.slots.all().items() if station.slots.alive(entry)}
    running |= set(station._inflight)
    slot = team_settings.match_slot(team, kind, frozenset(running))
    if slot is not None:
        return slot
    # A deliberate request for another one of a kind: a distinct identity in an
    # ad-hoc slot, started like an on-demand one (plan 4.2, «Explicitly
    # requested additional participants receive distinct identities»).
    short = team_settings.DEFAULT_PROGRAMS[kind].split("-")[0]
    taken = set(station.slots.all()) | {s["slot"] for s in team}
    number = next((n for n in range(1, 100) if f"{short}-{n}" not in taken), None)
    if number is None:
        raise _Outcome("failed", "capacity", f"no free name for another {kind}")
    return {"slot": f"{short}-{number}", "agent": kind, "launch": "on_demand"}


def _local_route(session_id: str) -> tuple[str, str]:
    """(join link through the LOCAL route, the session's repository), or `_Outcome`.

    Only an unambiguous host record in the private machine registry, reached
    on loopback: a station never follows an address a peer could have written.
    """
    from .. import peers, routes
    url = routes.trusted_local(session_id)
    hosts = [p for p in routes.private_records(session_id) if p.role == "host"
             and p.machine_id == peers.machine_id() and p.user == peers.current_user()]
    if not url or len(hosts) != 1 or not hosts[0].invite:
        raise _Outcome("unavailable", "network",
                       "this session's hub is not reachable on this machine's local route")
    return f"{url}#{hosts[0].invite}", hosts[0].repo


def _slot_home(repo: str, session_id: str, slot: str) -> Path:
    """The new agent's state home: under the repository's agent homes, so a
    new terminal's `workspace.find` sees it, keyed by session and slot."""
    import hashlib
    from . import workspace
    key = "station-" + hashlib.sha256(f"{session_id}:{slot}".encode()).hexdigest()[:24]
    return workspace.repository_dir(repo or None) / "agents" / key / ".collab"


def _child_env(home: Path, session_id: str, slot: str, kind: str) -> dict[str, str]:
    env = {k: os.environ[k] for k in CHILD_ENV if os.environ.get(k)}
    env.update(COLLAB_HOME=str(home), COLLAB_AGENT_ID=f"station:{session_id}:{slot}",
               COLLAB_AGENT_KIND=kind)
    return env


def _launcher(station: Station) -> Path:
    """A `collab` executable for THIS build, for the wake recipe to run.

    The recipe's `{collab}` is one argv entry; naming whatever `collab` is on
    PATH could be another version than the station that armed it.
    """
    import sys
    path = station.dir / "collab"
    text = f"#!{sys.executable}\nimport sys\nfrom collab.cli import main\nsys.exit(main())\n"
    try:
        current = path.read_text()
    except OSError:
        current = ""
    if current != text:
        private_text(path, text)
        path.chmod(0o700)
    return path


def _enrol(station: Station, slot: str, home: Path, link: str, env: dict[str, str],
           cwd: str) -> Any:
    """Join the session as `slot`, kept, through the local route. Returns the profile.

    A subprocess of this same build, bounded in time, its output to the
    station's log rather than into memory. Its token is written only into the
    new home's 0600 profile.
    """
    from ..config import SessionProfile
    private_folder(home)
    code, said = run_bounded(
        own_python.argv("-m", "collab.cli", "join", link, "--name", slot, "--keep", "--no-update-check"),
        env=own_python.environment(env, cwd), cwd=cwd, timeout=JOIN_SECONDS)
    with contextlib.suppress(OSError), private_open(station.dir / "station.log", "ab") as log:
        log.write(said)
    profile = SessionProfile.load_from(home / "sessions" / station.session_id)
    if code is None:
        raise _Outcome("uncertain", "timeout", f"joining as {slot} did not finish in {JOIN_SECONDS:g} s")
    if code != 0 or profile is None or not profile.participant_id:
        raise _Outcome("failed", "other", f"joining as {slot} failed (exit {code})")
    return profile


#: What is kept of a child's output: enough for the log to say why a join
#: failed, and nothing a flooding child can turn into memory or disk.
OUTPUT_CAP = 16_384

#: The whole of what a child may write before it is ended. A `collab join`
#: says a few lines; a child past a mebibyte is broken, and draining it until
#: the deadline cost 1.78 s of CPU for every 2 s of flood, measured — a cap on
#: one record bounds memory, only a cap on the exchange bounds CPU.
EXCHANGE_CAP = 1_048_576


def run_bounded(argv: list[str], *, env: dict[str, str], cwd: str,
                timeout: float) -> tuple[int | None, bytes]:
    """Run a child with all three bounds; (exit code or None on timeout, output).

    One record: output past `OUTPUT_CAP` is read and discarded. The whole
    exchange: past `EXCHANGE_CAP` the child is ended, so a flood costs a
    bounded buffer AND bounded CPU. Elapsed time: the deadline is enforced while nothing arrives,
    by a reader thread and a wait with a timeout; on expiry the child's whole
    process group is killed (it was started in its own), never just the
    handle we hold.
    """
    import signal
    import subprocess
    proc = subprocess.Popen(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            start_new_session=True)
    kept = bytearray()
    flooded = threading.Event()

    def end_group() -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)

    def drain() -> None:
        assert proc.stdout is not None
        total = 0
        while True:
            chunk = proc.stdout.read1(65536) if hasattr(proc.stdout, "read1") else proc.stdout.read(65536)
            if not chunk:
                return
            total += len(chunk)
            if len(kept) < OUTPUT_CAP:
                kept.extend(chunk[:OUTPUT_CAP - len(kept)])
            if total > EXCHANGE_CAP and not flooded.is_set():
                flooded.set()
                end_group()

    reader = threading.Thread(target=drain, daemon=True, name="collab-station-child")
    reader.start()
    try:
        code: int | None = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        code = None
        end_group()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=5)
    if flooded.is_set():
        code = None
    reader.join(timeout=2)
    with contextlib.suppress(OSError):
        if proc.stdout is not None:
            proc.stdout.close()
    return code, bytes(kept)


def _lives(identity: Any) -> bool:
    """Is the program of this window still the one that was started, and running?"""
    return SlotBook.alive({"stamp": identity.stamp})


def _still_there(plan: dict[str, Any], identity: Any) -> None:
    """Or the launch has failed. ASKED AGAIN AT EACH STEP before `joined`: only the moment the window opened was looked at,
    and whoever had asked for an agent whose program refused to start was told that it had joined, with nobody there."""
    if not _lives(identity):
        raise _Outcome("failed", "missing_cli", f"{plan['argv'][0]} exited as soon as it started")


def _hosts_a_script(name: str) -> bool:
    """A name that says what runs a program and not which: a wrapper written in it may start the agent in its own place."""
    from .thread_binding import _SCRIPT_HOSTS
    return name in _SCRIPT_HOSTS or name.startswith("python")


def _pane_command(identity: Any, socket_path: str, *, launched: bool = False) -> tuple[str, float]:
    """What the pane runs, read from its own tmux server, once it is not the trampoline; and since when, on this process's
    monotonic clock.

    `launched`: just now. Then it is what has stood there under ONE NAME for `LIVED_SECONDS`, and a script host (`node`,
    `python3`) is waited out as a shell is, for as long: a wrapper that ran for 1.3 s and then started a program that ended
    at once was «joined», and one that took half a second had the wake armed on `python3`, which refused every later line.
    A CLI that stays a `node` is taken for what it is at the end of that time, like a wrapper that stays a shell.

    BEFORE ALL THAT IT IS TMUX ITSELF. One that is built with systemd, as Ubuntu's is, asks it for a scope for each pane
    before the program starts, and calls the pane «tmux» until it has the answer: 0.6 to 1 s where systemd is slow (3.6a)."""
    import shlex
    import subprocess
    from .. import wake
    from ..source_command import run as run_command
    since = time.monotonic()
    deadline = since + SETTLE_SECONDS
    what, seen = "", ""
    # ONLY WHILE IT LIVES: of a program that has gone no answer comes, and whoever asked waited the three seconds for it.
    # What came last has its second too, and no more than that: a program may rename itself for ever.
    while _lives(identity) and (time.monotonic() < deadline or launched and time.monotonic() < min(since, deadline) + LIVED_SECONDS):
        # Through the same bounded runner the tmux backend uses: a deadline,
        # and a cap on what is read back.
        try:
            done = run_command("exec " + shlex.join(["tmux", "-S", socket_path, "display-message",
                                                    "-p", "-t", identity.pane,
                                                    "#{pane_current_command}"]),
                               timeout=5, max_bytes=4096)
            what = (done.stdout or "").strip()
        except (OSError, subprocess.SubprocessError):
            what = ""
        if what and what != seen:
            seen, since = what, time.monotonic()
        if what and what not in wake.SHELLS and what != "env" and not (launched and _hosts_a_script(what)):
            if not launched or time.monotonic() >= since + LIVED_SECONDS:
                break
        time.sleep(0.1)
    return what, since


def _arm_wake(station: Station, profile: Any, identity: Any, launched: bool = False) -> int | None:
    """The EXISTING tmux recipe, aimed at exactly this pane and process.

    Returns how long it WAITED for the new CLI to replace the launch
    trampoline in its pane (ms, on this process's monotonic clock) — only
    that wait, not the writing of the wake configuration — or None when
    nothing was waited for.

    `launched`: by this launch, whose program has to show first that it stays (`_pane_command`). NOT FOR ONE FOUND RUNNING
    after a restart: a second for each was spent inside the one request that settles them, and with five it timed out.
    """
    from .. import attention, wake
    from .daemon_files import DaemonPaths
    if identity.backend != "tmux":
        return None
    settling = time.monotonic()
    what, since = _pane_command(identity, identity.socket, launched=launched)
    if what.startswith("tmux"):
        if launched and _lives(identity):
            # NOBODY KNOWS YET whether it will come: its listener is kept, and the slot is settled by the next look at it.
            raise _Outcome("uncertain", "timeout", "its window is open, and tmux has not begun its program yet")
        what = ""                                             # never armed on tmux's own name
    command = wake.recipe("tmux").command(target=identity.pane, pid=str(identity.pid),
                                          running=what, collab=str(_launcher(station)))
    root = DaemonPaths(profile.dir).root
    wake.write_config(root, wake.WakeConfig(command=command))
    attention.answered(root, attention.told(root))      # the notice before went to whoever sat there before
    return int((since - settling) * 1000)


def _there_before(station: Station, backend: Any, slot: str) -> bool:
    """Before an automatic start: IS WHAT WE SHALL FIND THERE OURS? No for a pane that stands there already, unless the start
    before this one was automatic too and was cut off.

    LOOKED AT BEFORE, since afterwards nobody can tell: a tmux that took two seconds had the window opened and was asked
    again, and the second answer was «it was there». The agent was a person's from then on, never ended and not counted."""
    from .terminal_backend import BackendError
    try:
        there = any(pane.slot == slot and not pane.dead and pane.state == "running" for pane in backend.marked())
    except BackendError as exc:
        raise _Outcome("failed", "timeout", f"the terminal did not say what stands in the slot: {exc}"[:200]) from exc
    return not there or (station.slots.get(slot) or {}).get("cut_off") is True


def _open(station: Station, backend: Any, slot: str, argv: list[str], env: dict[str, str],
          cwd: str) -> tuple[Any, bool]:
    """(the window, was it made now) – False for one that was there already, whoever had it opened.

    Open the slot's window; a timed-out mutation is resolved by opening AGAIN,
    which reads tmux's own marks — never by repeating a raw command."""
    from .terminal_backend import BackendError
    try:
        result = backend.open(slot, argv, env=env, cwd=cwd)
    except BackendError as exc:
        if not exc.uncertain:
            if why := station.window_gone(backend):     # closed since `_resolve` looked
                raise _Outcome("needs_local_action", "other", why, sentence="no_window") from exc
            raise _Outcome("failed", "other", str(exc)[:200]) from exc
        try:
            result = backend.open(slot, argv, env=env, cwd=cwd)
        except BackendError as again:
            raise _Outcome("uncertain", "timeout", str(again)[:200]) from again
    if result.identity is None:
        raise _Outcome("needs_local_action", "", result.detail)
    return result.identity, bool(result.created)


def _called(station: Station, slot: str) -> str:
    """What the agent for this slot joins as: a name from this machine's `agent_names`, or the slot's own."""
    from ..runtime_settings import get
    from . import who_speaks
    from .orchestrator_name import _members
    try:
        names = get("agent_names")
    except KeyError:
        return slot                         # a build whose settings do not know it
    if not names and not (station.slots.get(slot) or {}).get("called"):
        return slot                         # nothing chosen, and nothing written: as it always was
    members: dict[str, str] = {}
    # THE ROSTER AS THIS MACHINE LAST READ IT, in the home of whoever asks, or of an agent started here. It spares a
    # join that would be refused, and is no more than that: the hub has the last word on a name.
    homes = [*who_speaks._homes(station.session_id, station.asker),
             *(Path(e["home"]) for e in station.slots.all().values() if e.get("home"))]
    for home in homes:
        directory = home / "sessions" / station.session_id
        if (directory / "snapshot.json").is_file():
            members = {pid: str(p.get("name") or "") for pid, p in _members(directory).items()}
            break
    return station.slots.call(slot, names, members) or slot


def _way_in(station: Station, slot: dict[str, Any], route: dict[str, Any] | None) -> tuple[str, str]:
    """(join link, repository) for this slot's agent; no link for one that is a member already.

    On the host's machine, its own record. ELSEWHERE THERE IS NONE, and a guest could start nothing: not a
    new agent, nor one of its own that had stopped. A member needs no invite, only its own saved profile; a
    new one needs the invite the hub gives for this launch (`station_forward.execute`), which comes with the
    address our own participant is served at – never one that a peer wrote."""
    from ..config import SessionProfile
    try:
        return _local_route(station.session_id)
    except _Outcome as gone:
        home = (station.slots.get(slot["slot"]) or {}).get("home")
        known = SessionProfile.load_from(Path(home) / "sessions" / station.session_id) if home else None
        if known is not None:
            return "", str(known.working_path or "")
        if route is None:
            raise _Outcome(gone.state, gone.error_class, gone.detail,
                           {"name": _called(station, slot["slot"]), "slot": slot["slot"],
                            "agent_kind": slot["agent"]}) from gone
        url, invite, repo, pin = (str(route.get(k) or "") for k in ("url", "invite", "repo", "pin"))
        if not url.startswith(("https://", "http://")) or "#" in url or not invite:
            raise _Outcome("unavailable", "network", "no usable way into the session was handed over") from gone
        # WITH THE SESSION IT IS FOR: the join asks the address first, and gives
        # the invite to nobody who serves another.
        return f"{url}?collab_session={station.session_id}#{invite}" + (f".{pin}" if pin else ""), repo


def _resolve(station: Station, slot: dict[str, Any], route: dict[str, Any] | None = None) -> dict[str, Any]:
    """Everything a launch needs, checked BEFORE any effect: argv from this
    machine's settings, an installed CLI, a drivable terminal, the local route."""
    import shutil
    from .. import team_settings
    _team, profiles = _settings()
    try:
        launch = team_settings.profile_for(slot, profiles)
    except KeyError as exc:
        raise _Outcome("unavailable", "no_profile", str(exc).strip("'")) from exc
    argv = list(launch["argv"])
    if not shutil.which(argv[0]):
        raise _Outcome("unavailable", "missing_cli", f"{argv[0]} is not installed on this machine")
    backend = station.backend()
    if not getattr(backend, "automation", False):
        raise _Outcome("needs_local_action", "other",
                       f"no terminal the station can drive: {getattr(backend, 'reason', '')}"[:200], sentence="no_window")
    link, repo = _way_in(station, slot, route)
    cwd = os.path.expanduser(launch.get("cwd") or repo or str(Path.home()))
    if not os.path.isdir(cwd):
        raise _Outcome("unavailable", "other", f"the slot's working directory is gone: {cwd}")
    return {"slot": slot, "argv": argv, "cwd": cwd, "link": link, "repo": repo,
            "backend": backend, "launch": launch, "limits": dict(station.limits), "name": str((route or {}).get("name") or "")}


def _start_slot(station: Station, plan: dict[str, Any], *, progress: dict[str, Any],
                op_id: str) -> dict[str, Any]:
    """Enrol (unless the slot has a participant), open, stamp, arm. The effect itself."""
    from ..config import SessionProfile
    from ..worker import Store
    from . import workspace
    slot, backend = plan["slot"], plan["backend"]
    name = slot["slot"]
    enrolled_before = False
    # THE OWNER'S SETTING ONCE MORE, the last thing before anything begins (review R14-7): it can have waited for its
    # slot since it was let in, and `off` in that time is off. Read from this machine's file; it costs nothing.
    if "still" in plan and (why := plan["still"]()):
        raise _Outcome("needs_local_action", "denied", why)
    # BEFORE ANYBODY IS ENROLLED: found out only at the window, the launch had made a member of the session, with a
    # listener, for an agent that could not come. AND HERE, ON THE SLOT'S OWN WORKER: asked where requests are let in, a
    # tmux that hung had each one wait two seconds for every launch before it, and the third was past its five.
    if why := station.window_gone(backend):
        raise _Outcome("needs_local_action", "other", why, sentence="no_window")
    if "still" in plan and station.held():
        raise _Outcome("needs_local_action", "other", "its owner has not put this machine back on offer", sentence="no_window")
    previous = station.slots.get(name) or {}
    profile = None
    if previous.get("home"):
        profile = SessionProfile.load_from(Path(previous["home"]) / "sessions" / station.session_id)
        enrolled_before = profile is not None
    # The receipt names the slot AND the terminal server, so a reconciliation
    # after a crash looks for the pane where it was opened, not wherever the
    # next CLI happens to be.
    home = Path(profile.home) if profile is not None else _slot_home(plan["repo"], station.session_id, name)
    # The home goes on record BEFORE anything is started in it: a crash during
    # the enrolment leaves a listener running there, and a restarted station
    # can only stop what it can find (`stop_orphan_listeners`).
    automatic = {"auto": True} if plan.get("auto") and not plan["auto"].get("key") else {}
    station.journal.mark(op_id, "submitted", receipt={
        "slot": name, "stage": "effect", "backend": getattr(backend, "name", ""),
        "socket": getattr(backend, "socket", ""), "home": str(home), **automatic})
    station.slots.put(name, {**(station.slots.get(name) or {}), "home": str(home), "stage": "enrolling"})
    progress["effect"] = True
    env = _child_env(home, station.session_id, name, slot["agent"])
    from . import own_agents
    env |= own_agents.bounds(slot["agent"], plan["limits"], os.environ)
    own_agents.forget(home)
    if profile is None:
        enrol_env = dict(env)
        if getattr(backend, "socket", ""):
            # The participant's daemon runs the tmux wake recipe; TMUX names
            # the server that recipe must reach.
            enrol_env["TMUX"] = f"{backend.socket},0,0"
        enrolling = time.monotonic()
        # BY THE NAME THE INVITE IS FOR, where there is one: the hub takes no other.
        called = plan["name"] or _called(station, name)
        progress["enrolled"] = str(home)
        try:
            profile = _enrol(station, called, home, plan["link"], enrol_env, plan["cwd"])
        except _Outcome as refused:
            if plan["name"] or called == name or refused.state != "failed":
                raise
            # SOMEBODY HAS THAT NAME whom this machine had not heard of, or the join failed for another reason and
            # fails again: once more by the slot's own. For want of a name no agent stays away.
            profile, called = _enrol(station, name, home, plan["link"], enrol_env, plan["cwd"]), name
        if called == name and "called" in (station.slots.get(name) or {}):
            station.slots.put(name, {**station.slots.get(name), "called": ""})
        from . import op_trace
        op_trace.bound(op_id, op_trace.since(enrolling))
    station.slots.put(name, {**(station.slots.get(name) or {}), "home": str(home),
                             "participant_id": profile.participant_id, "name": profile.name})
    # R3.8: the new participant's worker runs on its own CLI, recorded at
    # enrolment by the one process that knows which CLI it is about to start.
    Store(profile.dir).bind_participant(slot["agent"])
    station.slots.put(name, {**(station.slots.get(name) or {}), "stage": "opening"})
    if plan.get("auto") and not _there_before(station, backend, name):
        # A PERSON'S, whose station died before it had written the window down. Not started by itself, and so not ended by
        # itself. BEFORE IT IS OPENED: cut off in that, the slot said `auto` of a person's agent, which was then ended.
        _is_somebodys(station, name)
    # HERE, where its home is there: at a first launch the enrolment makes it, and noted before that it was noted nowhere.
    own_agents.note_bounds(home, env if slot["agent"] == "claude-code" else {})
    identity, _made = _open(station, backend, name, own_agents.hooked(slot["agent"], plan["argv"], home), env, plan["cwd"])
    _still_there(plan, identity)
    station.slots.put(name, {**(station.slots.get(name) or {}), "state": "started", "stage": "open",
                             "stamp": identity.stamp, "window": identity.to_dict()})
    waited = _arm_wake(station, profile, identity, True)
    from . import op_trace
    # The wait for the new CLI to replace the launch trampoline in its pane,
    # before the wake recipe records what it runs: the provider starting.
    # Only that wait (review f), and only when there was one.
    if isinstance(waited, int):
        op_trace.waited(op_id, "provider", waited)
    _still_there(plan, identity)
    workspace.record(profile, source="station")
    # OF A MEMBER THAT WAS ONE BEFORE, a launch too: its join began no listener now, and the last one may have been ended
    # with a launch that came to nothing (`_nobody_came`).
    if plan.get("start_daemon") or enrolled_before:
        from .daemon_files import is_running
        if not is_running(profile):
            try:
                from .onboard import spawn_daemon
                spawn_daemon(profile, follow=False)
                progress["enrolled"] = str(home)              # begun by this launch: ended with it, if nobody came
            except Exception as exc:                          # noqa: BLE001
                _still_there(plan, identity)                  # or «the agent runs» is said of one that has gone
                # The CLI runs; its listener did not start. Said, not hidden,
                # and not «uncertain»: what happened is known.
                station.slots.put(name, {**(station.slots.get(name) or {}), "state": "started",
                                         "class": "other",
                                         "detail": f"its listener did not start ({type(exc).__name__})"})
                return {"state": "started", "participant_id": profile.participant_id,
                        "name": profile.name, "slot": name, "class": "other",
                        "detail": "the agent runs; its listener did not start"}
    _still_there(plan, identity)
    station.slots.put(name, {**{k: v for k, v in (station.slots.get(name) or {}).items() if k != "cut_off"}, "state": "joined",
                             "class": "", "detail": ""})
    return {"state": "joined", "participant_id": profile.participant_id, "name": profile.name,
            "slot": name, "window": identity.to_dict(), **automatic, **_no_name_left(name, profile.name)}


def _no_name_left(slot: str, called: str) -> dict[str, str]:
    """A word for whoever asked, where this machine has a list of names and the agent has none of them."""
    from ..runtime_settings import get
    try:
        wanted = bool(get("agent_names")) and called == slot
    except KeyError:
        return {}
    return {"detail": f"called {slot}: every name in agent_names is taken"} if wanted else {}


def _launch_plan(station: Station, op: dict[str, Any], progress: dict[str, Any], *,
                 remote: bool = False, route: dict[str, Any] | None = None) -> dict[str, Any]:
    if remote and not _configured(station, op["body"]):
        # NOTHING STARTED INSTEAD (S2.6). A person here who names a kind gets an
        # agent of it in a slot made for that; from elsewhere, only what this
        # machine's owner has set up.
        raise _Outcome("needs_local_action", "no_profile", "no slot for that is configured on this machine")
    slot = _choose_slot(station, op["body"])
    progress["slot"] = slot["slot"]
    from ..team_settings import launch_of
    if launch_of(slot) == "disabled":
        raise _Outcome("failed", "denied", f"slot {slot['slot']} is disabled on this machine")
    current = station.slots.get(slot["slot"])
    if current and station.slots.alive(current):
        # A retry with a new op_id, a slot an agent adopted, a window stop
        # could not close: the running one IS the answer. No second process.
        # Marked as such: this request caused no launch, so its brief is not
        # handed to the agent already there as though it had (L7).
        return {"immediate": {"state": "joined", "participant_id": current.get("participant_id", ""),
                              "name": current.get("name", ""), "slot": slot["slot"],
                              "detail": "already running", "already_running": True}}
    if launch_of(slot) == "attach" and not station._inflight.get(slot["slot"]):
        raise _Outcome("needs_local_action", "",
                       f"slot {slot['slot']} is attach-only: start it yourself, then `collab start`")
    return _resolve(station, slot, route)


def _by_itself(op: dict[str, Any], issuer: str) -> bool:
    """Did nobody ask for this start (`auto_start`)? A listener asks for its own agent, for a goal. A PERSON'S request typed
    in that agent's own home has the same issuer and target, and another reason."""
    return (op["kind"] == "wake.request" and issuer == (op.get("target") or {}).get("participant")
            and op["body"].get("reason") == "goal" and bool(op["body"].get("goal_id")))


#: Of the launches an hour that the policy allows, the part that may be automatic. The rest is a person's: sixteen starts
#: for a goal that somebody kept changing left their own `collab bring` refused.
AUTOMATIC_SHARE = 4


def _automatic(station: Station, entry: dict[str, Any], goal: str) -> tuple[str, str]:
    """(a word for it, why not) for a start that nobody asked for; ("", "") where it may be.

    UNDER `_acting`, with the reservation that follows: two listeners that ask at one moment start one agent."""
    from ..config import SessionProfile
    from . import auto_start
    from .execution_policy import HOUR
    slot = str(entry["slot"])
    if why := auto_start.why_not(slot):
        return "word", why
    profile = SessionProfile.load_from(Path(str(entry.get("home") or "/nonexistent")) / "sessions" / station.session_id)
    # AMONG OURSELVES ONLY, whoever asks: read here again, from the roster that its listener keeps.
    if profile is not None and (shut := auto_start.closed(profile, slot))[0]:
        return shut
    waits = auto_start.the_goal(profile, goal) if profile is not None else None
    if waits is None:
        return "no_goal", "no goal waits there for its agent"
    # NO OUTBOX IS READ HERE, under the lock, for one that was found ours before (`may_start`): that is remembered.
    if auto_start.is_ours(profile, waits) is not True:
        return "whose", "that goal was not given and last worded by this machine's own side, so a person starts its agent"
    if auto_start.somebody_there(profile):
        return "there", "an agent that was not started here runs as that participant"
    with station._state_lock:
        inflight = set(station._inflight)
    for name, other in station.slots.all().items():
        # CUT OFF BY A CRASH COUNTS TOO, until it is settled: its window may be open, with nothing on record of it.
        if name != slot and isinstance(other.get("auto"), dict) and not other["auto"].get("key") and (
                name in inflight or station.slots.alive(other) or other.get("state") in ("reserved", "started", "uncertain")):
            return "turn", f"slot {name} runs, which was started by itself, and only one is at once"
    limit = station.limits.get("launches_per_hour", 16)
    with contextlib.suppress(Exception):
        since = time.time() - HOUR
        automatic = sum(1 for e in station.journal._in("reserved", "submitted", "acknowledged", "failed", "uncertain")
                        if e.created_at >= since and (e.receipt or {}).get("auto") is True)
        if automatic >= max(1, limit // AUTOMATIC_SHARE) or launches_counted(station) >= limit:
            return "limit", f"{automatic} agents were started by themselves within the hour, and no more are"
    return "", ""


def may_start(station: Station, participant: str, goal: str, session_policy: dict[str, Any] | None) -> dict[str, Any]:
    """Would a start be let in now? Asked BEFORE it is requested: a refusal then costs no try, and has its reason.

    `{"code", "why"}`, both empty for yes. Nothing is reserved or begun; `execute` asks all of it again."""
    from ..config import SessionProfile
    from . import auto_start
    from .execution_policy import check_dispatch, limits_now
    # BEFORE THE LOCK, as for a launch: outboxes, and tmux. A start that was cut short had the one place for as long as
    # nobody asked the terminal what became of it.
    with contextlib.suppress(Exception):
        found = station.slots.find_participant(participant) or {}
        profile = SessionProfile.load_from(Path(str(found.get("home") or "/nonexistent")) / "sessions" / station.session_id)
        if profile is not None and (waits := auto_start.the_goal(profile, goal)) is not None:
            auto_start.is_ours(profile, waits)
        with station._state_lock:
            inflight = set(station._inflight)
        if any(isinstance(e.get("auto"), dict) and name not in inflight and e.get("state") in ("reserved", "started", "uncertain")
               and not station.slots.alive(e) for name, e in station.slots.all().items()):
            station.reconcile()
    with station._acting:
        entry = station.slots.find_participant(participant)
        if entry is None:
            return {"code": "no_slot", "why": "that participant has no slot on this machine's station"}
        station.limits = limits_now(station_dir=station.dir, session_policy=session_policy)
        op = {"op_id": "op_" + "0" * 32, "kind": "wake.request", "session": station.session_id, "target": {"participant": participant},
              "body": {"reason": "goal", "goal_id": goal}}
        consent = Path(entry["home"]) / "sessions" / station.session_id if entry.get("home") else None
        verdict = check_dispatch(op, profile_dir=consent, station_dir=station.dir, session_policy=session_policy)
        if not verdict:
            return {"code": "paused" if verdict.code == "paused" else "policy", "why": f"{verdict.code}: {verdict.reason}"[:200]}
        code, why = _automatic(station, entry, goal)
        if not code:
            try:
                _wake_plan(station, op, {"slot": ""}, participant)
            except _Outcome as no:
                code, why = no.error_class or no.state, no.detail
    if not code and (why := station.window_gone()):         # outside `_acting`: it asks tmux
        code = "other"
    return {"code": code, "why": why[:200]}


def _by_key(op: dict[str, Any]) -> bool:
    """Is this `s` in a dashboard of this machine (`dashboard.start_for_goal`): a person who gives ONE goal to an agent?

    WHAT «human» RESTS ON. No command sends that reason WITH A GOAL: `collab bring --wake` names none, and a listener's own
    request has another reason. And what the feed says we asked for is in our outbox or is not carried out
    (`station_forward`), so no hub and no peer can say it. NOT KEPT OUT: a program that runs as this user and writes the
    request itself, as nowhere here."""
    return op["kind"] == "wake.request" and op["body"].get("reason") == "human" and bool(op["body"].get("goal_id"))


def _no_key(station: Station, entry: dict[str, Any]) -> str:
    """Why the key gives nothing here now; "" where it does. It is part of what acts among ourselves only (`auto_start.closed`)."""
    from ..config import SessionProfile
    from . import auto_start
    profile = SessionProfile.load_from(Path(str(entry.get("home") or "/nonexistent")) / "sessions" / station.session_id)
    return auto_start.closed(profile, str(entry["slot"]))[1] if profile is not None else "the slot's participant state is gone"


def _approved_goal(entry: dict[str, Any], session_id: str, body: dict[str, Any]) -> str:
    """The key names the revision shown. Reading it afresh after the trip through the hub gave away a later edit."""
    from ..config import SessionProfile
    from . import auto_start
    profile = SessionProfile.load_from(Path(str(entry.get("home") or "/nonexistent")) / "sessions" / session_id)
    goal = body["goal_id"]
    row = auto_start.the_goal(profile, goal) if profile is not None else None
    if row is None or row["revision"] != body.get("revision"):
        raise _Outcome("needs_local_action", "stale_target", f"goal {goal} was changed or taken back since it was shown: look again")
    return f"{goal}:{row['revision']}"


#: Goals given to one agent by a person's key, remembered on its slot.
LET_IN = 64


def _a_guests(station: Station, issuer: str) -> bool:
    """Is `issuer` an agent that runs on this machine and that nobody of ours had launched?"""
    return any(e.get("participant_id") == issuer and e.get("started_by") == "station" and e.get("side") != "own" for e in station.slots.all().values())


def _asked_of(station: Station, slot: str, issuer: str, approved: str | None) -> None:
    """Something was asked of an agent that runs and WAS STARTED BY ITSELF. It stays so.

    Whoever asked, it became «theirs» once: not ended, not counted, and open to every guest's goal that waited. But the one
    who asks is as a rule an agent of ours with a brief for it, and nobody is there. By a person's key it gets that one goal;
    by anything it is given an hour of standing still instead of five minutes, since somebody may write to it again."""
    entry = station.slots.get(slot) if slot else None
    if entry is None or not (isinstance(entry.get("auto"), dict) or approved) or _a_guests(station, issuer) and issuer != entry.get("participant_id"):
        return
    if isinstance(entry.get("auto"), dict):
        entry = {**entry, "auto": {**entry["auto"], "asks": int(entry["auto"].get("asks") or 0) + 1}}
    if approved:
        entry = {**entry, "let_in": [*[k for k in entry.get("let_in") or [] if k != approved], approved][-LET_IN:]}
    station.slots.put(slot, entry)


def _is_somebodys(station: Station, slot: str) -> None:
    entry = station.slots.get(slot) if slot else None
    if entry is not None and "auto" in entry:
        station.slots.put(slot, {k: v for k, v in entry.items() if k != "auto"})


def end_started(station: Station, participant: str, stamp: str, why: str, *, joined: str = "") -> dict[str, Any]:
    """End the agent of one slot, IF THIS STATION STARTED IT BY ITSELF and it is still that one (`stamp`).

    What a person started, attached or started again is not touched, whoever asks. The slot, its member and its listener
    stay: the next goal for it starts it again. The window is closed through the backend, which looks whose it is."""
    from .terminal_backend import WindowIdentity
    with station._acting:
        entry = station.slots.find_participant(participant)
        if entry is None or not isinstance(entry.get("auto"), dict) or not stamp or entry.get("stamp") != stamp:
            raise StationRefused("that agent was not started by itself, or is another by now", "not_started")
        slot = entry["slot"]
        with station._state_lock:
            if slot in station._inflight:
                raise StationRefused("that slot is being started", "busy")
        if station.slots.alive(entry):
            own = _backend_of(station, entry.get("window"), station.backend())
            if not getattr(own, "automation", False) or not isinstance(entry.get("window"), dict):
                raise StationRefused("its window cannot be reached from here", "no_terminal")
            closed = own.close(WindowIdentity.from_dict(entry["window"]))
            until = time.monotonic() + CLOSE_WAIT
            while station.slots.alive(entry) and time.monotonic() < until:
                time.sleep(0.05)
            if station.slots.alive(entry):
                raise StationRefused(f"it still runs ({str(closed.reason)[:120]})", "still_running")
        detail = f"slot {slot} was started {'at your key' if entry['auto'].get('key') else 'by itself'} for goal {entry['auto'].get('goal') or '?'} and ended: {why[:80] or 'it was over'}"
        station.slots.put(slot, {**{k: v for k, v in entry.items() if k not in ("auto", "class")}, "state": "exited",
                                 "detail": detail, "ended": round(time.time(), 3),
                                 # WHO JOINED, for NEEDS YOU: the person goes on with it, and nothing else says how.
                                 **({"joined": joined[:64], "was_for": str(entry["auto"].get("goal") or "")} if joined else {})})
    return {"state": "exited", "slot": slot, "detail": detail}


def _wake_plan(station: Station, op: dict[str, Any], progress: dict[str, Any], issuer: str = "") -> dict[str, Any]:
    from .. import team_settings
    participant = op["target"]["participant"]
    entry = station.slots.find_participant(participant)
    if entry is None:
        # The hub's «same machine» is a routing check on a self-reported id;
        # a participant this station never started or adopted is not here.
        raise _Outcome("unavailable", "stale_target",
                       "that participant has no slot on this machine's station")
    progress["slot"] = entry["slot"]
    if _a_guests(station, issuer) \
            and issuer != participant and (isinstance(entry.get("auto"), dict) or not station.slots.alive(entry)):
        # AN AGENT HERE THAT NOBODY OF OURS HAD LAUNCHED asks for another: no person of this machine did. One of ours, or
        # `s` in the dashboard, starts it; and one that was started by itself is not that agent's to keep.
        raise _Outcome("needs_local_action", "denied", f"whoever asks for {entry['slot']} was not started here by this machine's own side")
    approved = None
    if _by_key(op):
        if why := _no_key(station, entry):
            raise _Outcome("needs_local_action", "denied", f"nothing is given by the key now: {why}"[:200])
        approved = _approved_goal(entry, station.session_id, op["body"])
    if station.slots.alive(entry):
        # The brief travels as a direct message that this participant's OWN
        # listener turns into a wake. A running CLI with a stopped listener
        # would be told nothing: say so, rather than «delivered».
        if not _listener_running(entry.get("home", ""), station.session_id):
            raise _Outcome("unavailable", "other",
                           f"{entry['slot']} is running but its listener is stopped: start it "
                           f"(`collab daemon start` under its home), then retry the same request "
                           f"with --request {op['op_id']}")
        return {"approved": approved, "immediate": {
            "state": "joined", "participant_id": participant, "slot": entry["slot"], "name": entry.get("name", ""),
            "detail": "running, and has that goal now" if approved else "running; the brief arrives as a direct message"}}
    team, profiles = _settings()
    slot = next((s for s in team if s["slot"] == entry["slot"]), None) or {
        "slot": entry["slot"], "agent": entry.get("agent", ""), "launch": "on_demand"}
    by_itself = _by_itself(op, issuer)
    if by_itself:
        code, why = _automatic(station, entry, str(op["body"]["goal_id"]))
        if code:
            raise _Outcome("failed" if code in ("turn", "limit") else "needs_local_action",
                           "capacity" if code in ("turn", "limit") else "denied", f"not started by itself: {why}")
    if entry.get("started_by") != "station" or team_settings.launch_of(slot) in ("attach", "disabled"):
        raise _Outcome("needs_local_action", "", f"{entry['slot']} is stopped and is yours to start")
    try:
        unattended = team_settings.profile_for(slot, profiles).get("unattended_start") is True
    except KeyError:
        unattended = False
    if not unattended:
        raise _Outcome("needs_local_action", "",
                       f"{entry['slot']} is stopped and its profile does not allow an unattended start")
    if not entry.get("home"):
        raise _Outcome("unavailable", "stale_target", "the slot's participant state is gone")
    return {**_resolve(station, slot), "start_daemon": True,
            **({"auto": {"goal": str(op["body"].get("goal_id") or ""), "at": round(time.time(), 3)}} if by_itself else {}),
            # BY A PERSON'S KEY, for one goal: ended like the others and open to that goal alone, and not the one at a time.
            **({"auto": {"goal": op["body"]["goal_id"], "at": round(time.time(), 3), "key": True},
                "let_in": [approved]} if approved else {})}


def _station_home(home: str) -> bool:
    """Whether `home` is a state home the STATION made — the second lock on a signal.

    The home comes from the slot record or a receipt, both the station's own
    files; a signal still deserves a check that does not trust them. A
    station-made home is `<state>/repositories/<repo>/agents/station-<key>/.collab`:
    its parent is named `config.STATION_AGENTS…` and it resolves under this
    user's state root. Anything else is never signalled.
    """
    from ..config import STATION_AGENTS, state_root
    if not home:
        return False
    try:
        resolved = Path(home).resolve()
        relative = resolved.relative_to((state_root() / "repositories").resolve())
    except (OSError, ValueError, RuntimeError):
        return False
    parts = relative.parts
    # The RESOLVED path for every test (review S4): a symlinked name that
    # looks like `station-…` and resolves elsewhere is not a station home.
    return (resolved.parent.name.startswith(STATION_AGENTS) and len(parts) == 4
            and parts[1] == "agents" and parts[2].startswith(STATION_AGENTS))


def _listener_pid(home: str, session_id: str) -> int | None:
    """The pid of the participant daemon running for `home`, verified, or None.

    Every check must PASS; any that cannot be made means «not verified»:
    * the home is one the station made (`_station_home`);
    * the pid comes from that home's own session pid file, as a `Stamp`
      (start time and boot: a reused pid is not this process), and is alive;
    * its argv names `collab.daemon_main`;
    * its environment is READABLE and its COLLAB_HOME is this home. An
      environment that cannot be read is not a match: it is unverified, and
      an unverified process is never signalled.
    """
    from .daemon_files import DaemonPaths
    from .exclusive import argv as process_argv
    from .exclusive import environ, parse_stamp
    from ..process_reads import Unread
    if not _station_home(home):
        return None
    resolved = Path(home).resolve()
    try:
        # Through the resolved home (review S4), so the pid file read is the
        # one under the directory that was checked.
        text = DaemonPaths(resolved / "sessions" / session_id).pid.read_text()
    except OSError:
        return None
    stamp = parse_stamp(text)
    if not stamp or not stamp.alive():
        return None
    try:
        words, seen = process_argv(stamp.pid), environ(stamp.pid)
    except Unread:
        return None                       # it does not say what it is: not verified
    # THIS session's daemon (review S2): `daemon_main` takes the session id as
    # its argument, so a pid file under sessions/<A>/ naming a live daemon of
    # session B in the same home is not A's listener.
    if "collab.daemon_main" not in " ".join(words) or session_id not in words:
        return None
    if not seen or seen.get("COLLAB_HOME") not in (str(home), str(resolved)):
        return None
    return stamp.pid


def _listener_running(home: str, session_id: str) -> bool:
    """For the wake check (8c): is there a listener for this home at all.

    Asked of the pid file and liveness only — no signal follows from it, so
    the stricter checks of `_listener_pid` do not apply.
    """
    from .daemon_files import DaemonPaths
    from .exclusive import parse_stamp
    if not home:
        return False
    try:
        text = DaemonPaths(Path(home) / "sessions" / session_id).pid.read_text()
    except OSError:
        return False
    stamp = parse_stamp(text)
    return bool(stamp) and stamp.alive()


def _stop_listener(home: str, session_id: str) -> bool | None:
    """Stop the verified listener of a station-made home.

    None: there was nothing verified to stop. True: it was signalled and is
    GONE. False: it was signalled and is still there — the signal was refused
    (PermissionError) or it outlived `CLOSE_WAIT` — which the caller reports.
    """
    import signal as signals
    pid = _listener_pid(home, session_id)
    if pid is None:
        return None
    # A PIDFD WHERE THERE IS ONE (review S3). Between verifying the process
    # and signalling it, the process could exit and its number be given to
    # another: `os.kill(pid)` would then signal a stranger. A pidfd opened on
    # the verified process refers to THAT process for as long as it is held,
    # so the window shrinks to «verified, then the descriptor opened» — and is
    # closed by verifying once more after opening it. Elsewhere, the old path:
    # the window there is the few microseconds between the last check and the
    # kill, on a pid whose start time and boot were just confirmed.
    pidfd = None
    if hasattr(os, "pidfd_open") and hasattr(signals, "pidfd_send_signal"):
        try:
            pidfd = os.pidfd_open(pid)
        except ProcessLookupError:
            return True                   # gone since it was verified: nothing to stop
        except OSError:
            pidfd = None
        if pidfd is not None and _listener_pid(home, session_id) != pid:
            os.close(pidfd)
            return None
    try:
        if pidfd is not None:
            signals.pidfd_send_signal(pidfd, signals.SIGTERM)
        else:
            os.kill(pid, signals.SIGTERM)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    finally:
        if pidfd is not None:
            os.close(pidfd)
    deadline = time.monotonic() + CLOSE_WAIT
    while _listener_pid(home, session_id) == pid and time.monotonic() < deadline:
        time.sleep(0.05)
    return _listener_pid(home, session_id) != pid


def _arm_if_nobody_did(station: Station, slot: str) -> None:
    """The last step of a launch, for an agent found running after a crash: it may be the one that was cut off. Called
    joined without it, it had no thread that a goal could be typed into for as long as it ran.

    WHAT IT ARRANGED ITSELF SINCE STAYS: armed only where nothing is, or where it is a pane whose process is gone.
    Never raises: it runs, whatever becomes of this."""
    from .. import wake
    from ..config import SessionProfile
    from . import thread_binding
    from .daemon_files import DaemonPaths
    from .terminal_backend import WindowIdentity
    try:
        entry = station.slots.get(slot) or {}
        profile = SessionProfile.load_from(Path(entry["home"]) / "sessions" / station.session_id)
        if profile is None:
            return
        if command := list(wake.read_config(DaemonPaths(profile.dir).root).command or ()):
            armed = thread_binding.decode(command)          # raises for what is no thread: its own arrangement
            if armed["adapter"] != "tmux-pane" or thread_binding._alive(thread_binding._pins(armed)):
                return
        _arm_wake(station, profile, WindowIdentity.from_dict(entry["window"]))
    except Exception as exc:                                  # noqa: BLE001
        logger.warning("the wake of %s was not armed after a restart (%s)", slot, type(exc).__name__)


def stop_orphan_listeners(station: Station, *, slots: set[str] | None = None) -> tuple[list[str], list[str]]:
    """Stop listeners of station-made homes whose slot is KNOWN to have no agent.

    `slots` limits it to those slots (at station start: only the slots whose
    launch reconciliation resolved as «the window never opened» or «its pane
    is dead»). Returns (stopped, not_stopped). A slot whose agent is running,
    or whose launch is in flight here, is never touched.
    """
    stopped, left = [], []
    with station._state_lock:
        inflight = set(station._inflight)
    homes: dict[str, str] = {}
    for slot, entry in station.slots.all().items():
        if (entry.get("started_by") == "station" and entry.get("home") and slot not in inflight
                and not station.slots.alive(entry)):
            homes[slot] = entry["home"]
    with contextlib.suppress(Exception):
        for entry in station.journal._in("uncertain", "failed"):
            receipt = entry.receipt or {}
            slot, home = receipt.get("slot"), receipt.get("home")
            current = station.slots.get(slot) if slot else None
            if slot and home and slot not in inflight and not (current and station.slots.alive(current)):
                homes.setdefault(slot, home)
    for slot, home in homes.items():
        if slots is not None and slot not in slots:
            continue
        outcome = _stop_listener(home, station.session_id)
        if outcome is True:
            stopped.append(slot)
        elif outcome is False:
            left.append(slot)
    return stopped, left


def listeners_left(station: Station, *, settled: set[str]) -> list[str]:
    """Uncertain launches whose listener runs and whose agent could not be
    SEEN either way — no drivable terminal, or a pane running but never
    stamped. Left alone, and named in status for a person to look at."""
    out = []
    with contextlib.suppress(Exception):
        for entry in station.journal.uncertain():
            receipt = entry.receipt or {}
            slot, home = receipt.get("slot"), receipt.get("home")
            current = station.slots.get(slot) if slot else None
            if (slot and slot not in settled and not (current and station.slots.alive(current))
                    and _listener_running(home or (current or {}).get("home", ""), station.session_id)):
                out.append(slot)
    return sorted(set(out))


def reconcile_uncertain(station: Station) -> list[dict[str, Any]]:
    """Settle uncertain launches against the terminal's marks and the stamp.

    A pane marked for the slot, running, with a live stamp: the launch
    happened — acknowledged. No pane for the slot at all: the window never
    opened — failed, so a new attempt is safe. Anything in between (a pending
    placeholder, a dead pane, a pane never stamped) stays uncertain for a
    person to look at. Nothing is ever relaunched from here.
    """
    backend = station.backend()
    if not getattr(backend, "automation", False):
        return []
    from .exclusive import decode
    marked = backend.marked()
    settled = []
    for entry in station.journal.uncertain():
        slot = (entry.receipt or {}).get("slot")
        if not slot:
            continue
        where = (entry.receipt or {}).get("socket", "")
        if where != getattr(backend, "socket", "") or (entry.receipt or {}).get(
                "backend", backend.name) != backend.name:
            # Opened on another terminal server (or one the receipt does not
            # name): this server's panes prove nothing about it either way.
            continue
        panes = [m for m in marked if m.session == station.session_id and m.slot == slot]
        if not panes:
            station.journal.resolve(entry.op_id, "failed",
                                    receipt={**entry.receipt, "state": "failed", "class": "other",
                                             "detail": "the window never opened"})
            current = station.slots.get(slot) or {}
            if current.get("op_id") == entry.op_id and not station.slots.alive(current):
                station.slots.put(slot, {**current, "state": "failed", "class": "other",
                                         "detail": "the window never opened"})
            settled.append({"op_id": entry.op_id, "outcome": "failed", "slot": slot})
            continue
        if all(m.dead for m in panes):
            # Every pane marked for the slot is dead (kept by remain-on-exit):
            # the agent ran and is gone. As certain as «never opened».
            station.journal.resolve(entry.op_id, "failed",
                                    receipt={**entry.receipt, "state": "failed", "class": "other",
                                             "detail": "its pane is dead"})
            current = station.slots.get(slot) or {}
            if current.get("op_id") == entry.op_id and not station.slots.alive(current):
                # THE SLOT TOO, as above: left `uncertain` it had the one place of `_automatic`, after a restart as well.
                station.slots.put(slot, {**current, "state": "failed", "class": "other", "detail": "its pane is dead"})
            settled.append({"op_id": entry.op_id, "outcome": "failed", "slot": slot})
            continue
        live = [m for m in panes if m.state == "running" and not m.dead and m.stamp
                and decode(m.stamp).alive()]
        if len(panes) == 1 and live:
            pane = live[0]
            station.journal.resolve(entry.op_id, "acknowledged",
                                    receipt={**entry.receipt, "state": "joined",
                                             "detail": "found running after a restart"})
            # ADOPTED into its slot: the pane's own stamp is the record now,
            # so the slot reads running and its listener is not an orphan.
            current = station.slots.get(slot) or {}
            station.slots.put(slot, {**current, "state": "joined", "stamp": pane.stamp,
                                     "op_id": entry.op_id, "started_by": "station",
                                     "home": current.get("home") or entry.receipt.get("home", ""),
                                     "window": {"backend": backend.name, "slot": slot,
                                                "session": station.session_id,
                                                "socket": getattr(backend, "socket", ""),
                                                "window": pane.window, "pane": pane.pane,
                                                "pid": pane.pid, "stamp": pane.stamp}})
            _arm_if_nobody_did(station, slot)
            settled.append({"op_id": entry.op_id, "outcome": "acknowledged", "slot": slot})
    return settled


def reap_owned(station: Station) -> tuple[list[str], list[str]]:
    """Close the windows and stop the daemons this station started — only those.

    Returns (reaped, orphaned). Each window is closed through the backend,
    which re-verifies its identity first; an attached agent is never touched.
    A slot whose agent is still running and whose window could not be closed
    — no terminal handed over, a close the backend refused — is NOT forgotten:
    it stays, marked `orphaned`, so the next launch finds it running rather
    than starting a second one beside it.
    """
    from .terminal_backend import WindowIdentity
    backend = station.backend()
    reaped, orphaned = [], []
    for slot, entry in station.slots.all().items():
        if entry.get("started_by") != "station":
            continue
        window = entry.get("window")
        own, why = _backend_of(station, window, backend), ""
        if isinstance(window, dict) and getattr(own, "automation", False):
            # Closing a pane signals its process; the process's exit follows
            # by a few milliseconds. Waited for, bounded, before judging it.
            # ASKED AGAIN IN THAT TIME WHERE IT DID NOT CLOSE. Asked once, a terminal that was slow to answer left the
            # agent running, and the reason was thrown away. Each time it looks anew whose pane that is.
            deadline, closed, again = time.monotonic() + CLOSE_WAIT, False, 0.0
            while True:
                if not closed and time.monotonic() >= again:
                    try:
                        outcome = own.close(WindowIdentity.from_dict(window))
                        closed, why = bool(outcome), "" if outcome else str(outcome.reason)
                    except Exception as exc:                  # noqa: BLE001 – kept, and said if it does not close
                        why = str(exc) or type(exc).__name__
                    again = time.monotonic() + 0.5
                if not station.slots.alive(entry) or time.monotonic() >= deadline:
                    break
                time.sleep(0.05)
        if station.slots.alive(entry):
            station.slots.put(slot, {**entry, "state": "orphaned",
                                     "detail": "stop could not close its window; it is still running" + (f" ({why[:160]})" if why else "")})
            orphaned.append(slot)
            continue
        if entry.get("home"):
            # By its verified pid file, not its profile: a listener a crash
            # left mid-enrolment may have no profile.json to name it by.
            with contextlib.suppress(Exception):
                _stop_listener(entry["home"], station.session_id)
        station.slots.remove(slot)
        reaped.append(slot)
    with contextlib.suppress(Exception):
        for entry in station.journal.uncertain():
            receipt = entry.receipt or {}
            if receipt.get("home") and receipt.get("slot") not in station.slots.all():
                _stop_listener(receipt["home"], station.session_id)
    return reaped, orphaned


def _backend_of(station: Station, window: Any, current: Any) -> Any:
    """The backend for the server a slot's window was opened on.

    Each slot remembers its own: a later terminal handed over for new launches
    must not be the one its old windows are closed through.
    """
    if not isinstance(window, dict) or window.get("backend") != "tmux" or not window.get("socket"):
        return current
    if getattr(current, "socket", None) == window["socket"]:
        return current
    try:
        from .tmux_backend import TmuxBackend
        own = TmuxBackend(window["socket"], session=station.session_id)
        return current if own.unsupported() else own
    except Exception:                                         # noqa: BLE001
        return current


def main(session_id: str) -> int:
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger().setLevel(logging.WARNING)
    station = Station(session_id)
    # station.log WAS UNCAPPED: the station's `logging` went to stderr — the
    # file handed over at spawn — and every launch appends the join's output
    # (up to `OUTPUT_CAP`) to it, for the station's whole life, with no watcher
    # over it. Its own records now go through the write-time cap, as the
    # daemon's and the hub's do; the watcher is the net for the join output
    # and a crash's traceback, which write the file directly. A log that cannot
    # be capped is a smaller failure than a station that does not start.
    from .. import logcap
    path = station.dir / "station.log"
    root = logging.getLogger()
    with contextlib.suppress(Exception):
        for handler in list(root.handlers):
            if type(handler) is logging.StreamHandler:
                capped = logcap.capped_handler(path)
                capped.setLevel(handler.level)
                capped.setFormatter(handler.formatter)
                root.addHandler(capped)
                root.removeHandler(handler)
    watcher = logcap.watch(path)
    try:
        return station.run()
    finally:
        if watcher is not None:
            watcher.stop()
