"""Who has a goal next when nobody holds it, chosen by a daemon and decided by the hub (R3.12 E).

The ladder had a step «hand it on», and a line in a log that nothing carried one. Several daemons can
each believe they are the one to choose: what makes it one choice is the hub's commit, and not them.
"""
from __future__ import annotations

import threading

import pytest

from collab.server import goals as G
from test_a_goal_says_what_it_waits_for import Goals
from test_a_promise_says_when_a_goal_is_overdue import _h, _op, _seen, _send, team  # noqa: F401 – fixture


@pytest.fixture
def goals(client, team):  # noqa: F811
    made = Choosing(client, team)
    made.stands()
    return made


class Choosing(Goals):
    def stands(self, **fields):
        """The policy, with the choosing switched on unless a test says otherwise."""
        super().stands(**{"assign": "running", **fields})

    def says(self, who, **more):
        """What this one's machine publishes."""
        self.rev = getattr(self, "rev", 10) + 1
        r = self.client.put("/ext/collab/v1/capabilities", headers=_h(self.team[who]["token"]),
                            json={"rev": self.rev, "cli": "codex", **more})
        assert r.status_code == 200, r.text

    def released(self, minutes=5.0):
        """A goal bob had and let go of so long ago."""
        goal = self.set("bob")["goal_id"]
        self.send("bob", "goal.release", {"goal_id": goal, "revision": 1})
        self.earlier(goal, minutes * 60)
        return goal

    def earlier(self, goal, seconds):
        with self.team["store"]._lock:
            self.team["store"]._db.execute("UPDATE goal_assignments SET updated_at=updated_at-? WHERE goal_id=?", (seconds, goal))
            self.team["store"]._db.commit()

    def choose(self, goal, to="cal", want=200, by="ann", revision=1, generation=1, **more):
        body = {"goal_id": goal, "chosen": {"generation": generation, "why": "released", "among": 2, "open_goals": 0,
                                            "not_known": ["quota"]}}
        return self.send(by, "goal.revise", {**body, **more}, want, expected_revision=revision,
                         target={"participant": self.team[to]["id"]})

    def seen(self, goal):
        return _seen(self.client, self.team, goal)


def test_a_released_goal_is_given_to_whom_a_daemon_chose_and_the_record_says_so(goals):
    goal = goals.released()
    before = goals.seen(goal)
    assert (before["unheld"]["why"], before["held_before"], before["chosen"]) == ("released", [goals.team["bob"]["id"]], None)
    assert goals.choose(goal, by="bob")["result"] == "committed"
    seen = goals.seen(goal)
    assert (seen["assignment"]["assignee"], seen["assignment"]["generation"]) == (goals.team["cal"]["id"], 2)
    assert {k: seen["chosen"][k] for k in ("by", "why", "among", "not_known")} == {
        "by": goals.team["bob"]["id"], "why": "released", "among": 2, "not_known": ["quota"]}
    assert seen["unheld"] is None and seen["author"] == goals.team["ann"]["id"], "whoever's daemon chose became its author"
    assert seen["objective"] == before["objective"] and seen["stage"] == ""


