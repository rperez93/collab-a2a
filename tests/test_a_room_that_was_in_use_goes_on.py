"""Up to 2.5.1 a room was there by being named: `collab task propose … --room adhoc` was «ok», and nobody had made «adhoc». None is there so any more, and a
session kept from before had its own room refused, «no room called 'adhoc'», with its tasks, its files and its words still standing in it."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from collab.compatibility import request_headers
from collab.protocol import no_such_room
from collab.server.app import create_app
from collab.server.store import Store

EXT = "/ext/collab/v1"
SRC = str(Path(__file__).resolve().parent.parent / "src")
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


# --- the host is told which ----------------------------------------------------------------------------

@pytest.fixture()
def host(tmp_path, monkeypatch):
    """Whoever hosts a session that was opened by this version for the first time, with a command that does nothing of its own."""
    from collab import cli
    from collab.config import SessionProfile
    profile = SessionProfile(session_id="s", url="http://127.0.0.1:1", name="alice", host_name="alice", token="t", home=str(tmp_path / "home"), is_host=True)
    profile.save()
    monkeypatch.setattr(SessionProfile, "current", classmethod(lambda cls, *a, **k: profile))
    monkeypatch.setattr(cli, "cmd_rooms", lambda args: 0)
    monkeypatch.delenv("COLLAB_BANNER", raising=False)
    monkeypatch.delenv("COLLAB_WORKER", raising=False)

    def says(command="rooms"):
        assert cli.main([command]) == 0
        return " ".join(capsys_of[0].readouterr().err.split())
    capsys_of = []
    return SimpleNamespace(profile=profile, says=says, capsys_of=capsys_of, path=profile.dir / "hub.db")


def test_the_host_is_told_once_which_rooms_were_made(host, capsys):
    """«plnas», typed for the private «plans», is an open room from then on, and the same slip goes to everybody again. No command takes a room away."""
    host.capsys_of.append(capsys)
    _as_a_hub_before(host.path, words=["adhoc", "general"], files=["plnas"], tasks=["Plans"])
    with contextlib.closing(sqlite3.connect(host.path)) as db:
        db.execute("DELETE FROM rooms WHERE name='general'")            # the open room is nobody's slip
        db.commit()
    Store(host.path).close()
    told = host.says()
    assert "2 names were used for a room that nobody had made: 'adhoc', 'plnas'. They are open rooms now" in told
    assert "'Plans'" not in told and "'plans'" not in told and "general" not in told, "not a private one, nor one that is only like it"
    assert "was most likely mistyped" in told
    assert "names were used" not in host.says(), "once"
    Store(host.path).close()
    assert "names were used" not in host.says(), "and not at the next opening either"


def test_the_command_that_starts_the_hub_says_it_and_not_the_one_after(host, capsys, monkeypatch):
    """`collab host --resume` starts the hub that opens the session. Looked for before the command had done anything there was nothing to tell."""
    from collab import cli
    host.capsys_of.append(capsys)
    _as_a_hub_before(host.path, words=["adhoc"])
    monkeypatch.setattr(cli, "cmd_rooms", lambda args: Store(host.path).close() or 0)
    assert "'adhoc'" in host.says()


def test_the_hub_writes_it_into_its_log(tmp_path, monkeypatch):
    """The program itself, on a session that this version opens for the first time."""
    from collab.server.session import create_session
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    monkeypatch.setenv("COLLAB_NO_TUNNEL", "1")
    cfg = create_session("alice", 0)
    with contextlib.closing(sqlite3.connect(cfg.db_path)) as db:
        db.execute("INSERT INTO files (id, name, size, sha256, sender, room, created_at, state) VALUES ('f_1','f',1,'0','alice','adhoc',1,'available')")
        db.execute("DROP TABLE rooms_in_use")
        db.commit()
    env = {**os.environ, "PYTHONPATH": SRC}
    with open(tmp_path / "said", "wb") as said:
        hub = subprocess.Popen([sys.executable, "-m", "collab.hub_main", cfg.session_id], stdout=said, stderr=said, env=env, start_new_session=True)
    try:
        until = time.monotonic() + 30
        while "a name was used for a room that nobody had made: 'adhoc'" not in (tmp_path / "said").read_text() + "".join(
                log.read_text() for log in cfg.dir.glob("*.log")):
            assert hub.poll() is None and time.monotonic() < until, (tmp_path / "said").read_text()
            time.sleep(0.1)
    finally:
        hub.terminate()
        hub.wait(20)


def test_of_two_hundred_the_first_ten_are_named(host, capsys):
    host.capsys_of.append(capsys)
    Store(_as_a_hub_before(host.path, words=[f"room-{n:03}" for n in range(200)])).close()
    told = host.says()
    assert "200 names were used" in told and "'room-009', and 190 more (`collab rooms` lists them)." in told and "room-010" not in told


def test_what_was_not_told_yet_is_told_with_what_an_older_hub_let_in_since(host, capsys):
    """The session went back to an older hub in between, which takes any name."""
    host.capsys_of.append(capsys)
    Store(_as_a_hub_before(host.path, words=["adhoc"])).close()
    store = Store(host.path)
    store._db.execute("INSERT INTO tasks (id, title, state, room, created_by, created_at, updated_at) VALUES ('T_9','t','TASK_STATE_SUBMITTED','side','alice',1,1)")
    store._db.commit()
    store.close()
    Store(host.path).close()
    assert "'adhoc', 'side'" in host.says()


@pytest.mark.parametrize("who", ["a guest", "a worker", "a status line"])
def test_nobody_else_is_told_and_it_waits_for_the_host(host, capsys, monkeypatch, who):
    host.capsys_of.append(capsys)
    Store(_as_a_hub_before(host.path, words=["adhoc"])).close()
    with monkeypatch.context() as m:
        if who == "a guest":
            m.setattr(host.profile, "is_host", False)
        else:
            m.setenv(*{"a worker": ("COLLAB_WORKER", "1"), "a status line": ("COLLAB_BANNER", "0")}[who])
        assert "adhoc" not in host.says()
    assert "a name was used for a room that nobody had made: 'adhoc'. It is an open room now" in host.says()


def test_of_two_commands_at_once_one_says_it(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from collab import rooms_in_use
    for _ in range(20):
        rooms_in_use.note(tmp_path, ["adhoc"])
        with ThreadPoolExecutor(8) as pool:
            assert sorted(pool.map(lambda _: rooms_in_use.take(tmp_path), range(8)))[-2:] == [[], ["adhoc"]]
    assert not list(tmp_path.iterdir())


def test_a_name_that_would_draw_on_the_terminal_does_not(tmp_path):
    from collab import rooms_in_use
    assert "\x1b" not in rooms_in_use.words(["a\x1b[2Jb"]) and "\n" not in rooms_in_use.words(["a\nb"])
