"""A room's name, a thread's or a message's body cannot make everybody's snapshot unreadable.

The words of a message were held to 8,000 characters and everything beside them to
nothing; a task's room, which is in everybody's ROSTER, likewise: one request of
3,000,000 characters and nobody could read who was there.
"""

from __future__ import annotations

from this_version import OUR_JOIN

import json

import pytest
from test_hub import _join

from collab import cli, worker
from collab.compatibility import request_headers
from collab.config import SessionProfile
from collab.learnings import MAX_BODY, MAX_DESCRIPTION, MAX_TITLE
from collab.protocol import LABEL_MOST, Envelope
from collab.server.store import Store

EXT = "/ext/collab/v1"
LONG = "x" * 3_000_000
WORDS = "the parser is mended"
BESIDE = {"room": {"room": LONG}, "thread": {"thread": LONG}, "body": {"body": {"zz": LONG}}}


def _post(client, token, path, body):
    return client.post(EXT + path, json=body, headers=request_headers(token))


def _get(client, token, path):
    r = client.get(EXT + path, headers=request_headers(token))
    assert r.status_code == 200, r.text
    return len(r.content), r.json()


@pytest.mark.parametrize("beside", BESIDE.values(), ids=BESIDE)
def test_a_message_with_too_much_beside_its_words_is_refused_with_the_reason(client, session, beside):
    bob = _join(client, session)
    r = _post(client, bob["token"], "/messages", {"text": WORDS, **beside})
    assert r.status_code == 413 and "the limit is" in r.json()["detail"], r.text[:300]
    size, shot = _get(client, bob["token"], "/snapshot")
    assert size < 10_000 and not any(e.get("text") == WORDS for e in shot["recent"])


def test_the_largest_that_a_client_sends_arrives_whole(client, session):
    """A learning at every limit, in characters of four bytes; a thread at the limit."""
    bob = _join(client, session)
    wide = "\U0001f600"
    body = {"learning": {"slug": "a", "title": wide * MAX_TITLE, "description": wide * MAX_DESCRIPTION,
                         "body": wide * MAX_BODY, "tags": [wide * 30] * 8}}
    r = _post(client, bob["token"], "/messages", {"text": WORDS, "body": body, "thread": "t" * LABEL_MOST})
    assert r.status_code == 200, r.text[:300]
    said = next(e for e in _get(client, bob["token"], "/snapshot")[1]["recent"] if e.get("text") == WORDS)
    assert (said["body"], said["thread"]) == (body, "t" * LABEL_MOST)


@pytest.mark.parametrize("beside", BESIDE.values(), ids=BESIDE)
def test_a_message_stored_before_the_limit_is_served_with_its_words(client, session, beside):
    bob = _join(client, session)
    store = session["store"]
    env = store.append(Envelope(kind="chat", text=WORDS, sender="bob", sender_id="p_x"))
    store._db.execute("UPDATE events SET payload=? WHERE seq=?", (json.dumps({**env.to_dict(), **beside}), env.seq))
    store._db.commit()
    for path, key in (("/snapshot", "recent"), ("/history", "events"), ("/replay?since=0", "events")):
        size, page = _get(client, bob["token"], path)
        assert size < 10_000, f"{path}: {size} bytes"
        assert any(e.get("text") == WORDS for e in page[key]), path


@pytest.mark.parametrize("room", [LONG, {"a": "b"}], ids=["too long", "no name at all"])
def test_a_task_is_refused_a_room_nobody_can_have(client, session, room):
    bob = _join(client, session)
    r = _post(client, bob["token"], "/tasks", {"action": "propose", "id": "T_1", "title": "t", "room": room})
    assert r.status_code == 400 and "room" in r.json()["detail"], r.text[:300]
    size, roster = _get(client, bob["token"], "/participants")
    assert size < 10_000 and roster["tasks"] == []


