"""A host the session has moved away from is sent no bearer, and nothing queued is lost (H6.1).

When a session moves to another host its term goes up. The old machine can come
back on the old address and answer for the right session id: the session check
alone would hand it the token and settle its answers as final. The client
remembers the highest term it was served under, beside the profile, and treats a
lower one as «no answer». The assertions read the RAW bytes the former host
received (the stand-in of test_a_token_never_reaches_another_sessions_hub).
"""
from __future__ import annotations

from this_version import OUR_JOIN

import asyncio
import hashlib
import json
import subprocess
import sys
from urllib.parse import parse_qsl

import httpx
import pytest

from collab import succession
from collab.client import host_term, light_http, operations
from collab.client import hub_client as H
from collab.compatibility import STALE_HOST, HostProof, check_host
from test_a_token_never_reaches_another_sessions_hub import MINE, OTHER, TOKEN, StandIn, _op, _profile


#: The session's hosts, one key each. A stand-in proves itself with the first unless told otherwise.
KEY, NEXT = succession.new_signing_key(), succession.new_signing_key()


def proven(term, key=KEY):
    return succession.Term(term, key[1])


class Host(StandIn):
    """This session's id, a chosen `/identity` body, and one answer for everything else.

    It PROVES itself as a real hub does (`key`), knowing TOKEN's hash (`knows`), unless `key` is None:
    then it only claims."""

    def __init__(self, term=1, answer=(200, {"api_version": 1}), key=KEY, knows=(TOKEN,), links=()):
        self.key, self.knows, self.links = key, knows, list(links)
        self.identity_body = {"session_id": MINE, **({} if term is None else {"term": term})}
        self.answer = answer
        super().__init__(identity=MINE, health=MINE)

    def _one(self, conn):
        import socket
        first = conn.recv(65536, socket.MSG_PEEK).split(b"\r\n")[0]
        if b"/identity" in first:
            status, body = 200, dict(self.identity_body)
            query = first.split(b" ")[1].partition(b"?")[2].decode()
            if self.key and "term" in body:
                asked = dict(parse_qsl(query))
                known = {succession.who(h): h for h in (hashlib.sha256(t.encode()).hexdigest() for t in self.knows)}
                body.update(succession.answer(
                    asked, session=body["session_id"], term=body["term"], key=self.key,
                    token_hash=known.get(asked.get("who"), ""), links=self.links))
        elif b"/compatibility" in first or b"/health" in first:
            return super()._one(conn)
        else:
            status, body = self.answer
        with conn:
            self.raw.append(self.whole(conn))
            out = json.dumps(body).encode()
            conn.sendall(b"HTTP/1.1 %d X\r\nContent-Type: application/json\r\nContent-Length: %d\r\n"
                         b"Connection: close\r\n\r\n" % (status, len(out)) + out)


@pytest.fixture()
def host():
    made = []

    def make(*a, **kw):
        made.append(Host(*a, **kw))
        return made[-1]
    yield make
    for h in made:
        h.close()


def _client(profile):
    return H.HubClient(profile.url, profile.token, session=profile.session_id, state_dir=profile.dir)


def test_no_reader_sends_a_bearer_to_a_host_of_a_lower_term(tmp_path, host):
    """All four readers: the client behind the commands and the outbox, the dashboard's reads,
    the daemon's preflight and the approval transport. The op waits, with no attempt counted."""
    from collab.client.passkey_adapter import AdapterError, ApprovalTransport
    old = host(term=2)
    profile = _profile(tmp_path, old.url)
    profile.participant_id = "p_aaaaaaaaaaaa"
    host_term.remember(profile.dir, proven(3))
    with _client(profile) as client, pytest.raises(H.StaleHost, match="former host"):
        client.snapshot()
    outcome = operations.submit(profile, _op("5"))
    assert outcome["state"] == "queued" and outcome["detail"] == host_term.said(profile.dir), outcome
    row = operations.Outbox(profile.dir).get(_op("5")["op_id"])
    assert row["state"] == "queued" and not int(row.get("attempts") or 0), row
    with pytest.raises(light_http.LightError, match="former host"):
        light_http.get_json(profile, "/ext/collab/v1/intakes", maximum=64 * 1024)

    async def the_async_two():
        async with httpx.AsyncClient() as client:
            with pytest.raises(RuntimeError, match="former host"):
                await check_host(client, old.url, MINE, host_term.known(profile.dir))
        transport = ApprovalTransport(profile)
        try:
            with pytest.raises(AdapterError, match="nothing was sent"):
                await transport.request("GET", "keys")
        finally:
            await transport.close()
    asyncio.run(the_async_two())
    assert old.raw and old.leaked() == [], old.leaked()
    assert host_term.known(profile.dir) == 3


