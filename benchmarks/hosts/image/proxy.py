#!/usr/local/bin/python3
"""An HTTP proxy as an office has one, `proxy.py PORT`: it passes on a request for a whole address, and with CONNECT it carries what it cannot
read. It writes down the head and the first 64 KiB of each request that it could read. ONLY FOR THE RUN'S OWN HOSTS: it shows what of a member's goes by it."""
import asyncio
import contextlib
import json
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

log = (Path.home() / "passed.jsonl").open("a")


async def pour(source, into, kept=None):
    with contextlib.suppress(OSError):
        while data := await source.read(65536):
            if kept is not None and len(kept) < 65536:
                kept += data
            into.write(data)
            await into.drain()
    with contextlib.suppress(Exception):
        into.close()


async def one(reader, writer):
    kept, row = bytearray(), {"at": time.time()}
    try:
        head = await reader.readuntil(b"\r\n\r\n")
        method, where, version = head.split(b"\r\n")[0].decode().split(" ")
        if method == "CONNECT":
            host, port = where.rsplit(":", 1)
            row |= {"method": method, "host": host, "path": ""}
        else:
            to = urlsplit(where)
            host, port = to.hostname, to.port or 80
            path = to.path + (f"?{to.query}" if to.query else "")
            row |= {"method": method, "host": host, "path": path}
            # ONE REQUEST FOR A CONNECTION: the next one may be for another host, and is to be read again.
            lines = [line for line in head.split(b"\r\n")[1:-2] if not line.lower().startswith((b"connection:", b"proxy-connection:"))]
            head = b"\r\n".join([f"{method} {path} {version}".encode(), *lines, b"Connection: close", b"", b""])
            kept += head
        try:
            back, out = await asyncio.wait_for(asyncio.open_connection(host, int(port)), 5)
        except OSError:
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        if method == "CONNECT":
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        else:
            out.write(head)
        await asyncio.gather(pour(reader, out, None if method == "CONNECT" else kept), pour(back, writer))
    except (OSError, ValueError, asyncio.IncompleteReadError):
        pass
    finally:
        if len(row) > 1:
            log.write(json.dumps({**row, "sent": kept.decode(errors="replace")}) + "\n")
            log.flush()
        with contextlib.suppress(Exception):
            writer.close()


async def main():
    async with await asyncio.start_server(one, "0.0.0.0", int(sys.argv[1])) as server:
        await server.serve_forever()

asyncio.run(main())
