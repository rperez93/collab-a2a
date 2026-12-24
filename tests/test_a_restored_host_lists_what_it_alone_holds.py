"""A host started from a backup that was made before a handoff answers writes as stored until it hears of its successor,
and then ends. One line in a log said that they are in its file only: whoever wrote had a «yes», and the machine's own
person was told nothing either. Now it lists them, for that person and on that machine alone, and ends whatever becomes
of the list.

Real hub processes, as in test_a_returning_host_does_not_republish.py, whose machine this is. The new host is a stand-in
that proves its term when it is told to."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from collab import succession
from collab.client import operations
from collab.compatibility import request_headers
from collab.config import SessionProfile
from collab.server import held_here, host_role
from collab.server.app import create_app
from collab.server.store import Store
from test_a_returning_host_does_not_republish import HANDED, machine  # noqa: F401 – the fixture

V1 = "/ext/collab/v1"
SKILL = "---\nname: a-skill\ndescription: d\n---\nx"
CLI = "import sys; from collab.cli import main; sys.exit(main(sys.argv[1:]))"


def member(machine, name="ann"):  # noqa: F811
    """Somebody who was in the session when the backup was made, and has met no later host."""
    store = Store(machine.cfg.db_path)
    try:
        token = f"token-of-{name}-" + "x" * 24
        person = store.add_participant(name, token, meta={"orchestration": 1})
        store.add_room("general", "alice")
        return SimpleNamespace(name=name, token=token, id=person.id)
    finally:
        store.close()


def ask(machine, who, method, path, body=None):  # noqa: F811
    return httpx.request(method, machine.now().local_url + V1 + path, json=body, timeout=10, headers=request_headers(who.token))


def listed(machine):  # noqa: F811
    path = machine.cfg.dir / held_here.FILE
    return json.loads(path.read_text()) if path.exists() else None


def silent_successor(machine):  # noqa: F811
    """The new host, there and proving nothing yet; `new.key = proves` lets it be heard."""
    new = machine.moves_to_a_new_host()
    proves, new.key = new.key, None
    return new, proves


def test_what_a_restored_host_took_is_listed_and_its_person_is_told(machine, tmp_path):  # noqa: F811
    ann, bob = member(machine), member(machine, "bob")
    new, proves = silent_successor(machine)
    p = machine.start()
    said = [ask(machine, ann, "POST", "/messages", {"text": "the words are not in the list", "room": "general"}),
            ask(machine, ann, "POST", "/messages", {"text": "nor these", "to": "bob"}),
            ask(machine, bob, "POST", "/tasks", {"action": "propose", "id": "T_bobs", "title": "a task"}),
            ask(machine, bob, "POST", "/comments", {"subject": "task", "id": "T_bobs", "text": "a comment"})]
    assert [r.status_code for r in said] == [200] * 4, [r.text for r in said]
    new.key = proves
    assert p.wait(timeout=60) == 0
    doc = listed(machine)
    assert {(w["author"], w["kind"]) for w in doc["writes"]} == {("ann", "chat"), ("bob", "task")}
    assert doc["count"] == len(doc["writes"]) == 4 and doc["authors"] == ["ann", "bob"]
    assert "T_bobs" in {w["id"] for w in doc["writes"]} and all(w["at"] and w["id"] for w in doc["writes"])
    assert doc["session_is_served_at"] == new.url and "the words are not" not in json.dumps(doc)
    path = machine.cfg.dir / held_here.FILE
    assert path.stat().st_mode & 0o077 == 0
    # WHERE ITS PERSON LOOKS NEXT.
    line = held_here.said(machine.cfg.dir)
    assert line.startswith("4 writes by ann, bob held here only") and str(path) in line
    SessionProfile.load(machine.cfg.session_id, machine.cfg.home).save()
    run = [subprocess.run([sys.executable, "-c", CLI, "status", *more], cwd=tmp_path, capture_output=True, text=True, timeout=60,
                          stdin=subprocess.DEVNULL, env={**os.environ, "NO_COLOR": "1"}).stdout for more in ([], ["--json"])]
    assert line in run[0], run[0]
    assert json.loads(run[1])["held_here"]["count"] == 4 and json.loads(run[1])["is_host"] is False
    # NOTHING WAS SENT: the new host was asked who it is, and no more.
    assert new.leaked() == [] and not any(b"POST" in r.split(b"\r\n")[0] for r in new.raw)
    assert "held-here" not in "".join(r.decode(errors="replace") for r in new.raw)


def test_it_is_said_in_needs_you_until_the_list_is_deleted(machine):  # noqa: F811
    from collab.client.panels import Context, needs_you
    line = "4 writes by ann held here only"
    ctx = Context(snapshot={}, events=[], me_id="p", me_name="alice", now=0.0, held_goals={"held_here": [line]})
    assert needs_you.items(ctx) == [line]
    held_here._write(machine.cfg.dir / held_here.FILE, {"count": 1, "authors": ["ann\x1b[2J"], "writes": []})
    assert held_here.said(machine.cfg.dir).startswith("1 write by ann") and "\x1b" not in held_here.said(machine.cfg.dir)
    (machine.cfg.dir / held_here.FILE).unlink()
    assert held_here.said(machine.cfg.dir) == ""


def test_what_it_took_in_a_run_before_is_listed_too(machine):  # noqa: F811
    """A laptop: it was closed before the new host could be heard, and opened again. That start hears at once, serves
    nobody, and had said nothing of the run before."""
    ann = member(machine)
    new, proves = silent_successor(machine)
    p = machine.start()
    assert ask(machine, ann, "POST", "/messages", {"text": "x", "room": "general"}).status_code == 200
    assert ask(machine, ann, "POST", "/rooms", {"name": "side"}).status_code == 200
    p.kill()
    p.wait(timeout=15)
    new.key = proves
    assert machine.start().wait(timeout=30) == 0
    assert [(w["author"], w["kind"]) for w in listed(machine)["writes"]] == [("ann", "chat"), ("ann", "POST rooms")]
    assert not (machine.cfg.dir / held_here.OTHER).exists()


def test_a_host_that_took_nothing_writes_no_list_and_says_nothing(machine):  # noqa: F811
    new, proves = silent_successor(machine)
    p = machine.start()
    assert p.poll() is None
    new.key = proves
    assert p.wait(timeout=60) == 0
    assert listed(machine) is None and held_here.said(machine.cfg.dir) == ""
    assert not (machine.cfg.dir / held_here.SINCE).exists()


def test_a_host_that_handed_its_session_over_itself_lists_nothing(machine):  # noqa: F811
    """The ordinary handoff: what it took before the freeze went over with the session."""
    ann = member(machine)
    p = machine.start()
    assert ask(machine, ann, "POST", "/messages", {"text": "x", "room": "general"}).status_code == 200
    p.terminate()
    p.wait(timeout=15)
    machine.moves_to_a_new_host()
    machine.store(*HANDED)
    assert machine.start().wait(timeout=30) == 0
    assert listed(machine) is None


# --- it ends, whatever the list does ----------------------------------------------------------

@pytest.fixture()
def watched(machine, monkeypatch):  # noqa: F811
    """`Watch` in this process on the machine's file, with one write taken; `go()` lets the successor be heard."""
    ann = member(machine)
    machine.had_a_standby_at("http://127.0.0.1:9")
    monkeypatch.setattr(host_role, "WATCH", 0.02)
    monkeypatch.setattr(host_role, "UNSURE", 0.02)
    heard, ended = [False], threading.Event()
    term = succession.Term(2, machine.next[1])
    monkeypatch.setattr(host_role, "successor", lambda cfg, known: ("http://new", term) if heard[0] else ("", 0))
    monkeypatch.setattr(host_role, "still_waiting", lambda cfg: False)
    store = Store(machine.cfg.db_path)
    watch = host_role.Watch(machine.cfg, store, ended.set)
    from collab.protocol import Envelope
    store.append(Envelope(kind="chat", sender="ann", sender_id=ann.id, room="general", text="x"))
    watch.start()

    def go(seconds):
        began, heard[0] = time.monotonic(), True
        assert ended.wait(seconds), "the host did not end"
        return time.monotonic() - began
    yield SimpleNamespace(go=go, store=store, machine=machine, ann=ann)
    watch.quit.set()
    watch.join(5)
    store.close()


