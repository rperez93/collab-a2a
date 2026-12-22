"""R3.1 and R3.2, the client half: what a pass found reaches the hub, once, from the reviewer it confirmed.

Whole daemons against a real hub on loopback, the interval shortened as in
test_the_daemon_reviews_without_a_model, whose fixture this uses. The promise
in test_every_participant_has_one_reviewer – «coverage restored within two
intervals after a reviewer stops» – is held here.
"""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from collab import peers, runtime_settings
from collab.client import daemon as d, light_http, operations, review_sender
from collab.client.hub_client import HubClient, HubError, OpRefused
from collab.client.review_loop import About, Finding, Findings
from collab.client.review_sender import ReviewSender
from test_the_daemon_reviews_without_a_model import _quiet_for, every  # noqa: F401  (fixture)
from whole_daemon import World, until


@pytest.fixture
def world(live_server, tmp_path, every, monkeypatch):
    monkeypatch.setattr(d.Daemon, "REVIEW_SENDS_EVERY", 0.0)
    monkeypatch.setattr(review_sender, "SENDS_PER_MINUTE", 1000)
    return World(live_server, tmp_path / "cal")


def _ops(world, *kinds):
    """The operations of these kinds in the log: (issuer, body, outcome)."""
    with world.store._lock:
        rows = world.store._db.execute("SELECT payload FROM events WHERE kind='op' ORDER BY seq").fetchall()
    bodies = [json.loads(r[0]).get("body") or {} for r in rows]
    return [(b["issuer"], b["op"]["body"], b["outcome"]) for b in bodies
            if (b.get("op") or {}).get("kind") in kinds]


def _reviewer(world, who):
    with world.store._lock:
        row = world.store._db.execute("SELECT reviewer_id FROM review_assignments WHERE subject=?",
                                      (world.people[who].id,)).fetchone()
    return row[0] if row else None


def _passes(daemon, more):
    target = daemon._review.passes + more
    until(lambda: daemon._review.passes >= target, f"{more} more passes")


def test_a_stall_is_told_once_though_every_pass_finds_it_and_a_restart_too(world):
    cal, goals = world.people["cal"].id, []

    def meanwhile(daemon):
        goals.append(world.goal("one"))
        until(lambda: _reviewer(world, "cal") == cal, "the reviewer confirmed")
        _quiet_for(world, goals[0], 3600)
        until(lambda: _ops(world, "review.finding"), "the finding told", 20)
        _passes(daemon, 5)

    world.run(meanwhile)
    with HubClient(world.live["base"], "hal-token") as hub:
        evidence = hub.goal(goals[0])["evidence_seq"]
    [(issuer, body, outcome)] = _ops(world, "review.finding")
    assert issuer == cal and outcome["result"] == "recorded"
    assert (body["subject"], body["subject_kind"], body["condition"], body["evidence_revision"]) == (
        goals[0], "goal", "no_evidence", evidence)
    submitted = []
    real = HubClient.submit_op
    try:
        HubClient.submit_op = lambda self, op: submitted.append(op["kind"]) or real(self, op)
        world.run(lambda daemon: (until(lambda: daemon._review is not None and daemon._review.passes > 3,
                                        "passes after a restart")))
    finally:
        HubClient.submit_op = real
    assert "review.finding" not in submitted, "sent again for the hub to coalesce"


def test_a_daemon_that_lost_its_file_says_nothing_the_hub_already_holds(world, monkeypatch):
    """Its confirmations live in memory and its findings in one file. Without the
    hub's own list a start claimed everybody again, and told everything again."""
    def meanwhile(daemon):
        goal = world.goal("one")
        _quiet_for(world, goal, 3600)
        until(lambda: _ops(world, "review.finding"), "the finding told", 20)
        until(lambda: not daemon._review_sender.due(), "nothing left to hear of")

    world.run(meanwhile)
    (world.profile.dir / review_sender.FILE).unlink()
    submitted, real = [], HubClient.submit_op
    monkeypatch.setattr(HubClient, "submit_op", lambda self, op: submitted.append(op["kind"]) or real(self, op))

    def again(daemon):
        until(lambda: daemon._review.last and daemon._review.last.findings, "the stall found again")
        _passes(daemon, 3)
        until(lambda: not daemon._review_sender.due(), "nothing left to say")
        assert daemon._review_sender._confirmed == daemon._review.mine != frozenset()

    world.run(again)
    assert not {"review.assign", "review.finding"} & set(submitted), submitted


