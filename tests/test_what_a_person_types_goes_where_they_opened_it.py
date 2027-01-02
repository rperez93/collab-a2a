"""What a person types on the dashboard goes into what they opened, also where the screen had stood still or their keys came late.

A guard took keys that came together for a line that a program had typed, or that was pasted into the wrong window, and dropped
them. But a screen that stands still for a fifth of a second hands a person's own keys over together: the `m` of their message was
dropped, and its next letters were keys. «please stop the queue» sent an answer or ended the viewer, 43 runs of 43 (2027-01-02). The
guard is out, and a pasted line acts by its letters again, as in 2.5.1. What it would do for good has a yes of its own: an answer
(`test_no_answer_goes_without_ctrl_x.py`) and a pause.
"""
from __future__ import annotations

import curses
import fcntl
import inspect
import json
import os
import pty
import shlex
import shutil
import struct
import subprocess
import sys
import termios
import threading
import time
from pathlib import Path

import pytest

from collab.client import answering
from collab.client import dashboard as D
from collab.client import tui as T
from collab.protocol import KIND_CHAT, Envelope
from test_the_dashboard_answers_the_five_questions import HERE, TS, FakeModel, _isolated, _paint  # noqa: F401 – fixture
from whole_lines import written

NOW = 1_800_000_000.0
@pytest.fixture()
def world(tmp_path, monkeypatch):
    """A dashboard whose clock and whose loop's word are given here: `press(keys, apart=…, waiting=…)`."""
    events = [Envelope(seq=n + 1, ts=TS, kind="op", sender="x", sender_id="p_x", body={"op": {
        "kind": "goal.ack", "op_id": f"op_{n:08x}", "body": {}}, "outcome": {}}) for n in range(90)]
    events.append(Envelope(seq=200, ts=TS, kind=KIND_CHAT, sender="friday", sender_id="p_friday", room="general", text="hello"))
    viewer, clock, acted = T.Tui(FakeModel(tmp_path / "me", events=events), view="dashboard"), [0.0], []
    viewer.dash.local_machine, viewer.dash.intakes_gone, viewer.timed = HERE, True, True
    monkeypatch.setattr(answering.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(D, "go_to_agent", lambda tui: acted.append("c") or "went")
    monkeypatch.setattr(D, "start_for_goal", lambda profile, waits: acted.append("s") or "started")
    monkeypatch.setattr(D, "look_for_panes", lambda tui: None)
    monkeypatch.setattr(D, "commands", lambda dash: type("C", (), {"run": lambda self, text: acted.append(text) or "ran"})())
    viewer.dash.held_goals = {"to_start": [{"goal_id": "g_1", "name": "x"}]}
    _paint(viewer, 120, 40, now=NOW)

    def press(keys, *, apart=0.1, waiting=False):
        said = []
        for key in map(ord, keys) if isinstance(keys, str) else keys:
            clock[0] += apart
            viewer.together = waiting
            said.append(viewer.handle(key))
        viewer.together = False
        return said
    viewer.press, viewer.acted = press, acted
    viewer.writing = lambda: viewer.composer is not None and viewer.composer.is_open
    return viewer


def test_a_held_arrow_goes_on_scrolling(world):
    """It repeats every 30 ms, and behind a slow paint several wait at once. So do the page keys, `j` and `k`, and Tab. What
    being asked costs each of them, measured on 2026-12-27 over 20,000 keys, three times by turns: 2.3 → 3.2 µs of processor
    time, where the frame that follows takes some 1,750."""
    world.press("4")
    _paint(world, 80, 24, now=NOW)
    for keys, burst in (([curses.KEY_UP] * 5, {"apart": 0.03}), ([curses.KEY_UP] * 5, {"waiting": True}), ("kkkkk", {"apart": 0.001})):
        before = world.dash.over["up"]
        world.press(keys, **burst)
        assert world.dash.over["up"] == before + 5, (keys, burst)
    world.press([curses.KEY_NPAGE] * 3, waiting=True)
    assert world.dash.over["up"] == 0 and world.dash.notice == ""
    world.press([27])
    world.press("1")
    _paint(world, 120, 40, now=NOW)
    focus = world.dash.focus
    world.press([9] * len(world.dash.placed), waiting=True)
    assert world.dash.focus == focus, "once round, and none was dropped"
    chosen = world.dash.selected
    world.press([curses.KEY_DOWN] * 3, waiting=True)
    assert world.dash.selected != chosen


def test_a_paste_into_what_a_person_opened_is_text(world):
    """The ordinary case. The `m`, the `:` came by themselves, and what followed is taken whole, «q» and «m» and all."""
    world.press("m")
    world.press([9])
    world.press("a")
    world.press("ll quite many things: ask, mend", waiting=True)
    assert world.writing() and world.composer.text == "all quite many things: ask, mend"
    world.press([27])
    world.press(":")
    world.press("h")
    world.press("ide scene", waiting=True)
    assert world.dash.prompt == "hide scene"
    world.press([10])
    assert world.acted == ["hide scene"]


#: The dashboard on the demo's session. What would act is written down instead, and each key as the viewer had it.
WORLD = """
import json, os, sys, time
from collab import demo, goal_cli, intake_cli
from collab.client import answering, ask_record, composer, dashboard as D, tui
import threading
stood = [0.0]                                               # all the time over 5 ms that this process was late with something, added up
def late(began, due=0.0):
    over = time.monotonic() - began - due
    stood[0] += over if over > .005 else 0
def watched():
    while True:
        began = time.monotonic(); time.sleep(.002); late(began, .002)
threading.Thread(target=watched, daemon=True).start()
def note(what, **k):
    began = time.monotonic()
    with open("log", "a") as log:
        log.write(json.dumps([what, {**k, "stood": stood[0]}]) + chr(10))
    late(began)
real = composer.Composer.__init__
def init(self, profile, **k):
    real(self, profile, **{**k, "send": lambda *a, **kw: note("sent", text=kw.get("text")) or composer.Receipt(True, "stored")})
composer.Composer.__init__ = init
D.start_for_goal = lambda profile, waits: note("started") or "started"
D.go_to_agent = lambda tui: note("window") or "went"
ask_record.ask = lambda tui, text: note("asked", text=text) or "asked"
intake_cli.answered = lambda p, i, q, text: (note("answered", text=text), ("answered " + q, ""))[1]
goal_cli.pause = lambda profile, action, reason, *say, **k: note("pause", text=action + " " + reason) or say[0]("done") or 0
D.commands = lambda dash: type("C", (), {"run": lambda self, text: note("layout", text=text) or "ran"})()
made = D.State.__init__
def state(self):
    made(self)
    self.intakes_gone = True
    self.intakes = {"mine": [{"id": "in_1", "state": "awaiting_clarification", "requester_id": "p_me", "handler_id": "p_c",
                              "questions": [{"question_id": "q_1", "question": "Round?", "answer": None}]}]}
D.State.__init__ = state
D.State.held_goals = property(lambda s: {"to_start": [{"goal_id": "g_1", "name": "x", "revision": 1, "participant": "p_c"}]}, lambda s, v: None)
m = demo.model()
m.profile.participant_id = "p_me"
m.snapshot = {**m.snapshot, "paused": {"by": "p_c", "at": time.time() - 60, "reason": "do not touch prod"} if os.path.exists("paused") else None}
def refresh():
    if os.path.exists("slow"):
        os.rename("slow", "slow-now"); time.sleep(.6)
m.refresh_side = refresh
draw, frame, typed = tui.Tui.draw, float(sys.argv[1]), []
def drawn(self, win):
    draw(self, win); time.sleep(frame)
    if typed and os.path.exists("hold"):                    # one frame, right behind a key
        os.rename("hold", "held"); time.sleep(.4)
    if typed:
        typed.clear(); note("painted", at=time.monotonic())
tui.Tui.draw = drawn
hand = tui.Tui.handle
def handled(self, key):
    stays = hand(self, key)
    if key in (10, 13) and os.path.exists("busy"):          # the program stands still behind an Enter, longer than two keys may be apart
        time.sleep(.03)
    typed.append(key)
    note("key", key=key, at=time.monotonic(), notice=self.dash.notice, text=self.dash.prompt if self.dash.prompt is not None else
         self.composer.text if self.composer is not None and self.composer.is_open else None)
    return stays
tui.Tui.handle = handled
tui.run(m.profile, view="dashboard", model=m)
note("ended")
"""


class Pty:
    """That dashboard on a terminal of its own, and no tmux: so this is held wherever Python has a pty."""

    def __init__(self, root: Path, frame: float, paused: bool = False) -> None:
        self.root, self.seen = root, b""
        if paused:
            (root / "paused").touch()
        (root / "world.py").write_text(WORLD)
        env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")} | {
            "HOME": str(root), "COLLAB_CONFIG": str(root / "config.json"), "COLLAB_STATE_DIR": str(root / "state"), "TERM": "xterm-256color",
            "COLLAB_HOME": str(root / "home"), "COLLAB_PEERS_DIR": str(root / "peers"), "PYTHONPATH": str(Path(D.__file__).parents[2])}
        self.fd, theirs = pty.openpty()
        self.size(40, 120)
        self.proc = subprocess.Popen([sys.executable, "world.py", str(frame)], cwd=root, env=env, stdin=theirs, stdout=theirs, stderr=theirs,
                                     start_new_session=True, preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0))
        os.close(theirs)
        self.reader = threading.Thread(target=self._drain, daemon=True)
        self.reader.start()
        self.until(lambda: b"NEEDS YOU" in self.seen)
        time.sleep(.5)

    def _drain(self) -> None:
        try:
            while more := os.read(self.fd, 65536):
                self.seen += more
        except OSError:
            pass

    def until(self, true, seconds=30.0) -> None:
        end = time.monotonic() + seconds
        while not true():
            assert time.monotonic() < end and self.proc.poll() is None, (
                f"it did not come in {seconds:.0f} s, and the program " + ("runs" if self.proc.poll() is None else f"has ended with {self.proc.returncode}"),
                self.log()[-5:], self.seen[-600:])
            time.sleep(.01)

    def size(self, rows: int, columns: int) -> None:
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))

    def type(self, *what) -> None:
        """Bytes, a time to wait, or a new size. `late`: by how much the longest wait went over its time."""
        self.late = 0.0
        for one in what:
            if isinstance(one, float):
                began = time.monotonic()
                time.sleep(one)
                self.late = max(self.late, time.monotonic() - began - one)
            elif isinstance(one, tuple):
                self.size(*one)
            else:
                os.write(self.fd, one.encode())

    def log(self) -> list:
        return [json.loads(line) for line in written(self.root / "log").splitlines()]       # while it writes: half a line is none yet

    def did(self) -> list:
        return [what if "text" not in said else (what, said["text"]) for what, said in self.log() if what not in ("key", "painted")]

    def last(self) -> dict:
        return next((said for what, said in reversed(self.log()) if what == "key"), {})

    def reads(self, since: float, keys=()) -> None:
        """Until it has read something typed after that moment, or one of these keys. NOT IF IT HAS ENDED, or for ever: what came of it is asked behind this."""
        end = time.monotonic() + 10
        while time.monotonic() < end and self.proc.poll() is None:
            if (said := self.last()).get("at", 0) >= since and (not keys or said["key"] in keys):
                return
            time.sleep(.01)

    def key(self, key: str) -> dict:
        """One key, and what the dashboard had behind it: ITS OWN entry. The last one in the record may be that of a key before, which came to the disk late."""
        had = sum(what == "key" and said["key"] in self.codes(key) for what, said in self.log())
        sent = time.monotonic()
        self.type(key)
        self.until(lambda: sum(what == "key" and said["key"] in self.codes(key) for what, said in self.log()) > had)
        return {**next(said for what, said in reversed(self.log()) if what == "key" and said["key"] in self.codes(key)), "sent": sent}

    @staticmethod
    def codes(key: str) -> tuple:
        return (10, 13) if key == "\r" else (ord(key),)

    def typed(self, *what) -> None:
        """Typed, and then waited for until its last letter is in the record: what did not come of it is asked behind that."""
        *before, last = what
        self.type(*before)
        letter = self.codes(last[-1])
        began, much = time.monotonic(), sum(one in letter for one in map(ord, last))
        self.type(last)
        self.until(lambda: sum(what == "key" and said["key"] in letter and said["at"] >= began for what, said in self.log()) >= much)

    def paints(self, since: float = 0.0) -> int:
        """Until the frame behind the last key is done: what is typed before that waits behind it, and is the line's. How many there were since."""
        def frames() -> list:
            return [said["at"] for what, said in self.log() if what == "painted"]
        self.until(lambda: max(frames(), default=0.0) >= self.last()["at"])
        return sum(at >= since for at in frames())

    def shuts(self) -> None:
        """Esc until nothing is open: one that is read together with what is behind it shuts nothing."""
        for _ in range(20):
            if self.last().get("text") is None:
                return
            self.type("\x1b", .3)
        self.until(lambda: self.last().get("text") is None, 1)

    def held_up(self) -> None:
        """The loop stands still from now, for 0.6 s."""
        (self.root / "slow-now").unlink(missing_ok=True)
        (self.root / "slow").touch()
        self.until((self.root / "slow-now").exists)

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(10)
        # ITS READER FIRST, which ends with the program. THE NUMBER IS GIVEN TO THE NEXT TERMINAL AT ONCE, and a reader that was late read on there: the next test
        # saw half a screen, waited 30 s for the rest and was red, once in forty runs of this file (2027-01-02).
        self.reader.join(10)
        assert not self.reader.is_alive(), "somebody else still has its terminal"
        os.close(self.fd)


