"""The proof at a plain address of the network, held in the clients as the product builds them, and in a join.

The reader of the first form took the rule out of each of the three clients and every test passed: they had put the question on a
client of their own. And `collab join` by the link one has, which is what a person does when their listener does not come back,
gave the saved token, the invite and the person's words to whoever had the host's address. Here every client is made by
the code that is shipped; the host is there first, and then somebody else is at its address, who knows what a hub tells anybody.

As in the file beside this one, the address is loopback and is SAID to be of the network."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import json
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qsl

import httpx
import pytest

import collab
from collab import compatibility, succession
from collab.client import away, host_term, onboard
from collab.client import hub_client as H
from collab.compatibility import KEY_UNREAD, NOT_SHOWN
from collab.config import SessionProfile, session_dir
from test_a_plain_address_of_the_network_has_to_prove_its_host import (  # noqa: F401  (fixtures)
    ANOTHER, KEY, WAYS, Host, _by_a_command, _said, at, member)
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

    def answer(self, conn, data):
        if self.how == "host" and data.split(b" ")[1].partition(b"?")[0].endswith(b"/events"):
            del self.open[conn]                             # it stays open whoever is there now: nobody has noticed yet
            conn.sendall(b"HTTP/1.1 200 X\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n: here\n\n")
            while not self.let_go:
                time.sleep(0.02)
        else:
            super().answer(conn, data)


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

    def answer(self, conn, data):
        if not data.split(b" ")[1].endswith(b"/join"):
            return super().answer(conn, data)
        _said(self, conn, {"session_id": MINE, "name": json.loads(data.partition(b"\r\n\r\n")[2])["name"], "host": "h", "token": "new-token",
                     "id": "p_1", "snapshot": {"seq": 0}})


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


# -- a join, by one who names another session (the second read) ---------------------------------------------

OTHER = "s_0badc0de"


class Caller(Door):
    """Somebody who knows of no key: `says` are the sessions it names to one question after another, the last one from then on; None names none."""
    says: list = [OTHER]
    lets_in_to = OTHER

    def answer(self, conn, data):
        path, body = data.split(b" ")[1].decode().partition("?")[0], {}
        if path.endswith("/compatibility"):
            body = {**compatibility.advertisement(), "orchestration": {"versions": [1], "kinds": []}}
        elif path.endswith("/join"):
            body = {"session_id": self.lets_in_to, "name": "x", "host": "h", "token": "new-token", "id": "p_1", "snapshot": {"seq": 0}}
        elif path.endswith(("/identity", "/health")):
            named = self.says[0]
            self.says = self.says[1:] or self.says
            body = {"status": "ok", **({"session_id": named, "term": 1} if named else {})}
        _said(self, conn, body)


def _typed(somebody, name, *more, link="{}#" + INVITE):
    """`collab join`, as it is typed."""
    from collab import cli
    return cli.main(["join", link.format(somebody.url), "--name", name, "--focus", WORDS, "--no-daemon", "--no-update-check", *more])


@pytest.fixture
def caller(door, monkeypatch):
    def one(*says, beside=False):
        monkeypatch.setitem(globals(), "Door", Caller)
        somebody = door("host", beside=beside)
        somebody.says = list(says)
        return somebody
    return one


@pytest.mark.parametrize("link", ["{}#" + INVITE, "{}/?collab_session=" + MINE + "#" + INVITE], ids=["the link of a plain address", "a link with the session"])
@pytest.mark.parametrize("beside", [False, True], ids=["saved", "kept beside"])
@pytest.mark.parametrize("name", ["me", "another"])
@pytest.mark.parametrize("says", [(None,), (OTHER,), (MINE, OTHER), (MINE, MINE, OTHER), (MINE, None)],
                         ids=["none", "another", "ours and then another", "ours twice and then another", "ours and then none"])
def test_whoever_names_another_session_where_ours_was_is_given_nothing(caller, capsys, says, name, beside, link):
    """THE LAST WAY LEFT, and the easiest: it knew nothing at all and named any id, was taken for a first host, and had the invite of the
    real session and the person's words. With the session in the link it was enough to say the right id to the first question."""
    somebody = caller(*says, beside=beside)
    assert _typed(somebody, name, link=link) == 1
    said = capsys.readouterr()
    assert somebody.raw and _carried(somebody) == []
    assert "nothing was joined" in said.out + said.err or "no invite was submitted" in said.out + said.err