def test_a_session_with_nothing_to_say_is_asked_nothing(world, monkeypatch):
    """Everybody confirmed, nothing found: ten passes, no operation, no round."""
    def meanwhile(daemon):
        world.goal("one")
        until(lambda: daemon._review.mine and daemon._review_sender._confirmed == daemon._review.mine,
              "everybody confirmed")
        until(lambda: not daemon._review_sender.due(), "nothing left to hear of")
        rounds, sent = [], []
        monkeypatch.setattr(ReviewSender, "round", lambda self, now: rounds.append(1) or (False, []))
        monkeypatch.setattr(operations, "submit", lambda *a: sent.append(a))
        _passes(daemon, 10)
        assert rounds == [] and sent == []

    world.run(meanwhile)


def test_a_reviewer_that_stops_is_replaced_within_two_intervals(world, tmp_path, every, monkeypatch):
    """Three on one machine: bob, whose daemon does not review – there is none –
    and two that do. The one the rule picks for bob stops; the other takes bob
    over, confirmed, within two of its intervals and what the hub gives a
    dropped feed. Measured, at an interval of 3 s: 4.2 s after it was gone."""
    from collab.server import hub
    monkeypatch.setattr(hub, "FEED_GRACE_SECONDS", 1.0)
    real = runtime_settings.get
    monkeypatch.setattr(runtime_settings, "get",
                        lambda name: 0.3 if name == "participant_refresh_interval" else real(name))
    every(3.0)
    here = {"machine_id": peers.machine_id()}
    world.member("bob", tmp_path / "bob", **here)
    profiles = [world.member(name, tmp_path / name, **here) for name in ("dee", "eve")]
    took = []

    def meanwhile(daemons):
        ids = {world.people[name].id: name for name in daemons}
        until(lambda: _reviewer(world, "bob") in ids, "bob reviewed", 30)
        first = ids[_reviewer(world, "bob")]
        second = next(name for name in daemons if name != first)
        time.sleep(2)
        assert ids[_reviewer(world, "bob")] == first, "it does not wander between the two"
        world.leave(daemons[first])
        until(lambda: daemons[first].state == "stopped", "it to stop", 10)
        gone = time.monotonic()
        until(lambda: ids[_reviewer(world, "bob")] == second, "bob taken over", 30)
        took.append(time.monotonic() - gone)

    world.run_all(profiles, meanwhile)
    print(f"\ntaken over in {took[0]:.1f} s")
    assert took[0] < 2 * 3.0 + 1.0


def test_a_goal_nobody_holds_is_told_by_one_of_two_reviewers(world, tmp_path):
    here = {"machine_id": peers.machine_id()}
    profiles = [world.member(name, tmp_path / name, **here) for name in ("dee", "eve")]

    def meanwhile(daemons):
        goal = world.goal("one")
        world.op("cal", "goal.release", {"goal_id": goal, "revision": 1})
        until(lambda: _ops(world, "review.finding"), "the finding told", 20)
        for daemon in daemons.values():
            _passes(daemon, 4)
        told = _ops(world, "review.finding")
        assert [(b["subject"], b["condition"]) for _, b, _ in told] == [(goal, "goal_unheld")]

    world.run_all(profiles, meanwhile)


def test_the_goal_of_a_removed_holder_is_told_by_one_of_three_reviewers(world, tmp_path, monkeypatch):
    """Its assignment stands, and nobody reviews somebody who is not there: each
    reviewer left the goal to another. The finding waits for no confirmation
    either, since nobody can be confirmed for the holder."""
    real = runtime_settings.get
    monkeypatch.setattr(runtime_settings, "get",
                        lambda name: 0.3 if name == "participant_refresh_interval" else real(name))
    here = {"machine_id": peers.machine_id()}
    profiles = [world.member(name, tmp_path / name, **here) for name in ("dee", "eve", "fay")]
    goal, cal = world.goal("one"), world.people["cal"].id

    def meanwhile(daemons):
        until(lambda: all(goal in dm._review.holders for dm in daemons.values()), "the goal read as held")
        for daemon in daemons.values():
            _passes(daemon, 2)
        assert _ops(world, "review.finding") == [], "held a moment ago, and nothing wrong with it"
        assert world.store.revoke(cal)
        until(lambda: _ops(world, "review.finding", "recovery.attempt"), "the finding told", 30)
        until(lambda: all(cal in dm._review._removed for dm in daemons.values()), "its removal known to all")
        for daemon in daemons.values():
            _passes(daemon, 5)
        assert [(b["subject"], b["condition"], o["result"])
                for _, b, o in _ops(world, "review.finding", "recovery.attempt")] == [
                    (goal, "goal_unheld", "recorded")]
        told = [name for name, dm in daemons.items() if dm._review_sender._answers]
        assert len(told) == 1, "the hub coalesces the others' word and writes no event of it"

    world.run_all(profiles, meanwhile, 90)


