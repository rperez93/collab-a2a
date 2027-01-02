"""A member's saved token is its whole credential, and a join sends it to prove who comes back.

From 2.2.0 to 2.4.1 it went to any address whose link named the session: `https://stranger/?collab_session=ID#CODE`,
with the id that the public agent card shows. Whoever got a member to join by such a link had its token.
"""

from __future__ import annotations

import http.server
import json
import threading

import pytest

from collab.client import onboard
from collab.client.hub_client import HubError
from collab.compatibility import PROTOCOL_MAJOR, advertisement
from collab.config import SessionProfile

MINE, SECRET = "s_mine", "tok-secret-of-ann"


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))


def _saved(tmp_path, url, *, is_host=False, **routes):
    profile = SessionProfile(MINE, url, "ann", "alice", SECRET, is_host=is_host, participant_id="p_ann",
                             home=str(tmp_path / "home"))
    profile.save()
    if routes:
        (profile.dir / "routes.json").write_text(json.dumps({"session_id": MINE, **routes}))
    return profile


def _given(base, says=MINE, name="ann"):
    """The token that would go to a host at `base` which says that it serves `says`. (2.4.2 asked the link; since 2.5 the
    host itself is asked, and what it says can only keep the token here, too.)"""
    class Client:
        base_url = base

        def check_host(self):
            pass

        def host_session(self, known):
            known(says)
            return says

        def _ask_host(self):                    # and signs nothing: an older hub, or a stranger's
            return type("Older", (), {"named": says, "term": None})
    return onboard._resume_proof(Client(), name)


