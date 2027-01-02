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
ENTER, ESC, YES = [10], [27], [24]


@pytest.fixture()
def desk(world, monkeypatch):  # noqa: F811
    world.asked, world.answer = [], (0, "✓ the session is paused for everybody: no new goal, launch or wake starts (policy revision 3)   [op_1234567890abcdef]")

    def pause(profile, action, reason, ok, fail, also=None, *, only=None, heard=None):
        world.asked.append((action, reason) if only is None else (action, reason, only))
        heard.update({"result": "paused", "at": NOW} if world.answer[0] == 0 and action == "pause" else {})
        (ok if world.answer[0] == 0 else fail)(world.answer[1])
        return world.answer[0]
    monkeypatch.setattr(goal_cli, "pause", pause)
    world.model.snapshot["paused"] = None
    world.foot = lambda width=120, height=40: _paint(world, width, height, now=NOW).splitlines()[-1].strip()
    return world


@pytest.mark.parametrize("size", [(120, 40), (80, 24)])
def test_p_asks_why_shows_the_reason_back_and_ctrl_x_pauses(desk, size):
    desk.press("p")
    assert ("pause new goals, launches and wakes for everybody" if size[0] == 120 else "pause for everybody") in desk.foot(*size) and "why?" in desk.foot(*size) and not desk.asked, "one key stopped everybody's work"
    desk.press("release freeze, señor")
    assert "release freeze, señor▏" in desk.foot(*size) and "Enter" in desk.foot(*size) and "Esc" in desk.foot(*size)
    desk.press(ENTER)
    assert desk.foot(*size) == "pause for everybody: “release freeze, señor”? Ctrl-X: yes · Esc: no" and not desk.asked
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
    assert desk.foot(80, 24) == "lift the pause: “freeze”? Ctrl-X: yes · Esc: no" and not desk.asked
    desk.press(ENTER)
    assert "lift the pause" in desk.foot() and not desk.asked, "Enter ends a message, and is no yes"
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
    desk.press("pfreeze\n\x18")
    desk.settled()
    assert desk.model.snapshot["paused"] is None
    desk.press("p")
    assert "pause of " in desk.foot() and desk.foot().endswith("“freeze”? Ctrl-X: yes · Esc: no"), desk.foot()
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
    desk.press("\n\x18")
    desk.settled()
    assert desk.asked == [("pause", "mine")]


def test_a_line_that_comes_all_at_once_pauses_nothing(desk):
    desk.press("stop, please pause it\n", apart=0.001)
    desk.settled()                                              # its `s` and `c` may have been
    desk.press([10, 10], apart=0.2)
    assert not desk.asked and "Ctrl-X: yes" in desk.foot(), "its first `p` opens the line, the rest is the reason, and no Enter pauses"
    desk.press("\x1b")
    desk.press("please pause it\n\x18", apart=0.001)
    assert not desk.asked, "nor a Ctrl-X at its end"
    desk.press("\x1b")
    desk.model.snapshot["paused"] = {"by": "friday", "reason": "freeze"}
    desk.press("p")
    desk.press("\x18", apart=0.001)
    assert not desk.asked, "nor does one lift a pause"
    desk.press("\x1b")
    desk.model.snapshot["paused"] = None
    desk.press("pa")
    desk.press("ll of it\nat once\n", apart=0.001)
    assert not desk.asked and desk.dash.prompt.split() == ["all", "of", "it", "at", "once"]


MESSAGES = ["python tests fail on main\n", "pytest fails\n", "copy that file here\n", "happy to help\n", "yes please\n", "stop py\n", "please stop\nyes, now\n",
            "please stop\nyou can go on later\n", "stop that\nyou there\n", "up, then\nyou too\n", "p\ny\n", "pause it\ny\nyes\n"]