def test_the_person_reads_whose_address_it_was_and_how_to_say_that_a_new_session_is_meant(caller, capsys):
    assert _typed(caller(OTHER), "me") == 1
    said = "".join(capsys.readouterr())
    for words in (f"answers for {OTHER} now", f"you are a member of {MINE} at that address", f"--another-session {OTHER}", "not for an agent to add by itself"):
        assert words in said, words


@pytest.mark.parametrize("beside", [False, True], ids=["saved", "kept beside"])
@pytest.mark.parametrize("more", [(), ("--another-session", "s_third001")], ids=["", "with the word for a third"])
@pytest.mark.parametrize("name", ["me", "another"])
def test_a_join_that_is_refused_ends_no_listener(caller, monkeypatch, name, more, beside):
    """The join that went to a stranger said «stopped 1 leftover session listener(s)»: that of the membership which had just been robbed."""
    from collab.client import daemon as d
    ended = []
    monkeypatch.setattr(d, "provably_ours", lambda profile: 4_194_999)
    monkeypatch.setattr(d, "_terminate", lambda pid: ended.append(pid) or True)
    assert _typed(caller(OTHER, beside=beside), name, *more) == 1
    assert ended == []


def test_a_new_session_there_is_joined_on_the_persons_word(caller):
    """A host who begins anew on the same port is honest, and nothing here can tell. The membership that was there is left as it is."""
    somebody = caller(OTHER)
    assert _typed(somebody, "me", "--another-session", OTHER) == 0
    assert _carried(somebody) == ["invite", "words"]
    assert SessionProfile.load_from(session_dir(MINE)).token == TOKEN and SessionProfile.load_from(session_dir(OTHER)).token == "new-token"


@pytest.mark.parametrize("says", [("s_third001",), (OTHER, "s_third001"), (OTHER, OTHER, "s_third001"), (None,)])
def test_that_word_is_for_the_one_session_it_names(caller, says):
    """So that it cannot be passed by habit, and the whole join is held to it."""
    somebody = caller(*says)
    assert _typed(somebody, "me", "--another-session", OTHER) == 1
    assert somebody.raw and _carried(somebody) == []


def test_what_it_let_us_in_to_has_to_be_that_session(caller):
    somebody = caller(OTHER)
    somebody.lets_in_to = "s_third001"
    assert _typed(somebody, "me", "--another-session", OTHER) == 1
    assert not (session_dir("s_third001") / "profile.json").exists()


@pytest.mark.parametrize("more", [(), ("--another-session", OTHER)], ids=["", "with the word for another"])
@pytest.mark.parametrize("beside", [False, True], ids=["saved", "kept beside"])
def test_the_invite_one_joined_by_goes_to_that_sessions_host_alone(door, capsys, beside, more):
    """A NEW SESSION HAS A NEW INVITE. The one of ours is known by its digest: at a name for the address that is not on record it was given away
    still, and the word for a new session, which an agent adds because it read of it, would have given it too."""
    host = door("host")
    _typed(host, "me")
    kept = session_dir(MINE)
    assert INVITE not in (kept / onboard.JOINED_BY).read_text() and host_term.known(kept).key == KEY[1]
    if beside:
        folder = kept / "before-20260101-000000"
        folder.mkdir()
        for file in [one for one in kept.iterdir() if one != folder]:
            shutil.move(file, folder / file.name)
        # A stranger's join took its place, by another link and with no key.
        SessionProfile(session_id=MINE, url="http://192.0.2.9:7700", name="x", host_name="h", token="t", home=str(kept.parent.parent)).save()
    capsys.readouterr()
    stranger = Caller("host")
    try:
        assert _typed(stranger, "another", *more, link=_by_name(stranger)) == 1
        assert _carried(stranger) == [] and f"this link is for {MINE}" in "".join(capsys.readouterr())
        assert bool(stranger.raw) is not bool(more), "two links that contradict each other need nobody to be asked"
    finally:
        stranger.close()


def _by_name(somebody, session=""):
    """The link with a name for the address, which is on no record here."""
    return somebody.url.replace("127.0.0.1", "localhost") + (f"/?collab_session={session}" if session else "") + "#" + INVITE


