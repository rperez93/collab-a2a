"""H6.1: a hub whose file does not hold the session's authority adds no row to it.

Host transfer needs one thing before anything else can be built on it: a file
that was the session – frozen for a handoff, relinquished to a successor – must
be unable to take a write, from any of the forty-odd places the hub writes
from, the ones written later included. `benchmarks/recovery_model.py` shows the
price of one unfenced writer (two histories; acknowledged rows lost). The rule
is held by the database itself (`server/authority.py`), with the routes stopped
earlier by a gate; these cases hold both, and the promise that a session which
never hands over behaves exactly as it did.
"""
from __future__ import annotations

import hashlib
import re
import json
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from collab.protocol import EXT_PREFIX, Envelope
from collab.server import authority
from collab.server.app import create_app
from collab.server.store import Store

HEADERS = {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0"}
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}


def _contents(store: Store) -> str:
    """A digest of every row of every table but the authority row itself."""
    digest = hashlib.sha256()
    for table in authority.tables(store._db):
        # Sorted here and not by rowid: some of these tables have none.
        for row in sorted(repr(tuple(row)) for row in store._db.execute(f'SELECT * FROM "{table}"')):
            digest.update(f"{table}{row}".encode())
    return digest.hexdigest()


def _seed(session, client) -> dict[str, str]:
    """Rows in the tables the cases below write to, so a trigger has something
    to refuse: a row-level trigger on an empty table is never asked."""
    host = {**HEADERS, "Authorization": f"Bearer {session['host_token']}"}
    assert client.post(f"{EXT_PREFIX}/messages", headers=host,
                       json={"text": "before the freeze"}).status_code == 200
    made = client.post(f"{EXT_PREFIX}/projects", headers=host,
                       json={"action": "propose", "id": "P1", "title": "a project"})
    assert made.status_code == 200, made.text
    noted = client.post(f"{EXT_PREFIX}/comments", headers=host,
                        json={"subject": "project", "id": "P1", "text": "a note", "key": "k1"})
    assert noted.status_code == 200, noted.text
    return host


def test_every_table_of_a_served_hub_is_fenced_and_a_new_one_is_found(session, client):
    """The tables are listed FROM THE FILE. A list kept in the code would be
    right until somebody added a table – the approval stores create seven
    after the store is opened, and were the first to show it."""
    db = session["store"]._db
    assert authority.unfenced(db) == []
    names = authority.tables(db)
    assert {"events", "participants", "operations", "approval_requests", "goals"} <= set(names)
    assert len(names) >= 46, names
    db.execute("CREATE TABLE added_later (x)")
    assert authority.unfenced(db) == ["added_later"]
    # …and it is fenced before the state can leave `active`, in that same step.
    session["store"].move_authority("freeze", "test")
    assert authority.unfenced(db) == []
    with pytest.raises(sqlite3.IntegrityError, match="not_authority"):
        db.execute("INSERT INTO added_later VALUES (1)")


def test_a_frozen_host_refuses_every_mutating_route_and_changes_nothing(session, client):
    """Every POST, PUT, PATCH and DELETE the app serves, found from the app's
    own route table, answered 503 `not_authority` with a Retry-After – and the
    file byte-for-byte what it was. A 4xx would settle a queued operation as
    refused; a 5xx keeps it queued for whoever holds the session next."""
    host = _seed(session, client)
    store = session["store"]
    store.move_authority("freeze", "handoff to machine-b")
    before = _contents(store)
    asked = 0
    for route in session["app"].routes:
        methods = (getattr(route, "methods", None) or set()) & MUTATING
        path = re.sub(r"\{[^}]+\}", "x", getattr(route, "path", ""))
        for method in sorted(methods):
            answer = client.request(method, path, headers=host, json={})
            assert answer.status_code == 503, (method, path, answer.status_code, answer.text[:200])
            body = answer.json()
            assert body["error"] == "not_authority" and body["authority"] == "frozen"
            assert body["term"] == 1 and answer.headers["Retry-After"] == "5"
            asked += 1
    assert asked >= 25, f"only {asked} mutating routes were found: the sweep tests nothing"
    # Unauthenticated too, and before a token is read: nothing is learned
    # about a token from a host that will take no write.
    assert client.post(f"{EXT_PREFIX}/join", headers=HEADERS,
                       json={"name": "mallory", "invite": session["invite"]}).status_code == 503
    assert _contents(store) == before