def test_half_a_line_that_another_process_is_writing_is_none_yet(tmp_path):
    """The record of a dashboard was read as it wrote: «Unterminated string» (`whole_lines`)."""
    one, log = Pty.__new__(Pty), tmp_path / "log"
    one.root = tmp_path
    assert one.log() == [] and written(log) == ""
    first, second = [json.dumps(["key", {"key": n, "text": "é"}], ensure_ascii=False).encode() + b"\n" for n in (111, 112)]
    for end in range(len(second)):                          # each place where it can be torn, in the middle of a letter too
        log.write_bytes(first + second[:end])
        assert one.log() == [["key", {"key": 111, "text": "é"}]] and one.last()["key"] == 111
    log.write_bytes(first + second)
    assert one.last()["key"] == 112
    log.write_bytes(first[:-1])
    assert one.log() == []


@pytest.fixture()
def screen(tmp_path):
    opened = []

    def start(frame=0.0, **more):
        (tmp_path / str(len(opened))).mkdir()
        opened.append(Pty(tmp_path / str(len(opened)), frame, **more))
        return opened[-1]
    yield start
    for one in opened:
        one.close()


def slowly(text, apart=0.012):
    return [part for letter in text for part in (letter, apart)]


@pytest.mark.parametrize("frame", [0.0, 0.03], ids=["as it paints", "each frame 30 ms longer"])
def test_a_paste_right_into_what_a_person_opened_is_whole_whatever_its_first_letter(screen, frame):
    """Half a second after the key, and nothing typed between them. «preview team-map» after `:` closed the line and was gone:
    its «p» was looked behind as if nothing were open. «hide health» was taken, and so no test noticed."""
    one = screen(frame)
    for key, paste in ((":", "preview team-map"), (":", "hide health"), ("?", "please say who"), ("!", "slow it felt"),
                       ("p", "release freeze"), ("a", "quite so, merge it"), ("a", "all of it: stop, ask? no!")):
        assert one.key(key)["text"] == "", key              # IT IS OPEN, and then half a second: counted from the typing, a screen that stood still had none of it
        one.typed(.5, paste)
        assert one.last()["text"] == paste, (key, paste, one.last())
        one.shuts()
    one.key("m")
    one.type(.5)
    one.key("\t")
    one.typed(.1, "quite many words, stop")
    assert one.last()["text"] == "quite many words, stop"
    assert one.did() == [] and one.proc.poll() is None


