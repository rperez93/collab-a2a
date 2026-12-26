"""The composer names a protected request as one, and says only what is known of it (D4.3).

The fault: a request sent with `collab remote offer` was on no screen of whoever sent it. The plan
gives it a label of its own, `to: friday · protected request`, and an evidence line. What must not
happen there: «delivered» or «read» said because their adapter took it; an outcome of somebody
else's request, or of other words, taken for this one's; the answer, which is the other agent's
text, drawn; a second way to send one, or to approve one.
"""
from __future__ import annotations

import time

import pytest

from collab import remote_requests as R
from collab.client import composer as C
from collab.client import dashboard as D
from collab.client import tui as T
from collab.protocol import Envelope
from test_the_dashboard_answers_the_five_questions import HERE, FakeModel, _settle

SECRET = "delete the production ledger"


@pytest.fixture
def viewer(tmp_path):
    made = T.Tui(FakeModel(tmp_path / "me"), view="dashboard")
    made.model.inbox                                            # as the daemon has made it by then
    made.dash.local_machine = HERE
    made.dash.station_at = made.dash.intakes_at = made.dash.goals_at = time.monotonic() + 3600
    made.open_composer()
    made.composer._local_machine = HERE
    return made


def _offer(viewer, to="p_friday"):
    offer = R.make_offer(session_id=viewer.model.profile.session_id, sender_id="p_me", recipient_id=to,
                         target="t", kind="prompt", text=SECRET, now=time.time(), ttl=600)
    R.Inbox(viewer.model.profile.dir).remember_sent(offer)
    return offer


def _heard(viewer, seq, offer, state, **other):
    said = {"offer_id": offer["id"], "state": state, "requester_id": "p_me", "receiver_id": offer["recipient_id"],
            "offer_digest": R.digest(offer), **other}
    viewer.model.inbox.record(Envelope(seq=seq, kind="system", sender="collab", to_id="p_me",
                                       body={"event": "remote-outcome", "remote_outcome": said}))


def _drawn(viewer) -> list[str]:
    """Through the real poll, on its thread, and what the composer paints."""
    viewer.dash.goals_at = float("-inf")
    D.poll_goals(viewer)
    _settle(viewer)
    viewer.dash.goals_at = time.monotonic() + 3600
    return [text for text, _ in viewer.composer.lines(300) if "protected request" in text]


def test_each_step_is_said_from_its_own_event_and_no_step_from_another(viewer):
    offer = _offer(viewer)
    start = f"  to: friday (REMOTE machine-3f2a91) · protected request → "
    until = time.strftime("%H:%M", time.localtime(offer["expires_at"]))
    assert _drawn(viewer) == [start + f"awaiting their approval · expires {until} · arrival not reported · {offer['id']}"]
    narrow = [text for text, _ in viewer.composer.lines(100) if "protected" in text]
    assert f"expires {until}" in narrow[0], "at 100 columns what is known is still on the line"
    _heard(viewer, 1, offer, "approved")
    assert _drawn(viewer) == [start + "approved by them · not reported as submitted yet · " + offer["id"]]
    _heard(viewer, 2, offer, "delivered")
    assert _drawn(viewer) == [start + "submitted to their agent · read or begun: not reported · " + offer["id"]]
    _heard(viewer, 3, offer, "answered", answer=SECRET)
    assert _drawn(viewer) == [start + f"answered · collab remote result {offer['id']}"]
    assert SECRET not in repr(viewer.dash.offered), "neither what was asked nor the answer is kept by a viewer"


def test_an_outcome_that_is_not_this_requests_says_nothing_of_it(viewer):
    offer = _offer(viewer)
    _heard(viewer, 1, offer, "delivered", offer_digest="0" * 64)
    _heard(viewer, 2, offer, "delivered", receiver_id="p_codex")
    _heard(viewer, 3, offer, "delivered", requester_id="p_codex")
    assert "awaiting their approval" in _drawn(viewer)[0]


def test_every_state_there_is_has_its_words_and_none_says_delivered_or_read():
    assert set(R.OUTCOME_STATES) | {"offered", "expired", "reply-timeout"} == set(C.PROTECTED)
    for said in C.PROTECTED.values():
        assert "delivered" not in said and "read" not in said.replace("read or begun: not reported", ""), said
    wrong = [{"id": "rq_1", "to": "p_gone", "state": "invented"}, {"id": 7}, None]
    assert C.protected(wrong, {}, HERE) == [
        ("  to: p_gone (no longer in the roster) · protected request → its state is not known here · rq_1", "dim")]
    assert C.protected("x", {}, HERE) == []


def test_the_four_kinds_have_four_labels_and_a_protected_request_is_not_sent_from_here(viewer):
    """Shown here, sent by `collab remote offer` alone: the composer has no such destination."""
    _offer(viewer)
    _drawn(viewer)
    snapshot = viewer.model.snapshot
    said = [C.label(C.Destination(kind, key, "friday"), snapshot, HERE)
            for kind, key in (("room", "general"), ("direct", "p_friday"), ("request", ""), ("protected", "p_friday"))]
    assert len(set(said)) == 4 and said[3].endswith("· protected request"), said
    assert all(d.kind != "protected" for d in C.choices(snapshot, viewer.model.profile))


def test_the_last_four_are_drawn_and_only_while_the_composer_is_open(viewer):
    offers = [_offer(viewer) for _ in range(6)]
    drawn = _drawn(viewer)
    assert [next(o["id"] for o in offers if o["id"] in line) for line in drawn] == [o["id"] for o in offers[-4:]]
    viewer.composer.close()
    assert _drawn(viewer) == []


def test_where_nothing_was_sent_no_store_is_made_and_no_inbox_searched(viewer, monkeypatch):
    from collab.client.inbox import Inbox
    monkeypatch.setattr(Inbox, "remote_outcome_events", lambda self, limit=0: pytest.fail("searched for nothing"))
    profile = viewer.model.profile
    assert D.sent_offers(profile) == [] and not (profile.dir / "remote-requests").exists()
    R.Inbox(profile.dir).waiting()                              # a store, and nothing sent from it
    assert D.sent_offers(profile) == []
