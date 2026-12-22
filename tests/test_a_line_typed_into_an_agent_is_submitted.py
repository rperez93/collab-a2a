"""Collab's wake line was typed into Claude Code, left in its prompt, and recorded as delivered.

The text and its Enter went in one `send-keys`, so the program read both at once and took them for a paste. Every
test there was checked the arguments tmux was given, which were as intended. HERE A PROGRAM READS THEM in a real
tmux, by the rule the real CLI showed (2.1.355, 2026-12-22): an Enter that arrives together with a long text is text.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time

import pytest

from collab import wake

pytestmark = pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")

PROMPT = r'''
import json, os, sys, termios, tty
tty.setraw(0)
print("ready", flush=True)
held, out = "", open(sys.argv[1], "w", buffering=1)
while True:
    got = os.read(0, 65536).decode()
    pasted = len(got) > 80 and got.endswith("\r")      # the text and its Enter in one read: a paste
    if got.endswith("\r") and not pasted:
        out.write(json.dumps({"submitted": held + got[:-1]}) + "\n"); held = ""
    else:
        held += got
        out.write(json.dumps({"held": held}) + "\n")
'''


@pytest.fixture
def pane(tmp_path, monkeypatch):
    socket, log = f"collab-enter-{tmp_path.name[-8:]}", tmp_path / "log"
    (tmp_path / "prompt.py").write_text(PROMPT)

    def tmux(args, runner=None):
        done = subprocess.run(["tmux", "-L", socket, "-f", "/dev/null", *args], capture_output=True, text=True, timeout=20)
        return done.returncode, (done.stdout + done.stderr).strip()
    assert tmux(["new-session", "-d", "-s", "a", "-x", "200", "-y", "20",
                 f"{sys.executable} {tmp_path / 'prompt.py'} {log}"])[0] == 0
    until = time.monotonic() + 10
    while "ready" not in tmux(["capture-pane", "-p", "-t", "a"])[1] and time.monotonic() < until:
        time.sleep(0.05)
    monkeypatch.setattr(wake, "_tmux", tmux)

    def got(seconds=3):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            rows = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
            if any("submitted" in row for row in rows):
                break
            time.sleep(0.05)
        return rows
    yield got
    tmux(["kill-server"])


@pytest.mark.parametrize("line", [
    "collab: messages arrived — read /home/user/.local/state/collab/repositories/a1b2c3d4e5f6/agents/a/prompt-7.txt at the"
    " next safe task boundary", "/compact", "ends in a semicolon; as an objective may;", "-l --leading dashes and Enter",
    "é «ü» 日本 \"quoted\" $HOME `x` " + "and long " * 60], ids=["a wake line", "short", "semicolon", "dashes", "long"])
def test_it_is_submitted_and_is_the_line(pane, line):
    assert wake.send_keys("a", line)[0] == 0
    assert [row["submitted"] for row in pane() if "submitted" in row] == [line]


def test_an_enter_that_could_not_be_sent_is_no_delivery(monkeypatch):
    calls = []
    monkeypatch.setattr(wake, "_tmux", lambda args, runner=None: calls.append(args) or ((1, "no pane") if args[-1] == "Enter" else (0, "")))
    code, said = wake.send_keys("a", "x")
    assert code == 1 and "not submitted" in said and len(calls) == 2
