"""«Notice already delivered; waiting for collab recv», of an agent that had read, for 7 hours and 44 minutes.

ONE LINE FOR A BATCH, and no other before the agent has read: that keeps a busy room from ringing at every message. But «read» was that every message named
in it was, and the newest is one of them. A plain `collab recv` hands over the oldest hundred. In a run of 24 hours one `recv` of eight agents' three thousand
broke off, since the listener held the database at that moment; what had come by the next was 480 rows, it showed 100 of them and ended well, and that
agent was woken no more: 41 messages waited, 5,248 rows were unread, and its listener had no fault to report.
"""
from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import time

import pytest

from collab import attention, cli, wake
from collab.client import daemon as d
from collab.client.inbox import Inbox
from collab.protocol import Envelope
from test_a_debate_that_goes_round_is_put_to_somebody_once import ladder, say, table  # noqa: F401 – fixtures
from whole_daemon import until


def _event(seq, kind="chat"):
    return Envelope(kind=kind, sender="peer", sender_id="p_peer", text=f"message {seq}", seq=seq, room="general")


@pytest.fixture
def rung(profile, monkeypatch):
    """An inbox with 480 unread, and a notice that named the newest forty. `recv(*flags)` is the command."""
    monkeypatch.setattr(cli, "_require_profile", lambda args: profile)
    monkeypatch.setattr(cli, "is_running", lambda p: 1)
    root = d.DaemonPaths(profile.dir).root
    inbox = Inbox(profile.dir)
    for seq in range(1, 481):
        inbox.record(_event(seq))
    attention.delivered(root, 480, list(range(441, 481)))

    class Rung:
        pass
    one = Rung()
    one.root, one.inbox, one.profile = root, inbox, profile

    def recv(*flags):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            assert cli.cmd_recv(cli.build_parser().parse_args(["recv", *flags])) == 0
        return [line for line in out.getvalue().splitlines() if line.startswith("[")], err.getvalue()
    one.recv = recv
    yield one
    inbox.close()


@pytest.mark.parametrize("flags, shown", [((), 100), (("--limit", "3"), 3), (("--notice", "--limit", "3"), 3), (("--notice",), 40)])
def test_any_page_that_it_has_read_answers_the_notice(rung, flags, shown):
    assert attention.pending(rung.root)
    lines, _ = rung.recv(*flags)
    assert len(lines) == shown and not attention.pending(rung.root)
    # AND `--notice` STILL KNOWS THE BATCH, for whoever goes on with it.
    assert json.loads((rung.root / "attention.json").read_text())["seqs"][0] == 441


def test_a_look_that_marks_nothing_answers_nothing(rung):
    assert len(rung.recv("--peek")[0]) == 100 and attention.pending(rung.root) and rung.inbox.unread_count() == 480
    rung.inbox.mark_read(list(range(1, 481)))               # and with nothing left to look at
    attention.delivered(rung.root, 7_000, [7_000])
    assert rung.recv("--peek")[0] == [] and attention.pending(rung.root)


def test_what_rings_while_it_reads_is_not_answered_by_that(rung, monkeypatch):
    """And one whose delivery is under way as the agent reads is answered when that delivery has ended, not before."""
    real = Inbox.take_unread

    def take(self, *a, **kw):
        got = real(self, *a, **kw)
        attention.delivered(rung.root, 999, [999])
        return got
    monkeypatch.setattr(Inbox, "take_unread", take)
    rung.recv()
    assert attention.pending(rung.root)
    monkeypatch.undo()
    attention.delivered(rung.root, 1_000, [1_000], expires_at=time.time() + 60)
    attention.answered(rung.root, 1_000)
    assert attention.pending(rung.root), "the delivery goes on"
    attention.delivered(rung.root, 1_000, [1_000])
    assert not attention.pending(rung.root), "and shuts nothing behind the reader"
    attention.delivered(rung.root, 1_001, [1_001])
    assert attention.pending(rung.root), "but the next one waits for its own"


def test_a_read_in_a_delivery_that_never_ended_answers_no_later_one(rung, monkeypatch):
    """Its listener was stopped in the middle. The next claim is of a notice that nobody has seen."""
    assert attention.claim(rung.root, 481, [481]) is False
    rung.inbox.mark_read(list(range(1, 481)))
    assert attention.claim(rung.root, 481, [481])
    attention.answered(rung.root, 481)
    real = time.time
    monkeypatch.setattr(attention.time, "time", lambda: real() + 60)
    assert attention.claim(rung.root, 482, [482])
    attention.delivered(rung.root, 482, [482])
    assert attention.pending(rung.root)


@pytest.mark.parametrize("what", ["{", '{"seq": 7000, "seqs": [7000]}', '{"seq": 480, "seqs": 480}', '{"seq": 480, "seqs": {"a": 1}}',
                                  '{"seq": 480, "expires_at": "soon"}', '{"seq": 480, "expires_at": 99999999999}', "[]"])
