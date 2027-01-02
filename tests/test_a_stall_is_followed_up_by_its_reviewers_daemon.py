"""R3.4 wired: one question for a stalled goal, however many passes, restarts and reviewers.

Whole daemons against a real hub on loopback, as in
test_a_finding_is_told_once_by_the_confirmed_reviewer. The ladder itself is held
by test_a_stall_is_followed_up_one_step_at_a_time; this is what it sends.
"""
from __future__ import annotations

import ast
import contextlib
import json
from pathlib import Path

import pytest

from collab import peers
from collab.client import (daemon as d, debate, followup, followup_taken, light_http, operations,
                           review_followup, review_wiring)
from collab.client.daemon import DaemonPaths
from collab.client.followup import Person
from collab.client.hub_client import HubClient
from collab.client.review_followup import FollowUps
from collab.client.review_loop import About, Finding, Findings
from collab.client.review_sender import ReviewSender
from collab.protocol import KIND_CHAT, Envelope
from collab.server import operations as server_operations
from test_a_finding_is_told_once_by_the_confirmed_reviewer import _ops, _passes, world  # noqa: F401  (fixture)
from test_the_daemon_reviews_without_a_model import _quiet_for, every  # noqa: F401  (fixture)
from whole_daemon import until


def _questions(world):
    with world.store._lock:
        rows = world.store._db.execute("SELECT payload FROM events WHERE kind='op' ORDER BY seq").fetchall()
    bodies = [json.loads(r[0]).get("body") or {} for r in rows]
    return [(b["issuer"], b["op"]["target"]["participant"], b["op"]["body"]) for b in bodies
            if (b.get("op") or {}).get("kind") == "followup.sent"]


@pytest.fixture(autouse=True)
def _reads_enough(monkeypatch):
    """Before the hub is made: an interval of a tenth of a second spends a
    minute's sixty reads in six, and the passes after that see nothing."""
    monkeypatch.setattr(server_operations, "GOAL_READS_PER_MINUTE", 100_000)


def _all_pass(daemons, more):
    """That many passes each that SAW EVERYTHING; the others are no evidence."""
    wanted = {name: dm._review_sender._takes + more for name, dm in daemons.items()}
    until(lambda: all(dm._review_sender._takes >= wanted[name] for name, dm in daemons.items()),
          f"{more} more passes", 120)


def _two_reviewers(world, tmp_path):
    """cal holds the goals; dee and eve, on its machine, review too."""
    here = {"machine_id": peers.machine_id()}
    return [world.profile, *(world.member(n, tmp_path / n, **here) for n in ("dee", "eve"))]


def _reviewer_of(world, who):
    with world.store._lock:
        row = world.store._db.execute("SELECT reviewer_id FROM review_assignments WHERE subject=?", (who,)).fetchone()
    return row[0] if row else ""


def test_a_stalled_goal_gets_one_question_across_a_hundred_passes_and_a_restart(world, tmp_path, every, monkeypatch):
    """Three daemons, any of which may review the holder; one more question when
    there is new evidence, and none for the evidence there was.

    THE GOAL COMES ONCE SOMEBODY ELSE REVIEWS ITS HOLDER. With the others not there yet the holder's own daemon reviews it, and
    may ask it: that question closes nothing, and the reviewer that comes after it asks again (`docs/orchestration-protocol.md`,
    «A `self-review` closes nothing»; `test_every_participant_has_one_reviewer.py` holds that). On a busy machine, with the
    three daemons still starting, this test met that rule and called it a second question: 5 of the 5 red runs that
    were traced were the holder's own question and then the reviewer's, a second or two later (2026-12-27)."""
    every(0.1)
    monkeypatch.setattr(d, "STATUS_HEARTBEAT", 0.1)
    profiles, goals, cal = _two_reviewers(world, tmp_path), [], world.people["cal"].id

    def first(daemons):
        until(lambda: _reviewer_of(world, cal) not in ("", cal), "somebody else to review the holder", 40)
        goals.append(world.goal("one"))
        _quiet_for(world, goals[0], 3600)
        until(lambda: _questions(world), "the question", 40)
        _all_pass(daemons, 50)

    world.run_all(profiles, first, 120)
    [(asker, to, body)] = _questions(world)
    assert to == cal != asker and body["subject"] == goals[0] and body["condition"] == "no_evidence"
    assert body["question"] == followup.SENTENCES[("ask", "no_evidence")].format(subject=goals[0])

    def again(daemons):
        _all_pass(daemons, 50)
        assert len(_questions(world)) == 1, "asked again after a restart"
        world.op("cal", "goal.progress", {"goal_id": goals[0], "revision": 1, "stage": "working", "evidence": [
            {"id": "e1", "kind": "commit", "sha": "abc1234"}]})
        _quiet_for(world, goals[0], 3600)
        until(lambda: len(_questions(world)) == 2, "the question about the new evidence", 40)
        _all_pass(daemons, 20)

    world.run_all(profiles, again, 180)
    asked = _questions(world)
    assert len(asked) == 2 and asked[1][2]["evidence_revision"] > asked[0][2]["evidence_revision"]


