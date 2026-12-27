"""A room's name, a thread's or a message's body cannot make everybody's snapshot unreadable.

The words of a message were held to 8,000 characters and everything beside them to
nothing; a task's room, which is in everybody's ROSTER, likewise: one request of
3,000,000 characters and nobody could read who was there.
"""

from __future__ import annotations

import json

import pytest
from test_hub import _join

from collab.compatibility import request_headers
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
