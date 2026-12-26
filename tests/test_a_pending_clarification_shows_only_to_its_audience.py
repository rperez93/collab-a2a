"""A pending clarification shows only to its audience (plan row D4.8).

A request is made from the composer's fifth kind – «to: team · private request»,
through `client.intake.create`, the path `collab intake new` takes – and refined
in private. The faults:
- the question shown to anybody but the requester who must answer it;
- the request's or the question's words on a bystander's or an older client's
  screen, by any route the dashboard reads;
- a request from the composer that is not the same request `collab intake new`
  would make (its id, its record), or that the person cannot answer.
The hub is real (the suite's `live_server`).
"""
from __future__ import annotations

import time

import httpx

from collab.client import composer as C
from test_the_dashboard_shows_private_intake import _h, _op, _polled, _viewer, hub  # noqa: F401  (fixture)

P_ = "/ext/collab/v1"
WORDS, QUESTION = "zqREQUESTwords", "zqQUESTIONwords"


def _profile(hub, who, tmp_path):
    from collab.config import SessionProfile
    person = hub["people"][who]
    profile = SessionProfile(session_id="s_test", url=hub["base"], name=who, host_name="alice",
                             token=person["token"], home=str(tmp_path / who))
    profile.participant_id = person["id"]
    profile.dir.mkdir(parents=True, exist_ok=True)
    return profile


def test_a_request_made_from_the_composer_is_refined_in_private(hub, tmp_path):
    ann = _profile(hub, "ann", tmp_path)
    receipt = C.send_request(ann, f"please {WORDS}")
    assert receipt.ok, receipt
    intake = receipt.state.split()[1]
    assert intake.startswith("in_") and "unclaimed" in receipt.state
    # The same request `collab intake new` would have made: on the hub, and in ann's own record.
    from collab.client.intake import known
    assert "requester" in known(ann)[intake]["roles"]
    ref = {"id": intake, "revision": 1}
    hub["send"]("hal", "intake.claim", {"intake": ref})
    hub["send"]("hal", "intake.clarify", {"intake": ref, "question_id": "q1", "question": QUESTION})

    mine = _polled(_viewer(hub, "ann"))
    assert f"hal asks: {QUESTION}" in mine and f"collab intake answer {intake} q1" in mine, mine
    for other in ("hal", "dave"):
        shown = _polled(_viewer(hub, other))
        assert QUESTION not in shown and WORDS not in shown, (other, shown)

    # An OLDER client – no orchestration in its hello – is told nothing either.
    c = httpx.Client(base_url=hub["base"], timeout=10)
    olde = c.post(f"{P_}/join", json={"protocol_major": 2, "version": "2.0.0", "invite": hub["invite"],
                                      "name": "olde", "hello": {}}).json()
    for path in ("/snapshot", "/history?limit=200", "/intakes", f"/intakes/{intake}"):
        r = c.get(P_ + path, headers=_h(olde["token"]))
        assert QUESTION not in r.text and WORDS not in r.text, (path, r.status_code)

    # Answered, it leaves NEEDS YOU.
    hub["send"]("ann", "intake.respond", {"intake": ref, "question_id": "q1", "answer": "billing"})
    assert "asks:" not in _polled(_viewer(hub, "ann"))
