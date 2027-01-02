"""A member believes what is said of its host's protected entrance from the host alone, keeps it in two places, and is told the truth where it cannot get in.

An independent read of «nothing in the clear once the entrance is known» found the rule itself held, and seven ways round it. One unproved answer to a public question had a
member take a plain address for one it must never go to, for good. An updated member's listener sent its token to the plain address up to five times by itself. With `routes.json`
deleted, cut off or without its certificate a member was one that had never had an entrance. The word of the host is SIGNED now, with the key that the member keeps. Between
machines with somebody listening on the wire: the reader's probes. Here each part is held by itself, and what is said to be of the network is loopback."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl

import pytest

from collab import compatibility, routes, succession
from collab.client import away, host_term, light_http, unreached
from collab.client import hub_client as H
from collab.config import SessionProfile, session_dir
from test_a_host_that_changed_is_sent_nothing_by_the_products_own_clients import INVITE, REFUSED, Door, _carried, _typed, door  # noqa: F401  (fixture)
from test_a_member_is_not_moved_off_the_pinned_entrance_by_an_honest_cut import PLAIN, SECURE, _answers, _signs_nothing
from test_a_plain_address_of_the_network_has_to_prove_its_host import (  # noqa: F401  (fixtures)
    ANOTHER, HASH, KEY, Host, _by_a_command, _by_the_listener, _by_the_status_line, _said, at, member)
from test_a_token_never_reaches_another_sessions_hub import MINE, TOKEN
from test_nothing_goes_in_the_clear_once_the_pinned_entrance_is_known import (  # noqa: F401  (fixtures)
    OPEN_EVERYWHERE, _chosen, _holds, certificates, entrance, holder)

#: Before a test shortens it.
SHIPPED = routes.ENTRANCE_AGAIN


class Signs(Door):
    """A host that says where its entrance is; `signs` how, None for not at all."""
    named, signs = None, "itself"

    def identity_for(self, query):
        status, body = super().identity_for(query)
        if self.named is None or status != 200:
            return status, body
        asked = dict(parse_qsl(query))
        real = succession.answer(asked, session=MINE, term=1, key=KEY, token_hash=HASH, entrance=self.named)
        if self.signs == "itself":
            return 200, {**body, **real}
        if self.signs == "a stranger, all of it":
            return 200, {**body, **succession.answer(asked, session=MINE, term=1, key=ANOTHER, entrance=self.named)}
        said = {name: real[name] for name in ("entrance", "entrance_signature") if name in real}
        if self.signs == "nobody":
            said.pop("entrance_signature", None)
        elif self.signs == "another key":
            said = {name: value for name, value in succession.answer(asked, session=MINE, term=1, key=ANOTHER, entrance=self.named).items() if name in said}
        elif self.signs == "another number":
            said = {name: value for name, value in succession.answer({**asked, "nonce": "0" * 32}, session=MINE, term=1, key=KEY, entrance=self.named).items() if name in said}
        elif self.signs == "and was changed":
            said["entrance"] = {**said["entrance"], "port": 1}
        return 200, {**body, **said}


@pytest.fixture
def network(monkeypatch):
    """What is loopback here is another machine's, and a shut entrance is waited for briefly."""
    monkeypatch.setattr("collab.peers.is_loopback", lambda address: False)
    monkeypatch.setattr(routes, "ENTRANCE_AGAIN", 1.6)
    for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def both(network, entrance, certificates):  # noqa: F811
    """(the host at its plain address, the same host as it is behind its entrance, that entrance's address)."""
    plain, behind = Signs("host"), Signs("host")
    where = entrance(behind.url, certificates[0][0])
    plain.named = behind.named = (int(where.rpartition(":")[2]), routes.pin_of(certificates[0][1]))
    yield plain, behind, where
    plain.close()
    behind.close()


def _on_disk(profile):
    return SessionProfile.load_from(profile.dir)


# -- the signed word (M2) --------------------------------------------------------------------------------

@pytest.mark.parametrize("key", [KEY[1], ""], ids=["keeps the key", "a first contact"])
@pytest.mark.parametrize("holds", [False, True], ids=["no certificate", "a certificate, and not known of what"])
def test_a_member_from_before_goes_in_by_the_entrance_with_its_first_command(both, member, certificates, key, holds):  # noqa: F811
    """After an update the first command, or the listener by itself, sent the token to the plain address, since that is where it learnt by which certificate to come."""
    plain, behind, where = both
    profile = member(plain.url, key)
    profile.save(make_current=False)
    if holds:
        routes.remember(profile, {"session_id": MINE, "secure_local_url": "https://127.0.0.1:9", "local_certificate": certificates[0][1]}, original_url=plain.url)
        file = profile.dir / "routes.json"
        file.write_text(json.dumps({**json.loads(file.read_text()), "secure_local_url": ""}))
        (profile.dir / host_term.FILE).unlink()
        if key:
            host_term.remember(profile.dir, succession.Term(1, key), plain.url)
        assert not routes.pinned(routes.load(profile))
    _by_a_command(profile)
    assert plain.raw and _carried(plain) == [] and _carried(behind) == ["token"]
    assert _on_disk(profile).url == where and host_term.entrance(profile.dir)["pin"] == plain.named[1]
    plain.raw.clear()
    _by_the_status_line(_on_disk(profile))
    assert plain.raw == [], "and what reads for the dashboard goes there from then on"


