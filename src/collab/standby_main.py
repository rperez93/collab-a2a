"""The standby's address, kept open before it is needed: ``python -m collab.standby_main <session>`` (H6.4).

A planned handoff ends with the session's members finding its new host. They
can only be told where BEFORE the old one goes, and an address nobody has tried
is a guess: so the standby serves its own ahead of time, the host asks it from
outside (`server/replica_routes.py`), and members are told of it with an end
date (`routes.py`).

A REACHABLE ROUTE GRANTS NOTHING. This process has no session: it does not open
the copy, it answers two questions, and to everything else it says 503.

* `/compatibility`, as any collab does.
* `/standby?nonce=`: this machine's signing key, signing the nonce and the
  session. That is how the host knows the address leads to the machine its
  human approved.

WHY 503 AND NOT 404, and why `/identity` is refused too. A 404 is an answer: a
member that remembers a term takes one for a former host, and one from before
2.5.0 could take it for an older hub and send it its token
(`compatibility.HostProof`). An address that is not the session's hub yet must
never look like one.

It holds the port and, with a reserved domain, the tunnel that the hub will be
started on when this machine takes the session over – which it does itself
(`client/takeover.py`), woken by the host or finding out within `POLL` seconds,
and then gives way to that hub. It renews what it published
while it runs, and ends by itself once the hub says this machine is no longer
the standby.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any

from . import own_python
from . import succession
from .protocol import EXT_PREFIX

logger = logging.getLogger("collab.standby")

#: What the owner chose (`collab standby serve`), and what the process says of itself.
CHOSEN, RUNNING, LOCK = "serve.json", "serving.json", "serve.lock"

#: How long a published route holds, and how often a running one is renewed. A
#: day, so that a member away overnight still has it; four chances a day to
#: renew, so that one bad hour does not lose it.
HOLDS = 24 * 3600.0
RENEW = 6 * 3600.0
RETRY_FIRST, RETRY_MAX = 5.0, 300.0
TUNNEL_CHECK = 15.0

#: How often it asks whether the session is being handed over, unasked; and the
#: least time between two such questions. Anybody can wake it: a stranger's
#: wake costs one question to the hub in `WAKE_GAP` seconds, never more.
POLL = 60.0
WAKE_GAP = 2.0

#: Seconds for which an answer about this machine's own listener stands.
ASKED_AGAIN = 2.0

#: Connections at once, seconds one has for its whole exchange, and the longest
#: head. Anybody may knock.
MAX_CONNECTIONS = 128
EXCHANGE = 5.0
ACCEPTED = 16
MAX_HEAD = 8 * 1024

#: The hub's words for «this machine is not the standby»: nothing to serve for.
OVER = ("not_the_standby",)


def path(name: str) -> str:
    return f"{EXT_PREFIX}/standby{name}"


class Door:
    """What answers at the address: one question a connection, and out.

    NOT A WEB SERVER'S JOB. uvicorn stood here with a limit of 32 connections and
    none on how long one may say nothing: 32 silent strangers kept the host's
    own question out for as long as they stayed, and with it every handoff
    (review R9-5). Here a connection has `EXCHANGE` seconds for everything, and
    when `MAX_CONNECTIONS` are open the oldest makes room for the newest: being
    silent keeps nobody out. Thousands of new ones a second still can, for
    moments – the host's question is then one of them."""

    def __init__(self, session: str, key: tuple[str, str], woken: Any = None, unconnected: Any = None) -> None:
        self.session, self.key, self.woken, self.unconnected = session, key, woken, unconnected
        self.here: dict[Any, None] = {}         # open exchanges, oldest first
        self._loop: Any = None
        self._stop: Any = None
        self.closed = False

    def close(self) -> None:
        """From any thread, or a signal's handler."""
        self.closed = True
        loop = self._loop
        if loop is not None:
            with contextlib.suppress(RuntimeError):         # it ended in this moment
                loop.call_soon_threadsafe(self._stop.set)

    def run(self, listener: socket.socket) -> None:
        asyncio.run(self._run(listener))

    async def _run(self, listener: socket.socket) -> None:
        self._stop, self._loop = asyncio.Event(), asyncio.get_running_loop()
        # A head of 8 KiB, so that a stranger's costs no more than that.
        # `backlog` is also how many are accepted in one turn of the loop. One that
        # makes room is closed in the turn after: the count is held to within two
        # turns of accepting (170 sockets seen, of 900 at once).
        server = await asyncio.start_server(self._one, sock=listener, limit=MAX_HEAD, backlog=ACCEPTED)
        try:
            if not self.closed:
                await self._stop.wait()
        finally:
            self._loop = None
            server.close()
            for task in list(self.here):
                task.cancel()

    async def _one(self, reader: Any, writer: Any) -> None:
        me = asyncio.current_task()
        self.here[me] = None
        while len(self.here) > MAX_CONNECTIONS:
            # TAKEN OFF THE LIST HERE and not when it next runs: everybody who
            # came in the same turn ended the same oldest one, and 1,366 were
            # open where 128 is the number (review R9c-2).
            oldest = next(iter(self.here))
            del self.here[oldest]
            oldest.cancel()
        try:
            await asyncio.wait_for(self._exchange(reader, writer), EXCHANGE)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError,
                asyncio.CancelledError):
            pass
        finally:
            self.here.pop(me, None)
            # What was written goes out; a peer that does not read it is not waited for.
            if writer.transport.get_write_buffer_size():
                writer.transport.abort()
            else:
                writer.close()

    async def _exchange(self, reader: Any, writer: Any) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        line, _, headers = head.partition(b"\r\n")
        status, doc = self.answer(line, headers)
        body = json.dumps(doc).encode()
        writer.write(b"HTTP/1.1 %d %s\r\nContent-Type: application/json\r\nContent-Length: %d\r\n"
                     b"Cache-Control: no-store\r\n%sConnection: close\r\n\r\n" % (
                         status, b"OK" if status == 200 else b"Service Unavailable", len(body),
                         b"" if status == 200 else b"Retry-After: 30\r\n") + body)
        await writer.drain()

    def answer(self, line: bytes, headers: bytes = b"") -> tuple[int, dict[str, Any]]:
        from .compatibility import advertisement
        method, _, rest = line.partition(b" ")
        where, _, query = rest.partition(b" ")[0].partition(b"?")
        if method == b"GET" and where.endswith(f"{EXT_PREFIX}/compatibility".encode()):
            return 200, advertisement()
        nonce = succession.nonce_in(query) if method == b"GET" and where.endswith(path("").encode()) else ""
        if nonce and (other := _of_another_major(headers)):
            # A HOST OF ANOTHER MAJOR IS NOT TOLD THAT WE ARE ITS STANDBY. It asks
            # before it lets anything go, takes a «no» for an address that does not lead
            # here, and stays the host. Told yes, a released 2.x host froze its session for
            # a machine whose every later request it refuses.
            return 503, {"error": "incompatible", "detail": other}
        if nonce:
            if self.woken is not None and b"wake=1" in query:
                self.woken()
            return 200, {"session_id": self.session, "standby": True, "key": self.key[1],
                         "signature": succession.sign(self.key[0], "standby", {
                             "session": self.session, "nonce": nonce})}
        said = {"error": "standby", "detail": "this machine keeps a copy of a session and does not hold it"}
        if method == b"GET" and where.endswith(f"{EXT_PREFIX}/health".encode()) and self.unconnected is not None:
            # STILL 503, as everything here: an answer that looked like a hub's would be sent tokens. TO ANYBODY WHO ASKS,
            # so the one sentence and nothing of the session: not its id, not since when, not how far the copy goes.
            with contextlib.suppress(OSError, ValueError):
                if words := self.unconnected():
                    said["connection"] = words
        return 503, said


