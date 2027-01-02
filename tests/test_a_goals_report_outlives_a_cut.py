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
from collab.client import followup_notices, goal_delivery, hub_client, intake, kept, kept_reports, operations
from collab.client.hub_client import HubClient
from collab.client.inbox import Inbox
from older import Older
from majors import released, trees  # noqa: F401  (fixtures)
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


def _heard(cut):
    """The rejection is with this machine, and its line waits to be shown."""
    def there():
        file = cut.profile.dir / followup_notices.FILE
        return any(r["kind"] == followup_notices.SENT_BACK and "allowed" in r and r.get("whose") != "" for r in json.loads(file.read_text())["rows"].values())
    cut.world.run(lambda daemon: until(there, "the rejection heard"))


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
    assert cut.box.due(back=True) == [], "sent again with no look at the goal"
    with cut.box._db() as db:
        db.execute("UPDATE ops SET queued_at=queued_at-400, next_at=0")
        (op_id,) = [r[0] for r in db.execute("SELECT op_id FROM kept_reports")]
    assert operations.send(cut.box, op_id, None, background=True)["state"] == "expired"     # as an older collab here would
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
    _heard(cut)
    assert "rejected your report" in cut.line() and kept_reports.rejections(cut.profile, cut.id, 1) == 1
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
    said = " ".join(capsys.readouterr()).strip().lower()
    # WHICHEVER OF ITS ENDINGS: the client's own reason says it for a host that nobody can reach, and it is not said twice.
    assert sum(said.count(ending) for ending in intake.UNSENT) == 1 and said.endswith(intake.UNSENT), said
    assert cut.waits() == [] and cut.box.figures()["queued"] == 0


def test_a_refused_message_and_a_refused_request_know_the_same_endings():
    """Two lists of one thing: an ending that only one of them knew was said twice by the other."""
    assert kept.UNSENT == intake.UNSENT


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


def _no_answer(monkeypatch, recorded, *, then=lambda: None):
    """Every operation is lost from here on: before the hub had it, or after. Returns what puts it right."""
    real = hub_client.HubClient.submit_op

    def lost(self, op):
        if not recorded:
            raise hub_client.NotSent("cannot reach the hub")
        real(self, op)
        then()
        raise hub_client.HubError("the connection was lost")
    monkeypatch.setattr(hub_client.HubClient, "submit_op", lost)
    return lambda: monkeypatch.setattr(hub_client.HubClient, "submit_op", real)


@pytest.mark.parametrize("tries", [1, 3])
def test_progress_that_was_recorded_and_whose_answer_was_lost_is_there_once(cut, monkeypatch, tries):
    """IT HAS NO EVIDENCE TO KNOW IT BY: a second «blocked» was written under a second id. The hub knows the id of the first."""
    mend = _no_answer(monkeypatch, True)
    assert cut.run("progress", stage="blocked", note="no key") == 1
    for _ in range(tries - 1):
        _aged(cut, 400)
        cut.look()
    mend()
    cut.look()
    cut.look()
    assert len(cut.events("goal.progress")) == 1 and cut.waits() == [] and cut.line() == "" and cut.box.untold() == []


@pytest.mark.parametrize("first", ["progress", "complete"])
def test_an_older_report_never_lands_over_a_newer_one(cut, monkeypatch, first):
    """The listener's one try found the link gone, and its entry waited in the outbox. The agent reported and was answered; then the old one
    went: a finished goal was «blocked», or the verifier read the old evidence as the latest."""
    cut.away()
    assert cut.run(first, stage="blocked", commit=["aaaaaa1"]) == 1
    cut.back()
    mend = _no_answer(monkeypatch, False)
    assert cut.look() == 0
    mend()
    assert cut.run("complete", commit=["bbbbbb2"]) == 0
    before = cut.goal()
    cut.look()
    cut.look()
    after = cut.goal()
    assert (after["stage"], after["report"]) == (before["stage"], before["report"]) and after["report"]["evidence"][0]["id"] == "bbbbbb2"
    assert len(cut.events("goal.complete")) == 1 and cut.events("goal.progress") == [] and cut.waits() == [] and cut.box.figures()["queued"] == 0