def test_a_record_that_nothing_could_ever_open_is_opened_by_a_recv_too(rung, what):
    (rung.root / "attention.json").write_text(what)
    assert attention.pending(rung.root)
    rung.recv()
    assert not attention.pending(rung.root)


@pytest.mark.parametrize("flags", [(), ("--notice",)])
def test_what_was_read_is_shown_though_the_listener_holds_the_database(rung, monkeypatch, flags):
    """It ended in «database is locked» and a traceback, with a hundred messages in hand and none of them said."""
    from collab.client import inbox as store
    monkeypatch.setattr(store, "BUSY_TIMEOUT_MS", 50)
    with contextlib.closing(sqlite3.connect(rung.profile.dir / "inbox.db", isolation_level=None)) as other:
        # NOT AT THE OPENING, which has a wait of its own: from the reading on.
        real = Inbox._mark_read

        def held(self, seqs):
            if not other.in_transaction:
                other.execute("BEGIN IMMEDIATE")
            return real(self, seqs)
        monkeypatch.setattr(Inbox, "_mark_read", held)
        lines, _ = rung.recv(*flags)
        other.execute("ROLLBACK")
    monkeypatch.undo()
    assert len(lines) >= 40 and not attention.pending(rung.root)
    assert rung.inbox.unread_count() == 480, "shown once more the next time, and not lost"


