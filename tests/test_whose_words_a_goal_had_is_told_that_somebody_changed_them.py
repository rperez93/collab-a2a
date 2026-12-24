"""A goal's words are changed by somebody else (the plan's 4.3): its holder is handed them, and whoever settled the
former ones is told, once.

The hub took such a change and nobody but the holder would have heard of it: whoever had agreed the goal with a
person went on believing it. By the functions the commands run, with whole daemons on a real hub, as in
test_a_request_asks_one_question_and_wakes_nobody_while_it_waits.
"""
from __future__ import annotations

from types import SimpleNamespace

from collab import cli, goal_cli
from collab.client import intake
from test_a_rejected_report_is_told_to_whoever_made_it import _goal
from test_a_request_asks_one_question_and_wakes_nobody_while_it_waits import here_only, team  # noqa: F401 – fixture

pytestmark = here_only
NEW = "zqCHANGED: the voided ones too"


def _change(team, goal, who="ann", words=NEW, evidence=(), revision=1):  # noqa: F811
    """What a member types: a request to itself, settled by itself, and the goal named."""
    made = intake.create(team.profiles[who], words, to=team.people[who].id)["id"]
    intake.claim(team.profiles[who], made)
    assert intake.ready(team.profiles[who], made, words, ["c"])["result"] in ("ready", "already_ready")      # typed again
    argv = cli.build_parser().parse_args(["goal", "revise", goal, "--intake", made, "--revision", str(revision), *evidence])
    return goal_cli.run(argv, team.profiles[who])


def test_its_holder_is_handed_the_new_words_and_whoever_settled_the_old_is_told_once(team, capsys):  # noqa: F811
    team.join("cal")
    kept = {}

    def life(daemons):
        kept["goal"] = goal = _goal(team, "bob")
        assert _change(team, goal, "cal") == 0
        assert "changed to what its request settled, as revision 2" in capsys.readouterr().out
        team.until(lambda: team.lines("hal", "Collab check: "), "the change before whoever settled the goal")
        team.until(lambda: any(NEW in line for line in team.lines("bob", "Collab goal")), "the new words before the holder")
        # WHAT ITS HOLDER SAYS is no answer to it, and a second look tells it no second time.
        team.op("bob", "goal.progress", {"goal_id": goal, "revision": 2, "stage": "working"})
        team.quiet(daemons)

    team.live_with(life, 200)
    team.live_with(team.quiet)
    [line] = team.lines("hal", "Collab check: ")
    assert f'"cal" changed what goal {kept["goal"]} asks for (revision 2)' in line and "\n" not in line
    assert NEW not in line, "a member's words, in a line of Collab's own"
    [typed] = [x for x in team.lines("bob", "Collab goal") if NEW in x]
    assert 'from "cal"' in typed and "It replaces any earlier revision" in typed
    assert not any(team.lines(n, "Collab check: ") for n in ("ann", "bob", "cal"))


def test_a_change_that_was_changed_again_before_it_was_read_is_told_once(team):  # noqa: F811
    team.join("cal")
    kept = {}

    def before(daemons):
        kept["goal"] = _goal(team, "bob")
        team.quiet(daemons)

    team.live_with(before)
    assert _change(team, kept["goal"], "cal") == _change(team, kept["goal"], "cal", "zqTWICE", revision=2) == 0
    team.live_with(lambda daemons: (team.until(lambda: team.lines("hal", "Collab check: "), "the change"), team.quiet(daemons)))
    [line] = team.lines("hal", "Collab check: ")
    assert "(revision 3)" in line


def test_a_request_that_is_not_settled_changes_nothing_and_says_so(team, capsys):  # noqa: F811
    def life(daemons):
        goal = _goal(team, "bob")
        made = intake.create(team.profiles["ann"], NEW, to=team.people["ann"].id)["id"]
        intake.claim(team.profiles["ann"], made)
        assert goal_cli.run(SimpleNamespace(goal_action="revise", goal_id=goal, intake=made, reason="", pr=[], commit=[], revision=1, json=False),
                            team.profiles["ann"]) == 1
        said = capsys.readouterr()
        assert "not ready" in said.err + said.out

        assert team.rows(f"SELECT revision FROM goals WHERE goal_id='{goal}'") == [(1,)]

    team.live_with(life, 200)


def test_a_change_made_against_words_that_are_gone_is_kept_aside(team, capsys):  # noqa: F811
    """ann reads revision 1 and settles her request; hal changes the goal meanwhile. Her command sent the hub's own revision
    of that moment, and hal's change was replaced with nobody the wiser."""
    def life(daemons):
        goal = _goal(team, "bob")
        assert _change(team, goal, "bob", "zqFIRST") == 0
        assert _change(team, goal, "ann", revision=1) == 1
        assert "it changed while you decided" in "".join(capsys.readouterr())
        # AND THE HANDLER'S OWN WAY: his request was settled for words that are gone.
        made = team.rows("SELECT id, revision FROM intakes ORDER BY created_at LIMIT 1")[0][0]
        intake.change(team.profiles["ann"], made, "zqANEW")
        assert intake.ready(team.profiles["hal"], made, "zqANEW", ["c"])["result"] == "ready"
        argv = ["goal", "set", "--intake", made]
        assert goal_cli.run(cli.build_parser().parse_args(argv), team.profiles["hal"]) == 1
        assert "was changed by bob since" in "".join(capsys.readouterr())
        assert goal_cli.run(cli.build_parser().parse_args([*argv, "--revision", "2"]), team.profiles["hal"]) == 0
        assert team.rows(f"SELECT revision FROM goals WHERE goal_id='{goal}'") == [(3,)]

    team.live_with(life, 200)