@pytest.mark.parametrize("name", ["me", "another"])
@pytest.mark.parametrize("says", [(None,), (OTHER,), (MINE,), (MINE, OTHER)])
def test_a_link_with_a_name_for_the_address_is_a_link_to_it(caller, says, name):
    """And a membership made before this version, which has no digest of its invite: only the address says whose it was."""
    somebody = caller(*says)
    assert not (session_dir(MINE) / onboard.JOINED_BY).exists()
    assert _typed(somebody, name, link=_by_name(somebody)) == 1
    assert somebody.raw and _carried(somebody) == []


def test_a_name_that_leads_elsewhere_or_nowhere_is_another_place(monkeypatch):
    here = onboard._place("http://192.0.2.7:7700")
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *rest: {"desk": [(0, 0, 0, "", ("192.0.2.7", 0))], "192.0.2.7": [(0, 0, 0, "", ("192.0.2.7", 0))],
                                                                     "elsewhere": [(0, 0, 0, "", ("192.0.2.8", 0))]}.get(host) or (_ for _ in ()).throw(OSError("no such name")))
    assert [onboard._same_place(f"http://{at}", here) for at in ("192.0.2.7:7700", "desk:7700", "elsewhere:7700", "nowhere:7700", "desk:7701", "desk:7700/s/x")] \
        == [True, True, False, False, False, False]


@pytest.mark.parametrize("says", [(None,), (OTHER,), (MINE,), (MINE, OTHER)])
@pytest.mark.parametrize("name", ["me", "another"])
def test_a_key_whose_profile_is_gone_holds_a_join_all_the_same(caller, says, name):
    """What a damaged or a removed profile leaves: the join looked for memberships, found none, and asked nobody for anything."""
    somebody = caller(*says)
    (session_dir(MINE) / "profile.json").unlink()
    assert _typed(somebody, name) == 1
    assert somebody.raw and _carried(somebody) == []


@pytest.mark.parametrize("name", ["me", "another"])
@pytest.mark.parametrize("says", [(MINE, OTHER), (MINE,), (MINE, None, None, MINE), (MINE, None, None, None, MINE), (MINE, None, None, None, None, MINE)])
def test_a_link_that_names_the_session_holds_every_question_of_the_join_to_it_and_to_its_key(caller, says, name):
    """At an address that no membership here is from: the link's word is all there is, and the key that is kept of that session. NOT AT ANOTHER NAME FOR THE SAME
    address, which is a place on record too since names are resolved: with that this held nothing, and both rules could be taken out."""
    somebody = caller(*says)
    folder = session_dir(MINE)
    SessionProfile(session_id=MINE, url="http://192.0.2.9:7700", name="me", host_name="h", token=TOKEN, home=str(folder.parent.parent)).save()
    kept = json.loads((folder / host_term.FILE).read_text())
    (folder / host_term.FILE).write_text(json.dumps({**kept, "url": "http://192.0.2.9:7700"}))
    assert _typed(somebody, name, link=somebody.url + f"/?collab_session={MINE}#" + INVITE) == 1
    assert somebody.raw and _carried(somebody) == []


@pytest.mark.parametrize("ours_first", [False, True], ids=["", "ours until the first proof, where no connection can be asked"])
@pytest.mark.parametrize("name", ["me", "another"])
def test_nor_is_it_given_to_the_proven_host_of_another_session_of_ours(door, capsys, monkeypatch, name, ours_first):
    """Somebody we do know, at the address of a host that is off: the invite is none of theirs."""
    from collab.client import asks_first
    if ours_first:
        monkeypatch.setattr(asks_first, "install", lambda *args: None)

    class Known(Caller):
        says = [OTHER]
        still_ours = ours_first

        def answer(self, conn, data):
            path, _, query = data.split(b" ")[1].decode().partition("?")
            if not path.endswith("/identity"):
                return super().answer(conn, data)
            session, key = (MINE, KEY) if self.still_ours else (OTHER, ANOTHER)
            self.still_ours = False
            _said(self, conn, {"session_id": session, "term": 1, **succession.answer(dict(parse_qsl(query)), session=session, term=1, key=key)})
    assert _typed(door("host"), "me") == 0
    known = Known("host")
    try:
        theirs = SessionProfile(session_id=OTHER, url=known.url, name="me", host_name="h", token="token-of-the-other", home=str(session_dir(OTHER).parent.parent))
        theirs.save(make_current=False)
        host_term.remember(theirs.dir, succession.Term(1, ANOTHER[1]), known.url)
        capsys.readouterr()
        assert _typed(known, name) == 1
        assert _carried(known) == [] and not any(b"token-of-the-other" in raw for raw in known.raw)
        said = "".join(capsys.readouterr())
        assert "nothing was joined" in said and (not ours_first or f"answers for {OTHER} now, and this link is for {MINE}" in said)
    finally:
        known.close()


