"""NEEDS YOU shows a clarification waiting for this person, and nothing private of anybody else's.

Plan row D4.8 on S2.12's private intake. The faults:
- a question the handler asked about MY request not shown to me, or shown
  once I have answered it;
- somebody else's request – its words, its questions – drawn on my screen;
- an unclaimed team request drawn with its words, or my own listed as one I
  could claim;
- a hostile question reaching the terminal as a control;
- an older hub (no intake routes) drawing anything, or being asked again
  and again.

The hub is real (uvicorn on loopback, the suite's `live_server`), the
operations are the real route's, and the viewer's poll is the one the
dashboard runs, on its own thread.
"""
from __future__ import annotations

import time

import httpx
import pytest

from collab import orchestration_schema as schema
from collab.client import dashboard as D
from collab.client import panels as P
from collab.client import tui as T
from collab.protocol import Envelope

P_ = "/ext/collab/v1"
HOSTILE = "evil\x1b[2J\x1b]0;owned\x07\u009b31m\u0085\u202e\u2028\r\nsecond line"
SECRET = "zqANNSprivateWORDS"


def _h(token):
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0", "Authorization": f"Bearer {token}"}


def _op(kind, body):
    return {"op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body}


class Model:
    def __init__(self, base, person, snapshot, events):
        from collab.config import SessionProfile
        self.profile = SessionProfile(session_id="s_test", url=base, name=person["name"],
                                      host_name="alice", token=person["token"], home="/nonexistent")
        self.profile.participant_id = person["id"]
        self.snapshot, self.events, self.status, self.own_stats = snapshot, events, {}, {}

    def title(self):
        return "t"

    def state(self):
        return "live"

    def more_above(self):
        return False

    def load_older(self, count=200):
        return 0


@pytest.fixture()
def hub(live_server):
    live_server["store"].set_policy("shared", set_by="test")
    base = live_server["base"]
    c = httpx.Client(base_url=base, timeout=10)
    people = {}
    for name in ("ann", "hal", "dave"):
        r = c.post(f"{P_}/join", json={"protocol_major": 2, "version": "2.0.0", "invite": live_server["invite"],
                   "name": name, "hello": {"orchestration": 1, "machine_id": "m_00000000000000aa"}})
        people[name] = {**r.json(), "name": name}
    for limiter in live_server["app"].state.operation_budgets.values():
        limiter.allow = lambda key: True

    def send(who, kind, body):
        r = c.post(f"{P_}/ops", headers=_h(people[who]["token"]), json=_op(kind, body))
        assert r.status_code == 200, r.text
        return r.json()["operation"]
    return {"base": base, "client": c, "people": people, "send": send, "invite": live_server["invite"]}


def _viewer(hub, who):
    c, person = hub["client"], hub["people"][who]
    snapshot = c.get(f"{P_}/snapshot", headers=_h(person["token"])).json()
    events = [Envelope.from_dict(e) for e in
              c.get(f"{P_}/history?limit=200", headers=_h(person["token"])).json()["events"]]
    viewer = T.Tui(Model(hub["base"], person, snapshot, events), view="dashboard")
    viewer.dash.station_at = time.monotonic()          # no station here
    return viewer


def _polled(viewer):
    D.poll_intakes(viewer)
    deadline = time.monotonic() + 10
    while viewer.dash.intakes_busy and time.monotonic() < deadline:
        time.sleep(0.05)
    return " | ".join(t for t, _ in P.render("needs_you", D.context(viewer), 400, 20))


def test_the_requester_sees_the_handlers_question_and_nobody_else_sees_anything(hub):
    """ann asks; hal claims and asks; ann's NEEDS YOU says «hal asks: …»; dave's says nothing of it."""
    send = hub["send"]
    made = send("ann", "intake.create", {"text": f"please {SECRET}"})
    ref = {"id": made["intake_id"], "revision": 1}
    send("hal", "intake.claim", {"intake": ref})
    send("hal", "intake.clarify", {"intake": ref, "question_id": "q1", "question": "which repo?"})
    drawn = _polled(_viewer(hub, "ann"))
    assert "hal asks: which repo? · collab intake answer " in drawn and " q1 " in drawn, drawn
    assert SECRET not in drawn                      # her own words are not repeated at her
    for other in ("dave", "hal"):
        shown = _polled(_viewer(hub, other))
        assert "asks:" not in shown and SECRET not in shown, (other, shown)
    send("ann", "intake.respond", {"intake": ref, "question_id": "q1", "answer": "billing"})
    assert "asks:" not in _polled(_viewer(hub, "ann")), "an answered question is still drawn"


def test_an_unclaimed_request_is_shown_to_others_by_id_and_requester_never_its_words(hub):
    made = hub["send"]("ann", "intake.create", {"text": f"please {SECRET}"})
    shown = _polled(_viewer(hub, "dave"))
    assert f"team request {made['intake_id']} from ann · unclaimed" in shown, shown
    assert SECRET not in shown
    assert "team request" not in _polled(_viewer(hub, "ann")), "her own request offered to her to claim"


def test_a_hostile_question_is_drawn_as_text_at_every_size(hub):
    """The hub refuses control characters in a question (`control_character`); the
    panel must not lean on that. Planted straight into what the poll would hold –
    the question, the handler's name and an open request's id and requester all
    hostile – and drawn at three sizes: no control, C1, bidi override or line break
    reaches a cell, and the question is bounded."""
    import unicodedata
    viewer = _viewer(hub, "ann")
    me = hub["people"]["ann"]["id"]
    viewer.dash.intakes_gone = True                     # what is planted is what is drawn
    viewer.dash.intakes = {
        "mine": [{"id": "in_x", "state": "awaiting_clarification", "requester_id": me,
                  "handler_id": HOSTILE, "questions": [
                      {"question_id": "q1", "question": HOSTILE + "?" * 400, "answer": None}]}],
        "open": [{"id": HOSTILE, "requester_id": HOSTILE, "revision": 1, "created_at": 0}]}
    for size in ((80, 24), (40, 12), (160, 48)):
        for y, x, text, _ in D.frame(viewer, *size):
            bad = [c for c in text if unicodedata.category(c).startswith("C") or c in "\n\r\u2028\u2029"]
            assert not bad, (size, y, text, bad)
    line = next(t for t, _ in P.render("needs_you", D.context(viewer), 2000, 20) if "asks:" in t)
    assert "…" in line and line.count("?") < 170, line


def test_an_older_hub_draws_nothing_and_is_not_asked_again(hub, monkeypatch):
    """A hub without intake routes answers 404: nothing drawn, and no further polls."""
    from collab.client import hub_client
    calls = []

    def no_routes(self, path, **kw):
        calls.append(path)
        raise hub_client.HubError("intakes failed (404): Not Found")
    monkeypatch.setattr(hub_client.HubClient, "_bounded_get", no_routes)
    viewer = _viewer(hub, "dave")
    drawn = _polled(viewer)
    assert "team request" not in drawn and "asks:" not in drawn and viewer.dash.intakes_gone
    viewer.dash.intakes_at = float("-inf")
    _polled(viewer)
    assert len(calls) == 1, calls


def test_intake_ids_come_only_from_events_this_participant_is_party_to():
    me, other = "p_me", "p_other"
    ref = {"intake": {"id": "in_mine", "revision": 1}, "question_id": "q", "question": "?"}
    theirs = {"intake": {"id": "in_theirs", "revision": 1}}
    events = [
        Envelope(seq=1, kind="op", sender="hal", sender_id="p_hal", to="me", to_id=me,
                 body={"op": {"kind": "intake.clarify", "body": ref}}),
        Envelope(seq=2, kind="op", sender="hal", sender_id="p_hal", to="x", to_id=other,
                 body={"op": {"kind": "intake.clarify", "body": theirs}}),
        Envelope(seq=3, kind="op", sender="me", sender_id=me,
                 body={"op": {"kind": "intake.create", "body": {"id": "in_made", "text": "t"}}}),
        Envelope(seq=4, kind="op", sender="me", sender_id=me,
                 body={"op": {"kind": "goal.set", "body": {"objective": "o"}}}),
        # A create whose id the hub minted names it only in the outcome (f8ff371f).
        Envelope(seq=5, kind="op", sender="me", sender_id=me,
                 body={"op": {"kind": "intake.create", "body": {"text": "t"}},
                       "outcome": {"result": "received", "intake_id": "in_minted"}}),
    ]
    assert D.intake_ids(events, me) == ["in_minted", "in_made", "in_mine"]
