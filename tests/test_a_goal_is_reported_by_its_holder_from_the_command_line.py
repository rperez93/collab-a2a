"""A goal's holder reports on it from the command line, and the loop closes (S2.11).

`goal.progress`, `goal.complete` and `goal.release` existed only as
operations, so a goal typed into an agent's thread could never be reported
from the command line, and therefore never verified. These tests drive the
REAL parser (`cli.build_parser`) and the real `cmd_goal` against a real hub
over HTTP, through this machine's outbox, and hold:

* a participant who never held the goal is refused before anything is sent;
* progress to every stage the contract names is recorded;
* complete is a REPORT, and another participant's `goal verify` then closes it;
* a pull request URL is recorded as its number, and the command says so;
* release, then complete, is «kept as evidence», never «reported»;
* a report while the session is paused still counts, and says who paused it;
* every one of the three is refused in a session with no orchestration mode;
* `--json` prints the hub's answer, and the exit codes match `goal verify`.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from collab import cli, launch_cli
from collab import orchestration_schema as schema
from collab.client.hub_client import HubClient
from collab.goal_cli import STAGES


@pytest.fixture()
def world(live_server, monkeypatch, tmp_path):
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    store = live_server["store"]
    people = {n: store.add_participant(n, f"{n}-token", meta={"orchestration": 1})
              for n in ("ann", "bob", "cal")}
    acting = {"who": "bob"}
    client = lambda profile=None: HubClient(live_server["base"], f"{acting['who']}-token")  # noqa: E731
    monkeypatch.setattr(cli, "_client", client)
    monkeypatch.setattr(launch_cli, "_hub", client)

    def run(who, *argv):
        """`collab goal …` as `who`, through the real parser and cmd_goal."""
        acting["who"] = who
        profile = SimpleNamespace(name=who, participant_id=people[who].id, session_id="s_test",
                                  dir=tmp_path / who, orchestration=None)
        profile.dir.mkdir(exist_ok=True)
        monkeypatch.setattr(cli, "_require_own_profile", lambda args: profile)
        args = cli.build_parser().parse_args(["goal", *argv])
        return args.func(args)

    def op(who, kind, body, **extra):
        with HubClient(live_server["base"], f"{who}-token") as hub:
            return hub.submit_op({"op_id": schema.new_op_id(), "kind": kind,
                                  "session": "s_test", "body": body, **extra})["operation"]

    def goal(to="bob"):
        return op("ann", "goal.set", {"objective": "ship the report"},
                  target={"participant": people[to].id})["goal_id"]

    def row(goal_id):
        with store._lock:
            return dict(store._db.execute("SELECT * FROM goals WHERE goal_id=?",
                                          (goal_id,)).fetchone())

    return SimpleNamespace(store=store, people=people, run=run, op=op, goal=goal, row=row)


@pytest.fixture()
def shared(world):
    world.store.set_policy("shared", set_by="test")
    return world


def _said(capsys) -> str:
    out = capsys.readouterr()
    return out.out + out.err


def test_every_stage_the_contract_names_is_one_the_command_takes():
    for stage in STAGES:
        schema.validate({"op_id": schema.new_op_id(), "kind": "goal.progress", "session": "s",
                         "body": {"goal_id": "g_1", "revision": 1, "stage": stage}})


def test_somebody_who_never_held_the_goal_is_refused_before_anything_is_sent(shared, capsys):
    g = shared.goal()
    for argv in (("progress", g, "working"), ("complete", g, "--pr", "4"), ("release", g)):
        assert shared.run("cal", *argv) == 1
        said = _said(capsys)
        assert "you do not hold" in said and f"collab goal show {g}" in said
    assert shared.row(g)["stage"] == "" and shared.row(g)["state"] == "active"


def test_progress_to_every_stage_is_recorded(shared, capsys):
    g = shared.goal()
    for stage in ("started", "working", "blocked", "working"):
        assert shared.run("bob", "progress", g, stage, "--note", "on it") == 0
        assert f"{stage} noted" in _said(capsys)
        assert shared.row(g)["stage"] == stage
    for ending in ("stopped", "finished_anyway", "uncertain"):
        assert shared.run("bob", "progress", g, ending) == 0, _said(capsys)
        assert shared.row(g)["stage"] == ending


def test_complete_is_a_report_and_another_participant_verifies_it(shared, capsys):
    g = shared.goal()
    assert shared.run("bob", "complete", g, "--pr", "https://github.com/o/r/pull/239",
                      "--commit", "773012b0") == 0
    said = _said(capsys)
    assert "recorded --pr https://github.com/o/r/pull/239 as pr 239" in said
    assert "reported – it counts as done once someone else verifies it" in said
    assert f"collab goal verify {g}" in said
    assert shared.row(g)["state"] == "reported"
    assert shared.run("bob", "verify", g, "--result", "verified") == 1, "not your own report"
    _said(capsys)
    assert shared.run("cal", "verify", g, "--result", "verified") == 0
    assert shared.row(g)["state"] == "verified"


def test_a_report_with_no_evidence_names_what_to_do_instead(shared, capsys):
    g = shared.goal()
    assert shared.run("bob", "complete", g) == 1
    said = _said(capsys)
    assert "--pr NUMBER" in said and f"collab goal progress {g} finished_anyway" in said


def test_release_then_complete_is_kept_as_evidence_not_reported(shared, capsys):
    g = shared.goal()
    assert shared.run("bob", "release", g, "--reason", "out of time") == 0
    assert "released – it is no longer yours" in _said(capsys)
    assert shared.run("bob", "complete", g, "--commit", "abcdef1") == 0
    said = _said(capsys)
    assert "kept as evidence – you no longer hold this goal" in said and "reported" not in said
    assert shared.row(g)["state"] == "active"


def test_a_report_while_paused_counts_and_says_who_paused(shared, capsys):
    g = shared.goal()
    shared.op("cal", "assignments.pause", {"reason": "prod incident"})
    assert shared.run("bob", "progress", g, "blocked") == 0
    said = _said(capsys)
    assert "paused by cal: “prod incident”" in said and "still count" in said


def test_new_work_refused_while_paused_says_who_paused_and_how_to_lift_it(shared, capsys):
    made = shared.op("ann", "intake.create", {"text": "x"})
    ref = {"id": made["intake_id"], "revision": 1}
    shared.op("bob", "intake.claim", {"intake": ref})
    shared.op("bob", "intake.ready", {"intake": ref, "objective": "o", "acceptance": ["a"]})
    shared.op("cal", "assignments.pause", {"reason": "prod incident"})
    assert shared.run("bob", "set", "--intake", ref["id"], "--to", "ann") == 1
    said = _said(capsys)
    assert "paused" in said and "paused by cal: “prod incident”" in said and "collab unpause" in said


def test_every_report_is_refused_in_a_session_with_no_mode(world, capsys):
    for argv in (("progress", "g_1", "working"), ("complete", "g_1", "--pr", "4"),
                 ("release", "g_1")):
        assert world.run("bob", *argv) == 1
        said = _said(capsys)
        assert "no orchestration mode" in said and "collab mode set shared" in said


def test_json_prints_the_hubs_answer_and_the_exit_codes_match_verify(shared, capsys):
    g = shared.goal()
    assert shared.run("bob", "progress", g, "working", "--json") == 0
    answer = json.loads(capsys.readouterr().out)
    assert answer["state"] == "recorded" and answer["operation"]["result"] == "noted"
    assert shared.run("cal", "progress", g, "working", "--json") == 1
    refused = json.loads(capsys.readouterr().out)
    assert refused["state"] == "refused" and "you do not hold" in refused["detail"]
    assert shared.run("cal", "verify", g, "--result", "verified", "--json") == 1
    assert json.loads(capsys.readouterr().out)["code"] == "nothing_reported"


def test_the_parser_still_takes_no_objective():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["goal", "set", "--objective", "anything"])
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["goal", "progress", "g_1", "nearly"])


def test_a_spent_budget_is_said_by_the_report_and_by_show(shared, capsys, monkeypatch):
    """Past its budget a report is applied but not logged: never plain success."""
    from collab.server import report_budget
    monkeypatch.setattr(report_budget, "BLOCKED_PER_SUBJECT", 1)
    g = shared.goal()
    assert shared.run("bob", "progress", g, "blocked") == 0
    _said(capsys)
    assert shared.run("bob", "progress", g, "blocked") == 0
    said = _said(capsys)
    assert "applied, not written to the log: 1 blocked reports already recorded" in said
    assert shared.run("ann", "show", g) == 0
    assert "applied, not written to the log: 1 blocked reports" in _said(capsys)



def test_a_cancel_that_was_kept_aside_is_not_a_success(shared, capsys, monkeypatch):
    """Review C16: a cancel answered `conflict` — the goal was revised between
    the command's read and its cancel — was printed in green with exit 0, so
    `collab goal cancel X && …` went on as though X were cancelled."""
    from collab import goal_cli
    g = shared.goal()
    real = goal_cli._op

    def stale(kind, body, **extra):
        if kind == "goal.cancel":
            shared.op("ann", "goal.revise", {"goal_id": g, "objective": "moved"}, expected_revision=1)
        return real(kind, body, **extra)
    monkeypatch.setattr(goal_cli, "_op", stale)
    assert shared.run("ann", "cancel", g) == 1
    out = capsys.readouterr()
    assert "not applied" in out.err and "kept aside" in out.err and out.out == ""
    assert shared.row(g)["state"] == "active"
    assert shared.run("cal", "cancel", g, "--json") == 0
    said = json.loads(capsys.readouterr().out)
    assert said["applied"] is True and said["operation"]["result"] == "cancelled"


def test_show_with_no_hub_does_not_say_nothing_was_sent(shared, capsys, monkeypatch):
    from collab.client.hub_client import HubClient
    monkeypatch.setattr(cli, "_client", lambda profile: HubClient("http://127.0.0.1:9", "x"))
    assert shared.run("bob", "show", "g_1") == 1
    err = capsys.readouterr().err
    assert "no answer from the hub" in err and "nothing was sent" not in err



def test_an_id_still_queued_with_other_content_is_refused_not_raised(shared, capsys, monkeypatch):
    from collab.client import operations
    g = shared.goal()

    def reused(self, op):
        raise operations.OpIdReused(op["op_id"])
    monkeypatch.setattr(operations.Outbox, "enqueue", reused)
    assert shared.run("bob", "progress", g, "working") == 1
    assert "not sent" in capsys.readouterr().err


def test_goal_show_says_what_is_known_of_delivery_and_outcome_and_no_more(shared, capsys):
    """`collab goal show` draws each fact from its own event. Before a report,
    «reported» must read as not yet; after the holder reports it, it names who,
    and «verified» still does not appear as done – a report is not a
    verification. Nothing was typed into any thread here, so the delivery
    facts say «not reported» rather than being left out."""
    goal = shared.goal()
    assert shared.run("bob", "show", goal) == 0
    before = capsys.readouterr().out
    assert "committed by hub #" in before
    assert "not reported" in before, "an unobserved delivery fact is said, not omitted"
    assert "reported by" not in before and "verified by" not in before
    assert shared.run("bob", "complete", goal, "--commit", "a" * 40) == 0
    capsys.readouterr()
    assert shared.run("cal", "show", goal) == 0
    after = capsys.readouterr().out
    assert "reported by bob" in after and "verified by" not in after
