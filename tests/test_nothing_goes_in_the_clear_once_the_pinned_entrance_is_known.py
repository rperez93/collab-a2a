"""Once a member holds the certificate of its host's entrance on the network, nothing of it goes to a plain address there again; and a link can name that certificate.

A cut of a second was enough to have a member back at the plain address it had joined by, with its token, for hours; and a machine that had the host's old address and could still
reach the host passed the one question on, was believed, and was sent the token and the words (run between networks, 2026-12-27). To the holder of a certificate alone such a machine
is a wire. BETWEEN HOSTS it is shown by `benchmarks/hosts/stories.py no-plain`, with somebody listening on each one's wire; here every part is held by itself, and what is said to be of
the network is loopback."""
from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import ssl
import threading
import time
from pathlib import Path

import pytest

from collab import compatibility, routes, succession
from collab.client import away, host_term, onboard
from collab.client import hub_client as H
from collab.config import SessionProfile, session_dir
from collab.server import local_tls
from test_a_host_that_changed_is_sent_nothing_by_the_products_own_clients import (  # noqa: F401  (fixtures)
    INVITE, REFUSED, WORDS, Door, _carried, _typed, caller, door)
from test_a_member_is_not_moved_off_the_pinned_entrance_by_an_honest_cut import PLAIN, PUBLIC, SECURE, _answers, _signs_nothing
from test_a_plain_address_of_the_network_has_to_prove_its_host import KEY, WAYS, at, member  # noqa: F401  (fixtures)
from test_a_token_never_reaches_another_sessions_hub import MINE, TOKEN

OPEN_EVERYWHERE = "https://127.0.0.1:7701"          # what a hub that listens on all addresses says of its entrance


def _made(folder):
    """An entrance's certificate, made as the hub makes it; (context, PEM)."""
    folder.mkdir(parents=True, exist_ok=True)
    context = local_tls.server_context(folder, "127.0.0.1")
    if context is None:
        pytest.skip("openssl is not installed")
    return context, local_tls.read_certificate(folder)


@pytest.fixture(scope="module")
def certificates(tmp_path_factory):
    return [_made(tmp_path_factory.mktemp(name)) for name in ("host", "stranger")]


@pytest.fixture
def entrance():
    """`entrance(target, context)`: a protected entrance in front of a plain server, as the hub's own; its address."""
    loop, stop = asyncio.new_event_loop(), []
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()

    def one(target, context):
        made = local_tls.LocalTLS(target, "127.0.0.1", context)
        asyncio.run_coroutine_threadsafe(made.start(), loop).result(5)
        stop.append(made)
        return f"https://127.0.0.1:{made.port}"
    yield one
    for made in stop:
        asyncio.run_coroutine_threadsafe(made.close(), loop).result(10)
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)


def _holds(profile, pem, *, original=PLAIN, secure=SECURE, **more):
    """The state a member has after a join: written as the hub's answer is."""
    assert routes.remember(profile, {"session_id": profile.session_id, "secure_local_url": secure, "local_certificate": pem, "local_url": original,
                                     **more}, original_url=original)
    return profile


@pytest.fixture
def holder(tmp_path, monkeypatch, certificates):
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    profile = SessionProfile(session_id=MINE, url=SECURE, name="bob", host_name="ann", token=TOKEN, home=str(tmp_path / "home"))
    return lambda **more: _holds(profile, certificates[0][1], **more)


async def _chosen(profile):
    heard = []
    listening = routes.HEARD.set(heard)
    try:
        return await routes.select(profile), routes.worst(heard)
    finally:
        routes.HEARD.reset(listening)


# -- the listener's choice -------------------------------------------------------------------------------

async def test_a_member_that_cannot_reach_the_entrance_is_not_given_the_plain_address(holder, monkeypatch):
    """A firewall that lets the plain port alone through, or somebody who shuts the entrance to have the member back in the clear: from here the two look the same."""
    monkeypatch.setattr(routes, "ENTRANCE_AGAIN", 0.6)
    _answers(monkeypatch, (PLAIN, [True]))
    assert await _chosen(holder()) == ("", "entrance")


