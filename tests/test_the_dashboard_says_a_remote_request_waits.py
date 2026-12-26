"""NEEDS YOU names the remote requests waiting for this person's approval (S2.7).

The fault: an offer was shown by `collab remote pending` and nowhere else, so
with no wake armed a person learnt nothing of it until it had expired. What is
drawn is an id and a kind, never the sender's words; and looking must not make
an inbox for a session that was never sent anything.
"""
from __future__ import annotations

import time

import pytest

from collab import remote_requests
from collab.client import dashboard as D
from collab.client import tui as T
from collab.client import panels as P
from test_the_dashboard_answers_the_five_questions import HERE, FakeModel, _settle

SECRET = "delete the production ledger"
NOW = 1_800_000_000.0


def _row(n, **kw):
    return {"id": f"r_{n}", "sender_id": "p_codex", "kind": "goal", "expires_at": NOW + 100 + n, **kw}


def _viewer(tmp_path):
    viewer = T.Tui(FakeModel(tmp_path / "me"), view="dashboard")
    viewer.dash.local_machine = HERE
    viewer.dash.station_at = viewer.dash.intakes_at = viewer.dash.goals_at = time.monotonic() + 3600
    return viewer


def _needs(viewer, now=NOW) -> list[str]:
    return [text for text, _ in P.render("needs_you", D.context(viewer, now=now), 300, 20)]


def _offer(profile, kind="prompt", ttl=600):
    now = time.time()
    offer = remote_requests.make_offer(session_id=profile.session_id, sender_id="p_codex", recipient_id="p_me",
                                       target="t", kind=kind, text=SECRET, now=now, ttl=ttl)
    remote_requests.Inbox(profile.dir).receive(offer, session_id=profile.session_id, sender_id="p_codex",
                                               recipient_id="p_me", now=now, source_seq=1)
    return offer


def test_a_waiting_request_is_named_by_id_and_kind_with_the_command_that_shows_it(tmp_path):
    viewer = _viewer(tmp_path)
    viewer.dash.offers = {"waiting": [_row(1), _row(2, kind="prompt")], "more": 3}
    lines = [line for line in _needs(viewer) if "remote" in line]
    assert lines == ["remote goal r_1 from p_codex waits for your approval · collab remote show r_1",
                     "remote prompt r_2 from p_codex waits for your approval · collab remote show r_2",
                     "3 more remote requests waiting · collab remote pending"]


def test_one_that_has_expired_since_it_was_read_is_not_asked_about(tmp_path):
    viewer = _viewer(tmp_path)
    viewer.dash.offers = {"waiting": [_row(1)], "more": 2}
    assert not any("remote" in line for line in _needs(viewer, now=NOW + 101))


def test_what_a_peer_put_in_an_id_or_a_kind_is_drawn_clean(tmp_path):
    viewer = _viewer(tmp_path)
    viewer.dash.offers = {"waiting": [_row(1, id="r_\x1b[2J\n" + "x" * 400, kind="go\x1b[31mal"), "junk", {"id": 7}]}
    (line,) = [line for line in _needs(viewer) if "remote" in line]
    assert "\x1b" not in line and "\n" not in line and len(line) < 220, line


def test_looking_makes_no_inbox_where_there_is_none(tmp_path):
    """The inbox makes its directory, its file and its tables when it is opened, and takes its
    write lock: every idle viewer would have made one."""
    viewer = _viewer(tmp_path)
    profile = viewer.model.profile
    profile.dir.mkdir(parents=True, exist_ok=True)
    assert D.waiting_offers(profile) == {}
    assert not (profile.dir / "remote-requests").exists()


@pytest.mark.skipif(not hasattr(remote_requests.Inbox, "waiting"),
                    reason="Inbox.waiting comes with the hub lane's S2.7 commit")
def test_a_request_in_the_real_inbox_is_drawn_and_goes_when_it_is_declined(tmp_path):
    """The real store, the real poll on its thread. The words of the offer reach neither the
    viewer's state nor the screen."""
    viewer = _viewer(tmp_path)
    profile = viewer.model.profile
    profile.dir.mkdir(parents=True, exist_ok=True)
    offers = [_offer(profile, kind="goal" if n % 2 else "prompt", ttl=600 + n) for n in range(6)]

    def poll():
        viewer.dash.goals_at = float("-inf")
        D.poll_goals(viewer)
        _settle(viewer)
        viewer.dash.goals_at = time.monotonic() + 3600
        return _needs(viewer, now=time.time())
    drawn = " | ".join(poll())
    assert all(offer["id"] in drawn for offer in offers[:4]) and "2 more remote requests" in drawn, drawn
    held = viewer.dash.offers
    assert SECRET not in drawn and SECRET not in repr(held)
    poll()
    assert viewer.dash.offers is held, "the same answer must not repaint the frame"
    for offer in offers:
        remote_requests.Inbox(profile.dir).decline(offer["id"])
    assert "remote" not in " | ".join(poll()) and viewer.dash.offers == {}