def _of_another_major(headers: bytes) -> str:
    """Why whoever sent these cannot be this standby's host, or "" – for one who does not say, too."""
    from .compatibility import PROTOCOL_HEADER, header_advertisement, incompatibility, other_major
    for line in headers.split(b"\r\n"):
        name, _, value = line.partition(b":")
        if name.strip().lower() == PROTOCOL_HEADER.lower().encode():
            said = header_advertisement({PROTOCOL_HEADER: value.strip().decode("latin-1")})
            return incompatibility(said, role="guest") if other_major(said) else ""
    return ""


#: How the answer of `another_major` begins, by which `handoff` tells it from an address that leads nowhere.
OTHER_MAJOR = "it runs "


def another_major(url: str, *, deadline: float = 5.0) -> str:
    """Why what answers at `url` can be no standby of this host's: its version. "" where it
    fits, and where nothing says it. Bounded and without a credential, as `ask` is."""
    from types import SimpleNamespace

    from .client.light_http import LightError, _get
    from .compatibility import PROTOCOL_MAJOR, other_major, spoken_by
    try:
        said = _get(SimpleNamespace(url=url, dir=None), f"{EXT_PREFIX}/compatibility", maximum=65536, token=None,
                    timeout=deadline, deadline=deadline)
    except LightError:
        return ""
    major = other_major(said)
    return (f"{OTHER_MAJOR}{spoken_by(major)} and this host {spoken_by(PROTOCOL_MAJOR)}, which do not work together; update both, or "
            "neither" if major else "")


