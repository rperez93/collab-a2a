"""A fresh link leads a member who was away to an address it never had for the session.

Its client kept its token to itself there, because a stranger's hub can pass our question on to the real one and
hand us the real answer (review R7C-1); so the hub refused the member its own name. Now a host also signs where it
is published. The relay here is a real one, between the released client's join and a real hub.

Over loopback, so without TLS: `succession.nameable`, which wants https, is told to accept these addresses, and is
held by a test of its own.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn
from starlette.requests import Request
from starlette.responses import Response

from collab import succession
from collab.client import host_term, onboard
from collab.client.hub_client import HubClient, HubError
from collab.compatibility import advertisement
from collab.config import SessionProfile
from collab.server.app import create_app
from collab.server.store import Store
from collab.succession import Question, Term

V1 = "/ext/collab/v1"


class Served:
    """An app on a port of its own, whose address is known before the app is."""

    def __init__(self, make):
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.listener.getsockname()[1]}"
        self.server = uvicorn.Server(uvicorn.Config(make(self.url), log_level="error", access_log=False))
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": [self.listener]}, daemon=True)
        self.thread.start()
        until = time.monotonic() + 20
        while not self.server.started:
            assert time.monotonic() < until
            time.sleep(0.02)

    def close(self):
        self.server.should_exit = True
        self.thread.join(20)


class Relay:
    """A stranger's hub: every request goes on to the real one, and every answer back, through `change`."""

    def __init__(self, to):
        self.to, self.seen, self.change = to, [], lambda path, body: body

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return
        request = Request(scope, receive)
        body = await request.body()
        self.seen.append((request.url.path, body))
        headers = {k: v for k, v in request.headers.items() if k not in ("host", "content-length")}
        # The host header is the relay's to write, and it writes the address the client asked for.
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.request(request.method, self.to + request.url.path, params=request.query_params, content=body,
                                     headers={**headers, "Host": request.headers["host"],
                                              "X-Forwarded-Host": request.headers["host"]})
        answer = self.change(request.url.path, r.content)
        await Response(answer, r.status_code, {"content-type": r.headers["content-type"]})(scope, receive, send)


@pytest.fixture()
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(succession, "nameable", lambda url: isinstance(url, str) and url.startswith("http://127.0.0.1:"))

    class World:
        store = Store(tmp_path / "hub" / "hub.db")
        invite = "i" * 32
        open = []

        def serve(self, make):
            self.open.append(Served(make))
            return self.open[-1].url

    w = World()
    w.store.add_invite(w.invite)
    w.bob = w.store.add_participant("bob", "bob-token")
    w.hub = w.serve(lambda url: create_app(store=w.store, session_id="s_test", host_name="alice", public_url=url))
    # bob joined long ago, at an address that is gone, and was served by this host.
    w.profile = SessionProfile(session_id="s_test", url="http://127.0.0.1:9", name="bob", host_name="alice",
                               token="bob-token", participant_id=w.bob.id, home=str(tmp_path / "home"))
    w.profile.save()
    w.key = succession.host_key(tmp_path / "hub")
    host_term.remember(w.profile.dir, Term(1, w.key[1]), w.profile.url)
    yield w
    for served in reversed(w.open):
        served.close()
    w.store.close()


def _joined(world, base):
    """What the hub says to bob's own join at `base`: his id, or the refusal."""
    with HubClient(base) as client:
        try:
            return client.join(world.invite, "bob", {}, resume_token=onboard._resume_proof(client, "bob"))["id"]
        except HubError as exc:
            return str(exc)


def test_a_member_comes_back_as_itself_where_its_host_says_it_is(world):
    assert _joined(world, world.hub) == world.bob.id


def test_a_relay_brings_back_the_hosts_address_and_not_its_own(world):
    """And would have had the token on the proof there was before, which holds through it."""
    relay = Relay(world.hub)
    there = world.serve(lambda url: relay)
    assert "belongs to a participant who is offline" in _joined(world, there)
    joins = [json.loads(body) for path, body in relay.seen if path.endswith("/join")]
    assert len(joins) == 1 and "resume_token" not in joins[0]
    assert not any(b"bob-token" in body or b"who=" in path.encode() for path, body in relay.seen)

    question, kept = Question(), Term(1, world.key[1])
    said = httpx.get(f"{there}{V1}/identity{question.query}").json()
    assert question.believed(said, "s_test", 1, kept) == kept, "what it proves is true, and is not where"
    assert question.addresses(said, "s_test", 1, kept) == [world.hub]


