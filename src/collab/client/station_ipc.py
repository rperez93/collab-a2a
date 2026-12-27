"""Local control of the station: one private socket, one JSON line each way.

The station (`collab.client.station`, run by `python -m collab.station_main`)
is the one process per OS user, machine and session that may start an agent
CLI for a team slot. Everything that asks it to act comes through here, so this
file is where «who may ask» is decided, and the answer is: only this OS user,
on this machine, through a socket nobody else can reach.

THREE LOCKS ON ONE DOOR, each for a different way in:

* The station's directory lives beside the machine's private peer registry
  (`peers`, `routes.private_records`) and is created 0700, then CHECKED: it
  must be a real directory, not a symlink, owned by us, with no group or other
  bits. A directory somebody else made, or one we cannot make private, is
  refused rather than used — a socket in a directory another user can write is
  a socket they can replace.
* The socket file is 0600 inside it.
* Every connection's PEER is asked who it is (`SO_PEERCRED`): a uid that is
  not ours is closed before a byte is read. The client asks the same of the
  server, so a stale path that something else has bound is not believed.
  Where the platform has no peer credentials, the private directory is the
  whole of the check, and `PEER_CHECK` says so.

BOUNDED IN THREE WAYS, by the repository's rule for anything read from a peer:
one request line (`MAX_REQUEST`, 16 KiB, the size of an operation), one reply
(`MAX_REPLY`), and the whole exchange's ELAPSED time (`EXCHANGE_DEADLINE`),
enforced by a socket timeout set to whatever is left of it before every read —
so a peer that sends nothing, or one byte a second, is cut off on time rather
than holding a thread. The server also caps concurrent connections.

The protocol is deliberately small. A request is
`{"v": 1, "op": NAME, "session": ID, ...}`; a reply is `{"ok": true, "result":
…}` or `{"ok": false, "error": CLASS, "detail": TEXT}`. Unknown fields are
ignored, unknown ops refused.
"""
from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import socket
import stat
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .. import own_python

PROTOCOL = 1

#: One request line. An operation is at most `orchestration_schema.MAX_OP_BYTES`
#: (16 KiB) encoded; the envelope around it is small, and nothing else a client
#: sends comes close. A line past this is refused, never buffered.
MAX_REQUEST = 16_384 + 1_024

#: One reply line. `status` lists slots; at 32 slots of a few hundred bytes it
#: stays under 16 KiB, and 64 KiB leaves room without letting a broken station
#: hand a client megabytes to hold.
MAX_REPLY = 65_536

#: How long one exchange may take, from connect to the last byte, including
#: the silence before the first. The station answers from memory and its own
#: journal; five seconds is generous for that and short enough that a client
#: stuck behind a hung station gives up while a person is still watching.
EXCHANGE_DEADLINE = 5.0

#: Connections the server serves at once. A local client asks one question and
#: leaves; sixteen is far past real use, and a flood of connections then costs
#: sixteen threads rather than one per connection.
MAX_CONNECTIONS = 16

#: How long `ensure` waits for a station it started to answer. Python's start
#: and the imports are about a second on a cold disk; this is several times that.
START_WAIT = 15.0

#: Linux names the longest socket path 108 bytes, macOS 104; past a safe margin
#: under both, the socket moves to a short private runtime directory (see
#: `socket_path`) rather than failing to bind.
MAX_SOCKET_PATH = 100

_SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")

#: Whether the kernel can tell us who is on the other end of a socket.
PEER_CHECK = hasattr(socket, "SO_PEERCRED")


class StationError(RuntimeError):
    """The station could not be reached or refused; `kind` says which way."""

    def __init__(self, message: str, kind: str = "error") -> None:
        super().__init__(message)
        self.kind = kind


class StationNotRunning(StationError):
    """`StationClient.connect` found no live station for that session. It
    never starts one: callers that only want to LOOK (the launcher's preview)
    must not cause one to exist."""

    def __init__(self, session_id: str) -> None:
        super().__init__(f"no station is running for session {session_id}", "not_running")


class StationRefused(StationError):
    """The station answered, and the answer was no."""


# --- where it lives -----------------------------------------------------------------

def check_session_id(session_id: str) -> str:
    """A session id safe to use as a directory name, or ValueError."""
    if not isinstance(session_id, str) or not _SESSION.match(session_id):
        raise ValueError("invalid session id")
    return session_id