def test_typed_again_the_first_ones_entry_is_not_sent_and_not_told(cut, monkeypatch):
    """The agent was told «expired before it was ever sent and was not run» of a report that was about to be made."""
    mend = _no_answer(monkeypatch, False)
    assert cut.run("complete", commit=["aaaaaa1"]) == 1
    cut.away()
    assert cut.run("complete", commit=["bbbbbb2"]) == 1
    assert cut.box.due(back=True) == [] and cut.box.untold() == [] and cut.box.figures()["queued"] == 0
    mend()
    cut.back()
    cut.look()
    assert [e["id"] for e in cut.goal()["report"]["evidence"]] == ["bbbbbb2"] and len(cut.events("goal.complete")) == 1


def test_a_command_and_the_listener_do_not_report_beside_each_other(cut):
    """While somebody reports on this machine the listener leaves it for the next look."""
    cut.away()
    assert cut.run("complete") == 1
    cut.back()
    with kept_reports.alone(cut.profile, 0) as mine:
        assert mine and kept_reports.make(cut.profile, back=True) == 0
    assert cut.events("goal.complete") == [] and kept_reports.make(cut.profile, back=True) == 1


def test_a_rejection_that_came_before_the_lost_answer_was_given_up_is_not_known(cut, monkeypatch):
    """THE COUNT IS TAKEN BEFORE THE TRY. Taken after, the rejection of this very report was among those its agent knew of, and the refused
    work was reported anew. ITS LINE WAS EVEN TYPED meanwhile: after the report, not before it."""
    shown = []
    mend = _no_answer(monkeypatch, True, then=lambda: (mend(), _verify(cut, "rejected"), _heard(cut), shown.append(cut.line())))
    assert cut.run("complete") == 1
    assert "rejected your report" in shown[0] and kept_reports.rejections(cut.profile, cut.id, 1) == 1
    cut.look()
    cut.look()
    assert cut.goal()["state"] == "active" and len(cut.events("goal.complete")) == 1 and cut.waits() == []
    assert "NOT made again" in cut.line(), "counted after the try it is taken for a report that knows of the rejection, and only its id stops it"


def test_a_rejection_that_this_machine_has_and_its_agent_has_not_been_shown_is_not_known(cut):
    """Other evidence, typed in the cut by an agent whose line still waits."""
    assert cut.run("complete", commit=["aaaaaa1"]) == 0
    _verify(cut, "rejected")
    _heard(cut)
    cut.away()
    assert cut.run("complete", commit=["bbbbbb2"]) == 1
    cut.back()
    cut.look()
    assert cut.goal()["state"] == "active" and "rejected your report" in cut.line() and "sent back meanwhile" in cut.line()


def _between(monkeypatch, does):
    """Something happens after the listener's look and before its sending."""
    real = kept_reports._under

    def under(box, row, op_id):
        monkeypatch.setattr(kept_reports, "_under", real)
        does()
        return real(box, row, op_id)
    monkeypatch.setattr(kept_reports, "_under", under)


@pytest.mark.parametrize("link", ["holds", "goes"])
def test_a_rejection_between_the_look_and_the_sending_stops_it(cut, monkeypatch, link):
    """IT DOES NOT CHANGE THE REVISION, so nothing else at the hub would tell. With the link gone in between, the next try looks again."""
    assert cut.run("complete", commit=["aaaaaa1"]) == 0
    cut.away()
    assert cut.run("complete", commit=["bbbbbb2"]) == 1
    cut.back()
    if link == "goes":
        mend = _no_answer(monkeypatch, False)
        cut.look()
        mend()
        _verify(cut, "rejected")
    else:
        _between(monkeypatch, lambda: _verify(cut, "rejected"))
    cut.look()
    assert cut.goal()["state"] == "active" and len(cut.events("goal.complete")) == 1 and cut.waits() == []
    assert "sent back meanwhile" in cut.line()


@pytest.mark.parametrize("does, says", [
    (_revised, "was changed meanwhile"), (_given_away, "is not yours any more"),
    (lambda cut: cut.world.op("hal", "goal.cancel", {"goal_id": cut.id}, expected_revision=1), "was cancelled meanwhile")], ids=["changed", "given away", "cancelled"])
def test_what_the_hub_refuses_after_the_look_is_told_too(cut, monkeypatch, does, says):
    """Its report was dropped and its agent told NOTHING, or a bare code. A former holder's is even answered, as late evidence."""
    cut.away()
    assert cut.run("complete") == 1
    cut.back()
    _between(monkeypatch, lambda: does(cut))
    cut.look()
    line = cut.line()
    assert "NOT made" in line and says in line and cut.waits() == [] and cut.goal()["state"] != "reported" and cut.line() == ""