def test_the_host_itself_is_joined_again_by_that_invite(door):
    host = door("host")
    assert _typed(host, "me") == 0
    host.raw.clear()
    assert _typed(host, "me") == 0
    assert _carried(host) == ["invite", "words"], "and with the token it gave the last time"


# -- a host that lost its own key --------------------------------------------------------------------------

def _reads(way, profile):
    with pytest.raises(REFUSED) as end:
        way(profile)
    return str(end.value)


@pytest.mark.parametrize("way", [*WAYS, "me", "another"])
@pytest.mark.parametrize("how", ["signs with a key of its own", "says that it knows of no such question"])
def test_the_way_back_to_a_host_with_a_new_key_is_named_and_what_has_to_be_known_first(door, way, how):
    """«The host may be off … tried again by itself» was all a member read, for good, of a host whose `host-signing.json` was gone. The file is named, AND
    that a stranger in the host's place would like it deleted: from here the two look the same."""
    somebody = door(how)
    file = session_dir(MINE) / host_term.FILE
    profile = SessionProfile.load_from(session_dir(MINE))
    said = _reads((lambda _: _join(somebody, way)) if isinstance(way, str) else way, profile)
    assert str(file) in said and _carried(somebody) == []
    assert "by itself" not in said, "nobody tries a command again but the one who typed it"
    for words in ("never accepted against it", "ONLY after the host's person has confirmed, by another way than this address", "somebody in its place"):
        assert words in said, words
    assert isinstance(way, str) or away.answered(H.SessionUnproven(said)) == "not_shown"


def test_and_so_is_it_where_no_session_is_named(caller):
    said = _reads(lambda _: _join(caller(None), "another"), None)
    assert str(session_dir(MINE) / host_term.FILE) in said


def test_the_new_key_is_taken_once_that_file_is_deleted(door):
    """From the host itself, which still knows the member's token."""
    host = door("is the host, with a key made anew")
    (session_dir(MINE) / host_term.FILE).unlink()
    _by_a_command(SessionProfile.load_from(session_dir(MINE)))
    assert _carried(host) == ["token"]


@pytest.mark.parametrize("beside, signing, lost", [(json.dumps({"term": 1, "key": KEY[1]}), False, True), (json.dumps({"term": 1, "key": KEY[1]}), True, False),
                                                   ('{"term": 1}', False, False), (None, False, False), ("{", False, False), ("[]", False, False)])
def test_the_host_is_told_as_a_new_key_is_made_for_a_session_that_had_one(tmp_path, caplog, beside, signing, lost):
    """Nobody else can know it, and its members cannot be told in a session they refuse."""
    if beside is not None:
        (tmp_path / "host-term.json").write_text(beside)
    if signing:
        succession.write_private(tmp_path / succession.FILE, dict(zip(("private", "public"), KEY)))
    assert succession.key_lost(tmp_path) is lost
    made = succession.host_key(tmp_path)
    assert (succession.KEY_LOST in caplog.text) is lost and (made == KEY) is signing
    caplog.clear()
    assert succession.host_key(tmp_path) == made and not succession.key_lost(tmp_path) and not caplog.text, "once"


@pytest.mark.parametrize("back", [["resume", "SESSION"], ["host", "--resume", "SESSION"]], ids=["resume", "host --resume"])
def test_the_hosts_own_screen_says_it_when_the_session_is_brought_back(tmp_path, back):
    """A real host, whose own listener learnt the key as a member does; and its key's file is gone at the next start."""
    from test_a_saved_token_is_not_sent_to_another_sessions_hub_on_the_old_port import Person
    alice = Person(tmp_path, "alice")

    def begins(*argv):
        done = alice(*argv, *(["--no-update-check"] if argv[0] == "host" else []))
        said = " ".join((done.stdout + done.stderr).split())
        assert done.returncode == 0, said
        return said

    def until(what):
        end = time.monotonic() + 30
        while not what() and time.monotonic() < end:
            time.sleep(0.05)
        assert what()
    try:
        assert succession.KEY_LOST not in begins("host", "--no-tunnel", "--keep", "--name", "alice")
        here = next(alice.home.rglob("sessions/*/hub.json")).parent
        until(lambda: (here / "host-term.json").exists() and (here / succession.FILE).exists())
        argv = [here.name if one == "SESSION" else one for one in back]
        alice("kill")
        assert succession.KEY_LOST not in begins(*argv), "its key is there"
        alice("kill")
        before = json.loads((here / succession.FILE).read_text())
        (here / succession.FILE).unlink()
        assert succession.KEY_LOST in begins(*argv)
        until((here / succession.FILE).exists)
        assert json.loads((here / succession.FILE).read_text())["public"] != before["public"]
    finally:
        alice("kill")