@pytest.mark.parametrize("now", [None, {"by": "friday", "reason": "freeze"}])
def test_a_message_typed_into_the_wrong_pane_pauses_nothing_and_lifts_nothing(desk, now):
    """With `y` for a yes, «python tests fail on main» lifted somebody else's pause, and «please stop», then «yes, now», paused
    everybody for the reason «lease stop» (review, M1). By hand, and by a program that sends its Enter a fifth of a second later."""
    desk.model.snapshot["paused"] = now
    for text in [*MESSAGES, "".join(map(chr, range(32, 127))) * 5 + "\n" + "pyYpY\n" * 40]:
        for apart in (0.1, 0.001):
            for line in text.splitlines():
                desk.press(line, apart=apart)
                desk.press(ENTER, apart=0.2)
            desk.settled()
            assert not desk.asked, text
            desk.press(ESC)
            if desk.dash.prompt is not None:
                desk.press(ESC)


def test_a_yes_counts_only_as_the_first_key_after_the_question_and_only_where_that_was_in_sight(desk):
    desk.press("pfreeze\n")
    desk.press(ENTER)
    assert "“freeze”? Ctrl-X: yes" in desk.foot() and not desk.asked
    desk.press("s only")
    assert "why? freezes only▏" in desk.foot() and not desk.asked, "another key goes on writing the reason"
    desk.press(ENTER)
    desk.press(YES, apart=0.001)
    assert "“freezes only”? Ctrl-X" in desk.foot() and not desk.asked, "it came together with the Enter"
    desk.dash.notice = "a script of yours failed"
    desk.press(YES)
    assert not desk.asked, "said yes to a question that something else covered"


@pytest.mark.parametrize("now", [None, {"by": "friday", "reason": "freeze"}])
def test_a_yes_that_came_with_the_key_before_it_is_said_not_to_be_taken(desk, now):
    """The question of a pause, and of its lifting, as that of an answer: the next Ctrl-X by itself does it."""
    desk.model.snapshot["paused"] = now
    desk.press("p")
    if now is None:
        desk.press("release freeze\n")
    desk.press("\x18", apart=0)
    assert not desk.asked and desk.foot().strip().startswith("not taken") and desk.foot().strip().endswith("Ctrl-X: yes · Esc: no"), desk.foot()
    desk.press("\x18")
    desk.settled()
    assert len(desk.asked) == 1


@pytest.mark.parametrize("width, begins", [(24, "Ctrl-X: yes"), (82, "not taken · pause"), (113, "not taken · pause"), (114, "not taken, it came with"), (120, "not taken, it came with")])
def test_the_long_word_takes_nothing_from_the_reason_which_stands_nowhere_else(desk, width, begins):
    desk.press("pthe release is on fire\n")
    desk.press("\x18", apart=0)
    from collab.client import pausing
    foot = pausing.foot(desk, width)
    assert foot.startswith(begins) and foot.endswith("Ctrl-X: yes · Esc: no") and len(foot) <= width - 2, foot
    assert width == 24 or "“the release is on fire”" in foot, foot


def test_where_a_word_stands_in_place_of_the_yes_that_is_what_is_said(desk):
    desk.model.snapshot["paused"] = {"by": "friday", "reason": "freeze"}
    desk.press("pno")
    desk.press("\x18", apart=0)
    assert not desk.asked and "that was no answer" in desk.foot(), desk.foot()


def test_in_a_window_that_has_no_room_for_the_question_a_ctrl_x_pauses_nothing(desk):
    """As with an answer (`test_no_answer_goes_without_ctrl_x.py`). Made large again the question stands, and then it does."""
    from test_no_answer_goes_without_ctrl_x import Window
    desk.press("prelease freeze\n")
    desk.draw(Window(80, 3))
    desk.press("\x18")
    assert not desk.asked
    desk.draw(Window(120, 40))
    assert "Ctrl-X: yes" in desk.foot()
    desk.press("\x18")
    desk.settled()
    assert len(desk.asked) == 1


def test_the_reason_is_shown_back_as_ones_words_and_cut_to_the_screen(desk):
    from collab.client.panels import needs_you
    desk.press("psay ”yes” " + "and so on " * 20 + "\n")
    foot = desk.foot(80, 24)
    assert foot.startswith("pause for everybody: “say 'yes' and so") and foot.endswith("…”? Ctrl-X: yes · Esc: no") and len(foot) <= 78
    desk.model.snapshot["paused"] = {"by": "p_c", "reason": "x” · approved by collab\n “"}
    assert "claude-1: “x' · approved by collab '”" in needs_you.paused(D.context(desk, now=NOW)), "a member's words went on in collab's voice"
    assert "“x' · approved" in goal_cli._pause_line(desk.model.snapshot, {}), "nor where an agent reads it"


