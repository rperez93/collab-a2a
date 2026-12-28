"""One connection that ends badly at the TLS entrance costs nobody else theirs, and a moment without descriptors does not shut it.

Seen in a soak on 2026-12-27, at a load of 34 to 39: a handshake came through in the very turn of the loop in which our own wait around it was over. The raw socket was
closed under the transport that asyncio had for it, its number went to the next connection, asyncio refused that one, and so on: 37 of them in 29 s."""
from __future__ import annotations

import asyncio
import contextlib
import errno
import logging
import os
import shutil
import socket
import ssl
import subprocess
import sys
import textwrap
import threading
import time

import pytest

from collab.server import local_tls as tls

#: The next clients, from ANOTHER PROCESS, as they come: their own ends would take the freed number here. Begun before the first one, for the same reason.
NEXT = """
import os, socket, ssl, sys, time
context = ssl.create_default_context(cafile=sys.argv[1]); context.check_hostname = False
print("ready", flush=True)
port, served = int(sys.stdin.readline()), 0
for _ in range(20):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5) as raw, context.wrap_socket(raw) as end:
            end.sendall(b"hello\\n"); served += end.recv(9) == b"ok\\n"
    except OSError:
        pass
print(served, flush=True)
"""


class Slow:
    """A client whose handshake is done by hand, so that its last word can be kept for a moment."""

    def __init__(self, port: int, certificate: str) -> None:
        self.raw = socket.create_connection(("127.0.0.1", port), timeout=5)
        context = ssl.create_default_context(cafile=certificate)
        context.check_hostname = False
        self.heard, self.said = ssl.MemoryBIO(), ssl.MemoryBIO()
        self.end = context.wrap_bio(self.heard, self.said)

    def handshake_but_for_its_last_word(self) -> bytes:
        while True:
            try:
                self.end.do_handshake()
                return self.said.read()
            except ssl.SSLWantReadError:
                if word := self.said.read():
                    self.raw.sendall(word)
                self.heard.write(self.raw.recv(65536))

    def asks(self) -> bytes:
        self.end.write(b"hello\n")
        self.raw.sendall(self.said.read())
        while True:
            try:
                return self.end.read(9)
            except ssl.SSLWantReadError:
                if not (more := self.raw.recv(65536)):
                    return b""
                self.heard.write(more)


