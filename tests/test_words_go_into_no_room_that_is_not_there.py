"""The hub took a message for a room that nobody had made, and everybody read it. `collab send` looks for the room first – but goes on where the list of them
does not come, and any other client sends what was typed. So the hub looks, where the two doors for words meet."""

from __future__ import annotations

import pytest
from test_hub import _join
from test_what_travels_with_the_words_has_a_limit_as_they_have import bob  # noqa: F401  (fixture)

from collab import cli
from collab.compatibility import request_headers

EXT = "/ext/collab/v1"
WORDS = "for ann and cat alone"


@pytest.fixture()
def three(client, session):
    """ann and cat in the private room «plans», bob outside it."""
    store = session["store"]
    tokens = {name: _join(client, session, name=name)["token"] for name in ("ann", "cat", "bob")}
    ids = {name: store.participant_for_token(token).id for name, token in tokens.items()}
    store.add_room("plans", "ann", private=True, members=[ids["ann"], ids["cat"]])
    return tokens, ids


def _rest(client, token, room):
    r = client.post(EXT + "/messages", json={"text": WORDS, "room": room}, headers=request_headers(token))
    return r.status_code == 200, r.text


def _a2a(client, token, room):
    r = client.post("/a2a", headers={**request_headers(token), "A2A-Version": "1.0"}, json={
        "jsonrpc": "2.0", "id": "1", "method": "SendMessage", "params": {"message": {"messageId": "m1", "role": "ROLE_USER", "parts": [
            {"data": {"collab": "v1", "kind": "chat", "text": WORDS, "room": room}}]}}})
    return "error" not in r.json(), r.json().get("error", {}).get("message", "")


def _reads(client, token):
    return WORDS in client.get(EXT + "/history", headers=request_headers(token)).text


@pytest.mark.parametrize("say", [_rest, _a2a], ids=["our route", "A2A"])
def test_words_for_a_room_with_one_letter_wrong_reach_nobody(client, session, three, say):
    tokens, _ = three
    for who, room in (("ann", "plnas"), ("bob", "plans")):
        taken, why = say(client, tokens[who], room)
        assert not taken and f"no room called '{room}' that you are in; nothing was sent" in why, "one answer for both"
    assert not any(_reads(client, token) for token in tokens.values())
    assert say(client, tokens["ann"], "plans")[0] and _reads(client, tokens["cat"]) and not _reads(client, tokens["bob"])


def test_the_rooms_that_are_there_and_a_message_to_one_go_as_before(client, session, three):
    tokens, ids = three
    session["store"].add_room("side", "ann")
    for room in (None, "general", "side"):
        assert _rest(client, tokens["bob"], room)[0], room
    r = client.post(EXT + "/messages/by-id", json={"text": "hi", "to_id": ids["cat"], "room": "plnas"}, headers=request_headers(tokens["ann"]))
    assert r.status_code == 200, "to one member: a room beside it says nothing, and nobody else reads it"


def test_the_command_that_could_not_ask_for_the_rooms_sends_to_nobody(bob, live_server, capsys, monkeypatch):  # noqa: F811
    from collab.client.hub_client import HubClient, HubError

    def away(self):
        raise HubError("the list did not come")
    monkeypatch.setattr(HubClient, "rooms", away)
    assert cli.main(["send", WORDS, "--room", "plnas"]) == 1
    assert "no room called 'plnas' that you are in; nothing was sent" in " ".join(capsys.readouterr().err.split())
    assert not [e for e in live_server["store"].history(limit=50) if e.text == WORDS]