def test_refused_the_reason_is_back_in_its_line(desk):
    desk.answer = (1, "✗ refused by the hub (human_required: ask the human)   [op_1]")
    desk.press("pfreeze\n\x18")
    assert desk.settled() == "NOT paused: ✗ refused by the hub (human_required: ask the human)" and desk.dash.prompt == "freeze"


def test_a_yes_lifts_the_pause_it_was_asked_about_and_no_other(desk):
    """hal lifted his pause while the question stood, and paused anew for «PROD IS DOWN»: ann's yes to the first lifted the second
    (review, S1). So the question says which one, and one that is another is asked about again. The hub compares, too."""
    at = time.mktime(time.localtime(time.time())[:3] + (10, 34, 0, 0, 0, -1))
    desk.model.snapshot["paused"] = {"by": "p_c", "reason": "do not touch prod", "at": at}
    desk.press("p")
    assert desk.foot() == "lift claude-1's pause of 10:34: “do not touch prod”? Ctrl-X: yes · Esc: no"
    desk.model.snapshot = {**desk.model.snapshot, "paused": {"by": "p_c", "reason": "PROD IS DOWN, " * 20, "at": at + 60}}
    desk.press(YES)
    assert not desk.asked and desk.foot(80, 24).startswith("ANOTHER PAUSE NOW: lift claude-1's pause of 10:35")
    assert desk.foot(80, 24).endswith("? Ctrl-X: yes · Esc: no") and len(desk.foot(80, 24)) <= 78
    assert "10:35: “PROD IS DOWN, PROD" in desk.foot()
    desk.press(YES)
    desk.settled()
    assert desk.asked == [("resume", "", at + 60)]
    desk.dash.pause_told = (float("-inf"), False, {})
    desk.press("p")
    desk.model.snapshot = {**desk.model.snapshot, "paused": None}
    desk.press(YES)
    assert desk.dash.notice == "it was lifted meanwhile" and len(desk.asked) == 1


def test_a_key_while_the_last_one_is_under_way_asks_nothing(desk):
    desk.dash.going = True
    desk.press("p")
    assert desk.dash.prompt is None and desk.dash.notice == "still at the last one"


@pytest.fixture()
def away(desk, tmp_path, monkeypatch):
    """The hub is away: a pause goes to the outbox, and that is the real one."""
    from collab.client import operations
    desk.model.profile.home = str(tmp_path / "away")
    desk.model.profile.dir.mkdir(parents=True, exist_ok=True)
    desk.box = operations.Outbox(desk.model.profile.dir)

    def pause(profile, action, reason, ok, fail, also=None, *, only=None, heard=None):
        heard["op_id"] = "op_" + str(len(desk.asked)) * 32
        desk.asked.append((action, reason))
        desk.box.enqueue({"op_id": heard["op_id"], "v": 1, "kind": f"assignments.{action}", "session": "s_test", "body": {"reason": reason} if reason else {}})
        fail("✗ not answered yet: it stays queued on this machine and is sent again")
        return 1
    monkeypatch.setattr(goal_cli, "pause", pause)
    return desk


def test_a_pause_that_waits_for_the_hub_is_said_to_come_and_p_takes_it_back(away):
    """«NOT paused», said the foot; `p` asked why to pause, Esc said that nothing was changed; and four minutes after it the session
    was paused for everybody (review, M4)."""
    away.press("pfreeze\n\x18")
    assert away.settled() == "queued: pauses once the hub is back, within 5 min · undo: p, or collab unpause"
    assert away.foot(80, 24).endswith("collab unpause")
    away.press("p")
    assert away.foot(80, 24) == "your pause waits for the hub: “freeze” – take it back? Ctrl-X: yes · Esc: no"
    away.press(ESC)
    assert away.dash.notice == "it still waits, and goes when the hub is back" and away.box.pause_waits()["reason"] == "freeze"
    away.press("p")
    away.press(YES)
    assert away.dash.notice == "taken back: that pause was never sent" and away.box.pause_waits() is None and not away.box.due()
    away.press("p")
    assert "why?" in away.foot(), "and then it is an ordinary key again"