def private_dir(path: Path) -> Path:
    """Create `path` 0700 if absent, and refuse it unless it is ours alone.

    Checked with `lstat`, so a symlink planted in its place is refused rather
    than followed. A directory we own with loose bits is tightened; one we do
    not own cannot be, and is refused.
    """
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode):
        raise StationError(f"{path} is not a directory", "unsafe_directory")
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        raise StationError(f"{path} belongs to another user", "wrong_owner")
    if info.st_mode & 0o077:
        os.chmod(path, 0o700)
        if os.lstat(path).st_mode & 0o077:
            raise StationError(f"{path} cannot be made private", "unsafe_directory")
    return path


def stations_root() -> Path:
    """Beside the machine's private peer registry, under the global config."""
    from ..config import global_config_path
    return global_config_path().parent / "stations"


def station_dir(session_id: str, *, create: bool = True) -> Path:
    """This user's station directory for one session, private and checked."""
    path = stations_root() / check_session_id(session_id)
    if create:
        private_dir(stations_root())
        private_dir(path)
    return path


#: The longest runtime directory used for a socket: the name added to it is 33
#: bytes («/st-» and 24 hex digits and «.sock»). It was counted as 28, and with a
#: runtime directory of 61 to 64 bytes the socket's path was up to 104, which is one
#: more than macOS binds.
_RUNTIME_MAX = MAX_SOCKET_PATH - 33


def _runtime_dir() -> Path:
    """A short private directory for sockets whose natural path is too long.

    `XDG_RUNTIME_DIR` when it is set and itself short enough, else
    `/tmp/collab-<uid>` — created 0700 and checked like every other directory
    here, so another user who made it first is refused, not trusted.
    """
    uid = os.getuid() if hasattr(os, "getuid") else 0
    base = os.environ.get("XDG_RUNTIME_DIR") or ""
    if base and Path(base).is_absolute() and len(os.fsencode(base)) + 7 <= _RUNTIME_MAX:
        with contextlib.suppress(StationError, OSError):
            return private_dir(Path(base) / "collab")
    return private_dir(Path("/tmp") / f"collab-{uid}")


def socket_path(session_id: str, *, create: bool = True) -> Path:
    """Where the station listens: in its directory, or a short private one.

    `AF_UNIX` paths have a hard length limit, and a state directory under a
    long home or a test's temporary directory passes it. Rather than fail to
    bind, such a station listens in a short private runtime directory under a
    name derived from its real directory, so two sessions never collide and
    the client derives the same path without being told.
    """
    directory = station_dir(session_id, create=create)
    natural = directory / "station.sock"
    if len(os.fsencode(str(natural))) <= MAX_SOCKET_PATH:
        return natural
    digest = hashlib.sha256(os.fsencode(str(directory))).hexdigest()[:24]
    if not create:
        uid = os.getuid() if hasattr(os, "getuid") else 0
        base = os.environ.get("XDG_RUNTIME_DIR") or ""
        for candidate in ((Path(base) / "collab") if base and Path(base).is_absolute()
                          and len(os.fsencode(base)) + 7 <= _RUNTIME_MAX else None,
                          Path("/tmp") / f"collab-{uid}"):
            if candidate is not None and (candidate / f"st-{digest}.sock").exists():
                return candidate / f"st-{digest}.sock"
        return Path("/tmp") / f"collab-{uid}" / f"st-{digest}.sock"
    return _runtime_dir() / f"st-{digest}.sock"


def record_path(session_id: str, *, create: bool = True) -> Path:
    return station_dir(session_id, create=create) / "station.json"


def read_record(session_id: str) -> dict[str, Any]:
    """The station's own record of itself (pid, stamp, socket), or {}. Bounded.

    A READ: it creates nothing. `workspace.find` asks this for every session
    it lists, dead ones included, and must leave no directory behind.
    """
    try:
        path = record_path(session_id, create=False)
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as fh:
            info = os.fstat(fh.fileno())
            if hasattr(os, "getuid") and info.st_uid != os.getuid():
                return {}
            raw = fh.read(MAX_REQUEST + 1)
        if len(raw) > MAX_REQUEST:
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, StationError):
        return {}


# --- the wire -----------------------------------------------------------------------

def peer_uid(sock: socket.socket) -> int | None:
    """The uid on the other end, or None where the platform cannot say."""
    if not PEER_CHECK:
        return None
    raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    _pid, uid, _gid = struct.unpack("3i", raw)
    return uid


