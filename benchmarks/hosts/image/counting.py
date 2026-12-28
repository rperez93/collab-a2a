#!/usr/local/bin/python3
"""Carries a plain port to a hub and counts what is asked on the way: `counting.py LISTEN HOST PORT`. To the hub all of them then come from
ONE address, which is the case in which its limits bite first. It writes one line for each request, with the hub's status, and keeps no header."""
import asyncio
import contextlib
import json
import sys
import time
from pathlib import Path

listen, host, port = int(sys.argv[1]), sys.argv[2], int(sys.argv[3])
log = (Path.home() / "counted.jsonl").open("a")


async def pour(source, into, seen):
    with contextlib.suppress(OSError):
        while data := await source.read(65536):
            seen(data)
            into.write(data)
            await into.drain()
    with contextlib.suppress(Exception):
        into.close()


async def one(reader, writer):
    asked = []

    def request(data):
        for line in data.split(b"\r\n"):
            if line.endswith(b" HTTP/1.1") and line.split(b" ")[0] in (b"GET", b"POST", b"PUT"):
                asked.append(line.split(b" ")[1].split(b"?")[0].decode())

    def answer(data):
        if data.startswith(b"HTTP/1.1 ") and asked:
            log.write(json.dumps({"at": time.time(), "path": asked.pop(0), "status": int(data[9:12])}) + "\n")
            log.flush()
    back, out = await asyncio.open_connection(host, port)
    await asyncio.gather(pour(reader, out, request), pour(back, writer, answer))


async def main():
    async with await asyncio.start_server(one, "0.0.0.0", listen) as server:
        await server.serve_forever()

asyncio.run(main())