def _by_the_listeners_choice(profile):
    assert asyncio.run(routes.select(profile)).startswith("https://")


@pytest.fixture
def as_shipped(both, monkeypatch):  # noqa: F811
    """`both`, with the product's own time for the search; `(late)`: the plain address answers «are you there» after so many seconds, None for never."""
    monkeypatch.setattr(routes, "ENTRANCE_AGAIN", SHIPPED)
    answer, over = Signs.answer, threading.Event()

    def late(seconds):
        def one(self, conn, data):
            if self is both[0] and b"/health " in data[:200]:
                over.wait(seconds)
            answer(self, conn, data)
        monkeypatch.setattr(Signs, "answer", one)
        return both
    yield late
    over.set()


def _asked(host):
    return [data.split(b" ")[1].partition(b"?")[0].rpartition(b"/")[2].decode() for data in host.raw]


@pytest.mark.parametrize("way,late", [(_by_a_command, 0.6), (_by_a_command, None), (_by_the_listeners_choice, 1.2)], ids=["a command, 0.6 s", "a command, never", "a listener, 1.2 s"])
@pytest.mark.parametrize("kept", [False, True], ids=["no routes kept", "routes kept"])
def test_a_host_that_has_just_said_it_is_not_asked_again_whether_it_is_there(as_shipped, member, way, late, kept):  # noqa: F811
    """The search asked the plain address once more, for a quarter of its time, and took a slow answer for a host that is away: with the entrance named a moment
    before, and open, a member was refused with «nothing is sent there any more» (GitHub, 2026-12-30; a host that took 0.6 s refused every command)."""
    plain, behind, where = as_shipped(late)
    profile = member(plain.url)
    profile.save(make_current=False)
    if kept:
        routes.remember(profile, {"session_id": MINE}, original_url=plain.url)
        assert routes.load(profile) and not routes.pinned(routes.load(profile))
    way(profile)
    assert _carried(plain) == [] and host_term.entrance(profile.dir)["pin"] == plain.named[1]
    assert _asked(plain).count("health") == (way is _by_the_listeners_choice), "and it is asked no more than before"


@pytest.mark.parametrize("late", [0.6, None], ids=["0.6 s", "never"])
def test_an_entrance_that_something_else_heard_of_lets_the_first_command_in(as_shipped, member, late):  # noqa: F811
    """A dashboard was open during the update: what reads for it hears of the entrance, writes it down and goes nowhere. Each command asked the plain address first from
    then on, for half a second, and was refused for as long as the host took longer; without a listener for good."""
    plain, behind, where = as_shipped(late)
    profile = member(plain.url)
    profile.save(make_current=False)
    with pytest.raises(light_http.LightError):
        _by_the_status_line(profile)
    assert host_term.entrance(profile.dir) and _on_disk(profile).url == plain.url
    plain.raw.clear()
    _by_a_command(_on_disk(profile))
    for _ in range(2):
        now = _on_disk(profile)
        with H.HubClient(now.url, now.token, session=MINE, state_dir=now.dir, **routes.options(now)) as hub:
            hub.participants()
    assert _on_disk(profile).url == where and _carried(plain) == [] and _carried(behind) == ["token"]
    assert _asked(plain) == ["health"], "the one question, and only of the first command"


def test_a_host_that_is_slow_at_its_entrance_too_lets_it_in(as_shipped, member, monkeypatch):  # noqa: F811
    plain, behind, where = as_shipped(0.6)
    answer = Signs.answer

    def slow(self, conn, data):
        if self is behind and b"/health " in data[:200]:
            time.sleep(0.6)
        answer(self, conn, data)
    monkeypatch.setattr(Signs, "answer", slow)
    profile = member(plain.url)
    profile.save(make_current=False)
    host_term.keep_entrance(profile.dir, *plain.named, joined_by=plain.url)
    _by_a_command(profile)
    assert _on_disk(profile).url == where


@pytest.mark.parametrize("plains,entrances,most", [("off", "off", 0.4), ("silent", "off", 0.9), ("silent", "silent", 2.9)])
def test_a_host_that_is_away_costs_a_command_no_more_for_an_entrance_that_is_known(network, member, monkeypatch, plains, entrances, most):  # noqa: F811
    """Measured on 2026-12-30: 0.00, 0.50 and 2.26 s. The third was 0.50 before the entrance was knocked at: somebody takes the connection there, and is waited for."""
    monkeypatch.setattr(routes, "ENTRANCE_AGAIN", SHIPPED)
    with socket.socket() as one, socket.socket() as other:
        for at_port, how in ((one, plains), (other, entrances)):
            at_port.bind(("127.0.0.1", 0))
            if how == "silent":
                at_port.listen(8)
        profile = member(f"http://127.0.0.1:{one.getsockname()[1]}")
        profile.save(make_current=False)
        host_term.keep_entrance(profile.dir, other.getsockname()[1], "A" * 43, joined_by=profile.url)
        began = time.monotonic()
        with pytest.raises(REFUSED) as end:
            _by_a_command(profile)
        assert time.monotonic() - began < most
        assert plains == "off" or "run the command once more" in str(end.value)