def test_a_frozen_host_can_still_be_read(session, client):
    """Every authenticated read updates `last_seen`. Fenced like any write,
    that made a frozen hub answer 500 to every GET: a session being handed
    over could not be watched. A read is served; the presence it would have
    recorded belongs to the host that can write."""
    host = _seed(session, client)
    paths = sorted({route.path for route in session["app"].routes
                    if "GET" in (getattr(route, "methods", None) or set())
                    and "{" not in route.path and route.path.startswith(EXT_PREFIX)
                    and not route.path.endswith(("/events", "/events/stream", "/stream"))})
    assert len(paths) >= 15, paths

    def statuses() -> dict[str, int]:
        return {path: client.get(path, headers=host).status_code for path in paths}

    active = statuses()
    session["store"].move_authority("freeze", "handoff")
    frozen = statuses()
    assert frozen == active
    assert 500 not in frozen.values()
    assert client.get(f"{EXT_PREFIX}/identity").json() == {"session_id": "s_test", "term": 1}


def test_the_fence_holds_below_the_routes_and_for_a_stranger_to_this_code(session, client, tmp_path):
    """What the gate never sees: the store's own methods (a background job
    calls them), and a connection that imports nothing of ours – an older
    build, a script. INSERT OR IGNORE and INSERT OR REPLACE are refused like
    any other: RAISE(ABORT) is not subject to the statement's conflict clause."""
    host = _seed(session, client)
    store = session["store"]
    store.move_authority("freeze", "handoff")
    before = _contents(store)
    with pytest.raises(sqlite3.IntegrityError, match="not_authority"):
        store.append(Envelope(kind="chat", text="late", sender="alice"))
    store.forget_refused_write()
    with pytest.raises(sqlite3.IntegrityError, match="not_authority"):
        store.add_room("late-room", "alice")
    store.forget_refused_write()
    store.touch(store.participant_for_token(session["host_token"]).id)   # no error, no row moved

    raw = sqlite3.connect(tmp_path / "hub.db", timeout=5)
    try:
        for statement in ("INSERT INTO events (kind, sender, ts, payload) VALUES ('chat', 'a', '', '{}')",
                          "INSERT OR IGNORE INTO rooms (name, created_by, created_at) VALUES ('general', 'a', 0)",
                          "INSERT OR REPLACE INTO rooms (name, created_by, created_at) VALUES ('general', 'a', 0)",
                          "UPDATE participants SET name = 'renamed'",
                          "DELETE FROM events"):
            with pytest.raises(sqlite3.IntegrityError, match="not_authority"):
                raw.execute(statement)
            raw.rollback()
    finally:
        raw.close()
    assert _contents(store) == before


def test_a_write_already_running_when_the_file_froze_is_not_called_a_duplicate(
        session, client, monkeypatch):
    """Seven handlers read IntegrityError as «that row is already there». The
    fence raises the same class, so a comment sent as the host froze was
    answered `duplicate: true` – a write reported as made that was refused.
    Here the gate is held open for one request, as if it had passed a moment
    before the freeze; the route's own write then meets the trigger."""
    host = _seed(session, client)
    store = session["store"]
    store.move_authority("freeze", "handoff")
    real, calls = store.authority, []

    def once_active():
        calls.append(1)
        return {**real(), "state": "active"} if len(calls) == 1 else real()

    monkeypatch.setattr(store, "authority", once_active)
    answer = client.post(f"{EXT_PREFIX}/comments", headers=host,
                         json={"subject": "project", "id": "P1", "text": "as it froze", "key": "k2"})
    assert answer.status_code == 503, answer.text
    assert answer.json()["error"] == "not_authority"
    # …and the connection was left clean: a later read is not inside a
    # transaction the refused write opened.
    assert not store._db.in_transaction