def ask(url: str, session: str, key: str, *, deadline: float = 5.0, wake: bool = False) -> str:
    """"" when `url` leads to the machine that has `key`; otherwise why not.

    Blocking and bounded (`light_http`): 4 KiB, no redirect, no credential.
    `wake` has it look now whether the session is being handed to it."""
    from types import SimpleNamespace

    from .client.light_http import LightError, _get
    nonce, until = os.urandom(16).hex(), time.monotonic() + deadline
    # ITS VERSION FIRST. A standby of 2.x answers the question below as readily as one of
    # ours, and could never fetch the last round. INSIDE THE ONE DEADLINE: a second one, for an
    # address that accepts and is silent, was longer than the host's own command waits for its hub.
    if not wake and (why := another_major(url, deadline=deadline)):
        return why
    try:
        deadline = max(0.5, until - time.monotonic())
        said = _get(SimpleNamespace(url=url, dir=None), path(""), params={"nonce": nonce, **({"wake": 1} if wake else {})}, maximum=4096,
                    token=None, timeout=deadline, deadline=deadline)
    except LightError as exc:
        return "it does not answer as a standby" if exc.status else "it cannot be reached"
    if not isinstance(said, dict) or not succession.signed_by(
            key, "standby", {"session": session, "nonce": nonce}, said.get("signature")):
        return "another machine or another session answers there"
    return ""


def signed_route(private: str, session: str, url: str, until: float) -> dict[str, Any]:
    doc = {"session": session, "url": url, "until": int(until)}
    return {"url": url, "until": int(until), "signature": succession.sign(private, "route", doc)}


# --- the process --------------------------------------------------------------------------

def _read(where: Path) -> dict[str, Any]:
    try:
        doc = json.loads(where.read_text())
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def last_said(directory: Path) -> dict[str, Any]:
    return _read(Path(directory) / RUNNING)


def forget_choice(directory: Path) -> None:
    """Its owner chose to serve while it was the standby; that is over, and a
    listener must not start it again (`standby.keep_up`)."""
    (Path(directory) / CHOSEN).unlink(missing_ok=True)


def running(directory: Path) -> dict[str, Any]:
    """What the waiting process last said, if it still runs; {} otherwise."""
    from .client.exclusive import decode
    said = last_said(directory)
    stamp = decode(str(said.get("stamp") or ""))
    return said if stamp.pid and stamp.alive() else {}