async def test_the_plain_port_is_asked_where_the_entrance_is_and_the_certificate_vouches_for_it(holder, monkeypatch):
    """A host that was updated had its entrance on another port, and its members had nowhere to go. What is found is kept, and the commands go there too."""
    moved = "https://192.168.1.50:7999"
    asked = _answers(monkeypatch, (PLAIN, [{"entrance": 7999}]), (moved, [True]))
    profile = holder()
    assert await _chosen(profile) == (moved, "")
    assert next(verify for address, verify, _ in asked if address == moved) is not True, "asked by the certificate that is kept, and no other"
    profile.url = moved
    assert "verify" in routes.options(profile) and routes.load(profile)["entrance_url"] == moved


async def test_a_false_port_leads_to_a_certificate_that_does_not_fit(holder, monkeypatch, entrance, certificates, at):  # noqa: F811
    """Whoever has the host's plain address can say any port, its own among them."""
    stranger = at("host")
    trap = entrance(stranger.url, certificates[1][0])
    monkeypatch.setattr(routes, "ENTRANCE_AGAIN", 1.0)
    monkeypatch.setattr(routes, "_host_port", lambda address, port: trap)
    monkeypatch.setattr(routes, "load", lambda profile, load=routes.load: {**load(profile), "entrance_url": trap})
    answered = routes.healthy

    async def healthy(address, session_id, **more):
        if address == PLAIN:
            more["says"].append({"entrance": 1})
            return True
        if address == SECURE:
            return False                        # nobody is at the port it had, and the real network is not asked
        return await answered(address, session_id, **more)
    monkeypatch.setattr(routes, "healthy", healthy)
    assert await _chosen(holder()) == ("", "entrance") and stranger.raw == []


async def test_no_time_is_spent_on_the_entrance_while_the_host_is_away(holder, monkeypatch):
    asked = _answers(monkeypatch)
    began = time.monotonic()
    assert await _chosen(holder()) == ("", "")
    assert time.monotonic() - began < 0.5 and [one for one, _, _ in asked] == [SECURE, PLAIN]


async def test_an_entrance_is_knocked_at_for_as_long_as_the_plain_address_is_asked_and_no_longer(holder, monkeypatch):
    """A machine that is off takes no connection and refuses none: what it costs is the time that both have."""
    left = []

    async def nobody(address, seconds):
        left.append(seconds)
        await asyncio.sleep(seconds)
        return False
    profile = holder()
    for plain, found in (([False], ""), ([True], SECURE)):
        _answers(monkeypatch, (PLAIN, plain), (SECURE, [True]))
        monkeypatch.setattr(routes, "_opens", nobody)
        before, began = asyncio.all_tasks(), time.monotonic()
        assert await routes._entrance(profile, routes.load(profile), 0.8) == found
        assert time.monotonic() - began < (0.1 if found else 0.35) and set(left) <= {0.2}
        await asyncio.sleep(0)
        assert asyncio.all_tasks() <= before, "none is left knocking"
    assert left


async def test_a_knock_is_closed_as_soon_as_it_was_answered():
    """Left open it kept one of the places that an entrance has, for as long as the listener that knocked runs."""
    gone = asyncio.Event()

    async def door(reader, writer):
        assert await reader.read() == b"", "and not a word is said"
        writer.close()
        gone.set()
    server = await asyncio.start_server(door, "127.0.0.1", 0)
    assert await routes._opens(f"https://127.0.0.1:{server.sockets[0].getsockname()[1]}", 2)
    await asyncio.wait_for(gone.wait(), 2)
    server.close()


async def test_an_entrance_that_was_just_named_is_tried_again_where_it_refused_at_first(holder, monkeypatch):
    """The host has this moment said, signed, that it is there: nobody has to take a connection first for the search to go on."""
    asked, profile = _answers(monkeypatch, (SECURE, [False, True])), holder()
    assert await routes._entrance(profile, routes.load(profile), 0.8, told=True) == SECURE
    assert [address for address, _, _ in asked] == [SECURE, SECURE], "and the plain address is asked nothing"


async def test_a_public_address_stays_a_way_in(holder, monkeypatch):
    _answers(monkeypatch, (PLAIN, [True]), (PUBLIC, [True]))
    assert (await _chosen(holder(public_url=PUBLIC)))[0] == PUBLIC


async def test_of_a_hub_on_all_addresses_the_entrance_is_beside_the_address_one_joined_by(holder, monkeypatch):
    """It says «https://127.0.0.1» of itself, which is this machine here. Its members never had the entrance at all, and stayed in the clear."""
    monkeypatch.setattr(routes, "ENTRANCE_AGAIN", 0.6)
    asked = _answers(monkeypatch, (PLAIN, [True]), ("https://192.168.1.50:7701", [True]))
    assert (await _chosen(holder(secure=OPEN_EVERYWHERE, entrance_open=True, entrance_port=7701)))[0] == "https://192.168.1.50:7701"
    assert asked