def _refused(store):
    from collab.server import authority
    assert store.authority()["state"] == "relinquished" and not authority.writable(store)


@pytest.mark.parametrize("fault", ["it raises", "it hangs", "the disk is full for the list", "no thread is to be had"])
def test_the_host_ends_whatever_the_list_does_and_takes_nothing_meanwhile(watched, monkeypatch, fault):
    """The end is what keeps two hosts from serving one session. The list waits for nobody's leave to hang."""
    monkeypatch.setattr(held_here, "WITHIN", 1.0)
    state, hang = [], threading.Event()
    if fault == "no thread is to be had":
        monkeypatch.setattr(held_here.threading, "Thread", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("can't start new thread")))
    elif fault == "the disk is full for the list":
        monkeypatch.setattr(held_here, "_write", lambda *a: (state.append(watched.store.authority()["state"]),
                                                             (_ for _ in ()).throw(OSError(28, "No space left on device")))[1])
    else:
        def listing(*a):
            state.append(watched.store.authority()["state"])
            if fault == "it hangs":
                hang.wait(30)
            raise RuntimeError("no")
        monkeypatch.setattr(held_here, "taken", listing)
    try:
        took = watched.go(10)
    finally:
        hang.set()
    print(f"\n{fault}: ended after {took:.2f} s")
    assert took < 4
    assert state in ([], ["relinquished"]), "it still took writes while it listed"
    _refused(watched.store)
    if fault == "it raises":
        assert "could not be listed" in held_here.said(watched.machine.cfg.dir)


