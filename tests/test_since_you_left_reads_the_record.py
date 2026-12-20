"""SINCE YOU LEFT reads the session's record per user, and the visit mark moves only to what was shown (M5.3).

The faults:
- what happened to the work while this person was away (goals reported or
  verified, launches that failed, pauses) absent from the recap, because the
  recap only counted this machine's inbox;
- the visit mark moved past what the dashboard showed, or backwards – the
  next visit then skips, or repeats, a stretch of the record;
- a first visit drawn as «since» the beginning of the session;
- an older hub, or one that cannot answer, drawn as «nothing recorded»;
- the record's labels reaching the terminal as anything but text.
The hub is real (the suite's `live_server`); the counts are its own.
"""
from __future__ import annotations

import time

import httpx
import pytest

from collab import memory_cli
from collab import orchestration_schema as schema
from collab.client import dashboard as D
from collab.client import panels as P
from collab.client import tui as T
from collab.client.panels import since as S

P_ = "/ext/collab/v1"


def _h(token):
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0", "Authorization": f"Bearer {token}"}


def _op(kind, body, **extra):
    return {"op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body, **extra}


@pytest.fixture()
def hub(live_server, tmp_path):
    live_server["store"].set_policy("shared", set_by="test")
    c = httpx.Client(base_url=live_server["base"], timeout=10)
    people = {}
    for name in ("ann", "hal", "dave"):
        r = c.post(f"{P_}/join", json={"protocol_major": 2, "version": "2.0.0", "invite": live_server["invite"],
                   "name": name, "hello": {"orchestration": 1, "machine_id": "m_00000000000000aa"}})
        people[name] = r.json()
    for limiter in live_server["app"].state.operation_budgets.values():
        limiter.allow = lambda key: True

    def send(who, op):
        r = c.post(f"{P_}/ops", headers=_h(people[who]["token"]), json=op)
        assert r.status_code == 200, r.text
        return r.json()["operation"]

    def profile(who):
        from collab.config import SessionProfile
        p = SessionProfile(session_id="s_test", url=live_server["base"], name=who, host_name="alice",
                           token=people[who]["token"], home=str(tmp_path / who))
        p.participant_id = people[who]["id"]
        p.dir.mkdir(parents=True, exist_ok=True)
        return p

    def committed():
        return c.get(f"{P_}/snapshot", headers=_h(people["ann"]["token"])).json()["seq"]
    return {"send": send, "profile": profile, "committed": committed, "people": people}


def _goal_reported_and_verified(hub):
    send, hal = hub["send"], hub["people"]["hal"]
    made = send("ann", _op("intake.create", {"text": "please fix the report"}))
    ref = {"id": made["intake_id"], "revision": 1}
    send("hal", _op("intake.claim", {"intake": ref}))
    send("hal", _op("intake.ready", {"intake": ref, "objective": "fix it", "acceptance": ["totals"]}))
    goal = send("hal", _op("goal.set", {"objective": "fix it", "acceptance": ["totals"]}, intake=ref,
                           target={"participant": hal["id"]}))["goal_id"]
    send("hal", _op("goal.complete", {"goal_id": goal, "revision": 1,
                                      "evidence": [{"id": "a" * 40, "kind": "commit"}]}))
    send("ann", _op("goal.verify", {"goal_id": goal, "revision": 1, "result": "verified"}))
    return goal


def test_the_record_since_the_visit_mark_is_drawn_and_the_mark_moves_to_what_was_shown(hub):
    ann = hub["profile"]("ann")
    memory_cli.mark_visit(ann, hub["committed"]())
    _goal_reported_and_verified(hub)
    found = S.fetch_record(ann)
    assert found is not None, "the hub's record could not be read"
    assert found["counts"].get("goals reported") == 1 and found["counts"].get("goals verified or rejected") == 1
    rc = S.Recap(1, time.time() - 600, {}, record=found["counts"], record_from=found["from"],
                 record_to=found["to"])
    lines = [t for t, _ in S.render(_ctx(rc), 80, 20)]
    assert "on the session's record:" in lines and "1 goals reported" in lines, lines
    assert "goals reported" in S.summary(rc)
    S.close_record(ann, rc)
    assert memory_cli.visit_mark(ann) == found["to"]
    S.close_record(ann, S.Recap(1, None, {}, record={}, record_from=1, record_to=1))
    assert memory_cli.visit_mark(ann) == found["to"], "the visit mark moved backwards"
    again = S.fetch_record(ann)
    assert again is not None and not again["counts"], f"the same stretch counted twice: {again}"


def test_a_first_visit_draws_no_record_since_the_beginning(hub):
    _goal_reported_and_verified(hub)
    dave = hub["profile"]("dave")
    found = S.fetch_record(dave)
    assert found is not None and found["from"] == 0
    rc = S.Recap(1, None, {}, record=found["counts"], record_from=found["from"], record_to=found["to"])
    lines = [t for t, _ in S.render(_ctx(rc), 80, 20)]
    assert "on the session's record:" not in lines, lines


def test_an_older_or_silent_hub_is_said_as_not_read_never_as_nothing(hub, monkeypatch):
    from collab.client import hub_client
    ann = hub["profile"]("ann")
    memory_cli.mark_visit(ann, 1)
    monkeypatch.setattr(hub_client.HubClient, "memory_summary",
                        lambda self, scope="session": (_ for _ in ()).throw(hub_client.HubError("summary failed (404)")))
    assert S.fetch_record(ann) is None
    lines = [t for t, _ in S.render(_ctx(S.Recap(1, None, {"messages": 2}, record_failed=True)), 80, 20)]
    assert "on the session's record: not read (hub did not answer)" in lines, lines
    assert "nothing new" not in " ".join(lines[1:]).replace("2 messages", "")


def test_a_record_read_and_empty_is_nothing_new(hub):
    ann = hub["profile"]("ann")
    memory_cli.mark_visit(ann, hub["committed"]())
    found = S.fetch_record(ann)
    assert found is not None and found["counts"] == {}
    rc = S.Recap(1, None, {}, record=found["counts"], record_from=found["from"], record_to=found["to"])
    lines = [t for t, _ in S.render(_ctx(rc), 80, 20)]
    assert lines[-2:] == ["on the session's record:", "nothing new"], lines


def test_the_fetch_marks_a_failure_on_the_recap(tmp_path, monkeypatch):
    """The thread that reads the record says so when it could not: the recap is replaced
    with `record_failed`, so the panel says «not read», never leaves it blank."""
    monkeypatch.setattr(S, "fetch_record", lambda profile: None)

    class Model:
        profile = type("P", (), {"url": "http://127.0.0.1:1", "token": "t"})()

    class Tui:
        model = Model()
        dash = type("D", (), {"recap": S.Recap(1, None, {})})()
    tui = Tui()
    S.start_hub_fetch(tui)
    deadline = time.monotonic() + 5
    while not tui.dash.recap.record_failed and time.monotonic() < deadline:
        time.sleep(0.02)
    assert tui.dash.recap.record_failed


@pytest.mark.parametrize("size", [(80, 24), (40, 12)])
def test_record_labels_are_drawn_as_text(tmp_path, size, monkeypatch):
    from test_the_dashboard_survives_a_hostile_session import HOSTILE, World, _clean
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "config.json"))
    (tmp_path / "config.json").write_text('{"dashboard_layout": {"default": {"panel": "since_you_left"}}}')
    viewer = T.Tui(World(tmp_path), view="dashboard")
    viewer.dash.station_at = viewer.dash.intakes_at = time.monotonic() + 3600
    viewer.dash.recap = S.Recap(1, time.time(), {"messages": 1}, record={HOSTILE[:40]: 3, "pauses": 1},
                                record_from=5, record_to=9)
    for y, x, text, _ in D.frame(viewer, *size):
        assert not _clean(text), (y, x, text)


