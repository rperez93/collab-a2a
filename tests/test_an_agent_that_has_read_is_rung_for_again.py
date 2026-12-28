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
    assert len(rung.recv("--peek")[0]) == 100 and attention.pending(rung.root)
    rung.inbox.mark_read(list(range(1, 481)))               # and with nothing left to look at
    attention.delivered(rung.root, 7_000, [7_000])
    assert rung.recv("--peek")[0] == [] and attention.pending(rung.root)


def test_what_rings_while_it_reads_is_not_answered_by_that(rung, monkeypatch):
    """Nor is a delivery that is under way: a notice typed a moment later would have had another behind it at once."""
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
    assert attention.pending(rung.root)


@pytest.mark.parametrize("what", ["damaged", "it names a message that is not here"])
def test_a_record_that_nothing_could_ever_open_is_opened_by_a_recv_too(rung, what):
    (rung.root / "attention.json").write_text("{" if what == "damaged" else json.dumps({"seq": 7_000, "seqs": [7_000]}))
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
    assert status == 0 and "message 601" in out


def test_nobody_is_left_for_good_nor_rung_every_second(rung, monkeypatch):
    """Half an hour after the ring, then one hour, two and four after the one before; a read begins the count anew."""
    clock = [time.time()]
    monkeypatch.setattr(attention.time, "time", lambda: clock[0])
    (rung.root / "attention.json").unlink()
    attention.delivered(rung.root, 480, [479, 480])
    began, rings = clock[0], []
    assert rung.inbox.mark_read([1]) == 1
    while clock[0] < began + 86_400:
        clock[0] += 60
        if not attention.pending(rung.root):
            assert attention.overdue(rung.root) == [479, 480] and attention.claim(rung.root, 480, [479, 480])
            attention.delivered(rung.root, 480, [479, 480])
            rings.append(round((clock[0] - began) / 3_600, 1))
    assert rings == [0.5, 1.5, 3.5, 7.5, 11.5, 15.5, 19.5, 23.5]
    assert attention.unanswered(rung.root) == {"times": 9, "since": began}
    rung.recv()
    assert attention.unanswered(rung.root) is None and attention.overdue(rung.root) == []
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
            assert found["verdict"] == cli.CHECK_WARN and "rung 3×, first 2h ago, and has not read: 41 waiting" in found["detail"]
            assert len(lines) == 1 and "rung 3× since" in lines[0] and "41 messages waiting" in lines[0]
        else:
            assert found["verdict"] == cli.CHECK_OK and lines == []


def test_with_a_worker_only_what_is_the_agents_own_is_rung_for_again(rung, monkeypatch):
    """The worker has the talk. The hub's alarm is the main agent's, and it is what comes back."""
    alarm = Envelope(kind="system", sender="collab", seq=481, text="SECURITY", room="general", body={"event": "approval-security"})
    rung.inbox.record(alarm)
    wake.write_config(rung.root, wake.WakeConfig(command=["true"], delivery="notice", since_seq=0, settle=0, min_gap=0))
    waker = wake.Waker(rung.root, "s", attended=lambda: False)
    attention.delivered(rung.root, 481, [480, 481])
    assert not waker.ring_again(for_main_only=True), "not before its time"
    real = time.time
    monkeypatch.setattr(attention.time, "time", lambda: real() + 4_000)
    assert waker.ring_again(for_main_only=True) and waker.waiting() == 1 and waker.for_main_pending()
    assert not waker.ring_again(for_main_only=True), "it waits already"


@pytest.mark.parametrize("unread", [150, 5_000])
def test_a_monitor_does_not_ring_page_after_page_for_what_it_has_rung_for(profile, monkeypatch, unread):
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
            _command()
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

    def rings(more, seconds=1_800):
        """Whether bob's agent is typed at again, and how often, within so many seconds of their time."""
        before = len(team.typed("bob"))
        if more:
            say(team, "ann", "and now something new")
        for _ in range(seconds // 30):
            team.clock.ahead += 30
            time.sleep(0.05)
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
        kept["after it has read"], kept["and then"] = rings(True), rings(True)
        if lives:
            team.leave(daemons["bob"])
            lives[0].result(30)
    team.run_all(list(team.profiles.values()), life, 300)
    # ONCE, and not at every message: what it was before it had read, it is again after the next line.
    assert kept.pop("started again", 0) == 0 and kept == {"unanswered": 0, "after it has read": 1, "and then": 0}, kept


def _passes(team, name, seconds, step=30):
    """How often this agent is typed at within so many seconds of their time."""
    before = len(team.typed(name))
    for _ in range(seconds // step):
        team.clock.ahead += step
        time.sleep(0.05)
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
    monkeypatch.setattr(attention, "time", team.clock)

    def life(daemons):
        say(team, "ann", "a first word")
        until(lambda: team.typed("bob") and daemons["bob"].waker.last_delivery, "rung for", 60)
        assert _command(*flags)[0] == 0
        first = -100_000
        for unread in (0, 1, 99, 100, 101, 150, 5_000):
            _older(team.profiles["bob"], unread, first)
            first += unread
            say(team, "ann", f"with {unread} unread")
            rung = _passes(team, "bob", 1_500)
            assert _command(*flags)[0] == 0
            quiet = _passes(team, "bob", 3_600, 60)
            say(team, "ann", "the next")
            found[unread] = (rung, quiet, _passes(team, "bob", 1_500))
            assert _command(*flags)[0] == 0
    team.run_all(list(team.profiles.values()), life, 400)
    assert found == dict.fromkeys((0, 1, 99, 100, 101, 150, 5_000), (1, 0, 1))


def test_an_agent_whose_read_broke_off_is_rung_for_again_with_nothing_new(table, monkeypatch):  # noqa: F811
    """44 minutes, in the run of a day, and then only since something else had opened it. After half an hour; and who never reads, five times in thirteen hours."""
    from collab.client import inbox as store
    team, kept = table("ann", "bob"), {}
    monkeypatch.setattr(cli, "is_running", lambda p: 1)
    monkeypatch.setattr(cli, "_require_profile", lambda args: team.profiles["bob"])
    monkeypatch.setattr(attention, "time", team.clock)

    def life(daemons):
        say(team, "ann", "something to read")
        until(lambda: team.typed("bob") and daemons["bob"].waker.last_delivery, "rung for", 60)
        with monkeypatch.context() as broken:
            def locked(self, *a, **kw):
                raise sqlite3.OperationalError("database is locked")
            broken.setattr(store.Inbox, "take_unread", locked)
            assert _command()[0] == 1
        before, began = len(team.typed("bob")), team.clock.ahead
        while len(team.typed("bob")) == before and team.clock.ahead < began + 7_200:
            _passes(team, "bob", 30)
        kept["minutes"] = (team.clock.ahead - began) / 60
        kept["in thirteen hours more"] = _passes(team, "bob", 13 * 3_600, 60)
        status = json.loads((d.DaemonPaths(team.profiles["bob"].dir).root / "status.json").read_text())
        kept["said"] = status["wake"]["unanswered"]["times"]
    team.run_all(list(team.profiles.values()), life, 400)
    # Half an hour, and the beats that it takes: a loaded machine moves their clock by some minutes between two of them.
    assert 29 <= kept.pop("minutes") <= 50 and kept == {"in thirteen hours more": 4, "said": 6}, kept