def test_of_many_choices_at_once_one_is_made_and_no_edit_is_kept_aside(goals):
    """Each daemon believed itself the one to choose. `conflict` kept the losers' edits for a person to read."""
    goal, answers, start = goals.released(), [], threading.Barrier(8)

    def choose(n):
        to = goals.team[("ann", "cal")[n % 2]]["id"]
        op = _op("goal.revise", {"goal_id": goal, "chosen": {"generation": 1, "why": "released"}}, expected_revision=1,
                 target={"participant": to})
        start.wait()
        r = _send(goals.client, goals.team[("ann", "bob", "cal")[n % 3]], op)
        answers.append(r.json()["operation"]["result"] if r.status_code == 200 else r.json()["detail"]["code"])
    threads = [threading.Thread(target=choose, args=(n,)) for n in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(answers) == ["already_chosen"] * 7 + ["committed"]
    assert goals.seen(goal)["revision"] == 2
    assert goals.team["store"]._db.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0


def test_it_takes_a_goal_from_nobody_who_holds_it(goals):
    goal = goals.set("bob")["goal_id"]
    goals.earlier(goal, 7 * 24 * 3600)              # silent for a week is not released
    assert goals.seen(goal)["unheld"] is None
    assert goals.choose(goal, want=409)["code"] == "already_chosen"
    nobodys = goals.send("ann", "goal.set", {"objective": "for whoever"})["goal_id"]
    assert goals.seen(nobodys)["unheld"] is None
    assert goals.choose(nobodys, want=409)["code"] == "already_chosen"


def test_a_goal_whose_holder_was_removed_is_nobodys(goals):
    goal = goals.set("bob")["goal_id"]
    goals.team["store"].revoke(goals.team["bob"]["id"])
    assert goals.seen(goal)["unheld"]["why"] == "holder_removed"
    assert goals.choose(goal)["result"] == "committed"


def test_a_person_has_two_minutes_and_their_own_word_needs_none(goals):
    goal = goals.released(minutes=1)
    refused = goals.choose(goal, want=409)
    assert refused["code"] == "left_to_a_person" and 50 <= refused["retry_after"] <= 62
    assert goals.revise(goal, 1, to="cal")["result"] == "committed"
    assert goals.seen(goal)["chosen"] is None, "a person's own giving was put down to a daemon"
    assert goals.choose(goal, "ann", 409)["code"] == "already_chosen"


def test_whoever_let_it_go_is_not_chosen_for_it_again(goals):
    goal = goals.released()
    assert goals.choose(goal, "bob", 409)["code"] == "held_before"
    goals.choose(goal)
    goals.send("cal", "goal.release", {"goal_id": goal, "revision": 2})
    goals.earlier(goal, 600)
    assert goals.seen(goal)["held_before"] == [goals.team["cal"]["id"], goals.team["bob"]["id"]]
    assert goals.choose(goal, "bob", 409, revision=2, generation=2)["code"] == "held_before"
    assert goals.choose(goal, "ann", revision=2, generation=2)["result"] == "committed"


def test_the_policy_and_a_pause_stop_it_and_a_person_is_not_stopped_by_the_first(goals):
    goal = goals.released()
    goals.stands(assign="off")
    assert goals.choose(goal, want=403)["code"] == "assigning_off"
    goals.stands(paused=True)
    assert goals.choose(goal, want=409)["code"] == "paused"
    goals.stands(escalate={"after_failed_reassignments": 0})
    assert goals.choose(goal, want=409)["code"] == "reassigned_enough"
    goals.stands(assign="off")
    assert goals.revise(goal, 1, to="cal")["result"] == "committed"


@pytest.mark.parametrize("policy, chooser, target, taken", [
    (None, None, None, False), (None, "off", None, False), (None, "running", None, True), (None, "start", None, True),
    ("running", None, None, True), ("start", None, None, True), ("running", "off", None, False), ("start", "start", None, True),
    ("off", "running", None, False), ("off", None, None, False), (None, None, "running", False), (None, "running", "off", False),
    ("running", None, "off", False)])
def test_a_choice_is_taken_only_where_somebody_switched_it_on(goals, policy, chooser, target, taken):
    """By the choosing daemon's own rule. Where nobody had said anything any member could send one, and the record read
    «given by a daemon» with whatever figures it liked (R23-6). Whom it is given to switches nothing on."""
    from collab.client.review_followup import assigning
    goals.stands(assign=policy) if policy else Goals.stands(goals)
    for who, word in (("ann", chooser), ("cal", target)):
        goals.says(who, **({"assign": word} if word else {}))
    assert (assigning(policy, chooser or "session") != "off" and target != "off") is taken, "the two rules are one"
    goal = goals.released()
    answer = goals.choose(goal, want=200 if taken else 403)
    assert answer.get("result") == "committed" if taken else answer["code"] == "assigning_off"
    assert (goals.seen(goal)["chosen"] is not None) is taken
    if not taken:
        assert goals.revise(goal, 1, to="cal")["result"] == "committed", "a person gives it on all the same"


def test_a_machine_that_said_off_is_given_nothing_whichever_daemon_chose(goals):
    """Only the choosing daemon looked at that word, and one of another release does not know it."""
    goal = goals.released()

    def says(**more):
        r = goals.client.put("/ext/collab/v1/capabilities", headers=_h(goals.team["cal"]["token"]),
                             json={"rev": 10 + len(more), "cli": "codex", **more})
        assert r.status_code == 200, r.text
    says(assign="off")
    refused = goals.choose(goal, want=403)
    assert refused["code"] == "assigning_off" and "own machine" in refused["detail"]
    assert goals.seen(goal)["revision"] == 1
    assert goals.revise(goal, 1, to="cal")["result"] == "committed", "a person may"
    goals.send("cal", "goal.release", {"goal_id": goal, "revision": 2})
    goals.earlier(goal, 600)
    assert goals.choose(goal, "ann", revision=2, generation=2)["result"] == "committed", "and the others are not kept from it"


def test_it_gives_a_goal_on_and_changes_nothing_of_it(goals):
    goal = goals.released()
    for more in ({"objective": "mine now"}, {"reason": "because"}, {"depends_on": []}):
        assert goals.choose(goal, want=None, **more)["code"] in ("bad_choice", "no_ready_intake"), more
    for more in ({"machine": "m_1"}, {"thread": "t_1", "generation": 1}):       # kept on its record as where it goes
        refused = goals.send("ann", "goal.revise", {"goal_id": goal, "chosen": {"generation": 1, "why": "released"}}, None,
                             expected_revision=1, target={"participant": goals.team["cal"]["id"], **more})
        assert refused["code"] == "bad_choice", (more, refused)
    nobody = goals.send("ann", "goal.revise", {"goal_id": goal, "chosen": {"generation": 1, "why": "released"}}, None,
                        expected_revision=1)
    assert nobody["code"] in ("bad_choice", "no_ready_intake")
    assert goals.seen(goal)["revision"] == 1


def test_a_goal_reported_or_ended_is_given_to_nobody(goals):
    goal = goals.set("bob")["goal_id"]
    goals.report(goal)
    goals.team["store"].revoke(goals.team["bob"]["id"])
    assert goals.choose(goal, want=409)["code"] == "not_open"
    goals.send("ann", "goal.cancel", {"goal_id": goal}, expected_revision=1)
    assert goals.choose(goal, want=409, revision=2)["code"] == "goal_cancelled"


def test_a_goal_chosen_for_somebody_with_three_waits_for_them_like_any_other(goals):
    for _ in range(3):
        goals.set("cal")
    assert len(goals.choose(goals.released())["waits_for"]) == 3


def test_a_choice_that_comes_late_is_refused_and_not_kept_aside(goals):
    """Made on a goal that has been said anew since, or given on and let go again."""
    goal = goals.released()
    goals.revise(goal, 1, objective="other words")
    assert goals.choose(goal, want=409)["code"] == "already_chosen", "chosen for words that are gone"
    assert goals.choose(goal, want=409, revision=2, generation=3)["code"] == "already_chosen"
    goals.choose(goal, revision=2)
    goals.send("cal", "goal.release", {"goal_id": goal, "revision": 3})
    goals.earlier(goal, 600)
    assert goals.choose(goal, "ann", 409, revision=2)["code"] == "already_chosen"
    assert goals.team["store"]._db.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0


# --- a person has the last word -----------------------------------------------------------------

def test_a_person_gives_a_chosen_goal_to_somebody_else_until_it_is_begun_and_not_after(goals):
    """Nobody asked for that holder, so nobody need wait for its word; one that has begun is asked, as always."""
    cal = goals.team["cal"]["id"]
    goal = goals.released()
    goals.choose(goal)
    done = goals.revise(goal, 2, to="ann")
    assert (done["result"], done["overruled"]) == ("committed", {"holder": cal, "generation": 2})
    seen = goals.seen(goal)
    assert seen["assignment"]["assignee"] == goals.team["ann"]["id"] and seen["chosen"] is None
    assert cal in seen["held_before"], "the next choice would fall on the one a person took it from"
    # GIVEN BY A PERSON, it is released first, though nobody has begun it.
    assert goals.revise(goal, 3, 409, to="bob")["code"] == "not_released"
    other = goals.released()
    goals.choose(other)
    goals.begun(other, "cal", 2)
    assert goals.revise(other, 2, 409, to="ann")["code"] == "not_released"


@pytest.mark.parametrize("said", ["submitted", "started", "working", "blocked", "stopped", "uncertain", "a report alone"])
def test_a_goal_begun_or_reported_is_not_taken_from_whom_a_daemon_chose(goals, said):
    """The report alone leaves no stage: finished work was set aside unverified, and somebody began it again."""
    goal, cal = goals.released(), goals.team["cal"]["id"]
    goals.choose(goal)
    if said == "a report alone":
        goals.send("cal", "goal.complete", {"goal_id": goal, "revision": 2, "evidence": [{"id": "e1", "kind": "commit"}]})
        assert (goals.seen(goal)["state"], goals.seen(goal)["stage"]) == ("reported", "")
    else:
        kind = "goal.ack" if said == "submitted" else "goal.progress"
        goals.send("cal", kind, {"goal_id": goal, "revision": 2, "stage": said})
    assert goals.revise(goal, 2, 409, to="bob")["code"] == "not_released"
    assert (goals.seen(goal)["revision"], goals.seen(goal)["assignment"]["assignee"]) == (2, cal)


def test_a_goal_that_its_chosen_holder_cut_into_parts_is_not_taken_from_it(goals):
    """Its parts went on, and somebody else had a whole that they did not cut (review R25-7)."""
    goal = goals.released()
    goals.choose(goal)
    parts = [{"part": k, "objective": k, "acceptance": ["c"], "to": goals.team["ann"]["id"]} for k in ("a", "b")]
    goals.send("cal", "goal.split", {"goal_id": goal, "parts": parts}, expected_revision=2)
    assert goals.seen(goal)["stage"] == "" and goals.revise(goal, 2, 409, to="bob")["code"] == "not_released"
    goals.send("cal", "goal.release", {"goal_id": goal, "revision": 2})
    assert goals.revise(goal, 2, to="bob")["result"] == "committed", "its holder may always let it go"


def test_whoever_let_a_goal_go_may_take_it_back_from_whom_a_daemon_chose_as_it_could_before(goals):
    """The page says «any member», and not «a person»: the hub cannot tell them apart (review R23-7)."""
    before, after = goals.released(), goals.released()
    bob = goals.team["bob"]["id"]
    took = goals.send("bob", "goal.revise", {"goal_id": before}, expected_revision=1, target={"participant": bob})
    goals.choose(after)
    back = goals.send("bob", "goal.revise", {"goal_id": after}, expected_revision=2, target={"participant": bob})
    assert took["result"] == back["result"] == "committed" and "overruled" not in took and back["overruled"]["generation"] == 2


def test_no_daemon_overrules_a_choice_and_nothing_but_the_holder_is_changed_by_it(goals):
    goal = goals.released()
    goals.choose(goal)
    assert goals.choose(goal, "ann", 409, revision=2, generation=2)["code"] == "already_chosen"
    assert goals.revise(goal, 2, to="ann", reason="ann knows it")["overruled"]
    record = goals.seen(goal)
    assert (record["objective"], record["stage"]) == ("ship", "")


def test_a_goal_left_for_a_person_is_chosen_for_nobody_and_given_on_by_hand(goals):
    goal = goals.set("bob")["goal_id"]
    goals.send("bob", "goal.release", {"goal_id": goal, "revision": 1, "leave": True})
    goals.earlier(goal, 86_400)
    assert goals.seen(goal)["unheld"]["left"] is True
    assert goals.choose(goal, want=409)["code"] == "left_for_a_person"
    assert "overruled" not in goals.revise(goal, 1, to="cal")
    # LET GO AGAIN without that word, it is anybody's as before.
    goals.send("cal", "goal.release", {"goal_id": goal, "revision": 2})
    assert "left" not in goals.seen(goal)["unheld"]


def test_everybody_reads_whom_a_daemon_chose_on_what_and_whose_choice_was_overruled(goals):
    from collab.protocol import op_line
    goal = goals.released()
    goals.choose(goal)
    goals.revise(goal, 2, to="ann")
    from test_a_promise_says_when_a_goal_is_overdue import _h
    events = goals.client.get("/ext/collab/v1/history?limit=50", headers=_h(goals.team["bob"]["token"])).json()["events"]
    chosen, over = [op_line(e["body"]) for e in events if e["kind"] == "op" and e["body"]["op"]["kind"] == "goal.revise"]
    assert f'goal.revise {goal} r2 · committed · given by a daemon to "cal", with 0 open goals (quota not known): "bob" released it' in chosen
    assert "over the choice of a daemon" in over and "given by a daemon" not in over
    for strange in ({"to": 7}, {"to": "x\x1b[2J", "from": None}):
        line = op_line({"op": {"kind": "goal.revise", "body": {"chosen": {"open_goals": "3", "not_known": 7}}}, "outcome": {
            "chosen": strange, "goal_id": "g_1", "result": "committed"}})
        assert "given by a daemon to" in line and "\x1b" not in line and "open goal" not in line


def test_whoever_changed_a_word_before_a_daemon_chose_did_not_give_the_goal(goals):
    """The choice left the goal's last author standing, for whoever set it. Once any member could change a word, that was
    whoever had: her goal it became, in its new holder's order and to be told of it."""
    goal = goals.released()
    made = goals.send("cal", "intake.create", {"text": "x"})["intake_id"]
    ref, brief = {"intake": {"id": made, "revision": 1}}, {"objective": "other words", "acceptance": ["c"]}
    goals.send("cal", "intake.claim", ref)
    goals.send("cal", "intake.ready", {**ref, **brief})
    assert goals.send("cal", "goal.revise", {"goal_id": goal, **brief}, **ref, expected_revision=1)["revision"] == 2
    goals.choose(goal, by="bob", revision=2)
    seen = goals.seen(goal)
    assert (seen["author"], seen["words_by"]["by"]) == (goals.team["ann"]["id"], goals.team["cal"]["id"])
    with goals.team["store"]._lock:
        assert G._given_by(goals.team["store"]._db, goal) == goals.team["ann"]["id"]