def _same_user(sock: socket.socket) -> bool:
    uid = peer_uid(sock)
    return uid is None or not hasattr(os, "getuid") or uid == os.getuid()


def read_line(sock: socket.socket, limit: int, deadline: float) -> bytes:
    """One newline-terminated record, within `limit` bytes and by `deadline`.

    The deadline is enforced even while nothing arrives: every read waits at
    most what is left of it. Over the limit, or past the deadline, raises —
    nothing partial is returned as if it were whole.
    """
    buffer = bytearray()
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise StationError("the exchange took too long", "timeout")
        sock.settimeout(left)
        try:
            chunk = sock.recv(min(4096, limit + 1 - len(buffer)))
        except socket.timeout as exc:
            raise StationError("the exchange took too long", "timeout") from exc
        except OSError as exc:
            # A reset is a busy station refusing us (its connection cap) or
            # one going away: either way not an answer, and never a raw
            # OSError for a caller that only knows StationError.
            raise StationError(f"the station dropped the connection ({type(exc).__name__})",
                               "unavailable") from exc
        if not chunk:
            raise StationError("the other end closed before a whole line", "closed")
        newline = chunk.find(b"\n")
        if newline >= 0:
            buffer += chunk[:newline]
            if len(buffer) > limit:
                raise StationError("the line is too long", "too_large")
            return bytes(buffer)
        buffer += chunk
        if len(buffer) > limit:
            raise StationError("the line is too long", "too_large")


def send_line(sock: socket.socket, value: dict[str, Any], limit: int, deadline: float) -> None:
    data = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
    if len(data) > limit + 1:
        raise StationError("the message is too long", "too_large")
    left = deadline - time.monotonic()
    if left <= 0:
        raise StationError("the exchange took too long", "timeout")
    sock.settimeout(left)
    try:
        sock.sendall(data)
    except socket.timeout as exc:
        raise StationError("the exchange took too long", "timeout") from exc
    except OSError as exc:
        raise StationError(f"the other end dropped the connection ({type(exc).__name__})",
                           "unavailable") from exc


# --- the server ---------------------------------------------------------------------

Handler = Callable[[dict[str, Any]], dict[str, Any]]