# -- whoever answers without an end -----------------------------------------------------------------------

class Endless(Door):
    """It answers `/health` with a body that never ends, or not at all."""
    silent = False

    def answer(self, conn, data):
        if not data.split(b" ")[1].endswith(b"/health"):
            return super().answer(conn, data)
        if self.silent:
            while self.alive:
                time.sleep(0.02)
            return
        conn.sendall(b"HTTP/1.1 200 X\r\nContent-Type: application/json\r\n\r\n")
        while self.alive:
            conn.sendall(b"x" * 2 ** 20)


@pytest.mark.skipif(not Path("/proc/self/statm").exists(), reason="reads what the process holds from /proc")
@pytest.mark.parametrize("silent, seconds", [(False, 2.0), (True, 7.0)], ids=["without an end", "silent"])
@pytest.mark.parametrize("who", ["join", "resume"])
def test_what_health_says_is_read_within_bounds(tmp_path, member, who, silent, seconds):  # noqa: F811
    """A join, where something is saved here, and a resume read it before anything is known of who answers. Unbounded it was 1,364 MiB and still reading when it was
    stopped. Measured 2026-12-27, the whole join: without an end 0.11 s, 0.05 s of processor and +3.6 MiB; silent 5.1 s (httpx's wait for a byte), 0.04 s and +0.1 MiB.
    Without the bound it reached a limit of 4 GiB in nine seconds."""
    somebody = Endless("host")
    somebody.silent = silent
    where = member("http://192.0.2.9:7700")                 # one from elsewhere: something is saved here
    held = lambda: int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 2 ** 20        # noqa: E731
    most, on = [held()], [True]
    before = most[0]

    def watch():
        while on[0]:
            most[0] = max(most[0], held())
            time.sleep(0.002)
    watcher = threading.Thread(target=watch)
    watcher.start()
    began, used = time.monotonic(), time.thread_time()
    try:
        with H.HubClient(somebody.url) as client, pytest.raises(H.HubError):
            client.health()
        if who == "join":
            SessionProfile(session_id=MINE, url=where.url, name="me", host_name="h", token=TOKEN, home=str(session_dir(MINE).parent.parent)).save()
            began, used = time.monotonic(), time.thread_time()
            with contextlib.suppress(H.HubError):
                onboard._let_in(somebody.url, INVITE, "another", {}, None, "main", None)
        took, used = time.monotonic() - began, time.thread_time() - used
    finally:
        on[0] = False
        watcher.join()
        somebody.close()
    assert took < seconds + (5.0 if who == "join" and silent else 0) and used < 1.0 and most[0] - before < 16, (took, used, most[0] - before)


@pytest.mark.parametrize("silent", [False, True], ids=["without an end", "silent"])
def test_the_person_reads_it_in_a_sentence(tmp_path, member, capsys, silent):  # noqa: F811
    """The command itself, at an address that is on no record here: taken for a host that names no session, it was given the invite."""
    somebody = Endless("host")
    somebody.silent = silent
    member("http://192.0.2.9:7700")
    SessionProfile(session_id=MINE, url="http://192.0.2.9:7700", name="me", host_name="h", token=TOKEN, home=str(session_dir(MINE).parent.parent)).save()
    try:
        assert _typed(somebody, "another") == 1
    finally:
        somebody.close()
    said = "".join(capsys.readouterr())
    assert "nothing was joined" in said and "did not say which session it answers for" in said and "Traceback" not in said
    assert silent or "exceeded the 256 KiB response limit" in said
    assert _carried(somebody) == []


