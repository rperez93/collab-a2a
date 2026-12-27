"""Whom a private message is for is looked up in the hub's list of who is here, and all open tasks and all projects come with that list. It was
read to 512 KiB and had their descriptions in it, so in a session with some 530 ordinary open tasks nobody could write to one member any more
through the conversation worker, and what was said of it was «recipient lookup page exceeded the 512 KiB response limit». Without the
descriptions the edge is at the titles alone, and it is still there."""

from __future__ import annotations

import pytest

from collab import cli, worker
from collab.client import onboard
from collab.client import hub_client
from collab.client.hub_client import ROSTER_MOST, HubClient, TooLarge
from collab.config import SessionProfile

pytestmark = pytest.mark.usefixtures("claude_code_participant")


@pytest.fixture()
def ann(live_server, tmp_path, monkeypatch):
    """Ann, whose worker speaks for her, and bob, at a real hub. `board(n, words)`: so many open tasks, each with so long a description."""
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("COLLAB_NO_WORKER", raising=False)              # nothing starts one here: `ensure_daemon` is a stand-in
    store, token = live_server["store"], "token-of-ann-" + "x" * 24
    me, store.bob = store.add_participant("ann", token).id, store.add_participant("bob", "token-of-bob-" + "x" * 24).id
    profile = SessionProfile(session_id="s_test", url=live_server["base"], name="ann", host_name="alice", token=token, participant_id=me,
                             is_host=False, home=str(tmp_path / "home"))
    profile.save()
    box = worker.Store(profile.dir)
    box.configure({"agent": "claude", "scope": "Coordinate"})           # never started here
    monkeypatch.setattr(onboard, "ensure_daemon", lambda *a, **kw: None)

    def board(tasks, words):
        for n in range(tasks):
            store.upsert_task(f"T_{n}", title="a title of a task", state="TASK_STATE_SUBMITTED", owner=None, room="general", created_by="ann", detail="d" * words)
    profile.board, profile.box, profile.bob = board, box, store.bob
    return profile


def test_with_a_thousand_open_tasks_one_can_still_write_to_somebody(ann, capsys):
    ann.board(1_000, 8_000)
    with HubClient(ann.url, ann.token, session="s_test", state_dir=ann.dir) as hub:
        size = len(hub._client.get(f"{ann.url}/ext/collab/v1/participants", headers=hub._headers({"Accept-Encoding": "identity"})).content)
        assert size < ROSTER_MOST / 4, "and with 1,000 descriptions of 8,000 characters it was 8.7 MB"
        assert hub.resolve_recipient("bob") == ann.bob
    assert cli.main(["send", "--to", "bob", "for you alone"]) == 0, capsys.readouterr()
    [kept] = ann.box.outbox()
    assert (kept["text"], kept["to_id"]) == ("for you alone", ann.bob)


def test_past_the_edge_it_says_why_and_what_to_do_and_the_room_can_be_written_to(ann, capsys, monkeypatch):
    """The edge is further away, and still there."""
    ann.board(50, 8_000)
    monkeypatch.setattr(hub_client, "ROSTER_MOST", 16 * 1024)
    assert cli.main(["send", "--to", "bob", "for you alone"]) == 1
    said = " ".join(capsys.readouterr().err.split())
    assert "nothing was sent" in said and "was not read" in said and "`collab task list --open`" in said and "response limit" not in said
    assert ann.box.outbox() == []
    assert cli.main(["task", "list", "--open"]) == 0, "what it names has to work there"
    assert cli.main(["send", "for all"]) == 0 and [kept["text"] for kept in ann.box.outbox()] == ["for all"]
    with HubClient(ann.url, ann.token, session="s_test", state_dir=ann.dir) as hub, pytest.raises(TooLarge):
        hub.resolve_recipient("bob")
