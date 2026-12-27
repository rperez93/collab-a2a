"""A line that a program types into the dashboard's pane, or a person pastes into the wrong window, does nothing by its letters.

«my message for the other window» and an Enter a moment later: its «m» opened the composer, the rest was a message there, and
the Enter sent it to the room. A «q» in one ended the viewer, a «:» at its beginning was a layout command. The faults of
the mend would be a held arrow that stops scrolling, since it comes as fast, and a paste that is refused where a person had
opened something to paste it into.
"""
from __future__ import annotations

import curses
import inspect
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from collab.client import answering
from collab.client import dashboard as D
from collab.client import tui as T
from collab.protocol import KIND_CHAT, Envelope
from test_the_dashboard_answers_the_five_questions import HERE, TS, FakeModel, _isolated, _paint  # noqa: F401 – fixture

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


@pytest.mark.parametrize("behind, more", [
    ([], False), ([ord("u"), ord("i")], True), ([10], True), ([curses.KEY_DOWN], True),
    ([curses.KEY_RESIZE], False), ([27, 91, 73], False), ([27], False),
    ([curses.KEY_RESIZE, curses.KEY_RESIZE, ord("u"), ord("i")], True), ([curses.KEY_RESIZE, 27, 91, 79], False)])
def test_a_new_size_or_a_word_on_the_focus_behind_a_key_makes_no_line_of_it(monkeypatch, behind, more):
    """While the screen was slow for a second, a person pressed `q` and the window changed its size: the `q` was dropped, with
    «a line came all at once» at the foot. Whatever was read to look is there again, in its order."""
    win = Waiting(monkeypatch, *behind)
    assert T.more_behind(win, T.FocusReports(win)) is more
    assert win.keys == behind


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed")
def test_in_a_real_terminal_a_line_opens_nothing_and_a_held_arrow_moves(tmp_path):
    """By execution: the whole line in one write and its Enter 0.2 s later, which is how collab's own `pane_typing` types."""
    # What an open composer says wherever its focus is. «Enter: send» comes only after Tab: one that the «m» of a line had
    # just opened did not say it, and passed for closed.
    OPEN = "Esc: keep draft"
    script, sent, slow = tmp_path / "world.py", tmp_path / "sent", tmp_path / "slow"
    script.write_text(f"""
from collab import demo
from collab.client import composer, tui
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

    def see(what, there=True):
        until = time.monotonic() + 20
        while (what in (screen := call("capture-pane", "-p"))) != there:
            assert time.monotonic() < until, (what, there, screen)
            time.sleep(.05)
        return screen

    def by_hand(*keys):
        """The person's own, a tenth of a second apart. Sent as soon as the screen showed the last one, a Tab came within
        `APART_S` of the «m» before it, and the two were a line."""
        time.sleep(.1)
        call("send-keys", *keys)
    try:
        call("new-session", "-d", "-x", "120", "-y", "40", shlex.join([sys.executable, str(script)]))
        see("NEEDS YOU")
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
        time.sleep(.5)
        assert next(row for row in see("▸").splitlines() if "▸" in row) != before, "forty-one steps, and none was taken"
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
        by_hand("q")                                        # twice: a draft is kept behind the first
        see("ENDED")
    finally:
        subprocess.run(["tmux", "-L", name, "kill-server"], env=env, capture_output=True, timeout=10)