@pytest.mark.parametrize("answer", [{"session_id": OTHER}, {"session_id": OTHER, "name": "x"}, {"session_id": OTHER, "name": "x", "token": 5}, {"session_id": OTHER, "name": None, "token": "t"}])
def test_an_answer_to_the_join_that_cannot_be_used_is_a_sentence_too(caller, capsys, answer):
    """It ended in a KeyError and a traceback, after the host had been told who we are."""
    somebody = caller(OTHER)

    class Odd(type(somebody)):
        def answer(self, conn, data):
            _said(self, conn, answer) if data.split(b" ")[1].endswith(b"/join") else super().answer(conn, data)
    somebody.__class__ = Odd
    assert _typed(somebody, "me", "--another-session", OTHER) == 1
    said = "".join(capsys.readouterr())
    assert "nothing was saved" in said and "Traceback" not in said and not (session_dir(OTHER) / "profile.json").exists()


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
    """A term alone, by its shape: a build that knew of no keys wrote it. No damage, and no key either: its host shows that it knows the member's token."""
    host = at("host")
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


@pytest.mark.parametrize("fails", ["socket", "connect"])
@pytest.mark.parametrize("error", [OSError(24, "Too many open files"), OSError(101, "Network is unreachable")])
def test_what_cannot_be_looked_up_is_asked_for_its_proof(monkeypatch, fails, error):
    """«Not known» means «in the open». Taken for «ours», a moment with too many files open had the rule off, in silence, and no test failed."""
    def no(*args, **more):
        raise error
    monkeypatch.setattr(*((socket, "socket") if fails == "socket" else (socket.socket, "connect")), no, raising=False)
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

class Sends(Host):
    """The host itself, proved, that sends whoever comes with something of their own on to another address."""
    on_to = ""

    def answer(self, conn, data):
        if data.split(b" ")[1].partition(b"?")[0].endswith((b"/compatibility", b"/identity", b"/health")):
            return super().answer(conn, data)
        conn.sendall(f"HTTP/1.1 307 X\r\nLocation: {self.on_to}/x\r\nContent-Length: 0\r\n\r\n".encode())


@pytest.mark.parametrize("request_", ["_request", "_bounded_request", "submit_op", "_coded", "upload_file", "download_file", "approval", "composer"])
def test_no_request_follows_the_host_to_another_address(at, member, tmp_path, request_):  # noqa: F811
    """THE CLIENT FOLLOWS BY DEFAULT, so each request says that it does not, and `_request` could stop saying so with no test the wiser: a message's words went
    where the answer pointed. The one that is pointed to is asked nothing at all."""
    from collab.client import approval, composer
    host, other = Sends("host"), at(STRANGER)
    host.on_to = other.url
    profile = member(host.url)
    (tmp_path / "file").write_text(WORDS)
    try:
        with H.HubClient(profile.url, profile.token, session=profile.session_id, state_dir=profile.dir) as hub:
            assert hub._client.follow_redirects is True, "else this shows nothing"
            with contextlib.suppress(Exception):                # each has a refusal of its own for it
                {"_request": lambda: hub._request("POST", "/x", json={"text": WORDS}),
                 "_bounded_request": lambda: hub._bounded_request("POST", "/x", body={"text": WORDS}, maximum=65536, label="it"),
                 "submit_op": lambda: hub.submit_op({"op_id": "op_1", "text": WORDS}),
                 "_coded": lambda: hub._coded("POST", "/x", {"text": WORDS}),
                 "upload_file": lambda: hub.upload_file(tmp_path / "file"),
                 "download_file": lambda: hub.download_file("f_1", tmp_path / "into"),
                 "approval": lambda: approval.ApprovalClient(hub)._call("POST", "/x", {"text": WORDS}),
                 "composer": lambda: composer._post(hub, "/x", {"text": WORDS})}[request_]()
        assert "token" in _carried(host), "it did reach the host"
        assert other.raw == []
    finally:
        host.close()


def test_a_host_that_became_a_former_one_is_named_so_to_a_command(at, member):  # noqa: F811
    """Not by its words alone: whoever catches `StaleHost` says how to undo it, and «nothing was joined» goes on from there."""
    host = at("host")
    profile = member(host.url, key="")
    host_term.remember(profile.dir, succession.Term(2, ANOTHER[1]), "http://192.0.2.9:7700")
    with H.HubClient(profile.url, profile.token, session=profile.session_id, state_dir=profile.dir) as hub, pytest.raises(H.StaleHost):
        hub.participants()