def test_a_proved_term_is_remembered_once_the_host_has_accepted_the_token(tmp_path, host):
    refusing = host(term=2, answer=(403, {"detail": "no"}))
    profile = _profile(tmp_path, refusing.url)
    with _client(profile) as client, pytest.raises(H.HubError):
        client.snapshot()
    assert host_term.known(profile.dir) == 0
    for read in (lambda p: _client(p).snapshot(),
                 lambda p: light_http.get_json(p, "/ext/collab/v1/intakes", maximum=4096)):
        serving = host(term=2)
        profile.url = serving.url
        read(profile)
        known = host_term.known(profile.dir)
        assert (known, known.key) == (2, KEY[1])
        (profile.dir / host_term.FILE).unlink()




def test_the_approval_transport_remembers_too(tmp_path, host):
    from collab.client.passkey_adapter import ApprovalTransport
    profile = _profile(tmp_path, host(term=6).url)
    profile.participant_id = "p_aaaaaaaaaaaa"

    async def run():
        transport = ApprovalTransport(profile)
        await transport.request("GET", "keys")
        await transport.close()
    asyncio.run(run())
    assert host_term.known(profile.dir) == 6


def test_a_hub_that_names_no_term_goes_on_as_before_until_the_session_has_moved():
    def fault(known, *answers):
        proof = HostProof(MINE, proven(known) if known else 0)
        for status, answer in answers:
            if proof.take(status, answer):
                break
        return proof.fault
    named, other = {"session_id": MINE}, {"session_id": OTHER, "term": 9}
    for known in (0, 1):                                                             # an older build
        assert fault(known, (200, named)) == "" == fault(known, (404, None), (200, named))
        assert fault(known, (404, None), (404, None)) == "unproven" == fault(known, (200, {}), (200, {}))   # no hub of 2.x
    # Handed over once, the session is held by a host that speaks terms (R7C-3): neither an
    # old build nor one that names no session at all is it.
    assert fault(3, (200, named)) == "stale" == fault(3, (404, None), (200, named))
    assert fault(3, (404, None), (404, None)) == "stale"
    assert fault(3, (404, None), (503, None)) == "unproven"
    assert fault(0, (200, {**named, "term": 1})) == ""
    assert fault(3, (200, {**named, "term": 3})) == "claimed"                         # its term, and no proof
    assert fault(3, (200, {**named, "term": 2})) == "stale" and fault(1, (200, other)) == "wrong"
    # /identity over its rate bound: /health proves the session and says nothing of the term.
    assert fault(3, (429, None), (200, named)) == "unproven"
    assert fault(1, (429, None), (200, named)) == ""                                 # nothing is below 1
    for unreadable in ("4", True, 0, -1, 2**31, None, 1.5):
        assert fault(3, (200, {**named, "term": unreadable})) == "unproven", unreadable


def test_the_remembered_term_survives_bad_files_and_never_goes_down(tmp_path):
    assert host_term.known(None) == host_term.known(tmp_path / "absent") == 0
    host_term.remember(tmp_path / "absent", 4)
    assert not (tmp_path / "absent").exists()
    path = tmp_path / host_term.FILE
    for bad in ("", "{", "[]", '{"term": "9"}', '{"term": -1}', "[" * 5000, '{"term": 9' + " " * 5000 + "}",
                '{"term": 9}', '{"term": 9, "key": "x"}', '{"term": 9, "key": 7}'):   # claimed, never proved
        path.write_text(bad)
        assert host_term.known(tmp_path) == 0, bad[:20]
    host_term.remember(tmp_path, proven(5))
    for less in (proven(2), None, 9, succession.Term(9)):
        host_term.remember(tmp_path, less)
    assert host_term.known(tmp_path) == 5 and host_term.known(tmp_path).key == KEY[1]
    assert not list(tmp_path.glob("*.tmp")), "a half-written file was left behind"