def test_a_finding_the_hub_did_not_answer_is_the_same_operation_later(world, monkeypatch):
    """Recorded with the answer lost, then sent again: one id, one event."""
    ids, real, lost = [], HubClient.submit_op, []

    def submit(self, op):
        answer = real(self, op)
        if op["kind"] == "review.finding":
            ids.append(op["op_id"])
            if not lost:
                lost.append(1)
                raise HubError("the answer was lost")
        return answer

    monkeypatch.setattr(HubClient, "submit_op", submit)

    def meanwhile(daemon):
        goal = world.goal("one")
        _quiet_for(world, goal, 3600)
        until(lambda: len(ids) >= 2, "sent again", 30)
        until(lambda: "recorded" in daemon._review_sender._answers.values(), "its answer heard", 20)
        _passes(daemon, 3)

    world.run(meanwhile, 90)
    assert len(set(ids)) == 1 and len(_ops(world, "review.finding")) == 1


def test_evidence_that_moved_meanwhile_is_read_again_and_told_by_its_new_number(world, monkeypatch):
    """The hub takes exactly the goal's own number; ours was one event behind."""
    real, refused = HubClient.submit_op, []

    def submit(self, op):
        if op["kind"] == "review.finding" and not refused:
            refused.append(op["body"]["evidence_revision"])
            raise OpRefused(409, "stale_evidence", "it has moved")
        return real(self, op)

    monkeypatch.setattr(HubClient, "submit_op", submit)

    def meanwhile(daemon):
        goal = world.goal("one")
        _quiet_for(world, goal, 3600)
        until(lambda: refused, "the refusal", 30)
        world.op("cal", "goal.progress", {"goal_id": goal, "revision": 1, "stage": "working", "evidence": [
            {"id": "e1", "kind": "commit", "sha": "abc1234"}]})
        _quiet_for(world, goal, 3600)
        until(lambda: _ops(world, "review.finding"), "told by the new number", 30)

    world.run(meanwhile, 90)
    [(_, body, _)] = _ops(world, "review.finding")
    assert body["evidence_revision"] > refused[0]


# -- piece by piece --------------------------------------------------------------------

@pytest.fixture
def sender(tmp_path, monkeypatch):
    """`sender.hub` answers: op → an outcome as `operations.submit` gives it."""
    from collab.config import SessionProfile
    profile = SessionProfile(session_id="s_r", url="http://127.0.0.1:1", name="ann", host_name="h",
                             token="t", home=str(tmp_path / "ann"), participant_id="p_ann")
    profile.save(make_current=False)
    made = ReviewSender("p_ann", profile)
    made.ops, made.clock = [], [0.0]
    made.hub = lambda op: {"state": "recorded", "operation": {"result": "assigned", "handler": "p_ann"}}

    def submit(prof, op):
        made.ops.append(op)
        outcome = made.hub(op)
        if outcome["state"] == "queued":
            operations.Outbox(prof.dir).enqueue(op)
        return outcome

    monkeypatch.setattr(operations, "submit", submit)
    made.listed, made.reads = {}, []

    def get_json(prof, path, *, maximum):
        made.reads.append(path)
        if isinstance(made.listed, Exception):
            raise made.listed
        return made.listed

    monkeypatch.setattr(light_http, "get_json", get_json)
    return made


def _finding(subject="g_1", evidence=7, kind="goal", condition="no_evidence"):
    return Finding("review.finding", subject, kind, condition, evidence, "local")


def _take(sender, *findings, mine=("p_bob",), holders=None, picture="one"):
    sender.take(Findings(tuple(findings)), mine=frozenset(mine), generation=3, picture=picture,
                holders={"g_1": "p_bob"} if holders is None else holders)