@pytest.mark.parametrize("name", ["me", "another"])
def test_of_several_memberships_kept_the_key_is_that_of_the_one_from_this_address(door, name):
    """The present one is from elsewhere, where the session has another host's key; the one from here is kept beside. Held to the other's key, the honest host of this
    address was refused."""
    host = door("host", beside=True)
    here = session_dir(MINE)
    SessionProfile(session_id=MINE, url="http://192.0.2.9:7700", name="x", host_name="h", token="t", home=str(here.parent.parent)).save()
    host_term.remember(here, succession.Term(1, ANOTHER[1]), "http://192.0.2.9:7700")
    assert _join(host, name)[0].token == "new-token"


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


class Entered(Door):
    """A host with whom one is a member after the join: it proves that it knows the token that it gave out."""

    def identity_for(self, query):
        return 200, {"session_id": MINE, "term": 1, **succession.answer(dict(parse_qsl(query)), session=MINE, term=1, key=KEY,
                                                                        token_hash=hashlib.sha256(b"new-token").hexdigest())}


@pytest.mark.parametrize("by_a_proxy", [True, False], ids=["by a proxy", "to nobody"])
def test_a_first_join_by_a_proxy_says_that_the_listener_cannot_connect_that_way(tmp_path, monkeypatch, capsys, by_a_proxy):
    """The join itself goes, since no key of the host is kept before it: refused, it would keep out whoever is on the https entrance a second later. But
    «joined», twenty seconds of nothing and «did not report live yet» was all that was said, and the person stood in the roster and heard nobody.
    The command as it is typed, and its own listener, in a process of its own; the address is one of nobody's."""
    from collab import cli
    monkeypatch.setattr(onboard, "wait_until_live", lambda profile, wait=onboard.wait_until_live: wait(profile, 6.0))
    proxy = Entered("host")
    for one in ("no_proxy", "NO_PROXY", "all_proxy", "ALL_PROXY", "https_proxy", "HTTPS_PROXY", "HTTP_PROXY"):
        monkeypatch.delenv(one, raising=False)
    monkeypatch.setenv("http_proxy", proxy.url)
    if not by_a_proxy:                                      # the join gets through, and the listener finds nothing at all
        spawn = onboard.spawn_daemon
        monkeypatch.setattr(onboard, "spawn_daemon", lambda profile, **more: (proxy.close(), spawn(profile, **more)))
    try:
        assert cli.main(["join", "http://192.0.2.7:7700#" + INVITE, "--name", "me", "--focus", WORDS, "--no-update-check", "--keep"]) == 0
        said = " ".join("".join(capsys.readouterr()).split())
        assert f"joined {MINE} as me" in said
        words = ("you are in the session's roster as 'me', and YOUR LISTENER CANNOT CONNECT BY THIS WAY", "is reached through a proxy", "add its address to NO_PROXY",
                 "ask the host for an https link")
        assert [one in said for one in words] == [by_a_proxy] * 4, said[:1500]
        assert ("did not report live yet" in said) is not by_a_proxy
        capsys.readouterr()
        if by_a_proxy:
            assert cli.main(["status"]) == 0
            assert "is reached through a proxy" in "".join(capsys.readouterr()), "at once, and not after a minute"
    finally:
        cli.main(["daemon", "stop"])
        if by_a_proxy:
            proxy.close()


@pytest.mark.parametrize("how, at_once", [("by_a_proxy", True), ("key_unread", True), ("not_shown", False), ("", False)])
def test_what_no_waiting_mends_is_said_at_the_first_try(tmp_path, how, at_once):
    said = away.noted(tmp_path, gone=0.1, since=time.time(), ever=False, seq=0, how=how)
    assert (said is not None) is at_once
    assert away.noted(tmp_path, gone=away.AFTER, since=time.time(), ever=False, seq=0, how=how) is not None


def _asked_by_hand(profile, token, where, asynchronous, path="/ext/collab/v1/participants", method="GET"):
    """One request by a client that was made while its address was another: `where` is a list of one."""
    from collab.client import asks_first
    about = (lambda: where[0], lambda: MINE, lambda: host_term.known(profile.dir), lambda: token)
    headers = {"Authorization": f"Bearer {token}"} if token else {}

    async def listener():
        async with httpx.AsyncClient() as client:
            asks_first.install(client, *about)
            where[0] = profile.url
            await client.request(method, profile.url + path, headers=headers)
    if asynchronous:
        return asyncio.run(listener())
    with httpx.Client() as client:
        asks_first.install(client, *about)
        where[0] = profile.url
        client.request(method, profile.url + path, headers=headers)


