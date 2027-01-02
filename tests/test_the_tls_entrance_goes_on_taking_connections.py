"""One connection that ends badly at the TLS entrance costs nobody else theirs, and a moment without descriptors does not shut it.

Seen in a soak on 2026-12-27, at a load of 34 to 39: a handshake came through in the very turn of the loop in which our own wait around it was over. The raw socket was
closed under the transport that asyncio had for it, its number went to the next connection, asyncio refused that one, and so on: 37 of them in 29 s.

NO SLOW CLIENT IS NEEDED, and no crowded machine: it came again the same evening at a load of 16, 81 of them in 30 s. With a client that is prompt and a loop that stands still for 2.8 s
just then the next twenty were served, and for 3.3 s none of them."""
from __future__ import annotations

import asyncio
import contextlib
import errno
import gc
import json
import logging
import os
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import textwrap
import threading
import time

import pytest

from collab.server import local_tls as tls

#: How long one of the next clients may take over each of its steps, and the entrance over its handshake with it. A LATE ONE IS NOT ONE THAT WAS TURNED AWAY:
#: with 0.5 s for each, one halt of the machine for longer than that was «19 of 20» (once, on GitHub, Python 3.13, 2026-12-28; and here in 10 of 10 with a halt
#: of 0.7 s put in, on either side). The fault that these tests are about turns them away within 6 ms, all twenty.
PATIENCE = 15.0

#: The next clients, from ANOTHER PROCESS, as they come: their own ends would take the freed number here. Begun before the first one, for the same reason.
#: Says what became of each that was not served, and when: without that nobody could tell the two apart.
NEXT = """
import json, socket, ssl, sys, time
context = ssl.create_default_context(cafile=sys.argv[1]); context.check_hostname = False
print("ready", flush=True)
port, patience = json.loads(sys.stdin.readline())
lost = []
for n in range(20):
    began = time.monotonic()
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=patience) as raw, context.wrap_socket(raw) as end:
            end.sendall(b"hello\\n"); got = end.recv(9)
        got = "" if got == b"ok\\n" else f"answered {got!r}"
    except OSError as failed:
        got = f"{type(failed).__name__}: {failed}"
    if got:
        lost.append(f"the {n + 1}. after {time.monotonic() - began:.3f} s: {got}")
print(json.dumps(lost), flush=True)
"""


class Slow:
    """A client whose handshake is done by hand, so that its last word can be kept for a moment."""

    def __init__(self, port: int, certificate: str, buffer: int = 0) -> None:
        self.raw = socket.socket()
        self.raw.settimeout(5)
        if buffer:
            self.raw.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, buffer)
        self.raw.connect(("127.0.0.1", port))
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
        """20, or what became of those that were not served."""
        monkeypatch.setattr(tls, "HANDSHAKE_SECONDS", PATIENCE)
        said, _ = await asyncio.to_thread(others.communicate, json.dumps([made.port, PATIENCE]) + "\n", 60)
        return json.loads(said) or 20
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
async def test_one_that_is_given_up_behind_its_handshake_leaves_its_socket_to_asyncio(entrance, monkeypatch, caplog, ends):
    """The client does not answer the farewell: a polite one would wait for it, for 30 s."""
    monkeypatch.setattr(tls, "HANDSHAKE_SECONDS", PATIENCE)      # this one's handshake is to come through, however late
    forward, given_up = tls.LocalTLS._forward, []

    async def once(self, reader, writer):
        if not given_up:
            given_up.append(writer)
            raise ends()
        await forward(self, reader, writer)
    monkeypatch.setattr(tls.LocalTLS, "_forward", once)
    before, first = len(caplog.records), Slow(entrance.port, entrance.certificate)
    first.raw.sendall(await asyncio.to_thread(first.handshake_but_for_its_last_word))
    until = time.monotonic() + PATIENCE
    while not given_up:
        assert time.monotonic() < until, "its handshake never came through"
        await asyncio.sleep(0.01)
    assert await entrance.the_next_twenty() == 20 and entrance.errors == []
    # A refusal of asyncio's is said; that somebody gave up is not.
    assert len(caplog.records) - before == (ends is RuntimeError)
    # And that client is not left waiting either.
    first.raw.settimeout(2)
    with contextlib.suppress(ConnectionResetError):
        while await asyncio.to_thread(first.raw.recv, 65536):
            pass
    first.raw.close()


