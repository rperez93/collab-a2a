"""Why a goal needs a person, by what that person has: the strip as it is drawn, and the command it names.

The line was tested as the daemon makes it. The dashboard draws one row, cut at the terminal's width, and no command
printed the rest: at 80, at 120 and at 200 columns the reason of a refused choice ended before it had begun.
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from collab import goal_cli
from collab.client import daemon_files, dashboard as D, followup as F, operations
from collab.client.daemon_files import DaemonPaths, read_status
from test_a_goal_is_held_until_what_it_waits_for_is_done import goal, said
from test_a_request_asks_one_question_and_wakes_nobody_while_it_waits import here_only, team  # noqa: F401 – fixtures
from test_daemons_that_each_choose_give_a_goal_on_once import choosing, released, rounds  # noqa: F401 – fixture
from test_the_dashboard_survives_a_hostile_session import T, World


def line(goal_id, why="choice_refused"):
    return F.SENTENCES[(F.HUMAN, "")].format(subject=goal_id, condition="goal unheld", reason=F.WHY[why][0].upper() + F.WHY[why][1:])


@pytest.mark.parametrize("width,height", [(80, 24), (120, 40)])
def test_the_strip_says_which_goal_and_the_command_that_says_why(tmp_path, width, height):
    viewer = T.Tui(World(tmp_path), view="dashboard")
    model = viewer.model
    model.snapshot, model.events, model.own_stats = {"participants": [{"id": "p_me", "name": "me"}]}, [], {}
    model.status = {"review": {"needs_person": [line("g_48166af9")]}}
    [strip] = [text for _, _, text, _ in D.frame(viewer, width, height) if "NEEDS YOU" in text]
    assert "g_48166af9 needs a person · collab goal show g_48166af9" in strip, strip


@here_only
def test_a_daemon_that_is_refused_tells_its_person_why_on_the_screen_and_by_the_command(choosing, monkeypatch, capsys):  # noqa: F811
    """From the hub's refusal to what is read: a whole daemon's own line, its own status file, and the command as it is
    typed. The refusal alone is a stand-in. Nobody else's machine says it, and a daemon that is gone says nothing."""
    team, real = choosing, operations.submit
    monkeypatch.setattr(operations, "submit", lambda profile, op: {"state": "refused", "code": "assigning_off"}
                        if "chosen" in op["body"] else real(profile, op))

    def show(who, goal_id):
        said(capsys)
        assert goal_cli.run(SimpleNamespace(goal_action="show", goal_id=goal_id, json=False), team.profiles[who]) == 0
        return said(capsys)

    def life(daemons):
        made = released(team, "do A")
        other = goal(team, "bob", "do B")
        rounds(team, daemons)
        told = [who for who in daemons if "put to you here" in show(who, made)]
        assert len(told) == 1, "its reviewer's person, and that one alone"
        whole = " ".join(show(told[0], made).split())
        assert f"put to you here: goal unheld. {F.WHY['choice_refused'][0].upper()}{F.WHY['choice_refused'][1:]}." in whole, whole
        assert "put to you here" not in show(told[0], other)
        viewer = T.Tui(World(team.profiles[told[0]].dir), view="dashboard")
        viewer.model.status = read_status(team.profiles[told[0]])
        # Each thing begins a row of its own now, and this one is not the first.
        strip = " ".join(text for y, _, text, _ in D.frame(viewer, 200, 40) if 2 <= y < 7)
        assert f"{made} needs a person · collab goal show {made} · " in strip, strip
        kept.update(made=made, told=told[0])
    kept = {}
    team.live_with(life, 400)
    monkeypatch.setattr(daemon_files, "DEAD_AFTER", -1e9)
    with_hub = goal_cli._to_a_person(team.profiles[kept["told"]], kept["made"])
    assert with_hub == [], "a daemon that is gone went on asking"


@pytest.mark.parametrize("status", ["[]", "7", '{"review": 7}', '{"review": {"needs_person": 7}}', '{"review": {"needs_person": [7]}}', "{"])
def test_a_status_file_that_says_something_else_keeps_no_goal_from_being_shown(tmp_path, status):
    path = DaemonPaths(tmp_path).status
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(status.replace('{"review"', f'{{"state": "live", "heartbeat": {time.time()}, "review"'))
    assert goal_cli._to_a_person(SimpleNamespace(dir=tmp_path), "g_1") == []
