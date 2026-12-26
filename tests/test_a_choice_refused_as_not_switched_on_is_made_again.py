"""A daemon's choice that the hub refuses as «not switched on» (`assigning_off`), through a whole round (R3.12 E).

The hub goes by the setting a machine has PUBLISHED, up to 15 s behind the one it has. The step is remembered before
it is sent, so one refusal used up the only choice a goal gets: nothing was sent again, and fifteen minutes later a
person was told that «the last step changed nothing». Here the hub's answer is a stand-in and the round is real.
"""
from __future__ import annotations

import pytest

from collab.client import followup, review_followup, station_forward
from collab.client.followup_taken import Taken
from collab.client.scheduler import Candidate
from test_a_stall_is_followed_up_by_its_reviewers_daemon import _answer, _row, _stall, ladder  # noqa: F401  (fixture)
from collab.client.followup import Person
from collab.client.review_followup import FollowUps
from collab.client.review_loop import Findings

REFUSED, TAKEN = {"state": "refused", "code": "assigning_off"}, {"state": "recorded"}
REASON = "The hub takes no choice from this machine, because neither the session's policy nor this machine's published setting"


@pytest.fixture
def free(ladder, monkeypatch):  # noqa: F811
    """`free(after, outcome)`: one pass that many seconds later; `(choices sent, lines for the person)`."""
    monkeypatch.setattr(review_followup, "assign_here", lambda: "running")
    monkeypatch.setattr(station_forward, "session_policy", lambda p: {"doc": {"escalate": {"on_unknown_capacity": "small_budget"}}})
    ladder.candidates = [Candidate(id="p_liv", present=True)]
    goal = _stall(condition="goal_unheld", holder="", choosable=True, revision=1, released_at=1.0)

    def one(after, outcome, ups=ladder):
        ladder.at += after
        ladder.outcome, before = outcome, len(ladder.ops)
        ladder.answer = {**_answer(ladder, _row(condition="goal_unheld", about=None, reviewer=None)), "served_at": ladder.at}
        found = Findings((goal,))
        ups.sender.take(found, mine=frozenset(), holders={}, generation=1, picture="one")
        ups.sender._waiting.clear()
        ups.take(found, people={"p_ann": Person(True, reviews=True), "p_liv": Person(True)}, looked=frozenset())
        one.moved = ups.round(lambda: 0.0)
        return len(ladder.ops) - before, ups.lines()
    one.ladder, one.goal = ladder, goal
    return one


@pytest.mark.parametrize("every", [15, 60, 900])
def test_refused_once_it_is_chosen_again_at_the_next_pass_however_far_apart_those_are(free, every):
    """The default is a pass a minute. A minute that simply ran out would have run out before the second choice."""
    assert free(0, REFUSED) == (1, []) and free.moved == []
    assert free(every, TAKEN) == (1, []) and free.moved == ["g_1"]
    assert free(every if every < 900 else 60, TAKEN) == (0, []), "chosen twice"
    first, second = free.ladder.ops
    assert first["op_id"] != second["op_id"], "the hub would answer the refused one again"
    assert second["target"] == {"participant": "p_liv"}


@pytest.mark.parametrize("every, sends", [(15, 5), (60, 2), (900, 2)])
def test_refused_always_it_is_sent_a_few_times_and_a_person_is_told_once_with_the_reason(free, every, sends, caplog):
    said = [free(every if n else 0, REFUSED) for n in range(40)]
    assert [sent for sent, _ in said] == [1] * sends + [0] * (40 - sends)
    assert [bool(lines) for _, lines in said] == [False] * (sends - 1) + [True] * (41 - sends), "not in the round of the last refusal"
    [line] = said[-1][1]
    assert line.startswith("g_1 needs a person: goal unheld. " + REASON) and line.endswith("or one of them has it off.")
    assert sum("needs a person" in r.getMessage() for r in caplog.records) == 1


def test_a_daemon_started_again_goes_on_with_the_same_minute(free):
    assert free(0, REFUSED) == (1, [])
    assert free(40, REFUSED) == (1, [])
    again = FollowUps(free.ladder.profile, free.ladder.sender)
    sent, [line] = free(40, REFUSED, again)
    assert sent == 1 and REASON in line, "the restart began the minute again"
    assert free(15, REFUSED, FollowUps(free.ladder.profile, free.ladder.sender))[0] == 0, "told, and chosen again after a restart"


@pytest.mark.parametrize("outcome", [{"state": "refused", "code": "already_chosen"}, {"state": "queued", "reason": "no_answer"}])
def test_any_other_answer_is_the_one_choice_as_before(free, outcome):
    """Another daemon was first, or the outbox still has it: chosen again, it could be given twice."""
    assert free(0, outcome) == (1, [])
    assert [free(60, TAKEN) for _ in range(5)] == [(0, [])] * 5


def test_no_answer_to_the_second_choice_is_not_called_a_refusal(free):
    assert free(0, REFUSED) == (1, [])
    assert free(60, {"state": "queued", "reason": "no_answer"}) == (1, [])
    assert free(60, TAKEN) == (0, []), "the outbox may still bring it"
    sent, [line] = free(followup.WAIT, TAKEN)
    assert sent == 0 and "The last step changed nothing" in line


def test_a_hub_whose_clock_went_back_does_not_have_it_chosen_until_that_hour_comes_again(free):
    assert free(0, REFUSED) == (1, [])
    sent, lines = free(-3600, REFUSED)
    assert sent == 1 and len(lines) == 1
    assert free(15, REFUSED)[0] == 0


def test_what_cannot_be_written_is_not_chosen_again(free, monkeypatch):
    """The rule of every step: not remembered, not done. A full disk would have made it a choice at every pass."""
    free.ladder.taken = taken = Taken(free.ladder.profile.dir)
    real, writes = taken._write, []
    monkeypatch.setattr(taken, "_write", lambda rows: not writes and (writes.append(1) or real(rows)))
    assert free(0, REFUSED) == (1, [])
    assert [free(60, REFUSED)[0] for _ in range(5)] == [0] * 5
