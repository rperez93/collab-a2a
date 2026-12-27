"""What a goal's holder reports while the hub does not answer is made when it does, once, and only where it still holds.

`collab goal complete` said «no answer from the hub …; nothing was sent» and kept nothing: the agent that had finished was often gone
before the hub was back, and its giver waited for work that was done. On a real hub, with the command's own functions.
"""
from __future__ import annotations

import json
import os
import socket
import time
from types import SimpleNamespace

import pytest

from collab import goal_cli, orchestration_schema as schema, protocol, wake
from collab.client import followup_notices, goal_delivery, kept_reports, operations
from collab.client.hub_client import HubClient
from collab.client.inbox import Inbox
from older import Older
from test_older_clients_meet_this_hub import released  # noqa: F401  (fixture)
from whole_daemon import World, until

SHA = "abc1234"


@pytest.fixture
def cut(live_server, tmp_path):
    """cal holds a goal that hal set; `away()` and `back()` move the hub out of cal's reach and into it."""
    world = World(live_server, tmp_path / "cal")
    world.id = world.goal("the totals")
    world.run(lambda daemon: until(lambda: world.noted(world.id), "the goal noted"))
    port = socket.socket()
    port.bind(("127.0.0.1", 0))
    box = operations.Outbox(world.profile.dir)

    def run(action, *, commit=(SHA,), stage="working", note="", revision=None, as_json=False):
        return goal_cli.run(SimpleNamespace(goal_action=action, goal_id=world.id, pr=[], commit=list(commit), stage=stage, note=note, reason="",
                                            leave=False, revision=revision, result="verified", json=as_json), world.profile)

    def look(back=True):
        """What the listener does in one look at its outbox."""
        made = kept_reports.make(world.profile, back=back)
        with HubClient(world.profile.url, world.profile.token, session="s_test", state_dir=world.profile.dir) as hub:
            for op_id in box.due(back=back):
                operations.send(box, op_id, hub, background=True)
        kept_reports.make(world.profile, back=back)
        return made

    def goal():
        with HubClient(live_server["base"], "hal-token") as hub:
            return hub.goal(world.id)

    def events(kind):
        return [e.body for e in world.store.history(viewer=None, limit=200) if e.kind == "op" and e.body["op"]["kind"] == kind
                and e.body["op"]["body"].get("goal_id") == world.id]

    def line():
        found = followup_notices.next_line(world.profile, Inbox(world.profile.dir))
        return found[1] if found else ""

    yield SimpleNamespace(
        world=world, id=world.id, run=run, look=look, goal=goal, events=events, line=line, box=box, profile=world.profile,
        away=lambda: setattr(world.profile, "url", f"http://127.0.0.1:{port.getsockname()[1]}"),
        back=lambda: setattr(world.profile, "url", live_server["base"]),
        waits=lambda: box.figures()["reports"])
    port.close()


def _aged(cut, seconds):
    with cut.box._db() as db:
        for goal, kept in db.execute("SELECT goal_id, kept FROM kept_reports").fetchall():
            kept = json.loads(kept)
            kept.update(at=kept["at"] - seconds, wall=kept["wall"] - seconds)
            db.execute("UPDATE kept_reports SET kept=?, at=at-? WHERE goal_id=?", (json.dumps(kept), seconds, goal))


def _verify(cut, result, note="the totals moved"):
    return cut.world.op("ann", "goal.verify", {"goal_id": cut.id, "revision": cut.goal()["revision"], "result": result, "note": note})


def test_it_is_kept_and_said_not_to_be_reported(cut, capsys):
    """THE FIRST WORD decides what the agent tells its person: «reported» would be untrue, and «nothing was sent» made it try again or give up."""
    cut.away()
    assert cut.run("complete") == 1
    said = " ".join(capsys.readouterr())
    assert "KEPT, not reported" in said and "does not know" in said and "collab status" in said
    waits, = cut.waits()
    assert (waits["goal_id"], waits["revision"], waits["done"]) == (cut.id, 1, True)
    assert "its giver does not know yet" in kept_reports.line(waits)
    assert cut.goal()["state"] == "active" and cut.events("goal.complete") == []
    assert cut.run("complete", as_json=True) == 1
    assert json.loads(capsys.readouterr().out) == {"state": "kept", "goal_id": cut.id, "revision": 1}


