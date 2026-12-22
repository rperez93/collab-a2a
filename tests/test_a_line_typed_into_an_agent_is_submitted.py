"""Collab's wake line was typed into Claude Code, left in its prompt, and recorded as delivered.

The text and its Enter went in one `send-keys`, so the program read both at once and took them for a paste. A pause
between them left it so for an agent that did not read for longer than the pause. Every test there was checked the
arguments tmux was given, which were as intended. HERE A PROGRAM READS THEM in a real tmux, by the rule the real CLI
showed (2.1.355, 2026-12-22): an Enter that arrives together with a long text is text. It draws a prompt box as
that CLI does – the line wrapped in it, the cursor at the line's end – and what it was given above.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time

import pytest

from collab import wake
from drawn_pane import DrawnPane

needs_tmux = pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")
WAKE_LINE = ("collab: messages arrived — read /home/user/.local/state/collab/repositories/a1b2c3d4e5f6/agents/a/"
             "prompt-7.txt at the next safe task boundary")

#: argv: the log, and how it behaves. `deaf`: once there is something to read, it does not read for half a
#: second. `blind`: it draws nothing of what it is given, and nothing else. `hides`: it shows how much it was given, as
#: «[Pasted text]», and not what. `loses`: the first Enter after a text is not heard.
PROMPT = r'''
import json, os, select, sys, time, tty, unicodedata
log, how = open(sys.argv[1], "w", buffering=1), sys.argv[2:]
tty.setraw(0)
held, given, lost = "", [], False
def draw():
    wide, _ = os.get_terminal_size()
    rows, row, taken = [], "", 0
    for c in "" if "blind" in how else f"[Pasted text, {len(held)}]" if "hides" in how and held else held:
        w = 2 if unicodedata.east_asian_width(c) in "WF" else 1
        if taken + w > wide - 6:
            rows, row, taken = [*rows, (row, taken)], "", 0
        row, taken = row + c, taken + w
    rows.append((row, taken))
    out = ["\x1b[H\x1b[2J", *(f"> {g[-60:]}\r\n" for g in given[-3:]), "\u256d" + "\u2500" * (wide - 2) + "\u256e\r\n"]
    out += [f"\u2502 {'>' if n == 0 else ' '} {r}{' ' * (wide - 6 - t)} \u2502\r\n" for n, (r, t) in enumerate(rows)]
    out += ["\u2570" + "\u2500" * (wide - 2) + "\u256f\r\n  ready", f"\x1b[{len(given[-3:]) + 1 + len(rows)};{5 + rows[-1][1]}H"]
    sys.stdout.write("".join(out)); sys.stdout.flush()
draw()
while True:
    select.select([0], [], [])
    if "deaf" in how:
        time.sleep(0.5)
    got = os.read(0, 65536).decode()
    pasted = len(got) > 63 and got.endswith("\r")      # the text and its Enter in one read: a paste
    if got.endswith("\r") and not pasted and "loses" in how and not lost:
        lost = True
    elif got.endswith("\r") and not pasted:
        held += got.rstrip("\r")
        log.write(json.dumps({"submitted": held}) + "\n"); given.append(held); held = ""
    else:
        held += got.replace("\r", " ")
        log.write(json.dumps({"held": held}) + "\n")
    draw()
'''


@pytest.fixture
def pane(tmp_path, monkeypatch):
    """`pane(*how, wide=…)` starts the program; `pane.submitted()` is what it was given, and `pane.held()` what waits."""
    socket, log = f"collab-enter-{tmp_path.name[-8:]}", tmp_path / "log"
    (tmp_path / "prompt.py").write_text(PROMPT)

    def tmux(args, runner=None):
        done = subprocess.run(["tmux", "-L", socket, "-f", "/dev/null", *args], capture_output=True, text=True, timeout=20)
        return done.returncode, (done.stdout + done.stderr).strip()

    def start(*how, wide=100):
        assert tmux(["new-session", "-d", "-s", "a", "-x", str(wide), "-y", "30",
                     f"{sys.executable} {tmp_path / 'prompt.py'} {log} {' '.join(how)}"])[0] == 0
        until = time.monotonic() + 10
        while "ready" not in tmux(["capture-pane", "-p", "-t", "a"])[1] and time.monotonic() < until:
            time.sleep(0.05)

    def rows(kind, seconds):
        until = time.monotonic() + seconds
        while True:
            found = [row[kind] for row in map(json.loads, log.read_text().splitlines()) if kind in row] if log.exists() else []
            if found or time.monotonic() > until:
                return found
            time.sleep(0.05)
    start.submitted = lambda seconds=3: rows("submitted", seconds)
    start.held = lambda seconds=3: rows("held", seconds)[-1:]
    monkeypatch.setattr(wake, "_tmux", tmux)
    yield start
    tmux(["kill-server"])


@needs_tmux
@pytest.mark.parametrize("wide", [160, 41])
@pytest.mark.parametrize("line", [
    WAKE_LINE, "/compact", "ends in a semicolon; as an objective may;", "-l --leading dashes and Enter",
    "é «ü» 日本 \"quoted\" $HOME `x` " + "and long " * 60], ids=["a wake line", "short", "semicolon", "dashes", "long"])
def test_it_is_submitted_and_is_the_line(pane, line, wide):
    pane(wide=wide)
    assert wake.send_keys("a", line)[0] == 0
    assert pane.submitted() == [line]


@needs_tmux
def test_an_agent_that_does_not_read_for_half_a_second_gets_it_too(pane):
    """0.15 s between the line and its Enter was not enough: both were waiting when it read."""
    pane("deaf")
    assert wake.send_keys("a", WAKE_LINE)[0] == 0
    assert pane.submitted() == [WAKE_LINE]


@needs_tmux
def test_a_line_that_is_never_seen_is_not_submitted_and_not_called_delivered(pane, monkeypatch):
    monkeypatch.setattr(wake, "SEEN_WITHIN", 0.5)
    pane("blind")
    code, said = wake.send_keys("a", WAKE_LINE)
    assert code == 1 and "not submitted" in said
    assert pane.held() == [WAKE_LINE] and pane.submitted(0.5) == []


@needs_tmux
def test_the_next_try_gives_a_line_that_waits_its_enter_and_does_not_type_it_twice(pane, monkeypatch):
    pane("deaf")
    monkeypatch.setattr(wake, "SEEN_WITHIN", 0.1)
    assert wake.send_keys("a", WAKE_LINE)[0] == 1
    assert pane.held() == [WAKE_LINE]
    time.sleep(0.3)
    assert wake.send_keys("a", WAKE_LINE)[0] == 0
    assert pane.submitted() == [WAKE_LINE]


@needs_tmux
def test_the_same_line_again_is_seen_by_itself_and_not_by_the_last_ones_trace(pane):
    """A reminder's line is the same each time, and the last one is still on the screen."""
    pane("deaf")
    for _ in range(3):
        assert wake.send_keys("a", WAKE_LINE)[0] == 0
    time.sleep(0.8)
    assert pane.submitted() == [WAKE_LINE] * 3