def test_every_duplicate_key_handler_lets_the_fence_through():
    """The guard for the eighth handler: any `except sqlite3.IntegrityError`
    in the hub must either name the exception and ask `refused(...)`, or
    begin with `refusal_passes()`."""
    missing = []
    for path in sorted(Path(authority.__file__).parent.glob("*.py")):
        lines = path.read_text().splitlines()
        for number, line in enumerate(lines, 1):
            if re.match(r"\s*except sqlite3\.IntegrityError\b", line):
                following = " ".join(lines[number:number + 12])
                if "refusal_passes()" not in following and "refused(" not in following:
                    missing.append(f"{path.name}:{number}")
    assert missing == []


def test_a_relinquished_file_stays_relinquished_and_guards_its_own_row(session, tmp_path):
    """The grant and `relinquished` are ONE write, there is no way back on
    this file, and a restart finds the same grant (plan 4.11: «lost
    acknowledgements must not reactivate the old host»). The row is guarded
    by triggers of its own, so no later code – ours or a migration's – can
    lower a term or revive the file."""
    store = session["store"]
    with pytest.raises(authority.WrongState):
        store.move_authority("relinquish", "machine-b")      # not frozen first
    store.move_authority("freeze", "handoff")
    assert store.move_authority("freeze", "again")["reason"] == "handoff"   # a retried first step
    held = store.move_authority("relinquish", "machine-b")
    assert held["grant"] == ""
    assert (held["state"], held["term"], held["grant_term"], held["grant_target"]) == \
        ("relinquished", 1, 2, "machine-b")
    for step, args in (("thaw", ()), ("freeze", ("x",)), ("relinquish", ("machine-c",)), ("adopt", (9,))):
        with pytest.raises(authority.WrongState):
            store.move_authority(step, *args)
    for statement, why in (("UPDATE authority SET state='active'", "relinquished_is_final"),
                           ("DELETE FROM authority", "never_deleted")):
        with pytest.raises(sqlite3.IntegrityError, match=why):
            store._db.execute(statement)
        store._db.rollback()
    store.close()

    again = Store(tmp_path / "hub.db")                 # the restart
    assert again.authority() == held
    app = create_app(store=again, session_id="s_test", host_name="alice",
                     public_url="http://testserver")
    with TestClient(app) as client:
        answer = client.post(f"{EXT_PREFIX}/messages", json={"text": "x"},
                             headers={**HEADERS, "Authorization": f"Bearer {session['host_token']}"})
        assert answer.status_code == 503 and "Retry-After" not in answer.headers
        assert answer.json()["authority"] == "relinquished" and answer.json()["grant_term"] == 2
        assert client.get(f"{EXT_PREFIX}/identity").json()["term"] == 1


def test_the_whole_grant_is_kept_in_the_same_write_and_its_length_is_bounded(session, tmp_path):
    """Signed again after a crash it would be a second grant; kept apart from the
    state, one could exist without the other."""
    store = session["store"]
    store.move_authority("freeze", "handoff")
    with pytest.raises(authority.WrongState):
        store.move_authority("relinquish", "key", None, "x" * (authority.MAX_GRANT + 1))
    assert store.authority()["state"] == "frozen" and store.authority()["grant"] == ""
    grant = json.dumps({"grant": {"term": 2}, "signature": "s"})
    held = store.move_authority("relinquish", "key", None, grant)
    assert (held["state"], held["grant"]) == ("relinquished", grant)
    store.close()
    again = Store(tmp_path / "hub.db")
    assert again.authority() == held
    again.close()