@pytest.mark.parametrize("host", ["203.0.113.9", "100.101.2.3", "desk.example"])
async def test_at_an_address_of_no_private_range_too(tmp_path, monkeypatch, certificates, host):
    """A machine of a provider's, or on an overlay network. The host's own word for such an address is not followed, so its certificate was thrown away with it."""
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    plain = f"http://{host}:7700"
    profile = SessionProfile(session_id=MINE, url=plain, name="bob", host_name="ann", token=TOKEN, home=str(tmp_path / "home"))
    _holds(profile, certificates[0][1], original=plain, secure=f"https://{host}:7701", entrance_open=True, entrance_port=7701)
    _answers(monkeypatch, (plain, [True]), (f"https://{host}:7701", [True]), ("https://198.51.100.1:7701", [True]))
    assert (await _chosen(profile))[0] == f"https://{host}:7701"
    routes.remember(profile, {"session_id": MINE, "secure_local_url": "https://198.51.100.1:7701", "local_certificate": certificates[0][1], "entrance_open": True,
                              "entrance_port": 7701})
    assert "https://198.51.100.1:7701" not in routes.entrances(routes.load(profile)), "beside an address of our own person's, and nowhere the host says"


async def test_a_member_from_before_learns_what_its_certificate_is_for_before_its_token_goes_out(holder, monkeypatch, certificates):
    """2.5.0 on all addresses said «https://127.0.0.1» and no more. At the first start after an update the token went to the plain address four times. HELD UNTIL NOW that the port in
    `/health` is enough, which nobody signs; what is signed is held in `test_the_host_signs_where_its_entrance_is.py`."""
    profile = holder(secure=OPEN_EVERYWHERE)

    async def signs(who, address):
        host_term.keep_entrance(who.dir, 7801, routes.pin_of(certificates[0][1]))
        return True
    monkeypatch.setattr(routes, "_signs_an_entrance", signs)
    asked = _answers(monkeypatch, (PLAIN, [{"entrance": 7801}]), ("https://192.168.1.50:7801", [True]))
    assert (await _chosen(profile))[0] == "https://192.168.1.50:7801" and routes.pinned(routes.load(profile))
    assert all(address != PLAIN or verify is True for address, verify, _ in asked)


async def test_a_hub_on_its_own_machine_alone_has_no_entrance_for_others(holder, monkeypatch):
    """Somebody led a port of their own to it. Its members hold a certificate, and no way to use it: they go on as they did, with the proof."""
    _answers(monkeypatch, (PLAIN, [True]))
    _signs_nothing(monkeypatch)
    assert (await _chosen(holder(secure=OPEN_EVERYWHERE)))[0] == PLAIN


@pytest.mark.parametrize("answer", [{}, {"secure_local_url": "", "local_certificate": ""}, {"secure_local_url": SECURE, "local_certificate": "no certificate"}])
def test_a_host_that_says_none_does_not_take_the_certificate_away(holder, certificates, answer):
    """Its entrance did not come up this time. Let go of, the member would have been back at the plain address."""
    profile = holder(entrance_open=True, entrance_port=7701)
    profile.url = PUBLIC
    routes.remember(profile, {"session_id": MINE, "public_url": PUBLIC, **answer})
    state = routes.load(profile)
    assert state["local_certificate"] == certificates[0][1] and routes.pinned(state) and state["public_url"] == PUBLIC


def test_a_member_from_before_is_held_to_it_too(holder):
    """What 2.5.0 wrote has none of the new words; its plain address may still be the one that is saved."""
    profile = holder()
    file = profile.dir / "routes.json"
    file.write_text(json.dumps({k: v for k, v in json.loads(file.read_text()).items() if not k.startswith("entrance")}))
    assert routes.pinned(routes.load(profile)) and host_term.known(profile.dir).pinned


# -- what is about to be sent ----------------------------------------------------------------------------

@pytest.fixture
def held(at, member, certificates):  # noqa: F811
    """(the host itself at the plain address, its member with the certificate and that address saved)."""
    host = at("host")
    return host, _holds(member(host.url), certificates[0][1])


