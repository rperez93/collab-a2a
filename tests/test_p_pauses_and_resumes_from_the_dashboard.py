"""Key `p` pauses new work for everybody and lets it start again; `u` takes the last layout change back.

`p` only said which command to type. The faults now: one key, or a pasted line, that stops everybody's work; a pause without a reason; an
Enter meant for a pause that lifts somebody else's; a second way to pause, which would refuse less than the command does; and an answer
printed across the screen."""
from __future__ import annotations

import time

import pytest

from collab import goal_cli
from collab.client import dashboard as D
from collab.client import pausing
from collab.client import tui as T
from test_a_answers_the_question_on_the_dashboard import world  # noqa: F401 – fixture
from test_the_dashboard_answers_the_five_questions import _isolated, _paint  # noqa: F401 – fixture
from test_the_dashboard_shows_private_intake import hub  # noqa: F401 – fixture
from test_the_dashboard_shows_private_intake import _viewer as hub_viewer

NOW = 1_800_000_000.0
ENTER, ESC, YES = [10], [27], [ord("y")]


@pytest.fixture()
def desk(world, monkeypatch):  # noqa: F811
    world.asked, world.answer = [], (0, "✓ the session is paused for everybody: no new goal, launch or wake starts (policy revision 3)   [op_1234567890abcdef]")

    def pause(profile, action, reason, ok, fail, also=None):
        world.asked.append((action, reason))
        (ok if world.answer[0] == 0 else fail)(world.answer[1])
        return world.answer[0]
    monkeypatch.setattr(goal_cli, "pause", pause)
    world.model.snapshot["paused"] = None
    world.foot = lambda width=120, height=40: _paint(world, width, height, now=NOW).splitlines()[-1].strip()
    return world


@pytest.mark.parametrize("size", [(120, 40), (80, 24)])
def test_p_asks_why_shows_the_reason_back_and_y_pauses(desk, size):
    desk.press("p")
    assert ("pause new goals, launches and wakes for everybody" if size[0] == 120 else "pause for everybody") in desk.foot(*size) and "why?" in desk.foot(*size) and not desk.asked, "one key stopped everybody's work"
    desk.press("release freeze, señor")
    assert "release freeze, señor▏" in desk.foot(*size) and "Enter" in desk.foot(*size) and "Esc" in desk.foot(*size)
    desk.press(ENTER)
    assert desk.foot(*size) == "pause for everybody: “release freeze, señor”? y: yes · Esc: no" and not desk.asked
    desk.press(YES)
    said = desk.settled()
    assert desk.asked == [("pause", "release freeze, señor")]
    assert said == "paused for everybody: no new goal, launch or wake starts · p lifts it"
    assert desk.foot(*size) == said, "its end, what the key does now, is cut off"


def test_the_end_of_a_long_reason_stays_in_sight(desk):
    desk.press("p" + "because of the release that " * 6 + "ENDS")
    assert "ENDS▏ · Enter · Esc" in desk.foot(80, 24)
    desk.press("x" * 400)
    assert len(desk.dash.prompt) == pausing.MAX_REASON


def test_without_a_reason_nothing_is_paused_and_esc_changes_nothing(desk):
    desk.press("p  ")
    desk.press(ENTER)
    assert not desk.asked and "say why" in desk.foot() and desk.dash.prompt is not None
    assert desk.foot(80, 24).endswith("Esc: do not pause"), "how to get out of it was cut off at 80 columns"
    desk.press(ESC)
    assert desk.dash.prompt is None and desk.foot() == "nothing was changed" and not desk.asked


def test_while_it_is_paused_p_asks_whether_work_may_start_again(desk):
    desk.model.snapshot["paused"] = {"by": "friday", "reason": "freeze"}
    assert "p resume" in desk.foot() and "p pause" not in desk.foot()
    desk.press("p")
    assert desk.foot(80, 24).endswith("wakes start again? y: yes · Esc: no") and not desk.asked
    desk.press(ENTER)
    assert "start again?" in desk.foot() and not desk.asked, "Enter ends a message, and is no yes"
    desk.press("no, y")
    assert desk.foot(80, 24) == "that was no answer · Enter or Esc: nothing changes" and not desk.asked, "a letter of something else said yes"
    desk.press(ENTER)
    assert desk.dash.prompt is None and desk.foot() == "nothing was changed"
    desk.press("p")
    desk.press(ESC)
    assert not desk.asked
    desk.answer = (0, "✓ goals, launches and wakes may start again (policy revision 4)   [op_1]")
    desk.press("p")
    desk.press(YES)
    assert desk.settled() == "new goals, launches and wakes may start again" and desk.asked == [("resume", "")]


@pytest.mark.parametrize("now, keys, result, words", [
    (None, b"pwhy\n", "the session was already paused (policy revision 3)", "it was paused already · p lifts it"),
    ({"by": "x"}, b"p", "the session was not paused (policy revision 3)", "it was not paused")])