@pytest.mark.parametrize("asynchronous", [False, True], ids=["a command", "the listener"])
def test_a_client_made_at_another_address_sends_nothing_by_the_proxy_either(proxied, asynchronous):
    """Made at an https address, it went directly; then the address became the plain one, which goes by the proxy, and that was looked at once."""
    proxy, profile = proxied
    with pytest.raises(httpx.ConnectError, match=BEHIND):
        _asked_by_hand(profile, TOKEN, ["https://entrance.example"], asynchronous)
    assert _carried(proxy) == []


@pytest.mark.parametrize("asynchronous", [False, True], ids=["a command", "the listener"])
def test_and_one_made_behind_the_proxy_asks_once_it_goes_directly(at, member, monkeypatch, asynchronous):  # noqa: F811
    stranger = at(STRANGER)
    profile = member(stranger.url)
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.delenv("NO_PROXY", raising=False)
    with pytest.raises(httpx.ConnectError, match="whoever answers"):
        _asked_by_hand(profile, TOKEN, ["http://192.0.2.7:7700"], asynchronous)
    assert stranger.raw and _carried(stranger) == []


@pytest.mark.parametrize("token, method, goes", [("", "GET", True), (TOKEN, "GET", False), ("", "POST", False)])
def test_by_the_proxy_goes_the_public_question_alone(proxied, token, method, goes):
    proxy, profile = proxied
    with contextlib.nullcontext() if goes else pytest.raises(httpx.ConnectError, match=BEHIND):
        _asked_by_hand(profile, token, [profile.url], False, path="/ext/collab/v1/health", method=method)
    assert bool(proxy.raw) is goes


@pytest.fixture
def unknown(monkeypatch):
    """An httpx whose pool is of a kind that collab does not know: a later one, or one that another tool has wrapped."""
    import httpcore
    for transport, pool in ((httpx.HTTPTransport, httpcore.ConnectionPool), (httpx.AsyncHTTPTransport, httpcore.AsyncConnectionPool)):
        def made(self, *args, _real=transport.__init__, _kind=type("Another", (pool,), {}), **more):
            _real(self, *args, **more)
            self._pool.__class__ = _kind
        monkeypatch.setattr(transport, "__init__", made)


@pytest.mark.parametrize("way", [_by_a_command, WAYS[2]])
def test_an_httpx_that_collab_does_not_know_takes_nothing_to_a_plain_address(at, member, unknown, way):  # noqa: F811
    """THE RULE WAS OFF IN SILENCE: the proof was asked for once, by a request, one line in the log said so, and the host that came after was sent the
    token and a message's words. Here it is the host itself, and nothing goes to it either."""
    host = at("host")
    with pytest.raises(REFUSED) as end:
        way(member(host.url))
    said = str(end.value)
    assert _carried(host) == [] and f"httpx {httpx.__version__}" in said and "https link" in said and "Install collab again" in said
    assert away.answered(end.value) == "cannot_ask"


@pytest.mark.parametrize("name", ["me", "another"])
def test_nor_does_a_join_go_by_one(door, unknown, name):
    host = door("host")
    with pytest.raises(H.HubError, match="cannot ask who answers"):
        _join(host, name)
    assert _carried(host) == []


def test_and_elsewhere_it_goes_on_as_it_did(at, member, unknown):  # noqa: F811
    """For one that keeps no key: asked by a request, the host proves itself by the token."""
    host = at("host")
    _by_a_command(member(host.url, key=""))
    assert _carried(host) == ["token"]


def test_no_install_brings_an_httpx_that_was_not_tried():
    """What is refused above is met by nobody who installs collab as it says: both libraries are bounded from above."""
    import httpcore
    from packaging.requirements import Requirement
    needs = {one.name: one.specifier for one in map(Requirement, pytest.importorskip("tomllib").loads(
        (Path(__file__).parents[1] / "pyproject.toml").read_text())["project"]["dependencies"])}
    for name, tried, untried in (("httpx", ("0.28.1", "0.29.0", httpx.__version__), "0.30"), ("httpcore", ("1.0.5", "1.0.7", "1.0.9", httpcore.__version__), "1.1")):
        assert [needs[name].contains(version) for version in tried] == [True] * len(tried) and not needs[name].contains(untried), name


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
