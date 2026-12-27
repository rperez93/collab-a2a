"""The proof at a plain address of the network, held in the clients as the product builds them, and in a join.

The reader of the first form took the rule out of each of the three clients and every test passed: they had put the question on a
client of their own. And `collab join` by the link one has, which is what a person does when their listener does not come back,
gave the saved token, the invite and the person's words to whoever had the host's address. Here every client is made by
the code that is shipped; the host is there first, and then somebody else is at its address, who knows what a hub tells anybody.

As in the file beside this one, the address is loopback and is SAID to be of the network."""
from __future__ import annotations

import asyncio
import json
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

import collab
from collab import compatibility, succession
from collab.client import away, host_term, onboard
from collab.client import hub_client as H
from collab.compatibility import KEY_UNREAD, NOT_SHOWN
from collab.config import SessionProfile, session_dir
from test_a_plain_address_of_the_network_has_to_prove_its_host import (  # noqa: F401  (fixtures)
    ANOTHER, KEY, WAYS, Host, _by_a_command, at, member)
from test_a_token_never_reaches_another_sessions_hub import MINE, TOKEN

STRANGER = "names the key, which anybody can read"
INVITE, WORDS = "inv-of-the-link", "what I am working on"
REFUSED = (H.HubError, httpx.HTTPError, RuntimeError)


def _carried(somebody):
    """What of the member's own reached whoever answered."""
    return sorted({what for raw in somebody.raw for what, text in (("token", TOKEN), ("invite", INVITE), ("words", WORDS)) if text.encode() in raw})


# -- the three clients (M2) ------------------------------------------------------------------------------

def test_the_commands_client_asks_again_when_somebody_else_is_there(at, member):  # noqa: F811
    host = at("host")
    profile = member(host.url)
    with H.HubClient(profile.url, profile.token, session=profile.session_id, state_dir=profile.dir) as hub:
        hub.participants()
        assert _carried(host) == ["token"]
        host.raw.clear()
        host.how = STRANGER
        with pytest.raises(REFUSED, match="whoever answers"):
            hub._request("POST", "/ext/collab/v1/messages", json={"text": WORDS})
    assert host.raw and _carried(host) == []


class Feeding(Host):
    """A host whose feed stays open, which `let_go` ends."""
    let_go = False

    def _one(self, conn):
        data = self.whole(conn)
        path = data.split(b" ")[1].decode().partition("?")[0] if data else ""
        if self.how == "host" and path.endswith("/events"):
            with conn:
                self.raw.append(data)
                conn.sendall(b"HTTP/1.1 200 X\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n: here\n\n")
                while not self.let_go:
                    time.sleep(0.02)
            return
        self.whole, whole = (lambda _conn: data), self.whole
        try:
            super()._one(conn)
        finally:
            self.whole = whole


def test_the_listener_asks_again_while_its_feed_has_not_noticed_and_after_it_has(tmp_path, member, monkeypatch):  # noqa: F811
    """The real `Daemon`: its feed is still open when the housekeeping's next request goes out, on a connection of its own."""
    from collab.client import daemon as d
    monkeypatch.setattr(d, "BACKOFF_START", 0.05)
    monkeypatch.setattr(d, "BACKOFF_CAP", 0.2)
    host = Feeding("host")
    profile = member(host.url)

    async def until(what, seconds=10.0):
        end = time.monotonic() + seconds
        while not what() and time.monotonic() < end:
            await asyncio.sleep(0.02)
        assert what()

    async def go():
        listener = d.Daemon(profile)
        task = asyncio.create_task(listener._connect_forever())
        try:
            await until(lambda: listener.state == "live")
            assert _carried(host) == ["token"]
            host.how = STRANGER
            host.raw.clear()
            await listener._fetch_snapshot(listener._http)
            assert listener.state == "live" and host.raw and _carried(host) == []
            host.let_go = True
            await until(lambda: listener.failures >= 3)
            assert _carried(host) == [], "and it goes on trying"
            assert listener._away_how == "not_shown"
            host.how, host.let_go = "host", False
            await until(lambda: listener.state == "live")
        finally:
            listener._stop.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    try:
        asyncio.run(go())
    finally:
        host.let_go = True
        host.close()