def test_a_pause_is_asked_shown_back_and_given_on_a_real_terminal(screen):
    """The whole way of key `p`, by hand: the reason, Enter, a second Enter that is no yes, and Ctrl-X. And `u` undoes. With `y` for
    the yes a pasted «yes do it» was one by its first letter (review, M2)."""
    one = screen()
    one.key("p")
    one.typed(.3, *slowly("release freeze", .06)[:-1])
    for _ in range(2):
        one.type(.3)
        one.key("\r")
    assert one.did() == [] and one.last()["text"] == "release freeze"
    one.typed(.3, "yes do it\x18")
    one.typed(.4, "yes do it")
    one.typed(.3, *slowly("yes, now", .06)[:-1])
    one.type(.1)
    one.key("\r")
    assert one.did() == [] and one.last()["text"].startswith("release freeze"), one.last()
    one.type(.3, "\x18")
    one.until(one.did, 20)
    assert [what[0] for what in one.did()] == ["pause"]
    one.type(.3, "u")
    one.until(lambda: len(one.did()) > 1, 20)
    assert one.did()[1:] == [("layout", "undo")]


@pytest.mark.parametrize("paused", [False, True], ids=["while work runs", "while it is paused"])
def test_no_words_typed_or_pasted_pause_or_lift_anything_on_a_real_terminal(screen, paused):
    """The review's own sentences, key by key at a hand's pace and as one paste, and every printable character there is. With `y` for a
    yes the first three lifted somebody else's pause, and the pairs paused everybody. One Ctrl-X by itself, last, does lift it."""
    from test_p_pauses_and_resumes_from_the_dashboard import MESSAGES
    one = screen(paused=paused)
    every = "".join(chr(c) for c in range(32, 127) if chr(c) not in "qQ")
    for text in [*MESSAGES, "p" + every + "\n" + "y" + every + "\n", ("pyYpY" * 30 + "\n") * 20]:
        by_hand = slowly(text.replace("\n", "\r"), .03) if len(text) < 60 else [text.replace("\n", "\r")]
        for what in (by_hand, [text.replace("\n", "\r")]):
            one.typed(*(what if isinstance(what[-1], str) else what[:-1]))
            one.type(.3)
            one.shuts()
            assert one.proc.poll() is None and not [did for did in one.did() if did[0] == "pause"], (text, one.did()[-3:])
    if paused:
        one.type("\x1bOB", .3)
        one.key("p")
        one.type(.3, "\x18")
        one.until(lambda: ("pause", "resume ") in one.did(), 20)