@pytest.mark.parametrize("minutes", [1, 10])
def test_after_a_cut_it_is_made_once_and_says_how_long_it_waited(cut, minutes, capsys):
    """TEN MINUTES IS LONGER THAN THE OUTBOX KEEPS A REQUEST, which is five. Whoever verifies it sees that its evidence is that old."""
    cut.away()
    assert cut.run("complete") == 1
    _aged(cut, minutes * 60)
    for _ in range(5):
        cut.look(back=False)                # five tries while the hub is away
    assert len(cut.waits()) == 1
    cut.back()
    for _ in range(3):
        cut.look()
    assert cut.waits() == [] and cut.line() == ""
    goal, (event,) = cut.goal(), cut.events("goal.complete")
    assert goal["state"] == "reported" and [e["id"] for e in goal["report"]["evidence"]] == [SHA]
    assert minutes * 60 <= goal["report"]["held_s"] < minutes * 60 + 60 and goal["report"]["held_least"] is False
    assert f"[written {minutes} min before it reached the session]" in protocol.op_line(event)
    capsys.readouterr()
    hal = SimpleNamespace(url=cut.profile.url, token="hal-token", session_id="s_test", dir=cut.profile.dir, participant_id=cut.world.people["hal"].id)
    assert goal_cli.run(SimpleNamespace(goal_action="show", goal_id=cut.id, json=False), hal) == 0
    assert f"[written {minutes} min before it reached the session]" in capsys.readouterr().out


def test_five_times_typed_is_one_report(cut):
    """An agent that is told «not reported» types it again. The latest is made, and no other."""
    cut.away()
    for n in range(5):
        assert cut.run("complete", commit=[f"abc123{n}"]) == 1
    assert len(cut.waits()) == 1
    cut.back()
    cut.look()
    cut.look()
    assert len(cut.events("goal.complete")) == 1 and [e["id"] for e in cut.goal()["report"]["evidence"]] == ["abc1234"]


def test_a_listener_started_after_the_cut_makes_it(cut):
    """THE AGENT IS GONE, and so is the listener it had: what is on disk is enough."""
    cut.away()
    assert cut.run("complete") == 1
    cut.back()
    cut.world.run(lambda daemon: until(lambda: cut.goal()["state"] == "reported", "the report made"))
    assert len(cut.events("goal.complete")) == 1


def test_progress_is_kept_too_and_never_in_the_place_of_a_finished_report(cut, capsys):
    cut.away()
    assert cut.run("progress", stage="blocked", note="no key") == 1
    assert cut.waits()[0]["stage"] == "blocked"
    assert cut.run("complete") == 1
    capsys.readouterr()
    assert cut.run("progress", stage="working") == 1
    assert "is done is kept already" in " ".join(capsys.readouterr()) and cut.waits()[0]["done"]
    cut.back()
    assert cut.run("progress", stage="working") == 0        # the hub is back before the listener looked
    assert cut.waits()[0]["done"], "an answered progress took the finished report with it"
    cut.look()
    assert cut.goal()["state"] == "reported"


def test_progress_is_not_made_over_something_later(cut):
    """The listener says «stopped» by itself when an agent ends. An older «working» made after it would put the goal back."""
    cut.away()
    assert cut.run("progress", stage="working") == 1
    _aged(cut, 60)
    cut.back()
    said = operations.submit(cut.profile, {"op_id": schema.new_op_id(), "kind": "goal.progress", "session": "s_test",
                                    "body": {"goal_id": cut.id, "revision": 1, "stage": "stopped"}})
    assert said["state"] == "recorded", said
    cut.look()
    assert cut.goal()["stage"] == "stopped" and len(cut.events("goal.progress")) == 1
    assert "something later was reported" in cut.line()