def test_the_approval_windows_client_asks_again(at, member):  # noqa: F811
    from collab.client import passkey_adapter as adapter
    host = at("host")
    profile = member(host.url)
    profile.participant_id = "p_abcdef12"

    async def go():
        transport = adapter.ApprovalTransport(profile)
        try:
            with pytest.raises(adapter.AdapterError):       # this one has no such page: the request reached it all the same
                await transport.request("GET", "capabilities")
            assert _carried(host) == ["token"]
            host.raw.clear()
            host.how = STRANGER
            with pytest.raises(adapter.AdapterError):
                await transport.request("GET", "capabilities")
        finally:
            await transport.close()
    asyncio.run(go())
    assert host.raw and _carried(host) == []


# -- the join (M1) ---------------------------------------------------------------------------------------

class Door(Host):
    """A host that lets one in; `becomes`: who is there from the first question for the session's proof that was answered."""
    becomes = ""

    def identity_for(self, query):
        answer = super().identity_for(query)
        if self.becomes:
            self.how, self.becomes = self.becomes, ""
        return answer

    def _one(self, conn):
        data = self.whole(conn)
        if data and data.split(b" ")[1].endswith(b"/join"):
            with conn:
                self.raw.append(data)
                out = json.dumps({"session_id": MINE, "name": json.loads(data.partition(b"\r\n\r\n")[2])["name"], "host": "h", "token": "new-token",
                                  "id": "p_1", "snapshot": {"seq": 0}}).encode()
                conn.sendall(f"HTTP/1.1 200 X\r\nContent-Type: application/json\r\nContent-Length: {len(out)}\r\nConnection: close\r\n\r\n".encode() + out)
            return
        whole, self.whole = self.whole, lambda _conn: data
        try:
            super()._one(conn)
        finally:
            self.whole = whole


@pytest.fixture
def door(tmp_path, monkeypatch, member):  # noqa: F811
    """`door(how)`: (whoever is at the address, the name of the membership saved from there, with its host's key)."""
    made = []

    def one(how, key=KEY[1], beside=False):
        somebody = Door(how)
        made.append(somebody)
        folder = session_dir(MINE)
        profile = SessionProfile(session_id=MINE, url=somebody.url, name="me", host_name="h", token=TOKEN, home=str(folder.parent.parent))
        profile.save()
        if key:
            host_term.remember(profile.dir, succession.Term(1, key), somebody.url)
        if beside:                                          # kept there by an earlier join, and nothing in its place
            kept = Path(profile.dir) / "before-20260101-000000"
            kept.mkdir()
            for file in list(Path(profile.dir).iterdir()):
                if file.is_file():
                    shutil.move(file, kept / file.name)
        return somebody
    yield one
    for somebody in made:
        somebody.close()


def _join(somebody, name):
    return onboard._let_in(somebody.url, INVITE, name, {"focus": WORDS}, None, "main", None)


@pytest.mark.parametrize("beside", [False, True], ids=["saved", "kept beside"])
@pytest.mark.parametrize("name", ["me", "another"])
@pytest.mark.parametrize("how", ["names no key", STRANGER, "says that it knows of no such question", "signs with a key of its own"])
def test_a_join_by_the_same_link_gives_a_stranger_nothing(door, how, name, beside):
    """What a person does when their listener does not come back. Under the saved name the token went with it; under another, the invite and
    the words, with no question asked at all."""
    somebody = door(how, beside=beside)
    with pytest.raises(H.HubError) as end:
        _join(somebody, name)
    assert somebody.raw and _carried(somebody) == []
    assert "nothing was joined" in str(end.value) and NOT_SHOWN in str(end.value), "and not «the host did not say which session»"


@pytest.mark.parametrize("beside", [False, True], ids=["saved", "kept beside"])
@pytest.mark.parametrize("name", ["me", "another"])
def test_the_host_itself_lets_its_member_in(door, name, beside):
    host = door("host", beside=beside)
    profile, _, _ = _join(host, name)
    assert (profile.session_id, profile.token) == (MINE, "new-token")
    assert _carried(host) == (["invite", "token", "words"] if name == "me" else ["invite", "words"])


@pytest.mark.parametrize("name", ["me", "another"])
def test_the_connection_that_carries_the_join_is_asked_too(door, name):
    """The host proves itself, and is gone by the next connection: the join's own was asked which session it is, and no more."""
    somebody = door("host")
    somebody.becomes = STRANGER
    with pytest.raises(H.HubError):
        _join(somebody, name)
    assert _carried(somebody) == []


