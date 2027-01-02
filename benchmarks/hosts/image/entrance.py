#!/usr/local/bin/python3
"""An https:// address that leads to a port of this machine: `entrance.py LISTEN TARGET CERTIFICATE KEY`.

IN THE PLACE OF A TUNNEL OR A PERSON'S OWN WEB SERVER, which is what `collab standby serve --url` asks for. It changes no byte."""
import asyncio
import contextlib
import ssl
import sys

listen, target, certificate, key = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3], sys.argv[4]


async def pour(source, into):
    with contextlib.suppress(OSError, ssl.SSLError):
        while data := await source.read(65536):
            into.write(data)
            await into.drain()
    with contextlib.suppress(Exception):
        into.close()


async def one(reader, writer):
    try:
        back, out = await asyncio.open_connection("127.0.0.1", target)
    except OSError:
        writer.close()
        return
    await asyncio.gather(pour(reader, out), pour(back, writer))


async def main():
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(certificate, key)
    async with await asyncio.start_server(one, "0.0.0.0", listen, ssl=context) as server:
        await server.serve_forever()

asyncio.run(main())
