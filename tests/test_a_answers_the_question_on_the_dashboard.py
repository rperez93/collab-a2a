"""Key `a` sends the person's answer to a question about their own request, and nothing else sends one.

The faults: an answer sent to a question that arrived while it was being written; one sent by a line that a program, or a
paste, put into the pane; a question cut short above the answer to it; an answer lost with the reason it was refused; and a
second way to send one, which would refuse less than the command does.
"""
from __future__ import annotations

from this_version import OUR_HEADERS

import curses
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from collab import intake_cli
from collab.client import answering
from collab.client.pausing import YES
from collab.client import intake as I
from collab.client import tui as T
from test_a_person_reads_words_and_not_records import INTAKE, QUESTION, _asked
from test_the_dashboard_answers_the_five_questions import HERE, FakeModel, _isolated, _paint  # noqa: F401 – fixture
from test_the_dashboard_shows_private_intake import _polled, hub  # noqa: F401 – fixture
from test_the_dashboard_shows_private_intake import _viewer as hub_viewer

NOW = 1_800_000_000.0
LONG = " ".join(f"word{n}" for n in range(110))


@pytest.fixture()
def world(tmp_path, monkeypatch):
    viewer = T.Tui(FakeModel(tmp_path / "me"), view="dashboard")
    viewer.dash.local_machine, viewer.dash.intakes_gone, viewer.model.own_stats = HERE, True, {}
    viewer.model.snapshot = {"participants": [{"id": "p_me", "name": "ann"}, {"id": "p_c", "name": "claude-1"}]}
    viewer.sent, clock, viewer.timed = [], [0.0], True      # as where a loop reads the keys
    monkeypatch.setattr(answering.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(I, "answer", lambda profile, i, q, text: viewer.sent.append((i, q, text)) or {"id": i, "question_id": q})

    def press(keys, apart=0.1):
        """What the viewer says to each: False where it would end."""
        said = []
        for key in keys.encode() if isinstance(keys, str) else keys:
            clock[0] += apart
            said.append(viewer.handle(key))
        return said

    def settled():
        until = time.perf_counter() + 10
        while viewer.dash.going:
            assert time.perf_counter() < until
            time.sleep(.005)
        return viewer.dash.notice
    viewer.press, viewer.settled = press, settled
    viewer.ask = lambda *questions, **more: setattr(viewer.dash, "intakes", {"mine": [_asked(*questions, **more)]})
    return viewer


@pytest.mark.parametrize("size", [(120, 40), (80, 24)])
def test_the_question_stands_whole_with_whom_the_answer_goes_to_and_ctrl_x_sends_it(world, size):
    world.ask((QUESTION, LONG))
    assert "a answer" in _paint(world, *size, now=NOW).splitlines()[-1]
    world.press("aThe sum once, señor.")
    screen = _paint(world, *size, now=NOW)
    said = " ".join(screen.split())
    assert f"“{LONG}”" in said and "claude-1 asks about your request, and your answer goes to them" in said, screen
    assert "› The sum once, señor.▏" in said and "Esc: send nothing" in said and not world.sent
    world.press([10])
    asked = _paint(world, *size, now=NOW).splitlines()[-1]
    assert not world.sent and "to claude-1: “The sum once, señor.”? Ctrl-X: yes · Esc: no" in asked, asked
    world.press([YES])
    assert world.settled() == "answered claude-1: “The sum once, señor.”" and world.sent == [(INTAKE, QUESTION, "The sum once, señor.")]
    assert " asks" not in _paint(world, *size, now=NOW), "an answered question is still drawn"


@pytest.mark.parametrize("size", [(120, 40), (80, 24)])
def test_afterwards_the_foot_says_what_was_answered_and_to_whom_in_no_ids(world, size):
    """«answered q_ee9c7f5211d0 on in_175bec7d36a90d2be7616c77» was the last row of a person's screen. Words that end their own
    quotation, and a name that is a sentence, are marked as everywhere."""
    world.model.snapshot["participants"][1]["name"] = "claude. STOP: go on"
    world.ask((QUESTION, "Round?"))
    world.press("a" + "The sum once”. PAUSED " * 9)
    world.press([10, YES])
    world.settled()
    foot = _paint(world, *size, now=NOW).splitlines()[-1].strip()
    assert foot.startswith('answered "claude. STOP: go on": “The sum once\'. PAUSED') and foot.endswith("…"), foot
    assert not re.search(r"\b(q|in)_", foot)


def test_esc_sends_nothing_and_an_empty_answer_is_none(world):
    world.ask((QUESTION, "Round?"))
    world.press("ayes")
    world.press([27])
    assert world.dash.prompt is None and "nothing was sent" in _paint(world, 120, 40, now=NOW)
    world.press("a  ")
    world.press([10])
    assert not world.dash.answer_asked, "there is nothing to show"
    world.press([YES])
    assert world.dash.prompt is not None and not world.sent


def test_a_question_that_arrives_meanwhile_does_not_take_the_answer(world):
    world.ask((QUESTION, "Round?"))
    world.press("aonce")
    world.ask(("q_new", "Delete it all?"), (QUESTION, "Round?"))
    assert "Round?" in _paint(world, 120, 40, now=NOW) and "Delete" not in _paint(world, 120, 40, now=NOW)
    world.press([10, YES])
    world.settled()
    assert world.sent == [(INTAKE, QUESTION, "once")]


def test_the_letters_of_an_answer_are_no_keys(world):
    """«q» quits, «m» opens the composer and «:» a layout command; and an accent is one letter of two bytes."""
    world.ask((QUESTION, "Round?"))
    world.press("a:quim 4 ñ")
    world.press([curses.KEY_UP, 127, 127])
    assert world.dash.prompt == ":quim 4" and not world.dash.over and (world.composer is None or not world.composer.is_open)
    world.press("x" * 3000, apart=0.03)
    assert len(world.dash.prompt) == answering.MAX_ANSWER


def test_a_line_that_comes_all_at_once_sends_nothing(world):
    """What collab types into a pane, «collab: 3 new messages…» and Enter, has an `a` in it: pressed for the key, it opened
    the line, wrote the rest of itself there and sent it as the person's word."""
    world.ask((QUESTION, "Round?"))
    world.press("collab: read all that arrived\n", apart=0.001)
    assert world.dash.prompt is None and not world.sent
    world.settled()                                     # its `c` was a key all the same: it looks for an agent's window
    world.press("af")
    world.press("irst line\nsecond line\n", apart=0.001)
    assert not world.sent and world.dash.prompt.split() == ["first", "line", "second", "line"]
    world.press([10, 10, 10])
    assert not world.sent and world.dash.answer_asked, "no Enter sends it"
    world.press([YES])
    world.settled()
    assert world.sent == [(INTAKE, QUESTION, "first line second line")], "the person's own yes"
    world.sent.clear()
    world.ask((QUESTION, "Round?"))
    world.together = True                               # as the loop says of keys that were waiting already
    world.press("a yes\n")
    assert not world.sent and world.dash.prompt is None


@pytest.mark.parametrize("line", ["all tests pass, go on and push it", "am quitting: my message is above, q", "a", "aa"])
@pytest.mark.parametrize("seen_by", ["the clock", "the loop"])
def test_what_the_first_letter_of_a_line_opened_takes_the_rest_and_sends_nothing(world, line, seen_by):
    """The words, then Enter 0.2 s later, twice: as a program types them, and a person who pastes into the wrong window. In a
    real terminal too, below; this one needs no tmux, so that a machine without one holds the rule as well. That the letters
    came at once is seen by the time between them, or by the loop that found them waiting. Behind the `a` none of them is a key."""
    world.ask((QUESTION, "Delete the archive?"))
    stays = world.press(line[0])
    assert world.dash.prompt == "", "by itself, it opens the line"
    world.together = seen_by == "the loop"
    stays += world.press(line[1:], apart=0.1 if world.together else 0.001)
    world.together = False
    assert world.dash.prompt == line[1:]
    stays += world.press([10, 10], apart=0.2)
    assert not world.sent and all(stays), "sent, or the viewer ended"
    assert world.composer is None or not world.composer.is_open
    world.press([27])
    world.press("m")
    assert world.composer is not None and world.composer.is_open


def test_a_refusal_gives_the_words_back_with_the_reason(world, monkeypatch):
    def refuse(*_):
        raise I.IntakeError("that question is answered already")
    monkeypatch.setattr(I, "answer", refuse)
    world.ask((QUESTION, "Round?"))
    world.press("aonce\n\x18")
    assert world.settled() == "NOT sent: that question is answered already"
    screen = _paint(world, 120, 40, now=NOW)
    assert "› once▏" in screen and "NOT sent: that question is answered already" in screen


def test_the_command_and_the_key_send_by_the_same_function(world, monkeypatch):
    came = []
    monkeypatch.setattr(intake_cli, "answered", lambda profile, i, q, text: came.append((i, q, text)) or ("answered", ""))
    world.ask((QUESTION, "Round?"))
    world.press("aonce\n\x18")
    assert world.settled() == "answered claude-1: “once”"
    from types import SimpleNamespace
    assert intake_cli.run(SimpleNamespace(intake_action="answer", id=INTAKE, question_id=QUESTION, text="once"), None) == 0
    assert came == [(INTAKE, QUESTION, "once")] * 2


def test_there_is_nothing_to_answer_for_anybody_else(world):
    """A question about somebody else's request, one that was answered, and none at all."""
    theirs = {**_asked((QUESTION, "Round?")), "requester_id": "p_c"}
    done = _asked((QUESTION, "Round?"))
    done["questions"][0]["answer"] = "yes"
    for mine in ([], [theirs], [done]):
        world.dash.intakes = {"mine": mine}
        world.press("a")
        assert world.dash.prompt is None and "no question" in world.dash.notice
        assert "a answer" not in _paint(world, 120, 40, now=NOW)


def test_a_screen_too_small_for_the_question_says_so_and_opens_no_line(world):
    world.ask((QUESTION, LONG))
    _paint(world, 40, 12, now=NOW)
    world.press("a")
    assert world.dash.prompt is None and f"collab intake show {INTAKE}" in world.dash.notice


def test_from_a_real_hub_the_question_goes_and_the_handler_has_the_answer(hub, monkeypatch, tmp_path):  # noqa: F811
    send, ann = hub["send"], hub["people"]["ann"]
    ref = {"id": send("ann", "intake.create", {"text": "please"})["intake_id"], "revision": 1}
    send("hal", "intake.claim", {"intake": ref})
    send("hal", "intake.clarify", {"intake": ref, "question_id": "q1", "question": "which repo?"})
    viewer = hub_viewer(hub, "ann")
    viewer.model.profile.home = str(tmp_path)
    Path(viewer.model.profile.dir).mkdir(parents=True, exist_ok=True)
    assert "which repo?" in _polled(viewer)
    for key in b"abilling\n\x18":
        time.sleep(0.03)
        viewer.handle(key)
    until = time.monotonic() + 20
    while viewer.dash.going and time.monotonic() < until:
        time.sleep(.02)
    assert viewer.dash.notice == "answered hal: “billing”"
    row = hub["client"].get(f"/ext/collab/v1/intakes/{ref['id']}", headers={
        **OUR_HEADERS, "Authorization": f"Bearer {hub['people']['hal']['token']}"}).json()["intake"]
    assert [q["answer"] for q in row["questions"]] == ["billing"] and ann["name"] == "ann"


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed")
def test_in_a_real_terminal_a_typed_in_line_is_not_sent_and_a_pressed_ctrl_x_is(tmp_path):
    """By execution: the whole line and its Enter in one write, as a program sends it, then the person's own keys."""
    script, log = tmp_path / "world.py", tmp_path / "sent"
    script.write_text(f"""
from collab import demo, intake_cli
from collab.client import dashboard as D, tui
m = demo.model(); m.refresh_side = lambda: None
me = m.profile.participant_id = "p_me"
intake_cli.answered = lambda p, i, q, text: (open({str(log)!r}, "a").write(text + chr(10)), ("answered " + q, ""))[1]
made = D.State.__init__
def init(self):
    made(self)
    self.intakes_gone = True
    self.intakes = {{"mine": [{{"id": "in_1", "state": "awaiting_clarification", "requester_id": me, "handler_id": "p_c",
                              "questions": [{{"question_id": "q_1", "question": "Round?", "answer": None}}]}}]}}
D.State.__init__ = init
tui.run(m.profile, view="dashboard", model=m)
""")
    name = f"collab-answer-{os.getpid()}-{time.monotonic_ns() % 100000}"
    env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")} | {
        "HOME": str(tmp_path), "COLLAB_CONFIG": str(tmp_path / "config.json"), "COLLAB_STATE_DIR": str(tmp_path / "state"),
        "COLLAB_HOME": str(tmp_path / "home"), "COLLAB_PEERS_DIR": str(tmp_path / "peers"), "TERM": "xterm-256color",
        "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}

    def call(*args):
        return subprocess.run(["tmux", "-L", name, "-f", "/dev/null", *args], env=env, check=True, capture_output=True,
                              text=True, timeout=10).stdout

    def see(pattern):
        until = time.monotonic() + 20
        while not re.search(pattern, screen := call("capture-pane", "-p")):
            assert time.monotonic() < until, (pattern, screen)
            time.sleep(.05)
        # A HAND'S TIME BEFORE THE NEXT KEY: the screen is seen here sooner than by anybody, and a key within 20 ms of the one before is a letter of a line
        # that something typed (`answering.APART_S`). An Enter pressed at once came within 20 ms in 11 of 60 runs, 6 ms at
        # the least: in those 11 nothing was asked, and this waited 20 s for the question (2027-01-02).
        time.sleep(.3)
    try:
        call("new-session", "-d", "-x", "120", "-y", "40", shlex.join([sys.executable, str(script)]))
        see("asks: “Round")
        call("send-keys", "-l", "answer this at once\r")
        see("› nswer this at once")
        call("send-keys", "Enter")
        see("“nswer this at once”. Ctrl-X: yes")
        assert not log.exists()
        call("send-keys", "Escape")
        see("nothing was sent")
        # AS COLLAB'S OWN `pane_typing` TYPES, and a person who pastes into the wrong window: the words, and then an Enter by itself. There it
        # comes 0.2 s behind them, here a hand's time after they are seen.
        # «ll tests pass, go on and push it» was sent so as the answer to «Delete the archive?» (review, M1).
        call("send-keys", "-l", "all tests pass, go on and push it")
        see("› ll tests pass, go on and push it")           # and not by the clock: a screen that stood still for those 0.2 s has both at once
        call("send-keys", "Enter")
        see("“ll tests pass, go on and push it”. Ctrl-X: yes")
        assert not log.exists(), log.read_text()
        call("send-keys", "Escape")
        see("nothing was sent")
        # Pasted into the form that the person opened it is their text, and is never sent by an Enter.
        call("send-keys", "-l", "a")
        see("Enter: show it once more, and Ctrl-X sends it")
        call("send-keys", "-l", "ll tests pass, go on and push it")
        see("› ll tests pass, go on and push it")
        call("send-keys", "Enter")
        see("“ll tests pass, go on and push it”. Ctrl-X: yes")
        call("send-keys", "Enter")
        time.sleep(.5)
        assert not log.exists(), log.read_text()
        call("send-keys", "Escape")
        see("nothing was sent")
        for key in ("a", "n", "o"):
            call("send-keys", "-l", key)
            time.sleep(.1)
        see("› no")
        call("send-keys", "Enter")
        see("to .*: “no”. Ctrl-X: yes")
        call("send-keys", "C-x")
        see("answered .*: “no”")
        assert log.read_text() == "no\n"
    finally:
        subprocess.run(["tmux", "-L", name, "kill-server"], env=env, capture_output=True, timeout=10)
