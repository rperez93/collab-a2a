"""A line that a program types into the dashboard's pane, or a person pastes into the wrong window, does nothing by its letters.

«my message for the other window» and an Enter a moment later: its «m» opened the composer, the rest was a message there, and
the Enter sent it to the room. A «q» in one ended the viewer, a «:» at its beginning was a layout command. The faults of
the mend would be a held arrow that stops scrolling, since it comes as fast, and a paste that is refused where a person had
opened something to paste it into.
"""
from __future__ import annotations

import curses
import fcntl
import inspect
import json
import os
import pty
import re
import shlex
import shutil
import statistics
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
#: What only shows or moves. With `D.ACTS`, every key the dashboard has.
SHOWS = {ord(c) for c in "12345zbjk"} | {9, curses.KEY_BTAB, 27, curses.KEY_UP, curses.KEY_DOWN, curses.KEY_PPAGE, curses.KEY_NPAGE}
#: What the person is told, by whichever key.
SAID = "a line came all at once, typed or pasted: nothing was opened by it, and nothing sent"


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


BURSTS = [{"apart": 0.001}, {"waiting": True}]


@pytest.mark.parametrize("burst", BURSTS, ids=["by the clock", "by the loop"])
@pytest.mark.parametrize("key", sorted(map(chr, D.ACTS)))
def test_no_key_that_opens_or_acts_does_so_inside_a_line(world, key, burst):
    """Each of the table, as the second letter of a line that began with one that is no key; and as the person's own it does
    what it did, even right after."""
    stays = world.press("x")
    stays += world.press(key + "ello world\n", **burst)
    assert all(stays) and world.dash.prompt is None and not world.writing() and not world.acted
    assert world.dash.notice == SAID
    stays = world.press([10])
    assert all(stays) and not world.acted and world.press("y") == [True]
    [stays] = world.press(key)
    assert world.dash.notice != SAID
    if key in "qQ":
        assert stays is False
    elif key == "m":
        assert world.writing()
    elif key in ":!?":
        assert world.dash.prompt == "" and world.dash.prompt_kind == key


@pytest.mark.parametrize("first", ["m", ":", "?", "!"])
def test_what_the_first_letter_opened_is_closed_by_the_second(world, first):
    """Where the line arrives in pieces the loop finds nothing behind its first letter: that opens, and is closed again. What
    was in the composer from before is still its draft."""
    world.press("m")
    world.press([9])
    world.press("draft")
    world.press([27])
    kept = world.composer.text
    assert "draft" in kept and not world.writing()
    world.press(first)
    assert world.writing() if first == "m" else world.dash.prompt == ""
    stays = world.press("essage for the other window, q", apart=0.001)
    assert all(stays) and not world.writing() and world.dash.prompt is None and world.dash.notice == SAID
    world.press([10, 10], apart=0.2)
    assert world.composer.text == kept and not world.acted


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


def test_the_person_is_told_once_and_the_notice_goes(world):
    """At the foot, in the words that the key `a` has for it; and a letter of that line does not take them away again."""
    world.press("x")
    world.press("come and see, more of it: q", apart=0.001)
    assert SAID[:60] in _paint(world, 120, 40, now=NOW).splitlines()[-1] and not world.acted
    world.press([curses.KEY_DOWN])
    assert world.dash.notice == "", "the next key of the person's is an ordinary one"


def test_every_key_of_the_dashboard_is_on_one_side_of_the_table():
    """So that a new one is put on one. Read from the code, and the table in words is held against the set."""
    source = inspect.getsource(D.handle)
    named = {ord(c) for c in re.findall(r'ord\("(.)"\)', source)} | set(D.FOCUS_KEYS) | {ord("m"), ord("q"), ord("Q")}
    assert named <= D.ACTS | SHOWS, {chr(k) for k in named - D.ACTS - SHOWS}
    assert not D.ACTS & SHOWS
    text = Path(D.__file__).read_text()
    table = text[text.index("#: | opens or acts"):text.index("ACTS = frozenset")]
    left = "".join(row.split("|")[1] for row in table.splitlines() if row.count("|") == 3)
    assert {ord(c) for c in re.findall(r"`(.)`", left)} | {ord("Q")} == set(D.ACTS)


