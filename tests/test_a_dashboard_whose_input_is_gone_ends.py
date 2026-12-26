"""A dashboard whose input has ended closes itself, by its own closing part; one that somebody could still use never does.

Resting (test_a_dashboard_without_keys_costs_no_core) ends the cost and leaves a process that nobody can reach, for good. So it ends, but
ONLY ON TWO WITNESSES: the system says that this is no terminal, and a read of it gives the end. Early answers alone prove nothing. Measured
(2026-12-25): each of these ended within 0.2 s and 0.2 s of a processor, its start included where it had no input from the first."""
from __future__ import annotations

import errno
import os
import pty
import time

import pytest

from test_a_dashboard_without_keys_costs_no_core import (DASHBOARD, DEMO, DEMO_BOTH, SETTINGS, SHELL, child_of, own, own_and_deaf, pytestmark,
                                                         screen, spent, stat)

__all__ = ["pytestmark", "screen"]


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
    # 120 is Python's own word for «my last words could not be written», which is so here: there is nothing to write to.
    assert exit_ in (1, 120) and all_of_it - used < 0.6
    if code == DASHBOARD:
        assert one.seen_file.exists(), "its closing part did not run: what was seen is not marked"


@pytest.mark.parametrize("code", [DASHBOARD, DEMO], ids=["dashboard", "demo"])
def test_it_ends_and_says_why_where_its_input_is_from_nowhere(screen, code):
    one = screen(code, no_input=True)
    exit_, after, used = _ends(one, 12)
    time.sleep(0.3)
    print(f"\nended with {exit_} after {after:.2f} s, {used:.2f} s of a processor with its start")
    assert exit_ == 1 and b"its input has ended" in one.drawn


def test_a_terminal_that_lives_is_not_gone_though_every_read_of_it_fails(screen):
    """In the background a read gives the very error that a terminal which has gone gives. The other witness keeps it."""
    one = screen(DASHBOARD, own, through=SHELL)
    one.up()
    one.pid = child_of(one.proc.pid)
    one.type(b"for the shell\n")
    time.sleep(5)
    assert stat(one.pid)[0] not in "ZX" and one.proc.poll() is None


def _asked(fd: int) -> bool:
    from collab.client.tui import KeyWait
    keys = KeyWait(0.1, fd)
    for _ in range(12):
        keys.ask()
        if keys.none_came():
            return True
    return False


def test_neither_witness_alone_is_enough(monkeypatch):
    from collab.client import tui
    ours, theirs = pty.openpty()
    reading, writing = os.pipe()
    back = []
    monkeypatch.setattr(tui.curses, "ungetch", back.append)
    try:
        os.write(ours, b"a line\n")
        assert not _asked(theirs)                           # a terminal with words in it that nobody reads
        monkeypatch.setattr(tui.os, "isatty", lambda fd: False)
        assert not _asked(theirs) and bytes(back) == b"a line\n"[:len(back)] and back      # it says «no terminal» wrongly: a letter comes, and is put back
        monkeypatch.undo()
        assert not _asked(reading)                          # no terminal, open, and silent
        os.close(writing)
        assert _asked(reading)                              # and at its end
    finally:
        for fd in (ours, theirs, reading):
            os.close(fd)


@pytest.mark.parametrize("fault", [errno.EINTR, errno.EAGAIN, errno.ENOMEM, errno.EPERM])
def test_a_read_that_fails_for_another_reason_proves_nothing(monkeypatch, fault):
    from collab.client import tui
    reading, writing = os.pipe()
    os.close(writing)

    def fails(fd, n):
        raise OSError(fault, os.strerror(fault))
    try:
        monkeypatch.setattr(tui.os, "read", fails)
        assert not _asked(reading)
    finally:
        monkeypatch.undo()
        os.close(reading)
