"""Esc, pressed in a real terminal, closes the line or the answer that the dashboard has open, as its foot says.

The loop that reads the keys gave a bare Esc to the composer alone, so under `:`, `!` and `?` «Esc cancels» was not true, and
an answer from the record could only be left by quitting. Every test of it called the handler that the key never reached.
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed")
def test_esc_closes_each_line_and_an_answer_and_an_arrow_closes_none(tmp_path):
    """By execution. An arrow begins with the same byte, and is no Esc."""
    script = tmp_path / "world.py"
    script.write_text("from collab import demo\nfrom collab.client import ask_record, tui\nm = demo.model()\n"
                      "m.refresh_side = lambda: None\n"
                      "def ask(tui, text):\n"
                      "    tui.dash.asked = {'question': text, 'head': 'THE ANSWER', 'lines': [], 'notes': []}\n"
                      "    return ''\n"
                      "ask_record.ask = ask\n"
                      "tui.run(m.profile, view='dashboard', model=m)\n")
    name = f"collab-esc-{os.getpid()}-{time.monotonic_ns() % 100000}"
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

    def by_hand(*keys):
        """A tenth of a second after the last: a key sent as soon as the screen had shown the one before came within 20 ms of
        it, and two so close are a line that something typed in, not a person's (`answering.APART_S`)."""
        time.sleep(.1)
        call("send-keys", *keys)
    try:
        call("new-session", "-d", "-x", "120", "-y", "40", shlex.join([sys.executable, str(script)]))
        see("NEEDS YOU")
        for key, opened in ((":", ":▏"), ("?", "no model · Esc cancels"), ("!", "feedback on seq")):
            by_hand("-l", key)
            see(opened)
            by_hand("Up")
            time.sleep(.3)
            see(opened)
            by_hand("Escape")
            see(opened, there=False)
        for letter in "?why":
            by_hand("-l", letter)
        see("?why▏")
        by_hand("Enter")
        see("THE ANSWER")
        by_hand("Escape")
        see("THE ANSWER", there=False)
        see("TEAM")
    finally:
        subprocess.run(["tmux", "-L", name, "kill-server"], env=env, capture_output=True, timeout=10)
