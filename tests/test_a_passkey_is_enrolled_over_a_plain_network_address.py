"""`collab consent enrol` with a browser, at a plain address of the network, against a host that signs for itself.

Its other tests stand at an `https://` address with a hub that signs nothing, and since 3.0 a member sends no token to a plain address of the network on
the word of such a one. So none of them played the way that a person at home goes: here the host answers on real connections, since each of them is asked
for the host's proof as it is opened."""
from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace

import httpx
import pytest

from collab import cli, routes
from collab.client import approval, passkey_enrol
from collab.client.passkey_adapter import AdapterError
from test_a_host_that_changed_is_sent_nothing_by_the_products_own_clients import _carried
from test_a_plain_address_of_the_network_has_to_prove_its_host import _said, member  # noqa: F401  (fixture)
from test_nothing_goes_in_the_clear_once_the_pinned_entrance_is_known import certificates, entrance  # noqa: F401  (fixtures)
from test_passkey_enrol import SyntheticHub
from test_passkey_enrol_from_the_terminal import _browser
from test_the_host_signs_where_its_entrance_is import Signs, _on_disk, network  # noqa: F401  (fixture)


class Enrols(Signs):
    """The host, with the routes by which a key is enrolled; as `Signs`, it says where its entrance is once it has one (`named`)."""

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
        if path.endswith("/capabilities"):
            said["supported_methods"] = ["passkey"]             # what the command goes by
        _said(self, conn, said, status)


@pytest.fixture
def enrols(member, monkeypatch):  # noqa: F811
    """(what became of it, the host) of a person who enrols a passkey at a host that answers as `how` says."""
    monkeypatch.setattr(approval, "_native_hello_platform", lambda: False)
    hosts = []

    def one(how):
        hosts.append(host := Enrols(how))
        profile = member(host.url)
        profile.participant_id = "p_" + "a" * 12
        host.profile = profile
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


def test_the_first_command_after_an_update_enrols_it_by_the_entrance_at_the_first_try(enrols, network, entrance, certificates, monkeypatch, capsys):  # noqa: F811
    """The command asks the hub what it supports, and that request moves a member that 2.x left to its host's entrance. The enrolment behind it was handed the profile as it had been read
    before: «The saved address does not answer as this session's hub», said of the member's own host, and typed a second time it worked."""
    import webbrowser
    _, plain = enrols("host")
    _, behind = enrols("host")
    where = entrance(behind.url, certificates[0][0])
    plain.named = behind.named = (int(where.rpartition(":")[2]), routes.pin_of(certificates[0][1]))
    profile = plain.profile
    profile.save(make_current=False)
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: profile)
    monkeypatch.setattr(approval, "_hello", lambda: SimpleNamespace(available=lambda: False))
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda *words: "y")
    monkeypatch.setattr(webbrowser, "open_new", lambda url: threading.Thread(target=_browser, args=(url,), daemon=True).start() or True)
    assert profile.url == plain.url
    assert cli.main(["consent", "enrol"]) == 0, capsys.readouterr()
    assert _on_disk(profile).url == where and [path for _, path, _ in behind.keys.calls].count("enrol/finish") == 1
    assert plain.raw and _carried(plain) == [] and plain.keys.calls == [], "and to the plain address nothing but the public questions"
