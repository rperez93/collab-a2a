"""The stores that no command fills in a test: goals and what came of them, requests in refinement, approvals and their keys, a
standby's copy, a station's journal and its slots. Run INSIDE A TREE, by that tree's own code (not a test of this suite).

`pytest test_stores.py` in v2.5.0's tree fills them and leaves them in $FILLED; `python stores.py dump|touch FOLDER`, in any
tree, says what it finds there, or goes on with it as a session does."""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import sqlite3
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

V1 = "/ext/collab/v1"


def _op(kind, body, **more):
    from collab import orchestration_schema as schema
    return {"op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body, **more}


def _ok(answer):
    assert answer.status_code == 200, answer.text
    return answer.json()


def _refined(ask, text, *, ready):
    """`ask(who, op)`: cal asks, bob handles it; a question is open, or it is settled and becomes bob's goal."""
    ref = {"id": ask("cal", _op("intake.create", {"text": text}))["intake_id"], "revision": 1}
    ask("bob", _op("intake.claim", {"intake": ref}))
    ask("bob", _op("intake.clarify", {"intake": ref, "question_id": "q1", "question": f"which part of {text}?"}))
    if not ready:
        return ref, None
    ask("cal", _op("intake.respond", {"intake": ref, "question_id": "q1", "answer": "all of it"}))
    brief = {"objective": f"do {text}", "acceptance": ["it is done"]}
    ask("bob", _op("intake.ready", {"intake": ref, **brief}))
    return ref, ask("bob", _op("goal.set", brief, intake=ref))


def _clients(folder, goal_id, objective):
    """What a member's own machine keeps, through the stores' own functions."""
    from collab.client.dispatch_journal import DispatchJournal
    from collab.client.goal_delivery import Deliveries
    from collab.client.station import SlotBook
    member, station = Path(folder) / "member", Path(folder) / "station"
    for one in (member, station / "journal"):
        one.mkdir(parents=True, exist_ok=True)
    kept, journal = Deliveries(member), DispatchJournal(station / "journal")
    kept.note(goal_id=goal_id, revision=1, handle="claude-code", generation=1, seq=7, issuer="p_cal", intake={"id": "i_1", "revision": 1},
              objective=objective, checks=["it is done"])
    for state in ("queued", "failed"):
        op_id, digest = f"op_{uuid.uuid4().hex}", uuid.uuid4().hex * 2
        journal.enqueue(op_id, digest)
        if state == "failed":
            journal.mark(op_id, "failed")
    n = len(SlotBook(station / "slots.json").all())
    SlotBook(station / "slots.json").put(f"slot{n}", {"agent": "codex", "participant_id": f"p_{n}", "called": f"name{n}"})


def dump(folder):
    folder = Path(folder)
    from fastapi.testclient import TestClient
    from collab.client.dispatch_journal import DispatchJournal
    from collab.client.goal_delivery import Deliveries
    from collab.client.standby import Replica
    from collab.client.station import SlotBook
    from collab.compatibility import request_headers
    known = json.loads((folder / "who.json").read_text())
    out = {}
    with _hub(folder) as (app, client):
        def get(who, path):
            return _ok(client.get(V1 + path, headers=request_headers(known["tokens"][who])))
        # Not when it last moved nor how many reports it had: `touch` reports on it.
        out["goals"] = [{k: v for k, v in g.items() if k not in ("updated_at", "report_budget")} for g in get("bob", "/goals")["goals"]]
        out["requests"] = [get("cal", f"/intakes/{i}")["intake"] for i in known["intakes"]]
        out["messages"] = [{k: e.get(k) for k in ("seq", "kind", "text", "from", "to", "room")} for e in get("alice", "/history?limit=500")["events"]]
        out["people"] = sorted(p["name"] for p in get("alice", "/snapshot")["participants"])
        out["approval keys"] = app.state.approvals.keys(known["tokens"]["alice"])
        out["its standby"] = {k: v for k, v in (get("alice", "/replica")["standby"] or {}).items() if k in ("participant", "enrolled_at", "copied_at")}
        db = sqlite3.connect(folder / "hub" / "hub.db")
        db.row_factory = sqlite3.Row
        out["approvals"] = [{"id": r["id"], "kind": r["kind"], "state": r["state"]} for r in db.execute("SELECT * FROM approval_requests ORDER BY id")]
        db.close()
    member, station = Deliveries(folder / "member"), folder / "station"
    out["goals on the member's machine"] = member.pending()
    out["the station's journal"] = [dataclasses.asdict(e) for e in DispatchJournal(station / "journal").recent(0)] + [
        dataclasses.asdict(e) for e in DispatchJournal(station / "journal").pending()]
    out["the station's slots"] = SlotBook(station / "slots.json").all()
    out["the standby's copy"] = dataclasses.asdict(Replica(folder / "standby", "s_test").state(strict=True))
    return out


class _hub:
    """The hub of this tree over the file, as `hub_main` puts it together, without a port."""

    def __init__(self, folder):
        self.path = Path(folder) / "hub" / "hub.db"

    def __enter__(self):
        from fastapi.testclient import TestClient
        from collab.server.app import create_app
        from collab.server.store import Store
        self.store = Store(self.path)
        app = create_app(store=self.store, session_id="s_test", host_name="alice", public_url="http://testserver")
        self.client = TestClient(app).__enter__()
        return app, self.client

    def __exit__(self, *_):
        self.client.__exit__(None, None, None)
        self.store.close()


def touch(folder):
    """The session goes on for a while under this tree."""
    from collab.compatibility import request_headers
    known = json.loads((Path(folder) / "who.json").read_text())
    with _hub(folder) as (app, client):
        def ask(who, op):
            return _ok(client.post(V1 + "/ops", headers=request_headers(known["tokens"][who]), json=op))["operation"]
        _ok(client.post(V1 + "/messages", headers=request_headers(known["tokens"]["cal"]), json={"text": "and it goes on", "room": "general"}))
        known["intakes"].append(_refined(ask, "a later request", ready=False)[0]["id"])
        # A shared session has one goal, so it is worked on and not joined by another.
        (goal,) = _ok(client.get(V1 + "/goals", headers=request_headers(known["tokens"]["bob"])))["goals"]
        ask("bob", _op("goal.progress", {"goal_id": goal["id"], "revision": goal["revision"], "stage": "working"}))
        _wait_for_approval(app, known)
    (Path(folder) / "who.json").write_text(json.dumps(known))
    _clients(folder, f"g_{int(time.time() * 1000):x}", "a later goal")


def _wait_for_approval(app, known):
    app.state.approvals.create_request(known["tokens"]["alice"], target_id=known["ids"]["alice"],
                                       operation={"subject": "x", "destination": "y", "authority": "z", "payload": {}})


if __name__ == "__main__":
    if sys.argv[1] == "touch":
        touch(sys.argv[2])
    else:
        print(json.dumps(dump(sys.argv[2])))
else:
    import pytest  # noqa: F401
    from test_a_planned_handoff_loses_nothing import no_real_prompt, world  # noqa: F401

    def test_fill(world):  # noqa: F811
        """By the released hub and commands, with the suite's stand-in for the approval's gesture."""
        out = Path(os.environ["FILLED"])
        assert world.say("cal", "the first words")
        world.standby(serve=False)

        def ask(who, op):
            return _ok(world.ask(who, "POST", "/ops", op))["operation"]
        open_one, _ = _refined(ask, "a request", ready=False)
        settled, goal = _refined(ask, "the report", ready=True)
        ask("bob", _op("goal.progress", {"goal_id": goal["goal_id"], "revision": 1, "stage": "working"}))
        known = {"tokens": world.tokens, "ids": world.ids, "intakes": [open_one["id"], settled["id"]]}
        world.app.state.approvals.clock = lambda: int(time.time())
        _wait_for_approval(SimpleNamespace(state=world.app.state), known)
        (out / "hub").mkdir(parents=True)
        for entry in world.host_dir.iterdir():
            if entry.name.startswith("hub.db") or entry.is_socket():
                continue
            (shutil.copytree if entry.is_dir() else shutil.copy2)(entry, out / "hub" / entry.name)
        live, kept = sqlite3.connect(world.store.path), sqlite3.connect(out / "hub" / "hub.db")
        live.backup(kept)                       # with what is still in the write-ahead log
        live.close(), kept.close()
        shutil.copytree(world.here, out / "standby")
        (out / "who.json").write_text(json.dumps(known))
        _clients(out, goal["goal_id"], "do the report")