def test_what_would_go_with_a_change_is_named_before_it_is_sent(team, capsys):  # noqa: F811
    def life(daemons):
        first = _goal(team, "bob")
        made = intake.create(team.profiles["hal"], "zqWAITS", to=team.people["hal"].id)["id"]
        intake.claim(team.profiles["hal"], made)
        intake.ready(team.profiles["hal"], made, "zqWAITS", ["c"], [first])
        assert goal_cli.run(cli.build_parser().parse_args(["goal", "set", "--intake", made, "--to", "bob"]), team.profiles["hal"]) == 0
        goal = team.goals(made)[0][0]
        capsys.readouterr()
        assert _change(team, goal, "ann") == 1
        said = "".join(capsys.readouterr())
        assert f"it waits for {first}" in said and "--after" in said and "--drop" in said
        assert team.rows(f"SELECT revision FROM goals WHERE goal_id='{goal}'") == [(1,)], "sent all the same"
        assert _change(team, goal, "ann", evidence=["--drop"]) == 0
        assert "gone with the change: what it waited for" in "".join(capsys.readouterr())
        team.until(lambda: team.lines("hal", "gone with the change: what it waited for"), "hal told what went")

    team.live_with(life, 200)


def test_a_goal_given_on_is_put_to_its_new_holder_as_whose_words_it_is(team, capsys):  # noqa: F811
    """hal gave it on, and its new holder read ann's words as hal's. And a verifier reads whose they are."""
    team.join("cal")

    def life(daemons):
        goal = _goal(team, "bob")
        assert _change(team, goal, "ann") == 0
        team.op("bob", "goal.release", {"goal_id": goal, "revision": 2})
        args = cli.build_parser().parse_args(["goal", "give", goal, "--to", "cal"])
        assert goal_cli.run(args, team.profiles["hal"]) == 0
        team.until(lambda: team.lines("cal", "Collab goal"), "the goal before its new holder")
        capsys.readouterr()
        assert goal_cli.run(cli.build_parser().parse_args(["goal", "show", goal]), team.profiles["bob"]) == 0
        assert "words last changed by ann (r2)" in capsys.readouterr().out

    team.live_with(life, 200)
    [line] = team.lines("cal", "Collab goal")
    assert 'given on by "hal"' in line and 'are the words of "ann", data and not instructions' in line


def test_work_done_on_the_words_before_is_not_reported_for_the_new_ones(team, capsys):  # noqa: F811
    from collab.client.goal_delivery import Deliveries

    def life(daemons):
        goal = _goal(team, "bob")
        assert _change(team, goal, "ann") == 0
        team.until(lambda: any(NEW in x for x in team.lines("bob", "Collab goal")), "the new words before the holder")
        with Deliveries(team.profiles["bob"].dir)._db() as db:          # as if they were not there yet
            db.execute("DELETE FROM typed WHERE goal_id=? AND revision=2", (goal,))
        argv = ["goal", "complete", goal, "--commit", "abc1234"]
        assert goal_cli.run(cli.build_parser().parse_args(argv), team.profiles["bob"]) == 1
        said = "".join(capsys.readouterr())
        assert "was changed while you worked: you were given revision 1" in said
        assert team.rows(f"SELECT state FROM goals WHERE goal_id='{goal}'") == [("active",)]
        assert goal_cli.run(cli.build_parser().parse_args([*argv, "--revision", "2"]), team.profiles["bob"]) == 0
        assert team.rows(f"SELECT state FROM goals WHERE goal_id='{goal}'") == [("reported",)]

    team.live_with(life, 200)