def _lost(cut, monkeypatch):
    """The hub records the report, and its answer does not arrive."""
    from collab.client import hub_client
    real = hub_client.HubClient.submit_op

    def recorded_and_lost(self, op):
        real(self, op)
        raise hub_client.HubError("the connection was lost")
    monkeypatch.setattr(hub_client.HubClient, "submit_op", recorded_and_lost)
    assert cut.run("complete") == 1
    monkeypatch.setattr(hub_client.HubClient, "submit_op", real)
    with cut.box._db() as db:               # and the outbox's five minutes pass
        db.execute("UPDATE ops SET queued_at=queued_at-400, next_at=0")


def test_one_that_was_recorded_and_whose_answer_was_lost_is_not_made_again(cut, monkeypatch):
    _lost(cut, monkeypatch)
    cut.look()
    cut.look()
    assert len(cut.events("goal.complete")) == 1 and cut.waits() == []
    assert cut.line() == "" and cut.box.untold() == [], "the agent is told «may or may not have run» of one that did"


def test_one_that_runs_out_in_the_outbox_is_not_over_and_not_told_as_not_run(cut, monkeypatch):
    """The hub answered the command's questions and was gone for its report. While the outbox still sends that one no second is made; and
    when its five minutes are over, «was not run» would have the agent report again beside a listener that is about to."""
    from collab.client import hub_client
    real = hub_client.HubClient.submit_op

    def gone(self, op):
        raise hub_client.NotSent("cannot reach the hub")
    monkeypatch.setattr(hub_client.HubClient, "submit_op", gone)
    assert cut.run("complete") == 1
    assert kept_reports.make(cut.profile, back=True) == 0 and cut.box.figures()["queued"] == 1
    with cut.box._db() as db:
        db.execute("UPDATE ops SET queued_at=queued_at-400, next_at=0")
    (op_id,) = cut.box.due()
    assert operations.send(cut.box, op_id, None, background=True)["state"] == "expired"
    assert cut.box.untold() == [] and cut.box.figures()["not_run"] == [] and len(cut.waits()) == 1
    monkeypatch.setattr(hub_client.HubClient, "submit_op", real)
    cut.look()
    assert len(cut.events("goal.complete")) == 1 and cut.waits() == [] and cut.box.untold() == [] and cut.line() == ""


def test_one_that_was_recorded_and_sent_back_is_told_and_not_made_again(cut, monkeypatch):
    """REPORTED ANEW IT WOULD UNDO A VERIFIER'S «NO» with the very evidence that was refused."""
    _lost(cut, monkeypatch)
    _verify(cut, "rejected")
    cut.look()
    cut.look()
    assert cut.goal()["state"] == "active" and len(cut.events("goal.complete")) == 1 and cut.waits() == []
    line = cut.line()
    assert "NOT made" in line and "sent back" in line and wake.notice_kind(line) == "check" and cut.line() == ""


def test_the_same_commit_reported_after_a_rejection_that_its_agent_knew_is_made(cut):
    """The other side of it: the check was wrong, or the pull request has the same number after the mend."""
    assert cut.run("complete") == 0
    _verify(cut, "rejected")
    cut.world.run(lambda daemon: until(lambda: kept_reports._rejections(cut.profile, cut.id, 1) == 1, "the rejection heard"))
    cut.away()
    assert cut.run("complete") == 1
    cut.back()
    cut.look()
    assert cut.goal()["state"] == "reported" and len(cut.events("goal.complete")) == 2


def _revised(cut):
    world = cut.world
    made = world.op("ann", "intake.create", {"text": "other totals"})
    ref = {"id": made["intake_id"], "revision": 1}
    brief = {"objective": "other totals", "acceptance": ["d"]}
    world.op("hal", "intake.claim", {"intake": ref})
    world.op("hal", "intake.ready", {"intake": ref, **brief})
    world.op("hal", "goal.revise", {"goal_id": cut.id, **brief}, intake=ref, expected_revision=1)