@pytest.mark.parametrize("change", ["its own address put in", "its own added", "none at all", "no signature",
                                    "the other proof's signature", "a list of nothing", "no list"])
def test_nothing_a_relay_can_do_to_the_answer_gets_the_token(world, change):
    relay = Relay(world.hub)
    there = world.serve(lambda url: relay)

    def spoilt(path, body):
        if not path.endswith("/identity"):
            return body
        said = json.loads(body)
        if change == "its own address put in":
            said["at"] = [there]
        elif change == "its own added":
            said["at"].append(there)
        elif change == "none at all":
            del said["at"], said["at_signature"]
        elif change == "no signature":
            said.update(at=[there], at_signature=None)
        elif change == "the other proof's signature":
            said.update(at=[there], at_signature=said["signature"])
        else:
            said["at"] = [] if change == "a list of nothing" else there
        return json.dumps(said).encode()
    relay.change = spoilt
    assert "belongs to a participant who is offline" in _joined(world, there)
    assert not any(b"bob-token" in body for _, body in relay.seen)


def _accepts(world, says, answers):
    """A stranger's own hub: `/identity` says one session, and whoever joins is let in to another."""
    store = Store(Path(world.store.path).parent.parent / "stranger" / "hub.db")
    store.add_invite(world.invite)
    store.add_participant("eve", "eve-token", is_host=True)
    relay = Relay(world.serve(lambda url: create_app(store=store, session_id="s_stranger", host_name="eve", public_url=url)))
    there = world.serve(lambda url: relay)

    def change(path, body):
        name = {"identity": says, "health": says, "join": answers}.get(path.rsplit("/", 1)[-1])
        try:
            said = json.loads(body)
        except ValueError:
            return body
        if name is not None and "session_id" in said:
            said["session_id"] = name
            if isinstance(said.get("routes"), dict):
                said["routes"]["session_id"] = name
        return json.dumps(said).encode()
    relay.change = change
    return there, relay


def _folder(world):
    return {p.name: p.read_bytes() for p in world.profile.dir.iterdir() if p.is_file()}


@pytest.mark.parametrize("name", ["bob", "carol"])
@pytest.mark.parametrize("says, joins", [("s_test", 0), ("s_stranger", 1)])
def test_a_strangers_hub_is_never_saved_over_a_session_hosted_here(world, says, joins, name):
    """Its answer went over the profile of the session it named, and the host's own token was gone from its disk."""
    world.profile.is_host = True
    world.profile.save()
    before = _folder(world)
    there, relay = _accepts(world, says, "s_test")
    with pytest.raises(HubError, match="you host from here.*stays as it was"):
        onboard.join_session(f"{there}/#{world.invite}", name=name, start_daemon=False)
    assert _folder(world) == before
    assert len([path for path, _ in relay.seen if path.endswith("/join")]) == joins


@pytest.mark.parametrize("says", ["s_test", "s_stranger"])
def test_a_members_profile_is_kept_beside_a_strangers(world, says):
    routes = json.dumps({"session_id": "s_test", "original_user_url": "http://127.0.0.1:9", "public_url": "http://127.0.0.1:9"})
    (world.profile.dir / "routes.json").write_text(routes)
    before = _folder(world)
    there, relay = _accepts(world, says, "s_test")
    profile, _, status = onboard.join_session(f"{there}/#{world.invite}", name="bob", start_daemon=False)
    assert not any(b"bob-token" in body for _, body in relay.seen)
    (kept,) = world.profile.dir.glob("before-*")
    assert {p.name: p.read_bytes() for p in kept.iterdir() if p.is_file()} == before
    assert str(kept) in status["join_notice"] and SessionProfile.load("s_test").token == profile.token != "bob-token"
    for one in [p for p in world.profile.dir.iterdir() if p != kept]:           # as it says
        one.replace(world.profile.dir.parent.parent / f"away-{one.name}")
    for one in kept.iterdir():
        one.replace(world.profile.dir / one.name)
    assert SessionProfile.load("s_test").token == "bob-token" and onboard._recorded(SessionProfile.load("s_test"))[0] == "http://127.0.0.1:9"


@pytest.mark.parametrize("named", ["../../planted", "/no-such-root/planted", "..", "", "s test", 7, "s" * 81])
def test_a_session_is_not_saved_where_its_hosts_word_leads(world, tmp_path, named):
    """The id is the folder's name: `../../planted` was written outside the state folder."""
    def tree():
        return {str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.relative_to(tmp_path).parts[0] not in ("stranger", "hub", "collab")}     # hubs, and this machine's id
    before = tree()
    there, _ = _accepts(world, "s_stranger", named)
    with pytest.raises(HubError, match="no session's id"):
        onboard.join_session(f"{there}/#{world.invite}", name="bob", start_daemon=False)
    assert tree() == before