class StationServer:
    """The station's listening socket, served on threads, bounded throughout.

    `handler(request) -> result` runs on a connection thread and returns the
    result object; raising `StationRefused` answers `ok: false` with its kind,
    anything else answers `internal` without its text (which could carry a
    path or a peer's input back out).
    """

    def __init__(self, session_id: str, handler: Handler) -> None:
        self.session_id = check_session_id(session_id)
        self.handler = handler
        self.path = socket_path(session_id)
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self._closing = threading.Event()
        #: Connections being served, and their threads: `close` ends them.
        self._live: dict[socket.socket, threading.Thread] = {}
        self._live_lock = threading.Lock()
        #: Connections refused, by why: the counts a resource test reads.
        self.refused: dict[str, int] = {}

    def bind(self) -> None:
        """Take the socket path. Called only by the process holding the
        station lock, so a socket file left there is a dead station's."""
        with contextlib.suppress(FileNotFoundError):
            info = os.lstat(self.path)
            if not stat.S_ISSOCK(info.st_mode):
                raise StationError(f"{self.path} exists and is not a socket", "unsafe_directory")
            os.unlink(self.path)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            sock.bind(str(self.path))
        finally:
            os.umask(old)
        os.chmod(self.path, 0o600)
        sock.listen(MAX_CONNECTIONS)
        self._sock = sock

    def serve_in_background(self) -> None:
        self._thread = threading.Thread(target=self._accept_loop, daemon=True,
                                        name="collab-station-accept")
        self._thread.start()

    #: How long `close` waits for connection threads once their sockets are shut.
    #: A shut socket wakes a blocked read at once (measured well under 10 ms); a
    #: handler mid-request finishes its work and sends its answer. Past this the
    #: connection is cut; the threads are daemon threads and the process is going anyway.
    CLOSE_WAIT = 1.0

    def close(self) -> None:
        """Stop listening AND end every connection being served.

        Live connections used to be left to their own deadline: a client that
        connected and said nothing held its thread in the read for the whole
        `EXCHANGE_DEADLINE` (5 s) after the station was told to stop — seen
        as «collab thread(s) still running after the test: collab-station-conn»
        under load. Each live socket is now shut, which wakes its read at once.

        FOR READING ONLY, at first: the request that ends the station is itself
        being answered on one of them. Shut both ways, that answer was cut off
        and whoever asked was told that the station still ran – in seven of
        seven runs of `collab remote-launch off`, where nothing delays the end.
        """
        self._closing.set()
        sock, self._sock = self._sock, None
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                sock.close()
        with contextlib.suppress(OSError):
            os.unlink(self.path)
        with self._live_lock:
            live = list(self._live.items())
        for conn, _thread in live:
            with contextlib.suppress(OSError):
                conn.shutdown(socket.SHUT_RD)
        end = time.monotonic() + self.CLOSE_WAIT
        accept = self._thread
        if accept is not None and accept is not threading.current_thread():
            accept.join(max(0.0, end - time.monotonic()))
        for _conn, thread in live:
            if thread is not threading.current_thread():
                thread.join(max(0.0, end - time.monotonic()))
        for conn, thread in live:
            if thread.is_alive():                   # its peer does not read, or its handler is at work still
                with contextlib.suppress(OSError):
                    conn.shutdown(socket.SHUT_RDWR)

    def _count(self, why: str) -> None:
        self.refused[why] = self.refused.get(why, 0) + 1

    def _accept_loop(self) -> None:
        while not self._closing.is_set():
            sock = self._sock
            if sock is None:
                return
            try:
                conn, _ = sock.accept()
            except OSError:
                if self._closing.is_set():
                    return
                time.sleep(0.05)       # EMFILE and friends: do not spin
                continue
            if not self._slots.acquire(blocking=False):
                self._count("busy")
                with contextlib.suppress(OSError):
                    conn.close()
                continue
            thread = threading.Thread(target=self._serve, args=(conn,), daemon=True,
                                      name="collab-station-conn")
            with self._live_lock:
                if self._closing.is_set():
                    self._slots.release()
                    with contextlib.suppress(OSError):
                        conn.close()
                    return
                self._live[conn] = thread
            thread.start()

    def _serve(self, conn: socket.socket) -> None:
        deadline = time.monotonic() + EXCHANGE_DEADLINE
        try:
            if not _same_user(conn):
                self._count("wrong_user")
                return
            try:
                raw = read_line(conn, MAX_REQUEST, deadline)
                request = json.loads(raw)
                if not isinstance(request, dict):
                    raise ValueError
            except StationError as exc:
                self._count(exc.kind)
                return
            except ValueError:
                self._count("malformed")
                send_line(conn, {"ok": False, "error": "malformed", "detail": "not a JSON object"},
                          MAX_REPLY, deadline)
                return
            reply = self._answer(request)
            try:
                send_line(conn, reply, MAX_REPLY, deadline)
            except StationError as exc:
                if exc.kind != "too_large":
                    raise
                send_line(conn, {"ok": False, "error": "too_large",
                                 "detail": "the reply exceeded the protocol limit"},
                          MAX_REPLY, deadline)
        except (StationError, OSError):
            pass
        finally:
            with self._live_lock:
                self._live.pop(conn, None)
            with contextlib.suppress(OSError):
                conn.close()
            self._slots.release()

    def _answer(self, request: dict[str, Any]) -> dict[str, Any]:
        if request.get("v") != PROTOCOL:
            return {"ok": False, "error": "version", "detail": f"protocol {PROTOCOL} only"}
        if request.get("session") != self.session_id:
            return {"ok": False, "error": "wrong_session",
                    "detail": "this station serves another session"}
        try:
            return {"ok": True, "result": self.handler(request)}
        except StationRefused as exc:
            return {"ok": False, "error": exc.kind, "detail": str(exc)[:500]}
        except Exception as exc:                              # noqa: BLE001
            return {"ok": False, "error": "internal", "detail": type(exc).__name__}


# --- the client ---------------------------------------------------------------------