def test_two_processes_that_remember_at_once_keep_the_higher(tmp_path):
    """Read and replace without a lock, the slower writer puts a lower term back."""
    code = ("import sys\nfrom collab.client import host_term\nfrom collab.succession import Term\n"
            f"for t in range(int(sys.argv[2]), 400, 4): host_term.remember(sys.argv[1], Term(t, {KEY[1]!r}))\n")
    running = [subprocess.Popen([sys.executable, "-c", code, str(tmp_path), str(first)]) for first in (1, 2, 3, 4)]
    assert [p.wait(timeout=60) for p in running] == [0, 0, 0, 0]
    assert host_term.known(tmp_path) == 399


@pytest.mark.parametrize("authority, words", [("frozen", "being handed to another host"),
                                              ("relinquished", "no longer holds the session")])
def test_a_host_without_authority_is_said_in_plain_words_and_the_op_waits(tmp_path, host, authority, words):
    """It read «the hub failed while answering an operation (503)», and the attempt was counted as
    one that may have been recorded, though the host says it was not."""
    hub = host(answer=(503, {"error": "not_authority", "authority": authority, "term": 1, "detail": "x"}))
    profile = _profile(tmp_path, hub.url)
    outcome = operations.submit(profile, _op("7"))
    assert outcome["state"] == "queued" and words in outcome["detail"], outcome
    row = operations.Outbox(profile.dir).get(_op("7")["op_id"])
    assert row["state"] == "queued" and not int(row.get("attempts") or 0), row
    waits = operations.Outbox(profile.dir).figures()["deferred_until"]
    assert bool(waits) is (authority == "frozen"), waits
    from collab.client import composer
    with _client(profile) as client:
        for ask in (client.snapshot, client.replay_page, lambda: client.goal("g_1")):
            with pytest.raises(H.NotAuthority, match=words):
                ask()
        with pytest.raises(composer._Refused, match=words):
            composer._post(client, "/ext/collab/v1/messages", {"text": "x"})


def test_another_503_is_still_an_unknown_outcome(tmp_path, host):
    profile = _profile(tmp_path, host(answer=(503, {"detail": "busy"})).url)
    outcome = operations.submit(profile, _op("9"))
    assert outcome["state"] == "queued" and "detail" not in outcome, outcome
    assert int(operations.Outbox(profile.dir).get(_op("9")["op_id"])["attempts"]) == 1


def test_a_real_hub_that_is_frozen_keeps_the_op_and_takes_it_once_thawed(tmp_path, live_server):
    """The hub's half and this one, over HTTP: refused while frozen, recorded after, term kept."""
    r = httpx.post(f"{live_server['base']}/ext/collab/v1/join", timeout=10, json={
        **OUR_JOIN, "invite": live_server["invite"], "name": "ann",
        "hello": {"orchestration": 1, "machine_id": "m_00000000000000aa"}}).json()
    profile = _profile(tmp_path, live_server["base"], session=r["session_id"])
    profile.token = r["token"]
    with _client(profile) as client:
        client.snapshot()
        assert host_term.known(profile.dir) == 1
        store = live_server["store"]
        store.move_authority("freeze", "handoff")
        with pytest.raises(H.NotAuthority, match="being handed"):
            client._coded("POST", "/ext/collab/v1/messages", {"text": "hi", "room": "general"})
        client.snapshot()                                   # a frozen session can still be read
        store.move_authority("thaw")
        client._coded("POST", "/ext/collab/v1/messages", {"text": "hi", "room": "general"})


def test_a_host_that_names_no_term_is_sent_nothing_once_the_session_has_moved(tmp_path, host):
    """An old machine restarted on a build from before terms: with term 5 on file it was sent the
    bearer, though a host at term 1 was not. Before any handoff it is served, as ever."""
    old = host(term=None)
    profile = _profile(tmp_path, old.url)
    with _client(profile) as client:
        client.snapshot()
    assert len(old.leaked()) == 1 and host_term.known(profile.dir) == 0
    host_term.remember(profile.dir, proven(5))
    with _client(profile) as client, pytest.raises(H.StaleHost):
        client.snapshot()
    with pytest.raises(light_http.LightError, match="former host"):
        light_http.get_json(profile, "/ext/collab/v1/intakes", maximum=4096)
    assert len(old.leaked()) == 1, old.leaked()