@pytest.mark.parametrize("held", [False, True], ids=["no certificate", "its certificate held"])
@pytest.mark.parametrize("how", ["nobody there", "never a word", "another certificate", "another session", "no proof of the session"])
def test_an_entrance_that_proves_nothing_is_not_believed_for_the_hosts_word(as_shipped, member, entrance, certificates, monkeypatch, how, held):  # noqa: F811
    """WHEN it is tried has changed, and not WHAT is believed. And it ends in its time, in words that say what helps where it was a single moment."""
    plain, behind, where = as_shipped(0)
    with contextlib.ExitStack() as left:
        if how in ("nobody there", "never a word"):
            silent = left.enter_context(socket.socket())
            silent.bind(("127.0.0.1", 0))
            if how == "never a word":
                silent.listen(8)
            plain.named = (silent.getsockname()[1], plain.named[1])
        elif how == "another certificate":
            plain.named = (int(entrance(behind.url, certificates[1][0]).rpartition(":")[2]), plain.named[1])
        else:
            answer = Signs.answer

            def other(self, conn, data):
                if self is behind and (b"/health " if how == "another session" else b"/identity?") in data[:300]:
                    return _said(self, conn, {"status": "ok", "session_id": "s_another1"})
                return answer(self, conn, data)
            monkeypatch.setattr(Signs, "answer", other)
        profile = member(plain.url)
        profile.save(make_current=False)
        if held:
            routes.remember(profile, {"session_id": MINE, "secure_local_url": "https://127.0.0.1:9", "local_certificate": certificates[0][1]}, original_url=plain.url)
            file = profile.dir / "routes.json"
            file.write_text(json.dumps({**json.loads(file.read_text()), "secure_local_url": ""}))
            (profile.dir / host_term.FILE).unlink()
            host_term.remember(profile.dir, succession.Term(1, KEY[1]), plain.url)
            assert routes.load(profile)["local_certificate"] and not routes.pinned(routes.load(profile))
        began = time.monotonic()
        with pytest.raises(REFUSED) as end:
            _by_a_command(profile)
        assert time.monotonic() - began < SHIPPED / 2 + 1.5
        assert _carried(plain) == [] and _carried(behind) == []
        assert "health" not in _asked(plain)
        assert how == "no proof of the session" or "run the command once more" in str(end.value)


@pytest.mark.parametrize("way", [_by_the_status_line, _by_the_listener])
@pytest.mark.parametrize("key", [KEY[1], ""], ids=["keeps the key", "a first contact"])
def test_whoever_does_not_go_in_itself_sends_nothing_either(both, member, way, key):  # noqa: F811
    plain, _, _ = both
    profile = member(plain.url, key)
    with pytest.raises((*REFUSED, light_http.LightError)) as end:
        way(profile)
    assert plain.raw and _carried(plain) == [] and away.answered(end.value) == "entrance"
    assert host_term.known(profile.dir).pinned, "known from then on"


async def test_the_listener_chooses_the_entrance_the_first_time(both, member):  # noqa: F811
    plain, behind, where = both
    profile = member(plain.url)
    assert (await _chosen(profile))[0] == where and _carried(plain) == []


@pytest.mark.parametrize("signs", ["nobody", "another key", "another number", "and was changed"])
@pytest.mark.parametrize("key", [KEY[1], ""], ids=["keeps the key", "a first contact"])
@pytest.mark.parametrize("way", [_by_a_command, _by_the_status_line, _by_the_listener])
def test_an_answer_without_the_hosts_signed_word_on_its_entrance_is_no_proof(both, member, way, signs, key):  # noqa: F811
    """A machine in between took the word out, or put one of its own there, and the member went on in the clear, as with a host that has no entrance. It is part of the proof."""
    plain, _, _ = both
    plain.signs = signs
    profile = member(plain.url, key)
    with pytest.raises((*REFUSED, light_http.LightError)) as end:
        way(profile)
    assert plain.raw and _carried(plain) == [] and compatibility.NOT_WHOLE in str(end.value) and away.answered(end.value) == "not_whole"
    assert "fresh link" not in str(end.value) and "collab url --pinned" in str(end.value)
    assert host_term.entrance(profile.dir) == {} and not routes.pinned(routes.load(profile)), "and nothing is written down"