def test_an_answer_that_nothing_changed_is_said_as_that(desk, now, keys, result, words):
    desk.model.snapshot["paused"], desk.answer = now, (0, result)
    desk.press(list(keys))
    desk.press(YES)
    assert desk.settled() == words


def test_pressed_again_at_once_it_goes_by_the_answer_and_not_by_the_file(desk, monkeypatch):
    """The listener writes the roster some seconds later. In a real session the second `p` asked for the reason of another pause."""
    now = [1000.0]
    monkeypatch.setattr(pausing.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(pausing.answering, "alone", lambda _tui: True)
    desk.press("pfreeze\ny")
    desk.settled()
    assert desk.model.snapshot["paused"] is None
    desk.press("p")
    assert "start again" in desk.foot()
    desk.press(ESC)
    now[0] += pausing.ANSWER_S
    desk.press("p")
    assert "why?" in desk.foot(), "somebody lifted it since, and the file says so; and the screen asks what Enter would do"


def test_everybody_reads_since_when(desk):
    from collab.client.panels import needs_you
    at = NOW - 600
    for when, words in ((at, time.strftime("since %H:%M", time.localtime(at))), (at - 86400 * 2, time.strftime("since %Y-%m-%d %H:%M", time.localtime(at - 86400 * 2)))):
        desk.model.snapshot["paused"] = {"by": "p_c", "reason": "freeze", "at": when}
        assert f"paused by claude-1: “freeze” · {words} · no new goal" in needs_you.paused(D.context(desk, now=NOW))
    for junk in (None, True, "10:34", -1, 1e300):
        desk.model.snapshot["paused"] = {"by": "p_c", "reason": "freeze", "at": junk}
        assert needs_you.paused(D.context(desk, now=NOW)).startswith("paused by claude-1: “freeze” · no new goal"), junk


def test_what_it_asks_is_fixed_as_the_line_opens(desk):
    """Somebody else pauses while the reason is being written: the yes is for a pause and lifts nobody's."""
    desk.press("pmine")
    desk.model.snapshot = {**desk.model.snapshot, "paused": {"by": "friday", "reason": "theirs"}}
    desk.press("\ny")
    desk.settled()
    assert desk.asked == [("pause", "mine")]


def test_a_line_that_comes_all_at_once_pauses_nothing(desk):
    desk.press("stop, please pause it\n", apart=0.001)
    assert desk.dash.prompt is None and not desk.asked, "a letter inside it is no key"
    desk.settled()                                              # its `s` and `c` may have been
    desk.press("h")
    desk.press("elp", apart=0.001)
    assert desk.dash.prompt is None, "its last letter opened the question, and no key came after it to close it"
    desk.press("p")                                             # the first letter of a line comes long after the key before it
    assert desk.dash.prompt is not None
    desk.press("lease pause it\n", apart=0.001)
    assert not desk.asked and desk.dash.prompt is None, "what its first letter opened stays open for the person's own next keys"
    assert "came all at once" in desk.foot()
    desk.model.snapshot["paused"] = {"by": "friday", "reason": "freeze"}
    desk.press("p")
    desk.press("y", apart=0.001)
    assert not desk.asked and desk.dash.prompt is None, "nor does one lift a pause"
    desk.model.snapshot["paused"] = None
    desk.press("pa")
    desk.press("ll of it\nat once\n", apart=0.001)
    assert not desk.asked and desk.dash.prompt.split() == ["all", "of", "it", "at", "once"]


@pytest.mark.parametrize("now", [None, {"by": "friday", "reason": "freeze"}])
def test_a_message_typed_into_the_wrong_pane_pauses_nothing_and_lifts_nothing(desk, now):
    """«please stop» for an agent, typed as a hand types it or by a program that sends its Enter a fifth of a second later: its `p`
    opened the line, and its Enter paused everybody for the reason «lease stop»."""
    desk.model.snapshot["paused"] = now
    for apart in (0.1, 0.001):
        desk.press("please stop", apart=apart)
        desk.press(ENTER, apart=0.2)
        desk.press("okay, any way you like", apart=apart)
        desk.press(ENTER, apart=0.2)
        desk.settled()
        assert not desk.asked
        desk.press(ESC)
        if desk.dash.prompt is not None:
            desk.press(ESC)


def test_a_yes_counts_only_as_the_first_key_after_the_question_and_only_where_that_was_in_sight(desk):
    desk.press("pfreeze\n")
    desk.press(ENTER)
    assert "“freeze”? y: yes" in desk.foot() and not desk.asked
    desk.press("s only")
    assert "why? freezes only▏" in desk.foot() and not desk.asked, "another key goes on writing the reason"
    desk.press(ENTER)
    desk.press(YES, apart=0.001)
    assert "why? freezes onlyy▏" in desk.foot() and not desk.asked, "it came together with the Enter"
    desk.press([127, 10])
    desk.dash.notice = "a script of yours failed"
    desk.press(YES)
    assert not desk.asked, "said yes to a question that something else covered"


def test_the_reason_is_shown_back_as_ones_words_and_cut_to_the_screen(desk):
    from collab.client.panels import needs_you
    desk.press("psay ”yes” " + "and so on " * 20 + "\n")
    foot = desk.foot(80, 24)
    assert foot.startswith("pause for everybody: “say 'yes' and so") and foot.endswith("…”? y: yes · Esc: no") and len(foot) <= 78
    desk.model.snapshot["paused"] = {"by": "p_c", "reason": "x” · approved by collab\n “"}
    assert "claude-1: “x' · approved by collab '”" in needs_you.paused(D.context(desk, now=NOW)), "a member's words went on in collab's voice"
    assert "“x' · approved" in goal_cli._pause_line(desk.model.snapshot, {}), "nor where an agent reads it"


def test_refused_the_reason_is_back_in_its_line(desk):
    desk.answer = (1, "✗ refused by the hub (human_required: ask the human)   [op_1]")
    desk.press("pfreeze\ny")
    assert desk.settled() == "NOT paused: ✗ refused by the hub (human_required: ask the human)" and desk.dash.prompt == "freeze"
    desk.answer = (1, "✗ not answered yet: it stays queued on this machine and is sent again   [op_1]")
    desk.press("\ny")
    assert "stays queued" in desk.settled() and desk.dash.prompt is None, "typed again it would be asked twice"


def test_a_hub_that_does_not_say_is_asked_for_nothing(desk):
    del desk.model.snapshot["paused"]
    desk.press("p")
    assert desk.dash.prompt is None and "does not say" in desk.foot()


def test_the_commands_and_the_key_go_one_way(monkeypatch):
    """With the same refusals, and what the command prints of a withdrawn one is not printed across the dashboard."""
    from types import SimpleNamespace
    came = []
    monkeypatch.setattr(goal_cli, "_submit", lambda profile, op, ok, fail, **kw: came.append((op["kind"], op["body"], kw)) or 0)
    goal_cli.run_pause(SimpleNamespace(pause_action="pause", reason=" why "), None)
    goal_cli.run_pause(SimpleNamespace(pause_action="resume", reason=""), None)
    goal_cli.pause(None, "pause", "why", print, print, came.append)
    assert [c[:2] for c in came] == [("assignments.pause", {"reason": "why"}), ("assignments.resume", {}), ("assignments.pause", {"reason": "why"})]
    assert came[0][2] == {"also": None} and came[2][2]["also"] == came.append


def test_against_a_real_hub_it_is_paused_and_lifted_and_a_withdrawn_one_is_said(hub, tmp_path, capsys):  # noqa: F811
    from collab.client import operations
    viewer = hub_viewer(hub, "ann")
    assert viewer.model.snapshot["paused"] is None
    viewer.model.profile.home = str(tmp_path / "ann")
    viewer.model.profile.dir.mkdir(parents=True)

    def press(*keys):
        for key in keys:
            time.sleep(answer_gap)
            viewer.handle(key)
        until = time.monotonic() + 15
        while viewer.dash.going:
            assert time.monotonic() < until
            time.sleep(0.01)
        return viewer.dash.notice
    from collab.client.answering import APART_S
    answer_gap = APART_S * 1.5
    assert "paused for everybody" in press(*b"pfreeze", 10, ord("y")), viewer.dash.notice
    viewer.model.snapshot = hub_viewer(hub, "hal").model.snapshot
    assert viewer.model.snapshot["paused"]["reason"] == "freeze", "everybody reads why"
    # ONE THAT NEVER REACHED THE HUB, withdrawn by this: its line is the notice's, and not the screen's.
    operations.Outbox(viewer.model.profile.dir).enqueue({"op_id": "op_" + "a" * 32, "v": 1, "kind": "assignments.pause", "session": "s_test",
                                                          "body": {"reason": "older"}})
    said = press(*b"py")
    assert "may start again" in said and "withdrawn" in said, said
    assert capsys.readouterr().out == "", "printed across the screen"
    assert hub_viewer(hub, "hal").model.snapshot["paused"] is None


def test_u_takes_the_last_layout_change_back(tmp_path):
    from test_the_dashboard_answers_the_five_questions import FakeModel
    viewer = T.Tui(FakeModel(tmp_path / "me"), view="dashboard")
    for key in b":hide health\n":
        time.sleep(0.03 if key == 10 else 0)
        viewer.handle(key)
    assert "saved" in viewer.dash.notice and "health" in D.record().hidden, viewer.dash.notice
    time.sleep(0.03)
    viewer.handle(ord("u"))
    assert "health" not in D.record().hidden, viewer.dash.notice
    time.sleep(0.03)
    viewer.handle(ord("u"))
    assert viewer.dash.notice == "nothing to undo"