def test_a_question_nobody_answers_comes_to_the_person_and_nothing_else_is_sent(world, tmp_path, monkeypatch):
    """The offer in between is worked out and NOT sent; the wait after it runs."""
    for module in (followup, followup_taken):
        monkeypatch.setattr(module, "WAIT", 1.0)
    sent, real = [], operations.submit
    monkeypatch.setattr(operations, "submit", lambda p, op: sent.append((p.name, op["kind"])) or real(p, op))
    steps, take = [], followup_taken.Taken.take
    monkeypatch.setattr(followup_taken.Taken, "take",
                        lambda self, f, step, now: steps.append(step) or take(self, f, step, now))

    def needs(profile):
        status = json.loads((DaemonPaths(profile.dir).root / "status.json").read_text())
        return (status.get("review") or {}).get("needs_person") or []

    def meanwhile(daemon):
        goal = world.goal("one")
        _quiet_for(world, goal, 3600)
        until(lambda: needs(world.profile), "a line for the person", 40)
        _passes(daemon, 10)
        [line] = needs(world.profile)
        assert line.startswith(f"{goal} needs a person: no evidence.")
        kinds = {kind for _, kind in sent} - {"goal.ack"}
        assert kinds <= {"review.assign", "review.finding", "followup.sent"}, kinds
        world.op("cal", "goal.progress", {"goal_id": goal, "revision": 1, "stage": "working", "evidence": [
            {"id": "e1", "kind": "commit", "sha": "abc1234"}]})
        until(lambda: not needs(world.profile), "the line gone with the stall", 20)

    world.run(meanwhile, 120)
    assert steps[0] == "ask" and steps.count("ask") == 1 and steps.count("human") == 1


def _talk(world, lines, thread="standup", between=("ann", "hal")):
    for n, line in enumerate(lines):
        with HubClient(world.live["base"], f"{between[n % 2]}-token") as hub:
            hub.send(Envelope(kind=KIND_CHAT, text=line, sender="", thread=thread, room="general"))


def _begins_later(monkeypatch, messages):
    """A daemon started behind a long conversation reads back only its end."""
    monkeypatch.setattr(review_wiring, "BACKLOG", messages)


def test_a_thread_that_points_at_nothing_is_one_finding_for_every_record_of_it(world, tmp_path, monkeypatch):
    """Its number is where the reader's record begins: another after a restart, and
    another for the reviewer that takes over. Three findings, before."""
    dee = world.member("dee", tmp_path / "dee", machine_id=peers.machine_id())
    _talk(world, ["the refunds belong in the other table, I think", "no, they belong where they are now"] * 4)

    def told():
        return [(b["condition"], b["evidence_revision"]) for _, b, _ in _ops(world, "review.finding")]

    def reviewed(daemon):
        until(lambda: daemon._review.whole and daemon._review.last.findings == ()
              or daemon._review.passes > 5, "the thread read", 30)
        until(lambda: not daemon._review_sender.due(), "nothing left to say", 30)

    world.run(lambda daemon: until(told, "the finding told", 30))
    first = told()
    assert len(set(first)) == len(first)
    _begins_later(monkeypatch, 6)
    world.run(reviewed)
    assert told() == first, "raised again after a restart"
    _begins_later(monkeypatch, 4)
    world.profile = dee
    world.run(reviewed)
    assert told() == first, "raised again by the next reviewer"