@pytest.mark.parametrize("way", WAYS)
def test_nothing_is_sent_to_the_plain_address_were_it_the_host_itself(held, way, monkeypatch):
    """The listener and the commands alike, whatever address is saved. Not even a question: the answer would change nothing."""
    host, profile = held
    _answers(monkeypatch)                       # the address it joined by is one that this machine's own network may have
    with pytest.raises((*REFUSED, Exception)) as end:
        way(profile)
    assert host.raw == [] and "protected entrance" in str(end.value) and "collab status" in str(end.value)
    assert away.answered(end.value) == "entrance"


def test_the_approval_window_neither(held):
    from collab.client import passkey_adapter as adapter
    host, profile = held
    profile.participant_id = "p_abcdef12"

    async def go():
        transport = adapter.ApprovalTransport(profile)
        try:
            with pytest.raises(adapter.AdapterError):
                await transport.request("GET", "capabilities")
        finally:
            await transport.close()
    asyncio.run(go())
    assert host.raw == []


def test_the_words_do_not_send_anybody_to_a_fresh_plain_link():
    """Whoever can shut the entrance would like just that."""
    for said in (compatibility.ENTRANCE_ONLY, *away.ANSWERS["entrance"]):
        assert "fresh link" not in said and "new link" not in said
    assert "--pinned" in compatibility.ENTRANCE_ONLY and "another way than that address" in away.ANSWERS["entrance"][1]


# -- a link that names the certificate -------------------------------------------------------------------

PIN = "A" * 43


@pytest.mark.parametrize("link, read", [
    (f"https://192.168.1.20:7701#{INVITE}.{PIN}", ("https://192.168.1.20:7701", INVITE, PIN)),
    (f"https://192.168.1.20:7701#{INVITE}", ("https://192.168.1.20:7701", INVITE, "")),
    (f"http://192.168.1.20:7700#{INVITE}", ("http://192.168.1.20:7700", INVITE, "")),
    (f"https://192.168.1.20:7701#{INVITE}.{PIN[:-1]}", None), (f"https://192.168.1.20:7701#{INVITE}.", None), (f"https://192.168.1.20:7701#.{PIN}", None),
    (f"http://192.168.1.20:7701#{INVITE}.{PIN}", None), (f"https://192.168.1.20:7701#{INVITE}.{PIN}.{PIN}", None),
])
def test_a_link_is_read_whole_or_not_at_all(link, read):
    """Cut in its last part it was an ordinary link with half of an invite, and the certificate in it was asked for by nobody."""
    if read:
        assert onboard.split_link(link) == read
    else:
        with pytest.raises(ValueError, match="not copied whole"):
            onboard.split_link(link)


def test_a_pin_is_what_the_certificate_hashes_to_and_nothing_else_has_one(certificates):
    import base64
    import hashlib
    pem = certificates[0][1]
    assert routes.pin_of(pem) == base64.urlsafe_b64encode(hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).digest()).decode().rstrip("=")
    assert routes.pin_of(pem) != routes.pin_of(certificates[1][1]) and [routes.pin_of(one) for one in ("", "x", None)] == ["", "", ""]


def test_the_certificate_that_is_shown_is_judged_before_a_word_is_said(entrance, certificates, at):  # noqa: F811
    behind = at("host")
    where, pem = entrance(behind.url, certificates[0][0]), certificates[0][1]
    assert routes.fetch_pinned(where, routes.pin_of(pem)) == pem
    with pytest.raises(ValueError, match="its certificate is another one. Nothing was sent.*by another way than that address"):
        routes.fetch_pinned(where, routes.pin_of(certificates[1][1]))
    assert behind.raw == []


