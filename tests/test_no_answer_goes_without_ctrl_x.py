"""An answer that is written on the dashboard goes only by Ctrl-X, once it was shown with whom it goes to.

One Enter sent it. In tmux, which waits half a second behind an Esc, the `m` of a message was lost in it, and the message's first
`a` opened the answer's form: «ll of it can go» was sent to «Delete the archive?», 3 of 3 (2027-01-02). «Enter again» would be walked
through by a second Enter 0.2 s later, 3 of 3, and by one that is held down, 3 of 3.

The faults of the mend would be a yes that nobody gave, words that go and were not shown, and a person who cannot see which key sends.
"""
from __future__ import annotations

import curses
import fcntl
import json
import os
import pty
import shutil
import struct
import subprocess
import sys
import termios
import threading
import time
from pathlib import Path

import pytest

from collab.client import dashboard as D
from collab.client.pausing import YES
from test_a_answers_the_question_on_the_dashboard import INTAKE, NOW, QUESTION, world  # noqa: F401 – fixture
from test_what_a_person_types_goes_where_they_opened_it import WORLD, screen, slowly  # noqa: F401 – fixture
from test_the_dashboard_answers_the_five_questions import _isolated, _paint  # noqa: F401 – fixture
from whole_lines import written

WHOLE = "Ctrl-X: yes · Esc: no"


def _foot(world, width=120):
    return _paint(world, width, 40, now=NOW).splitlines()[-1].strip()


@pytest.mark.parametrize("apart", [0.021, 0.03, 0.2, 5.0], ids=["21 ms", "held down", "0.2 s", "5 s"])
@pytest.mark.parametrize("enters", [1, 2, 5, 50])
def test_no_enter_sends_it_however_many_and_the_question_stays(world, enters, apart):
    world.ask((QUESTION, "Delete the archive?"))
    world.press("ano")
    world.press([10] * enters, apart=apart)
    world.press([13, curses.KEY_ENTER], apart=apart)
    assert not world.sent and world.dash.prompt == "no"
    assert _foot(world) == f"to claude-1: “no”? {WHOLE}"
    world.press([YES])
    world.settled()
    assert world.sent == [(INTAKE, QUESTION, "no")]
    world.press([YES, 10, YES])
    world.settled()
    assert len(world.sent) == 1, "sent a second time"


@pytest.mark.parametrize("pace", [0.001, 0.012, 0.021, 0.025, 0.04, 0.06, 0.12])
def test_a_line_that_is_typed_at_any_pace_is_not_sent(world, pace):
    """Key by key, as a program types: from 20 ms on each passes for a hand's, and nothing marks the text as pasted."""
    world.ask((QUESTION, "Delete the archive?"))
    world.press("all tests pass, go on", apart=pace)
    world.press([10], apart=.2)
    world.press([10, 10], apart=pace)
    assert not world.sent


def test_words_that_were_not_shown_do_not_go(world):
    """THE QUESTION FALLS AT EVERY CHANGE OF THE WORDS: a letter, and one taken away."""
    world.ask((QUESTION, "Delete the archive?"))
    world.press("ano")
    for change in ("t yet", [127], [curses.KEY_BACKSPACE]):
        world.press([10])
        assert world.dash.answer_asked
        world.press(change)
        assert not world.dash.answer_asked and WHOLE not in _foot(world)
        world.press([YES])
        assert not world.sent
    world.press([10, YES])
    world.settled()
    assert world.sent == [(INTAKE, QUESTION, "not y")]


def test_ctrl_x_counts_only_by_itself_and_where_the_question_can_be_read(world):
    world.ask((QUESTION, "Delete the archive?"))
    world.press("ayes")
    world.press([YES])
    assert not world.sent and world.dash.prompt == "yes", "nothing was asked yet"
    world.press([10])
    world.press([YES], apart=.001)
    assert not world.sent, "it came with the Enter, before anybody could read"
    world.dash.notice = "still at the last one"
    world.press([YES])
    assert not world.sent and world.dash.notice == "", "a notice covered the question"
    world.press([YES])
    world.settled()
    assert world.sent == [(INTAKE, QUESTION, "yes")]


def test_an_enter_inside_a_paste_is_a_space_and_asks_nothing(world):
    world.ask((QUESTION, "Delete the archive?"))
    world.press("a")
    world.press("x")
    world.press("first\nsecond\n\n", apart=.001)
    assert not world.dash.answer_asked and world.dash.prompt.split() == ["xfirst", "second"]


