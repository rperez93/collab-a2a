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


def _change(team, goal, who="ann", words=NEW, evidence=()):  # noqa: F811
    """What a member types: a request to itself, settled by itself, and the goal named."""
    made = intake.create(team.profiles[who], words, to=team.people[who].id)["id"]
    intake.claim(team.profiles[who], made)
    assert intake.ready(team.profiles[who], made, words, ["c"])["result"] == "ready"
    argv = cli.build_parser().parse_args(["goal", "revise", goal, "--intake", made, *evidence])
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
    assert _change(team, kept["goal"], "cal") == _change(team, kept["goal"], "cal", "zqTWICE") == 0
    team.live_with(lambda daemons: (team.until(lambda: team.lines("hal", "Collab check: "), "the change"), team.quiet(daemons)))
    [line] = team.lines("hal", "Collab check: ")
    assert "(revision 3)" in line


def test_a_request_that_is_not_settled_changes_nothing_and_says_so(team, capsys):  # noqa: F811
    def life(daemons):
        goal = _goal(team, "bob")
        made = intake.create(team.profiles["ann"], NEW, to=team.people["ann"].id)["id"]
        intake.claim(team.profiles["ann"], made)
        assert goal_cli.run(SimpleNamespace(goal_action="revise", goal_id=goal, intake=made, reason="", pr=[], commit=[], json=False),
                            team.profiles["ann"]) == 1
        said = capsys.readouterr()
        assert "not ready" in said.err + said.out

        assert team.rows(f"SELECT revision FROM goals WHERE goal_id='{goal}'") == [(1,)]

    team.live_with(life, 200)