def test_what_the_terminal_says_beside_a_persons_key_takes_nothing_from_it(screen):
    """On a screen that is slow a new size, a report of the focus, a wheel notch or a click comes at once with the key, and the key was dropped."""
    one = screen()
    wheel, click = "\x1b[<64;10;10M", "\x1b[<0;10;10M\x1b[<0;10;10m"
    acts = 0
    for beside in (["c", (39, 119)], [(40, 120), "c"], ["c", wheel], [click, .1, "c"], ["c", "\x1b[I"]):
        one.held_up()
        one.type(*beside)
        acts += 1
        one.until(lambda: len(one.did()) >= acts, 15)       # a key that was dropped does nothing, however long it is waited for
        one.type(.3)
        assert one.did() == ["window"] * acts, (beside, one.last())
    one.held_up()
    one.type("q", .1, wheel, (39, 119))
    try:
        one.proc.wait(30)
    except subprocess.TimeoutExpired:
        raise AssertionError(("the «q» was dropped: it runs on 30 s after", one.last())) from None
    assert one.did()[-1] == "ended"


SENTENCES = ("please stop the queue", "is the queue ready", "can you answer me")


def _sends(one, sentence):
    """What was typed went as the message, whole and once, and nothing else was done."""
    one.type(.4, "\r")
    one.until(one.did, 20)
    one.type(.3)
    assert one.did() == [("sent", sentence)] and one.proc.poll() is None, one.did()


