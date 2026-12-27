"""A room that nobody had made was taken for an open one: `collab file send plan.md --room secert`, one letter wrong, gave the file to everybody in the
session. `collab send` had looked for the room all along. And the name could be of any length, in everybody's list of files."""

from __future__ import annotations

import pytest
from test_hub import _join
from test_what_travels_with_the_words_has_a_limit_as_they_have import bob  # noqa: F401  (fixture)

from collab import cli, worker
from collab.compatibility import request_headers

EXT = "/ext/collab/v1"
LONG = "r" * 230
SAYS = "the name of the room is 230 characters and the limit is 200"


def _upload(client, token, **params):
    return client.post(EXT + "/files", params=params, files={"file": ("plan.md", b"the plan")}, headers=request_headers(token))


@pytest.mark.parametrize("room, status, says", [
    (LONG, 413, SAYS + "; nothing was stored"), ("secert", 403, "no room called 'secert' that you are in; nothing was stored"),
    ("secret", 403, "no room called 'secret' that you are in; nothing was stored")], ids=["too long", "not there", "not theirs"])
def test_the_hub_takes_none_and_stores_nothing(client, session, tmp_path, room, status, says):
    store = session["store"]
    store.add_room("secret", "alice", private=True, members=[store.participants()[0].id])
    bob = _join(client, session)["token"]
    answer = _upload(client, bob, room=room)
    assert (answer.status_code, answer.json()["detail"]) == (status, says)
    assert store.files(include_gone=True) == [] and not list(tmp_path.rglob("*.part"))
    assert _upload(client, session["host_token"], room="secret").status_code == 200, "a member of it may"
    assert _upload(client, bob, room="general").status_code == 200 and _upload(client, bob).json()["room"] == "general"
    store.add_room("side", "alice")
    assert _upload(client, bob, room="side").status_code == 200, "and an open one is everybody's"


def test_one_file_more_of_a_delivery_that_arrived_is_no_refusal(client, session):
    """The room is looked at for a new file. A retry of one that is stored is told so, whoever has left the room meanwhile."""
    store = session["store"]
    bob = _join(client, session)["token"]
    me = store.participant_for_token(bob).id
    store.add_room("secret", "alice", private=True, members=[store.participants()[0].id, me])
    first = _upload(client, bob, room="secret", delivery="o_1").json()
    with store._lock:
        store._db.execute("DELETE FROM room_members WHERE participant_id=?", (me,))
        store._db.commit()
        store._rooms_rev += 1
    again = _upload(client, bob, room="secret", delivery="o_1")
    assert again.status_code == 200 and again.json()["duplicate"] is True and again.json()["id"] == first["id"]


@pytest.mark.parametrize("room, says", [(LONG, SAYS + "; nothing was sent"), ("secert", "no room called 'secert' that you are in; nothing was sent")])
@pytest.mark.parametrize("working", [False, True], ids=["by itself", "through the worker"])
def test_the_command_refuses_it_before_anything_leaves(bob, live_server, tmp_path, capsys, monkeypatch, room, says, working):  # noqa: F811
    profile, posted = bob
    (tmp_path / "plan.md").write_text("the plan")
    if working:
        monkeypatch.setattr(worker.Store, "enabled", lambda self: True)
    assert cli.main(["file", "send", str(tmp_path / "plan.md"), "--room", room]) == 1
    assert says in " ".join(capsys.readouterr().err.split())
    assert posted == [] and live_server["store"].files(include_gone=True) == [] and worker.Store(profile.dir).outbox() == []


def test_neither_way_a_client_sends_a_file_by_takes_a_long_name(bob, tmp_path):  # noqa: F811
    from collab.client.hub_client import HubClient, HubError
    profile, posted = bob
    (tmp_path / "plan.md").write_text("the plan")
    with HubClient(profile.url, profile.token) as hub, pytest.raises(HubError, match=SAYS):
        hub.upload_file(tmp_path / "plan.md", room=LONG)
    with pytest.raises(ValueError, match=SAYS):
        worker.Store(profile.dir).queue_file(tmp_path / "plan.md", room=LONG)
    assert posted == [] and not list(profile.dir.rglob("outbox-files/*"))


def test_one_that_an_earlier_hub_stored_is_listed_with_its_room_cut(client, session):
    bob = _join(client, session)["token"]
    kept = _upload(client, bob).json()["id"]
    session["store"]._db.execute("UPDATE files SET room=?", ("r" * 60_000,))
    session["store"]._db.commit()
    answer = client.get(EXT + "/files", headers=request_headers(session["host_token"]))
    [row] = answer.json()["files"]
    assert row["id"] == kept and row["room"] == "r" * 200 and len(answer.content) < 2_000
    assert client.get(f"{EXT}/files/{kept}/content", headers=request_headers(session["host_token"])).content == b"the plan"