def test_a_file_from_before_grants_were_kept_opens_and_can_be_handed_over(tmp_path):
    path = tmp_path / "older.db"
    Store(path).close()
    db = sqlite3.connect(path)
    for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='authority'").fetchall():
        db.execute(f'DROP TRIGGER "{name}"')
    db.execute("ALTER TABLE authority DROP COLUMN grant_json")
    db.execute("DROP TABLE succession")
    db.commit()
    assert authority.read(db)["state"] == "active", "read by something that must not change it"
    db.close()
    store = Store(path)
    assert authority.unfenced(store._db) == []
    store.move_authority("freeze", "handoff")
    assert store.move_authority("relinquish", "key", None, "{}")["grant"] == "{}"
    store.close()


def test_what_is_voided_and_the_freeze_are_one_transaction(tmp_path):
    store = Store(tmp_path / "void.db")
    store.add_participant("alice", "tok", is_host=True)

    def voided(db):
        db.execute("UPDATE participants SET last_seen=-1")
    with store._lock:
        store._db.execute("BEGIN IMMEDIATE")
        held = authority.void_and_freeze(store._db, "handoff", voided)
        assert held["state"] == "frozen"
        store._db.rollback()
    assert store.authority()["state"] == "active"
    assert store._db.execute("SELECT last_seen FROM participants").fetchone()[0] != -1, "neither, or both"
    store.move_authority("freeze", "handoff")
    with store._lock, pytest.raises(authority.WrongState):
        authority.void_and_freeze(store._db, "again", lambda db: pytest.fail("voided"))
    store.close()


def test_a_term_never_falls_and_a_copy_takes_only_a_later_one(tmp_path):
    store = Store(tmp_path / "copy.db")
    store._db.execute("UPDATE authority SET state='standby', term=3")
    store._db.commit()
    with pytest.raises(authority.WrongState):
        store.move_authority("adopt", 3)
    assert store.move_authority("adopt", 4)["state"] == "active"
    assert store.authority()["term"] == 4
    with pytest.raises(sqlite3.IntegrityError, match="term_never_falls"):
        store._db.execute("UPDATE authority SET term=2")


def test_a_session_from_before_this_opens_as_term_one_active_with_its_rows(tmp_path):
    """Migration (plan M6: «existing sessions get term 1»). An older file has
    neither the row nor a trigger; an older BUILD opening a newer file sees
    triggers that refuse nothing while the row says `active`."""
    path = tmp_path / "old.db"
    store = Store(path)
    store.add_participant("alice", "tok", is_host=True)
    store.append(Envelope(kind="chat", text="from before", sender="alice"))
    for (name,) in store._db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
        store._db.execute(f'DROP TRIGGER "{name}"')
    store._db.execute("DROP TABLE authority")
    store._db.commit()
    store.close()

    opened = Store(path)
    assert opened.authority()["term"] == 1 and opened.authority()["state"] == "active"
    assert authority.unfenced(opened._db) == []
    assert "from before" in opened._db.execute("SELECT payload FROM events").fetchone()[0]
    opened.append(Envelope(kind="chat", text="and after", sender="alice"))
    opened.close()

    older_build = sqlite3.connect(path)                # nothing of ours registered on it
    older_build.execute("INSERT INTO events (kind, sender, ts, payload) VALUES ('chat', 'alice', '', '{}')")
    older_build.commit()
    assert older_build.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 3
    older_build.close()