def test_one_that_names_no_session_where_ours_was_is_sent_no_invite(door, monkeypatch):
    somebody = door(STRANGER)
    monkeypatch.setattr(H.HubClient, "health", lambda self: {"status": "ok"})
    with pytest.raises(H.HubError, match="whoever answers"):
        _join(somebody, "another")
    assert _carried(somebody) == []


@pytest.mark.parametrize("how", ["names no key", STRANGER])
def test_the_saved_token_is_not_even_chosen_for_a_stranger(door, how):
    """`host_session` learns the session's name first and what is kept of its host afterwards. The join's own question stands behind it,
    so without this the first door could be left open and nobody would see it."""
    somebody = door(how)
    with H.HubClient(somebody.url) as client, pytest.raises(H.HubError, match="whoever answers"):
        onboard._resume_proof(client, "me")
    somebody.how = "host"
    with H.HubClient(somebody.url) as client:
        assert onboard._resume_proof(client, "me") == TOKEN


def test_a_first_contact_is_joined_as_before(door):
    """With no key kept of that session there is nothing to hold anybody to."""
    assert _join(door("names no key", key=""), "another")[0].token == "new-token"


# -- the file with the key (M3) --------------------------------------------------------------------------

DAMAGED = {"empty": "", "cut off": "{", "nothing in it": "{}", "a list": "[]", "no usable key": '{"term": 1, "key": "x"}', "no term": '{"key": "x"}'}


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("what", [*DAMAGED, "not ours to read"])
def test_a_key_that_is_there_and_cannot_be_read_is_not_no_key(at, member, monkeypatch, way, what):  # noqa: F811
    """Each of them turned the rule off, and the token went to a stranger."""
    somebody = at(STRANGER)
    profile = member(somebody.url)
    file = Path(profile.dir) / host_term.FILE
    if what in DAMAGED:
        file.write_text(DAMAGED[what])
    else:
        opened = Path.open
        monkeypatch.setattr(Path, "open", lambda self, *a, **k: (_ for _ in ()).throw(PermissionError(13, "Permission denied"))
                            if self.name == host_term.FILE else opened(self, *a, **k))
    with pytest.raises(Exception) as end:
        way(profile)
    assert not somebody.leaked()
    assert str(file) in str(end.value) and KEY_UNREAD.partition("{")[0] in str(end.value)
    assert away.answered(end.value) == "key_unread"


@pytest.mark.parametrize("light", [False, True], ids=["a connection of httpx", "the light client's"])
@pytest.mark.parametrize("kept, said", [("{", "cannot be used"), ("", "is a former host")])
def test_each_connection_holds_both_by_itself(at, member, light, kept, said):  # noqa: F811
    """Without the check that goes before the first token: a listener's later connections have this alone."""
    from collab.client import asks_first, light_http
    somebody = at("host")
    profile = member(somebody.url, key="")
    if kept:
        (Path(profile.dir) / host_term.FILE).write_text(kept)
    else:
        host_term.remember(profile.dir, succession.Term(2, ANOTHER[1]), "http://192.0.2.9:7700")
    with pytest.raises((httpx.ConnectError, light_http.LightError), match=said):
        if light:
            light_http._get(profile, "/ext/collab/v1/participants", maximum=65536, token=profile.token, timeout=5, deadline=5)
        else:
            with httpx.Client() as client:
                asks_first.install(client, lambda: profile.url, lambda: MINE, lambda: host_term.known(profile.dir))
                client.get(profile.url + "/x", headers={"Authorization": f"Bearer {TOKEN}"})
    assert not somebody.leaked()


@pytest.mark.parametrize("name", ["me", "another"])
def test_nor_is_it_in_a_join(door, name):
    somebody = door(STRANGER)
    (session_dir(MINE) / host_term.FILE).write_text("{")
    with pytest.raises(H.HubError, match="cannot be used"):
        _join(somebody, name)
    assert _carried(somebody) == []


@pytest.mark.parametrize("way", WAYS)
def test_a_record_from_before_keys_is_still_none(at, member, way):  # noqa: F811
    """A term alone, by its shape: a build that knew of no keys wrote it, and such a member is served as it was."""
    host = at("names no key")
    profile = member(host.url)
    (Path(profile.dir) / host_term.FILE).write_text('{"term": 1, "at": 1, "url": "http://192.0.2.7:1"}')
    way(profile)
    assert host.leaked()