@pytest.mark.parametrize("term", [1, None])
def test_a_former_host_is_not_given_the_proof_of_a_returning_guest(tmp_path, host, monkeypatch, term):
    """Joining looked at the session a host names and not at its term, so a former host at the
    saved address was sent the resume token in the /join body (R7C-2). The current one still is."""
    from collab.client import onboard
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "config.json"))
    former = host(term=term, answer=(401, {"detail": "no"}))
    profile = _profile(tmp_path, former.url)
    profile.save()
    host_term.remember(profile.dir, proven(5))
    with pytest.raises(H.HubError, match="nothing was joined.*former host.*host-term.json"):
        onboard.join_session(f"{former.url}/#inv_{'k' * 24}", name="ann", start_daemon=False)
    assert former.leaked() == [] and not any(b"/join " in r for r in former.raw), former.raw
    former.identity_body["term"] = 5
    with pytest.raises(H.HubError):                         # this stand-in refuses every join
        onboard.join_session(f"{former.url}/#inv_{'k' * 24}", name="ann", start_daemon=False)
    assert len(former.leaked()) == 1 and b"/join " in former.leaked()[0], former.leaked()


def test_a_session_id_that_is_a_path_is_never_looked_up(tmp_path, host, monkeypatch):
    """The id is the host's own word: with a token saved for this address, one that answers
    `../../elsewhere` must not have a file read for it."""
    from collab.client import onboard
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "config.json"))
    liar = host(answer=(401, {"detail": "no"}))
    _profile(tmp_path, liar.url).save()
    liar.identity_body["session_id"] = "../../elsewhere"
    asked = []
    monkeypatch.setattr(host_term, "known", lambda directory: asked.append(directory) or 0)
    with pytest.raises(H.HubError):
        onboard.join_session(f"{liar.url}/#inv_{'k' * 24}", name="ann", start_daemon=False)
    assert asked == [] and liar.leaked() == [], (asked, liar.leaked())


# Whoever knows the token's hash can prove a FIRST contact: a copy of the session holds it. That one
# case is the limit, and is the next test's.
@pytest.mark.parametrize("claim, first_contact", [("no proof", True), ("no proof", False),
                                                  ("another key", False), ("not the token's hash", True),
                                                  ("not the token's hash", False)])
def test_a_host_that_claims_a_term_locks_nobody_out(tmp_path, host, claim, first_contact):
    """One that accepted any token and claimed a huge term was believed over the real hub from then on,
    for good (R7C-16). Now it is sent no token, and the real hub is served as before."""
    made = {"no proof": {"key": None}, "another key": {"key": NEXT},
            "not the token's hash": {"key": NEXT, "knows": ("another",)}}[claim]
    liar, real = host(term=2**31 - 1, **made), host(term=1)
    profile = _profile(tmp_path, real.url)
    if not first_contact:
        _client(profile).snapshot()
    profile.url = liar.url
    with _client(profile) as client, pytest.raises(H.SessionUnproven, match="does not prove it"):
        client.snapshot()
    with pytest.raises(light_http.LightError, match="does not prove it"):
        light_http.get_json(profile, "/ext/collab/v1/intakes", maximum=4096)
    assert liar.leaked() == []
    profile.url = real.url
    _client(profile).snapshot()
    assert host_term.known(profile.dir) == 1


def test_a_participant_shut_out_is_told_where_the_term_came_from_and_can_undo_it(tmp_path, host):
    """Somebody with a copy of the session could still prove a first contact."""
    liar, real = host(term=2**31 - 1, key=NEXT), host(term=1)
    profile = _profile(tmp_path, liar.url)
    with _client(profile) as client:
        client.snapshot()
    profile.url = real.url
    with _client(profile) as client, pytest.raises(H.StaleHost) as caught:
        client.snapshot()
    said, path = str(caught.value), profile.dir / host_term.FILE
    assert str(path) in said and liar.url in said and str(2**31 - 1) in said, said
    assert "delete that file" in said and "fresh link" in said and TOKEN not in said, said
    outcome = operations.submit(profile, _op("9"))
    assert outcome["state"] == "queued" and str(path) in outcome["detail"], outcome
    path.unlink()
    with _client(profile) as client:
        client.snapshot()
    assert host_term.known(profile.dir) == 1


def test_what_a_host_put_in_the_file_is_printed_clean_and_an_old_file_still_reads(tmp_path):
    path = tmp_path / host_term.FILE
    path.write_text(json.dumps({"term": 4, "key": KEY[1]}))
    assert "term 4 from a host, which proved it" in host_term.said(tmp_path)
    path.write_text(json.dumps({"term": 4, "key": KEY[1], "at": 1e300, "url": "http://h/\x1b[2J" + "x" * 900}))
    said = host_term.said(tmp_path)
    assert "\x1b" not in said and len(said) < 900, said
    path.unlink()
    assert host_term.said(tmp_path) == STALE_HOST == host_term.said(None)
