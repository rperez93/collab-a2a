"""A pinned-certificate TLS entrance to the hub's existing HTTP listener.

TLS must protect the credential exchange itself. A public HMAC challenge can
be relayed by another machine's loopback service and therefore cannot make a
plaintext local route safe. This forwarder keeps one ASGI event loop/Hub while
giving remote LAN clients an encrypted, certificate-pinned channel.
"""
from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import ssl
import stat
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

from .unheard import give_up_on_silence
from ..ended import cancelled
from ..private_dirs import private_folder

logger = logging.getLogger(__name__)
# Eight participants at eight pooled sockets each use 64 slots. 256 leaves room
# for CLI bursts and long-lived SSE while keeping handshake/forwarding memory
# finite. Overflow closes promptly so a client can fall back to its public URL.
MAX_CONNECTIONS = 256
CHUNK_BYTES = 64 * 1024
# The hub emits SSE keepalives every 15s. A 60s idle deadline tolerates delayed
# keepalives without putting a lifetime limit on a healthy, long-lived feed.
IDLE_SECONDS = 60.0
#: How soon another try is made where no connection could be taken, and how soon after it was said it may be said of another time.
ACCEPT_AGAIN, SAID_AGAIN = 0.2, 60.0
#: For how long a client may take over its handshake.
HANDSHAKE_SECONDS = 3.0
#: For how long the end of an answer may be on its way to a client that reads slowly, and the client may take to answer the farewell, before it is cut off.
#: Set against the last 64 KiB at 8 KiB/s, which take 8.0 s: with 2 s here 38 KiB of them came. NO LONGER, for whoever never answers has a place in the cap meanwhile, where
#: it had one for 2 s and a descriptor beside the cap for 30: with 256 of them at once others are turned away for these 15.
FAREWELL_SECONDS = 15.0
#: What it means. «Using the public route» was untrue for a member on the network that holds the certificate: it goes nowhere else, and is out.
WITHOUT = "members on your network that hold its certificate stay out until it is up again; everybody else comes by the other addresses"
MAX_CERT_BYTES = 8192


class UnsafeTLSRecord(OSError):
    """An existing TLS path must be left untouched and local TLS disabled."""


def _read_record(path: Path) -> bytes | None:
    """Open without following/blocking, then inspect the descriptor before reading.

    Path.exists/is_file followed by SSL loading the name left a FIFO able to
    block hub startup forever. The nonblocking open, regular-file fstat and
    fixed-size read cover both records. Identity checks also cover platforms
    without O_NOFOLLOW; SSL later sees private snapshots, never these names.
    """
    try:
        before = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_CERT_BYTES:
        raise UnsafeTLSRecord("TLS record must be a regular file of at most 8 KiB")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        current = path.lstat()
        if not stat.S_ISREG(opened.st_mode) or not stat.S_ISREG(current.st_mode) \
                or not os.path.samestat(before, opened) or not os.path.samestat(current, opened):
            raise UnsafeTLSRecord("TLS record changed while opening")
        if opened.st_size > MAX_CERT_BYTES:
            raise UnsafeTLSRecord("TLS record exceeds 8 KiB")
        raw = bytearray()
        while len(raw) <= MAX_CERT_BYTES:
            chunk = os.read(fd, MAX_CERT_BYTES + 1 - len(raw))
            if not chunk:
                break
            raw.extend(chunk)
        if len(raw) > MAX_CERT_BYTES:
            raise UnsafeTLSRecord("TLS record exceeds 8 KiB")
        return bytes(raw)
    finally:
        os.close(fd)


def _load_snapshot(directory: Path, certificate: bytes, key: bytes) -> ssl.SSLContext:
    """Only validated bytes in a private directory reach SSL's blocking file API."""
    with tempfile.TemporaryDirectory(prefix="tls-load-", dir=directory) as temporary:
        cert_path, key_path = certificate_paths(Path(temporary))
        for path, raw in ((cert_path, certificate), (key_path, key)):
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
                handle.write(raw)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert_path, key_path)
        # CPython's certificate decoder is also used by ssl's own tests. It
        # receives only our private bounded snapshot, so it cannot re-open an
        # attacker-substituted FIFO. If unavailable, TLS fails closed and the
        # ordinary public route remains usable.
        decode = getattr(getattr(ssl, "_ssl", None), "_test_decode_cert", None)
        if decode is None:
            raise ssl.SSLError("certificate validity inspection is unavailable")
        details = decode(str(cert_path))
        now = time.time()
        if not ssl.cert_time_to_seconds(details["notBefore"]) <= now \
                < ssl.cert_time_to_seconds(details["notAfter"]):
            raise ssl.SSLError("local TLS certificate is outside its validity period")
        return context