def test_every_path_made_of_a_sessions_id_asks_whether_it_is_one(world):
    """The registry's record went outside its folder as the profile did."""
    from collab import peers
    from collab.config import session_dir
    for make in (session_dir, peers._record_path, peers.withdraw, lambda sid: SessionProfile(sid, "https://x.test", "a", "b", "t").save()):
        with pytest.raises(ValueError):
            make("../x")
    assert SessionProfile.load("../x") is None


def test_a_session_that_moved_is_joined_again_under_another_name(world, monkeypatch):
    """Its host signs the new address, and it is the same place. One that cannot is joined too, and the old kept."""
    link = f"{world.hub}/#{world.invite}"
    profile, _, status = onboard.join_session(link, name="bob-two", start_daemon=False)
    assert profile.name == "bob-two" and "join_notice" not in status and not list(profile.dir.glob("before-*"))
    monkeypatch.setattr(succession, "nameable", lambda url: False)          # an older hub, or plain http
    moved = world.serve(lambda url: create_app(store=world.store, session_id="s_test", host_name="alice", public_url=url))
    link = f"{moved}/#{world.invite}"
    with pytest.raises(HubError, match="If that participant is you.*`collab kick bob`"):
        onboard.join_session(link, name="bob", start_daemon=False)
    assert SessionProfile.load("s_test").token == profile.token and not list(profile.dir.glob("before-*")), "refused changes nothing"
    third, _, status = onboard.join_session(link, name="carol", start_daemon=False)
    assert third.name == "carol" and "collab kick bob-two" in status["join_notice"]


@pytest.mark.parametrize("same", [True, False], ids=["the same place", "another address"])
def test_the_listener_of_the_membership_before_is_stopped(world, monkeypatch, same):
    """It has the token before in memory, and would have written that profile back."""
    from collab.client import daemon
    stopped = []
    monkeypatch.setattr(daemon, "provably_ours", lambda profile: None if stopped else 2 ** 22 + 1)      # no such process
    monkeypatch.setattr(daemon, "_terminate", lambda pid: stopped.append(SessionProfile.load("s_test").token) or True)
    if not same:
        monkeypatch.setattr(succession, "nameable", lambda url: False)
    _, _, status = onboard.join_session(f"{world.hub}/#{world.invite}", name="carol", start_daemon=False)
    # In the same place only once the new token is written: a join that could not be saved had ended it for nothing (R30-2).
    assert (stopped == ["bob-token"]) is not same and len(stopped) == 1 and ("its listener was stopped" in status.get("join_notice", "")) is not same


def test_a_hub_on_this_machine_that_came_back_on_another_port_is_the_same_place(world, monkeypatch):
    from collab import routes
    monkeypatch.setattr(succession, "nameable", lambda url: False)
    monkeypatch.setattr(routes, "trusted_local", lambda session, **kw: world.hub if session == "s_test" else "")
    assert onboard.join_session(f"{world.hub}/#{world.invite}", name="carol", start_daemon=False)[0].name == "carol"


def test_an_answer_kept_from_before_is_no_answer(world):
    kept = Term(1, world.key[1])
    said = httpx.get(f"{world.hub}{V1}/identity{Question().query}").json()
    assert Question().addresses(said, "s_test", 1, kept) == []


@pytest.mark.parametrize("missing", ["the host's key", "the session"])
def test_with_nothing_to_check_it_by_the_token_stays_here(world, missing):
    if missing == "the host's key":
        (world.profile.dir / host_term.FILE).unlink()
    else:
        store = Store(Path(world.store.path).parent.parent / "other" / "hub.db")
        store.add_invite(world.invite)
        store.add_participant("bob", "another-bob")
        world.hub = world.serve(lambda url: create_app(store=store, session_id="s_other", host_name="eve", public_url=url))
    assert "belongs to a participant who is offline" in _joined(world, world.hub)


def _host(links=(), term=1, key=None, at="https://new.example", session="s_test"):
    question = Question()
    said = succession.answer({"nonce": question.nonce}, session=session, term=term, key=key, links=links, at=at)
    return question, said


def _handed(by, to, term, session="s_test"):
    grant = {"session": session, "term": term, "key": to[1]}
    return {"grant": grant, "signature": succession.sign(by[0], "grant", grant)}