@needs_tmux
def test_an_agent_that_does_not_show_the_line_as_typed_gets_its_enter_as_it_always_did(pane, monkeypatch):
    """Other agents are typed to than the one this was measured with. Held back for all that do not show the line,
    each wake would have left one more line in the prompt of an agent that was reached before."""
    monkeypatch.setattr(wake, "SEEN_WITHIN", 0.6)
    pane("hides")
    for _ in range(2):
        assert wake.send_keys("a", WAKE_LINE)[0] == 0
        time.sleep(0.3)
    assert pane.submitted() == [WAKE_LINE] * 2


@needs_tmux
def test_an_enter_that_was_lost_is_no_delivery_and_not_sent_again(pane, monkeypatch):
    """A second one could answer what the agent has come to ask since. The next line takes the first with it."""
    monkeypatch.setattr(wake, "GONE_WITHIN", 0.4)
    pane("loses")
    code, said = wake.send_keys("a", WAKE_LINE)
    assert code == 1 and "still in the prompt" in said and pane.submitted(0.5) == []
    another = WAKE_LINE.replace("prompt-7", "prompt-8")
    assert wake.send_keys("a", another)[0] == 0
    assert pane.submitted() == [WAKE_LINE + another]


def _fake(keeps=False, enter=(0, "")):
    pane, calls = DrawnPane(keeps), []

    def tmux(args, runner=None):
        calls.append(args)
        drawn = pane(args)
        return (0, drawn) if drawn is not None else enter if args[-1] == "Enter" else (0, "")
    return tmux, calls


def test_an_enter_that_could_not_be_sent_is_no_delivery(monkeypatch):
    tmux, calls = _fake(enter=(1, "no pane"))
    monkeypatch.setattr(wake, "_tmux", tmux)
    code, said = wake.send_keys("a", "x")
    assert code == 1 and "not submitted" in said and sum(args[0] == "send-keys" for args in calls) == 2


def test_a_line_still_in_the_prompt_after_its_enter_is_no_delivery(monkeypatch):
    monkeypatch.setattr(wake, "GONE_WITHIN", 0.1)
    monkeypatch.setattr(wake, "_tmux", _fake(keeps=True)[0])
    code, said = wake.send_keys("a", WAKE_LINE)
    assert code == 1 and "still in the prompt" in said


def test_nothing_is_typed_into_a_pane_that_cannot_be_seen(monkeypatch):
    calls = []
    monkeypatch.setattr(wake, "_tmux", lambda args, runner=None: calls.append(args) or (1, "no such pane"))
    assert wake.send_keys("a", WAKE_LINE)[0] == wake.NOT_SENT, "a goal is held for good where something may have been typed"
    assert not [args for args in calls if args[0] == "send-keys"]