def test_a_host_whose_file_cannot_be_marked_ends_too(watched, monkeypatch):
    """A full disk under the session's own file. It asked again every five seconds then, for as long as the disk was full,
    and went on answering."""
    def full(*a, **k):
        raise sqlite3.OperationalError("database or disk is full")
    monkeypatch.setattr(Store, "move_authority", full)
    assert watched.go(10) < 9
    _refused(watched.store)
    assert [w["author"] for w in listed(watched.machine)["writes"]] == ["ann"]


def test_the_moment_moves_up_when_the_standby_says_that_it_waits(machine, monkeypatch):  # noqa: F811
    """Else a host whose standby was off for a week and then answered told of a week that is in the session."""
    ann = member(machine)
    machine.had_a_standby_at("http://127.0.0.1:9")
    monkeypatch.setattr(host_role, "WATCH", 0.02)
    monkeypatch.setattr(host_role, "successor", lambda cfg, known: ("", 0))
    monkeypatch.setattr(host_role, "still_waiting", lambda cfg: True)
    store = Store(machine.cfg.db_path)
    try:
        watch = host_role.Watch(machine.cfg, store, lambda: pytest.fail("ended"))
        began = held_here.since(machine.cfg.dir)["seq"]
        from collab.protocol import Envelope
        store.append(Envelope(kind="chat", sender="ann", sender_id=ann.id, room="general", text="x"))
        watch.start()
        until = time.monotonic() + 5
        while held_here.since(machine.cfg.dir)["seq"] == began and time.monotonic() < until:
            time.sleep(0.02)
        assert held_here.since(machine.cfg.dir)["seq"] == store.max_seq() > began
        watch.quit.set()
        watch.join(5)
    finally:
        store.close()


# --- the list is whole ------------------------------------------------------------------------

@pytest.fixture()
def hub(tmp_path):
    store = Store(tmp_path / "hub.db")
    host, bob = "h" * 40, "b" * 40
    store.add_participant("alice", host, is_host=True, meta={})
    store.add_participant("bob", bob, meta={"orchestration": 1, "consent": 2})
    store.add_room("general", "alice")
    store.set_policy("shared")
    app = create_app(store=store, session_id="s_x", host_name="alice", public_url="http://testserver")
    app.state.replica_enrolment.last_route = lambda: "https://standby.example"
    with TestClient(app) as client:
        yield SimpleNamespace(app=app, store=store, client=client, path=tmp_path / "hub.db", bob=request_headers(bob), host=request_headers(host))
    store.close()


def _op(kind, **more):
    return {"op_id": "op_" + os.urandom(16).hex(), "kind": kind, "session": "s_x", "v": 1, **more}


def _id(answer):
    return answer.get("id") or next(v["id"] for v in answer.values() if isinstance(v, dict) and "id" in v)


RECORDED = {
    "messages": lambda h: h.client.post(V1 + "/messages", headers=h.bob, json={"text": "x", "room": "general"}),
    "a2a": lambda h: h.client.post("/a2a", headers={**h.bob, "A2A-Version": "1.0"}, json={"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {
        "message": {"messageId": "m", "role": "ROLE_USER", "parts": [{"text": "x"}]}}}),
    "tasks": lambda h: h.client.post(V1 + "/tasks", headers=h.bob, json={"action": "propose", "id": "T_1", "title": "x"}),
    "projects": lambda h: h.client.post(V1 + "/projects", headers=h.bob, json={"action": "propose", "id": "P_1", "title": "x"}),
    "comments": lambda h: (RECORDED["tasks"](h), h.client.post(V1 + "/comments", headers=h.bob, json={"subject": "task", "id": "T_1", "text": "x"}))[1],
    "files": lambda h: h.client.post(V1 + "/files", headers=h.bob, files={"file": ("a.txt", b"x")}, data={"note": "x"}),
    "a file withdrawn": lambda h: h.client.delete(V1 + "/files/" + _id(RECORDED["files"](h).json()), headers=h.bob),
    "join": lambda h: (h.store.add_invite("inv" + "i" * 30), h.client.post(V1 + "/join", json={"protocol_major": 2, "version": "2.5.0", "invite": "inv" + "i" * 30, "name": "bobby", "hello": {}}))[1],
    "ops": lambda h: h.client.post(V1 + "/ops", headers=h.bob, json=_op("intake.create", body={"text": "x"})),
}