@pytest.fixture
async def entrance(tmp_path, monkeypatch):
    if not shutil.which("openssl"):
        pytest.skip("openssl is not installed")
    context = tls.server_context(tmp_path, "127.0.0.1")
    certificate = str(tls.certificate_paths(tmp_path)[0])
    monkeypatch.setattr(tls, "HANDSHAKE_SECONDS", 0.5)

    async def answer(reader, writer):
        if await reader.readline():
            writer.write(b"ok\n")
            await writer.drain()
        writer.close()
    hub = await asyncio.start_server(answer, "127.0.0.1", 0)
    made = tls.LocalTLS(f"http://127.0.0.1:{hub.sockets[0].getsockname()[1]}", "127.0.0.1", context)
    await made.start()
    made.errors, made.certificate = [], certificate
    asyncio.get_running_loop().set_exception_handler(lambda loop, told: made.errors.append(told.get("exception") or told["message"]))
    others = subprocess.Popen([sys.executable, "-c", NEXT, certificate], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    await asyncio.to_thread(others.stdout.readline)

    async def the_next_twenty():
        return int((await asyncio.to_thread(others.communicate, f"{made.port}\n"))[0])
    made.the_next_twenty = the_next_twenty
    try:
        yield made
    finally:
        others.kill()
        others.wait()
        others.stdin.close(), others.stdout.close()
        await made.close()
        hub.close()


async def test_a_handshake_that_ends_as_its_time_is_up_is_served_and_so_are_the_next_twenty(entrance):
    began = time.monotonic()
    slow = Slow(entrance.port, entrance.certificate)
    last = await asyncio.to_thread(slow.handshake_but_for_its_last_word)
    await asyncio.sleep(max(0, 0.4 - (time.monotonic() - began)))
    # THE LOOP STANDS STILL over the end of the 0.5 s, as on a crowded machine, and the last word comes meanwhile.
    word = threading.Timer(0.02, slow.raw.sendall, (last,))
    word.start()
    time.sleep(0.35)
    word.join()
    assert await asyncio.to_thread(slow.asks) == b"ok\n"
    assert await entrance.the_next_twenty() == 20 and entrance.errors == []
    slow.raw.close()


@pytest.mark.parametrize("ends", [RuntimeError, asyncio.CancelledError])
async def test_one_that_is_given_up_behind_its_handshake_leaves_its_socket_to_asyncio(entrance, monkeypatch, ends):
    """The client does not answer the farewell: a polite one would wait for it, for 30 s."""
    forward, given_up = tls.LocalTLS._forward, []

    async def once(self, reader, writer):
        if not given_up:
            given_up.append(writer)
            raise ends()
        await forward(self, reader, writer)
    monkeypatch.setattr(tls.LocalTLS, "_forward", once)
    first = Slow(entrance.port, entrance.certificate)
    first.raw.sendall(await asyncio.to_thread(first.handshake_but_for_its_last_word))
    while not given_up:
        await asyncio.sleep(0.01)
    assert await entrance.the_next_twenty() == 20 and entrance.errors == []
    # And that client is not left waiting either.
    first.raw.settimeout(2)
    with contextlib.suppress(ConnectionResetError):
        while await asyncio.to_thread(first.raw.recv, 65536):
            pass
    first.raw.close()


async def test_a_connection_that_asyncio_refuses_is_closed_and_not_left_hanging(entrance, monkeypatch):
    loop = asyncio.get_running_loop()
    taken, refused = loop.connect_accepted_socket, []

    async def once(factory, connection, **how):
        if not refused:
            refused.append(connection)
            raise RuntimeError("File descriptor 9 is used by transport")
        return await taken(factory, connection, **how)
    monkeypatch.setattr(loop, "connect_accepted_socket", once)
    with socket.create_connection(("127.0.0.1", entrance.port), timeout=2) as client:
        assert await asyncio.to_thread(client.recv, 1) == b""
    assert refused[0].fileno() == -1
    assert await entrance.the_next_twenty() == 20 and entrance.errors == []


async def test_a_handshake_that_does_not_end_is_ended_in_its_time(entrance):
    """asyncio's own clock is the only one around it."""
    began = time.monotonic()
    with socket.create_connection(("127.0.0.1", entrance.port), timeout=5) as client:
        assert await asyncio.to_thread(client.recv, 1) == b""
    assert 0.4 < time.monotonic() - began < 3 and entrance.errors == []
    assert await entrance.the_next_twenty() == 20


def _without_descriptors(monkeypatch, refusals):
    """The system's answer to `accept` where the process has none left, so many times as `refusals` says True."""
    loop, tried = asyncio.get_running_loop(), []
    take = loop.sock_accept

    async def accept(listening):
        tried.append(time.monotonic())
        if len(tried) <= len(refusals) and refusals[len(tried) - 1]:
            raise OSError(errno.EMFILE, os.strerror(errno.EMFILE))
        return await take(listening)
    monkeypatch.setattr(loop, "sock_accept", accept)
    return tried


@pytest.mark.parametrize("refusals, again", [([True] * 20, 0.05), ([True, False] * 8, 60.0)], ids=["for a long while", "by turns"])
async def test_the_entrance_takes_connections_again_and_says_it_once(entrance, monkeypatch, caplog, refusals, again):
    monkeypatch.setattr(tls, "ACCEPT_AGAIN", 0.02)
    monkeypatch.setattr(tls, "SAID_AGAIN", again)
    tried = _without_descriptors(monkeypatch, refusals)
    with caplog.at_level(logging.WARNING, logger=tls.__name__):
        # The try that is under way is still the system's own: this connection ends it.
        socket.create_connection(("127.0.0.1", entrance.port), timeout=2).close()
        assert await entrance.the_next_twenty() == 20 and entrance.errors == []
    said = [record.getMessage() for record in caplog.records]
    assert len(tried) > len(refusals) and len(said) == 2, said
    assert "cannot take a connection just now (Too many open files)" in said[0] and "takes connections again" in said[1]


async def test_a_try_is_not_made_without_a_pause(entrance, monkeypatch):
    tried = _without_descriptors(monkeypatch, [True] * 1000)
    socket.create_connection(("127.0.0.1", entrance.port), timeout=2).close()
    await asyncio.sleep(1)
    assert 3 <= len(tried) <= 8


def test_a_process_that_really_has_none_left_takes_the_next_one_once_they_are_free(tmp_path):
    """A process of its own: the limit is the whole process's."""
    if not shutil.which("openssl"):
        pytest.skip("openssl is not installed")
    resource = pytest.importorskip("resource")
    assert resource
    done = subprocess.run([sys.executable, "-c", textwrap.dedent("""
        import asyncio, os, resource, socket, ssl, sys
        from pathlib import Path
        from collab.server.local_tls import LocalTLS, server_context

        async def main():
            async def answer(reader, writer):
                await reader.readline(); writer.write(b"ok\\n"); await writer.drain(); writer.close()
            hub = await asyncio.start_server(answer, "127.0.0.1", 0)
            entrance = LocalTLS(f"http://127.0.0.1:{hub.sockets[0].getsockname()[1]}", "127.0.0.1", server_context(Path(sys.argv[1]), "127.0.0.1"))
            await entrance.start()
            await asyncio.sleep(0)
            knocks = socket.socket()
            resource.setrlimit(resource.RLIMIT_NOFILE, (128, resource.getrlimit(resource.RLIMIT_NOFILE)[1]))
            held = []
            try:
                while True:
                    held.append(os.open(os.devnull, os.O_RDONLY))
            except OSError:
                pass
            knocks.connect(("127.0.0.1", entrance.port))
            await asyncio.sleep(0.5)
            assert not entrance.tasks and not entrance._accept_task.done()
            for one in held:
                os.close(one)
            reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", entrance.port, ssl=ssl._create_unverified_context()), 5)
            writer.write(b"hello\\n")
            print(await asyncio.wait_for(reader.readline(), 5))
            writer.close(); knocks.close()
            await entrance.close()
        asyncio.run(main())
        """), str(tmp_path)], capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "b'ok\\n'", done.stderr[-2000:]