@pytest.mark.parametrize("way", [_by_a_command, _by_the_status_line, _by_the_listener])
@pytest.mark.parametrize("key", [KEY[1], ""], ids=["keeps the key", "a first contact"])
def test_a_host_that_signs_that_it_has_none_is_served_by_its_proof(at, member, way, key):  # noqa: F811
    """A hub on its own machine alone, reached by a port that somebody forwards: it says «none», and its member goes on there as it did."""
    host = at("host")
    way(member(host.url, key))
    assert _carried(host) == ["token"]


@pytest.mark.parametrize("major, says", [(2, "It says that it runs Collab 2.x"), (compatibility.PROTOCOL_MAJOR, ""), (99, "")])
def test_a_host_that_says_that_it_is_an_older_one_is_told_of_as_saying_so(both, member, monkeypatch, major, says):  # noqa: F811
    """Right after an update that is the reason, as a rule. NOT with the protocol's advice to go back to the older collab: that is what somebody in between would like to be done on their word."""
    from collab import protocol
    plain, _, _ = both
    plain.signs = "nobody"
    peers = compatibility.advertisement()
    usual = type(plain).answer

    def answer(self, conn, data):
        if data.split(b" ")[1].endswith(b"/compatibility"):
            body = json.dumps({**peers, "protocol_major": major}).encode()
            conn.sendall(b"HTTP/1.1 200 X\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
        else:
            usual(self, conn, data)
    monkeypatch.setattr(type(plain), "answer", answer)
    with pytest.raises(REFUSED) as end:
        _by_a_command(member(plain.url))
    said = str(end.value)
    assert compatibility.NOT_WHOLE in said and (says in said if says else said.endswith(compatibility.NOT_WHOLE)) and _carried(plain) == []
    assert not says or "Do not put an older collab on this machine" in said and "git checkout" not in said and protocol.EXT_PREFIX not in said
    assert away.answered(end.value) == "not_whole" and "not_whole" in away.AT_ONCE


def test_none_and_nothing_said_are_not_the_same():
    question = succession.Question(TOKEN)
    asked = dict(parse_qsl(question.query[1:]))
    said = succession.answer(asked, session=MINE, term=1, key=KEY, token_hash=HASH)
    assert said["entrance"] is None and question.entrance(said, MINE, 1, succession.Term(1, KEY[1])) == {} == question.entrance(said, MINE, 1, 0)
    for broken in ({name: value for name, value in said.items() if name != "entrance"}, {name: value for name, value in said.items() if name != "entrance_signature"},
                   {**said, "entrance": {"port": 7701, "pin": "A" * 43}}, {**said, "entrance": {}}, {**said, "entrance": False}, {**said, "entrance_signature": said["signature"]}):
        assert question.entrance(broken, MINE, 1, succession.Term(1, KEY[1])) is None


def test_nor_does_one_that_a_stranger_signed_with_a_key_of_its_own(both, member):  # noqa: F811
    """To a member that keeps no key yet anybody can name one. The answer has to show that it knows the token as well, or the member would hold a stranger's certificate from then on."""
    plain, behind, _ = both
    plain.signs = "a stranger, all of it"
    profile = member(plain.url, "")
    with pytest.raises(REFUSED):
        _by_a_command(profile)
    assert host_term.entrance(profile.dir) == {} and behind.raw == [] and _carried(plain) == []


@pytest.mark.parametrize("way", [_by_a_command, _by_the_status_line, _by_the_listener])
def test_what_a_member_without_a_key_says_before_the_host_has_shown_that_it_knows_its_token(at, member, way):  # noqa: F811
    """A number that is new each time, and a digest of the digest of its token: the same one each time, so that whoever reads along can tell it is the same member, and no more. It leads
    back to neither the token nor the digest that the host's answer is keyed with."""
    somebody = at("names no key")
    profile = member(somebody.url, "")
    for _ in range(2):
        with pytest.raises((*REFUSED, light_http.LightError)):
            way(profile)
    said = b"\n".join(somebody.raw).decode()
    asked = [dict(parse_qsl(line.split(" ")[1].partition("?")[2])) for line in said.splitlines() if "/identity?" in line]
    assert asked and all(set(one) == {"nonce", "who"} and one["who"] == succession.who(HASH) for one in asked)
    assert len({one["nonce"] for one in asked}) == len(asked)
    assert TOKEN not in said and HASH not in said and "authorization" not in said.lower()


@pytest.mark.parametrize("guess", ["the name it asked by", "another token", "an answer to another number", "the host's own answer, under another key"])
def test_whoever_answers_in_the_hosts_place_gets_no_further_by_trying(guess):
    """Each answer is one try at 256 bits, and what comes of it is that nothing is sent. Of the host's own answer nothing can be put under another key or another entrance."""
    question = succession.Question(TOKEN)
    asked = dict(parse_qsl(question.query[1:]))
    keyed = {"the name it asked by": asked["who"], "another token": hashlib.sha256(b"another").hexdigest()}.get(guess, HASH)
    said = succession.answer({**asked, "nonce": "0" * 32} if guess == "an answer to another number" else asked, session=MINE, term=1,
                             key=KEY if guess.startswith("the host") else ANOTHER, token_hash=keyed)
    if guess.startswith("the host"):
        own = succession.answer(asked, session=MINE, term=1, key=ANOTHER)
        said = {**own, "first": said["first"]}
    assert question.believed(said, MINE, 1, 0) is None and question.entrance(said, MINE, 1, 0) is None


async def test_one_unproved_answer_to_the_public_question_is_not_written_down(holder, monkeypatch):  # noqa: F811
    """M1. A hub on its own machine alone, led to by somebody's own port: its member holds the certificate and rightly stays at the plain address. Whoever answered there ONCE and named a
    port had it written down that the entrance is on the network, and the member was out for good when the true host was back."""
    monkeypatch.setattr(compatibility, "in_the_open", lambda address: address.startswith("http://"))
    profile = holder(secure=OPEN_EVERYWHERE)
    _answers(monkeypatch, (PLAIN, [{"entrance": 1}, True]))
    _signs_nothing(monkeypatch)
    for _ in range(2):
        assert (await _chosen(profile))[0] == PLAIN
        assert not routes.pinned(routes.load(profile)) and host_term.entrance(profile.dir) == {}


def test_a_returning_member_joins_by_the_entrance_though_its_link_is_the_plain_one(door, network, entrance, certificates):  # noqa: F811
    """Left by an older version, it knew of no entrance: the invite, the words and the saved token went with the join."""
    host = door("host")
    behind = Signs("host")
    where = entrance(behind.url, certificates[0][0])
    named = int(where.rpartition(":")[2]), routes.pin_of(certificates[0][1])
    honest = type(host).identity_for
    host.__class__ = type("Named", (Signs,), {"named": named, "identity_for": Signs.identity_for})
    assert honest is not None
    try:
        assert _typed(host, "me") == 0
        assert _carried(host) == [] and _carried(behind) == ["invite", "token", "words"]
    finally:
        behind.close()


@pytest.mark.parametrize("name", ["me", "another"])
def test_a_pinned_member_without_its_hosts_key_does_not_join_by_the_old_plain_link(door, network, certificates, name):  # noqa: F811
    """M7. No test held that the certificate counts among what is kept of a host: with that out, the entrance shut and `host-term.json` gone, the invite and a new token crossed in the clear."""
    host = door("host")
    folder = session_dir(MINE)
    _holds(SessionProfile.load_from(folder), certificates[0][1], original=host.url, secure="https://127.0.0.1:9", entrance_open=True, entrance_port=9)
    (folder / host_term.FILE).unlink()
    assert _typed(host, name) == 1 and _carried(host) == []


# -- kept twice (M3) -------------------------------------------------------------------------------------

def _cut_off(file):
    file.write_text(file.read_text()[:200])


def _emptied(file):
    file.write_text(json.dumps({**json.loads(file.read_text()), "local_certificate": ""}))


def _no_certificate(file):
    file.write_text(json.dumps({**json.loads(file.read_text()), "local_certificate": "x"}))


def _of_another_session(file):
    file.write_text(json.dumps({**json.loads(file.read_text()), "session_id": "s_0badc0de"}))


@pytest.mark.parametrize("saved", ["plain", "entrance"])
@pytest.mark.parametrize("damage", [Path.unlink, _cut_off, _emptied, _no_certificate, _of_another_session])
def test_a_damaged_routes_file_opens_nothing_and_is_put_right_from_the_entrance(both, member, certificates, damage, saved):  # noqa: F811
    """`load` answered {} for «not there», «cannot be read» and «damaged» alike, and that read as «never had one»: 2 tokens and the words by two commands, 5 by one start of the listener."""
    plain, behind, where = both
    profile = member(plain.url)
    _holds(profile, certificates[0][1], original=plain.url, secure=where, entrance_open=True, entrance_port=plain.named[0])
    profile.url = plain.url if saved == "plain" else where
    profile.save(make_current=False)
    damage(profile.dir / "routes.json")
    assert host_term.known(profile.dir).pinned
    with H.HubClient(profile.url, profile.token, session=MINE, state_dir=profile.dir, **routes.options(profile)) as hub:
        hub.participants()
    assert _carried(plain) == [] and _carried(behind) == ["token"]
    assert asyncio.run(_chosen(profile))[0] == where
    assert routes.load(profile)["local_certificate"] == certificates[0][1] and "entrance_pin" not in json.loads((profile.dir / "routes.json").read_text())


def test_with_the_entrance_shut_too_it_is_a_sentence_and_no_traceback(both, member, certificates):  # noqa: F811
    """An emptied certificate with the entrance's address saved ended every command in a traceback."""
    plain, _, _ = both
    profile = member(plain.url)
    _holds(profile, certificates[0][1], original=plain.url, secure="https://127.0.0.1:9", entrance_open=True, entrance_port=9)
    _emptied(profile.dir / "routes.json")
    profile.url = "https://127.0.0.1:9"
    with H.HubClient(profile.url, profile.token, session=MINE, state_dir=profile.dir, **routes.options(profile)) as hub, pytest.raises(H.HubError, match="cannot reach this session's host"):
        hub.participants()
    assert plain.raw == []


def test_what_is_kept_of_the_entrance_stands_beside_the_term_and_a_damaged_file_is_left(tmp_path):
    pin = "A" * 43
    host_term.keep_entrance(tmp_path, 7701, pin, at="https://192.168.1.5:7701", joined_by="http://192.168.1.5:7700")
    assert host_term.known(tmp_path) == 0 and host_term.known(tmp_path).unread == "", "no term yet is no damage"
    host_term.remember(tmp_path, succession.Term(1, KEY[1]), "http://192.168.1.5:7700")
    host_term.remember(tmp_path, succession.Term(2, ANOTHER[1]), "http://192.168.1.5:7700")
    assert host_term.entrance(tmp_path)["pin"] == pin and (int(host_term.known(tmp_path)), host_term.known(tmp_path).key) == (2, ANOTHER[1])
    host_term.keep_entrance(tmp_path, 7702, pin)
    assert host_term.entrance(tmp_path) == {"port": 7702, "pin": pin, "at": "https://192.168.1.5:7701", "joined_by": "http://192.168.1.5:7700"}
    assert host_term.known(tmp_path).key == ANOTHER[1]
    (tmp_path / host_term.FILE).write_text("{")
    host_term.keep_entrance(tmp_path, 7703, pin)
    assert (tmp_path / host_term.FILE).read_text() == "{", "it may hold a key that a person can still save"


# -- the listener ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("way", [_by_a_command, _by_the_status_line])
def test_nothing_goes_out_beside_the_listener_until_it_has_chosen(at, member, monkeypatch, way):  # noqa: F811
    """Its review loop, its housekeeping and the document of what it can do went to the saved plain address while the choice was being made: 2 and 3 tokens in two starts of four."""
    host = at("host")
    profile = member(host.url)
    monkeypatch.setattr(routes, "CHOOSING", {str(profile.dir)})
    with pytest.raises((*REFUSED, light_http.LightError), match="still finding out"):
        way(profile)
    assert _carried(host) == []
    routes.CHOOSING.clear()
    way(profile)
    assert _carried(host) == ["token"]


def test_a_listener_is_choosing_from_its_first_moment_until_it_has_an_address(live_server, tmp_path, monkeypatch):
    from whole_daemon import World, until
    world, seen = World(live_server, tmp_path / "cal"), []
    where, select = str(world.profile.dir), routes.select

    async def watched(profile):
        seen.append(where in routes.CHOOSING)
        return await select(profile)
    monkeypatch.setattr(routes, "select", watched)
    world.run(lambda daemon: until(lambda: daemon.state == "live" and where not in routes.CHOOSING, "live, and nothing held", 20))
    assert seen[0] is True and where not in routes.CHOOSING


async def test_what_the_listener_publishes_waits_for_the_choice_and_is_not_refused(member, monkeypatch):  # noqa: F811
    """Refused, it was tried again a minute later."""
    from collab.client import capabilities
    from collab.client import daemon as d
    profile = member("http://192.168.1.50:7700")
    monkeypatch.setattr(routes, "CHOOSING", {str(profile.dir)})
    published = []
    monkeypatch.setattr(capabilities, "publish", lambda who, force=False: published.append(bool(routes.CHOOSING)))
    listener = d.Daemon(profile)
    task = asyncio.create_task(listener._publish_capabilities())
    await asyncio.sleep(0.25)
    assert published == []
    routes.CHOOSING.clear()
    await asyncio.wait_for(task, 5)
    assert published == [False]


def test_a_feed_at_the_plain_address_is_left_once_the_entrance_is_known(member, certificates):  # noqa: F811
    """M6. Neither the port nor «it is open» was part of what is compared, so the feed stayed: the others' words came in the clear, and every command was refused."""
    from collab.client import daemon as d
    profile = member("http://192.168.1.50:7700")
    answer = {"session_id": MINE, "secure_local_url": OPEN_EVERYWHERE, "local_certificate": certificates[0][1]}
    routes.remember(profile, answer, original_url=profile.url)
    before = routes.generation(profile)
    listener = d.Daemon(profile)
    listener._http, listener._route_changed = object(), SimpleNamespace(is_set=lambda: False, set=lambda: left.append(1))
    left = []
    listener._leave_the_plain_address()
    assert left == []
    routes.remember(profile, {**answer, "entrance_open": True, "entrance_port": 7701}, original_url=profile.url)
    assert routes.generation(profile)[2:] != before[2:]
    listener._leave_the_plain_address()                 # another process's word, which no answer to this one brings
    assert left == [1]


# -- what a person reads ---------------------------------------------------------------------------------

def test_at_another_certificate_nobody_is_sent_to_a_fresh_plain_link(both, member, certificates, entrance):  # noqa: F811
    """M4. «Ask its person for a fresh link and join again» came first, and whoever stands in between can show another certificate at will."""
    plain, behind, _ = both
    where = entrance(behind.url, certificates[1][0])
    profile = member(plain.url)
    _holds(profile, certificates[0][1], original=where, secure=where)
    profile.url = where
    for way in (_reads_a_command, _by_the_status_line):
        with pytest.raises((*REFUSED, light_http.LightError)) as end:
            way(profile)
        said = str(end.value)
        assert "another certificate" in said and "collab url --pinned" in said and "by another way than this network" in said
        assert "fresh link" not in said and "Do not join again by a plain http:// link" in said
    assert behind.raw == []
    import ssl
    assert "fresh link" in unreached.said("https://hub.example", ssl.SSLCertVerificationError("x"), profile.dir), "a public address has no such certificate"


def _reads_a_command(profile):
    with H.HubClient(profile.url, profile.token, session=MINE, state_dir=profile.dir, **routes.options(profile)) as hub:
        hub.participants()


def test_a_saved_name_whose_hosts_key_is_gone_is_told_what_works(door, monkeypatch, entrance, certificates):  # noqa: F811
    """It was sent to put right a file that it had deleted because it was told to."""
    host = door("host")
    where = entrance(host.url, certificates[1][0])
    _holds(SessionProfile.load_from(session_dir(MINE)), certificates[0][1], original=where, secure=where)
    (session_dir(MINE) / host_term.FILE).unlink()
    with contextlib.suppress(OSError):
        (session_dir(MINE) / "routes.json").chmod(0o600)
    from collab.client import onboard
    with pytest.raises(H.HubError) as end:
        onboard.join_session(f"{where}#{INVITE}.{routes.pin_of(certificates[1][1])}", name="me", start_daemon=False)
    assert "under another name" in str(end.value) and "collab kick" in str(end.value) and "Put the file right" not in str(end.value)
    assert _carried(host) == []


async def test_a_member_of_the_pinned_link_is_not_told_that_the_hosts_machine_is_there(holder, monkeypatch):  # noqa: F811
    """It has no plain address that could have said so, and the machine was off."""
    monkeypatch.setattr(routes, "ENTRANCE_AGAIN", 0.5)
    _answers(monkeypatch, (SECURE, [False]))
    assert await _chosen(holder(original=SECURE)) == ("", "")


async def test_an_entrance_that_takes_its_time_lets_the_listener_in(holder, monkeypatch):  # noqa: F811
    """2 s of delay let the commands through and never the listener: it gave each try half of its four."""
    asked = _answers(monkeypatch, (SECURE, [False, True]), (PLAIN, [True]))
    await _chosen(holder())
    assert asked[-1][0] == SECURE and asked[-1][2] > routes.ENTRANCE_AGAIN * 0.7


def test_the_status_says_that_the_network_reads_along(member, monkeypatch, capsys):  # noqa: F811
    """A member of a host without an entrance is in the clear, and nothing said so. Not where it is not connected: nothing crosses the network then."""
    from collab import cli
    profile = member("http://192.168.1.50:7700")
    profile.save()
    monkeypatch.setenv("COLLAB_HOME", str(profile.home))
    assert cli.main(["status"]) == 0 and "crosses your network unencrypted" not in capsys.readouterr().out
    monkeypatch.setattr(cli, "daemon_state", lambda status, running: "live")
    assert cli.main(["status"]) == 0 and "crosses your network unencrypted" in capsys.readouterr().out
    host_term.keep_entrance(profile.dir, 7701, "A" * 43)
    assert cli.main(["status"]) == 0 and "crosses your network unencrypted" not in capsys.readouterr().out


# -- a host that does not stop ---------------------------------------------------------------------------

class Endless:
    """`how`: a body without an end, interim answers without one, a byte at a time, or silence. `took` counts what it got rid of."""

    def __init__(self, how):
        import socket
        self.how, self.took, self.alive = how, 0, True
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.listener.getsockname()[1]}"
        self.listener.settimeout(0.1)
        self.threads = []
        self._start(self._serve)

    def _start(self, what, *args):
        self.threads.append(threading.Thread(target=what, args=args, daemon=True))
        self.threads[-1].start()

    def _serve(self):
        while self.alive:
            with contextlib.suppress(TimeoutError):
                conn, _ = self.listener.accept()
                conn.settimeout(5)
                self._start(self._one, conn)

    def _one(self, conn):
        head = b"HTTP/1.1 200 X\r\nContent-Type: application/json\r\n\r\n"
        with conn, contextlib.suppress(OSError):
            if self.how != "a TLS hello, a byte at a time":
                conn.recv(65536)
            if self.how == "a body":
                conn.sendall(head)
            elif self.how == "a byte at a time":
                conn.sendall(head + b'{"')
            elif self.how == "a TLS hello, a byte at a time":
                conn.sendall(b"\x16\x03\x03\x3f\xff")       # a record of 16 KiB, and then its bytes
            while self.alive:
                if self.how == "silence":
                    time.sleep(0.05)
                    continue
                if "a byte" in self.how:
                    time.sleep(0.05)
                self.took += conn.send(b"x" * 65536 if self.how == "a body" else b"HTTP/1.1 103 X\r\n\r\n" * 500 if self.how == "interim answers" else b"x")

    def close(self):
        self.alive = False
        for thread in self.threads:
            thread.join(6)
        self.listener.close()


