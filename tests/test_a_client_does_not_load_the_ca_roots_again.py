"""The public CA roots are loaded once a process, not once a client.

httpx builds a TLS context with every CA root for each client it makes, used or
not: 0.66 MiB and 3.6 ms of CPU, on a plain `http://` address too. The daemon
makes a client for every capability round, feed pass and outbox send. What they
left behind was the 5 MB by which a host's daemon – which makes more of them
early on – was over a guest's and over the plan's 60 MB, and most of what both
grew by: 60.5 to 64.1 MB in the host's first two and a half minutes, 53.0 to
54.5 in nine since (2026-12-22).

The memory itself is held by test_the_plans_budgets_hold_together: made and freed
one after another in one thread, as a test here would, the contexts reuse the
same space and nothing grows. It takes a daemon's threads, making them at once.
"""
from __future__ import annotations

import asyncio
import ssl

import httpx
import pytest

from collab import routes
from collab.client.hub_client import HubClient


@pytest.fixture
def loads(monkeypatch):
    """Every time CA roots are read into a context."""
    seen, real = [], ssl.create_default_context

    def counted(*args, **kw):
        seen.append(kw)
        return real(*args, **kw)

    monkeypatch.setattr(routes, "_PUBLIC_TRUST", [])
    monkeypatch.setattr(ssl, "create_default_context", counted)
    return seen


def test_twenty_clients_and_a_probe_load_the_roots_once(loads):
    for _ in range(20):
        HubClient("https://hub.invalid", "t").close()
    assert asyncio.run(routes.healthy("http://127.0.0.1:1", "s_1")) is False
    assert len(loads) == 1


def test_the_shared_trust_still_verifies(loads):
    """Shared, not weakened: names and certificates are checked as httpx's own."""
    shared, own = routes.shared_trust(), httpx.create_ssl_context()
    assert shared.verify_mode == own.verify_mode == ssl.CERT_REQUIRED
    assert shared.check_hostname and own.check_hostname
    assert shared.cert_store_stats() == own.cert_store_stats()
    assert shared.cert_store_stats()["x509_ca"] > 50


def test_a_pin_is_never_exchanged_for_the_public_roots():
    pinned = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    assert routes.shared_trust(pinned) is pinned
    assert routes.shared_trust(False) is False
    client = HubClient("https://127.0.0.1:1", "t", verify=pinned)
    try:
        assert client._client._transport._pool._ssl_context is pinned
    finally:
        client.close()

