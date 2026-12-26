"""A goal comes only from a request its requester has answered for (S2.12).

Plan 4.1.1: a request is refined in private between its requester and one
handler; only the requester answers; it becomes READY with a settled brief;
and only a ready revision commits a goal, once. These tests drive the real
operations route and hold every part of that, including the privacy of a
person's words on every route (a marker planted in the request, a question
and an answer) and the duplicate, crossing and stale replies 4.1.1 names.
"""

from __future__ import annotations

import pytest

from collab import orchestration_schema as schema

OPS = "/ext/collab/v1/ops"
MARK_TEXT, MARK_Q, MARK_A = "zqREQUESTmark", "zqQUESTIONmark", "zqANSWERmark"


def _headers(token: str) -> dict[str, str]:
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0",
            "Authorization": f"Bearer {token}"}


def _join(client, session, name: str, offered=1) -> dict:
    hello = {"machine_id": "m_00000000000000aa"}
    if offered:
        hello["orchestration"] = offered
    r = client.post("/ext/collab/v1/join", json={
        "protocol_major": 2, "version": "2.0.0", "invite": session["invite"],
        "name": name, "hello": hello})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture()
def team(client, session):
    session["store"].set_policy("shared", set_by="test")
    return {n: _join(client, session, n) for n in ("ann", "hal", "dave")} | {
        "olde": _join(client, session, "olde", offered=None), "store": session["store"],
        "session": session}