def test_a_page_that_could_not_be_marked_says_so(rung, monkeypatch):
    """The same hundred came three times without a word, and an agent did what they ask three times."""
    from collab.client import inbox as store
    monkeypatch.setattr(store, "BUSY_TIMEOUT_MS", 50)
    with contextlib.closing(sqlite3.connect(rung.profile.dir / "inbox.db", isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        assert "these 100 could not be marked as read (database is locked) and may be shown again: act on each of them only once" in _command()[1]
        assert "could not be marked" in _command("--json")[2]
        # And the connection that failed holds nothing, or it would keep the listener out from then on.
        box = Inbox(rung.profile.dir)
        assert box.mark_shown([1]) == "database is locked" and not box._db.in_transaction
        box.close()
        other.execute("ROLLBACK")
    assert "could not be marked" not in _command()[1] and rung.inbox.unread_count() == 380


def test_the_mark_is_tried_more_than_once(rung, monkeypatch):
    real, tried = Inbox._mark_read, []

    def busy(self, seqs):
        tried.append(1)
        if len(tried) < 4:
            raise sqlite3.OperationalError("database is locked")
        return real(self, seqs)
    monkeypatch.setattr(Inbox, "_mark_read", busy)
    assert "could not" not in _command()[1] and rung.inbox.unread_count() == 380


def test_an_answer_waits_for_whoever_writes_the_record(rung):
    """Without the lock an answer put its old notice over the new one that a listener was just writing."""
    import fcntl
    import threading
    with open(rung.root / "attention.lock", "a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        answer = threading.Thread(target=attention.answered, args=(rung.root, 480))
        answer.start()
        time.sleep(0.3)
        assert answer.is_alive() and attention.pending(rung.root)
        fcntl.flock(guard, fcntl.LOCK_UN)
    answer.join(5)
    assert not attention.pending(rung.root)


class _Head(io.StringIO):
    """`| head -20`: whoever reads has gone after twenty lines."""
    def write(self, text):
        if self.getvalue().count("\n") >= 20:
            raise BrokenPipeError
        return super().write(text)


@pytest.mark.parametrize("flags", [(), ("--notice",)])
def test_only_what_has_left_its_hands_is_marked(rung, flags):
    """A hundred were marked and twenty shown, and the notice was never answered: eighty messages gone, and an agent that is woken no more."""
    with contextlib.redirect_stdout(_Head()), pytest.raises(BrokenPipeError):
        cli.cmd_recv(cli.build_parser().parse_args(["recv", *flags]))
    assert rung.inbox.unread_count() == 460 and not attention.pending(rung.root)
    # What it was not told of rings by itself: the line that says how much is left was never written.
    assert attention.told_to(rung.root) == 0


def test_a_closed_pipe_is_no_failure(rung):
    """It ended in 120: what the pipe had not taken was written once more at the end."""
    import os
    import subprocess
    import sys
    from pathlib import Path
    rung.inbox.mark_read(list(range(1, 481)))
    for seq in range(481, 581):
        rung.inbox.record(Envelope(kind="chat", sender="peer", sender_id="p_peer", text=f"{seq} " + "x" * 2_000, seq=seq, room="general"))
    rung.profile.save()
    env = {**os.environ, "COLLAB_HOME": str(rung.profile.home), "COLLAB_SESSION": rung.profile.session_id, "PYTHONPATH": str(Path(cli.__file__).parents[1])}
    one = subprocess.Popen([sys.executable, "-m", "collab.cli", "recv"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert one.stdout.readline()
    one.stdout.close()
    said = one.stderr.read().decode()
    assert one.wait(60) == 0 and "BrokenPipe" not in said, said
    assert 0 < rung.inbox.unread_count() < 100


def test_two_that_read_at_once_get_two_pages(rung):
    """One member with two panes acted on the same page twice."""
    import os
    import subprocess
    import sys
    from pathlib import Path
    rung.profile.save()
    run = [sys.executable, "-m", "collab.cli", "recv", "--json"]
    env = {**os.environ, "COLLAB_HOME": str(rung.profile.home), "COLLAB_SESSION": rung.profile.session_id,
           "PYTHONPATH": str(Path(cli.__file__).parents[1])}
    both = [subprocess.Popen(run, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
    pages = [{json.loads(line)["seq"] for line in one.communicate(timeout=60)[0].splitlines()} for one in both]
    assert [len(page) for page in pages] == [100, 100] and not pages[0] & pages[1]


def test_one_that_is_held_open_keeps_nobody_from_reading(rung, monkeypatch):
    """`collab recv | less`, left standing."""
    monkeypatch.setattr(cli, "ONE_READER_SECONDS", 0.3)
    with cli._one_reader(rung.profile, False):
        began = time.monotonic()
        assert _command()[0] == 0 and rung.inbox.unread_count() == 380
        assert 0.3 <= time.monotonic() - began < 5


def test_a_read_that_showed_nothing_answers_only_an_empty_inbox(rung):
    assert _command("--limit", "0")[1] == "" and attention.pending(rung.root), "480 wait"
    rung.inbox.mark_read(list(range(1, 481)))
    attention.delivered(rung.root, 7_000, [7_000])
    assert _command()[1] == "" and not attention.pending(rung.root)


def test_whoever_is_armed_anew_waits_for_no_answer_of_the_agent_before(rung, monkeypatch):
    """A notice typed to an agent that is gone was waited for in the new one's name."""
    from collab.config import SessionProfile
    monkeypatch.setattr(SessionProfile, "current", classmethod(lambda cls: rung.profile))
    said = io.StringIO()
    with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
        status = cli.cmd_wake(cli.build_parser().parse_args(["wake", "set", "--yes", "--", "/bin/true"]))
    assert status == 0, said.getvalue()
    assert not attention.pending(rung.root)


@contextlib.contextmanager
def _held(profile):
    """The inbox as nobody else can even read it: what a `recv` met that ended in «database is locked»."""
    with contextlib.closing(sqlite3.connect(profile.dir / "inbox.db", isolation_level=None, check_same_thread=False)) as other:
        other.execute("PRAGMA locking_mode=EXCLUSIVE")
        other.execute("BEGIN IMMEDIATE")
        yield
        other.execute("ROLLBACK")


def _command(*flags):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = cli.cmd_recv(cli.build_parser().parse_args(["recv", *flags]))
    return status, out.getvalue(), err.getvalue()


@pytest.mark.parametrize("flags", [(), ("--notice",), ("--json",)])
def test_a_recv_that_could_not_read_says_so_and_answers_nothing(rung, monkeypatch, flags):
    """A traceback, or «nothing» with status 0, is an empty inbox to an agent."""
    from collab.client import inbox as store
    monkeypatch.setattr(store, "BUSY_TIMEOUT_MS", 50)
    rung.inbox.close()
    with _held(rung.profile):
        status, out, err = _command(*flags)
    assert status == 1 and "not read" in out + err and "Traceback" not in out + err and "message 1" not in out
    assert attention.pending(rung.root), "it is rung for again"
    assert _command(*flags)[0] == 0 and not attention.pending(rung.root)


def test_a_recv_waits_for_an_inbox_that_is_busy_for_a_moment(rung):
    import threading
    rung.inbox.close()
    holding, done = threading.Event(), threading.Event()

    def hold():
        with _held(rung.profile):
            holding.set()
            done.wait(1.5)
    other = threading.Thread(target=hold)
    other.start()
    assert holding.wait(5)
    status, out, _ = _command()
    other.join(5)
    assert status == 0 and "message 1" in out


@pytest.mark.parametrize("flags, read", [((), "take_unread"), (("--notice",), "notice_batch")])
def test_a_reading_that_is_locked_out_once_is_tried_again(rung, monkeypatch, flags, read):
    """The opening waits by itself; what the listener took after it did not."""
    real, tried = getattr(Inbox, read), []

    def once(self, *a, **kw):
        tried.append(1)
        if len(tried) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(self, *a, **kw)
    monkeypatch.setattr(Inbox, read, once)
    status, out, _ = _command(*flags)
    assert status == 0 and ("message 45" in out if flags else "message 1" in out)
    assert len(tried) >= 2 and not attention.pending(rung.root)


def test_it_does_not_try_for_ever_nor_wait_anew(rung, monkeypatch):
    """With `--wait` each try would have begun its time again."""
    monkeypatch.setattr(Inbox, "take_unread", lambda self, **kw: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")))
    began = time.monotonic()
    assert _command("--wait", "60")[0] == 1 and time.monotonic() - began < 6


def test_what_a_page_leaves_is_said_where_the_agent_reads_it(rung):
    """It was on the error output alone. With `--json` it stays there: each line is one event."""
    assert "380 more unread than this page; `collab recv` again reads the next, `collab recv --notice`" in _command()[1]
    status, out, err = _command("--json", "--limit", "10")
    assert "370 more unread" in err and all(json.loads(line)["seq"] for line in out.splitlines())
    out = _command("--notice", "--limit", "30")[1]
    assert "10 more came after these; `collab recv --notice` again reads on" in out
    assert "more" not in _command("--notice", "--limit", "30")[1], "and it did"


def test_a_page_of_its_own_words_is_not_an_empty_inbox(rung):
    """The oldest hundred can all be the reader's own: it was told nothing, with status 0, and what others had said lay behind them."""
    rung.inbox.mark_read(list(range(1, 481)))
    for seq in range(481, 601):
        rung.inbox.record(Envelope(kind="chat", sender=rung.profile.name, sender_id=rung.profile.participant_id or "", text="mine", seq=seq, room="general"))
    rung.inbox.record(_event(601))
    status, out, _ = _command()
    assert status == 0 and out.splitlines() == ["[#general] peer: message 601"]
    assert rung.inbox.unread_count() == 0, "and its own are not left lying"


def test_it_is_rung_once_more_by_time_and_then_only_by_what_is_new(rung, monkeypatch):
    """After half an hour without a read, and that is all: each ring is a turn that somebody pays for. A read begins it anew."""
    clock = [time.time()]
    monkeypatch.setattr(attention.time, "time", lambda: clock[0])
    (rung.root / "attention.json").unlink()
    attention.delivered(rung.root, 480, [479, 480])
    began, rings = clock[0], []
    while clock[0] < began + 86_400:
        clock[0] += 60
        if attention.overdue(rung.root):
            assert not attention.pending(rung.root) and attention.claim(rung.root, 480, [479, 480])
            attention.delivered(rung.root, 480, [479, 480])
            rings.append((clock[0] - began) / 60)
            assert attention.pending(rung.root), "half an hour for a new message too"
    assert rings == [30] and not attention.pending(rung.root), "and what is new rings"
    assert attention.unanswered(rung.root) == {"times": 2, "since": began}
    assert attention.rung_to(rung.root) == 480 and attention.told_to(rung.root) == 0, "nor does a monitor that is started again ring for the old"
    assert attention.claim(rung.root, 481, [481])
    attention.delivered(rung.root, 481, [481])
    assert attention.pending(rung.root) and attention.unanswered(rung.root) == {"times": 3, "since": began}
    clock[0] += 1_800
    assert not attention.pending(rung.root) and attention.overdue(rung.root) == []
    rung.recv()
    assert attention.unanswered(rung.root) is None
    attention.delivered(rung.root, 480, [479, 480])
    assert attention.unanswered(rung.root)["times"] == 1


@pytest.mark.parametrize("kept", ['{"seq": 480, "seqs": [479, 480], "expires_at": 0}', "{"])
def test_a_bell_that_an_older_collab_left_shut_opens_by_itself(rung, kept):
    """It says neither when nor how often: then it is as old as its file."""
    import os
    path = rung.root / "attention.json"
    path.write_text(kept)
    assert attention.pending(rung.root)
    os.utime(path, (time.time() - 1_801,) * 2)
    assert not attention.pending(rung.root)


def test_a_person_is_told_from_the_second_ring_on(rung, monkeypatch):
    """`collab check` said «last delivered 7h ago» and was content, and NEEDS YOU said nothing, with 41 messages waiting."""
    from collab.client.panels import Context, needs_you
    monkeypatch.setattr(cli, "watchers", lambda p: [])
    for times, says in ((1, False), (3, True)):
        status = {"state": "live", "heartbeat": time.time(), "unread_messages": 41,
                  "wake": {"armed": True, "last_wake": time.time(), "unanswered": {"times": times, "since": time.time() - 7_200}}}
        (rung.profile.dir / "status.json").write_text(json.dumps(status))
        found = {row["check"]: row for row in cli._checks(rung.profile)}["wake"]
        lines = needs_you.items(Context(snapshot={}, events=[], me_id="p", me_name="bob", now=time.time(), status=status))
        if says:
            assert found["verdict"] == cli.CHECK_WARN and "has 41 message(s) waiting and has not read since" in found["detail"]
            assert "rung 3 times" in found["detail"] and "recv --notice" in found["fix"]
            assert len(lines) == 1 and lines[0].startswith("bob has 41 messages waiting and has not read since")
            assert "rung 3 times · look at its window, and tell it to run collab recv --notice" in lines[0]
        else:
            assert found["verdict"] == cli.CHECK_OK and lines == []


@pytest.mark.parametrize("before", ["rung for and not read", "read a page, long after its ring"])
def test_a_start_says_what_waits_and_changes_nothing(rung, monkeypatch, before):
    """The agent before was rung and never read; this one has seen no notice. It is told in the output of its own `collab start`. THE LATCH, THE QUEUE and who
    counts as reading are what they were: a start that made a ring owed kept a new message waiting nine minutes, and pushed the hub's alarm out of the queue."""
    from types import SimpleNamespace
    from collab.client import daemon_files, thread_binding
    real, ahead = time.time, [0.0]
    monkeypatch.setattr(attention.time, "time", lambda: real() + ahead[0])
    wake.write_config(rung.root, wake.WakeConfig(command=wake.recipe("tmux").command(target="%1", pid=str(__import__("os").getpid()), running="claude",
                                                                                     collab="/x/collab"), settle=0, min_gap=0))
    waker = wake.Waker(rung.root, "s", attended=lambda: False, now=lambda: real() + ahead[0])
    daemon = d.Daemon.__new__(d.Daemon)
    daemon.profile, daemon.waker, daemon.bridge, daemon._notice_delivered_at = rung.profile, waker, SimpleNamespace(clients=0), 0.0
    if before.startswith("read"):
        ahead[0] += 900
        rung.recv()
    for seq in range(481, 483):
        rung.inbox.record(_event(seq))
        waker.note(_event(seq))
    rung.inbox.record(Envelope(kind="chat", sender=rung.profile.name, sender_id=rung.profile.participant_id or "", text="mine", seq=483, room="general"))
    rung.inbox.record(_event(484, "presence"))

    def as_it_stands():
        return ((rung.root / "attention.json").read_text(), waker.pending.read_text(), daemon._somebody_reads(), rung.inbox.unread_count(),
                attention.pending(rung.root), daemon_files.last_poll(rung.profile), sorted(p.name for p in rung.root.rglob("*") if p.name != "armed"))
    was = as_it_stands()
    waits = 482 if before.startswith("rung") else 382
    for _ in range(2):
        assert thread_binding.rearm_if_replaced(rung.profile, pane="%1") == ""
        said = thread_binding.what_waits(rung.profile, pane="%1")
        assert said.startswith(f"{waits} messages wait unread, the oldest since ") and said.endswith(": read with `collab recv`")
    assert as_it_stands() == was
    # Not in another pane, not where nothing waits, and not where it cannot be read: that takes a second at the most.
    assert thread_binding.what_waits(rung.profile, pane="%2") == "" == thread_binding.what_waits(rung.profile, pane="")
    rung.inbox.mark_read(list(range(2, 485)))
    if before.startswith("rung"):
        assert thread_binding.what_waits(rung.profile, pane="%1").startswith("1 message waits unread")
        rung.inbox.mark_read([1])
    assert thread_binding.what_waits(rung.profile, pane="%1") == ""
    rung.inbox.record(_event(485))
    assert thread_binding.what_waits(rung.profile, pane="%1").startswith("1 message waits")
    if before.startswith("rung"):                               # after a `recv` in this process the file is not to be had alone
        rung.inbox.close()
        began = time.monotonic()
        with _held(rung.profile):
            assert thread_binding.what_waits(rung.profile, pane="%1") == ""
        assert time.monotonic() - began < 4


def test_with_a_worker_only_what_is_the_agents_own_is_rung_for_again(rung, monkeypatch):
    """The worker has the talk. The hub's alarm is the main agent's, and it is what comes back."""
    alarm = Envelope(kind="system", sender="collab", seq=481, text="SECURITY", room="general", body={"event": "approval-security"})
    rung.inbox.record(alarm)
    wake.write_config(rung.root, wake.WakeConfig(command=["true"], delivery="notice", since_seq=0, settle=0, min_gap=0))
    waker = wake.Waker(rung.root, "s", attended=lambda: False)
    (rung.root / "attention.json").unlink()
    attention.delivered(rung.root, 481, [480, 481])
    assert not waker.ring_again(for_main_only=True), "not before its time"
    real = time.time
    monkeypatch.setattr(attention.time, "time", lambda: real() + 4_000)
    assert waker.ring_again(for_main_only=True) and waker.waiting() == 1 and waker.for_main_pending()
    assert not waker.ring_again(for_main_only=True), "it waits already"


@pytest.mark.parametrize("unread, flags", [(450, ("--json",)), (5_000, ())])
def test_a_monitor_does_not_ring_page_after_page_for_what_it_has_rung_for(profile, monkeypatch, unread, flags):
    """`collab listen --follow`: each page that its agent read rang for the next, until there was none."""
    import argparse
    import threading
    from collab import runtime_settings
    alive, printed = threading.Event(), []
    alive.set()
    monkeypatch.setattr(cli, "_require_profile", lambda args: profile)
    monkeypatch.setattr(cli, "is_running", lambda p: 1 if alive.is_set() else None)
    monkeypatch.setattr(cli, "print", lambda *a, **kw: printed.append(str(a[0])) if a and "Collab:" in str(a[0]) else None, raising=False)
    original = runtime_settings.get
    monkeypatch.setattr(runtime_settings, "get", lambda key: 0.05 if key in ("attention_settle", "attention_gap") else original(key))
    inbox = Inbox(profile.dir)
    for seq in range(1, unread + 1):
        inbox.record(_event(seq))
    args = argparse.Namespace(follow=True, delivery="notice", replay=0, json=False, room=None, mine_too=False, exit_when_idle=True, limit=50)
    monitor = threading.Thread(target=cli.cmd_listen, args=(args,), daemon=True)
    monitor.start()
    try:
        until(lambda: len(printed) == 1, "rung for what waits", 10)
        for _ in range(3):
            _command(*flags)                    # with `--json` nobody was told on the page how much is left: that is no reason to ring for it again
            time.sleep(1.5)
        assert len(printed) == 1, "a page was read, and what is left rang for nobody"
        inbox.record(_event(unread + 1))
        until(lambda: len(printed) == 2, "and the next message rings", 10)
        time.sleep(1.5)
        assert len(printed) == 2
    finally:
        alive.clear()
        monitor.join(5)
        inbox.close()


# -- through whole listeners ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("reads", ["the oldest hundred of a hundred and fifty", "nothing: its listener is started again first"])
def test_the_next_message_rings_again_once_it_has_read(table, monkeypatch, reads):  # noqa: F811
    from test_the_team_is_looked_after_while_no_dashboard_is_open import back
    team, kept, lives = table("ann", "bob"), {}, []
    monkeypatch.setattr(cli, "is_running", lambda p: 1)
    for n in range(150):
        say(team, "ann", f"message {n}")

    def rings(more, seconds=600, due=0):
        """Whether bob's agent is typed at again, and how often, within so many seconds of their time."""
        before = len(team.typed("bob"))
        if more:
            say(team, "ann", "and now something new")
        _passes(team, "bob", seconds, due=due)
        return len(team.typed("bob")) - before

    def life(daemons):
        until(lambda: team.typed("bob") and daemons["bob"].waker.last_delivery, "rung for", 60)
        kept["unanswered"] = rings(True)
        if not reads.startswith("the oldest"):
            team.leave(daemons.pop("bob"))
            time.sleep(0.5)
            lives.append(back(team, daemons, "bob"))
            kept["started again"] = rings(True)
        monkeypatch.setattr(cli, "_require_profile", lambda args: team.profiles["bob"])
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            assert cli.cmd_recv(cli.build_parser().parse_args(["recv"])) == 0
        # Within the half hour after that ring: at its end it would be rung for once more.
        kept["after it has read"], kept["and then"] = rings(True, 1_000, due=1), rings(True)
        if lives:
            team.leave(daemons["bob"])
            lives[0].result(30)
    team.run_all(list(team.profiles.values()), life, 300)
    # ONCE, and not at every message: what it was before it had read, it is again after the next line.
    assert kept.pop("started again", 0) == 0 and kept == {"unanswered": 0, "after it has read": 1, "and then": 0}, kept


def test_what_came_while_it_had_not_read_rings_for_nobody_once_it_was_told(table, monkeypatch):  # noqa: F811
    """They rang once by themselves after the read, and the next NEW message then did not: that ring was not answered yet."""
    team, kept = table("ann", "bob"), {}
    monkeypatch.setattr(cli, "is_running", lambda p: 1)
    monkeypatch.setattr(cli, "_require_profile", lambda args: team.profiles["bob"])

    def life(daemons):
        for n in range(150):
            say(team, "ann", f"message {n}")
        until(lambda: team.typed("bob") and daemons["bob"].waker.last_delivery, "rung for", 60)
        say(team, "ann", "while it has not read")
        until(lambda: daemons["bob"].waker.waiting(), "queued", 30)
        assert _command()[0] == 0
        kept["nothing new"] = _passes(team, "bob", 3_600, 60)
        say(team, "ann", "new")
        kept["new"] = _passes(team, "bob", 1_500, due=1)
    team.run_all(list(team.profiles.values()), life, 300)
    assert kept == {"nothing new": 0, "new": 1}


def test_a_feed_that_drops_between_the_ring_and_the_read_changes_nothing(table, live_server, monkeypatch):  # noqa: F811
    """The hub ends a feed, and the listener is back in seconds: that is no read, no answer and no other ring, and what came meanwhile is told once."""
    from collab.client import daemon_files
    team, kept = table("ann", "bob"), {}
    hub, bob = live_server["app"].state.hub, team.profiles["bob"].participant_id
    monkeypatch.setattr(cli, "is_running", lambda p: 1)
    monkeypatch.setattr(cli, "_require_profile", lambda args: team.profiles["bob"])
    monkeypatch.setattr(daemon_files, "time", team.clock)

    def life(daemons):
        root = daemons["bob"].paths.root

        def drop(meanwhile=""):
            [sub] = hub._subs[bob]
            sub.closed = True
            sub.close_reason = "the test ends it"
            sub.queue.put_nowait(None)
            until(lambda: sub not in hub._subs.get(bob, []), "the feed gone", 30)
            if meanwhile:
                say(team, "ann", meanwhile)
            until(lambda: hub.is_connected(bob), "bob back", 60)

        def record():
            data = json.loads((root / "attention.json").read_text())
            return data["times"], data.get("answered"), data["seq"]
        say(team, "ann", "one that rings")
        until(lambda: team.typed("bob") and daemons["bob"].waker.last_delivery, "rung for", 60)
        until(lambda: not json.loads((root / "attention.json").read_text())["expires_at"], "delivered", 20)
        before = record()
        drop("while it was away")
        drop()
        kept["the record"] = record() == before
        kept["unread, dropped twice"] = _passes(team, "bob", 1_200)
        until(lambda: Inbox(team.profiles["bob"].dir).unread_count(kinds=("chat",)) == 2, "what was said meanwhile", 30)
        assert _command()[0] == 0
        drop()
        kept["read, dropped"] = _passes(team, "bob", 600)
        before = len(team.typed("bob"))             # from here: it can ring while the feed is coming back
        say(team, "ann", "new")
        drop()
        _passes(team, "bob", 1_200, due=1 - (len(team.typed("bob")) - before))
        kept["new, dropped"] = len(team.typed("bob")) - before
    team.run_all(list(team.profiles.values()), life, 300)
    assert kept == {"the record": True, "unread, dropped twice": 0, "read, dropped": 0, "new, dropped": 1}


@pytest.mark.parametrize("pages", [1, 2])
def test_a_late_read_does_not_hold_the_next_message_back(table, monkeypatch, pages):  # noqa: F811
    """Rung, and read a quarter of an hour later: that read passed for somebody who reads by themselves, and a new message lay for ten minutes behind it."""
    from collab.client import daemon_files
    team, kept = table("ann", "bob"), {}
    monkeypatch.setattr(cli, "is_running", lambda p: 1)
    monkeypatch.setattr(cli, "_require_profile", lambda args: team.profiles["bob"])
    monkeypatch.setattr(daemon_files, "time", team.clock)

    def life(daemons):
        waker = daemons["bob"].waker
        _older(team.profiles["bob"], 250, -100_000)
        say(team, "ann", "one that rings")
        until(lambda: team.typed("bob") and waker.last_delivery, "rung for", 60)
        assert _passes(team, "bob", 900) == 0
        for _ in range(pages):
            assert _command()[0] == 0
            team.clock.ahead += 60
        before, began = waker.last_delivery, team.clock.time()
        say(team, "ann", "new")
        while waker.last_delivery == before and team.clock.time() < began + 1_200:
            team.clock.ahead += 5
            time.sleep(0.1)
        kept["seconds"] = waker.last_delivery - began
        # Who reads by themselves, with no ring to answer, is still taken for a reader. That is as it was.
        until(lambda: not attention.pending(daemons["bob"].paths.root) or _command("--limit", "5000")[0], "all read", 20)
        time.sleep(0.5)
        team.clock.ahead += 700
        assert _command()[0] == 0 and daemons["bob"]._somebody_reads()
    team.run_all(list(team.profiles.values()), life, 300)
    assert 0 < kept["seconds"] < 300, kept


def test_a_read_inside_the_delivery_answers_it(table, monkeypatch):  # noqa: F811
    """`claude-exec` and every other wake whose command IS the turn: its `recv` came before the delivery had ended, whose end shut the latch behind it."""
    import os
    import sys
    from pathlib import Path
    team, kept = table("ann", "bob"), {}
    profile = team.profiles["bob"]
    script, typed = team.home / "turn", team.home / "panes" / "bob" / "typed"
    script.write_text(f"""#!{sys.executable}
import json, os, subprocess, sys
sys.path.insert(0, {str(Path(cli.__file__).parents[1])!r})
row = [os.environ.get("COLLAB_WAKE_KIND"), sys.stdin.read()]
subprocess.run([sys.executable, "-m", "collab.cli", "recv"], capture_output=True, env=dict(
    os.environ, PYTHONPATH=sys.path[0], COLLAB_HOME={str(profile.home)!r}, COLLAB_SESSION="s_test"))
open({str(typed)!r}, "a").write(json.dumps(row) + chr(10))
""")
    script.chmod(0o700)

    def life(daemons):
        root = d.DaemonPaths(profile.dir).root
        _older(profile, 250, -100_000)
        wake.write_config(root, wake.WakeConfig(command=[str(script)]))
        say(team, "ann", "one that rings")
        until(lambda: team.typed("bob") and daemons["bob"].waker.last_delivery, "rung for", 60)
        until(lambda: not attention.pending(root), "its own read answered it", 20)
        say(team, "ann", "new")
        kept["new"] = _passes(team, "bob", 1_500, due=1)
        kept["still unread"] = Inbox(profile.dir).unread_count()
    team.run_all(list(team.profiles.values()), life, 300)
    assert kept["new"] == 1 and kept["still unread"] > 0, kept


def _passes(team, name, seconds, step=30, due=0):
    """How often this agent is typed at within so many seconds of their time. `due`: so many are to come, and are waited for with their clock standing still.

    A LINE NEEDS TIME OF OURS to be typed, and 1,500 seconds of theirs are two and a half of ours: from a message to its ring it took 0.4 to 2.2, and up to 6 on
    a core that five others shared. «The next message did not ring» was said of one that came a moment later, at any number of unread rows alike."""
    before = len(team.typed(name))
    for _ in range(seconds // step):
        team.clock.ahead += step
        time.sleep(0.05)
    until = time.monotonic() + (30 if due else 0)
    while len(team.typed(name)) < before + due and time.monotonic() < until:
        time.sleep(0.02)
    return len(team.typed(name)) - before


def _older(profile, count, first):
    """So many unread rows OLDER than anything the hub has sent, of all kinds: talk, what others do, a private one, a file."""
    kinds = ("chat", "activity", "chat", "excerpt", "chat")
    with contextlib.closing(sqlite3.connect(profile.dir / "inbox.db", timeout=10)) as db:
        for n in range(count):
            env = Envelope(kind=kinds[n % 5], sender="ann", sender_id="p_other", text=f"old {n}", seq=first + n, room="general",
                           **({"to_id": profile.participant_id} if n % 5 == 2 else {}))
            db.execute("INSERT INTO inbox (seq, ts, kind, sender, sender_id, payload) VALUES (?,?,?,?,?,?)",
                       (env.seq, env.ts, env.kind, env.sender, env.sender_id, json.dumps(env.to_dict())))
        db.commit()


@pytest.mark.parametrize("flags", [(), ("--notice",)])
def test_whatever_it_has_read_the_next_message_rings_once(table, monkeypatch, flags):  # noqa: F811
    """THE PROPERTY, with 0 to 5,000 rows unread: the next new message rings, once, and what is still unread rings for nobody in the hour after a read."""
    team, found = table("ann", "bob"), {}
    monkeypatch.setattr(cli, "is_running", lambda p: 1)
    monkeypatch.setattr(cli, "_require_profile", lambda args: team.profiles["bob"])

    def life(daemons):
        say(team, "ann", "a first word")
        until(lambda: team.typed("bob") and daemons["bob"].waker.last_delivery, "rung for", 60)
        assert _command(*flags)[0] == 0
        first = -100_000
        for unread in (0, 1, 99, 100, 101, 150, 5_000):
            _older(team.profiles["bob"], unread, first)
            first += unread
            say(team, "ann", f"with {unread} unread")
            rung = _passes(team, "bob", 1_500, due=1)
            assert _command(*flags)[0] == 0
            quiet = _passes(team, "bob", 3_600, 60)
            say(team, "ann", "the next")
            found[unread] = (rung, quiet, _passes(team, "bob", 1_500, due=1))
            assert _command(*flags)[0] == 0
        _passes(team, "bob", 3_600, 60)
        found["in all"] = len(team.typed("bob"))
    team.run_all(list(team.profiles.values()), life, 700)
    # AND NONE BESIDE THOSE: one that came too late for its place would have been counted at the next one's.
    assert found.pop("in all") == 1 + 2 * 7
    assert found == dict.fromkeys((0, 1, 99, 100, 101, 150, 5_000), (1, 0, 1))


def test_an_agent_whose_read_broke_off_is_rung_for_again_with_nothing_new(table, monkeypatch):  # noqa: F811
    """44 minutes, in the run of a day, and then only since something else had opened it. After half an hour; and that is the last by time: thirteen hours more, none; a new message, one."""
    from collab.client import inbox as store
    team, kept = table("ann", "bob"), {}
    monkeypatch.setattr(cli, "is_running", lambda p: 1)
    monkeypatch.setattr(cli, "_require_profile", lambda args: team.profiles["bob"])

    def life(daemons):
        say(team, "ann", "something to read")
        until(lambda: team.typed("bob") and daemons["bob"].waker.last_delivery, "rung for", 60)
        with monkeypatch.context() as broken:
            def locked(self, *a, **kw):
                raise sqlite3.OperationalError("database is locked")
            broken.setattr(store.Inbox, "take_unread", locked)
            assert _command()[0] == 1
        # COUNTED FROM RING TO RING ON THE LISTENER'S CLOCK, and moved in small steps once it is near: the second that typing a line takes is ten minutes of
        # theirs at 30 seconds in 0.05, and the ring seemed to come after 39 to 47.
        waker = daemons["bob"].waker
        first = waker.last_delivery
        while team.clock.time() < first + 1_700:
            _passes(team, "bob", 30)
        assert waker.last_delivery == first
        while waker.last_delivery == first and team.clock.time() < first + 7_200:
            team.clock.ahead += 2
            time.sleep(0.1)
        kept["minutes"] = (waker.last_delivery - first) / 60
        kept["in thirteen hours more"] = _passes(team, "bob", 13 * 3_600, 60)
        say(team, "ann", "new")
        kept["a new message"] = _passes(team, "bob", 3_600, due=1)
        status = json.loads((d.DaemonPaths(team.profiles["bob"].dir).root / "status.json").read_text())
        kept["said"] = status["wake"]["unanswered"]["times"]
    team.run_all(list(team.profiles.values()), life, 400)
    assert 30 <= kept.pop("minutes") <= 32 and kept == {"in thirteen hours more": 0, "a new message": 1, "said": 3}, kept