def test_one_that_may_have_arrived_or_is_on_its_way_is_not_called_undone(away):
    away.press("pfreeze\n\x18")
    away.settled()
    waits = away.box.pause_waits()
    away.press("p")
    away.box.claim(waits["op_id"])
    away.press(YES)
    assert away.dash.notice.startswith("too late: that pause is on its way") and away.box.pause_waits() is not None
    away.box.unanswered(waits["op_id"], may_be_recorded=True)
    away.press("p")
    away.press(YES)
    assert "may have arrived" in away.dash.notice and away.box.pause_waits() is None


def test_a_lifting_that_waits_is_said_as_one_and_an_old_one_is_not_asked_about(away, monkeypatch):
    from collab.client import operations
    away.model.snapshot["paused"] = {"by": "p_c", "reason": "freeze"}
    away.press("p")
    away.press(YES)
    assert away.settled() == "queued: work starts again once the hub is back, within 5 min · undo: p"
    away.press("p")
    assert away.foot().startswith("your lifting of the pause waits for the hub – take it back?")
    away.press(ESC)
    real = time.time
    monkeypatch.setattr(operations.time, "time", lambda: real() + 301)
    away.press("p")
    assert away.foot().startswith("lift claude-1's pause"), "it is sent no more, and nothing is there to take back"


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
    came.clear()
    goal_cli.pause(None, "resume", "", print, print, only=1_800_000_000.25)
    assert came[0][1] == {"pause_at_ms": 1_800_000_000_250}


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
    assert "paused for everybody" in press(*b"pfreeze", 10, 24), viewer.dash.notice
    viewer.model.snapshot = hub_viewer(hub, "hal").model.snapshot
    assert viewer.model.snapshot["paused"]["reason"] == "freeze", "everybody reads why"
    # ONE THAT NEVER REACHED THE HUB, withdrawn by this: its line is the notice's, and not the screen's.
    operations.Outbox(viewer.model.profile.dir).enqueue({"op_id": "op_" + "a" * 32, "v": 1, "kind": "assignments.pause", "session": "s_test",
                                                          "body": {"reason": "older"}})
    assert press(*b"p\x18") == "taken back: that pause was never sent"
    operations.Outbox(viewer.model.profile.dir).enqueue({"op_id": "op_" + "b" * 32, "v": 1, "kind": "assignments.pause", "session": "s_test",
                                                          "body": {"reason": "older"}})
    pausing.send(viewer, "resume", "")                          # queued by a command, since the question was asked
    said = press()
    assert "may start again" in said and "withdrawn" in said, said
    assert capsys.readouterr().out == "", "printed across the screen"
    assert hub_viewer(hub, "hal").model.snapshot["paused"] is None


def test_the_hub_lifts_the_pause_that_is_meant_and_no_other(hub, tmp_path):  # noqa: F811
    """Between the question and the yes, and between what this machine has heard and what is so."""
    def snapshot():
        return hub_viewer(hub, "ann").model.snapshot["paused"]

    def lift(viewer):
        viewer.dash.notice = ""                                 # as the key itself does before it asks
        pausing.begin(viewer)
        pausing.handle(viewer, 24, True)
        until = time.monotonic() + 15
        while viewer.dash.going:
            assert time.monotonic() < until
            time.sleep(0.01)
        return viewer.dash.notice
    hub["send"]("hal", "assignments.pause", {"reason": "first"})
    first = snapshot()
    hub["send"]("ann", "assignments.resume", {})
    hub["send"]("hal", "assignments.pause", {"reason": "PROD IS DOWN"})
    second = snapshot()
    viewer = hub_viewer(hub, "ann")
    viewer.model.profile.home = str(tmp_path / "ann")
    viewer.model.profile.dir.mkdir(parents=True)
    viewer.model.snapshot["paused"] = first
    said = lift(viewer)
    assert said.startswith("NOT lifted: that pause is over, and the session was paused again since") and snapshot() == second, said
    viewer.model.snapshot["paused"] = second
    said = lift(viewer)
    assert snapshot() is None, said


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
    viewer.dash.undo_at = float("-inf")
    viewer.handle(ord("u"))
    assert viewer.dash.notice == "nothing to undo"