def test_what_the_fence_and_the_gate_cost(tmp_path):
    """Measured here, 2026-12-21, with three other test runs loading the
    machine: an event appended through the store costs the same with the
    fence as the commit's own noise allows to be seen (the trigger alone is
    0.6–1.1 µs a row, `benchmarks/recovery_model.py --fence-cost`), and the
    gate's one read of one row is 3.5–3.9 µs under the store's lock (111–121
    µs once it is sent to a thread, as the gate sends it). The bounds
    asserted are far above both: they catch a fence that scans a table or a
    gate that opens a connection, not a slow afternoon."""
    store = Store(tmp_path / "cost.db")
    store.add_participant("alice", "tok", is_host=True)
    began = time.perf_counter()
    for _ in range(2000):
        store.authority()
    per_read = (time.perf_counter() - began) / 2000
    assert per_read < 0.001, f"{per_read * 1e6:.1f} µs for one read of the authority row"

    rows = 20_000
    began = time.perf_counter()
    with store._lock:
        for n in range(rows):
            store._db.execute("INSERT INTO events (kind, sender, ts, payload) VALUES ('chat','a','',?)",
                              ("x" * 200,))
        store._db.commit()
    fenced = (time.perf_counter() - began) / rows
    for (name,) in store._db.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='events'").fetchall():
        store._db.execute(f'DROP TRIGGER "{name}"')
    began = time.perf_counter()
    with store._lock:
        for n in range(rows):
            store._db.execute("INSERT INTO events (kind, sender, ts, payload) VALUES ('chat','a','',?)",
                              ("x" * 200,))
        store._db.commit()
    plain = (time.perf_counter() - began) / rows
    assert fenced - plain < 50e-6, (f"the fence added {(fenced - plain) * 1e6:.2f} µs a row "
                                    f"({fenced * 1e6:.2f} against {plain * 1e6:.2f})")


def _goal_and_an_expired_file(session, client, host) -> tuple[str, str]:
    """What the first version of the read test did not have: a goal the
    timeline has not caught up with, and a room file past its half hour."""
    import io
    from collab import orchestration_schema as schema
    session["store"].set_policy("shared", set_by="test")
    session["store"].add_participant("orc", "orc-token", meta={"orchestration": 1})
    planner = {**HEADERS, "Authorization": "Bearer orc-token"}
    made = client.post(f"{EXT_PREFIX}/ops", headers=planner, json={
        "op_id": schema.new_op_id(), "kind": "goal.set", "session": "s_test",
        "body": {"objective": "ship"}})
    assert made.status_code == 200, made.text
    goal = made.json()["operation"]["goal_id"]
    sent = client.post(f"{EXT_PREFIX}/files", headers=host,
                       files={"file": ("notes.txt", io.BytesIO(b"bytes"), "text/plain")})
    assert sent.status_code == 200, sent.text
    file_id = sent.json()["file"]["id"] if "file" in sent.json() else sent.json()["id"]
    with session["store"]._lock:
        session["store"]._db.execute("UPDATE files SET created_at = created_at - 86400 * 3")
        session["store"]._db.commit()
    return goal, file_id


@pytest.mark.parametrize("state", ["frozen", "relinquished", "standby"])
def test_a_host_that_may_not_write_serves_reads_it_never_served_while_active(session, client, monkeypatch, state):
    """Review R7H-6. The case above reads every path while the host is active
    first – which brings the timeline up to date and sweeps expired files, so
    it never met the two reads that WRITE: a goal, the timeline and a summary
    answered 503 when the timeline was behind; and listing files unlinked an
    expired file's bytes, was refused the row, answered 503, and left a record
    saying `available` for bytes that were gone. Here nothing is read before
    the freeze. All three states, since H6.3 a session is really in them: a
    relinquished host goes on answering until its successor serves."""
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    host = _seed(session, client)
    goal, file_id = _goal_and_an_expired_file(session, client, host)
    assert goal, "no goal was made: the timeline case tests nothing"
    store = session["store"]
    blob = Path(store.path).parent / "files" / file_id
    assert blob.exists()
    if state == "standby":
        store._db.execute("UPDATE authority SET state='standby'")
        store._db.commit()
    else:
        store.move_authority("freeze", "handoff")
        if state == "relinquished":
            store.move_authority("relinquish", "key", None, json.dumps({
                "link": {"grant": {"key": "key"}}, "details": {"participant": "p_bob"}}))
    before = _contents(store)
    paths = sorted({route.path for route in session["app"].routes
                    if "GET" in (getattr(route, "methods", None) or set())
                    and "{" not in route.path and route.path.startswith(EXT_PREFIX)
                    and not route.path.endswith(("/events", "/events/stream", "/stream"))})
    paths += [f"{EXT_PREFIX}/goals/{goal}", f"{EXT_PREFIX}/memory/timeline",
              f"{EXT_PREFIX}/memory/summary", f"{EXT_PREFIX}/files?all=true"]
    # As the participant who set the goal: the host of this fixture reads no
    # operations, so to it the goal does not exist.
    planner = {**HEADERS, "Authorization": "Bearer orc-token"}
    answers = {path: client.get(path, headers=planner).status_code for path in paths}
    assert not [p for p, status in answers.items() if status >= 500], answers
    assert answers[f"{EXT_PREFIX}/goals/{goal}"] == 200
    assert answers[f"{EXT_PREFIX}/memory/summary"] == 200
    assert not [p for p in paths if client.get(p, headers=host).status_code >= 500]
    # The expired file: its bytes are still there and its record still true.
    assert blob.exists()
    assert store.get_file(file_id)["state"] == "available"
    assert _contents(store) == before and not store._db.in_transaction


