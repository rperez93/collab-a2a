"""One chat message's figures cannot make everybody's snapshot unreadable.

They were stored and served whole: 3,000,000 characters under `stats` were answered
200 and made `/snapshot` 3 MB, for everybody, until twenty more messages had come.
A message stored before the check is cut where it is served, its words untouched.
"""

from __future__ import annotations

import json

import pytest
from test_hub import _join

from collab.compatibility import request_headers
from collab.protocol import MESSAGE_STATS_MOST, Envelope, served_stats

EXT = "/ext/collab/v1"
LONG = "x" * 3_000_000
WORDS = "the parser is mended, look at the third case"
#: What `_current_stats` gave the released clients 2.4.4 and 2.5.0 for a status line
#: with a model, a cost, tokens and two windows.
FIGURES = {"model": "claude-opus-5", "cost_usd": 12.34, "context_pct": 41.0, "tokens_in": 184000,
           "tokens_out": 9200, "quotas": {"five_hour": {"used_pct": 42.0, "resets_at": "2026-12-27T20:00:00+00:00"},
                                          "seven_day": {"used_pct": 7.0}}}
OVERSIZE = {"a string": {"zz": LONG}, "a key": {LONG: 1}, "a list": {"zz": [LONG]}, "a map": {"zz": {"a": LONG}},
            # The roster's shape keeps six unknown figures and not how long a number is.
            "a model": {"model": LONG}, "numbers": {f"n{k}": int("9" * 4300) for k in range(6)}}


def _get(client, token, path):
    r = client.get(EXT + path, headers=request_headers(token))
    assert r.status_code == 200, r.text
    return len(r.content), r.json()


def _said(events):
    return next(e for e in events if e.get("text") == WORDS)


def _everywhere(client, token):
    """The message by each route that serves it, and that answer's size."""
    size, shot = _get(client, token, "/snapshot")
    yield "snapshot", size, _said(shot["recent"])
    for path in ("/history", "/replay?since=0"):
        size, page = _get(client, token, path)
        yield path, size, _said(page["events"])


@pytest.mark.parametrize("figures", OVERSIZE.values(), ids=OVERSIZE)
def test_oversize_figures_go_and_the_words_arrive(client, session, figures):
    bob = _join(client, session)
    r = client.post(EXT + "/messages", headers=request_headers(bob["token"]),
                    json={"text": WORDS, "stats": {**figures, "context_pct": 41}})
    assert r.status_code == 200, r.text
    stored = session["store"]._db.execute("SELECT max(length(payload)) FROM events").fetchone()[0]
    assert stored < MESSAGE_STATS_MOST + 1_000, f"{stored} bytes were stored"
    for route, size, said in _everywhere(client, bob["token"]):
        assert size < 60_000, f"{route}: {size} bytes"
        assert len(json.dumps(said.get("stats", {}))) <= MESSAGE_STATS_MOST, route


def test_a_messages_figures_are_kept_in_the_shape_the_roster_keeps_them(client, session):
    bob = _join(client, session)
    r = client.post(EXT + "/messages", headers=request_headers(bob["token"]),
                    json={"text": WORDS, "stats": {**FIGURES, **{f"key{k}": k for k in range(40)}}})
    assert r.status_code == 200, r.text
    said = _said(_get(client, bob["token"], "/snapshot")[1]["recent"])["stats"]
    assert {k: v for k, v in said.items() if not k.startswith("key")} == FIGURES
    assert len(said) == len(FIGURES) + 6


def test_the_figures_a_released_client_sends_arrive_as_they_were(client, session):
    bob = _join(client, session)
    r = client.post(EXT + "/messages", json={"text": WORDS, "stats": FIGURES}, headers=request_headers(bob["token"]))
    assert r.status_code == 200, r.text
    for route, _, said in _everywhere(client, bob["token"]):
        assert said["stats"] == FIGURES, route


@pytest.mark.parametrize("figures", OVERSIZE.values(), ids=OVERSIZE)
def test_a_message_stored_before_the_check_is_served_with_its_words(client, session, figures):
    """The session's database outlives the update of the host."""
    bob = _join(client, session)
    store = session["store"]
    env = store.append(Envelope(kind="chat", text=WORDS, sender="bob", sender_id="p_x"))
    raw = {**env.to_dict(), "stats": {**figures, "context_pct": 41}}
    store._db.execute("UPDATE events SET payload=? WHERE seq=?", (json.dumps(raw), env.seq))
    store._db.commit()
    for route, size, said in _everywhere(client, bob["token"]):
        assert size < 60_000, f"{route}: {size} bytes"
        assert len(json.dumps(said.get("stats", {}))) <= MESSAGE_STATS_MOST, route


def test_what_is_of_honest_size_is_served_as_it_was_stored():
    """Nothing an earlier hub kept is reshaped by the update: only size decides."""
    many = {f"key{k}": k for k in range(40)}
    assert served_stats(many) == many
    kept = served_stats({**FIGURES, "zz": "x" * MESSAGE_STATS_MOST})
    assert kept.pop("zz") == "x" * 64
    assert kept == FIGURES