def _round(sender):
    before = len(sender.ops)
    answer = sender.round(lambda: sender.clock[0])
    return [(op["kind"], op["body"]["subject"]) for op in sender.ops[before:]], answer


def test_nothing_is_said_about_a_goal_before_its_holders_reviewer_is_confirmed(sender):
    sender.hub = lambda op: {"state": "queued", "reason": "no_answer"}
    _take(sender, _finding(), _finding("standup", kind="thread", condition="debate_repeated"))
    # The thread has no reviewer the hub could confirm, and does not wait for one.
    assert _round(sender)[0] == [("review.assign", "p_bob"), ("review.finding", "standup")]
    assert _round(sender)[0] == []


@pytest.mark.parametrize("code", review_sender.ROSTER_MOVED)
def test_a_claim_refused_is_made_again_only_on_another_picture(sender, code):
    """Not a retry: what it was computed from is what the hub says is wrong."""
    sender.hub = lambda op: {"state": "refused", "status": 409, "code": code}
    _take(sender, _finding())
    assert _round(sender) == ([("review.assign", "p_bob")], (True, []))
    _take(sender, _finding())
    assert not sender.due() and _round(sender) == ([], (False, []))
    sender.hub = lambda op: {"state": "recorded", "operation": {"handler": "p_ann"}}
    _take(sender, _finding(), picture="two")
    assert _round(sender)[0] == [("review.assign", "p_bob"), ("review.finding", "g_1")]


def test_a_claim_refused_on_what_we_cannot_see_is_not_given_up_for_good(sender):
    sender.hub = lambda op: {"state": "refused", "status": 409, "code": "uncovered"}
    claims = 0
    for _ in range(3 * review_sender.FORGIVE_AFTER):
        _take(sender)
        claims += len(_round(sender)[0])
        sender.clock[0] += 60
    assert claims == 4


def test_somebody_else_confirmed_for_ours_ends_our_word_on_it(sender):
    _take(sender)
    _round(sender)
    other = SimpleNamespace(body={"op": {"kind": "review.assign", "body": {"subject": "p_bob"}},
                                  "outcome": {"result": "assigned", "handler": "p_cal"}})
    sender.note(other)
    _take(sender, _finding())
    assert _round(sender)[0] == [("review.assign", "p_bob"), ("review.finding", "g_1")]


def _assigned(reviewer="p_ann", counts=True):
    return {"subject": "p_bob", "reviewer": reviewer, "counts": counts}


def _issue(**extra):
    return {"issue": "finding", "subject_kind": "goal", "subject": "g_1", "condition": "no_evidence",
            "evidence_revision": 7, "about": "p_bob", "handler": "p_cal", **extra}


@pytest.mark.parametrize("held, said", [
    ({"assignments": [_assigned()]}, ["review.finding"]),
    ({"assignments": [_assigned(counts=False)]}, ["review.assign", "review.finding"]),
    ({"assignments": [_assigned("p_cal")]}, ["review.assign", "review.finding"]),
    ({"assignments": [_assigned()], "issues": [_issue()]}, []),
    ({"assignments": [_assigned()], "issues": [_issue(handler="p_ann")]}, []),
    # What it said of itself, another number, another family: none is our word.
    ({"assignments": [_assigned()], "issues": [_issue(handler="p_bob")]}, ["review.finding"]),
    ({"assignments": [_assigned()], "issues": [_issue(evidence_revision=6)]}, ["review.finding"]),
    ({"assignments": [_assigned()], "issues": [_issue(issue="recovery")]}, ["review.finding"]),
    ({"assignments": [3, {}], "issues": "no"}, ["review.assign", "review.finding"]),
    ([], ["review.assign", "review.finding"]),
    (light_http.LightError("no answer"), ["review.assign", "review.finding"])])
def test_what_the_hub_already_holds_is_not_said_again(sender, held, said):
    sender.listed = held
    _take(sender, _finding())
    assert [kind for kind, _ in _round(sender)[0]] == said
    assert not sender.due()


def test_the_hubs_list_is_read_once_a_pass_and_only_with_something_to_say(sender):
    sender.hub = lambda op: {"state": "queued"}
    _take(sender, _finding())
    for _ in range(3):
        _round(sender)
    assert len(sender.reads) == 1
    _take(sender, _finding())
    _round(sender)
    assert len(sender.reads) == 1, "the claim is on its way, and the finding waits for it"
    sender._confirmed.add("p_bob")
    _round(sender)
    assert len(sender.reads) == 2
    _take(sender)
    _round(sender)
    assert len(sender.reads) == 2, "told, and nothing else to say"