async def test_a_connection_that_asyncio_refuses_is_closed_and_said_once(entrance, monkeypatch, caplog):
    """Left hanging, it was the fault itself; closed without a word, nobody would know of the next one."""
    loop = asyncio.get_running_loop()
    taken, refused = loop.connect_accepted_socket, []

    async def once(factory, connection, **how):
        if len(refused) < 3:
            refused.append(connection)
            raise RuntimeError("File descriptor 9 is used by transport")
        return await taken(factory, connection, **how)
    monkeypatch.setattr(loop, "connect_accepted_socket", once)
    for _ in range(3):
        with socket.create_connection(("127.0.0.1", entrance.port), timeout=2) as client:
            assert await asyncio.to_thread(client.recv, 1) == b""
    assert [one.fileno() for one in refused] == [-1] * 3
    assert [record.getMessage() for record in caplog.records] == ["the TLS entrance refused a connection and closed it: File descriptor 9 is used by transport"]
    assert await entrance.the_next_twenty() == 20 and entrance.errors == []


def test_the_times_as_they_are_shipped():
    """The tests here set shorter ones."""
    assert tls.HANDSHAKE_SECONDS == 3.0
    assert 64 / 8 < tls.FAREWELL_SECONDS < 30


async def test_a_handshake_that_does_not_end_is_ended_in_its_time(entrance):
    """asyncio's own clock is the only one around it."""
    began = time.monotonic()
    with socket.create_connection(("127.0.0.1", entrance.port), timeout=5) as client:
        assert await asyncio.to_thread(client.recv, 1) == b""
    assert 0.4 < time.monotonic() - began < 3 and entrance.errors == []
    assert await entrance.the_next_twenty() == 20


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="this system does not list a process's descriptors")
async def test_whoever_does_not_answer_the_farewell_keeps_no_descriptor_beside_the_cap(entrance, monkeypatch):
    """asyncio waited for the answer for 30 s, and on Python 3.10 without an end, while the place in the cap was free for the next one."""
    monkeypatch.setattr(tls, "FAREWELL_SECONDS", 0.5)
    before = len(os.listdir("/proc/self/fd"))

    def asks_and_says_no_more():
        client = Slow(entrance.port, entrance.certificate)
        client.raw.sendall(client.handshake_but_for_its_last_word())
        client.end.write(b"hello\n")
        client.raw.sendall(client.said.read())
        return client
    clients = [await asyncio.to_thread(asks_and_says_no_more) for _ in range(20)]
    until = time.monotonic() + 10
    while entrance.tasks and time.monotonic() < until:
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.1)
    # Their own ends are in this process too: twenty, and none of ours.
    assert not entrance.tasks and len(os.listdir("/proc/self/fd")) - before <= len(clients)
    for client in clients:
        client.raw.close()


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="this system does not list a process's descriptors")
async def test_a_hub_that_no_longer_reads_keeps_no_end_of_ours(entrance, monkeypatch):
    monkeypatch.setattr(tls, "FAREWELL_SECONDS", 0.3)
    monkeypatch.setattr(tls, "IDLE_SECONDS", 0.5)
    over = asyncio.Event()

    async def reads_nothing(reader, writer):
        await over.wait()
        writer.close()
    hub = await asyncio.start_server(reads_nothing, "127.0.0.1", 0, limit=1024)
    monkeypatch.setattr(entrance, "target_port", hub.sockets[0].getsockname()[1])
    before = len(os.listdir("/proc/self/fd"))

    def sends_too_much():
        with socket.create_connection(("127.0.0.1", entrance.port), timeout=0.5) as raw:
            context = ssl.create_default_context(cafile=entrance.certificate)
            context.check_hostname = False
            with contextlib.suppress(OSError), context.wrap_socket(raw) as end:
                while True:
                    end.sendall(b"z" * 2 ** 20)
    for _ in range(5):
        await asyncio.to_thread(sends_too_much)
    until = time.monotonic() + 10
    while entrance.tasks and time.monotonic() < until:
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.1)
    # Five are the hub's own ends, which are in this process too.
    left = len(os.listdir("/proc/self/fd")) - before
    over.set()
    hub.close()
    assert not entrance.tasks and left <= 5