def _op(kind: str, body: dict, **extra) -> dict:
    return {"op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body, **extra}


def _send(client, who, op):
    return client.post(OPS, headers=_headers(who["token"]), json=op)


def _ok(response) -> dict:
    assert response.status_code == 200, response.text
    return response.json()["operation"]


def _ready_intake(client, team, *, objective="fix the q3 report", acceptance=("q3 totals unchanged",)):
    """ann asks; hal claims, asks one question; ann answers; hal marks it ready."""
    ann, hal = team["ann"], team["hal"]
    made = _ok(_send(client, ann, _op("intake.create", {"text": f"please {MARK_TEXT}"})))
    ref = {"id": made["intake_id"], "revision": 1}
    _ok(_send(client, hal, _op("intake.claim", {"intake": ref})))
    _ok(_send(client, hal, _op("intake.clarify", {"intake": ref, "question_id": "q1",
                                                  "question": f"which repo? {MARK_Q}"})))
    _ok(_send(client, ann, _op("intake.respond", {"intake": ref, "question_id": "q1",
                                                  "answer": f"billing-api {MARK_A}"})))
    _ok(_send(client, hal, _op("intake.ready", {"intake": ref, "objective": objective,
                                                "acceptance": list(acceptance)})))
    return ref


def _goal(ref, objective="fix the q3 report", acceptance=("q3 totals unchanged",)):
    return _op("goal.set", {"objective": objective, "acceptance": list(acceptance)}, intake=ref)


# --- the lifecycle ------------------------------------------------------------

def test_a_ready_intake_commits_one_goal_and_only_one(client, team):
    ref = _ready_intake(client, team)
    first = _ok(_send(client, team["hal"], _goal(ref)))
    assert first["result"] == "committed"
    again = _send(client, team["hal"], _goal(ref))
    assert again.status_code == 409 and again.json()["detail"]["code"] in (
        "intake_used", "intake_not_ready")
    seen = client.get(f"/ext/collab/v1/intakes/{ref['id']}", headers=_headers(team["ann"]["token"]))
    assert seen.json()["intake"]["state"] == "committed"


def test_a_goal_without_a_ready_intake_is_refused(client, team):
    """The flip: a committed goal needs its intake now."""
    bare = _send(client, team["hal"], _op("goal.set", {"objective": "just do it"}))
    assert bare.status_code == 403 and bare.json()["detail"]["code"] == "no_ready_intake"
    assert "intake.create" in bare.json()["detail"]["detail"], "the refusal says what to do"
    made = _ok(_send(client, team["ann"], _op("intake.create", {"text": "x"})))
    ref = {"id": made["intake_id"], "revision": 1}
    _ok(_send(client, team["hal"], _op("intake.claim", {"intake": ref})))
    unready = _send(client, team["hal"], _goal(ref))
    assert unready.status_code == 409 and unready.json()["detail"]["code"] == "intake_not_ready"


def test_a_request_of_somebody_removed_becomes_no_goal(client, team):
    """Review R13b-2: settled, then its requester removed, then committed."""
    ref = _ready_intake(client, team)
    team["store"].revoke(team["ann"]["id"])
    r = _send(client, team["hal"], _goal(ref))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "requester_gone", r.text
    seen = client.get(f"/ext/collab/v1/intakes/{ref['id']}", headers=_headers(team["hal"]["token"])).json()["intake"]
    assert seen["state"] == "ready" and not seen["goal_id"], "and nothing was used up"
    assert client.get("/ext/collab/v1/goals", headers=_headers(team["hal"]["token"])).json()["goals"] == []


def test_a_goal_carries_the_brief_its_intake_settled(client, team):
    ref = _ready_intake(client, team)
    rewritten = _send(client, team["hal"], _goal(ref, objective="something else entirely"))
    assert rewritten.status_code == 409 and rewritten.json()["detail"]["code"] == "intake_mismatch"


def test_ready_waits_for_every_open_question(client, team):
    ann, hal = team["ann"], team["hal"]
    ref = {"id": _ok(_send(client, ann, _op("intake.create", {"text": "x"})))["intake_id"],
           "revision": 1}
    _ok(_send(client, hal, _op("intake.claim", {"intake": ref})))
    _ok(_send(client, hal, _op("intake.clarify", {"intake": ref, "question_id": "q1",
                                                  "question": "a?"})))
    early = _send(client, hal, _op("intake.ready", {"intake": ref, "objective": "o",
                                                    "acceptance": ["a"]}))
    assert early.status_code == 409 and early.json()["detail"]["code"] == "questions_open"


# --- who may do what -------------------------------------------------------------

def test_only_the_requester_answers_not_even_someone_wearing_their_name(client, team):
    """4.1.1: a peer's guess cannot answer for the requester. Compared by
    participant id, so a participant who renames itself to the requester's
    name answers nothing."""
    ann, hal, dave = team["ann"], team["hal"], team["dave"]
    ref = {"id": _ok(_send(client, ann, _op("intake.create", {"text": "x"})))["intake_id"],
           "revision": 1}
    _ok(_send(client, hal, _op("intake.claim", {"intake": ref})))
    _ok(_send(client, hal, _op("intake.clarify", {"intake": ref, "question_id": "q1",
                                                  "question": "?"})))
    by_handler = _send(client, hal, _op("intake.respond", {"intake": ref, "question_id": "q1",
                                                           "answer": "my guess"}))
    assert by_handler.status_code == 403 and by_handler.json()["detail"]["code"] == "not_requester"
    client.post("/ext/collab/v1/rename", headers=_headers(ann["token"]), json={"name": "annie"})
    client.post("/ext/collab/v1/rename", headers=_headers(dave["token"]), json={"name": "ann"})
    impostor = _send(client, dave, _op("intake.respond", {"intake": ref, "question_id": "q1",
                                                          "answer": "x"}))
    assert impostor.status_code == 404, "an outsider learns nothing, not even that it exists"


def test_one_handler_claims_it(client, team):
    ann, hal, dave = team["ann"], team["hal"], team["dave"]
    ref = {"id": _ok(_send(client, ann, _op("intake.create", {"text": "x"})))["intake_id"],
           "revision": 1}
    _ok(_send(client, hal, _op("intake.claim", {"intake": ref})))
    second = _send(client, dave, _op("intake.claim", {"intake": ref}))
    # Somebody else's request now: the same answer as no request at all — a
    # refusal tells an outsider nothing of its claim (review H15).
    assert second.status_code == 404 and second.json()["detail"]["code"] == "unknown_intake"
    again = _send(client, hal, _op("intake.claim", {"intake": ref}))
    assert again.status_code == 200, "its handler claiming twice is one claim"


def test_duplicate_crossing_and_stale_replies(client, team):
    """A reply relayed twice is the first answer, not a change; a reply to an
    older revision is refused."""
    ann, hal = team["ann"], team["hal"]
    ref = {"id": _ok(_send(client, ann, _op("intake.create", {"text": "x"})))["intake_id"],
           "revision": 1}
    _ok(_send(client, hal, _op("intake.claim", {"intake": ref})))
    _ok(_send(client, hal, _op("intake.clarify", {"intake": ref, "question_id": "q1",
                                                  "question": "?"})))
    first = _ok(_send(client, ann, _op("intake.respond", {"intake": ref, "question_id": "q1",
                                                          "answer": "first"})))
    second = _ok(_send(client, ann, _op("intake.respond", {"intake": ref, "question_id": "q1",
                                                           "answer": "second"})))
    assert first["result"] == "answered" and second["result"] == "already_answered"
    revised = _ok(_send(client, ann, _op("intake.create", {"text": "changed my mind",
                                                           "supersedes": ref})))
    assert revised["revision"] == 2
    stale = _send(client, ann, _op("intake.respond", {"intake": ref, "question_id": "q1",
                                                      "answer": "late"}))
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "stale_revision"


def test_a_cancelled_request_does_not_revive(client, team):
    ann = team["ann"]
    ref = {"id": _ok(_send(client, ann, _op("intake.create", {"text": "x"})))["intake_id"],
           "revision": 1}
    _ok(_send(client, ann, _op("intake.cancel", {"intake": ref})))
    revive = _send(client, ann, _op("intake.create", {"text": "again", "supersedes": ref}))
    assert revive.status_code == 409 and revive.json()["detail"]["code"] == "intake_cancelled"
    claim = _send(client, team["hal"], _op("intake.claim", {"intake": ref}))
    assert claim.status_code == 404, "an outsider learns nothing of a cancelled request"
    own = _send(client, ann, _op("intake.claim", {"intake": ref}))
    assert own.status_code == 409 and own.json()["detail"]["code"] == "intake_cancelled"


def test_a_legacy_session_takes_no_request(client, session):
    ann = _join(client, session, "ann")
    r = _send(client, ann, _op("intake.create", {"text": "x"}))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "legacy_session"


# --- privacy: a person's words on every route ---------------------------------------

GET_ROUTES = ["/ext/collab/v1/history", "/ext/collab/v1/replay?after=0", "/ext/collab/v1/snapshot",
              "/ext/collab/v1/ops/feed?after=0", "/ext/collab/v1/intakes", "/ext/collab/v1/tasks",
              "/ext/collab/v1/participants"]


def test_the_words_reach_the_two_parties_and_nobody_else(client, team):
    ref = _ready_intake(client, team)
    hub = team["session"]["app"].state.hub
    for who, sees in (("ann", True), ("hal", True), ("dave", False), ("olde", False)):
        token = team[who]["token"]
        said = "".join(client.get(route, headers=_headers(token)).text for route in GET_ROUTES)
        said += client.get(f"/ext/collab/v1/intakes/{ref['id']}", headers=_headers(token)).text
        for marker in (MARK_TEXT, MARK_Q, MARK_A):
            assert (marker in said) is sees, (who, marker)


def test_an_unclaimed_team_request_is_listed_without_its_words(client, team):
    made = _ok(_send(client, team["ann"], _op("intake.create", {"text": f"secret {MARK_TEXT}"})))
    listed = client.get("/ext/collab/v1/intakes", headers=_headers(team["dave"]["token"])).json()
    assert [i["id"] for i in listed["intakes"]] == [made["intake_id"]]
    assert MARK_TEXT not in str(listed)
    assert client.get("/ext/collab/v1/intakes", headers=_headers(team["olde"]["token"])).json() \
        == {"intakes": []}


def test_no_intake_words_reach_a_trace(client, team, tmp_path, monkeypatch):
    import time
    from collab import diagnostics
    monkeypatch.setattr(diagnostics, "tracing_enabled", lambda: True)
    diagnostics._record_read = (False, -1e9)
    record_dir = tmp_path / "trace"
    try:
        diagnostics.begin(record_dir, "hub")
        _ready_intake(client, team)
        time.sleep(0.5)
        diagnostics.flush()
        written = str(list(diagnostics.records(record_dir)))
    finally:
        diagnostics.flush()
        diagnostics._root, diagnostics._proc = None, ""
    assert "op.recorded" in written
    for marker in (MARK_TEXT, MARK_Q, MARK_A):
        assert marker not in written



def test_a_launch_may_name_only_a_goal_that_came_from_a_request(client, team, monkeypatch):
    from collab.server import policy
    ref = _ready_intake(client, team)
    agreed = _ok(_send(client, team["hal"], _goal(ref)))["goal_id"]
    launch = lambda goal_id: _send(client, team["hal"], _op(
        "launch.request", {"agent_kind": "codex", "brief": "go", "goal_id": goal_id}))
    assert launch(agreed).status_code == 200
    with monkeypatch.context() as m:
        m.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
        loose = _ok(_send(client, team["hal"], _op("goal.set", {"objective": "unasked"},
                                                   target={"participant": team["hal"]["id"]})))["goal_id"]
    refused = launch(loose)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "goal_without_intake"
    assert launch("g_nothere").status_code == 404


def test_a_goal_set_before_the_flip_stays_but_is_revised_only_from_a_request(client, team, monkeypatch):
    from collab.server import policy
    with monkeypatch.context() as m:
        m.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
        old = _ok(_send(client, team["hal"], _op("goal.set", {"objective": "from before"})))
    revise = _send(client, team["hal"], _op("goal.revise", {"goal_id": old["goal_id"],
                                                            "objective": "changed"},
                                            expected_revision=1))
    assert revise.status_code == 403 and revise.json()["detail"]["code"] == "no_ready_intake"
    cancel = _send(client, team["hal"], _op("goal.cancel", {"goal_id": old["goal_id"]},
                                            expected_revision=1))
    assert cancel.status_code == 200, "it stays, and can still be ended"


def test_the_event_that_creates_an_intake_names_it(client, team):
    """The hub mints the id when the client sends none; an event that did not
    carry it left its two readers unable to tie the create to what followed."""
    made = _ok(_send(client, team["ann"], _op("intake.create", {"text": "x"},
                                              target={"participant": team["hal"]["id"]})))
    events = client.get("/ext/collab/v1/history?limit=500",
                        headers=_headers(team["hal"]["token"])).json()["events"]
    created = [e for e in events if (e.get("body") or {}).get("op", {}).get("kind") == "intake.create"]
    assert created and created[-1]["body"]["outcome"]["intake_id"] == made["intake_id"]
