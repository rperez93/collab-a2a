"""A map where a text belongs was a 500 with a traceback in `hub.log`: a fault of ours in the record, and no word for whoever wrote the client."""

from __future__ import annotations

import pytest
from test_hub import _join

from collab.compatibility import request_headers

EXT = "/ext/collab/v1"
PR = {"action": "add", "id": "T_1", "url": "https://github.com/a/b/pull/7"}


@pytest.mark.parametrize("path, body, says", [
    ("/messages", {"text": "hi", "body": "a text"}, "«body» is a map"),
    ("/messages", {"text": "hi", "stats": ["a", "list"]}, "«stats» is a map"),
    ("/messages", {"text": "hi", "to": {"a": 1}}, "«to» is a text"),
    ("/messages", {"text": "hi", "room": {"a": 1}}, "«room» is a text"),
    ("/messages", {"text": "hi", "thread": 7}, "«thread» is a text"),
    ("/stats", {"stats": "a text"}, "«stats» is a map"),
    ("/rooms", {"name": "side", "private": True, "members": 7}, "«members» is a list of names"),
    ("/task-prs", {**PR, "number": 10 ** 40}, "«number» is a pull request's number"),
    ("/task-prs", {**PR, "number": -1}, "«number» is a pull request's number"),
    ("/tasks", ["no", "object"], "the request is a JSON object"),
    ("/activity", "a text", "the request is a JSON object"),
])
def test_it_is_a_400_with_the_field_in_it(session, path, body, says):
    from fastapi.testclient import TestClient
    with TestClient(session["app"], raise_server_exceptions=False) as client:
        bob = request_headers(_join(client, session)["token"])
        client.post(EXT + "/tasks", json={"action": "propose", "id": "T_1", "title": "one"}, headers=bob)
        answer = client.post(EXT + path, json=body, headers=bob)
        assert answer.status_code == 400 and says in answer.json()["detail"], f"{answer.status_code}: {answer.text[:200]}"
        assert client.post(EXT + path, content=b"{no json", headers=bob).status_code == 400
        assert client.post(EXT + "/messages", json={"text": "and on it goes", "body": None, "to": None}, headers=bob).status_code == 200
        assert client.post(EXT + "/task-prs", json=PR, headers=bob).json()["pr"]["number"] == 7