@pytest.mark.parametrize("whole, rate, farewell", [(64 * 1024, 20 * 1024, None), (512 * 1024, 128 * 1024, 2.5)], ids=["its last stretch", "one that is all open at once"])
async def test_a_client_that_reads_slowly_has_the_whole_of_an_answer_that_has_ended(entrance, monkeypatch, whole, rate, farewell):
    """With 2 s for it, 38 of 64 KiB came at 8 KiB/s. Here at 20, to be through in 3 s, and with the system's own buffers small. Of the larger one asyncio would take
    all from the hub at once, and the time for the end would be for the whole."""
    monkeypatch.setattr(tls, "FAREWELL_SECONDS", farewell or tls.FAREWELL_SECONDS)

    async def answer(reader, writer):
        await reader.readline()
        writer.write(b"z" * whole)
        writer.close()
    hub = await asyncio.start_server(answer, "127.0.0.1", 0)
    monkeypatch.setattr(entrance, "target_port", hub.sockets[0].getsockname()[1])
    entrance._socket.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)

    def reads():
        with socket.socket() as raw:
            raw.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            raw.settimeout(10)
            raw.connect(("127.0.0.1", entrance.port))
            context = ssl.create_default_context(cafile=entrance.certificate)
            context.check_hostname = False
            with context.wrap_socket(raw) as end:
                end.sendall(b"hello\n")
                came, began = 0, time.monotonic()
                while more := end.recv(4096):
                    came += len(more)
                    time.sleep(max(0, came / rate - (time.monotonic() - began)))
                return came, time.monotonic() - began
    came, took = await asyncio.to_thread(reads)
    hub.close()
    assert came == whole and took > 0.9 * whole / rate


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


async def test_the_entrance_ends_with_its_hub_and_not_with_the_last_to_answer(entrance):
    """15 s for a farewell are for a hub that goes on: one that ends had 2, and has them still."""
    client = Slow(entrance.port, entrance.certificate)
    client.raw.sendall(await asyncio.to_thread(client.handshake_but_for_its_last_word))
    await asyncio.sleep(0.2)
    assert len(entrance.tasks) == 1
    began = time.monotonic()
    await entrance.close()
    assert time.monotonic() - began < 4 and not entrance.tasks
    client.raw.close()


def _reset(raw):
    raw.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    raw.close()


def _knock(entrance):
    return socket.create_connection(("127.0.0.1", entrance.port), timeout=5)


def _through(entrance, buffer=0):
    client = Slow(entrance.port, entrance.certificate, buffer)
    client.raw.sendall(client.handshake_but_for_its_last_word())
    time.sleep(0.05)
    return client


def _asked(entrance, word=b"hello\n", buffer=0):
    client = _through(entrance, buffer)
    client.end.write(word)
    client.raw.sendall(client.said.read())
    return client


def _looks_whether_the_port_is_open(entrance):
    _knock(entrance).close()


def _resets_before_a_word(entrance):
    raw = _knock(entrance)
    time.sleep(0.05)
    _reset(raw)


def _speaks_plain_http(entrance):
    raw = _knock(entrance)
    raw.sendall(b"GET / HTTP/1.1\r\nHost: here\r\n\r\n")
    return raw


def _refuses_the_certificate(entrance):
    with contextlib.suppress(OSError), _knock(entrance) as raw, ssl.create_default_context().wrap_socket(raw, server_hostname="another"):
        pass


def _resets_half_way_in_the_handshake(entrance):
    client = Slow(entrance.port, entrance.certificate)
    client.handshake_but_for_its_last_word()
    _reset(client.raw)


def _says_nothing_until_its_time_is_up(entrance):
    return _knock(entrance)


def _is_answered_and_goes(entrance):
    client = _asked(entrance)
    time.sleep(0.05)
    client.raw.close()


def _says_one_more_thing(entrance):
    client = _asked(entrance)
    time.sleep(0.1)                                              # the entrance has said its farewell by now
    client.end.write(b"and one more\n")
    client.raw.sendall(client.said.read())
    return client.raw


def _breaks_the_rules_of_tls(entrance):
    client = _through(entrance)
    client.raw.sendall(b"no record of TLS at all, and long enough to be read as one")
    return client.raw