def _exchange(path: Path, request: dict[str, Any], *, deadline_s: float = EXCHANGE_DEADLINE) -> dict[str, Any]:
    """One request, one reply, bounded; the server must be this user."""
    deadline = time.monotonic() + deadline_s
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(max(0.01, deadline - time.monotonic()))
        try:
            sock.connect(str(path))
        except (FileNotFoundError, ConnectionRefusedError) as exc:
            raise StationError("no station is listening", "not_running") from exc
        except socket.timeout as exc:
            raise StationError("the station did not accept in time", "timeout") from exc
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ECONNREFUSED, errno.ENOTSOCK):
                raise StationError("no station is listening", "not_running") from exc
            raise StationError(f"cannot reach the station ({type(exc).__name__})", "unreachable") from exc
        try:
            if not _same_user(sock):
                raise StationError("the socket is served by another user", "wrong_user")
            send_line(sock, request, MAX_REQUEST, deadline)
            raw = read_line(sock, MAX_REPLY, deadline)
        except OSError as exc:
            # Whatever the socket says past connect is the station's state,
            # not the caller's problem: one exception family for every caller.
            raise StationError(f"the station dropped the connection ({type(exc).__name__})",
                               "unavailable") from exc
    finally:
        with contextlib.suppress(OSError):
            sock.close()
    try:
        reply = json.loads(raw)
    except ValueError as exc:
        raise StationError("the station answered with something that is not JSON", "malformed") from exc
    if not isinstance(reply, dict):
        raise StationError("the station answered with something that is not an object", "malformed")
    return reply


