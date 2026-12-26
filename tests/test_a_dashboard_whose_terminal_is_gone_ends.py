"""A dashboard whose terminal has gone closes itself, by its own closing part; one that somebody could still use, or only look at, never does.

Resting (test_a_dashboard_without_keys_costs_no_core) ends the cost and leaves a process that nobody can reach, for good. So it ends, but
ONLY ON THREE WITNESSES: its input was a terminal, the system says that it is none now, and a read of it gives the end. Early answers alone
prove nothing. Measured (2026-12-25): each ended within 0.1 s and with less than 0.1 s of a processor, one with a panel script in the middle of its run too."""
from __future__ import annotations

import errno
import os
import pty
import time

import pytest

from test_a_dashboard_without_keys_costs_no_core import (DASHBOARD, DEMO, DEMO_BOTH, SETTINGS, SHELL, child_of, own, own_and_deaf, pytestmark,
                                                         screen, spent, stat, until)

__all__ = ["pytestmark", "screen"]

#: As a person types them. The plain viewer, which is what both fall back to, only leaves a mark here.
MARKED = ("import os, sys\nimport collab.cli as cli\nfrom collab.client import watch\n"
          "watch.watch = lambda *a, **k: open('plain', 'w').close() or 0\n")
WATCH = MARKED + "sys.exit(cli.main(['watch', '--session', 's_test']))\n"
BARE = (MARKED + "from collab.config import SessionProfile\nfrom collab.launch_cli import open_dashboard\n"
        "cli.cmd_watch = watch.watch\nsys.exit(open_dashboard(SessionProfile.load('s_test')))\n")


def _ends(one, seconds: float) -> tuple[int, float, float]:
    """(its exit, after how long, all the processor time it had used)."""
    began = time.monotonic()
    while time.monotonic() - began < seconds:
        pid, status, used = os.wait4(one.pid, os.WNOHANG)
        if pid:
            one.proc.returncode = os.waitstatus_to_exitcode(status)
            return one.proc.returncode, time.monotonic() - began, used.ru_utime + used.ru_stime
        time.sleep(0.02)
    raise AssertionError(f"still there after {seconds} s")


@pytest.mark.parametrize("before", [None, own_and_deaf], ids=["not-its-controlling-terminal", "hangup-ignored"])
@pytest.mark.parametrize("code", [DASHBOARD, SETTINGS, DEMO, DEMO_BOTH], ids=["dashboard", "settings", "demo", "demo-both"])
def test_it_ends_with_its_terminal(screen, code, before):
    one = screen(code, before)
    one.up()
    used = spent(one.pid)
    assert not one.seen_file.exists()
    one.hang_up()
    exit_, after, all_of_it = _ends(one, 5)
    print(f"\nended with {exit_} after {after:.2f} s, {all_of_it - used:.2f} s of a processor")
    assert exit_ == 1 and all_of_it - used < 0.6
    if code == DASHBOARD:
        assert one.seen_file.exists(), "its closing part did not run: what was seen is not marked"


@pytest.mark.parametrize("code", [BARE, WATCH], ids=["collab", "collab-watch"])
def test_no_plain_viewer_is_opened_on_a_terminal_that_has_gone(screen, code, tmp_path):
    """The screen library raises as it leaves such a terminal, and both commands took that for «this terminal cannot draw»."""
    one = screen(code, own_and_deaf)
    one.up()
    one.hang_up()
    assert _ends(one, 5)[0] == 1
    assert not (tmp_path / "plain").exists()


def test_a_setting_that_was_saved_is_still_told_to_the_session(screen, tmp_path):
    """And one that cannot be told, or a word that cannot be printed, does not keep the next from it."""
    one = screen("""import sys
from collab.client import settings_tui as s
class Changed(s.SettingsEditor):
    def __init__(self):
        super().__init__()
        self.changed |= {"color", "display_name", "a_first"}
s.SettingsEditor = Changed
def tell(name):
    print("telling", name, flush=True)
    if name == "a_first":
        raise OSError("no hub")
    open("told", "a").write(name + "\\n")
sys.exit(s.run(on_change=tell))
""", own_and_deaf)
    one.up()
    one.hang_up()
    assert _ends(one, 5)[0] == 1
    assert (tmp_path / "told").read_text().split() == ["color", "display_name"]