@pytest.mark.parametrize("sentence", SENTENCES)
def test_on_a_screen_that_stood_still_a_message_is_a_message(screen, sentence):
    """0.6 s, in which some letters have come already. And where it stands right behind the `m`."""
    one = screen()
    one.held_up()
    one.typed(*slowly("m\t" + sentence, .1)[:-1])
    _sends(one, sentence)
    two = screen()
    (two.root / "hold").touch()
    two.typed(*slowly("m\t" + sentence, .1)[:-1])
    _sends(two, sentence)


@pytest.mark.parametrize("sentence", SENTENCES)
def test_keys_that_come_in_lumps_are_a_message(screen, sentence):
    """As over a bad connection: the `m` and the Tab in one, then the rest by letters; and all of it at once."""
    one = screen()
    one.typed("m\t", .1, *slowly(sentence, .05)[:-1])
    _sends(one, sentence)
    two = screen()
    two.typed("m\t" + sentence)
    _sends(two, sentence)


@pytest.mark.parametrize("apart", [0.005, 0.019, 0.021, 0.12])
@pytest.mark.parametrize("key", "m:?!pa")
def test_what_a_key_opens_stays_open_however_soon_the_next_one_comes(world, key, apart):
    """`APART_S`, 20 ms, tells a yes and an Enter that come by themselves, and opens or closes nothing any more."""
    world.dash.intakes = {"mine": [{"id": "in_1", "state": "awaiting_clarification", "requester_id": world.model.profile.participant_id, "handler_id": "p_c",
                                    "questions": [{"question_id": "q_1", "question": "Round?", "answer": None}]}]}
    world.model.snapshot = {**(world.model.snapshot or {}), "paused": None}
    world.press(key)
    world.press("quiet, please", apart=apart)
    assert not world.acted and (world.writing() if key == "m" else world.dash.prompt == "quiet, please"), (world.dash.prompt, world.dash.notice)