def test_a_withdrawn_files_bytes_go_only_after_its_record_says_so(session, client, monkeypatch):
    """The same order in `DELETE /files/{id}`: unlink, then write. A write
    refused between the two left a file recorded `available` with no bytes."""
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    host = _seed(session, client)
    _, file_id = _goal_and_an_expired_file(session, client, host)
    store = session["store"]
    blob = Path(store.path).parent / "files" / file_id
    real = store.mark_file

    def refused(*args, **kwargs):
        raise sqlite3.IntegrityError(authority.REFUSAL)

    monkeypatch.setattr(store, "mark_file", refused)
    assert client.delete(f"{EXT_PREFIX}/files/{file_id}", headers=host).status_code == 503
    assert blob.exists(), "the bytes went before the record could say so"
    monkeypatch.setattr(store, "mark_file", real)
    assert client.delete(f"{EXT_PREFIX}/files/{file_id}", headers=host).status_code == 200
    assert not blob.exists() and store.get_file(file_id)["state"] == "withdrawn"


def test_a_background_job_does_nothing_on_a_file_that_may_not_be_written(session, client):
    """Review R7H-7. The approval-alarm loop treats ANY failure as «a commit
    may have happened», closes every participant's feed and tries again a
    second later. On a frozen file with one alarm queued that was four
    closures in 3.5 s, for as long as the file stayed frozen – and a
    relinquished file never stops being so. A job asks first, and waits."""
    import asyncio
    import json
    from collab.server import approval_alarms
    from collab.server import hub as hub_module
    store, core = session["store"], session["app"].state.approvals
    alarm = Envelope(kind="system", sender="collab", room="general", text="x",
                     body={"event": "approval-security"})
    with store._lock:
        store._db.execute("INSERT INTO approval_alarm_outbox VALUES('aa_1',?,?,?)",
                          (core.session_id, 1, json.dumps(alarm.to_dict())))
        store._db.commit()
    assert authority.writable(store)
    store.move_authority("freeze", "handoff")
    assert not authority.writable(store)

    async def watched() -> tuple[int, str | None, bool]:
        hub = hub_module.Hub(store, session_id="s_test", host_name="alice")
        feed = await hub.subscribe("p_watcher")
        delivered = await approval_alarms.drain(hub, core)
        return delivered, feed.close_reason or "", feed.queue.empty()

    assert asyncio.run(watched()) == (0, "", True)          # nothing sent, no feed closed
    with store._lock:
        assert store._db.execute("SELECT COUNT(*) FROM approval_alarm_outbox").fetchone()[0] == 1
    assert not store._db.in_transaction
    # …and it is delivered once the file may be written again.
    store.move_authority("thaw")

    async def delivered() -> int:
        hub = hub_module.Hub(store, session_id="s_test", host_name="alice")
        return await approval_alarms.drain(hub, core)

    assert asyncio.run(delivered()) == 1


