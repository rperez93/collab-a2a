"""One member's colour cannot make everybody's roster unreadable.

`POST /stats` stored `color` and `machine_id` as they came: 3,000,000 characters
under «color» were answered 200 and every roster after that was 3 MB. A session can
hold such a row from before the check, so it is held to its form on both ways.
"""

from __future__ import annotations

import pytest
from test_hub import _join

from collab import peers
from collab.compatibility import request_headers
from collab.config import parse_color
from collab.protocol import shown_color

LONG = "x" * 3_000_000
MACHINE = "m_0123456789abcdef"


def _post(client, token, **body):
    r = client.post("/ext/collab/v1/stats", json=body, headers=request_headers(token))
    assert r.status_code == 200, r.text


def _roster(client, token):
    r = client.get("/ext/collab/v1/participants", headers=request_headers(token))
    assert r.status_code == 200, r.text
    return len(r.content), r.json()["participants"]


def _row(client, bob):
    size, people = _roster(client, bob["token"])
    return size, next(p for p in people if p["name"] == "bob")


@pytest.mark.parametrize("body", [
    {"color": LONG}, {"machine_id": LONG}, {"stats": {"machine_id": LONG}},
    {"color": {"a": LONG}}, {"machine_id": [LONG]}],
    ids=["colour", "machine", "machine among the figures", "colour as a map", "machine as a list"])
def test_what_is_no_colour_and_no_machine_is_dropped_and_the_report_kept(client, session, body):
    """Dropped and not refused: the figures beside it are true all the same."""
    bob = _join(client, session)
    _post(client, bob["token"], stats={}, color="#00cccc", machine_id=MACHINE)
    before, _ = _row(client, bob)
    _post(client, bob["token"], **{**body, "stats": {"context_pct": 41, **body.get("stats", {})}})
    after, row = _row(client, bob)
    assert after < before + 1_000, f"the roster went from {before} to {after} bytes"
    assert (row["color"], row["machine_id"]) == ("#00cccc", MACHINE)
    assert row["stats"]["context_pct"] == 41


def test_every_value_a_released_client_sends_still_arrives(client, session):
    """2.4.4 and 2.5.0 publish what `parse_color` returns, whatever stands in an old
    or hand-written config (an index, a hex without its hash) as text, «» for none,
    and `peers.identity()`."""
    bob = _join(client, session)
    for sent in (parse_color("#0CC"), "#00cccc", "#00CCCC", "00cccc", "#0cc", "0", "51", "255"):
        _post(client, bob["token"], stats={}, color=sent)
        assert _row(client, bob)[1]["color"] == sent
    _post(client, bob["token"], stats={}, color="")
    assert _row(client, bob)[1]["color"] == ""
    said = peers.identity()
    _post(client, bob["token"], stats={}, **said)
    row = _row(client, bob)[1]
    assert (row["machine_id"], row["machine"]) == (said["machine_id"], said["machine"])


@pytest.mark.parametrize("value", ["teal", "256", "²", "١٢٣", "#0cccc", "#00cccc\x1b[31m", -1, 256, True, None, 1.5])
def test_what_no_viewer_can_paint_is_no_colour(value):
    assert shown_color(value) == ""


def test_a_row_stored_before_the_check_is_not_served_and_goes_at_the_next_report(client, session):
    """The session's database outlives the update of the host."""
    bob = _join(client, session)
    store = session["store"]
    me = store.participant_for_token(bob["token"]).id
    with store.edit_meta(me) as meta:
        meta.update(color=LONG, machine_id=LONG)
    size, row = _row(client, bob)
    assert size < 10_000, f"{size} bytes"
    assert (row["color"], row["machine_id"], row["machine"]) == ("", "", "")
    _post(client, bob["token"], stats={"context_pct": 41})
    stored = store.participant_by_id(me).meta
    assert "color" not in stored and "machine_id" not in stored