def test_elsewhere_a_damaged_file_stops_nobody_and_is_put_right(at, member, monkeypatch):  # noqa: F811
    """At https and on this machine nothing is asked of it, as before; and what the host proves there is written over the damage. One
    that cannot be read NOW is left: it may hold a higher term."""
    profile = member("http://192.0.2.7:1")
    file = Path(profile.dir) / host_term.FILE
    file.write_text("{")
    host_term.remember(profile.dir, succession.Term(1, KEY[1]), "x")
    assert host_term.known(profile.dir).key == KEY[1]
    before = file.read_text()
    monkeypatch.setattr(host_term, "_looked", lambda directory: (None, "Too many open files"))
    host_term.remember(profile.dir, succession.Term(1, ANOTHER[1]), "x")
    assert file.read_text() == before


# -- whose address it is (M4) ----------------------------------------------------------------------------

def test_an_address_that_can_be_bound_is_not_for_that_our_own(monkeypatch):
    """`net.ipv4.ip_nonlocal_bind`, on a machine with a floating address: any address can be bound, and the rule was off in silence."""
    monkeypatch.setattr(socket.socket, "bind", lambda self, where: None, raising=False)
    assert compatibility.in_the_open("http://192.0.2.7:7700") is True


@pytest.mark.skipif(not shutil.which("unshare") or not shutil.which("ip"), reason="needs unshare and ip")
@pytest.mark.parametrize("setting", ["0", "1"])
def test_it_is_so_under_the_systems_own_setting(setting):
    """In a network of its own, for IPv4 and IPv6: one address of ours, one of nobody's."""
    script = f"""set -e
ip link set lo up; ip link add d0 type dummy; ip link set d0 up
ip addr add 192.0.2.1/24 dev d0; ip -6 addr add 2001:db8::1/64 dev d0 nodad
echo {setting} > /proc/sys/net/ipv4/ip_nonlocal_bind; echo {setting} > /proc/sys/net/ipv6/ip_nonlocal_bind
exec {sys.executable} -c 'from collab.compatibility import in_the_open as o
print([o("http://%s:7700" % h) for h in ("192.0.2.1", "192.0.2.7", "[2001:db8::1]", "[2001:db8::7]")])'"""
    done = subprocess.run(["unshare", "--user", "--map-root-user", "--net", "--mount", "sh", "-c", "mount -t sysfs s /sys 2>/dev/null; " + script],
                          capture_output=True, text=True, timeout=30, env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "PYTHONPATH": str(Path(collab.__file__).parents[1])})
    if done.returncode and ("unshare" in done.stderr or "not permitted" in done.stderr or "Read-only" in done.stderr or "not supported" in done.stderr):
        pytest.skip(f"no network of its own here: {done.stderr[-120:]}")
    assert done.stdout.strip() == "[False, True, False, True]", done.stderr


# -- what a person is told, and what no connection can be asked (the shoulds) ----------------------------

@pytest.mark.parametrize("way", WAYS)
def test_a_former_host_is_still_called_one(at, member, way):  # noqa: F811
    """«The host may be off» was said of a session that had moved, and how to undo it was gone."""
    somebody = at("host")
    profile = member(somebody.url, key="")
    host_term.remember(profile.dir, succession.Term(2, ANOTHER[1]), "http://192.0.2.9:7700")
    with pytest.raises(Exception) as end:
        way(profile)
    assert not somebody.leaked()
    assert "is a former host of this session" in str(end.value) and str(Path(profile.dir) / host_term.FILE) in str(end.value)
    assert away.answered(end.value) == "moved"


@pytest.mark.parametrize("way", WAYS)
def test_a_machine_that_cannot_check_does_not_blame_the_host(at, member, monkeypatch, way):  # noqa: F811
    from collab import ed25519_check
    monkeypatch.setattr(ed25519_check, "cannot", lambda: "no OpenSSL here")
    monkeypatch.setattr(succession, "signed_by", lambda *args: False)
    host = at("host")
    with pytest.raises(Exception, match="this machine cannot check its signature"):
        way(member(host.url))
    assert not host.leaked()


@pytest.fixture
def proxied(at, member, monkeypatch):  # noqa: F811
    """(a proxy of the test's own on loopback, a member whose host is behind it at 192.0.2.7). The proxy answers for whoever is there."""
    proxy = at("host")
    monkeypatch.setenv("http_proxy", proxy.url)
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    return proxy, member("http://192.0.2.7:7700")