@pytest.mark.parametrize("read, how, seconds", [
    (read, how, seconds) for read, seconds in (("the signed word", 3.5), ("which version it says", 4.5)) for how in ("a body", "interim answers", "a byte at a time", "silence")
] + [("the certificate", how, 1.6) for how in ("a body", "silence", "a TLS hello, a byte at a time")])
def test_each_question_of_ours_to_somebody_not_yet_known_ends(member, read, how, seconds):  # noqa: F811
    """Bytes, whole time and silence, each: the three reads that came with the signed word and the pinned link go to whoever answers."""
    import resource
    somebody = Endless(how)
    profile = member(somebody.url)
    before, began = resource.getrusage(resource.RUSAGE_SELF).ru_utime, time.monotonic()
    try:
        if read == "the signed word":
            assert asyncio.run(routes._signs_an_entrance(profile, somebody.url)) is False
        elif read == "which version it says":
            assert light_http.says_older(somebody.url) == ""
        else:
            with pytest.raises(ValueError, match="nothing was sent"):
                routes.fetch_pinned(somebody.url.replace("http", "https"), "A" * 43, timeout=1.0)
        took = time.monotonic() - began
        assert took < seconds and somebody.took < 6 * 1024 * 1024, (took, somebody.took)      # what the system's own buffers hold is in it
        assert resource.getrusage(resource.RUSAGE_SELF).ru_utime - before < 1.0
    finally:
        somebody.close()