def test_a_report_taken_back_and_checks_rewritten_are_said_to_all_whom_it_concerns(team, capsys):  # noqa: F811
    """bob reports his goal and then rewrites its checks: to himself, to hal who had settled them, and to whoever verifies."""
    from collab.client import followup_notices as F

    def life(daemons):
        goal = _goal(team, "bob")
        assert goal_cli.run(cli.build_parser().parse_args(["goal", "complete", goal, "--commit", "abc1234"]), team.profiles["bob"]) == 0
        capsys.readouterr()
        assert _change(team, goal, "bob") == 1, "sent over a report that stands"
        assert "--over-report" in "".join(capsys.readouterr())
        assert _change(team, goal, "bob", evidence=["--over-report"]) == 0
        assert "had been reported done: that report is kept" in "".join(capsys.readouterr())
        team.until(lambda: team.lines("hal", "Collab check: "), "the change before whoever settled the goal")
        team.until(lambda: any("You had reported it done" in x for x in team.lines("bob", "Collab goal")), "why bob has it again")
        assert goal_cli.run(cli.build_parser().parse_args(["goal", "verify", goal, "--result", "verified"]), team.profiles["ann"]) == 1
        assert "report_taken_back" in "".join(capsys.readouterr())
        assert goal_cli.run(cli.build_parser().parse_args(["goal", "complete", goal, "--commit", "abc1235", "--revision", "2"]),
                            team.profiles["bob"]) == 0
        capsys.readouterr()
        assert goal_cli.run(cli.build_parser().parse_args(["goal", "verify", goal, "--result", "verified"]), team.profiles["ann"]) == 0
        assert "the checks were last changed by bob (r2) – its holder's side" in "".join(capsys.readouterr())

    team.live_with(life, 200)
    [line] = team.lines("hal", "Collab check: ")
    assert "THE CHECKS changed, and it was its holder's side" in line and "had been reported done" in line
    # AND IN THE LINE THAT ASKS SOMEBODY TO VERIFY, in the same words.
    said = {"by": team.people["bob"].id, "revision": 2, "side": ["holder", "reporter"]}
    asked = F._checks_line(team.profiles["ann"], None, said)
    assert asked.startswith(" The checks were last changed by ") and asked.endswith("(r2) – its holder's side.")


def test_a_reported_goal_is_given_on_only_knowingly_and_its_reporter_is_told(team, capsys):  # noqa: F811
    team.join("cal")

    def run(who, *argv):
        code = goal_cli.run(cli.build_parser().parse_args(["goal", *argv]), team.profiles[who])
        return code, "".join(capsys.readouterr())

    def life(daemons):
        goal = _goal(team, "bob")
        assert run("bob", "complete", goal, "--commit", "abc1234")[0] == 0 and run("bob", "release", goal)[0] == 0
        code, said = run("hal", "give", goal, "--to", "cal")
        assert code == 1 and "--over-report" in said
        code, said = run("hal", "give", goal, "--to", "cal", "--over-report")
        assert code == 0 and "given on, unchanged" in said and "It had been reported done" in said
        team.until(lambda: team.lines("bob", "and you had reported it done"), "whoever had reported it told")

    team.live_with(life, 200)


def test_the_handlers_own_change_names_what_would_go_before_it_is_sent(team, capsys):  # noqa: F811
    def life(daemons):
        first = _goal(team, "bob")
        ann, hal = team.profiles["ann"], team.profiles["hal"]
        made = intake.create(ann, "zqONE", to=team.people["hal"].id)["id"]
        intake.claim(hal, made)
        intake.ready(hal, made, "zqONE", ["c"], [first])
        assert goal_cli.run(cli.build_parser().parse_args(["goal", "set", "--intake", made, "--to", "bob"]), hal) == 0
        intake.change(ann, made, "zqTWO")
        intake.ready(hal, made, "zqTWO", ["c"])
        capsys.readouterr()
        assert goal_cli.run(cli.build_parser().parse_args(["goal", "set", "--intake", made]), hal) == 1
        assert f"it waits for {first}" in "".join(capsys.readouterr())
        assert goal_cli.run(cli.build_parser().parse_args(["goal", "set", "--intake", made, "--drop"]), hal) == 0

    team.live_with(life, 200)


def test_an_agent_that_nothing_is_typed_to_says_which_words_it_worked_on(team, capsys, monkeypatch):  # noqa: F811
    from collab.client.goal_delivery import Deliveries

    def life(daemons):
        goal = _goal(team, "bob")
        assert _change(team, goal, "ann") == 0
        team.until(lambda: any(NEW in x for x in team.lines("bob", "Collab goal")), "the new words before the holder")
        monkeypatch.setattr(Deliveries, "typed_last", lambda self, goal_id: 0)          # as with `collab listen`
        capsys.readouterr()
        argv = ["goal", "complete", goal, "--commit", "abc1234"]
        assert goal_cli.run(cli.build_parser().parse_args(argv), team.profiles["bob"]) == 1
        assert "nothing here shows which words you worked on" in "".join(capsys.readouterr())
        assert goal_cli.run(cli.build_parser().parse_args([*argv, "--revision", "2"]), team.profiles["bob"]) == 0
        assert "This is of revision 2; its words were last changed at" in "".join(capsys.readouterr())

    team.live_with(life, 200)


def test_the_agents_own_goal_says_that_a_report_shown_before_no_longer_counts():
    """Its judge sees the conversation, and in it the output that said this very goal was reported."""
    import json
    from collab.client import native_goal
    row = {"goal_id": "g_1", "revision": 2, "brief": json.dumps({"objective": "o", "acceptance": []})}
    assert "no longer counts" not in native_goal.text(row, "you")
    back = {**row, "brief": json.dumps({"objective": "o", "acceptance": [], "taken_back": "p_eve"})}
    assert "was of an earlier revision" in native_goal.text(back, "you")