def certificate_paths(directory: Path) -> tuple[Path, Path]:
    return directory / "local-tls.crt", directory / "local-tls.key"


def read_certificate(directory: Path) -> str:
    """The public certificate only, with a record-size bound for join metadata."""
    cert, _ = certificate_paths(directory)
    try:
        raw = _read_record(cert)
        if raw is None:
            return ""
        pem = raw.decode("ascii")
        # Never publish a combined certificate/private-key PEM as metadata.
        if re.fullmatch(r"-----BEGIN CERTIFICATE-----\r?\n[A-Za-z0-9+/=\r\n]+"
                        r"-----END CERTIFICATE-----\r?\n?", pem) is None:
            return ""
        return pem
    except (OSError, UnicodeError):
        return ""


def server_context(directory: Path, hostname: str) -> ssl.SSLContext | None:
    """Load or mint the session's private certificate without unbounded output.

    Openssl writes into already-created 0600 files; its stdout/stderr go to
    DEVNULL, so neither a noisy nor silent tool can retain output or exceed
    the 3s deadline. Only the process group this call creates is terminated.
    Missing tooling leaves the legacy public route usable.
    """
    cert, key = certificate_paths(directory)
    try:
        existing_cert, existing_key = _read_record(cert), _read_record(key)
    except OSError:
        logger.warning("local TLS unavailable: unsafe certificate/key file; %s", WITHOUT)
        return None
    if existing_cert is not None and existing_key is not None:
        try:
            return _load_snapshot(directory, existing_cert, existing_key)
        except (OSError, ValueError, KeyError):
            logger.warning("local TLS certificate is unusable; creating a replacement")
    executable = shutil.which("openssl")
    if not executable:
        logger.warning("local TLS unavailable: openssl is missing; %s", WITHOUT)
        return None
    private_folder(directory)
    paths: list[Path] = []
    proc = None
    try:
        for prefix in ("tls-cert-", "tls-key-"):
            fd, name = tempfile.mkstemp(prefix=prefix, suffix=".pem", dir=directory)
            os.close(fd)
            paths.append(Path(name))
        names = ["DNS:localhost", "IP:127.0.0.1", "IP:::1"]
        try:
            address = ipaddress.ip_address(hostname)
            names.append("IP:" + str(address))
        except ValueError:
            if re.fullmatch(r"[A-Za-z0-9.-]{1,253}", hostname):
                names.append("DNS:" + hostname)
        proc = subprocess.Popen([executable, "req", "-x509", "-newkey", "ed25519",
            "-nodes", "-days", "3650", "-subj", "/CN=collab-local",
            "-addext", "subjectAltName=" + ",".join(names),
            "-addext", "basicConstraints=critical,CA:FALSE",
            "-addext", "keyUsage=critical,digitalSignature",
            "-addext", "extendedKeyUsage=serverAuth",
            "-keyout", str(paths[1]), "-out", str(paths[0])],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=os.name != "nt")
        if proc.wait(timeout=3) != 0:
            raise OSError("certificate generation failed")
        generated_cert, generated_key = _read_record(paths[0]), _read_record(paths[1])
        if generated_cert is None or generated_key is None:
            raise OSError("certificate tool did not create both records")
        context = _load_snapshot(directory, generated_cert, generated_key)
        # Never replace an existing unsafe path even if another process
        # substituted it while the external certificate tool was running.
        _read_record(cert)
        _read_record(key)
        paths[1].replace(key)
        paths[0].replace(cert)
        return context
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        logger.warning("local TLS unavailable: certificate generation failed; %s", WITHOUT)
        return None
    finally:
        if proc is not None and proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                if os.name == "nt":
                    proc.kill()
                else:
                    os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
        for path in paths:
            with contextlib.suppress(OSError):
                path.unlink()


def _without_its_frames(failed: BaseException | None) -> None:
    """AN ERROR THAT A CONNECTION KEEPS CLOSES A RING: the connection has it for whoever asks how it ended, it has its traceback, that the frames it went through, and those the connection.
    No count of references ends that, only a full collection, which a hub makes once in an hour or two, and asyncio's 256 KiB for each connection lie in it: 200 that said one more
    thing as they were told farewell left 55 MiB, and 200 that only looked whether the port is open as much (2026-12-28). The error stays; nobody reads its frames."""
    for _ in range(8):                                          # AND WHAT IT CAME FROM: Python 3.10 makes a TimeoutError out of a CancelledError, with frames of its own
        if failed is None:
            return
        failed.__traceback__ = None
        failed = failed.__cause__ or failed.__context__


