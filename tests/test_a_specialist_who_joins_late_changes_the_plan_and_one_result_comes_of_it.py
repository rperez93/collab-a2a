"""Scenario 5 of the plan, as ONE STORY (R3.12, with S2.1–S2.3, S2.5, S2.8, S2.11 and S2.12).

«Remote specialist joins late; skills, withdrawal, challenge, raced revisions.» «All peers see the skills;
withdrawal seen; guest's revision accepted; one result with the conflict shown.»

ann asks, hal settles, bob builds, on one machine. An hour in, friday joins from ANOTHER MACHINE – simulated:
its own machine id and home, in this process – with a skill nobody else has. It is given the work of saying
what is to be built, finds its own plan wrong when ann says more, and changes the goal in the moment in which
hal gives that goal to somebody else. hal disputes the new plan, a third decides, and friday stops sharing
its skills. Whole daemons on a real hub on loopback, with stand-in panes and time moved, as in
test_a_request_asks_one_question_and_wakes_nobody_while_it_waits.

WHOSE GOAL A GUEST MAY CHANGE: anybody's, as the plan's 4.3 has it, from a request of its own that was
settled (`server/intake.py`, `committed_goal`). The goal stays with its holder, and whoever had settled the
words is told. Held here as one step, before friday has a goal of its own, so that a change of that rule is seen.
"""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from collab import goal_cli
from collab.client import intake, who_can
from collab.client.hub_client import HubClient, OpRefused
from test_a_goal_is_held_until_what_it_waits_for_is_done import goal
from test_a_request_asks_one_question_and_wakes_nobody_while_it_waits import here_only, team  # noqa: F401 – fixture
from test_the_team_is_looked_after_while_no_dashboard_is_open import back, go

SKILL = "ledger-review"
OLD, NEW = "move invoices to the ledger", "move invoices to the ledger, voided ones too"
FOUND = "move invoices to the ledger, a quarter at a time"
PRIVATE = "the draft for friday alone"


def who_has(team, asker):  # noqa: F811
    """Whom `collab who-can ledger-review` names to `asker` as having it, and what it says of friday."""
    with HubClient(team.live["base"], f"{asker}-token") as hub:
        choice, names, _ = who_can.ask(hub, skill=SKILL, now=team.clock.time())
    said = {names[row.id]: {r.code for r in row.reasons} for row in (*choice.ranked, *choice.others)}
    return {n for n, codes in said.items() if not codes & {"no_skill", "skills_unknown", "skills_private", "skill_withdrawn"}}, \
        said.get("friday")


@pytest.fixture
def story(team, monkeypatch):  # noqa: F811
    from collab import runtime_settings, skills
    from test_a_request_asks_one_question_and_wakes_nobody_while_it_waits import MACHINE
    team.fridays, team.friday_shares, real = [SKILL, "tidy"], True, runtime_settings.get
    away = "m_00000000000000ff"

    # EACH MACHINE'S OWN SKILLS AND SETTING, by whose code asks: this process has one home and one settings file.
    monkeypatch.setattr(skills, "can_be_listed", lambda env=None: True)
    monkeypatch.setattr(skills, "installed_list", lambda env=None: [
        {"name": n, "description": "x"} for n in (team.fridays if MACHINE.get() == away else ["tidy"])])
    monkeypatch.setattr(runtime_settings, "get", lambda name, *a, **kw: (team.friday_shares if MACHINE.get() == away else True)
                        if name == "share_skill_list" else real(name, *a, **kw))
    team.away = away
    return team


def shown(team, who, made, capsys):  # noqa: F811
    capsys.readouterr()
    assert goal_cli.run(said("show", made), team.profiles[who]) == 0
    return capsys.readouterr().out


def said(action, goal_id="", **more):
    """The arguments of `collab goal ACTION …`, as its parser gives them."""
    return SimpleNamespace(goal_action=action, goal_id=goal_id, **{"json": False, "reason": "", "note": "", "revision": None, "to": None, **more})