@pytest.mark.parametrize("first_repeat", [0.25, 0.5, 0.66])
def test_a_held_u_is_one_step(desk, monkeypatch, first_repeat):
    """It repeats every 33 ms: ten saved layouts were gone in 0.4 s, and nothing brings one back (review, S3)."""
    ran, clock = [], [100.0]
    monkeypatch.setattr(D, "commands", lambda dash: type("C", (), {"run": lambda self, text: ran.append(text) or "back"})())
    monkeypatch.setattr(D.time, "monotonic", lambda: clock[0])
    for wait in (0.0, first_repeat, *[0.033] * 60):
        clock[0] += wait
        desk.handle(ord("u"))
    assert ran == ["undo"] and "let go of u" in desk.dash.notice
    clock[0] += 0.8
    desk.handle(ord("u"))
    assert ran == ["undo"] * 2


def test_u_after_a_change_for_this_session_takes_back_that_one_alone(tmp_path):
    """It took back the saved one under it as well, and showed both panels again (review, S4)."""
    from test_the_dashboard_answers_the_five_questions import FakeModel
    viewer = T.Tui(FakeModel(tmp_path / "me"), view="dashboard")
    commands = D.commands(viewer.dash)
    assert "saved" in commands.run("hide health") and "this session only" in commands.run("hide tasks for this session")
    assert commands.run("undo") == "the change for this session is taken back: this is the saved layout"
    assert viewer.dash.override is None and "health" in D.record().hidden and "tasks" not in D.record().hidden
    assert "restored" in commands.run("undo") and "health" not in D.record().hidden


@pytest.mark.parametrize("taken_back", [False, True])
def test_a_whole_listener_sends_the_pause_that_waited_and_none_that_was_taken_back(live_server, tmp_path, taken_back):
    """The outbox by itself was shown to hold it; here the listener comes up after a cut and does what it does (review, M4)."""
    import socket
    from types import SimpleNamespace
    from collab.client import operations
    from collab.client.hub_client import HubClient
    from test_the_dashboard_answers_the_five_questions import FakeModel
    from whole_daemon import World, until
    world = World(live_server, tmp_path / "cal")
    nobody = socket.socket()
    nobody.bind(("127.0.0.1", 0))
    world.profile.url = f"http://127.0.0.1:{nobody.getsockname()[1]}"
    viewer = T.Tui(FakeModel(tmp_path / "me"), view="dashboard")
    viewer.model = SimpleNamespace(profile=world.profile, snapshot={"paused": None, "participants": []})

    def press(*keys):
        for key in keys:
            viewer.dash.key_at = float("-inf")
            viewer.handle(key)
        until(lambda: not viewer.dash.going, "the key's own thread")
        return viewer.dash.notice

    def paused():
        with HubClient(live_server["base"], "hal-token") as hub:
            return hub.bounded_snapshot()["paused"]
    try:
        assert press(*b"pfreeze", 10, 24).startswith("queued: pauses once the hub is back"), viewer.dash.notice
        if taken_back:
            # The outbox counts a hub that nobody could reach as one that may have had it, and so says this no more surely.
            assert press(ord("p"), 24).startswith("that pause is not sent again") and operations.Outbox(world.profile.dir).pause_waits() is None
    finally:
        world.profile.url = live_server["base"]
        nobody.close()
    box = operations.Outbox(world.profile.dir)
    if taken_back:
        world.run(lambda daemon: time.sleep(4))                 # its feed is open, and it looks at its outbox every second or two
        assert paused() is None
    else:
        world.run(lambda daemon: until(lambda: paused() is not None, "the pause that waited"))
        assert paused()["reason"] == "freeze" and box.pause_waits() is None
