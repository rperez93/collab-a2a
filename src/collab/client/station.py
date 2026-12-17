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

from . import station_ipc
from .exclusive import DaemonLock, stamp_for
from .station_ipc import StationRefused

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

    # -- lifecycle --------------------------------------------------------------

    def start(self) -> bool:
        """Take the lock, bind the socket, write the record. False: another has it."""
        if not self.lock.acquire():
            return False
        self.server = station_ipc.StationServer(self.session_id, self.handle)
        self.server.bind()
        self._write_record()
        self.server.serve_in_background()
        return True

    def run(self) -> int:
        """Serve until asked to stop. The main thread only waits."""
        if not self.start():
            return 0
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            with contextlib.suppress(ValueError, OSError):
                signal.signal(sig, lambda *_: self._stopping.set())
        try:
            self._stopping.wait()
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
            tmp.write_text(json.dumps({
                "session": self.session_id, "pid": os.getpid(), "stamp": self.stamp.encode(),
                "socket": str(self.server.path if self.server else ""),
                "started_at": self.started_at, "build": __version__,
                "lock_enforced": self.lock.enforced}) + "\n")
            tmp.chmod(0o600)
            tmp.replace(path)
        finally:
            discard(tmp)

    # -- requests ---------------------------------------------------------------

    def handle(self, request: dict[str, Any]) -> Any:
        op = request.get("op")
        if op == "ping":
            return {"state": "live", "pid": os.getpid(), "session": self.session_id}
        if op == "status":
            return self.status()
        if op == "set_terminal":
            terminal = request.get("terminal")
            if terminal is not None and not isinstance(terminal, dict):
                raise StationRefused("terminal must be an object or null", "invalid")
            with self._state_lock:
                self.terminal = terminal
            return {"terminal": terminal}
        if op == "stop":
            self._stopping.set()
            return {"state": "stopping"}
        if op in ("execute", "adopt"):
            raise StationRefused(f"{op} is not available in this build of the station",
                                 "unavailable")
        raise StationRefused(f"unknown request {str(op)[:40]!r}", "unknown_op")

    def status(self) -> dict[str, Any]:
        with self._state_lock:
            terminal = dict(self.terminal) if self.terminal else {}
        return {"state": "stopping" if self._stopping.is_set() else "live",
                "pid": os.getpid(), "session": self.session_id, "terminal": terminal,
                "slots": [], "uncertain": [],
                "refused_connections": dict(self.server.refused) if self.server else {}}


def main(session_id: str) -> int:
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger().setLevel(logging.WARNING)
    return Station(session_id).run()