class Waiting:
    """A window with these keys waiting, and curses' own way to give one back: the last given is the first read."""

    def __init__(self, monkeypatch, *keys):
        self.keys = list(keys)
        monkeypatch.setattr(curses, "ungetch", lambda key: self.keys.insert(0, key))

    def getch(self):
        return self.keys.pop(0) if self.keys else -1

    def timeout(self, _ms):
        pass


@pytest.mark.parametrize("behind, more", [
    ([], False), ([ord("u"), ord("i")], True), ([10], True), ([curses.KEY_DOWN], True),
    ([curses.KEY_RESIZE], False), ([27, 91, 73], False), ([27], False),
    ([curses.KEY_RESIZE, curses.KEY_RESIZE, ord("u"), ord("i")], True), ([curses.KEY_RESIZE, 27, 91, 79], False),
    ([curses.KEY_MOUSE], False), ([curses.KEY_MOUSE, ord("u")], True), ([27, 91, 73, ord("u")], True),
    ([27, 91, 79, 27, 91, 73], False), ([27, 91, 48, 109, ord("u")], True), ([27, ord("u")], True), ([27, 91, 73, 27], False)])
def test_the_terminals_own_words_behind_a_key_are_looked_past(monkeypatch, behind, more):
    """While the screen was slow for a second, a person pressed `q` and the window changed its size: the `q` was dropped, with
    «a line came all at once» at the foot; a wheel notch and a click did the same. And a line behind such a word is one: with an
    Esc taken for its end, «q», a report, «uit what you do» ended the viewer. What was read to look is there again, in its order."""
    win = Waiting(monkeypatch, *behind)
    assert T.more_behind(win, T.FocusReports(win)) is more
    assert win.keys == behind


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
hand, inside, dropped = tui.Tui.handle, [], answering.drop
def drops(dash):                                            # a line that begins with Esc: the loop drops it, and `handle` never hears of it
    dropped(dash)
    if not inside:
        note("key", key=27, at=time.monotonic(), notice=dash.notice, text=None)