@pytest.mark.parametrize("line, does", [
    ("come and see", ["c"]), (":hide health\r", ["hide health"]), ("stands, so be it", ["s"]), ("until noon", ["undo"]), ("hello there", [])])
def test_a_line_pasted_into_the_wrong_window_acts_by_its_letters(world, line, does):
    """AS IN 2.5.1, AND NAMED IN THE NOTES, with `u`, `a` and `p` that are new. It is the price of the guard's going."""
    world.dash.held_goals = {"to_start": [{"goal_id": "g_1", "name": "x"}]}         # the reader of the store, which knows of none, was before
    world.press(line, waiting=True)
    until = time.perf_counter() + 5
    while world.dash.going and time.perf_counter() < until:
        time.sleep(.005)
    assert world.acted[:len(does)] == does and bool(world.acted) == bool(does)


def test_a_line_that_begins_with_esc_is_one_key_of_the_terminals(screen):
    one = screen()
    one.type("\x1bmy hello to all of you, q", .5)
    assert one.did() == [] and one.proc.poll() is None and one.key("j")["text"] is None


@pytest.mark.parametrize("turns", [136, 137, 138, 400])
def test_however_often_the_wheel_turned_behind_a_key_the_next_is_taken(screen, turns):
    """What was read behind a key was given back to curses, whose queue holds 136: with one more, the viewer slept for good (2027-01-02)."""
    wheel = "\x1b[<64;10;10M" * turns
    for key in "m:a":
        one = screen()
        one.held_up()
        one.type(key + wheel, .8)
        one.typed("x")
        assert one.last()["text"] is not None and one.proc.poll() is None, key
    one = screen()
    one.type("m", .4, "\t", .1, "draft", .3, "\x1b", .6)
    one.held_up()
    one.type("q" + wheel, 1.2)
    assert one.proc.poll() is None, "a draft is kept behind the first"
    one.type("q")
    one.proc.wait(20)
    assert one.did()[-1] == "ended"