@here_only
def test_a_late_guests_skills_are_seen_its_revision_stands_and_the_goal_is_done_once(story, capsys, monkeypatch):
    team, kept = story, {}  # noqa: F811

    def life(daemons):
        with HubClient(team.live["base"], "ann-token") as hub:
            hub._request("POST", "/ext/collab/v1/rooms", json={"name": "plans", "private": True,
                                                               "members": [team.people["hal"].id]})
            hub._request("POST", "/ext/collab/v1/messages", json={"kind": "chat", "text": PRIVATE, "room": "plans"})
        first = goal(team, "bob", OLD)
        team.until(lambda: team.handed("bob", OLD), "the goal before bob")
        go(team, daemons, 3600, 60)
        assert who_has(team, "ann") == (set(), None)

        # IT JOINS, from elsewhere. Everybody learns what it can do, and it learns of everybody.
        team.join("friday", machine_id=team.away)
        friday = back(team, daemons, "friday")
        go(team, daemons, 60)
        for asker in ("ann", "hal", "bob"):
            assert who_has(team, asker)[0] == {"friday"}, asker
        with HubClient(team.live["base"], "friday-token") as hub:
            roster = {p["name"]: p for p in hub.snapshot()["participants"]}
            assert {p["name"] for p in hub.capabilities()["participants"]} >= {"ann", "hal", "bob", "friday"}
            assert PRIVATE not in str([e.text for e in hub.history(limit=500)]) and "plans" not in hub.rooms()
        assert roster["friday"]["machine_id"] == team.away != roster["bob"]["machine_id"]
        assert all(roster[n]["skills_count"] for n in ("ann", "hal", "bob")), roster

        # HAL'S GOAL IS ITS TO CHANGE TOO, though not by naming a request that is not its own, and not to take it from
        # bob: bob is handed the new words as friday's, and hal is told, once, that they are not hal's any more.
        asked = team.rows("SELECT intake_id FROM intake_goals")[0][0]
        with pytest.raises(OpRefused, match="unknown_intake"):
            team.op("friday", "goal.revise", {"goal_id": first, "objective": FOUND, "acceptance": ["c"]},
                    intake={"id": asked, "revision": 1}, expected_revision=1)
        found = intake.create(team.profiles["friday"], FOUND, to=team.people["friday"].id)["id"]
        intake.claim(team.profiles["friday"], found)
        assert intake.ready(team.profiles["friday"], found, FOUND, ["c"])["result"] == "ready"
        assert goal_cli.run(said("revise", first, intake=found, pr=[], commit=[], revision=1), team.profiles["friday"]) == 0
        team.until(lambda: team.handed("bob", FOUND), "what friday made of hal's goal before bob")
        assert 'from "friday"' in team.handed("bob", FOUND)[0]
        team.until(lambda: team.lines("hal", "changed what goal"), "hal told of it")
        with HubClient(team.live["base"], "ann-token") as hub:
            now = hub.goal(first)
        assert (now["revision"], now["state"], now["holder"]) == (2, "active", team.people["bob"].id)
        goal_cli.run(said("cancel", first, reason="friday's to say"), team.profiles["hal"])

        # ANN ASKS FRIDAY, who settles it for bob.
        asked = intake.create(team.profiles["ann"], f"please {OLD}", to=team.people["friday"].id)["id"]
        intake.claim(team.profiles["friday"], asked)
        assert intake.ready(team.profiles["friday"], asked, OLD, ["c"])["result"] == "ready"
        assert goal_cli.run(said("set", intake=asked, to="bob"), team.profiles["friday"]) == 0
        made = team.goals(asked)[0][0]
        team.until(lambda: team.handed("bob", f"Collab goal {made}"), "friday's goal before bob")

        # THE PLAN IS WRONG: bob lets it go, ann says what was missing, friday settles that. THE SAME MOMENT: hal
        # gives the goal on as it is, friday changes it, and both have read revision 1. The guest's stands; hal's is
        # kept aside, and shown to those two alone, to each as whose it is.
        team.op("bob", "goal.release", {"goal_id": made, "revision": 1, "reason": "it drops the voided ones"})
        intake.change(team.profiles["ann"], asked, f"please {NEW}")
        assert intake.ready(team.profiles["friday"], asked, NEW, ["c"])["result"] == "ready"
        both, turn, submit = threading.Barrier(2), threading.Event(), HubClient.submit_op
        came = {}

        def in_order(hub, op, *a, **kw):
            if op["kind"] != "goal.revise" or len(came) == 2:
                return submit(hub, op, *a, **kw)
            both.wait(20)                                               # each has read the goal it changes
            if "objective" not in op["body"]:
                assert turn.wait(20)
            answer = submit(hub, op, *a, **kw)
            came["friday" if "objective" in op["body"] else "hal"] = answer["operation"]
            turn.set()
            return answer
        with monkeypatch.context() as m:
            m.setattr(HubClient, "submit_op", in_order)
            other = threading.Thread(target=goal_cli.run, args=(said("give", made, to="ann"), team.profiles["hal"]))
            other.start()
            assert goal_cli.run(said("set", intake=asked, to="bob"), team.profiles["friday"]) == 0
            other.join(30)
        assert (came["friday"]["result"], came["friday"]["revision"], came["hal"]["result"]) == ("committed", 2, "conflict"), came
        kept["aside"] = {who: next((line.partition(" (conflict, on r1)")[0].rsplit(" ", 1)[0].strip() for line in shown(
            team, who, made, capsys).splitlines() if "(conflict, on r1)" in line), "") for who in ("friday", "hal", "ann", "bob")}
        team.until(lambda: team.handed("bob", NEW), "the changed goal before bob")

        # THE CHALLENGE: friday and hal disagree in the open, hal disputes it, and one of the others decides.
        seq = 0
        for who, text in (("hal", "voided ones do not belong in the ledger"), ("friday", "the totals are wrong without them")):
            with HubClient(team.live["base"], f"{who}-token") as hub:
                seq = hub._request("POST", "/ext/collab/v1/messages", json={"kind": "chat", "text": text, "thread": "voided"})["seq"]
        team.op("hal", "dispute.open", {"thread": "voided", "seq": seq, "question": "do voided ones belong there?",
                                        "options": ["yes", "no"], "evidence": []})
        judges = {}
        for who in ("ann", "hal", "bob", "friday"):
            with HubClient(team.live["base"], f"{who}-token") as hub:
                judges.update({who: row for row in hub.disputes() if row["yours"]})
        (judge, row), = judges.items()
        assert judge in ("ann", "bob"), "one of the two who disagree decides it"
        team.op(judge, "decision.record", {"dispute": row["id"], "revision": row["revision"], "chosen": "yes", "rationale": "the totals"})
        go(team, daemons, 120)

        # AND WITHDRAWS: first the skill, then the whole list. Nobody is told it is there any more.
        team.fridays = ["tidy"]
        go(team, daemons, 660, 30)                          # they are looked for again every ten minutes
        assert {asker: who_has(team, asker)[0] for asker in ("ann", "hal", "bob")} == {n: set() for n in ("ann", "hal", "bob")}
        assert "no_skill" in who_has(team, "ann")[1]
        team.friday_shares = False
        go(team, daemons, 60)
        assert "skills_private" in who_has(team, "bob")[1], who_has(team, "bob")

        # ONE RESULT, of the plan as friday left it, and somebody else's word that it is right.
        done = team.op("bob", "goal.complete", {"goal_id": made, "revision": 2, "evidence": [
            {"id": "e1", "kind": "commit", "sha": "abc1234"}]})
        assert done["result"] in ("reported", "noted"), done
        assert goal_cli.run(said("verify", made, result="verified"), team.profiles["friday"]) == 0
        go(team, daemons, 120)
        assert team.rows(f"SELECT revision, state, json_extract(record, '$.objective') FROM goals WHERE goal_id='{made}'") == [
            (2, "verified", NEW)]
        team.leave(daemons.pop("friday"))
        friday.result(30)

    team.live_with(life, 600)
    assert kept["aside"] == {
        "friday": "hal's edit, kept aside because yours was first:", "hal": "your kept-aside edit", "ann": "", "bob": ""}
    # HANDED OVER ONCE EACH: hal's goal and what friday made of it, friday's own and what it became; to nobody but bob.
    assert [OLD, FOUND, OLD, NEW] == [next(text for text in (NEW, FOUND, OLD) if text in line) for line in team.handed("bob", "")]
    assert len(team.lines("hal", "changed what goal")) == 1, "told once"
    assert {who: len(team.handed(who, "")) for who in ("ann", "hal", "friday")} == {"ann": 0, "hal": 0, "friday": 0}
    assert team.rows("SELECT COUNT(*) FROM goals WHERE state != 'cancelled'") == [(1,)]
