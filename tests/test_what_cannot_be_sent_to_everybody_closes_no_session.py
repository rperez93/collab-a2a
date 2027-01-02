"""`Infinity` and half a character, `"\\ud800"`, are read out of JSON and cannot be written into it again.

One member posted `{"stats": {"foo": Infinity}}` by hand, and the roster was a 500 for everybody, over a restart too: nobody could read who is here.
Half a character did the same as the words of a message or as what a member is doing; and in a task's title it ended the write half way, after which
every join and every message was a 500 until somebody changed the board. No client of ours can send either. So: taken out or refused on the way in, and taken out where a
row that an earlier hub stored is served."""

from __future__ import annotations

import json

import pytest
from test_hub import _join

from collab.compatibility import request_headers
from collab.protocol import Envelope, is_sound, sound
from collab.server.events import _frame

EXT = "/ext/collab/v1"
END, HALF = float("inf"), "a\ud800b"
SHARED = ["/participants", "/snapshot", "/history", "/replay?after=0", "/tasks", "/projects", "/rooms"]


@pytest.fixture()
def hub(session):
    """A server's fault is an answer here, as it is outside, and not raised into the test."""
    from fastapi.testclient import TestClient
    with TestClient(session["app"], raise_server_exceptions=False) as client:
        yield client


def _post(client, token, path, body):
    return client.post(EXT + path, content=json.dumps(body), headers={**request_headers(token), "content-type": "application/json"})


def _everybody_reads(client, session, who):
    for path in SHARED:
        answer = client.get(EXT + path, headers=request_headers(who))
        assert answer.status_code == 200, f"{path}: {answer.status_code}"
        assert is_sound(answer.json()), path
    assert _join(client, session, name="eve")["token"], "and whoever comes gets in"


TAKEN = {
    "a figure": ("/stats", {"stats": {"foo": END, "context_pct": 41}}),
    "a figure that is no number": ("/stats", {"stats": {"foo": float("nan"), "context_pct": 41}}),
    "a figure's name": ("/stats", {"stats": {HALF: 1, "context_pct": 41}}),
    "a quota": ("/stats", {"stats": {"quotas": {"five_hour": {"used_pct": 3, "resets_at": HALF}}, "context_pct": 41}}),
    "what it does": ("/activity", {"state": "working", "what": HALF, "files": [HALF]}),
    "until when": ("/activity", {"state": "quiet", "until": END, "decayed": True}),
    "the words": ("/messages", {"text": HALF}),
    "a thread": ("/messages", {"text": "hi", "thread": HALF}),
    "beside the words": ("/messages", {"text": "hi", "body": {"a": END, "b": [HALF, END]}}),
    "a message's figures": ("/messages", {"text": "hi", "stats": {"foo": END}}),
}
REFUSED = {
    "a task": ("/tasks", {"action": "propose", "title": HALF}),
    "a task's revision": ("/tasks", {"action": "update", "id": "T_1", "title": "t", "revision": END}),
    "a project": ("/projects", {"action": "propose", "title": HALF}),
    "a room": ("/rooms", {"name": HALF}),
    "a comment": ("/comments", {"subject": "task", "id": "T_1", "text": HALF}),
    "a batch": ("/batch", {"action": "start", "name": HALF}),
    "a name": ("/rename", {"name": HALF}),
}


@pytest.mark.parametrize("path, body", TAKEN.values(), ids=TAKEN)
def test_what_a_member_says_of_itself_arrives_without_it(hub, session, path, body):
    bob = _join(hub, session)["token"]
    assert _post(hub, bob, path, body).status_code == 200
    _everybody_reads(hub, session, session["host_token"])
    stored = "".join(r[0] or "" for r in session["store"]._db.execute("SELECT payload FROM events UNION ALL SELECT meta FROM participants"))
    assert "Infinity" not in stored and "NaN" not in stored and "\\ud800" not in stored
    if path == "/stats":
        rows = hub.get(EXT + "/participants", headers=request_headers(bob)).json()["participants"]
        assert next(p for p in rows if p["name"] == "bob")["stats"]["context_pct"] == 41, "and the figures beside it stand"


def test_the_door_for_words_lets_none_of_it_in(hub, session, monkeypatch):
    """It is cleaned once more behind the door (the test below), so that nothing else was red with this line out. What stands behind is stood in for
    here: whoever builds something between the two has the message as it came through the door."""
    bob, came, inside = _join(hub, session)["token"], [], session["app"].state.hub

    async def behind(env, **_):
        came.append({"text": env.text, "thread": env.thread, "body": env.body, "stats": env.stats})
        env.seq = 1
        return env
    monkeypatch.setattr(inside, "publish", behind)
    assert _post(hub, bob, "/messages", {"text": HALF, "thread": HALF, "body": {"a": END, "b": 1}, "stats": {"foo": END, "tokens_in": 1}}).status_code == 200
    [message] = came
    assert is_sound(message) and message["body"]["b"] == 1 and message["stats"]["tokens_in"] == 1 and message["text"].startswith("a")