class StationClient:
    """A handle on this user's station for one session.

    `connect` attaches to a running one and never starts one; `ensure` starts
    it when absent and waits, bounded, until it answers. Two `ensure`s at once
    start one station: they serialise on a spawn lock, and the station itself
    holds a `DaemonLock` so a second process that got past both stands down.
    """

    def __init__(self, session_id: str) -> None:
        # Creates nothing: `connect` is a look, and a look leaves no directory.
        self.session_id = check_session_id(session_id)
        self.path = socket_path(session_id, create=False)

    # -- attach / start ---------------------------------------------------------

    @classmethod
    def connect(cls, session_id: str) -> StationClient:
        """Attach to a RUNNING station; raise `StationNotRunning` if there is none."""
        client = cls(session_id)
        try:
            client._call("ping", deadline_s=2.0)
        except StationError as exc:
            if exc.kind in ("not_running", "closed", "timeout", "unreachable"):
                raise StationNotRunning(session_id) from exc
            raise
        return client

    @classmethod
    def ensure(cls, session_id: str, *, terminal: dict[str, Any] | None = None,
               wait: float = START_WAIT, offers: bool = False) -> StationClient:
        """Start the station if absent, wait until it answers, hand it the terminal.

        `offers`: typed as `collab remote-launch`, the one command that puts a machine back on offer (`Station.set_terminal`).

        `terminal` is the context the CLI decided in the FOREGROUND
        (`terminal_context.decide(...).to_dict()`), or None for «no terminal
        automation». A detached station has no tty and must never decide it.
        """
        directory = station_dir(session_id)
        socket_path(session_id)             # the private runtime directory, when one is needed
        try:
            client = cls.connect(session_id)
        except StationNotRunning:
            client = None
        if client is None:
            import fcntl

            fd = os.open(directory / "spawn.lock", os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                try:
                    client = cls.connect(session_id)
                except StationNotRunning:
                    pid = spawn(session_id)
                    client = cls._wait_live(session_id, pid, wait)
            finally:
                os.close(fd)        # releases the flock
        if terminal is not None:
            client._call("set_terminal", terminal=terminal, **({"offers": True} if offers else {}))
        return client

    @classmethod
    def _wait_live(cls, session_id: str, pid: int, wait: float) -> StationClient:
        deadline = time.monotonic() + wait
        delay = 0.05
        while time.monotonic() < deadline:
            try:
                return cls.connect(session_id)
            except StationNotRunning:
                pass
            if not _pid_alive(pid):
                # It exited: another station won the lock (then connect will
                # find it), or it failed to start — its log says why.
                with contextlib.suppress(StationNotRunning):
                    return cls.connect(session_id)
                raise StationError("the station exited during start; see station.log in "
                                   f"{station_dir(session_id)}", "start_failed")
            time.sleep(delay)
            delay = min(0.5, delay * 1.5)
        raise StationError("the station did not answer in time", "start_timeout")

    # -- requests ---------------------------------------------------------------

    def _call(self, op: str, *, deadline_s: float = EXCHANGE_DEADLINE, **fields: Any) -> Any:
        reply = _exchange(self.path, {"v": PROTOCOL, "op": op, "session": self.session_id, **fields},
                          deadline_s=deadline_s)
        if reply.get("ok") is True:
            return reply.get("result")
        raise StationRefused(str(reply.get("detail") or "refused")[:500],
                             str(reply.get("error") or "refused")[:40])

    def ping(self) -> dict[str, Any]:
        return self._call("ping")

    def status(self, op_id: str = "") -> dict[str, Any]:
        """The whole station, or — with `op_id` — one request's CURRENT state,
        cheaply: `{"op_id", "state", "slot"?, "participant_id"?, "name"?,
        "class"?, "detail"?}`."""
        return self._call("status", op_id=op_id) if op_id else self._call("status")

    def execute(self, op: dict[str, Any], *, issuer_id: str,
                session_policy: dict[str, Any],
                hub_seq: int | None = None, remote: bool = False,
                route: dict[str, str] | None = None) -> dict[str, Any]:
        """`remote`: a member on another machine asked for it, and the station asks what this
        machine's owner allows (`remote_launch.admits`).

        `session_policy` is REQUIRED: `station_forward.session_policy(profile)`
        — the record, `{"legacy": true}`, or `{"unreadable": why}`. The station
        checks it with consent and local authority, narrowest winning (S2.9);
        a request without it is refused as unreadable (review P1)."""
        fields: dict[str, Any] = {"operation": op, "issuer_id": issuer_id,
                                  "session_policy": session_policy}
        if hub_seq is not None:
            # The hub's sequence number for the op: the trace's only edge
            # between this caller's records and the station's (G7.2).
            fields["hub_seq"] = hub_seq
        if remote:
            fields["remote"] = True
        if route is not None:               # a way in for ONE new agent; it holds an invite
            fields["route"] = route
        return self._call("execute", **fields)

    def adopt(self, slot: str, participant_id: str, stamp: str, *, name: str = "",
              agent: str = "") -> dict[str, Any]:
        """An already-running agent takes `slot`. `name` is the participant's
        display name, kept on the slot so a preview can show who holds it."""
        return self._call("adopt", slot=slot, participant_id=participant_id, stamp=stamp,
                          name=name, agent=agent)

    def stop(self) -> None:
        """End it AND CLOSE the agents it started."""
        self._call("stop")

    def end_unused(self, *, listeners: bool = False) -> dict[str, Any]:
        """End it unless an agent it started still runs: `{"state", "agents": [{"slot", "name"}], "unseen"?, "unread"?}`."""
        return self._call("end_unused", listeners=listeners)


def _pid_alive(pid: int) -> bool:
    try:
        finished, _status = os.waitpid(pid, os.WNOHANG)
        if finished == pid:
            return False            # our child, and reaped: gone
    except ChildProcessError:
        pass                        # not our child: ask the kernel instead
    from ..lockfile import process_alive
    return process_alive(pid)


def spawn(session_id: str) -> int:
    """Start `python -m collab.station_main <session>`, detached. Returns its pid.

    Detached like `onboard.spawn_daemon`: its own session, no stdin, output to
    its log, and the environment of the CLI that asked — minus every marker
    that names an agent thread or another identity, because the station is
    nobody's agent and the CLIs it starts must not inherit somebody else's.
    """
    directory = station_dir(session_id)
    env = scrubbed_environment(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    log = open(directory / "station.log", "ab", buffering=0)
    try:
        os.chmod(directory / "station.log", 0o600)
        argv, env = own_python.detached("-m", "collab.station_main", session_id, env=env, folder=directory)
        proc = subprocess.Popen(
            argv,
            stdout=log, stderr=log, stdin=subprocess.DEVNULL,
            start_new_session=True, env=env, cwd=str(directory))
    finally:
        log.close()
    return proc.pid


#: Variables that name an agent, its thread, or a collab identity. A station
#: started from inside one agent must not carry that agent's identity to the
#: CLIs it starts for OTHER slots (plan, M1 «Lifecycle and local control»).
IDENTITY_VARIABLES = (
    "CODEX_THREAD_ID", "CODEX_SESSION_ID", "CLAUDECODE", "CLAUDE_SESSION_ID",
    "CLAUDE_CODE_ENTRYPOINT", "GEMINI_CLI", "OPENCODE_CLIENT", "CURSOR_AGENT",
    "COPILOT_CLI", "COLLAB_AGENT_ID", "COLLAB_AGENT_KIND", "COLLAB_HOME", "COLLAB_OWNER",
    "COLLAB_SESSION", "COLLAB_WORKER", "COLLAB_WORKER_MODEL", "COLLAB_TOKEN",
)
IDENTITY_PREFIXES = ("ANTIGRAVITY_",)


def scrubbed_environment(env: dict[str, str]) -> dict[str, str]:
    """`env` without anything that names an agent, a thread or an identity."""
    return {k: v for k, v in env.items()
            if k not in IDENTITY_VARIABLES and not k.startswith(IDENTITY_PREFIXES)}