def test_after_a_refusal_it_is_asked_again(world, monkeypatch):
    from collab.client import intake as I
    monkeypatch.setattr(I, "answer", lambda *_: (_ for _ in ()).throw(I.IntakeError("the hub is away")))
    world.ask((QUESTION, "Delete the archive?"))
    world.press("ano\n")
    world.press([YES])
    assert world.settled() == "NOT sent: the hub is away" and world.dash.prompt == "no" and not world.dash.answer_asked
    tries = []
    monkeypatch.setattr(I, "answer", lambda *a: tries.append(a))
    world.press([YES, YES])
    assert not tries, "sent anew with nothing shown"


@pytest.mark.parametrize("width", [24, 30, 46, 60, 80, 120])
@pytest.mark.parametrize("name, words", [("claude-1", "no"), ("claude-1", "word " * 200), ("a-name-of-two-and-thirty-letters", "ñandú " * 40)])
def test_which_key_sends_can_be_read_at_any_width(world, width, name, words):
    """Where there is no room the words go first, then the name; the form above says it too."""
    world.model.snapshot["participants"][1]["name"] = name
    world.ask((QUESTION, "Delete the archive?"))
    world.press("a")
    assert "Ctrl-X" in _foot(world, width)
    world.press(words)
    world.press([10])
    foot = _foot(world, width)
    assert foot.endswith(WHOLE), foot
    assert width < 60 or foot.startswith(f"to {name}"), foot


@pytest.mark.parametrize("busy", [False, True], ids=["at once", "it stood still for 30 ms between them"])
def test_in_a_real_terminal_an_enter_and_a_ctrl_x_in_one_write_send_nothing_and_the_next_ctrl_x_does(screen, busy):
    """A slow connection hands them over together, though they were pressed apart. The question had not been in sight: it stands, and is answered then.
    Where the program stood still between them for longer than `APART_S` the time says nothing, and only that the Ctrl-X was waiting does: without it the answer went, 10 of 10."""
    one = screen()
    if busy:
        (one.root / "busy").touch()
    one.key("a")
    one.typed(.4, *slowly("keep it", .06)[:-1])
    one.type(.3)
    assert b"Ctrl-X: yes" not in one.seen
    one.type("\r\x18")
    one.until(lambda: one.last()["key"] == 24)
    one.type(.3)
    assert one.did() == [] and one.last()["text"] == "keep it", one.did()
    one.until(lambda: b"Ctrl-X: yes" in one.seen)
    one.type("\x18")
    one.until(one.did, 20)
    one.type(.3)
    assert one.did() == [("answered", "keep it")]


@pytest.mark.parametrize("apart", [0.0, 0.019])
def test_a_yes_that_came_with_the_enter_is_said_not_to_be_taken_and_the_next_one_goes(world, apart):
    """A slow connection hands over both at once, though they were pressed half a second apart. Nothing went, and nothing said so."""
    world.ask((QUESTION, "Delete the archive?"))
    world.press("ano")
    assert "not taken" not in _foot(world)
    world.press([10])
    assert _foot(world).startswith("to claude-1")           # painted in between, and then anew
    world.press([YES], apart=apart)
    assert not world.sent and _foot(world) == f"not taken, it came with the key before it · to claude-1: “no”? {WHOLE}"
    world.press([YES])
    world.settled()
    assert world.sent == [(INTAKE, QUESTION, "no")] and "not taken" not in _foot(world)


@pytest.mark.parametrize("next_key", [10, ord("t"), 127, curses.KEY_UP])
def test_the_word_goes_with_the_next_key(world, next_key):
    world.ask((QUESTION, "Delete the archive?"))
    world.press("ano")
    world.press([10])
    world.press([YES], apart=0)
    world.press([next_key])
    assert "not taken" not in _foot(world)
    world.press([10])
    assert _foot(world).startswith("to claude-1: “n") and _foot(world).endswith(WHOLE)


@pytest.mark.parametrize("width", [24, 30, 46, 60, 80, 120])
def test_at_any_width_the_keys_stay_and_the_word_goes_first(world, width):
    world.model.snapshot["participants"][1]["name"] = "a-name-of-two-and-thirty-letters"
    world.ask((QUESTION, "Delete the archive?"))
    world.press("a" + "word " * 30)
    world.press([10])
    world.press([YES], apart=0)
    foot = _foot(world, width)
    assert foot.endswith(WHOLE) and (width < 46 or foot.startswith("not taken")), foot