def test_a_finding_that_is_no_longer_so_is_not_told_late(sender):
    """It waited for the claim; the goal moved meanwhile. A thread's stays: the
    thread is not read again to find it a second time."""
    sender.hub = lambda op: {"state": "queued"}
    _take(sender, _finding())
    _round(sender)
    _take(sender)
    sender.hub = lambda op: {"state": "recorded", "operation": {"handler": "p_ann"}}
    sender._claims.clear()
    assert _round(sender)[0] == [("review.assign", "p_bob")]


def test_a_minutes_share_is_kept_to_and_the_rest_goes_after_it(sender):
    """The person's own requests come out of the same count at the hub."""
    threads = [_finding(f"t{n}", kind="thread", condition="debate_repeated") for n in range(20)]
    _take(sender, *threads)
    assert len(_round(sender)[0]) == review_sender.SENDS_PER_MINUTE
    _take(sender)
    assert _round(sender)[0] == []
    sender.clock[0] = 61.0
    assert len(_round(sender)[0]) == review_sender.SENDS_PER_MINUTE


def test_a_threads_finding_that_expired_with_the_hub_away_is_sent_again(sender):
    """Its thread is not read a second time to find it."""
    sender.hub = lambda op: {"state": "queued"}
    _take(sender, _finding("standup", kind="thread", condition="debate_repeated"), mine=())
    assert _round(sender)[0] == [("review.finding", "standup")]
    operations.Outbox(sender.profile.dir).settle(sender.ops[0]["op_id"], "expired", {"code": "expired_unsent"},
                                                background=True)
    sender.hub = lambda op: {"state": "recorded"}
    assert _round(sender)[0] == [("review.finding", "standup")]
    assert not sender.due() and sender.ops[1]["op_id"] != sender.ops[0]["op_id"]


def _floored(evidence, subject="standup"):
    return Finding("review.finding", subject, "thread", "debate_repeated", evidence, "thread",
                   About(parties=("p_ann", "p_bob"), seq=41, floor_keyed=True))


def _open(evidence, **extra):
    return {"issues": [_issue(subject_kind="thread", subject="standup", condition="debate_repeated", about=None,
                              evidence_revision=evidence, **extra)]}


@pytest.mark.parametrize("ours", [1, 9])
def test_a_stall_the_hub_holds_under_another_number_is_the_same_stall(sender, ours):
    """Ours says only where our record of the thread begins: later after a restart,
    elsewhere for another reviewer. To the hub a higher one was new evidence."""
    sender.listed = _open(5)
    _take(sender, _floored(ours), mine=())
    assert _round(sender)[0] == [] and not sender.due()
    _take(sender, _floored(ours), mine=())
    assert _round(sender)[0] == []
    assert sender.told(_floored(5)), "the follow-up finds it under the hub's"


def test_a_number_that_means_something_is_not_given_up_for_the_hubs(sender):
    sender.listed = _open(5)
    pointed = Finding(**{**_floored(9).__dict__, "about": About(seq=41)})
    _take(sender, pointed, mine=())
    assert _round(sender)[0] == [("review.finding", "standup")]


def test_such_a_stall_waits_for_the_hubs_list_before_it_is_told(sender):
    sender.listed = light_http.LightError("no answer")
    _take(sender, _floored(9), _finding("pointed", kind="thread"), mine=())
    assert _round(sender)[0] == [("review.finding", "pointed")] and sender.due()
    sender.listed = {}
    _take(sender, mine=())
    assert _round(sender)[0] == [("review.finding", "standup")]


def test_a_threads_finding_sent_before_a_restart_and_expired_after_it_is_sent_again(sender):
    sender.hub = lambda op: {"state": "queued"}
    _take(sender, _floored(9), mine=())
    _round(sender)
    again = ReviewSender("p_ann", sender.profile)
    again.ops, again.clock, again.listed = sender.ops, sender.clock, {}
    _take(again, _floored(9), mine=())
    operations.Outbox(sender.profile.dir).settle(sender.ops[0]["op_id"], "expired", {"code": "expired_unsent"},
                                                background=True)
    sender.hub = lambda op: {"state": "recorded"}
    assert _round(again)[0] == [("review.finding", "standup")]


