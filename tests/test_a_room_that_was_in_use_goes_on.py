"""Up to 2.5.1 a room was there by being named: `collab task propose … --room adhoc` was «ok», and nobody had made «adhoc». None is there so any more, and a
session kept from before had its own room refused, «no room called 'adhoc'», with its tasks, its files and its words still standing in it."""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from collab.compatibility import request_headers
from collab.protocol import no_such_room
from collab.server.app import create_app
from collab.server.store import Store

EXT = "/ext/collab/v1"
BOB = "token-of-bob-" + "x" * 24


def _as_a_hub_before(path, *, words=(), tasks=(), files=(), to_one=()):
    """A session's file with these rooms named in it and not made, as 2.5.0 left it: without the marks, and rows as it wrote them."""
    store = Store(path)
    store.add_room("general", "alice")
    alice = store.add_participant("alice", "token-of-alice-" + "x" * 20, is_host=True).id
    store.add_participant("bob", BOB)
    store.add_room("plans", "alice", private=True, members=[alice])
    db = store._db
    for room in words:
        db.execute("INSERT INTO events (kind, room, sender, sender_id, ts, payload) VALUES ('chat',?,'alice',?,'2026-12-01T00:00:00Z',?)",
                   (room, alice, json.dumps({"kind": "chat", "from": "alice", "room": room, "text": "said there"})))
    for room in to_one:
        db.execute("INSERT INTO events (kind, room, sender, sender_id, recipient, recipient_id, ts, payload) VALUES ('chat',?,'alice',?,'bob','p_b','',?)",
                   (room, alice, json.dumps({"kind": "chat", "from": "alice", "to": "bob", "text": "to one"})))
    for n, room in enumerate(tasks):
        db.execute("INSERT INTO tasks (id, title, state, room, created_by, created_at, updated_at) VALUES (?,'a task','TASK_STATE_SUBMITTED',?,'alice',1,1)", (f"T_{n}", room))
    for n, room in enumerate(files):
        db.execute("INSERT INTO files (id, name, size, sha256, sender, room, created_at, state) VALUES (?,'f',1,'0','alice',?,1,'available')", (f"f_{n}", room))
    db.execute("DROP TABLE rooms_in_use")
    db.commit()
    store.close()
    return path


@pytest.mark.parametrize("named", ["words", "tasks", "files"])
def test_a_room_that_something_stands_in_takes_words_tasks_and_files_as_before(tmp_path, named):
    store = Store(_as_a_hub_before(tmp_path / "hub.db", **{named: ["adhoc"]}))
    headers = request_headers(BOB)
    with TestClient(create_app(store=store, session_id="s", host_name="alice", public_url="http://testserver")) as client:
        assert client.get(EXT + "/rooms", headers=headers).json()["rooms"] == ["general", "adhoc"]
        for room, status in (("adhoc", 200), ("another", 403)):
            said = [client.post(EXT + "/messages", json={"text": "hi", "room": room}, headers=headers),
                    client.post(EXT + "/tasks", json={"action": "propose", "title": "t", "room": room}, headers=headers),
                    client.post(EXT + "/files", params={"room": room}, files={"file": ("a", b"a")}, headers=headers)]
            assert [r.status_code for r in said] == [status] * 3
            if status == 403:
                assert [r.json()["detail"] for r in said] == [no_such_room(room, f"nothing was {done}") for done in ("sent", "proposed", "stored")]


def test_what_is_made_a_room_and_what_is_not(tmp_path):
    """One of another case or with a space is a room of its own, as it was – but not beside a PRIVATE one: that was its name mistyped, and in
    everybody's list it would stand there looking like it."""
    path = _as_a_hub_before(tmp_path / "hub.db", words=["adhoc", "Adhoc", "adhoc ", "Plans", " plans", "p" * 200, "l" * 201, "", None], to_one=["between us"])
    store = Store(path)
    assert set(store.rooms()) == {"general", "plans", "adhoc", "Adhoc", "adhoc ", "p" * 200}
    assert set(store.private_rooms()) == {"plans"}


def test_nothing_is_looked_at_twice_and_nothing_written_by_who_only_reads(tmp_path):
    """MEASURED with 200,000 events, 4,300 tasks of 8,000 characters and 10,000 files, 185 MiB: the first open 378 ms instead of 359, each later one 30 as
    before, and of these this look has 20 µs."""
    store = Store(_as_a_hub_before(tmp_path / "hub.db", words=["adhoc"]))
    asked = []
    store._db.set_trace_callback(asked.append)
    store._make_the_rooms_in_use()
    assert len(asked) == 4 and not any("DISTINCT" in sql or "INSERT" in sql for sql in asked), asked
    for n in range(3):
        store._db.execute("INSERT INTO events (kind, room, sender, ts, payload) VALUES ('chat','general','a','','{}')")
    store._db.commit()
    asked.clear()
    store._make_the_rooms_in_use()
    assert not any("INSERT" in sql for sql in asked), "a second process that opens it beside the hub writes nothing"


def test_a_session_that_went_back_to_an_older_hub_and_comes_again_is_looked_at_again(tmp_path):
    path = _as_a_hub_before(tmp_path / "hub.db", words=["adhoc"])
    Store(path).close()
    store = Store(path)
    store._db.execute("INSERT INTO tasks (id, title, state, room, created_by, created_at, updated_at) VALUES ('T_x','t','TASK_STATE_SUBMITTED','later','a',1,1)")
    store._db.commit()
    store.close()
    assert "later" in Store(path).rooms()


def test_a_large_session_opens_in_the_time_it_took(tmp_path):
    path = _as_a_hub_before(tmp_path / "hub.db")
    store = Store(path)
    store._db.executemany("INSERT INTO events (kind, room, sender, ts, payload) VALUES ('chat',?,'a','',?)",
                          ((f"room-{n % 20}", "x" * 500) for n in range(50_000)))
    store._db.execute("DELETE FROM rooms_in_use")
    store._db.commit()
    began = time.process_time()
    store._make_the_rooms_in_use()
    assert time.process_time() - began < 1.0 and len(store.rooms()) == 22


@pytest.mark.parametrize("room, makes", [("adhoc", "`collab rooms --create adhoc` makes one that everybody reads"),
                                         ("two words", "`collab rooms --create 'two words'` makes one"), ("r" * 65, "")])
def test_the_refusal_says_what_to_do(room, makes):
    said = no_such_room(room, "nothing was sent")
    assert said.startswith(f"no room called {room!r} that you are in; nothing was sent. `collab rooms` names them")
    assert makes in said and ("--create" in said) is bool(makes), "no command where it would make another name of it"