def test_a_ctrl_x_where_nothing_was_asked_says_nothing(world):
    world.ask((QUESTION, "Delete the archive?"))
    world.press("ano")
    world.press([YES], apart=0)
    assert "not taken" not in _foot(world) and "Ctrl-X sends it" in _foot(world)


class Window:
    """A screen of that size, which keeps nothing."""
    def __init__(self, width, height): self.width, self.height = width, height
    def getmaxyx(self): return self.height, self.width
    def __getattr__(self, _name): return lambda *_: None


@pytest.mark.parametrize("width, height, room", [(23, 24, False), (80, 3, False), (23, 3, False), (24, 24, True), (80, 4, True)])
def test_in_a_window_that_has_no_room_for_the_question_a_ctrl_x_is_no_yes(world, width, height, room):
    """It said «window too small» and nothing else, and the answer went. Made large again the question stands, and then it goes."""
    world.ask((QUESTION, "Delete the archive?"))
    world.press("ano")
    world.draw(Window(width, height))
    world.press([10] * 5)
    world.press([YES])
    world.settled()
    assert bool(world.sent) is room
    if not room:
        world.draw(Window(120, 40))
        assert _foot(world) == f"to claude-1: “no”? {WHOLE}"
        world.press([YES])
        world.settled()
    assert world.sent == [(INTAKE, QUESTION, "no")]


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed")
def test_in_tmux_a_message_whose_m_was_lost_in_an_esc_sends_no_answer_and_a_meant_one_goes(tmp_path):
    """By execution, tmux as it ships, THE KEYS WRITTEN TO THE TERMINAL OF A CLIENT: `send-keys` goes round its half second."""
    (tmp_path / "world.py").write_text(WORLD)
    (tmp_path / "tm").mkdir()
    env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")} | {
        "HOME": str(tmp_path), "TMUX_TMPDIR": str(tmp_path / "tm"), "TERM": "xterm-256color", "COLLAB_CONFIG": str(tmp_path / "config.json"), "COLLAB_HOME": str(tmp_path / "home"),
        "COLLAB_STATE_DIR": str(tmp_path / "state"), "COLLAB_PEERS_DIR": str(tmp_path / "peers"), "PYTHONPATH": str(Path(D.__file__).parents[2])}
    tmux = ["tmux", "-L", "answer", "-f", "/dev/null"]
    ours, theirs = pty.openpty()
    fcntl.ioctl(ours, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
    client = subprocess.Popen([*tmux, "new-session", f"cd {tmp_path}; {sys.executable} world.py 0"], env=env, stdin=theirs, stdout=theirs, stderr=theirs, start_new_session=True)
    os.close(theirs)

    def drain():
        try:
            while os.read(ours, 65536):
                pass
        except OSError:
            pass
    reader = threading.Thread(target=drain, daemon=True)
    reader.start()

    def see(text):
        until = time.monotonic() + 30
        while text not in (shown := subprocess.run([*tmux, "capture-pane", "-p"], env=env, capture_output=True, text=True).stdout):
            assert time.monotonic() < until, (text, shown)
            time.sleep(.05)

    def types(*parts):
        for part in parts:
            time.sleep(part) if isinstance(part, float) else os.write(ours, part.encode())

    def sent():
        return [said["text"] for what, said in map(json.loads, written(tmp_path / "log").splitlines()) if what == "answered"]
    try:
        see("NEEDS YOU")
        # 0.1 s of the half second that tmux waits: with more, a machine that is late is over it, and the `m` opens what it should.
        types(.5, "\x1b", .1, *slowly("mall of it can go", .06), .3, "\r", .6, "\r", .2, "\r")
        see(f"“ll of it can go”? {WHOLE}")
        assert sent() == []
        types("\x1b", .7)
        see("nothing was sent")
        types("a", .4, *slowly("keep it", .06), .2, "\r")
        see(f"“keep it”? {WHOLE}")
        types(.3, "\x18")                                   # A HAND'S TIME: one that comes within 20 ms of the Enter is no yes, and the screen was seen sooner
        until = time.monotonic() + 10
        while not sent() and time.monotonic() < until:
            time.sleep(.05)
        assert sent() == ["keep it"]
    finally:
        subprocess.run([*tmux, "kill-server"], env=env, capture_output=True)
        client.wait(10)
        reader.join(10)
        os.close(ours)
