"""The hub takes tasks and comments without a limit in number, and a client reads an answer to 32 MiB. With 4,300 finished tasks of 8,000 characters
`collab task show` of ONE of them was refused, since it read them all; and `collab task list --open`, which every other refusal names as the way on,
was refused at 4,300 open ones, with nothing to do next."""

from __future__ import annotations

import json

import pytest

from collab import cli
from collab.client import hub_client
from collab.client.hub_client import HubClient, TooLarge
from collab.compatibility import request_headers
from collab.config import SessionProfile

V1 = "/ext/collab/v1"


@pytest.fixture()
def hub(live_server):
    store, me = live_server["store"], live_server["store"].participants()[0]
    for n in range(25):
        store.upsert_task(f"T_{n}", title=f"task {n}", state="TASK_STATE_SUBMITTED" if n % 5 else "TASK_STATE_COMPLETED", owner=None, room="general",
                          created_by="alice", detail=f"long words of {n}\nand its last line")
    for n in range(12):
        store.add_comment(f"C_{n}", subject="task", subject_id="T_7", author="alice", text=f"comment {n}")
    with HubClient(live_server["base"], live_server["host_token"]) as client:
        client.me, client.store = me, store
        yield client


@pytest.fixture()
def at_home(live_server, tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    host = live_server["store"].participants()[0]
    SessionProfile(session_id="s_test", url=live_server["base"], name=host.name, host_name=host.name, token=live_server["host_token"],
                   home=str(tmp_path / "home"), participant_id=host.id, is_host=True).save()


def test_one_task_is_read_by_itself(hub):
    assert hub.task("T_5")["detail"].startswith("long words of 5") and hub.task("T_5")["state"].endswith("COMPLETED")
    assert hub.task("T_none") is None and hub.task("") is None


def test_a_task_of_a_room_that_one_is_not_in_is_not_there(hub, live_server):
    hub.store.add_room("side", "alice", private=True, members=[hub.me.id])
    hub.store.upsert_task("T_side", title="private", state="TASK_STATE_SUBMITTED", owner=None, room="side", created_by="alice")
    hub.store.add_participant("bob", "token-of-bob-" + "x" * 24)
    with HubClient(hub.base_url, "token-of-bob-" + "x" * 24) as bob:
        assert bob.task("T_side") is None and hub.task("T_side")["id"] == "T_side"
        assert "T_side" not in [t["id"] for t in bob.task_page(limit=500)["tasks"]]


def test_the_pages_are_the_whole_list_once_and_in_order(hub, monkeypatch):
    monkeypatch.setattr(hub_client, "PAGE", 4)
    assert [t["id"] for t in hub.tasks()] == [f"T_{n}" for n in range(25)]
    assert [t["id"] for t in hub.tasks(open_only=True)] == [f"T_{n}" for n in range(25) if n % 5]
    assert [c["text"] for c in hub.comments("task", "T_7")] == [f"comment {n}" for n in range(12)]
    page = hub.task_page(limit=3, after="T_3")
    assert [t["id"] for t in page["tasks"]] == ["T_4", "T_5", "T_6"] and page["next"] == "T_6"
    assert "next" not in hub.task_page(limit=3, after="T_21"), "the last page says that it is"
    brief = hub.tasks(brief=True)[3]
    assert "detail" not in brief and brief["last_line"] == "and its last line"


def test_a_page_behind_something_that_is_gone_is_refused_and_no_beginning(hub):
    """From the start again, whoever goes from page to page would go round for ever."""
    with pytest.raises(hub_client.HubError, match="404.*to go on from"):
        hub.task_page(limit=3, after="T_none")


def test_a_host_that_always_has_another_page_is_left(hub, monkeypatch):
    monkeypatch.setattr(hub_client, "WHOLE_MOST", 50_000)
    asked = []
    monkeypatch.setattr(hub, "task_page", lambda *a, **k: asked.append(1) or {"tasks": [{"id": "T", "title": "x" * 9_000}], "next": "T"})
    with pytest.raises(TooLarge, match="too many to read at once.*collab task list --json --limit 200.*--after ID"):
        hub.tasks()
    assert len(asked) == 6


def test_the_commands_go_from_part_to_part(hub, at_home, capsys):
    assert cli.main(["task", "list", "--open", "--limit", "3", "--after", "T_6"]) == 0
    said = capsys.readouterr().out
    assert "T_7" in said and "T_9" in said and "T_11" not in said and "`collab task list --open --limit 3 --after T_9`" in said
    assert cli.main(["task", "list", "--json", "--limit", "2"]) == 0
    out = capsys.readouterr()
    assert [t["detail"][:15] for t in json.loads(out.out)] == ["long words of 0", "long words of 1"] and "`collab task list --json --limit 2 --after T_1`" in out.err
    assert cli.main(["task", "list"]) == 0
    assert "there is more" not in capsys.readouterr().out


def test_a_task_is_shown_with_the_last_that_was_said_of_it(hub, at_home, capsys, monkeypatch):
    monkeypatch.setattr(cli, "COMMENTS_SHOWN", 5)
    assert cli.main(["task", "show", "--id", "T_7"]) == 0
    said = capsys.readouterr().out
    assert "comment 11" in said and "comment 6" not in said and "7 before them: `collab task show --id T_7 --limit 5`" in said
    assert cli.main(["task", "show", "--id", "T_7", "--limit", "5"]) == 0
    said = capsys.readouterr().out
    assert "comment 0" in said and "comment 5" not in said and "`collab task show --id T_7 --limit 5 --after C_4`" in said
    assert cli.main(["task", "show", "--id", "T_7", "--json"]) == 0
    whole = json.loads(capsys.readouterr().out)
    assert len(whole["comments"]) == 5 and whole["comments_earlier"] == 7
    assert cli.main(["task", "show", "--id", "T_none"]) == 1


def test_one_of_four_thousand_long_tasks_is_shown(hub, at_home, capsys, monkeypatch):
    """MEASURED: 4,300 with 8,000 characters are 36 MB, more than anybody reads; `task show` and `task list` are answered."""
    with hub.store._lock:
        hub.store._db.executemany("INSERT INTO tasks (id, title, state, room, created_by, created_at, updated_at, detail) VALUES (?,?,?,?,?,?,?,?)",
                                  [(f"T_long_{n}", "t", "TASK_STATE_COMPLETED", "general", "alice", 1e9 + n, 1e9 + n, "d" * 8_000) for n in range(4_300)])
        hub.store._db.commit()
        hub.store._task_rev += 1
    assert cli.main(["task", "show", "--id", "T_long_4000"]) == 0
    assert "d" * 8_000 in capsys.readouterr().out
    monkeypatch.setattr(hub_client, "WHOLE_MOST", 8 * 1024 * 1024)
    assert cli.main(["task", "list"]) == 0, "which prints no description, and asks for none"
    assert capsys.readouterr().out.count("T_long_") == 4_300
    assert cli.main(["task", "list", "--json"]) == 1
    assert "collab task list --json --limit 200" in " ".join(capsys.readouterr().err.split())


def test_a_reader_without_pages_has_the_whole_list_as_before(hub):
    import httpx
    said = httpx.get(f"{hub.base_url}{V1}/tasks", headers=request_headers(hub.token)).json()
    assert len(said["tasks"]) == 25 and set(said) == {"tasks"}