def _given_away(cut):
    cut.world.op("cal", "goal.release", {"goal_id": cut.id, "revision": 1})
    cut.world.op("hal", "goal.revise", {"goal_id": cut.id}, target={"participant": cut.world.people["ann"].id}, expected_revision=1)


@pytest.mark.parametrize("meanwhile, says", [
    (_revised, "is at revision 2"),
    (lambda cut: cut.world.op("hal", "goal.cancel", {"goal_id": cut.id}, expected_revision=1), "was cancelled meanwhile"),
    (_given_away, "is not yours any more"),
], ids=["changed", "cancelled", "given away"])
def test_where_the_goal_moved_on_nothing_is_reported_and_the_agent_hears_why(cut, meanwhile, says):
    """A late report must not say that the NEW words are done, nor close somebody else's work."""
    cut.away()
    assert cut.run("complete") == 1
    meanwhile(cut)
    before = cut.goal()
    cut.back()
    cut.look()
    cut.look()
    after = cut.goal()
    assert {k: after[k] for k in ("state", "stage", "revision", "late_results")} == {k: before[k] for k in ("state", "stage", "revision", "late_results")}
    assert cut.events("goal.complete") == [] and cut.waits() == []
    line = cut.line()
    assert "NOT made" in line and says in line and cut.id in line and "\n" not in line and cut.line() == ""


@pytest.mark.parametrize("action", ["release", "cancel", "verify"])
def test_everything_else_typed_during_a_cut_is_refused_as_before(cut, action, capsys):
    cut.away()
    assert cut.run(action) == 1
    assert "nothing was sent" in " ".join(capsys.readouterr()) and cut.waits() == [] and cut.box.figures()["queued"] == 0


def test_a_refusal_is_an_answer_and_nothing_is_kept(cut):
    cut.world.op("hal", "goal.cancel", {"goal_id": cut.id}, expected_revision=1)
    assert cut.run("complete") == 1
    assert cut.waits() == []


def test_a_goal_that_is_not_known_here_or_whose_revision_is_not_is_refused(cut, capsys):
    """Kept on a guess, it would report words the agent had never read."""
    cut.away()
    box = goal_delivery.Deliveries(cut.profile.dir)
    with box._db() as db:
        db.execute("UPDATE goals SET revision=2")
    assert cut.run("complete") == 1 and "--revision N" in " ".join(capsys.readouterr()) and cut.waits() == []
    assert cut.run("complete", revision=2) == 1 and cut.waits()[0]["revision"] == 2
    kept_reports.drop(cut.profile, cut.id, "goal.complete")
    box.let_go(cut.id, "released")
    capsys.readouterr()
    assert cut.run("complete", revision=2) == 1
    assert "nothing here shows that you hold" in " ".join(capsys.readouterr()) and cut.waits() == []


def test_a_goal_whose_report_waits_is_known_to_whoever_would_let_it_go(cut):
    """For the listener that offers a goal its agent never began to somebody else: this one is done."""
    assert not kept_reports.waiting(cut.profile.dir, cut.id)
    cut.away()
    cut.run("complete")
    assert kept_reports.waiting(cut.profile.dir, cut.id) and not kept_reports.waiting(cut.profile.dir, "g_other")