def test_a_question_left_open_is_asked_once_and_comes_to_the_person_across_a_restart(world, monkeypatch):
    for module in (followup, followup_taken):
        monkeypatch.setattr(module, "WAIT", 1.0)
    monkeypatch.setitem(debate.scan.__kwdefaults__, "unanswered_after", 0.5)
    _talk(world, ["shall we begin", "yes", "with the refunds", "good", "which table do they go to?"],
          between=("ann", "cal"))

    def person(daemon):
        until(daemon._review_followups.lines, "a line for the person", 40)

    world.run(person)
    [(_, to, body)] = _questions(world)
    assert to == world.people["cal"].id and body["condition"] == "debate_unanswered"
    _begins_later(monkeypatch, 3)
    world.run(person)
    assert len(_questions(world)) == 1


# -- piece by piece --------------------------------------------------------------------------

@pytest.fixture
def ladder(tmp_path, monkeypatch):
    """`ladder.answer` is the hub's list, `ladder.ops` what was sent."""
    from collab.config import SessionProfile
    from collab.client import station_forward
    profile = SessionProfile(session_id="s_r", url="http://127.0.0.1:1", name="ann", host_name="h",
                             token="t", home=str(tmp_path / "ann"), participant_id="p_ann")
    profile.save(make_current=False)
    sender = ReviewSender("p_ann", profile)
    made = FollowUps(profile, sender)
    made.ops, made.candidates, made.at, made.monkey = [], [], 10_000.0, monkeypatch
    made.outcome = {"state": "recorded"}
    monkeypatch.setattr(operations, "submit", lambda p, op: made.ops.append(op) or made.outcome)
    monkeypatch.setattr(light_http, "get_json", lambda *a, **k: made.answer)
    monkeypatch.setattr(station_forward, "session_policy", lambda p: {"legacy": True})
    monkeypatch.setattr(FollowUps, "_candidates", lambda self: made.candidates)
    made.answer = _answer(made, _row())
    return made


def _answer(ladder, *rows, more=False):
    return {"assignments": [], "issues": list(rows), "more": {"assignments": False, "issues": more},
            "served_at": ladder.at}


def _row(**extra):
    return {"issue": "finding", "subject_kind": "goal", "subject": "g_1", "condition": "no_evidence", "about": "p_bob",
            "evidence_revision": 7, "reviewer": "p_ann", "handler": "p_ann", "state": "found", **extra}


def _stall(subject="g_1", kind="goal", condition="no_evidence", evidence=7, **about):
    return Finding("review.finding", subject, kind, condition, evidence, "local",
                   About(**{"holder": "p_bob", "generation": 1, **about}))


PEOPLE = {"p_ann": Person(True, reviews=True), "p_bob": Person(True)}


def _pass(ladder, *findings, looked=(), people=PEOPLE, later=0.0):
    ladder.at += later
    if ladder.answer:
        ladder.answer = {**ladder.answer, "served_at": ladder.at}
    found = Findings(tuple(findings))
    ladder.sender.take(found, mine=frozenset(), holders={}, generation=1, picture="one")
    ladder.sender._waiting.clear()                      # what the sender sends is another test's
    ladder.take(found, people=people, looked=frozenset(looked))
    before = len(ladder.ops)
    reread = ladder.round(lambda: 0.0)
    return [(op["target"]["participant"], op["body"]["subject"]) for op in ladder.ops[before:]], reread


def _with_room(ladder):
    """liv is here, and what she has left was read a moment ago, whenever she is looked at."""
    from collab.client.scheduler import Candidate

    def there(self):
        return [Candidate(id="p_liv", present=True, cli="codex", context_pct=20, context_at=self.at, account="a_liv", ours=True,
                          quotas={"five_hour": {"used_pct": 30, "observed_at": self.at, "resets_at": self.at + 3600}})]
    ladder.monkey.setattr(FollowUps, "_candidates", there)