class _Accepted(asyncio.StreamReaderProtocol):
    """The end of a connection whose handshake is through, so that it can be let go also where whoever waited for it has given up. asyncio has it by then
    and hands it to nobody: it closes it politely, and holds its socket until the other side has answered, or for 30 s, or on Python 3.10 without an end."""

    transport: asyncio.Transport | None = None

    def connection_made(self, transport: asyncio.Transport) -> None:
        self.transport = transport
        super().connection_made(transport)


class LocalTLS:
    """Bounded raw TCP forwarding; HTTP/SSE framing and gzip remain opaque."""

    def __init__(self, target: str, bind: str, context: ssl.SSLContext,
                 *, port: int = 0) -> None:
        parsed = urlsplit(target)
        if parsed.scheme != "http" or not parsed.hostname or parsed.path not in ("", "/"):
            raise ValueError("local TLS target must be the configured HTTP listener")
        self.target_host = parsed.hostname
        self.target_port = parsed.port or 80
        self.bind, self.port, self.context = bind, port, context
        self._socket: socket.socket | None = None
        self._accept_task: asyncio.Task | None = None
        self.tasks: set[asyncio.Task] = set()
        self._closing = False
        #: Until when no other refused connection is spoken of.
        self._refused_until = float("-inf")

    async def start(self) -> None:
        family = socket.AF_INET6 if ":" in self.bind else socket.AF_INET
        self._socket = socket.create_server((self.bind, self.port), family=family,
                                            backlog=MAX_CONNECTIONS)
        # MEMBERS ON OTHER MACHINES COME IN HERE: to the hub behind it their connection is one of this machine's, and never silent.
        give_up_on_silence(self._socket)
        self._socket.setblocking(False)
        self.port = self._socket.getsockname()[1]
        self._accept_task = asyncio.create_task(self._accept_loop())

    async def _accept_loop(self) -> None:
        loop = asyncio.get_running_loop()
        said, silent_until = False, float("-inf")
        while not self._closing:
            try:
                connection, _ = await loop.sock_accept(self._socket)
            except OSError as exc:
                # NO DESCRIPTOR LEFT FOR IT, say: that ended this loop, and nobody came in until the hub was started again. Whoever knocks waits
                # in the system's own queue meanwhile. ONE LINE, not one for each try, and none for a hub that stands at its limit and goes over it by turns.
                if not said and loop.time() >= silent_until:
                    said, silent_until = True, loop.time() + SAID_AGAIN
                    logger.warning("the TLS entrance cannot take a connection just now (%s); it goes on trying", exc.strerror or exc)
                await asyncio.sleep(ACCEPT_AGAIN)
                continue
            if said:
                said = False
                logger.warning("the TLS entrance takes connections again")
            # Admission happens BEFORE TLS. start_server(ssl=...) calls the
            # application only after handshaking, leaving a silent raw-socket
            # flood outside the apparent connection cap.
            if len(self.tasks) >= MAX_CONNECTIONS:
                connection.close()
                continue
            task = asyncio.create_task(self._from_socket(connection))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)

    async def _from_socket(self, connection: socket.socket) -> None:
        protocol, loop = None, asyncio.get_running_loop()
        try:
            # Manual accepts retain proto=0, bypassing asyncio's automatic
            # _set_nodelay guard (which requires IPPROTO_TCP). In an owned
            # comparison, delayed TLS shutdown notifications caused 3/20
            # pooled failures versus 0/20 with NODELAY; one socket still looked
            # unreadable 21 ms after the notification write. Set it before TLS
            # handoff; this does not eliminate every keep-alive close race.
            connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            reader = asyncio.StreamReader(limit=CHUNK_BYTES)
            protocol = _Accepted(reader)
            # NO SECOND CLOCK AROUND IT: asyncio ends a handshake that is over its time itself, socket and all. One of 3.1 s stood here, and with the loop late just then it
            # gave up a handshake that had that moment come through (2026-12-27: 37 connections turned away within 29 s).
            transport, _ = await loop.connect_accepted_socket(
                lambda: protocol, connection, ssl=self.context, ssl_handshake_timeout=HANDSHAKE_SECONDS)
            # THE END OF AN ANSWER IS KEPT SHORT, for there is a time for it (`FAREWELL_SECONDS`). asyncio takes 512 KiB from the hub ahead of the client: of so large an
            # answer 131 KiB came at 8 KiB/s and 486 at 32; with this 376 and all of it, and 248 and all when asyncio itself gave the end 30 s.
            transport.set_write_buffer_limits(high=CHUNK_BYTES)
            writer = asyncio.StreamWriter(transport, protocol, reader, loop)
            await self._forward(reader, writer)
            # WHOEVER HAS NOT ANSWERED THE FAREWELL IS CUT OFF, while it has its place in the cap still. Left to asyncio it kept its descriptor beside the cap, for 30 s
            # and on Python 3.10 for as long as it liked: 2,400 such clients within 28 s had 2,409 descriptors. Nothing, where the connection has ended.
            transport.abort()
        except (OSError, asyncio.TimeoutError, ssl.SSLError) as exc:
            _without_its_frames(exc)
            self._let_go(connection, protocol)
        except RuntimeError as exc:
            # asyncio refuses one so whose number it holds for another. NOT WITHOUT A WORD: that is a fault of ours, and this line would be all that is seen of it.
            if (now := loop.time()) >= self._refused_until:
                self._refused_until = now + SAID_AGAIN
                logger.warning("the TLS entrance refused a connection and closed it: %s", str(exc)[:300])
            self._let_go(connection, protocol)
        except asyncio.CancelledError:
            self._let_go(connection, protocol)
            raise

    @staticmethod
    def _let_go(connection: socket.socket, protocol: _Accepted | None) -> None:
        """NEVER THE NUMBER OF A SOCKET THAT ASYNCIO HOLDS: closed underneath it, the number went to the next connection, asyncio refused that one, and the
        next, for as long as it still waited for the first (30 s, and without an end on Python 3.10). What has no transport of ours yet asyncio has ended already, or never had."""
        if protocol is not None and protocol.transport is not None:
            protocol.transport.abort()
        else:
            connection.close()

    async def _forward(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        upstream = None
        pipes: list[asyncio.Task] = []
        try:
            remote, upstream = await asyncio.wait_for(asyncio.open_connection(
                self.target_host, self.target_port, limit=CHUNK_BYTES), timeout=1)
            if self._closing:
                return                      # `close` has cancelled this one, and the wait above may not have heard it (`ended`)
            # Each direction gets a fixed read buffer and honors write-side
            # backpressure. FIRST_COMPLETED also closes an abandoned opposite
            # direction instead of leaving an idle task after disconnect.
            last_activity = asyncio.get_running_loop().time()
            async def copy(source, destination):
                nonlocal last_activity
                while True:
                    chunk = await source.read(CHUNK_BYTES)
                    if not chunk:
                        return
                    last_activity = asyncio.get_running_loop().time()
                    destination.write(chunk)
                    await asyncio.wait_for(destination.drain(), timeout=IDLE_SECONDS)
            async def idle_deadline():
                # A quiet request half is NORMAL for SSE. Activity in either
                # direction resets the idle budget, so keepalives can hold a
                # healthy stream for hours without a total lifetime limit.
                while True:
                    remaining = IDLE_SECONDS - (asyncio.get_running_loop().time() - last_activity)
                    if remaining <= 0:
                        return
                    await asyncio.sleep(remaining)
            pipes = [asyncio.create_task(copy(reader, upstream)),
                     asyncio.create_task(copy(remote, writer)),
                     asyncio.create_task(idle_deadline())]
            await asyncio.wait(pipes, return_when=asyncio.FIRST_COMPLETED)
        except (OSError, asyncio.TimeoutError, ssl.SSLError) as exc:
            _without_its_frames(exc)
        finally:
            # NOT ONCE: a pump that is just done with a piece may not hear it (`ended`), and then waited for the client's next one, with nothing left that counts the time.
            await cancelled(*pipes)
            for task in pipes:
                try:
                    task.result()                               # ASKED FOR: since Python 3.11 a task keeps the traceback beside its error until then
                except (asyncio.CancelledError, Exception) as failed:  # noqa: BLE001
                    _without_its_frames(failed)
            connections = [connection for connection in (upstream, writer) if connection is not None]
            # Publish closure to both peers before waiting for either transport
            # to reap. Waiting on the upstream first left TLS apparently open
            # after its forwarding pumps stopped: a pooled next POST could be
            # accepted into that dead entrance and receive no response.
            for connection in connections:
                connection.close()
            loop = asyncio.get_running_loop()
            until = loop.time() + (2 if self._closing else FAREWELL_SECONDS)
            for connection in connections:
                try:
                    await asyncio.wait_for(connection.wait_closed(), timeout=max(0, until - loop.time()))
                except (OSError, asyncio.TimeoutError, ssl.SSLError) as failed:
                    _without_its_frames(failed)
            if upstream is not None:
                upstream.transport.abort()                      # a hub that no longer reads kept this end, with what it had not taken, for good

    async def close(self) -> None:
        self._closing = True
        if self._socket is not None:
            self._socket.close()
        if self._accept_task is not None:
            self._accept_task.cancel()
            await asyncio.gather(self._accept_task, return_exceptions=True)
        pending = list(self.tasks)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        # An already-finished task's done callback can still be queued when
        # gather returns immediately. close() has reaped these exact tasks;
        # retire their bookkeeping now rather than relying on another loop turn.
        self.tasks.difference_update(pending)
