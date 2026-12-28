#!/usr/local/bin/python3
"""Somebody at the host's old address who can still reach the host: `relay.py TO PORT…`. Each PORT is carried to the same one at TO, byte by byte, and all of it is written down."""
import asyncio
import contextlib
import sys
from pathlib import Path

to, seen = sys.argv[1], (Path.home() / "carried").open("ab", buffering=0)


async def pour(source, into):
    with contextlib.suppress(OSError):
        while data := await source.read(65536):
            seen.write(data)
            into.write(data)
            await into.drain()
    with contextlib.suppress(Exception):
        into.close()


async def main():
    def carry(port):
        async def one(reader, writer):
            try:
                back, out = await asyncio.open_connection(to, port)
            except OSError:
                return writer.close()
            await asyncio.gather(pour(reader, out), pour(back, writer))
        return one
    servers = [await asyncio.start_server(carry(int(port)), "0.0.0.0", int(port)) for port in sys.argv[2:]]
    await asyncio.gather(*(server.serve_forever() for server in servers))

asyncio.run(main())
