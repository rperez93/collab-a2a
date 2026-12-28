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
        return out.getvalue().splitlines(), err.getvalue()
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
