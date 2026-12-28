"""`collab consent enrol` with a browser, at a plain address of the network, against a host that signs for itself.

Its other tests stand at an `https://` address with a hub that signs nothing, and since 3.0 a member sends no token to a plain address of the network on
the word of such a one. So none of them played the way that a person at home goes: here the host answers on real connections, since each of them is asked
for the host's proof as it is opened."""
from __future__ import annotations

import asyncio
import json
import threading

import httpx
import pytest

from collab.client import approval, passkey_enrol
from collab.client.passkey_adapter import AdapterError
from test_a_host_that_changed_is_sent_nothing_by_the_products_own_clients import _carried
from test_a_plain_address_of_the_network_has_to_prove_its_host import Host, _said, member  # noqa: F401  (fixture)
from test_passkey_enrol import SyntheticHub
from test_passkey_enrol_from_the_terminal import _browser


class Enrols(Host):
    """The host, with the routes by which a key is enrolled."""

    def __init__(self, how):
        self.keys = SyntheticHub()
        super().__init__(how)

    def answer(self, conn, data):
        head, _, body = data.partition(b"\r\n\r\n")
        method, path, _ = head.split(b"\r\n")[0].decode().split(" ")
        if "/approval/" not in path:
            return super().answer(conn, data)

        async def ask():
            answered = await self.keys(httpx.Request(method, "http://host" + path, content=body))
            return answered.status_code, json.loads(b"".join([piece async for piece in answered.stream]))
        status, said = asyncio.run(ask())
        _said(self, conn, said, status)


@pytest.fixture
def enrols(member, monkeypatch):  # noqa: F811
    """(what became of it, the host) of a person who enrols a passkey at a host that answers as `how` says."""
    monkeypatch.setattr(approval, "_native_hello_platform", lambda: False)
    hosts = []

    def one(how):
        hosts.append(host := Enrols(how))
        profile = member(host.url)
        profile.participant_id = "p_original"
        return lambda: passkey_enrol.enrol_with_passkey(profile, opener=lambda url: threading.Thread(target=_browser, args=(url,), daemon=True).start() or True), host
    yield one
    for host in hosts:
        host.close()


def test_a_host_that_signs_is_sent_the_key(enrols):
    enrol, host = enrols("host")
    assert enrol()["status"] == "enrolled"
    assert [path for _, path, _ in host.keys.calls].count("enrol/finish") == 1 and "token" in _carried(host)


@pytest.mark.parametrize("how", ["names no key", "signs with a key of its own", "says again what the host said before"])
def test_whoever_does_not_is_sent_nothing(enrols, how):
    enrol, host = enrols(how)
    with pytest.raises(AdapterError, match="nothing was sent"):
        enrol()
    assert host.raw and host.keys.calls == [] and _carried(host) == []