def stop(directory: Path, wait: float = 10.0) -> bool:
    """End the waiting process of this directory, and only that one: by its
    stamp, never by a bare number. True when none runs any more."""
    from .client.exclusive import decode
    said = running(directory)
    if not said:
        return True
    stamp = decode(said["stamp"])
    if stamp.ours_to_signal():
        with contextlib.suppress(OSError):
            os.kill(stamp.pid, signal.SIGTERM)
    until = time.monotonic() + wait
    while stamp.alive() and time.monotonic() < until:
        time.sleep(0.05)
    return not stamp.alive()


def spawn(profile: Any) -> int:
    """Start the waiting process, detached; its pid."""
    import subprocess

    from .client.daemon_files import open_log
    directory = Path(profile.dir) / "standby"
    argv, env = own_python.detached("-m", "collab.standby_main", profile.session_id, env={**os.environ, "COLLAB_HOME": str(profile.home)})
    with open_log(directory / "serve.log") as log:
        child = subprocess.Popen(argv,
                                 stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True,
                                 env=env)
    return child.pid


#: The longest wait before a process that could not start is tried again.
AT_MOST = 3600.0


def keep_running(profile: Any, now: float) -> bool:
    """Start the waiting process if none runs and it is time; whether it did.

    LESS AND LESS OFTEN WHEN IT CANNOT START. Its port taken, it was started again
    every minute for as long as the listener ran (review R9c-4): now after one,
    two, four … minutes, up to an hour.

    NEVER WHILE THE HOST WAITS FOR THIS MACHINE, or has let go for it: then it is
    tried each time. The grant being here says so, and before it is the host is
    asked. It was not, and failures left over from long ago held a takeover back
    for up to an hour with nobody able to write (review R9d-1)."""
    from .client import takeover
    directory = Path(profile.dir) / "standby"
    if running(directory):
        return False
    tried = _read(directory / "tries.json")
    at, failed = float(tried.get("at") or 0), int(tried.get("failed") or 0)
    if (at <= now < at + min(AT_MOST, 60.0 * 2 ** min(failed, 10) if failed else 0)
            and not takeover.pending(directory) and not takeover.is_ours_to_take(profile)):
        return False
    # It says «failed» itself, and leaves that behind; one that served took its
    # word away with it.
    served = last_said(directory).get("state") != "failed"
    succession.write_private(directory / "tries.json", {"at": now, "failed": 0 if served else failed + 1})
    spawn(profile)
    return True