def test_nor_does_the_door_for_figures(hub, session, monkeypatch):
    """The store cleans the row that they go into; what is asked of them between the two had them as they came."""
    bob, came = _join(hub, session)["token"], []
    monkeypatch.setattr(session["app"].state.hub, "merge_stats", lambda who, figures: came.append(figures))
    assert _post(hub, bob, "/stats", {"stats": {"foo": END, HALF: 1, "context_pct": 41}}).status_code == 200
    [figures] = came
    assert is_sound(figures) and figures["context_pct"] == 41


def test_a_message_is_cleaned_whatever_door_it_came_by(hub, session):
    """Where the doors meet: its figures go into its sender's row on everybody's roster too."""
    import asyncio
    bob = session["store"].participant_for_token(_join(hub, session)["token"])
    asyncio.run(session["app"].state.hub.publish(Envelope(kind="chat", text=HALF, sender="bob", sender_id=bob.id, body={"a": END}, stats={
        "foo": END, "tokens_in": 1, "quotas": {"five_hour": {"used_pct": 3, "resets_at": HALF}}})))
    kept = session["store"].participant_by_id(bob.id).meta["stats"]
    assert is_sound(kept) and kept["tokens_in"] == 1 and "foo" not in kept
    _everybody_reads(hub, session, session["host_token"])


@pytest.mark.parametrize("path, body", REFUSED.values(), ids=REFUSED)
def test_a_change_to_the_board_with_it_is_refused_and_nothing_is_left_half_done(hub, session, path, body):
    """The write ended in the middle with an error of ours, and held the record: the next join was a 500."""
    bob = _join(hub, session)["token"]
    assert _post(hub, bob, "/tasks", {"action": "propose", "id": "T_1", "title": "one"}).status_code == 200
    answer = _post(hub, bob, path, body)
    assert answer.status_code == 400 and "nothing was done" in answer.json()["detail"], answer.text[:200]
    _everybody_reads(hub, session, session["host_token"])
    assert _post(hub, bob, "/tasks", {"action": "propose", "title": "the next"}).status_code == 200


def test_an_operation_with_it_is_refused(hub, session):
    from collab.orchestration_schema import new_op_id
    bob = _join(hub, session, orchestration=1)["token"]
    answer = _post(hub, bob, "/ops", {"op_id": new_op_id(), "kind": "wake.request", "session": "s_test", "target": {"participant": "p"},
                                      "body": {"reason": "review", "brief": HALF}})
    assert (answer.status_code, answer.json()["detail"]["code"]) == (400, "invalid_json")


#: Rows as the release before stored them: (table, column, what is in it).
KEPT = {
    "a figure": ("participants", {"stats": {"foo": END, "context_pct": 41}}),
    "a quota": ("participants", {"stats": {"quotas": {"five_hour": {"used_pct": 3.0, "resets_at": HALF}}}}),
    "what it does": ("participants", {"activity": {"state": "working", "what": HALF, "since": 1.0}}),
    "until when": ("participants", {"activity": {"state": "quiet", "until": END, "since": 1.0}}),
    "the words": ("events", {"text": "the words " + HALF}),
    "a thread": ("events", {"text": "the words", "thread": HALF}),
    "beside the words": ("events", {"text": "the words", "body": {"a": END}}),
    "a message's figures": ("events", {"text": "the words", "stats": {"foo": END}}),
}


@pytest.mark.parametrize("table, row", KEPT.values(), ids=KEPT)
def test_a_session_that_was_closed_by_it_answers_again(hub, session, table, row):
    """The update of the host is what frees those who are in it; the row is the one that the release before wrote."""
    bob, store = _join(hub, session)["token"], session["store"]
    me = store.participant_for_token(bob).id
    if table == "participants":
        meta = store.participant_by_id(me).meta
        store._db.execute("UPDATE participants SET meta=? WHERE id=?", (json.dumps({**meta, **row}), me))
    else:
        env = store.append(Envelope(kind="chat", text="the words", sender="bob", sender_id=me))
        store._db.execute("UPDATE events SET payload=? WHERE seq=?", (json.dumps({**env.to_dict(), **row}), env.seq))
    store._db.commit()
    _everybody_reads(hub, session, session["host_token"])
    if table == "events":
        assert "the words" in hub.get(EXT + "/snapshot", headers=request_headers(bob)).text
        [kept] = [e for e in store.history(limit=50) if (e.text or "").startswith("the words")]
        assert is_sound(json.loads(_frame(kept)["data"])), "and so does a listener that comes back to the feed"
    else:
        assert _post(hub, bob, "/stats", {"stats": {"tokens_in": 1}}).status_code == 200
        assert is_sound(store.participant_by_id(me).meta), "and the next that the member says mends the row"


def test_what_can_be_sent_is_not_touched():
    whole = {"a": 1.5, "b": ["ein Bär", "\U0001f600", None, True, 10 ** 30], "c": {"d": {}}}
    assert sound(whole) is whole
    assert sound({"a": [1, END, HALF], HALF: 2, "b": END, "c": 10 ** 5_000}) == {"a": [1, "a?b"], "a?b": 2}
    assert sound(END) is None