def _ctx(rc):
    return P.Context(snapshot={}, events=[], me_id="p", me_name="me", now=time.time(), recap=rc)


# --- the adversarial pass (A3): a hostile hub, and a mark already poisoned -------------------

def test_a_hostile_complete_to_seq_moves_the_mark_no_further_than_the_head_this_reader_holds(
        hub, monkeypatch):
    """A3: a hub answering complete_to_seq 10**12 put the mark there, and every later visit
    asked past the record. Capped at the roster snapshot's committed head."""
    from collab.client import hub_client
    ann = hub["profile"]("ann")
    memory_cli.mark_visit(ann, 3)
    (ann.dir / "snapshot.json").write_text('{"seq": 40}')
    monkeypatch.setattr(hub_client.HubClient, "memory_summary",
                        lambda self, scope="session": {"counts": {}, "complete_to_seq": 10 ** 12})
    found = S.fetch_record(ann)
    assert found["to"] == 40, found
    S.close_record(ann, S.Recap(1, None, {}, record={}, record_from=found["from"], record_to=found["to"]))
    assert memory_cli.visit_mark(ann) == 40


def test_a_mark_already_past_the_record_is_reset_to_its_head_and_said_once(hub):
    """A mark poisoned before this fix sat past the hub's head, and the panel said «not read»
    for ever. The hub names its head when it refuses; the mark is reset there, once."""
    ann = hub["profile"]("ann")
    memory_cli.mark_visit(ann, 10 ** 12)
    head = hub["committed"]()
    found = S.fetch_record(ann)
    assert found is not None, "still not read"
    assert found["from"] == head and found["note"] == S.RESET_NOTE, found
    assert memory_cli.visit_mark(ann) == head
    again = S.fetch_record(ann)
    assert again is not None and again["note"] == "", "said more than once"
