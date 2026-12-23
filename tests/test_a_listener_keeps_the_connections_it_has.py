"""httpcore closes an idle connection as soon as more are OPEN than may be kept, the busy ones counted: with two to be
kept and the stream one of them, a listener opened a new one at nearly every round of its housekeeping."""
from __future__ import annotations

import inspect
import re
import socketserver
import threading
import time

import httpx

from collab.client import daemon


class _Hub(socketserver.ThreadingTCPServer):
    allow_reuse_address = daemon_threads = True
    opened = 0


class _Talk(socketserver.StreamRequestHandler):
    def handle(self):
        self.server.opened += 1
        while (first := self.rfile.readline()) and first != b"\r\n":
            while self.rfile.readline() not in (b"\r\n", b""):
                pass
            if b"/events" in first:
                self.wfile.write(b"HTTP/1.1 200 OK\r\ntransfer-encoding: chunked\r\n\r\n1\r\n \r\n")
                time.sleep(5)
                return
            self.wfile.write(b"HTTP/1.1 200 OK\r\ncontent-length: 0\r\n\r\n")


def test_two_requests_a_round_beside_the_stream_open_two_connections_and_no_more():
    limits = re.search(r"httpx\.Limits\(max_connections=\d+, max_keepalive_connections=\d+\)", inspect.getsource(daemon.Daemon._connect_forever))

    async def rounds(url):
        import asyncio
        async with httpx.AsyncClient(limits=eval(limits[0])) as client:       # noqa: S307 – our own source, as the listener has it
            async with client.stream("GET", url + "/events"):
                for _ in range(6):
                    await asyncio.gather(client.get(url + "/participants"), client.get(url + "/stats"))
    import asyncio
    with _Hub(("127.0.0.1", 0), _Talk) as hub:
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        asyncio.run(rounds(f"http://127.0.0.1:{hub.server_address[1]}"))
        hub.shutdown()
        assert hub.opened == 3, "one for the stream and two that are kept"