def test_as_many_are_kept_as_there_is_room_for_and_the_next_is_told_so(tmp_path):
    """NOT THE OLDEST DROPPED: its agent was told that it is kept. The longest reports there can be, all of them, and what they cost."""
    profile = SimpleNamespace(dir=tmp_path, participant_id="p_cal")
    evidence = [{"id": "e" * 60 + f"{n:03}", "kind": "commit", "sha": "a" * 64} for n in range(16)]
    for n in range(kept_reports.MOST):
        kept_reports.keep(profile, "goal.complete", {"goal_id": f"g_{n}", "revision": 1, "evidence": evidence})
    with pytest.raises(kept_reports.Full, match="512"):
        kept_reports.keep(profile, "goal.complete", {"goal_id": "g_one_more", "revision": 1, "evidence": evidence})
    kept_reports.keep(profile, "goal.complete", {"goal_id": "g_0", "revision": 1, "evidence": evidence[:1]})
    began = time.monotonic()
    figures = operations.Outbox(tmp_path).figures()
    asked, size = time.monotonic() - began, os.path.getsize(tmp_path / "operations.db")
    print(f"\nFIGURES {size / 1024:.0f} KiB; figures {asked * 1000:.1f} ms")
    assert len(figures["reports"]) == 10 and size < 4 * 1024 * 1024 and asked < 1


def test_collab_2_5_opens_what_this_one_leaves(cut, tmp_path, released):  # noqa: F811
    """A person may take a session back to 2.5.0. BY THE RELEASED CODE: it leaves a kept report where it is, for a newer collab to make; it
    passes over a line of a kind that it does not know, and goes on to the next; and its hub reads and writes a table with two more columns."""
    cut.away()
    assert cut.run("complete") == 1
    cut.world.op("hal", "goal.cancel", {"goal_id": cut.id}, expected_revision=1)
    cut.back()
    cut.look()                              # a line waits
    cut.world.run(lambda daemon: until(lambda: Inbox(cut.profile.dir).last_seq() > 0, "the inbox"))
    other = cut.world.goal("another")
    cut.world.run(lambda daemon: until(lambda: cut.world.noted(other), "the other goal noted"))
    cut.id = cut.world.id = other
    cut.away()
    assert cut.run("complete") == 1 and len(cut.waits()) == 1
    with cut.world.store._lock:
        cut.world.store._db.execute(f"VACUUM INTO '{tmp_path / 'copy.db'}'")

    old = Older(released("v2.5.0"), tmp_path / "older")
    try:
        old(f"from collab.client import operations, followup_notices\nfrom collab.client.inbox import Inbox\nfrom types import SimpleNamespace\nROOT = Path({str(cut.profile.dir)!r})")
        assert old("[operations.Outbox(ROOT).due(), operations.Outbox(ROOT).untold(), operations.Outbox(ROOT).figures()['queued']]") == [[], [], 0]
        old(f"me = SimpleNamespace(dir=ROOT, participant_id={cut.profile.participant_id!r}, session_id='s_test')")
        assert old("followup_notices.next_line(me, Inbox(ROOT))") is None
        old(f"import sqlite3\nfrom collab.server.store import Store\nhub = Store(Path({str(tmp_path / 'copy.db')!r}))")
        old("hub._db.execute(\"INSERT INTO goal_reports (goal_id, revision, reporter_id, evidence, at) VALUES ('g',1,'p','[]',1)\")")
        assert old("[tuple(r) for r in hub._db.execute(\"SELECT held_s, held_least FROM goal_reports WHERE goal_id='g'\")]") == [[0, 0]]
    finally:
        old.close()
    cut.back()
    cut.look()
    assert cut.goal()["state"] == "reported" and cut.waits() == []


def test_a_hub_kept_by_2_5_gets_the_two_columns(tmp_path):
    """Made by 2.5.0 the table has neither, and the first report after the update was refused by the database."""
    import sqlite3
    from collab.server.store import Store
    path = tmp_path / "hub.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE goal_reports (goal_id TEXT NOT NULL, revision INTEGER NOT NULL, reporter_id TEXT NOT NULL, evidence TEXT NOT NULL, at REAL NOT NULL)")
        db.execute("INSERT INTO goal_reports VALUES ('g',1,'p','[]',1)")
    store = Store(path)
    assert [tuple(r) for r in store._db.execute("SELECT held_s, held_least FROM goal_reports")] == [(0, 0)]
    store.close()