# -- the host --------------------------------------------------------------------------------------------

def _signed_word(port):
    """What a real hub signs of its entrance to one who keeps its key."""
    import httpx

    from collab import protocol
    question = succession.Question()
    said = httpx.get(f"http://127.0.0.1:{port}{protocol.EXT_PREFIX}/identity{question.query}", timeout=5).json()
    return question.entrance(said, said["session_id"], said["term"], succession.Term(said["term"], said["key"]))


def test_a_hub_on_the_network_signs_its_entrance_and_says_it_when_the_certificate_is_another_one(tmp_path):
    """M5. With `local-tls.crt` gone the next start made another in silence, and every member was shut out."""
    from test_a_saved_token_is_not_sent_to_another_sessions_hub_on_the_old_port import Person
    ann = Person(tmp_path, "ann")

    def up():
        end = time.monotonic() + 40
        while not (found := ann.record("hub.json"))["secure_port"] and time.monotonic() < end:
            time.sleep(0.05)
        return found

    def again():
        ann("kill")
        end = time.monotonic() + 20
        while ann.record("hub.json")["secure_port"] and time.monotonic() < end:
            time.sleep(0.05)

    def resumed():
        done = ann("resume", first["session_id"], "--no-daemon")
        assert done.returncode == 0
        return " ".join((done.stdout + done.stderr).split())
    try:
        assert ann("host", "--no-tunnel", "--no-daemon", "--no-update-check", "--keep", "--name", "ann", "--bind", "0.0.0.0").returncode == 0
        first = up()
        if not first["secure_port"]:
            pytest.skip("openssl is not installed")
        file = Path(next(ann.home.rglob("local-tls.crt")))
        assert _signed_word(first["port"]) == {"port": first["secure_port"], "pin": routes.pin_of(file.read_text())}
        again()
        assert "made anew" not in resumed(), "the same one, and nothing to say"
        assert up()["entrance_renewed"] == 0
        again()
        file.unlink()
        said = resumed()
        assert "certificate of this session's protected entrance was made anew" in said and "`collab url --pinned` prints now" in said and "is shut out" in said
        assert _signed_word(up()["port"])["pin"] == routes.pin_of(file.read_text())
        assert "was made anew" in " ".join(ann("status").stdout.split())
        assert "protected entrance was made anew" in "".join(path.read_text() for path in ann.home.rglob("hub.log"))
    finally:
        ann("kill")


def test_a_hub_that_hears_its_own_machine_alone_signs_none(tmp_path):
    from test_a_saved_token_is_not_sent_to_another_sessions_hub_on_the_old_port import Person
    ann = Person(tmp_path, "ann")
    try:
        assert ann("host", "--no-tunnel", "--no-daemon", "--no-update-check", "--keep", "--name", "ann").returncode == 0
        assert _signed_word(ann.record("hub.json")["port"]) == {}, "it says so, and does not only leave it out"
    finally:
        ann("kill")


def test_a_join_that_is_refused_for_the_number_says_for_how_long(client):
    """Everybody who comes by the entrance has one address there, and shares its ten a minute."""
    for _ in range(12):
        last = client.post("/ext/collab/v1/join", json={})
    assert last.status_code == 429 and 0 < int(last.headers["retry-after"]) <= 60 and f"again in {last.headers['retry-after']} s" in last.json()["detail"]