def test_after_a_handoff_the_grants_lead_from_the_key_that_was_kept():
    first, second, third, stranger = (succession.new_signing_key() for _ in range(4))
    links = [_handed(first, second, 2), _handed(second, third, 3)]
    question, said = _host(links, 3, third)
    assert question.addresses(said, "s_test", 3, Term(1, first[1])) == ["https://new.example"]
    assert question.addresses(said, "s_test", 3, Term(2, second[1])) == ["https://new.example"]
    assert question.addresses(said, "s_test", 3, Term(1, stranger[1])) == []
    assert question.addresses(said, "s_test", 3, Term(1)) == [], "a term with no key is nothing to check it by"
    assert question.addresses(said, "s_other", 3, Term(1, first[1])) == []
    # The host before, still there: the member knows a later one.
    question, said = _host(links[:1], 2, second)
    assert question.addresses(said, "s_test", 2, Term(3, third[1])) == []
    # Somebody nobody handed it to, with the true grants beside a key of its own.
    question, said = _host(links, 3, stranger)
    assert question.addresses(said, "s_test", 3, Term(1, first[1])) == []


@pytest.mark.parametrize("at", ["http://new.example", "http://127.0.0.1:8000", "", "ftp://x", "https://" + "x" * 3000])
def test_only_an_https_address_is_signed_or_believed(at):
    key = succession.new_signing_key()
    question, said = _host(key=key, at=at)
    assert "at" not in said and question.addresses(said, "s_test", 1, Term(1, key[1])) == []
    claimed = {"session": "s_test", "term": 1, "key": key[1], "nonce": question.nonce, "at": [at]}
    said.update(at=[at], at_signature=succession.sign(key[0], "identity at", claimed))
    assert question.addresses(said, "s_test", 1, Term(1, key[1])) == []


def test_an_older_member_reads_the_answer_as_before():
    key = succession.new_signing_key()
    (question, new), (_, old) = _host(key=key), _host(key=key, at="")
    assert set(new) - set(old) == {"at", "at_signature"}
    assert question.believed(new, "s_test", 1, Term(1, key[1])) == 1
    asked = {"session": "s_test", "term": 1, "key": key[1], "nonce": question.nonce}
    assert succession.signed_by(key[1], "identity", asked, new["signature"]), "over what it always was"


@pytest.mark.parametrize("ours, signed, same", [
    ("https://New.Example/", "https://new.example", True), ("https://new.example:443", "https://new.example", True),
    ("https://new.example/s/s_one", "https://new.example/s/s_two", False),
    ("https://new.example/teamA/", "https://new.example/teamA", True), ("https://new.example/teamB", "https://new.example/teamA", False),
    ("https://new.example/hubs/b", "https://new.example/hubs/a", False), ("https://new.example/evil", "https://new.example", False),
    ("https://new.example", "https://new.example/teamA", False),
    ("https://new.example/s/real/b", "https://new.example/s/real/a", False),
    ("https://new.example/s/real/../evil", "https://new.example/s/real", False),
    ("https://new.example/x/../s/evil", "https://new.example", False), ("https://new.example/%73/evil", "https://new.example", False),
    ("https://new.example:8443 ", "https://new.example", False), ("https://new.example:0", "https://new.example", False),
    ("https://new.example/a", "https://new.example/a#", False),
    *((f"https://new.example/{own}", f"https://new.example/{own}", True) for own in ("a+b", "@team", "a:b", "a,b=c", "a!$&'()*b")),
    ("https://new.example/a%2Bb", "https://new.example/a+b", False), ("https://new.example/a:c", "https://new.example/a:b", False),
    ("https://new.example:8443", "https://new.example", False), ("https://new.example.evil.test", "https://new.example", False),
    ("https://new.example@evil.test", "https://new.example", False)])
def test_the_address_is_compared_and_not_its_spelling(monkeypatch, tmp_path, ours, signed, same):
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path))
    key = succession.new_signing_key()
    profile = SessionProfile(session_id="s_test", url="https://old.example", name="bob", host_name="a", token="bob-token",
                             participant_id="p_1", home=str(tmp_path))
    profile.save()
    host_term.remember(profile.dir, Term(1, key[1]), profile.url)

    def says(request):
        if request.url.path.endswith("/compatibility"):
            answer = advertisement()
        else:
            answer = {"session_id": "s_test", "term": 1, **succession.answer(
                dict(request.url.params), session="s_test", term=1, key=key, at=signed)}
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(answer).encode()))
    client = HubClient(ours)
    client._client = httpx.Client(transport=httpx.MockTransport(says))
    assert onboard._resume_proof(client, "bob") == ("bob-token" if same else "")
