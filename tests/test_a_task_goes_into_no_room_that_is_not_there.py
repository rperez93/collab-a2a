"""`collab task propose "…" --room plnas`, one letter of a private room's name wrong, put the task on everybody's board and told everybody of it: a room
that nobody had made was taken for an open one. `collab send` had looked for the room all along."""

from __future__ import annotations

import pytest
from test_hub import _join

from collab.compatibility import request_headers
from collab.protocol import no_such_room

EXT = "/ext/collab/v1"


def _propose(client, token, **more):
    return client.post(EXT + "/tasks", json={"action": "propose", "title": "sell the house", **more}, headers=request_headers(token))


def _board(client, token):
    return [t["title"] for t in client.get(EXT + "/tasks", headers=request_headers(token)).json()["tasks"]]


@pytest.mark.parametrize("room, who", [("plnas", "ann"), ("plans", "bob")], ids=["not there", "not theirs"])
def test_it_is_refused_in_the_same_words_and_nobody_is_told(client, session, room, who):
    tokens = {name: _join(client, session, name=name)["token"] for name in ("ann", "cat", "bob")}
    inside = [session["store"].participant_for_token(tokens[name]).id for name in ("ann", "cat")]
    session["store"].add_room("plans", "ann", private=True, members=inside)
    answer = _propose(client, tokens[who], room=room)
    assert (answer.status_code, answer.json()["detail"]) == (403, no_such_room(room, "nothing was proposed"))
    assert _board(client, tokens["bob"]) == _board(client, tokens["ann"]) == []
    assert not [e for e in session["store"].history(limit=50) if "sell the house" in (e.text or "")]
    assert _propose(client, tokens["ann"], room="plans").status_code == 200
    assert _board(client, tokens["bob"]) == [] and _board(client, tokens["cat"]) == ["sell the house"]


def test_the_rooms_that_are_there_take_one_as_before(client, session):
    bob = _join(client, session)["token"]
    session["store"].add_room("side", "alice")
    for room in ({}, {"room": None}, {"room": "general"}, {"room": "side"}):
        assert _propose(client, bob, **room).status_code == 200, room