def test_a_teammate_who_has_room_is_asked_to_help_once_and_is_given_nothing(ladder):
    """The step was worked out and logged, and sent to nobody: between the question and a person there was only time."""
    _with_room(ladder)
    ladder.answer = _answer(ladder, _row(condition="promise_overdue.tests"))
    stall = _stall(condition="promise_overdue.tests")
    people = {**PEOPLE, "p_liv": Person(True)}
    assert _pass(ladder, stall, people=people)[0] == [("p_bob", "g_1")]
    assert _pass(ladder, stall, people=people, later=followup.WAIT + 1)[0] == [("p_liv", "g_1")]
    offer = ladder.ops[-1]
    assert offer["kind"] == "followup.sent" and set(offer["body"]) == {"subject", "subject_kind", "condition", "evidence_revision", "question"}
    assert (offer["body"]["condition"], offer["body"]["evidence_revision"]) == ("help.promise_overdue", 7)
    assert followup.ladder(offer["body"]["condition"]) == (), "an offer is followed up about like a stall"
    assert [_pass(ladder, stall, people=people, later=60)[0] for _ in range(10)] == [[]] * 10
    _pass(ladder, stall, people=people, later=followup.WAIT + 1)
    assert "needs a person" in ladder.lines()[0] and len(ladder.ops) == 2


def test_an_offer_that_cannot_go_now_is_not_remembered_as_made(ladder):
    _with_room(ladder)
    people = {**PEOPLE, "p_liv": Person(True)}
    _pass(ladder, _stall(), people=people)
    ladder.monkey.setattr(ReviewSender, "can_send", lambda self, now: False)
    assert _pass(ladder, _stall(), people=people, later=followup.WAIT + 1)[0] == [] and "offer" not in ladder.taken.of(_stall())
    ladder.monkey.setattr(ReviewSender, "can_send", lambda self, now: True)
    assert _pass(ladder, _stall(), people=people, later=1)[0] == [("p_liv", "g_1")], "and is made at the next pass"


def test_nothing_is_done_before_the_hub_lists_the_finding(ladder):
    ladder.answer = _answer(ladder)
    assert _pass(ladder, _stall())[0] == []
    ladder.answer = {}
    assert _pass(ladder, _stall())[0] == [], "no answer is not «nothing was asked»"
    ladder.answer = _answer(ladder, more=True)
    assert _pass(ladder, _stall())[0] == []
    ladder.sender._answers[json.dumps(["review.finding", "goal", "g_1", "no_evidence", 7])] = "recorded"
    assert _pass(ladder, _stall())[0] == [("p_bob", "g_1")], "its row may be past the end of the list"


def test_a_question_that_cannot_go_now_is_not_remembered_as_asked(ladder, monkeypatch):
    monkeypatch.setattr(ReviewSender, "can_send", lambda self, now: False)
    assert _pass(ladder, _stall())[0] == [] and not ladder.taken.of(_stall())
    monkeypatch.undo()


def test_what_cannot_be_remembered_is_not_sent(ladder, monkeypatch):
    monkeypatch.setattr(followup_taken.Taken, "_write", lambda self, rows: False)
    assert _pass(ladder, _stall())[0] == []


def test_somebody_elses_question_is_given_its_time_from_when_it_was_seen(ladder):
    ladder.answer = _answer(ladder, _row(state="asked"))
    assert _pass(ladder, _stall())[0] == []
    assert list(ladder.taken.of(_stall())) == ["seen"]
    _pass(ladder, _stall(), later=followup.WAIT - 1)
    assert ladder.lines() == []
    _pass(ladder, _stall(), later=2)
    assert "needs a person" in ladder.lines()[0], "nobody else is there to help"


def test_a_question_refused_because_the_evidence_moved_has_the_goal_read_again(ladder):
    ladder.outcome = {"state": "refused", "code": "stale_evidence"}
    assert _pass(ladder, _stall()) == ([("p_bob", "g_1")], ["g_1"])


def test_a_threads_finding_stands_until_the_thread_is_read_again(ladder):
    """A pass reads a thread once for a stall that then lasts for hours."""
    stall = _stall("standup", "thread", "debate_unanswered", waiting_for="p_bob", parties=("p_ann", "p_bob"), seq=41)
    stall = Finding(**{**stall.__dict__, "condition": followup.debate.UNANSWERED})
    ladder.answer = _answer(ladder, _row(subject_kind="thread", subject="standup", about=None, reviewer=None,
                                         condition=followup.debate.UNANSWERED))
    assert _pass(ladder, stall, looked=["standup"])[0] == [("p_bob", "standup")]
    _pass(ladder, later=followup.WAIT + 1)
    assert len(ladder.lines()) == 1, "asked, and no answer for a whole wait"
    _pass(ladder, looked=["standup"])
    assert ladder.lines() == [], "answered"