@pytest.mark.parametrize("ends", ["sent", "let go"])
def test_one_typed_while_the_older_one_is_looked_at_stays(cut, monkeypatch, ends):
    """WHERE NOTHING HOLDS THE TWO APART, as on Windows, the row does: the newer one was sent under the older's id, or went with it."""
    cut.away()
    assert cut.run("complete", commit=["aaaaaa1"]) == 1
    cut.back()
    newer = {"goal_id": cut.id, "revision": 1, "evidence": [{"id": "bbbbbb2", "kind": "commit", "sha": "bbbbbb2"}]}
    if ends == "sent":
        _between(monkeypatch, lambda: kept_reports.keep(cut.profile, "goal.complete", newer))
    else:
        real = kept_reports.judged

        def judged(*args):
            monkeypatch.setattr(kept_reports, "judged", real)
            kept_reports.keep(cut.profile, "goal.complete", newer)
            return kept_reports.LATER
        monkeypatch.setattr(kept_reports, "judged", judged)
    kept_reports.make(cut.profile, back=True)
    assert cut.events("goal.complete") == [] and len(cut.waits()) == 1
    cut.look()
    assert [e["op"]["body"]["evidence"][0]["id"] for e in cut.events("goal.complete")] == ["bbbbbb2"]


def test_a_revision_that_is_over_by_what_is_known_here_is_refused_at_once(cut, capsys):
    """This machine had heard of the cancel before the cut: kept, it would only be told hours later that it was not made."""
    goal_delivery.Deliveries(cut.profile.dir).cancel(cut.id)
    cut.away()
    assert cut.run("complete") == 1
    assert "is over by what is known here" in " ".join(capsys.readouterr()) and cut.waits() == []


def test_the_whole_with_parts_open_is_told_what_to_do(cut):
    cut.away()
    assert cut.run("complete") == 1
    cut.world.op("cal", "goal.split", {"goal_id": cut.id, "parts": [
        {"part": p, "objective": p, "acceptance": ["x"], "to": cut.profile.participant_id} for p in "ab"]}, expected_revision=1)
    cut.back()
    cut.look()
    line = cut.line()
    assert ("Report the whole again when they are" in line or "was changed meanwhile" in line) and cut.waits() == []


def test_a_goal_that_the_hub_does_not_know_is_told(cut, monkeypatch):
    cut.away()
    assert cut.run("complete") == 1
    cut.back()

    def unknown(self, goal_id):
        raise hub_client.OpRefused(404, "unknown_goal", "no such goal")
    monkeypatch.setattr(hub_client.HubClient, "goal", unknown)
    cut.look()
    assert "the hub refuses it (unknown_goal)" in cut.line() and cut.waits() == []


def test_progress_on_a_goal_that_was_reported_since_is_not_made(cut):
    """Said from another machine of this participant, or by an older collab: «blocked» would stand over a finished report."""
    cut.away()
    assert cut.run("progress", stage="blocked") == 1
    cut.world.op("cal", "goal.complete", {"goal_id": cut.id, "revision": 1, "evidence": [{"id": SHA, "kind": "commit", "sha": SHA}]})
    before = cut.goal()["stage"]
    cut.back()
    cut.look()
    assert cut.goal()["stage"] == before and cut.events("goal.progress") == [] and "something later was reported" in cut.line()


def test_one_verified_meanwhile_is_told_that_it_is_over(cut):
    cut.away()
    assert cut.run("complete", commit=["aaaaaa1"]) == 1
    cut.world.op("cal", "goal.complete", {"goal_id": cut.id, "revision": 1, "evidence": [{"id": SHA, "kind": "commit", "sha": SHA}]})
    _verify(cut, "verified")
    cut.back()
    cut.look()
    assert "is verified and over" in cut.line() and cut.goal()["state"] == "verified"


def test_a_goal_its_holder_let_go_is_not_reported(cut):
    cut.away()
    assert cut.run("complete") == 1
    cut.world.op("cal", "goal.release", {"goal_id": cut.id, "revision": 1})
    cut.back()
    cut.look()
    assert "is not yours any more" in cut.line() and cut.goal()["late_results"] == 0