answering.drop = drops
def handled(self, key):
    inside.append(key)
    try:
        stays = hand(self, key)
    finally:
        inside.clear()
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
def test_a_line_whose_first_letter_is_read_by_itself_does_nothing(screen, frame):
    """In pieces, as it comes through a slow connection or from two commands, and as a program types it that sends key after
    key. «m», 25 ms, «y message for you⏎go on now⏎» put «go on now» into the room, five times of five; «q» and then its rest
    ended the viewer, and «stop it» at 12 ms a key started an agent (review, M1 and M2). The gaps are real, and nothing here
    tells the viewer what came together.

    THE ENTER BEHIND A LINE IS TYPED WHEN THE LINE HAS BEEN READ. After 0.2 s of its own it was red once in some fifty runs (2026-12-30): a viewer that stood
    still for longer read the two as one, and the notice was on its screen and not in the record here."""
    one = screen(frame)

    def typed(line, held=False):
        one.type("\x1b", .1, "\x1bOB", .3)                      # the notice of the one before goes
        if line[0][0] != "\x1b":
            for _ in range(20):                                 # AGAIN, while it stays: a viewer that stood still takes the Esc and the key behind it for one
                if one.last().get("notice") == "":              # sequence, and neither takes the notice away. Waited for, it was red here on 2027-01-01, at a load of ten.
                    break
                one.type("\x1bOB", .3)
            one.until(lambda: one.last().get("notice") == "", 5)
        if held:
            one.held_up()
        began, stood = time.monotonic(), one.last().get("stood", 0)
        if any("\x1b" in part for part in line if isinstance(part, str)):
            one.type(*line)
            one.reads(began)                                # what is dropped as one has one entry
        else:
            one.typed(*(line if isinstance(line[-1], str) else line[:-1]))
        late = one.late
        one.type(.2)
        if one.proc.poll() is None:
            one.key("\r")
        one.type(.3)
        # OR THE PROGRAM ITSELF STOOD STILL, which its record says: by its clock the letters were a hand's then (2027-01-02, at a load of 15).
        return (one.did() == [] and one.proc.poll() is None and one.last()["text"] is None and one.last()["notice"] == SAID,
                max(late, one.last().get("stood", 0) - stood))
    again = []
    for line in (["quit it"], ["m", .005, "y words\rgo on\r"], ["m", .025, "y words\rgo on\r"], ["m", .1, "y words\rgo on\r"],
                 ["m", .025, *slowly("y words\rgo on\r")], [":", .025, "hide health\r"], ["?", .025, "who did it\r"], ["a", .025, "ll is well"],
                 ["q", .005, "uit what you do"], ["s", .005, "top please"], ["c", .005, "ome here"], ["p", .005, "lease stop"],
                 ["p", .025, "lease stop\r\x18"], ["u", .005, "ndo it"], slowly("please y"), slowly("undo"), slowly("quit it"), slowly("stop it"),
                 slowly("the faq"), ["q\x1b[Iuit what you do"], ["s\x1b[0mtop please"], ["m\x1b[31my words"], ["\x1b[31mmy words for the other window"], ["\x1bmy hello\rgo on\r"]):
        for _ in range(5):
            nothing, late = typed(line)
            if nothing or late < .005:
                break
            one = screen(frame)             # THIS MACHINE WAS LATE, and 25 ms apart they are a hand's: asked again, five times at the most
            again.append("".join(part for part in line if isinstance(part, str)))
        # FOR THREE LINES OF THEM, and it is printed: a fault that comes now and then, and holds the program up as it comes, was asked away.
        assert len(set(again)) <= 3, (again, "a machine so late says nothing of these lines, or the program makes itself late")
        assert nothing, (line, late, one.did(), one.last(), "and the Enter behind it leaves the notice standing")
    for line in (["\x1bmy hello\rgo on\r"], ["quit it"]):
        assert typed(line, held=True)[0], (line, "by a viewer that stood still meanwhile", one.did(), one.last())
    one.held_up()
    assert typed(["quit it"])[0], ("by a viewer that stood still before it", one.did(), one.last())
    one.paints()
    assert one.key("j")["notice"] == ""
    print(f"\nasked again: {len(again)} times, {again}")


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


def test_a_line_cut_in_two_is_one_behind_a_frame_that_takes_long(screen):
    """The rest comes 25 ms after the first letter, while the one frame between them takes 0.4 s. By the time since the opening key it
    was a person's text, and sent (review, M4). A paste of theirs is kept once a frame has shown nothing behind the key."""
    one = screen()
    for line in (["m", .025, "y words\rgo on\r"], [":", .1, "preview it\r"], ["?", .06, "who did it\r"]):
        for _ in range(5):
            (one.root / "hold").touch()
            began = time.monotonic()
            one.typed(*line)
            one.until((one.root / "held").exists)
            assert one.did() == [] and one.last()["text"] is None and one.last()["notice"] == SAID, (line, one.did(), one.last())
            # THE SLOW FRAME COMES BEHIND THE WHOLE LINE where the machine was 5 ms late and both parts were read as one. 0.1 s was waited here,
            # and the `j` was behind that frame, and the line's (2027-01-02, at a load of 8; with 1 ms for the 25, each time).
            frames = one.paints(began)
            (one.root / "held").unlink()
            one.type(.1)
            assert one.key("j")["notice"] == ""
            one.type(.3)
            if frames > 1:
                break                       # one behind the first letter, one behind the rest: it was cut, and else it is asked again
        else:
            raise AssertionError((line, "both parts were read as one, five times: nothing was asked of a line cut in two"))
    one.key(":")
    one.type(.4)
    one.held_up()
    one.typed("preview team-map")
    assert one.last()["text"] == "preview team-map", "it waited behind a slow screen, long after the key"