class Publisher(threading.Thread):
    """Keeps the tunnel up and the published route fresh, until told to stop."""

    def __init__(self, session: str, directory: Path, url: str, supervisor: Any, ended: Any) -> None:
        super().__init__(daemon=True, name="standby-route")
        self.session, self.directory, self.url = session, directory, url
        self.supervisor, self.ended = supervisor, ended
        self.stir, self.stopping, self.called = threading.Event(), False, False
        #: This machine was handed the session: a hub follows this process.
        self.took = False
        #: Seconds until it looks again by itself: `POLL`, and from `WAKE_GAP`
        #: up to it after a failure, because a frozen host is waiting.
        self.gap, self.said = POLL, ""
        #: Was it the HOST that could not be reached or trusted, when last it was asked to publish? Then nobody has looked at this
        #: machine's address, and «check that it leads to this machine's port» sent its owner to the wrong end.
        self.host_away = False
        #: While the session is being taken over: nothing else is begun then.
        self.taking = threading.Lock()
        #: A takeover was tried and ended by a fault; what it was is with `Follower` to find out.
        self.failed = threading.Event()

    def wake(self) -> None:
        self.called = True
        self.stir.set()

    def stop(self) -> None:
        self.stopping = True
        self.stir.set()

    def take_over(self) -> None:
        """Take the session over, if it is being handed here. A failure is said
        and tried again: the host waits, or has given the grant already."""
        from .client import takeover
        from .config import SessionProfile
        profile = SessionProfile.load(self.session)
        if profile is None:
            return
        try:
            with self.taking:
                if self.stopping:
                    return
                self.took = takeover.attempt(profile, _read(self.directory / CHOSEN))
        except Exception as exc:                               # noqa: BLE001
            if getattr(exc, "code", "") == "granted_to_another":
                forget_choice(self.directory)
                self.ended("another machine with this one's keys was handed the session")
                return
            self.failed.set()
            self.gap = WAKE_GAP if self.gap >= POLL else min(self.gap * 2, POLL)
            if str(exc) != self.said:                   # a hub that is away says one thing all night
                self.said = str(exc)
                logger.warning("no session was taken over: %s", exc)
            return
        self.gap, self.said = POLL, ""
        if self.took:
            self.ended("this machine hosts the session now")

    def note(self, **said: Any) -> None:
        from .client.exclusive import stamp_for
        succession.write_private(self.directory / RUNNING, {
            "stamp": stamp_for().encode(), "url": self.url, "at": time.time(), **said})

    def publish(self) -> str:
        """"" once the host has checked and published it, else the reason."""
        self.host_away = False
        from . import routes
        from .client.hub_client import HostAway, HubClient, HubError, OpRefused, WrongSession
        from .client.standby import Keys
        from .config import SessionProfile
        profile = SessionProfile.load(self.session)     # its address may have changed since
        if profile is None:
            # `collab kill --purge` took it: there is no session to stand by for.
            self.ended("this machine no longer has the session's profile")
            return "this machine no longer has the session's profile"
        until = time.time() + HOLDS
        try:
            # WITH THE CERTIFICATE THAT THE ROUTE IS PINNED TO, as every other client that goes to a profile's address. A member that
            # reaches its host over the host's own TLS route, on one computer or one private network, was asked for a public one here:
            # «cannot establish host compatibility», and no address was ever published for it.
            with HubClient(profile.url, profile.token, session=profile.session_id,
                           state_dir=profile.dir, **routes.options(profile)) as hub:
                hub.standby("route", signed_route(Keys(self.directory).signing()[0], self.session,
                                                  self.url, until))
        except OpRefused as exc:
            if exc.code in OVER:
                forget_choice(self.directory)
                self.ended("this machine is no longer the session's standby")
            return exc.detail or exc.code
        except HubError as exc:
            # ONLY WHERE THE REQUEST NEVER LEFT. A host that answers badly, or not in time, has it and may have looked: an address that
            # took the connection and said nothing kept the host looking for five seconds, and its owner was told that nobody had.
            self.host_away = isinstance(exc, (HostAway, WrongSession))
            return str(exc)[:400]                   # whole: `client/unreached` ends with what to do
        self.note(state="published", until=until)
        # It serves: what failed before says nothing about the next start.
        (self.directory / "tries.json").unlink(missing_ok=True)
        return ""

    def run(self) -> None:
        due, retry, looked = 0.0, RETRY_FIRST, 0.0
        while not self.stopping and not self.took:
            self.stir.clear()
            since = time.monotonic() - looked
            if self.called and since >= WAKE_GAP or since >= self.gap or not looked:
                self.called, looked = False, time.monotonic()
                self.take_over()
                if self.took:
                    return
            if self.supervisor is not None:
                try:
                    url, changed = self.supervisor.ensure()
                except Exception as exc:                       # noqa: BLE001
                    logger.warning("the standby's tunnel could not be checked: %s", type(exc).__name__)
                    url, changed = self.url, False
                if changed and url:
                    self.url, due = url, 0.0
            if time.monotonic() >= due:
                why = self.publish()
                if why:
                    logger.warning("the standby's route is not published: %s", why)
                    self.note(state="not published", why=why, host_away=self.host_away)
                    due, retry = time.monotonic() + retry, min(retry * 2, RETRY_MAX)
                else:
                    due, retry = time.monotonic() + RENEW, RETRY_FIRST
            self.stir.wait(max(0.05, min(
                WAKE_GAP if self.called or self.gap < TUNNEL_CHECK else TUNNEL_CHECK, due - time.monotonic())))