def test_its_line_waits_longer_than_a_day_and_none_is_lost_among_many(cut, monkeypatch):
    """An agent back after a weekend; and more of them than the questions that are kept."""
    row = {"goal_id": "g_0", "kind": "goal.complete", "body": {"revision": 1}, "at": 1.0}
    for n in range(followup_notices.KEPT + 60):
        followup_notices.report_not_made(cut.profile, {**row, "goal_id": f"g_{n}"}, "cancelled", None, "")
    real = time.time
    monkeypatch.setattr(followup_notices, "time", SimpleNamespace(time=lambda: real() + 3 * 86_400))
    inbox = Inbox(cut.profile.dir)
    assert followup_notices.note(cut.profile, inbox) is True
    said = {cut.line().split("goal ")[1].split(" ")[0] for _ in range(followup_notices.KEPT + 60)}
    assert len(said) == followup_notices.KEPT + 60 and cut.line() == ""


def test_after_two_months_it_is_made_and_says_at_least_how_old_it_is(cut):
    """The hub believes no wait over thirty days. The report was dropped for it, with «the hub refuses it», which the hub had never seen."""
    cut.away()
    assert cut.run("complete") == 1
    _aged(cut, 61 * 86_400)
    cut.back()
    cut.look()
    report = cut.goal()["report"]
    assert report["held_s"] == 30 * 86_400 and report["held_least"] is True and cut.line() == ""


def test_one_that_cannot_be_read_does_not_hold_up_the_others(cut):
    cut.away()
    assert cut.run("complete") == 1
    with cut.box._db() as db:
        db.execute("INSERT INTO kept_reports (goal_id, kind, body, kept, at) VALUES ('g_bad','goal.complete','{','{}',1)")
    assert [w["goal_id"] for w in cut.waits()] == [cut.id]
    cut.back()
    cut.look()
    assert cut.goal()["state"] == "reported"


def test_whoever_was_removed_from_the_session_reads_that_it_cannot_be_made(cut):
    """`collab status` went on saying that it is sent when the hub answers. A hub that answers so may take a new token: it stays."""
    cut.away()
    assert cut.run("complete") == 1
    cut.world.store.revoke(cut.profile.participant_id)
    cut.back()
    kept_reports.make(cut.profile, back=True)
    (waits,) = cut.waits()
    assert "it cannot be now" in kept_reports.line(waits) and "removed from the session" in kept_reports.line(waits)


def test_a_hub_that_asks_to_wait_is_not_asked_before(cut, monkeypatch):
    cut.away()
    assert cut.run("complete") == 1
    cut.back()
    asked, real = [], hub_client.HubClient.goal
    monkeypatch.setattr(hub_client.HubClient, "goal", lambda self, goal: asked.append(1) or real(self, goal))
    real_op = hub_client.HubClient.submit_op

    def later(self, op):
        raise hub_client.OpDeferred(60)
    monkeypatch.setattr(hub_client.HubClient, "submit_op", later)
    now = time.time()
    kept_reports.make(cut.profile, back=True, now=now)
    kept_reports.make(cut.profile, back=True, now=now + 30)
    assert len(asked) == 1
    monkeypatch.setattr(hub_client.HubClient, "submit_op", real_op)
    assert kept_reports.make(cut.profile, now=now + 61) == 1 and cut.goal()["state"] == "reported"


def test_while_the_hub_is_away_it_is_not_asked_at_every_look(cut):
    cut.away()
    assert cut.run("complete") == 1
    _aged(cut, 600)
    kept_reports.make(cut.profile, back=True)
    with cut.box._db() as db:
        (next_at,) = db.execute("SELECT next_at FROM kept_reports").fetchone()
    assert 50 < next_at - time.time() <= kept_reports.PAUSE
    cut.back()
    assert kept_reports.make(cut.profile) == 0 and cut.events("goal.complete") == []
    assert kept_reports.make(cut.profile, now=next_at + 1) == 1


def test_its_agent_can_take_it_back(cut, capsys):
    """The work is not done after all. Progress does not take a finished report's place, so this is the one way."""
    take = SimpleNamespace(goal_action="complete", goal_id=cut.id, take_back=True, json=False)
    assert goal_cli.run(take, cut.profile) == 1
    cut.away()
    assert cut.run("complete") == 1
    assert goal_cli.run(take, cut.profile) == 0 and "never sent" in capsys.readouterr().out
    cut.back()
    cut.look()
    assert cut.waits() == [] and cut.goal()["state"] == "active"