BEHIND = "add 192.0.2.7 to NO_PROXY"


@pytest.mark.parametrize("way", WAYS)
def test_nothing_goes_to_a_plain_address_by_a_proxy_were_it_the_host_itself(proxied, way):
    """A proof there binds nothing: the connection is the proxy's, and the next request may come out at another host."""
    proxy, profile = proxied
    with pytest.raises(Exception, match=BEHIND) as end:
        way(profile)
    assert proxy.raw and _carried(proxy) == []
    assert "HTTP_PROXY names" in str(end.value) and proxy.url not in str(end.value), "the variable, and not what it holds"
    assert away.answered(end.value) == "by_a_proxy"


def test_nor_once_the_host_has_changed_behind_it(proxied):
    """As it was shown: the proof was asked once, by a request, and then the host was another one. The message's words went to it."""
    proxy, profile = proxied
    with H.HubClient(profile.url, profile.token, session=profile.session_id, state_dir=profile.dir) as hub:
        hub.check_host()
        proxy.how = STRANGER
        with pytest.raises(H.WrongSession, match=BEHIND):
            hub._request("POST", "/ext/collab/v1/messages", json={"text": WORDS})
    assert _carried(proxy) == []


def test_the_listener_says_so_and_sends_nothing(proxied, tmp_path, monkeypatch):
    from collab.client import daemon as d
    monkeypatch.setattr(d, "BACKOFF_START", 0.05)
    monkeypatch.setattr(d, "BACKOFF_CAP", 0.2)
    proxy, profile = proxied

    async def go():
        listener = d.Daemon(profile)
        task = asyncio.create_task(listener._connect_forever())
        end = time.monotonic() + 10
        while listener.failures < 2 and time.monotonic() < end:
            await asyncio.sleep(0.02)
        listener._stop.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return listener
    listener = asyncio.run(go())
    assert listener.failures >= 2 and _carried(proxy) == []
    assert listener._away_how == "by_a_proxy"


@pytest.mark.parametrize("name", ["me", "another"])
def test_nor_does_a_join_go_by_a_proxy(door, monkeypatch, name):
    host = door("host")
    monkeypatch.setenv("http_proxy", host.url)
    for one in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(one, raising=False)
    profile = SessionProfile.load_from(session_dir(MINE))
    profile.url = "http://192.0.2.7:7700"
    profile.save()
    with pytest.raises(H.HubError, match=BEHIND):
        onboard._let_in(profile.url, INVITE, name, {"focus": WORDS}, None, "main", None)
    assert host.raw and _carried(host) == []


def test_one_that_keeps_no_key_goes_by_a_proxy_as_before(proxied):
    proxy, profile = proxied
    (Path(profile.dir) / host_term.FILE).unlink()
    _by_a_command(profile)
    assert _carried(proxy) == ["token"]


@pytest.mark.parametrize("asynchronous", [False, True])
def test_a_request_for_the_plain_address_does_not_go_once_the_client_is_at_the_entrance(at, member, asynchronous):  # noqa: F811
    """The listener's address became an `https://` one while a request built for the plain one waited for its connection."""
    from collab.client import asks_first
    somebody = at("names no key")
    profile = member(somebody.url)
    about = (lambda: "https://192.0.2.7:7701", lambda: MINE, lambda: host_term.known(profile.dir))
    headers = {"Authorization": f"Bearer {TOKEN}"}

    async def listener():
        async with httpx.AsyncClient() as client:
            asks_first.install(client, *about)
            await client.get(somebody.url + "/x", headers=headers)

    def command():
        with httpx.Client() as client:
            asks_first.install(client, *about)
            client.get(somebody.url + "/x", headers=headers)
    with pytest.raises(httpx.HTTPError):
        asyncio.run(listener()) if asynchronous else command()
    assert not somebody.leaked()


def test_the_status_says_that_somebody_else_answers():
    """«No connection to the session from here» was all of it, and the reason only in the log."""
    said = {"since": 1.0, "ever": True, "last_seq": 3, "how": away.answered(H.SessionUnproven(NOT_SHOWN))}
    assert "does not prove to be this session's host" in away.short(said, 2.0)
    assert "comes back by itself" in " ".join(away.lines(said, 2.0))