def test_a_task_stored_before_the_limit_is_mended_when_the_session_opens(client, session):
    bob = _join(client, session)
    assert _post(client, bob["token"], "/tasks", {"action": "propose", "id": "T_1", "title": "t"}).status_code == 200
    store = session["store"]
    store._db.execute("UPDATE tasks SET room=?", (LONG,))
    store._db.commit()
    Store(store.path).close()       # what the updated host does with the session it finds
    size, roster = _get(client, bob["token"], "/participants")
    assert size < 10_000 and [t["id"] for t in roster["tasks"]] == ["T_1"]
    r = _post(client, bob["token"], "/tasks", {"action": "claim", "id": "T_1"})
    assert r.status_code == 200 and len(r.content) < 10_000, r.text[:300]


# --- and by the client, before it is sent --------------------------------------------------------------

SAYS = "the name of the {} is 230 characters and the limit is 200"


@pytest.fixture()
def bob(live_server, tmp_path, monkeypatch):
    """bob's own collab at a real hub, and what the hub is asked to take."""
    import httpx
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    joined = httpx.post(f"{live_server['base']}{EXT}/join", json={
        **OUR_JOIN, "invite": live_server["invite"], "name": "bob", "hello": {}}).json()
    profile = SessionProfile(session_id="s_test", url=live_server["base"], name="bob", host_name="alice", token=joined["token"],
                             home=str(tmp_path / "home"), participant_id=live_server["store"].participant_for_token(joined["token"]).id, room="general")
    profile.save()
    posted, real = [], httpx.Client.send

    def noted(self, request, **how):
        if request.method == "POST":
            posted.append(request.url.path)
        return real(self, request, **how)
    monkeypatch.setattr(httpx.Client, "send", noted)
    return profile, posted


@pytest.mark.parametrize("to", [[], ["--to", "alice"]], ids=["to the room", "to one"])
def test_a_send_into_a_thread_with_too_long_a_name_is_refused_and_nothing_leaves(bob, live_server, capsys, to):
    """The client cut the name itself on the way out and the hub answered «sent»: two threads that differ behind the two hundredth character
    became one, and nobody was told. The client of the release before was refused at the same hub."""
    assert cli.main(["send", WORDS, "--thread", "t" * 230, *to]) == 1
    assert SAYS.format("thread") in " ".join(capsys.readouterr().err.split())
    assert bob[1] == [] and not [e for e in live_server["store"].history(limit=50) if e.text == WORDS]
    assert cli.main(["send", WORDS, "--thread", "t" * 200, *to]) == 0
    assert [e.thread for e in live_server["store"].history(limit=50, viewer=bob[0].participant_id) if e.text == WORDS] == ["t" * 200]


@pytest.mark.parametrize("to_id", ["", "p_alice"])
@pytest.mark.parametrize("what", ["room", "thread"])
def test_no_way_a_client_sends_by_lets_a_long_name_through(bob, what, to_id):
    from collab.client.hub_client import HubClient, HubError
    with HubClient(bob[0].url, bob[0].token) as hub, pytest.raises(HubError, match=SAYS.format(what)):
        hub.send(Envelope(kind="chat", text=WORDS, to_id=to_id, **{what: "n" * 230}))
    assert bob[1] == []


def test_a_queued_message_with_too_long_a_name_is_refused_with_the_same_words(bob):
    store = worker.Store(bob[0].dir)
    with pytest.raises(ValueError, match=SAYS.format("thread")):
        store.send(WORDS, to="alice", to_id="p_a", thread="t" * 230)
    assert store.outbox() == []


def test_a_message_that_would_wait_for_the_host_is_refused_too():
    """Kept, it was refused an hour later, when nobody looked any more."""
    from collab.client import kept
    with pytest.raises(kept.CannotKeep, match=SAYS.format("thread") + "; nothing was sent"):
        kept.message(WORDS, room="general", thread="t" * 230)
    assert kept.message(WORDS, room="general", thread="t" * 200)["thread"] == "t" * 200