def test_a_received_copy_becomes_a_standby_before_it_has_its_final_name(tmp_path):
    """H6.2's first step. A snapshot of a host's file says what the host's
    said – `active` – so, renamed into place as it came, it would be a second
    file that believes it holds the session. It is marked while still called
    `….receiving`; the step refuses any other file, and above all the one this
    machine serves, which one write would otherwise freeze."""
    host = Store(tmp_path / "hub.db")
    host.add_participant("alice", "tok", is_host=True)
    host.append(Envelope(kind="chat", text="before the copy", sender="alice"))
    copy = tmp_path / ("replica.db" + authority.RECEIVING)
    target = sqlite3.connect(copy)
    with host._lock:
        host._db.backup(target)                  # SQLite's own consistent snapshot
    assert authority.read(target)["state"] == "active"      # as it came
    held = authority.receive(target, tmp_path / "hub.db")
    target.commit()
    assert (held["state"], held["term"], held["grant_term"]) == ("standby", 1, None)
    with pytest.raises(sqlite3.IntegrityError, match="not_authority"):
        target.execute("INSERT INTO events (kind, sender, ts, payload) VALUES ('chat','x','','{}')")
    target.rollback()
    assert "before the copy" in target.execute("SELECT payload FROM events").fetchone()[0]
    with pytest.raises(authority.WrongState, match="standby"):
        authority.receive(target, tmp_path / "hub.db")       # once
    target.close()
    assert host.authority()["state"] == "active"             # the host's own file is untouched

    # Not a file being received: refused by its name.
    plain = sqlite3.connect(tmp_path / "other.db")
    authority.install(plain)
    with pytest.raises(authority.WrongState) as refused:
        authority.receive(plain, tmp_path / "hub.db")
    assert refused.value.code == "not_a_received_copy"
    plain.close()
    memory = sqlite3.connect(":memory:")
    authority.install(memory)
    with pytest.raises(authority.WrongState):
        authority.receive(memory, None)
    # The live file under a receiving NAME (a link): refused. SQLite reports
    # the file's resolved path, so the name check already sees through the
    # link; `samefile` stands behind it for a hard link, tried next.
    link = tmp_path / ("link.db" + authority.RECEIVING)
    link.symlink_to(tmp_path / "hub.db")
    linked = sqlite3.connect(link)
    with pytest.raises(authority.WrongState):
        authority.receive(linked, tmp_path / "hub.db")
    linked.close()
    import os
    hard = tmp_path / ("hard.db" + authority.RECEIVING)
    os.link(tmp_path / "hub.db", hard)
    hard_linked = sqlite3.connect(hard)
    with pytest.raises(authority.WrongState) as refused:
        authority.receive(hard_linked, tmp_path / "hub.db")
    assert refused.value.code == "live_file" and host.authority()["state"] == "active"
    hard_linked.close()
    # A copy of a file that has relinquished is no longer the session.
    host.move_authority("freeze", "handoff")
    host.move_authority("relinquish", "machine-b")
    late = sqlite3.connect(tmp_path / ("late.db" + authority.RECEIVING))
    with host._lock:
        host._db.backup(late)
    with pytest.raises(authority.WrongState) as refused:
        authority.receive(late, tmp_path / "hub.db")
    assert refused.value.code == "not_receivable"
    late.close()