def test_a_panel_script_that_runs_ends_with_the_screen(screen, tmp_path):
    """The closing part, with something to close: a script of one's own in the middle of its run."""
    import json
    (tmp_path / "panels").mkdir(mode=0o700)
    tmp_path.chmod(0o700)
    script = tmp_path / "panels" / "slow.py"
    script.write_text(f"import os, time\nopen({str(tmp_path / 'runs')!r}, 'w').write(str(os.getpid()))\ntime.sleep(4)\n")
    script.chmod(0o700)
    (tmp_path / "config.json").write_text(json.dumps({"dashboard_layout": {"default": {"split": "rows", "sizes": [50, 50], "children": [
        {"panel": "team"}, {"panel": "my:slow"}]}, "hidden": ["scene", "timeline", "goal"],
        "pinned": ["needs_you"]}}))
    one = screen(DASHBOARD, own_and_deaf)
    assert until(lambda: (tmp_path / "runs").exists() and (tmp_path / "runs").read_text(), 20), one.drawn[-400:]
    pid = int((tmp_path / "runs").read_text())
    assert stat(pid)[0] not in "ZX"
    one.hang_up()
    exit_, after, _ = _ends(one, 5)
    print(f"\nended with {exit_} after {after:.2f} s, a script in its hands")
    assert exit_ == 1 and until(lambda: stat(pid)[0] in "ZX", 2)


def test_a_terminal_that_lives_is_not_gone_though_every_read_of_it_fails(screen):
    """In the background a read gives the very error that a terminal which has gone gives. The other witness keeps it."""
    one = screen(DASHBOARD, own, through=SHELL)
    one.up()
    one.pid = child_of(one.proc.pid)
    one.type(b"for the shell\n")
    time.sleep(5)
    assert stat(one.pid)[0] not in "ZX" and one.proc.poll() is None


# --- the witnesses, one by one --------------------------------------------------------------------

@pytest.fixture
def ask(monkeypatch):
    """What the wait says of an input after twelve early answers: `was` and `is_` are what the system calls it, before and since."""
    from collab.client import tui
    back = []
    monkeypatch.setattr(tui.curses, "ungetch", back.append)

    def asked(fd: int, was: bool, is_: bool, read=None) -> bool:
        with monkeypatch.context() as m:
            m.setattr(tui.os, "isatty", lambda _: was)
            keys = tui.KeyWait(0.05, fd)
            m.setattr(tui.os, "isatty", lambda _: is_)
            if read is not None:
                m.setattr(tui.os, "read", read)
            for _ in range(12):
                keys.ask()
                if keys.none_came():
                    return True
        return False
    asked.back = back
    return asked


def test_no_two_witnesses_are_enough(ask):
    reading, writing = os.pipe()
    os.close(writing)
    ours, theirs = pty.openpty()
    try:
        assert ask(reading, True, False)                    # all three
        assert not ask(reading, False, False)               # it never was a terminal: only looked at
        assert not ask(reading, True, True)                 # it is one still
        os.write(ours, b"a line\n")
        assert not ask(theirs, True, False)                 # «no terminal», wrongly said: a letter comes, and is put back
        assert ask.back and bytes(ask.back) == b"a line\n"[:len(ask.back)]
    finally:
        for fd in (reading, ours, theirs):
            os.close(fd)


@pytest.mark.parametrize("fault", [errno.EINTR, errno.EAGAIN, errno.ENOMEM, errno.EPERM])
def test_a_read_that_fails_for_another_reason_proves_nothing(ask, fault):
    def fails(fd, n):
        raise OSError(fault, os.strerror(fault))
    reading, writing = os.pipe()
    os.close(writing)
    try:
        assert not ask(reading, True, False, fails)
    finally:
        os.close(reading)
