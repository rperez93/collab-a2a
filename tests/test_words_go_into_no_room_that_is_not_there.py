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


def test_the_rooms_that_are_there_take_words_as_before(client, session, three):
    tokens, _ = three
    session["store"].add_room("side", "ann")
    for room in (None, "general", "side"):
        assert _rest(client, tokens["bob"], room)[0], room


@pytest.mark.parametrize("say", ["our route", "A2A"])
def test_a_message_to_one_member_has_no_room_whatever_stands_beside_it(client, session, three, say):
    """bob is outside «plans». Named beside a message to cat it was a 403 to him, and «plnas» a 200: so there is a «plans». And what ann wrote to HIM
    with «plans» beside it was «sent», and he never read it."""
    tokens, ids = three

    def to_one(who, whom, room):
        if say == "our route":
            return client.post(EXT + "/messages/by-id", json={"text": WORDS, "to_id": ids[whom], "room": room}, headers=request_headers(tokens[who])).status_code
        r = client.post("/a2a", headers={**request_headers(tokens[who]), "A2A-Version": "1.0"}, json={
            "jsonrpc": "2.0", "id": "1", "method": "SendMessage", "params": {"message": {"messageId": "m1", "role": "ROLE_USER", "parts": [
                {"data": {"collab": "v1", "kind": "chat", "text": WORDS, "to": whom, "room": room}}]}}}).json()
        return 200 if "error" not in r else r["error"]["message"]
    assert [to_one("bob", "cat", room) for room in ("plans", "plnas", "general", "r" * 230)] == [200] * 4, "one answer, whatever there is"
    assert to_one("ann", "bob", "plans") == 200
    read = {who: [e for e in client.get(EXT + "/history", headers=request_headers(token)).json()["events"] if e.get("text") == WORDS]
            for who, token in tokens.items()}
    assert {who: len(found) for who, found in read.items()} == {"ann": 1, "cat": 4, "bob": 5}, "its two parties, and nobody else"
    assert not any("room" in e for found in read.values() for e in found), "nor does it look like something said in the room"


@pytest.mark.parametrize("who", ["bob", "ann"], ids=["outside it", "in it"])
@pytest.mark.parametrize("name", [" Plans", "PLANS", "plAns"])
def test_no_room_is_made_that_looks_like_a_private_one(client, session, three, who, name):
    """bob made « Plans» beside ann's private «plans»: it stood in everybody's list, and whoever took it for the other told everybody."""
    tokens, _ = three
    for private in (False, True):
        r = client.post(EXT + "/rooms", json={"name": name, "private": private}, headers=request_headers(tokens[who]))
        assert r.status_code == 409 and "only in capitals" in r.json()["detail"]
    assert not session["store"].has_room(name.strip())


def test_one_that_is_there_is_asked_for_as_before_and_open_ones_may_be_alike(client, session, three):
    tokens, _ = three
    session["store"].add_room("Plans", "alice")                       # from before
    assert [client.post(EXT + "/rooms", json={"name": name}, headers=request_headers(tokens["bob"])).status_code
            for name in ("Plans", "side", "Side")] == [200] * 3


def test_the_open_room_is_there_before_anybody_made_it(tmp_path):
    """The hub makes it as it starts. A store that it has not touched yet, or one of an earlier hub, has no row for it, and takes words for it all the same."""
    import asyncio

    from collab.protocol import KIND_CHAT, Envelope
    from collab.server.hub import Hub, RoomRefused
    from collab.server.store import Store
    store = Store(tmp_path / "hub.db")
    try:
        assert store.rooms() == [] and store.has_room("general") and not store.has_room("General")
        hub = Hub(store, session_id="s", host_name="ann")
        assert asyncio.run(hub.publish(Envelope(kind=KIND_CHAT, sender="ann", sender_id="p_ann", room="general", text=WORDS))).seq
        with pytest.raises(RoomRefused):
            asyncio.run(hub.publish(Envelope(kind=KIND_CHAT, sender="ann", sender_id="p_ann", room="side", text=WORDS)))
    finally:
        store.close()


def test_the_command_that_could_not_ask_for_the_rooms_sends_to_nobody(bob, live_server, capsys, monkeypatch):  # noqa: F811
    from collab.client.hub_client import HubClient, HubError

    def away(self):
        raise HubError("the list did not come")
    monkeypatch.setattr(HubClient, "rooms", away)
    assert cli.main(["send", WORDS, "--room", "plnas"]) == 1
    assert "no room called 'plnas' that you are in; nothing was sent" in " ".join(capsys.readouterr().err.split())
    assert not [e for e in live_server["store"].history(limit=50) if e.text == WORDS]