def test_the_steps_go_on_under_the_number_the_hub_holds(ladder, monkeypatch):
    """No condition that is keyed so has steps today (a debate goes to a dispute);
    one that gets them must not look for an issue the hub does not have."""
    monkeypatch.setitem(followup.LADDER, "debate_repeated", (followup.ASK, followup.HUMAN))
    ladder.answer = _answer(ladder, _row(subject_kind="thread", subject="standup", condition="debate_repeated",
                                         about=None, reviewer=None, evidence_revision=5))
    monkeypatch.setitem(followup.SENTENCES, ("ask", "debate_repeated"), "{subject}")
    stall = Finding("review.finding", "standup", "thread", "debate_repeated", 9, "thread",
                    About(waiting_for="p_bob", parties=("p_ann", "p_bob"), seq=41, floor_keyed=True))
    assert _pass(ladder, stall, looked=["standup"])[0] == [("p_bob", "standup")]
    assert ladder.ops[0]["body"]["evidence_revision"] == 5
    # The thread moves and is read again: still the same stall, asked once.
    assert _pass(ladder, stall, looked=["standup"], later=followup.WAIT + 1)[0] == []
    assert len(ladder.lines()) == 1
    _pass(ladder, stall, looked=["standup"])
    assert len(ladder.lines()) == 1


def test_a_goal_that_left_its_holder_since_the_pass_is_not_asked_about(ladder):
    """Removed a moment ago, or given on: the hub's own list says so already."""
    ladder.answer = _answer(ladder, _row(about=None))
    assert _pass(ladder, _stall())[0] == [] and not ladder.taken.of(_stall())
    ladder.answer = _answer(ladder, _row())
    assert _pass(ladder, _stall())[0] == [("p_bob", "g_1")]


def test_a_line_for_the_person_is_there_again_after_a_restart(ladder):
    away = {**PEOPLE, "p_bob": Person(False)}
    _pass(ladder, _stall(), people=away)
    [line] = ladder.lines()
    again = FollowUps(ladder.profile, ladder.sender)
    again.take(Findings((_stall(),)), people=away, looked=frozenset())
    assert again.lines() == ["g_1 needs a person: no evidence."] and line.startswith(again.lines()[0])
    assert not again.due(), "nothing more is done once a person was told, not even a read"


def test_the_panel_shows_the_lines_and_bounds_what_a_file_says():
    from collab.client.panels import Context, needs_you
    def drawn(found):
        return needs_you.reviews(Context(snapshot={}, events=[], me_id="p", me_name="ann", now=0.0,
                                         status={"review": found}))
    assert drawn({"needs_person": ["g_1 needs a person"], "more": 2}) == ["g_1 needs a person", "2 more stalled"]
    [line] = drawn({"needs_person": ["\x1b[31mx\ny" + "z" * 9999, 3]})
    assert "\x1b" not in line and "\n" not in line and len(line) <= 2 * needs_you.QUESTION_CHARS
    assert drawn("no") == drawn({"needs_person": 7}) == drawn({}) == []


def test_the_follow_ups_have_no_path_to_a_model():
    imported = set()
    for node in ast.walk(ast.parse(Path(review_followup.__file__).read_text())):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported |= {(node.module or "").split(".")[-1]} | {alias.name for alias in node.names}
    assert not imported & {"reasoner", "subprocess", "worker_runtime", "worker", "asyncio"}, imported


def test_a_machine_that_said_off_and_an_agent_that_reads_no_goals_are_not_chosen_for(ladder, monkeypatch):
    """What each machine publishes of itself (`capabilities.assign`): its owner wants nothing given to it."""
    from collab.client import hub_client, who_can
    monkeypatch.undo()
    says = {"on": {"assign": "running"}, "silent": {}, "off": {"assign": "off"}, "old": {"orchestration": 0}}
    roster = [{"id": pid, "present": True} for pid in says]
    documents = [{"id": pid, "capabilities": {"orchestration": 1, **doc}} for pid, doc in says.items()]
    monkeypatch.setattr(who_can, "read", lambda hub: (roster, documents, [], [], []))
    monkeypatch.setattr(hub_client, "HubClient", lambda *a, **k: contextlib.nullcontext())
    choice = ladder._choice(_stall(), ladder._candidates(), ladder.at, {})
    refused = {row.id for row in choice.others if "not_allowed" in {r.code for r in row.reasons}}
    assert refused == {"off", "old"} and {row.id for row in choice.unsure} == {"on", "silent"}