@pytest.mark.parametrize("text", [
    "[" * 100_000, '{"a": ' * 100_000, '{"%s": {}}', '{"%s": {"op": 3}}', '{"%s": [1]}', '{"no key": "recorded"}'])
def test_a_damaged_file_stops_neither_the_start_nor_the_rounds(sender, text):
    key = review_sender._key(_finding()).replace('"', '\\"')
    sender._path.write_text(text.replace("%s", key))
    again = ReviewSender("p_ann", sender.profile)
    assert not again._answers
    again.ops, again.clock = sender.ops, sender.clock
    again._confirmed.add("p_bob")
    _take(again, _finding())
    assert _round(again)[0] == [("review.finding", "g_1")]


@pytest.mark.parametrize("bad", [["x"], {"a": 1}, 1.5])
def test_a_row_of_the_hubs_that_names_nobody_is_passed_over(sender, bad):
    sender.listed = {"assignments": [{**_assigned(), "subject": bad}, _assigned()],
                     "issues": [_issue(condition=bad), _issue(subject=bad)]}
    _take(sender, _finding())
    assert [kind for kind, _ in _round(sender)[0]] == ["review.finding"]


def test_a_full_outbox_loses_no_finding(sender, monkeypatch):
    def full(profile, op):
        raise operations.Backpressure(256, 1, 1.0)

    _take(sender, _finding("standup", kind="thread", condition="debate_repeated"), mine=())
    with monkeypatch.context() as now:
        now.setattr(operations, "submit", full)
        assert _round(sender)[0] == []
    assert _round(sender)[0] == [("review.finding", "standup")]


@pytest.mark.parametrize("answer, kept, reread", [
    ({"state": "recorded"}, "recorded", []),
    ({"state": "refused", "code": "issue_resolved"}, "issue_resolved", []),
    ({"state": "refused", "code": "stale_evidence"}, "stale_evidence", ["g_1"]),
    ({"state": "expired", "code": "expired_unsent"}, None, [])])
def test_the_hubs_word_is_kept_across_a_restart_and_an_expiry_is_none(sender, answer, kept, reread):
    _take(sender, _finding())
    sender._confirmed.add("p_bob")
    sender.hub = lambda op: answer
    assert _round(sender) == ([("review.finding", "g_1")], (False, reread))
    again = ReviewSender("p_ann", sender.profile)
    assert list(again._answers.values()) == ([kept] if kept else [])
    again._confirmed.add("p_bob")
    _take(again, _finding())
    assert bool(again._to_send()) is (kept is None)
    _take(again, _finding(evidence=8))
    assert len(again._to_send()) == 1, "new evidence is a new finding"


def test_what_is_kept_of_the_answers_is_bounded(sender, monkeypatch):
    monkeypatch.setattr(review_sender, "KEPT", 20)
    monkeypatch.setattr(review_sender, "SENDS_PER_MINUTE", 1000)
    sender._sent = __import__("collections").deque(maxlen=1000)
    for n in range(50):
        _take(sender, _finding(f"t{n}", kind="thread", condition="debate_repeated"), mine=())
        _round(sender)
    assert len(sender._answers) == 20 and len(json.loads(sender._path.read_text())) == 20


def test_a_refused_finding_is_not_told_to_the_agent_as_a_request_of_theirs(sender):
    """`collab listen` and the wake say what became of what somebody ASKED for."""
    box = operations.Outbox(sender.profile.dir)
    from collab.client.intake import build
    for kind, body in (("review.finding", {"subject": "g_1", "subject_kind": "goal", "condition": "c",
                                           "evidence_revision": 1}),
                       ("goal.release", {"goal_id": "g_1", "revision": 1})):
        op = build(sender.profile, kind, body)
        box.enqueue(op)
        box.settle(op["op_id"], "refused", {"code": "x"}, background=True)
    assert [row["kind"] for row in box.untold()] == ["goal.release"]


def test_the_sender_has_no_path_to_a_model():
    import ast
    from pathlib import Path
    imported = set()
    for node in ast.walk(ast.parse(Path(review_sender.__file__).read_text())):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported |= {(node.module or "").split(".")[-1]} | {alias.name for alias in node.names}
    assert not imported & {"reasoner", "subprocess", "worker_runtime", "worker", "asyncio"}, imported