def test_the_standby_mark_is_in_the_file_before_it_can_be_renamed(tmp_path):
    """Review R8H-8. A copy in WAL mode kept the mark in `….receiving-wal`,
    which a rename leaves behind: renamed while the connection was open, or
    before a commit, the file said `active` again. The step now commits and
    folds the log into the file; and it must be told which file this machine
    serves – left out, a hard link to the served file was marked."""
    host = Store(tmp_path / "hub.db")
    host.append(Envelope(kind="chat", text="x", sender="alice"))
    copy = tmp_path / ("replica.db" + authority.RECEIVING)
    target = sqlite3.connect(copy)
    with host._lock:
        host._db.backup(target)
    target.execute("PRAGMA journal_mode=WAL")
    with pytest.raises(authority.WrongState) as refused:
        authority.receive(target, None)
    assert refused.value.code == "no_live_path"
    assert authority.receive(target, tmp_path / "hub.db")["state"] == "standby"
    # Renamed while the connection is still open, with no commit by the
    # caller: the worst a caller can do short of not calling it.
    final = tmp_path / "replica.db"
    copy.rename(final)
    seen = sqlite3.connect(final)
    assert authority.read(seen)["state"] == "standby"
    seen.close()
    target.close()
    again = sqlite3.connect(final)
    assert authority.read(again)["state"] == "standby"
    again.close()
    # A machine that serves nothing names where its file would be.
    other = tmp_path / ("second.db" + authority.RECEIVING)
    second = sqlite3.connect(other)
    with host._lock:
        host._db.backup(second)
    assert authority.receive(second, tmp_path / "no-session-here.db")["state"] == "standby"
    second.close()


def test_bytes_whose_record_says_they_are_gone_are_taken_away_at_the_next_sweep(
        session, client, monkeypatch):
    """Review R8H-5: the record is written before the bytes go, so a stop
    between the two leaves bytes whose record says `expired` – and the sweep
    asked only about records still `available`, so they stayed for ever."""
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    host = _seed(session, client)
    _, file_id = _goal_and_an_expired_file(session, client, host)
    store = session["store"]
    blob = Path(store.path).parent / "files" / file_id
    store.mark_file(file_id, "expired")                 # the record moved; the stop came here
    assert blob.exists()
    stray = blob.with_name("not-a-file-of-ours")
    stray.write_bytes(b"left alone")
    assert client.get(f"{EXT_PREFIX}/files", headers=host).status_code == 200
    assert not blob.exists() and stray.exists()


def test_a_leftover_behind_many_kept_files_is_reached_too(session, client, monkeypatch):
    """R10H-11: each sweep looked at the first 512 names and no others."""
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    host = _seed(session, client)
    _, file_id = _goal_and_an_expired_file(session, client, host)
    session["store"].mark_file(file_id, "expired")
    files = Path(session["store"].path).parent / "files"
    for n in range(600):
        (files / f"0000{n:04d}").write_bytes(b"x")      # they sort before it, and are nobody's to remove
    for _ in range(2):
        assert client.get(f"{EXT_PREFIX}/files", headers=host).status_code == 200
    assert not (files / file_id).exists() and len(list(files.glob("0000*"))) == 600


def test_the_identity_route_does_not_wait_for_a_writer(session, client):
    """Every client asks `GET /identity` before it sends a token, and the route
    probe asks it of the public address. Reading the term from the file took
    the store's lock, so the answer waited behind any commit – 3.2 s and 2.7 s
    behind a slow fsync in the budget suite. With the lock HELD for the whole
    request, it still answers, and the term it gives follows the file."""
    import threading
    store = session["store"]
    answered = {}

    def ask():
        answered["identity"] = client.get(f"{EXT_PREFIX}/identity").json()

    with store._lock:                                   # a writer in the middle of a commit
        asking = threading.Thread(target=ask)
        asking.start()
        asking.join(timeout=5)
        assert not asking.is_alive(), "the identity route waited for the store's lock"
    assert answered["identity"] == {"session_id": "s_test", "term": 1}
    store._db.execute("UPDATE authority SET state='standby', term=3")
    store._db.commit()
    assert store.move_authority("adopt", 4)["term"] == 4
    assert client.get(f"{EXT_PREFIX}/identity").json()["term"] == 4