class Follower(threading.Thread):
    """Has another version come in this process's place when its files are that version's, as a listener does (`client/own_files`).

    WHAT A TAKEOVER NEEDS IS LOADED WHEN IT COMES, 16 modules of ours and 158 of others', and after an update those came from the
    next version: it failed at the one moment that a standby is there for. ALL OF IT FROM THE START would be 17.7 MiB on 49.4
    (measured on 2026-12-27), for as long as it waits.

    AND WHERE A TAKEOVER HAS FAILED with the files others than at the start, whatever they call themselves: then the next one is
    this process's successor's to make, and it is the first thing that it does. NEVER IN THE MIDDLE OF ONE (`Publisher.taking`).
    """

    EVERY = 3.0

    def __init__(self, publisher: Publisher, close: Any) -> None:
        super().__init__(daemon=True, name="standby-files")
        from .client import own_files
        from .compatibility import PROTOCOL_MAJOR
        self.files, self.publisher, self.close = own_files.Files(), publisher, close
        self.ours = PROTOCOL_MAJOR              # read here: later it might be the next version's
        #: "again" once another program is to come after this one; `why`: that none can.
        self.follow, self.why, self.stopping = "", "", threading.Event()

    def stop(self) -> None:
        self.stopping.set()
        self.follow = ""

    def run(self) -> None:
        from .client import own_files
        tried = b""
        while not self.stopping.wait(self.EVERY):
            word, found = self.files.look(), b""
            if word != "new":
                if not (self.publisher.failed.is_set() and self.files.others()):
                    continue
                if not (found := self.files.stand_still()) or found == tried:
                    continue
            try:
                there = own_files.there_now()
            except own_files.NoAnswer:
                continue
            if there is None:
                logger.warning("collab's files were replaced and do not load; this standby goes on as it is")
                tried = found
                if word == "new":
                    self.files.leave()
                continue
            if self._decided(*there):
                return

    def _decided(self, version: str, protocol: int) -> bool:
        with self.publisher.taking:
            if self.publisher.took or self.stopping.is_set():
                return True
            if protocol == self.ours:
                self.follow = "again"
                logger.warning("collab is %s now; this standby starts again as that", version)
            else:
                self.why = f"collab was changed to {version} under this standby, which works with no session of the version before"
                logger.warning("%s", self.why)
            self.publisher.stopping = True              # it takes nothing over from here on
        self.close()
        return True