def test_nothing_gives_curses_back_more_than_two_keys(monkeypatch):
    """The word on the focus is looked for in every pair of keys behind an Esc; the two other places give one each."""
    import itertools
    from collab.client import tui
    back = []
    monkeypatch.setattr(curses, "ungetch", back.append)
    for pair in itertools.product([27, 73, 79, 91, 109, 113, curses.KEY_UP, curses.KEY_RESIZE, curses.KEY_MOUSE, -1], repeat=2):
        back.clear()
        keys = list(pair)
        tui.FocusReports(type("W", (), {"getch": lambda self: keys.pop(0) if keys else -1})()).read(27)
        assert len(back) <= 2, pair
    assert inspect.getsource(tui).count("curses.ungetch(") == 3, "another place gives keys back: how many at most?"


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed")
def test_in_a_real_terminal_a_persons_keys_go_where_they_belong_and_a_held_arrow_moves(tmp_path):
    """By execution, and by a hand's keys: a new size as they type, a draft, and the two `q` that end it."""
    # What an open composer says wherever its focus is. «Enter: send» comes only after Tab.
    OPEN = "Esc: keep draft"
    script, sent, slow = tmp_path / "world.py", tmp_path / "sent", tmp_path / "slow"
    script.write_text(f"""
import faulthandler
faulthandler.dump_traceback_later(55, file=open({str(tmp_path / "where")!r}, "w"))     # where it is, if it has drawn nothing by then
from collab import demo
from collab.client import composer, tui
drawn = tui.Tui.draw
def draw(self, win):
    drawn(self, win); faulthandler.cancel_dump_traceback_later()
tui.Tui.draw = draw
real = composer.Composer.__init__
def init(self, profile, **k):
    def send(*a, **kw):
        open({str(sent)!r}, "a").write(repr(kw) + chr(10))
        return composer.Receipt(True, "stored")
    real(self, profile, **{{**k, "send": send}})
composer.Composer.__init__ = init
import os, time
def refresh():
    if os.path.exists({str(slow)!r}):
        os.rename({str(slow)!r}, {str(slow) + "-now"!r}); time.sleep(1)
m = demo.model(); m.refresh_side = refresh
tui.run(m.profile, view="dashboard", model=m)
print("ENDED")
time.sleep(60)     # tmux goes with its last pane, and nobody could have read that word
""")
    name = f"collab-line-{os.getpid()}-{time.monotonic_ns() % 100000}"
    env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")} | {
        "HOME": str(tmp_path), "COLLAB_CONFIG": str(tmp_path / "config.json"), "COLLAB_STATE_DIR": str(tmp_path / "state"),
        "COLLAB_HOME": str(tmp_path / "home"), "COLLAB_PEERS_DIR": str(tmp_path / "peers"), "TERM": "xterm-256color",
        "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}

    def call(*args):
        return subprocess.run(["tmux", "-L", name, "-f", "/dev/null", *args], env=env, check=True, capture_output=True,
                              text=True, timeout=10).stdout

    def see(what, there=True, seconds=20):
        until = time.monotonic() + seconds
        while (what in (screen := call("capture-pane", "-p"))) != there:
            where = tmp_path / "where"
            assert time.monotonic() < until, (f"{what!r} did not {'come' if there else 'go'} in {seconds} s", screen.strip() or "an empty screen", where.read_text() if where.exists() else "")
            time.sleep(.05)
        return screen

    def by_hand(*keys):
        """The person's own, a tenth of a second apart."""
        time.sleep(.1)
        call("send-keys", *keys)
    try:
        call("new-session", "-d", "-x", "120", "-y", "40", shlex.join([sys.executable, str(script)]))
        see("NEEDS YOU", seconds=60)                        # Python's start and all its modules: 20 s were not enough once, at a load of some 16 (2027-01-01)
        before = next(row for row in see("▸").splitlines() if "▸" in row)
        call("send-keys", *["Down"] * 41)
        until = time.monotonic() + 20
        while next(row for row in see("▸").splitlines() if "▸" in row) == before:
            assert time.monotonic() < until, "forty-one steps, and none was taken in 20 s"
            time.sleep(.05)
        # ONE KEY OF THE PERSON'S, while the screen is slow and the window gets a new size, which is read first.
        slow.touch()
        until = time.monotonic() + 20
        while not Path(f"{slow}-now").exists():
            assert time.monotonic() < until, "it never read the side again"
            time.sleep(.01)
        call("resize-window", "-x", "110", "-y", "38")
        by_hand("m")
        see(OPEN)
        by_hand("Tab")
        by_hand("-l", "pasted: quite many words")
        see("pasted: quite many words")
        by_hand("Escape")
        see(OPEN, there=False)
        by_hand("q")
        see("press q again")                                # a draft is kept behind the first
        by_hand("q")
        see("ENDED")
    finally:
        subprocess.run(["tmux", "-L", name, "kill-server"], env=env, capture_output=True, timeout=10)