def test_a_pause_is_asked_shown_back_and_given_on_a_real_terminal(screen):
    """The whole way of key `p`, by hand: the reason, Enter, a second Enter that is no yes, and Ctrl-X. And `u` undoes. A line that BEGINS
    with the yes is none: with `y` for it, a pasted «yes do it» was one by its first letter (review, M2)."""
    one = screen()
    one.key("p")
    one.typed(.3, *slowly("release freeze", .06)[:-1])
    for _ in range(2):
        one.type(.3)
        one.key("\r")
    assert one.did() == [] and one.last()["text"] == "release freeze"
    one.typed(.3, "\x18yes do it")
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


def test_a_persons_own_key_acts_and_waits_twenty_milliseconds_for_it(screen):
    """MEASURED on 2026-12-27, at a load of 20: from the key to what it does 20.2 to 20.3 ms, ten times. And on a screen that is slow, a new size, a report of the focus, a wheel notch or a
    click beside it makes no line of it: each of them came at once with the key, and the key was dropped."""
    one, took, its = screen(), [], []
    for _ in range(10):
        stood = one.last().get("stood", 0)
        said = one.key(":")
        took.append(said["at"] - said["sent"])
        its.append(took[-1] - (said["stood"] - stood))      # without what the program itself was late
        one.type(.3)
        one.shuts()
        one.type(.1)
    print(f"\nkey to act: {min(took) * 1e3:.1f} to {max(took) * 1e3:.1f} ms, median {statistics.median(took) * 1e3:.1f}")
    # NEVER SOONER, in any of the ten; and no later than that in the middle of them, without the time this process stood still. By the quickest of ten
    # a dashboard that let nine keys wait for 0.3 s was green.
    assert answering.APART_S * .9 <= min(took), took
    assert statistics.median(its) < .15, (took, its)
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


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed")
def test_in_a_real_terminal_a_line_opens_nothing_and_a_held_arrow_moves(tmp_path):
    """By execution: the whole line in one write and its Enter 0.2 s later, which is how collab's own `pane_typing` types."""
    # What an open composer says wherever its focus is. «Enter: send» comes only after Tab: one that the «m» of a line had
    # just opened did not say it, and passed for closed.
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
        """The person's own, a tenth of a second apart. Sent as soon as the screen showed the last one, a Tab came within
        `APART_S` of the «m» before it, and the two were a line."""
        time.sleep(.1)
        call("send-keys", *keys)
    try:
        call("new-session", "-d", "-x", "120", "-y", "40", shlex.join([sys.executable, str(script)]))
        see("NEEDS YOU", seconds=60)                        # Python's start and all its modules: 20 s were not enough once, at a load of some 16 (2027-01-01)
        for line in ("my message for the other window", "quit what you are doing", ":hide health", "please ask him, quickly"):
            time.sleep(.1)          # away from the key before it, or the clock tells the line and the loop need not: «q» is
            call("send-keys", "-l", line)                   # the letter that cannot be taken back once it was handled
            see("a line came all at once")
            time.sleep(.2)
            call("send-keys", "Enter")
            time.sleep(.3)
            screen = see("NEEDS YOU")
            assert OPEN not in screen and "HEALTH" in screen and "ENDED" not in screen and not sent.exists(), (line, screen)
            by_hand("Down")                                 # the person's own, by itself: the notice goes
            see("a line came all at once", there=False)
        before = next(row for row in see("▸").splitlines() if "▸" in row)
        call("send-keys", *["Down"] * 41)
        until = time.monotonic() + 20
        while next(row for row in see("▸").splitlines() if "▸" in row) == before:
            assert time.monotonic() < until, "forty-one steps, and none was taken in 20 s"
            time.sleep(.05)
        # ONE KEY OF THE PERSON'S, while the screen is slow and the window gets a new size: that is read first, and the «m»
        # behind it was taken for the rest of a line.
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