def _resets_an_idle_connection(entrance):
    _reset(_through(entrance).raw)


def _leaves_in_the_middle_of_an_answer(entrance):
    client = _asked(entrance, b"much\n", 8192)
    client.raw.recv(20000)
    client.raw.close()


def _resets_in_the_middle_of_an_answer(entrance):
    client = _asked(entrance, b"much\n", 8192)
    client.raw.recv(20000)
    _reset(client.raw)


def _is_reset_by_the_hub_as_it_sends_much(entrance):
    client = _asked(entrance, b"reset\n")
    with contextlib.suppress(OSError):
        for _ in range(60):
            client.end.write(b"y" * 60_000)
            client.raw.sendall(client.said.read())
    client.raw.close()


def _reads_no_more_of_an_answer(entrance):
    client = _asked(entrance, b"much\n", 4096)
    client.raw.recv(2000)
    return client.raw


def _finds_no_hub_behind_it(entrance):
    with socket.socket() as nobody:
        nobody.bind(("127.0.0.1", 0))
        entrance.target_port = nobody.getsockname()[1]
        client = _through(entrance)
        time.sleep(0.05)
    return client.raw


@pytest.mark.parametrize("ends", [_looks_whether_the_port_is_open, _resets_before_a_word, _speaks_plain_http, _refuses_the_certificate, _resets_half_way_in_the_handshake,
                                  _says_nothing_until_its_time_is_up, _is_answered_and_goes, _says_one_more_thing, _breaks_the_rules_of_tls, _resets_an_idle_connection,
                                  _leaves_in_the_middle_of_an_answer, _resets_in_the_middle_of_an_answer, _is_reset_by_the_hub_as_it_sends_much, _reads_no_more_of_an_answer, _finds_no_hub_behind_it], ids=lambda way: way.__name__.strip("_").replace("_", " "))
async def test_however_a_connection_ends_nothing_of_it_is_left_for_a_full_collection(entrance, monkeypatch, ends):
    """A hub that members reach by this entrance climbed by some 50 MiB and fell again, every 77 minutes of a soak, and a full collection was all that ended it. EACH WAY TO END is played,
    since each closes the ring at another place; anybody on the network can go the first ones, and whatever looks for open ports does."""
    from asyncio.sslproto import SSLProtocol
    monkeypatch.setattr(tls, "FAREWELL_SECONDS", 0.3)
    monkeypatch.setattr(tls, "IDLE_SECONDS", 0.5)
    with socket.create_server(("127.0.0.1", 0)) as hub:

        def answers(conn):
            with conn, contextlib.suppress(OSError):
                word = conn.recv(100)
                if word.startswith(b"reset"):
                    conn.recv(1000)
                    time.sleep(0.1)
                    return _reset(conn)
                conn.sendall(b"z" * 3_000_000 if word == b"much\n" else b"ok\n" if word else b"")

        def serves():
            with contextlib.suppress(OSError):
                while True:
                    threading.Thread(target=answers, args=(hub.accept()[0],), daemon=True).start()
        threading.Thread(target=serves, daemon=True).start()
        monkeypatch.setattr(entrance, "target_port", hub.getsockname()[1])

        def of_ours():
            # A TASK THAT HAS ENDED too, asyncio's own among them: on Python 3.10 that of a `drain` stayed, with a piece of the answer.
            return [one for one in gc.get_objects() if type(one) in (SSLProtocol, tls._Accepted) or type(one) is asyncio.Task and one.done()]
        gc.collect()
        before = {id(one) for one in of_ours()}
        gc.disable()
        try:
            kept = [await asyncio.to_thread(ends, entrance) for _ in range(4)]
            await asyncio.sleep(0.05)
            until = time.monotonic() + 10
            while entrance.tasks and time.monotonic() < until:
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.1)
            # The loop that accepts has the last connection's task by its name until the next one comes: one, and no ring.
            last = entrance._accept_task.get_coro().cr_frame.f_locals.get("task")
            left = [type(one).__name__ for one in of_ours() if id(one) not in before and one is not last]
            assert not entrance.tasks and left == []
        finally:
            gc.enable()
        for raw in kept:
            if raw is not None:
                raw.close()
        hub.shutdown(socket.SHUT_RDWR)