@pytest.mark.parametrize("how", ["nobody", "silent", "no TLS"])
def test_an_entrance_that_does_not_answer_costs_its_time_and_no_more(how):
    with contextlib.ExitStack() as stack:
        listening = stack.enter_context(contextlib.closing(socket.create_server(("127.0.0.1", 0))))
        port = listening.getsockname()[1]
        if how == "nobody":
            listening.close()
        elif how == "no TLS":
            threading.Thread(target=lambda: listening.accept()[0].sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n"), daemon=True).start()
        began = time.monotonic()
        with pytest.raises(ValueError, match="cannot be reached.*nothing was sent"):
            routes.fetch_pinned(f"https://127.0.0.1:{port}", PIN, timeout=0.5)
        assert time.monotonic() - began < 1.5


def test_the_command_joins_by_it_and_keeps_the_certificate(live_server, entrance, certificates, capsys):
    """A real hub behind its entrance. The invite, the name and the words go nowhere else, and neither does anything after them."""
    where, pem = entrance(live_server["base"], certificates[0][0]), certificates[0][1]
    link = f"{where}#{live_server['invite']}.{{}}"
    before = len(live_server["store"].participants())
    from collab import cli
    assert cli.main(["join", link.format(routes.pin_of(certificates[1][1])), "--name", "cal", "--no-daemon", "--no-update-check"]) == 1
    assert len(live_server["store"].participants()) == before and "its certificate is another one" in "".join(capsys.readouterr())
    assert cli.main(["join", link.format(routes.pin_of(pem)), "--name", "cal", "--no-daemon", "--no-update-check"]) == 0
    profile = SessionProfile.current()
    state = routes.load(profile)
    assert (profile.url, state["entrance_url"], state["original_user_url"], state["local_certificate"]) == (where, where, where, pem)
    assert cli.main(["send", "by the entrance"]) == 0
    assert asyncio.run(routes.select(profile)) == where


def test_whoever_is_there_a_moment_after_the_certificate_was_looked_at_is_judged_by_it_too(door, monkeypatch, entrance, certificates):  # noqa: F811
    """It is looked at on a connection of its own, and the invite goes on the next one."""
    somebody = door("host", key="")
    where, pem = entrance(somebody.url, certificates[1][0]), certificates[0][1]
    monkeypatch.setattr(routes, "fetch_pinned", lambda address, pin: pem)
    assert _typed(somebody, "another", link=f"{where}#{INVITE}.{routes.pin_of(pem)}") == 1
    assert somebody.raw == []


def test_that_the_entrance_is_shut_is_said_at_once(tmp_path):
    """The host's machine is there and one port of it is not: that is no link that comes back by itself in a minute, as a rule."""
    assert away.noted(tmp_path, gone=0.1, since=time.time(), ever=True, seq=0, how="entrance") is not None


@pytest.mark.parametrize("who, let_in", [("host", True), ("names no key", False), ("names the key, which anybody can read", False), ("signs with a key of its own", False)])
def test_a_link_with_another_certificate_does_not_get_the_saved_token_from_one_without_the_key(door, monkeypatch, entrance, certificates, who, let_in):  # noqa: F811
    """At the very address of ours: the host that made a new certificate shows the key it is known by, and whoever wrote such a link for themselves cannot."""
    somebody = door(who)
    where = entrance(somebody.url, certificates[1][0])
    profile = SessionProfile.load_from(session_dir(MINE))
    _holds(profile, certificates[0][1], original=where, secure=where)
    link = f"{where}#{INVITE}.{routes.pin_of(certificates[1][1])}"
    assert _typed(somebody, "me", link=link) == (0 if let_in else 1)
    assert ("token" in _carried(somebody)) is let_in and ("invite" in _carried(somebody)) is let_in


def test_a_member_that_joins_again_by_the_old_plain_link_goes_by_the_entrance(door, monkeypatch, entrance, certificates):  # noqa: F811
    """What a person does when their listener does not come back. The plain address is asked for the port, and is given nothing."""
    host = door("host")
    where = entrance(host.url, certificates[0][0])
    monkeypatch.setattr(routes, "pinned", lambda state: bool(state.get("local_certificate")))
    _holds(SessionProfile.load_from(session_dir(MINE)), certificates[0][1], original=host.url, secure=where)
    monkeypatch.setattr("collab.peers.is_loopback", lambda address: False)
    assert _typed(host, "me") == 0
    assert SessionProfile.load_from(session_dir(MINE)).url == where
    host.raw.clear()
    monkeypatch.setattr(routes, "ENTRANCE_AGAIN", 0.6)
    file = session_dir(MINE) / "routes.json"
    shut = json.loads(file.read_text())
    file.write_text(json.dumps({**shut, "secure_local_url": "https://127.0.0.1:9", "entrance_url": "https://127.0.0.1:9"}))
    assert _typed(host, "me") == 1 and _carried(host) == []


# -- the host's side -------------------------------------------------------------------------------------

def test_the_entrance_keeps_its_port_and_its_certificate_and_says_when_it_cannot(tmp_path):
    """A firewall is opened for one port, and a member that holds the certificate goes nowhere else. A real hub, on all addresses, three times."""
    import httpx
    from collab import protocol
    from test_a_saved_token_is_not_sent_to_another_sessions_hub_on_the_old_port import Person
    ann = Person(tmp_path, "ann")

    def up():
        end = time.monotonic() + 40
        while time.monotonic() < end:
            found = ann.record("hub.json")
            if found["secure_port"]:
                with contextlib.suppress(httpx.HTTPError):
                    return found, httpx.get(f"http://127.0.0.1:{found['port']}{protocol.EXT_PREFIX}/health", timeout=2).json().get("entrance")
            time.sleep(0.05)
        raise AssertionError("no entrance came up")

    def down():
        ann("kill")
        end = time.monotonic() + 20
        while ann.record("hub.json")["secure_port"] and time.monotonic() < end:
            time.sleep(0.05)
    try:
        done = ann("host", "--no-tunnel", "--no-daemon", "--no-update-check", "--keep", "--name", "ann", "--bind", "0.0.0.0")
        assert done.returncode == 0, done.stdout + done.stderr
        first, told = up()
        if first["secure_port"] == 0:
            pytest.skip("openssl is not installed")
        assert told == first["secure_port"]
        line = ann("url", "--pinned", "192.0.2.7").stdout.split()[2]
        assert onboard.split_link(line)[0] == f"https://192.0.2.7:{told}" and onboard.split_link(line)[2] == routes.pin_of(
            (Path(next(ann.home.rglob("local-tls.crt")))).read_text())
        assert ann("url", "--pinned", "desk.example:444").stdout.split()[2].startswith("https://desk.example:444#")
        assert ann("url", "--pinned", "not an address").returncode == 1 and ann("url").stdout.split()[2].startswith("http://"), "every other link stays what it was"
        down()
        assert ann("resume", first["session_id"], "--no-daemon").returncode == 0
        again, told = up()
        assert again["secure_port"] == told == first["secure_port"]
        assert ann("url", "--pinned", "192.0.2.7").stdout.split()[2].rpartition(".")[2] == line.rpartition(".")[2]
        down()
        with socket.create_server(("0.0.0.0", first["secure_port"])):
            assert ann("resume", first["session_id"], "--no-daemon").returncode == 0
            other, told = up()
        assert told == other["secure_port"] != first["secure_port"] and other["secure_port_was"] == other["secure_port"], "and there it is looked for next time: members have learnt of it by then"
        assert f"port {first['secure_port']}, by which members reach the protected entrance, could not be had" in "".join(
            path.read_text() for path in ann.home.rglob("hub.log"))
    finally:
        ann("kill")


def test_a_hub_that_hears_its_own_machine_alone_names_no_entrance_and_has_no_such_link(tmp_path):
    from test_a_saved_token_is_not_sent_to_another_sessions_hub_on_the_old_port import Person
    ann = Person(tmp_path, "ann")
    try:
        assert ann("host", "--no-tunnel", "--no-daemon", "--no-update-check", "--keep", "--name", "ann").returncode == 0
        import httpx
        from collab import protocol
        assert "entrance" not in httpx.get(f"http://127.0.0.1:{ann.record('hub.json')['port']}{protocol.EXT_PREFIX}/health", timeout=5).json()
        done = ann("url", "--pinned")
        assert done.returncode == 1 and "listens on this machine alone" in done.stdout + done.stderr
    finally:
        ann("kill")


def test_a_launched_agent_is_given_the_pinned_link_where_its_machine_has_one(holder, monkeypatch, certificates):
    """Its invite is new, and it would have crossed the network in the clear from a machine that knew better."""
    from types import SimpleNamespace

    from collab.client import station
    profile = holder()
    _answers(monkeypatch, (PLAIN, [True]), (SECURE, [True]))
    address = routes.for_a_newcomer(profile)
    pin = routes.newcomers_pin(profile, address)
    assert (address, pin) == (SECURE, routes.pin_of(certificates[0][1])) and routes.newcomers_pin(profile, PUBLIC) == ""
    monkeypatch.setattr(station, "_local_route", lambda session: (_ for _ in ()).throw(station._Outcome("unavailable", "network", "none here")))
    link, _ = station._way_in(SimpleNamespace(session_id=MINE, slots={}), {"slot": "s", "agent": "codex"}, {"url": address, "pin": pin, "invite": INVITE, "repo": "/r"})
    assert onboard.split_link(link) == (SECURE, INVITE, pin) and routes.hints(link) == {"session_id": MINE}