def _listen(bind: str, port: int) -> socket.socket:
    # TCP by name, or asyncio leaves Nagle's delay on (`hub_main.claim_port`).
    sock = socket.socket(socket.AF_INET6 if ":" in bind else socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((bind, port))
        sock.listen(64)
        return sock
    except BaseException:
        sock.close()
        raise


def main() -> int:
    from . import logcap
    from .client import exclusive
    from .client.daemon_files import capture_logging_into, setup_logging
    from .client.standby import Keys
    from .config import SessionProfile, of_a_program
    setup_logging()
    if len(sys.argv) < 2:
        print("usage: python -m collab.standby_main <session_id>", file=sys.stderr)
        return 2
    profile = of_a_program(lambda: SessionProfile.load(sys.argv[1]))
    if profile is None:
        print(f"no such session: {sys.argv[1]}", file=sys.stderr)
        return 1
    directory = profile.dir / "standby"
    lock = exclusive.DaemonLock(directory, name=LOCK)
    try:
        if not lock.acquire():
            logger.warning("another process already serves this standby's address; this one exits")
            return 0
    except exclusive.UnsupportedPlatform:
        pass
    logcap.watch(directory / "serve.log")
    capture_logging_into(directory / "serve.log")
    chosen = _read(directory / CHOSEN)
    # `away` HERE, though only a question needs it: loaded at the first one after an update, it left that without an answer.
    from .client import away, takeover
    if takeover.pending(directory):
        # Handed the session, and died before a hub served it. Nothing to wait
        # for and nobody to ask: the grant is here.
        takeover.finish(profile)
        takeover.start(profile)
        return 0
    try:
        listener = _listen(str(chosen["bind"]), int(chosen["port"]))
    except (KeyError, TypeError, ValueError, OSError) as exc:
        # WITHOUT ITS ADDRESS IT CAN STILL TAKE THE SESSION, and must if the host
        # has let go: a hub at another port is better than no host. Asked once.
        publisher = Publisher(profile.session_id, directory, "", None, lambda why: None)
        publisher.take_over()
        if publisher.took:
            takeover.start(SessionProfile.load(profile.session_id) or profile)
            return 0
        succession.write_private(directory / RUNNING, {"state": "failed", "why": f"could not listen: {exc}"})
        return 1
    supervisor, url = None, str(chosen.get("url") or "")
    if chosen.get("domain"):
        from .server.tunnel import TunnelSupervisor
        supervisor = TunnelSupervisor(int(chosen["port"]), log_path=str(directory / "tunnel.log"),
                                      domain=str(chosen["domain"]))

    known: list[Any] = [-1.0, ""]

    def unconnected() -> str:
        """What this participant's own listener says, by the file it writes; "" while it has its feed. LOOKED UP ONCE IN
        `ASKED_AGAIN` seconds: anybody may ask, and each question read the file."""
        from .client.daemon_files import read_status
        if time.monotonic() >= known[0]:
            known[:] = time.monotonic() + ASKED_AGAIN, away.TO_ANYBODY if away.seen(read_status(profile)) else ""
        return known[1]
    door = Door(profile.session_id, Keys(directory).signing(), lambda: publisher.wake(), unconnected)

    def ended(why: str) -> None:
        logger.warning("%s; its address is no longer served", why)
        door.close()

    follower: Follower | None = None

    def passed_over(exc: Exception) -> None:
        """A fault on the way out, WHERE SOMEBODY IS TO COME: the next version, as after a listener (`client.daemon.run_daemon`), or the hub of the
        session that was taken over. The host has let go by then, and with no hub here the session had none at all. Else it is a fault as ever."""
        if not publisher.took and (follower is None or not follower.follow):
            raise exc
        logger.warning("a fault on the way out holds nobody back (%s: %s)", type(exc).__name__, exc)

    def asked_to_stop(signum: int, frame: Any) -> None:
        if follower is not None:
            follower.stop()                             # the last word, whatever it was about to do
        door.close()
    # From here a SIGTERM is a stop, the tunnel's start included.
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, asked_to_stop)
    publisher = Publisher(profile.session_id, directory, url, supervisor, ended)
    try:
        if supervisor is not None:
            publisher.url = url = supervisor.start()
            if not url:
                publisher.note(state="no tunnel", why=supervisor.last_error or "ngrok did not start")
        publisher.note(state="starting")
        publisher.start()
        follower = Follower(publisher, door.close)
        follower.start()
        if not door.closed:
            try:
                door.run(listener)
            except Exception as exc:                    # noqa: BLE001
                passed_over(exc)
    finally:
        if follower is None or not follower.follow:     # else one that comes now is a stop still, and nothing follows
            for sig in (signal.SIGTERM, signal.SIGINT):
                signal.signal(sig, signal.SIG_IGN)
        publisher.stop()
        publisher.join(timeout=2.0)
        try:
            if supervisor is not None:
                supervisor.stop()
        except Exception as exc:                        # noqa: BLE001
            passed_over(exc)
        listener.close()
        if follower is None or not follower.follow:     # else it is this process still, for whoever wants to stop it
            (directory / RUNNING).unlink(missing_ok=True)
        if publisher.took:
            # AFTER THE PORT AND THE TUNNEL ARE FREE: the hub takes both.
            takeover.start(SessionProfile.load(profile.session_id) or profile)
        logcap.flush()
    if follower is not None and not publisher.took:
        if follower.why:
            succession.write_private(directory / RUNNING, {"state": "failed", "why": follower.why})
        elif follower.follow:
            from .client import own_files
            for sig in (signal.SIGTERM, signal.SIGINT):
                signal.signal(sig, signal.SIG_DFL)          # what is ignored here would be ignored there
            own_files.again(profile.session_id, "collab.standby_main", lock)
    return 0


if __name__ == "__main__":
    own_python.restore()
    raise SystemExit(main())
