"""A request's words reach only its parties — on every path (review C13).

`collab intake new "…" --to hal` addresses the request to hal before hal has
claimed it, and hal may never claim it. `GET /intakes/{id}` refused hal the
words (404) while hal's /replay, /ops/feed, history and live feed carried
them whole in the op event, and `collab listen --json` printed them. One rule
now, every path: the create event says that a request exists, from whom and
for whom — never its text (`text_withheld`); the words are served by
`GET /intakes/{id}` to the requester and, once it has claimed, the handler.
"""

from __future__ import annotations

import json
import threading
import time

import httpx
import pytest

from collab import orchestration_schema as schema

WORDS = "zqPRIVATEwordsMARK"


def _h(token):
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0", "Authorization": f"Bearer {token}"}


def _join(http, session, name):
    r = http.post("/ext/collab/v1/join", json={
        "protocol_major": 2, "version": "2.0.0", "invite": session["invite"], "name": name,
        "hello": {"machine_id": "m_00000000000000aa", "orchestration": 1}})
    assert r.status_code == 200, r.text
    return r.json()


def _op(kind, body, **extra):
    return {"op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body, **extra}


def _readers(http, who) -> dict[str, str]:
    """Everything `who` can read about operations, raw, by path."""
    return {path: http.get(path, headers=_h(who["token"])).text
            for path in ("/ext/collab/v1/replay?after=0", "/ext/collab/v1/ops/feed?after=0",
                         "/ext/collab/v1/history", "/ext/collab/v1/memory/timeline",
                         "/ext/collab/v1/snapshot")}


@pytest.fixture()
def world(live_server):
    live_server["store"].set_policy("shared", set_by="test")
    http = httpx.Client(base_url=live_server["base"], timeout=10)
    people = {n: _join(http, live_server, n) for n in ("ann", "hal", "cal")}
    yield http, people, live_server
    http.close()


def test_the_named_candidate_reads_no_words_before_claiming_on_any_path(world):
    http, people, _ = world
    ann, hal, cal = people["ann"], people["hal"], people["cal"]
    heard: list[str] = []
    ready = threading.Event()

    def listen():
        with httpx.stream("GET", http.base_url.join("/ext/collab/v1/events?since=0"),
                          headers=_h(hal["token"]), timeout=10) as stream:
            ready.set()
            began = time.monotonic()
            for line in stream.iter_lines():
                heard.append(line)
                if time.monotonic() - began > 2:
                    break
    t = threading.Thread(target=listen, daemon=True)
    t.start()
    ready.wait(5)
    time.sleep(0.3)
    made = http.post("/ext/collab/v1/ops", headers=_h(ann["token"]), json=_op(
        "intake.create", {"text": f"please {WORDS}"}, target={"participant": hal["id"]})).json()
    intake_id = made["operation"]["intake_id"]
    t.join(5)
    paths = _readers(http, hal) | {"live feed": "\n".join(heard)}
    assert any(intake_id in text for text in paths.values()), "hal does hear that it exists"
    for path, text in paths.items():
        assert WORDS not in text, f"{path} carried the words to an unclaimed candidate"
    page = http.get(f"/ext/collab/v1/intakes/{intake_id}", headers=_h(hal["token"]))
    assert page.status_code == 404
    # After the claim the words are served — by the page, and only the page.
    http.post("/ext/collab/v1/ops", headers=_h(hal["token"]), json=_op(
        "intake.claim", {"intake": {"id": intake_id, "revision": 1}}))
    page = http.get(f"/ext/collab/v1/intakes/{intake_id}", headers=_h(hal["token"]))
    assert page.status_code == 200 and WORDS in page.json()["intake"]["text"]
    for path, text in _readers(http, hal).items():
        assert WORDS not in text, path
    # And never to a third participant, by any path.
    for path, text in _readers(http, cal).items():
        assert WORDS not in text, path
    assert http.get(f"/ext/collab/v1/intakes/{intake_id}", headers=_h(cal["token"])).status_code == 404


def test_the_event_says_whose_request_it_is_and_that_its_words_are_withheld(world):
    http, people, _ = world
    http.post("/ext/collab/v1/ops", headers=_h(people["ann"]["token"]), json=_op(
        "intake.create", {"text": f"please {WORDS}"}, target={"participant": people["hal"]["id"]}))
    feed = http.get("/ext/collab/v1/ops/feed?after=0", headers=_h(people["hal"]["token"])).json()
    create = [o for o in feed["operations"] if json.dumps(o).find("intake.create") >= 0][0]
    text = json.dumps(create)
    assert "text_withheld" in text and people["ann"]["id"] in text and WORDS not in text


def test_a_retry_of_the_create_is_still_its_recorded_answer(world):
    """The ledger keeps the op as sent, so the retry's digest still matches."""
    http, people, _ = world
    op = _op("intake.create", {"text": f"please {WORDS}"}, target={"participant": people["hal"]["id"]})
    first = http.post("/ext/collab/v1/ops", headers=_h(people["ann"]["token"]), json=op).json()
    again = http.post("/ext/collab/v1/ops", headers=_h(people["ann"]["token"]), json=op).json()
    assert again["replayed"] is True and again["operation"] == first["operation"]