@pytest.fixture
def stranger():
    """Answers everything as a hub of MINE would before anybody is known to it, and keeps what it is sent."""
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _answer(self):
            seen.append((self.path, self.rfile.read(int(self.headers.get("content-length") or 0))
                         + str(self.headers).encode()))
            said = advertisement() if self.path.endswith("/compatibility") else {
                "ok": True, "status": "ok", "session_id": MINE, "protocol_major": PROTOCOL_MAJOR, "detail": "no"}
            body = json.dumps(said).encode()
            self.send_response(403 if self.path.endswith("/join") else 200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        do_GET = do_POST = _answer
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", seen
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("link", ["{}/?collab_session=s_mine#CODE", "{}/#CODE", "{}/s/s_mine?collab_session=s_mine#CODE"])
def test_a_strangers_link_that_names_our_session_is_not_sent_our_token(tmp_path, stranger, link):
    base, seen = stranger
    _saved(tmp_path, "https://where-it-is.example", original_user_url="https://where-it-is.example",
           public_url="https://where-it-is.example")
    with pytest.raises(HubError):
        onboard.join_session(link.format(base), name="ann", start_daemon=False)
    assert [path for path, _ in seen if path.endswith("/join")], "the join itself still goes, as a newcomer's"
    assert not [path for path, sent in seen if SECRET.encode() in sent]


def test_at_the_address_it_was_saved_for_it_is_sent(tmp_path, stranger):
    base, seen = stranger
    _saved(tmp_path, base)
    with pytest.raises(HubError):
        onboard.join_session(f"{base}/?collab_session={MINE}#CODE", name="ann", start_daemon=False)
    assert [path for path, sent in seen if SECRET.encode() in sent] == ["/ext/collab/v1/join"]


def test_a_member_comes_back_as_itself_by_its_own_link(live_server):
    """Against a real hub: the first join rewrites the profile's address to the hub's local route."""
    link = f"{live_server['base']}/#{live_server['invite']}"
    first, _, _ = onboard.join_session(link, name="ann", start_daemon=False)
    again, _, _ = onboard.join_session(link, name="ann", start_daemon=False)
    named, _, _ = onboard.join_session(link.replace("/#", "/?collab_session=s_test#"), name="ann", start_daemon=False)
    assert first.participant_id == again.participant_id == named.participant_id and first.token != again.token


@pytest.mark.parametrize("where", ["https://hub.example/", "https://HUB.example:443", "https://127.0.0.1:7001"])
def test_every_address_on_record_is_one_it_may_go_to(tmp_path, where):
    """The profile's own is the local route by now; the link the person has is the first one."""
    _saved(tmp_path, "https://127.0.0.1:7001", original_user_url="https://hub.example", public_url="https://hub.example")
    assert _given(where) == SECRET
    assert _given(where, "s_another") == _given(where, "") == "", "a host's word can keep it here"
    assert _given(where, name="bob") == ""


@pytest.mark.parametrize("saved, link, goes", [
    ("https://h.test/s/s_mine", "https://h.test/s/s_mine", True), ("https://h.test/s/s_mine", "https://h.test/s/s_two", False),
    ("https://h.test/teamA", "https://h.test/teamB", False), ("https://h.test", "https://h.test/evil", False),
    ("https://h.test/s/s_mine", "https://h.test/s/s_mine/../evil", False), ("https://h.test", "https://h.test/%2e%2e/evil", False),
    ("https://h.test", "https://h.test:8443 ", False), ("https://h.test", "https://me@h.test", False),
    # One thing apart in each of these, or no test holds that one by itself (review R19-2).
    ("https://h.test", "https://h.test:8443", False), ("https://h.test:8443", "https://h.test", False),
    ("https://h.test:7000", "http://h.test:7000", False), ("https://h.test/a", "https://h.test/x/../a", False),
    ("https://h.test", "https://h.test ", False), ("https://h.test/a;b", "https://h.test/a;b", False),
    ("https://h.test/%61", "https://h.test/%61", False), ("https://h.test", "https://h.test:0", False), ("https://h.test:0", "https://h.test:0", False),
    ("https://h.test/a", "https://h.test/a#", False), ("https://h.test/a", "https://h.test/a?", False),
    # Its own address, with what is sent as it is written, and the same with one thing apart.
    *((f"https://h.test/{own}", f"https://h.test/{own}", True) for own in ("a+b", "@team", "a:b", "a,b=c", "a!$&'()*b", "~me/-_.x")),
    ("https://h.test/a+b", "https://h.test/a%2Bb", False), ("https://h.test/a+b", "https://h.test/a b", False),
    ("https://h.test/a+b", "https://h.test/ab", False), ("https://h.test/a:b", "https://h.test/a:c", False), ("https://h.test", "http://h.test", False), ("https://h.test", "https://h.test.evil.test", False), ("", "", False)])
def test_an_address_is_compared_whole_as_it_is_connected_to(tmp_path, saved, link, goes):
    _saved(tmp_path, saved or "https://x.test", original_user_url=saved or "https://x.test")
    assert _given(link) == (SECRET if goes else "")


@pytest.mark.parametrize("saved", ["at another address", "nowhere"])
def test_a_member_whose_name_is_not_given_back_is_told_what_to_do(tmp_path, live_server, saved):
    """A free tunnel that came back under another address: told the name is taken, by itself."""
    live_server["store"].add_participant("ann", SECRET)
    if saved == "at another address":
        _saved(tmp_path, "https://old.example")
    link = f"{live_server['base']}/#{live_server['invite']}"
    with pytest.raises(HubError) as refused:
        onboard.join_session(link, name="ann", start_daemon=False)
    said = str(refused.value)
    assert "Ask the host to run `collab kick ann` and join again, or join under another name" in said and SECRET not in said
    # And it is so: removed, the name is free.
    live_server["store"].revoke(live_server["store"].resolve_name("ann"))
    assert onboard.join_session(link, name="ann", start_daemon=False)[0].name == "ann"


def test_a_moved_session_is_not_followed_and_a_hosts_token_never_goes(tmp_path):
    """After a move the member joins under another name, or the host removes the old one first."""
    _saved(tmp_path, "https://old.example")
    assert _given("https://new.example") == ""
    _saved(tmp_path, "https://old.example", is_host=True)
    assert _given("https://old.example") == ""