def _raised_by_another(ladder, finding, ago=0.0):
    """Whoever raised it is here and reviews; and why ever that is, this one finds it now."""
    ladder.answer = _answer(ladder, _row(condition=finding.condition, subject=finding.subject, subject_kind=finding.subject_kind, evidence_revision=finding.evidence_revision,
                                         about=finding.about.holder or None, reviewer=None, handler="p_rev", at=ladder.at - ago))
    return {**PEOPLE, "p_rev": Person(True, reviews=True)}


UNHELD = _stall(condition="goal_unheld", holder="")


@pytest.mark.parametrize("finding, ours", [(UNHELD, True), (_stall(), False)], ids=["a goal nobody holds", "a goal with a holder"])
def test_a_goal_nobody_holds_is_not_another_reviewers_for_more_than_a_quarter_of_an_hour(ladder, finding, ours):
    """Whoever raised it finds it no more, for whatever reason: held to be that one's for good, no person was told. One that has a holder
    has a reviewer by the hub's word, and stays with that one."""
    people = _raised_by_another(ladder, finding)
    for minute in range(14):
        _pass(ladder, finding, people=people, later=60.0)
        assert ladder.lines() == [] and ladder.ops == [], minute
    _pass(ladder, finding, people=people, later=60.0)
    assert bool(ladder.lines()) is ours and ladder.ops == []


@pytest.mark.parametrize("what", ["it is not found in one minute of fourteen", "its listener starts again every fourteen minutes", "the hub's clock goes back an hour"])
def test_nothing_puts_off_that_quarter_of_an_hour(ladder, what):
    """COUNTED BY WHAT THE HUB HOLDS. Kept here, it began anew with every start and every minute without the finding, and in 240 minutes nobody was told."""
    from collab.client.review_followup import FollowUps
    people, other = _raised_by_another(ladder, UNHELD), _stall("g_2")
    ladder.answer["issues"].append(_row(subject="g_2", reviewer="p_rev", handler="p_rev"))        # so that there is a round in every minute
    if what.startswith("the hub's"):
        _pass(ladder, UNHELD, other, people=people, later=60.0)
        ladder.at -= 3_600.0
    for minute in range(1, 40):
        if what.startswith("its listener") and minute % 14 == 13:
            fresh = FollowUps(ladder.profile, ladder.sender)           # what a start has: what is on disk, and nothing else
            for name in ("taken", "_since", "_put", "_said", "_why", "_goals", "_threads"):
                setattr(ladder, name, getattr(fresh, name))
        _pass(ladder, *(() if what.startswith("it is not") and minute % 14 == 13 else (UNHELD,)), other, people=people, later=60.0)
        if ladder.lines():
            break
    assert minute == (1 if what.startswith("the hub's") else 15)


def test_one_that_is_found_again_after_an_hour_waits_as_long_as_the_hub_has_it(ladder):
    """And no longer or shorter for having been found here once before: raised anew, it has its quarter of an hour."""
    people = _raised_by_another(ladder, UNHELD)
    _pass(ladder, UNHELD, people=people, later=60.0)
    ladder.at += 3_600.0
    people = _raised_by_another(ladder, UNHELD)
    _pass(ladder, UNHELD, people=people, later=60.0)
    assert ladder.lines() == []


def test_a_message_that_waits_is_not_another_reviewers_for_more_than_that_either(ladder):
    """The hub lets only the one who raised it ask, while that one is here. So the question may be refused; what comes after it is a person."""
    waits = _stall("t_1", "thread", "debate_unanswered", 3, holder="", parties=("p_bob", "p_cal"), waiting_for="p_bob", seq=5)
    people = _raised_by_another(ladder, waits)
    for minute in range(14):
        _pass(ladder, waits, looked=("t_1",), people=people, later=60.0)
        assert ladder.lines() == [] and ladder.ops == [], minute
    ladder.outcome = {"state": "refused", "code": "issue_held"}
    _pass(ladder, waits, looked=("t_1",), people=people, later=60.0)
    assert [op["kind"] for op in ladder.ops] == ["followup.sent"] and ladder.lines() == []
    _pass(ladder, waits, looked=("t_1",), people=people, later=901.0)
    assert len(ladder.lines()) == 1 and len(ladder.ops) == 1