@pytest.mark.parametrize("what", RECORDED)
def test_each_route_that_is_left_to_the_record_is_in_it(hub, what):
    """`IN_THE_RECORD` says of these that their write is found in the file. One that is not would be missing from the list."""
    begun = {"seq": hub.store.max_seq(), "at": time.time()}
    answer = RECORDED[what](hub)
    assert answer.status_code == 200, answer.text
    rows = held_here.taken(hub.path, begun)
    assert any(r["author"] in ("bob", "bobby") for r in rows) and all(r["kind"] and r["id"] and r["at"] for r in rows), rows
    assert hub.app.state.answered.rows == [], "and it is not counted twice"


def test_every_other_route_that_writes_is_noted_as_it_is_answered(hub):
    """Read from the app, so that a route written later is in one of the three, or fails here."""
    def walk(routes, before=""):
        for r in routes:
            inner = getattr(r, "routes", None) or getattr(getattr(r, "original_router", None), "routes", None)
            path = before + (getattr(r, "path", "") or "")
            if inner:
                yield from walk(inner, path)
            else:
                yield from ((m, path) for m in getattr(r, "methods", None) or () if m in ("POST", "PUT", "PATCH", "DELETE"))
    noted = held_here.Answered(SimpleNamespace(last_route=lambda: "https://standby.example"), hub.path.parent)
    seen, left = 0, set()
    for method, path in walk(hub.app.routes):
        if not path.startswith(V1):
            continue
        noted.note({"method": method, "path": path, "user": SimpleNamespace(display_name="bob", id="p")}, 200)
        if len(noted.rows) == seen:
            left.add(path.removeprefix(V1).split("/")[1] if not path.endswith("/prepare") else "prepare")
        seen = len(noted.rows)
    assert left <= {*held_here.IN_THE_RECORD, *held_here.NOT_A_WRITE, "prepare"}, left
    assert seen > 20 and any("shared-skills" in r["kind"] for r in noted.rows)
    for refused in (400, 409, 503):
        noted.note({"method": "POST", "path": V1 + "/shared-skills", "user": None}, refused)
    assert len(noted.rows) == seen, "what was refused was not taken"


OTHERS = {
    "POST shared-skills": {"name": "a-skill", "description": "d", "content": SKILL, "sha256": hashlib.sha256(SKILL.encode()).hexdigest()},
    "POST rooms": {"name": "side"},
    "POST rename": {"name": "robert"},
}


@pytest.mark.parametrize("what", OTHERS)
def test_what_leaves_no_event_with_an_author_is_noted_with_its_author(hub, what):
    """A room and a new name are told by the hub, in its own name: read from the events alone, nobody had made them."""
    answer = hub.client.post(f"{V1}/{what.split()[1]}", headers=hub.bob, json=OTHERS[what])
    assert answer.status_code == 200, answer.text
    [row] = hub.app.state.answered.rows
    assert (row["author"], row["kind"]) == ("bob", what)
    # AND OUTLIVES THE PROCESS: a host that is killed before it hears has only its files.
    [kept] = held_here._others(hub.path.parent, None)
    assert kept == row and held_here._others(hub.path.parent, hub.app.state.answered) == [row], "once"
    hub.app.state.answered.before(time.time())
    assert hub.app.state.answered.rows == [] == held_here._others(hub.path.parent, None), "the session has it after all"


def test_a_host_that_never_had_a_standby_notes_nothing(hub):
    hub.app.state.replica_enrolment.last_route = lambda: ""
    assert hub.client.post(V1 + "/rooms", headers=hub.bob, json={"name": "side"}).status_code == 200
    assert hub.app.state.answered.rows == []


# --- the limit that remains ----------------------------------------------------------------------

def test_the_limit_that_remains_the_member_is_told_nothing_and_its_outbox_says_recorded(machine, tmp_path):  # noqa: F811
    """NOT MENDED, and held here so that nobody takes it for mended: the list is for this machine's person alone. The
    member's operation was answered, so its outbox counts it as done, never sends it again and says nothing."""
    ann = member(machine)
    new, proves = silent_successor(machine)
    p = machine.start()
    theirs = SessionProfile(session_id=machine.cfg.session_id, url=machine.now().local_url, name="ann", host_name="alice",
                            token=ann.token, participant_id=ann.id, home=str(tmp_path / "ann"))
    theirs.dir.mkdir(parents=True)
    op = {**_op("intake.create", body={"text": "please"}), "session": machine.cfg.session_id}
    outcome = operations.submit(theirs, op)
    assert outcome["state"] == "recorded", outcome
    new.key = proves
    assert p.wait(timeout=60) == 0
    assert op["op_id"] in {w["id"] for w in listed(machine)["writes"]}
    box = operations.Outbox(theirs.dir)
    assert box.get(op["op_id"])["state"] == "recorded" and box.untold() == [] and box.due() == []