@pytest.mark.parametrize("arrived", [True, False])
def test_a_try_that_ended_with_its_listener_may_have_been_made(cut, monkeypatch, capsys, arrived):
    """THE LISTENER IS KILLED while it sends: nothing of its own runs after that. Its agent read «never sent» of a report that was there."""
    cut.away()
    assert cut.run("complete") == 1
    cut.back()
    real, settled = hub_client.HubClient.submit_op, operations.Outbox.unanswered

    class Killed(BaseException):
        pass

    def killed(self, op):
        if arrived:
            real(self, op)
        raise Killed
    monkeypatch.setattr(hub_client.HubClient, "submit_op", killed)
    monkeypatch.setattr(operations.Outbox, "unanswered", lambda *a, **kw: None)
    with pytest.raises(Killed):
        kept_reports.make(cut.profile, back=True)
    monkeypatch.setattr(hub_client.HubClient, "submit_op", real)
    monkeypatch.setattr(operations.Outbox, "unanswered", settled)
    assert "sent with no answer" in kept_reports.line(cut.waits()[0])
    if arrived:
        take = SimpleNamespace(goal_action="complete", goal_id=cut.id, take_back=True, json=False)
        capsys.readouterr()
        assert goal_cli.run(take, cut.profile) == 0
        assert "MAY HAVE BEEN MADE" in capsys.readouterr().out and cut.goal()["state"] == "reported"
        return
    cut.world.op("hal", "goal.cancel", {"goal_id": cut.id}, expected_revision=1)
    with cut.box._db() as db:
        db.execute("UPDATE ops SET lease_until=0")          # twenty seconds on
    cut.look()
    line = cut.line()
    assert "may have been made" in line and "was cancelled meanwhile" in line and "was NOT made" not in line


def test_a_try_that_left_nothing_is_not_said_to_have_been_sent(cut, monkeypatch):
    cut.away()
    assert cut.run("complete") == 1
    cut.back()
    mend = _no_answer(monkeypatch, False)
    cut.look()
    mend()
    assert cut.waits()[0]["sent"] is False


def test_the_first_word_is_the_same_where_only_the_report_got_no_answer(cut, monkeypatch, capsys):
    _no_answer(monkeypatch, True)
    assert cut.run("complete") == 1
    said = " ".join(capsys.readouterr())
    assert "KEPT, not known to be reported" in said and "may not know of it yet" in said
    assert "sent with no answer" in kept_reports.line(cut.waits()[0])


def test_a_turn_that_verifies_is_given_how_old_the_report_is():
    from collab.client import turn
    from collab.client.turn import Case
    import inspect
    found = SimpleNamespace(subject="g_1", condition="report_unverified", evidence_revision=3)
    goal = {"revision": 1, "state": "reported", "objective": "o", "report": {"evidence": [], "held_s": 660}}
    fields = {name: () for name in inspect.signature(Case).parameters} | {"goal": goal, "finding": found, "why": ""}
    assert turn._said(SimpleNamespace(**fields))["report_waited_s"] == 660


_OURS = {"state": "active", "revision": 1, "holder": "me", "assignment": {"state": "active"}, "report": None, "sent_back": None}
_SAID = {"by": "me", "evidence": [{"id": SHA}]}


@pytest.mark.parametrize("kind, goal, becomes", [
    ("goal.complete", {}, ""), ("goal.progress", {}, ""),
    ("goal.complete", {"state": "reported", "report": _SAID}, "there"), ("goal.complete", {"state": "verified", "report": _SAID}, "there"),
    ("goal.complete", {"state": "reported", "report": {**_SAID, "evidence": [{"id": "other"}]}}, ""),
    ("goal.complete", {"state": "verified", "report": {**_SAID, "by": "ann"}}, "verified"),
    ("goal.complete", {"state": "cancelled", "revision": 2}, "cancelled"), ("goal.complete", {"revision": 2}, "changed"),
    ("goal.complete", {"revision": 2, "state": "reported", "report": _SAID}, "changed"),
    ("goal.complete", {"holder": "ann", "revision": 2}, "not_yours"), ("goal.complete", {"assignment": {"state": "released"}}, "not_yours"),
    ("goal.complete", {"sent_back": {"times": 1}}, ""), ("goal.complete", {"sent_back": {"times": 2}}, "sent_back"),
    ("goal.progress", {"state": "reported"}, "later")])
def test_what_the_look_says(kind, goal, becomes):
    """BY ITSELF, without the hub that would refuse most of these too: the look is what saves a report that nobody should have to refuse."""
    row = {"kind": kind, "body": {"goal_id": "g_1", "revision": 1, "evidence": [{"id": SHA}]}, "rejected": 1}
    assert kept_reports.judged(row, {**_OURS, **goal}, "me") == becomes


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
