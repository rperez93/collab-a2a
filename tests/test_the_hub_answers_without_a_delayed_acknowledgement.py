"""The hub's connections send what they are given at once.

asyncio sets TCP_NODELAY only on a connection whose listening socket was made
with IPPROTO_TCP. The hub makes its own (`hub_main.claim_port`) and did not say
so, and an answer in two writes – head and body, as uvicorn sends them – waited
for the other side's delayed acknowledgement: 44.1 ms at the median on a kept
loopback connection, 1.1 ms since (a real hub, 40 requests, 2026-12-22).

The option is asked for, and no time is measured: a loaded machine takes 44 ms
for its own reasons.
"""
from __future__ import annotations

import asyncio
import socket
from types import SimpleNamespace

import pytest

from collab import hub_main


def _sends_at_once(listener) -> bool:
    async def ask():
        told = asyncio.get_running_loop().create_future()

        async def accepted(reader, writer):
            told.set_result(writer.get_extra_info("socket").getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY))
            writer.close()

        async with await asyncio.start_server(accepted, sock=listener):
            _, writer = await asyncio.open_connection(*listener.getsockname()[:2])
            try:
                return bool(await asyncio.wait_for(told, 10))
            finally:
                writer.close()

    return asyncio.run(ask())


@pytest.mark.parametrize("bind", ["127.0.0.1", "::1"])
def test_the_hubs_own_socket(bind):
    try:
        listener = hub_main.claim_port(SimpleNamespace(bind=bind, port=0))
    except OSError:
        pytest.skip(f"no {bind} on this machine")
    assert _sends_at_once(listener)


def test_the_tests_server_is_like_it(live_server):
    """Else every test through it waits, and one that times it fails."""
    import httpx
    import time
    with httpx.Client() as client:
        took = []
        for _ in range(20):
            began = time.perf_counter()
            client.get(f"{live_server['base']}/ext/collab/v1/health").read()
            took.append(time.perf_counter() - began)
    # THE LEAST of twenty: the delay is in every one, a busy machine is not.
    assert min(took) < 0.03, f"the fastest of twenty took {min(took) * 1000:.0f} ms"
