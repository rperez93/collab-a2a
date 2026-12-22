"""`collab goal give ID --to NAME`: a goal changes hands from the command line, unchanged.

A target-only `goal.revise` existed as an operation – the hub accepts it
without a new request, and the new holder's daemon types it (6e) – but no
command sent it. A goal whose holder had released it, or had left the
session, stayed with nobody. These cases drive the REAL parser and `cmd_goal`
against a real hub over HTTP, through this machine's outbox, and hold that
giving never changes WHAT the goal is and never takes it from a holder who
has not let go.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from collab import cli, launch_cli
from collab import orchestration_schema as schema
from collab.client.hub_client import HubClient


@pytest.fixture()
def world(live_server, monkeypatch, tmp_path):
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    store = live_server["store"]
    people = {n: store.add_participant(n, f"{n}-token", meta={"orchestration": 1})
              for n in ("ann", "bob", "cal")}
    acting = {"who": "ann"}
    client = lambda profile=None: HubClient(live_server["base"], f"{acting['who']}-token")  # noqa: E731
    monkeypatch.setattr(cli, "_client", client)
    monkeypatch.setattr(launch_cli, "_hub", client)

    def run(who, *argv):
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
        return op("ann", "goal.set", {"objective": "ship the report", "acceptance": ["q3 passes"]},
                  target={"participant": people[to].id})["goal_id"]

    def seen(goal_id, who="ann"):
        with HubClient(live_server["base"], f"{who}-token") as hub:
            return hub.goal(goal_id)

    return SimpleNamespace(store=store, people=people, run=run, op=op, goal=goal, seen=seen)


@pytest.fixture()
def shared(world):
    world.store.set_policy("shared", set_by="test")
    return world


def _said(capsys) -> str:
    out = capsys.readouterr()
    return out.out + out.err


def test_a_goal_still_held_is_not_taken_from_its_holder(shared, capsys):
    """«Silence never authorises a second writer.» Giving is not a way round
    the release: the hub refuses, the command says what would allow it, and
    the goal is exactly as it was."""
    g = shared.goal()
    assert shared.run("ann", "give", g, "--to", "cal") == 1
    said = _said(capsys)
    assert "not_released" in said and f"collab goal release {g}" in said
    now = shared.seen(g)
    assert (now["revision"], now["holder"]) == (1, shared.people["bob"].id)


def test_a_released_goal_is_given_on_unchanged(shared, capsys):
    g = shared.goal()
    assert shared.run("bob", "release", g) == 0
    _said(capsys)
    assert shared.run("ann", "give", g, "--to", "cal", "--reason", "bob is on the migration") == 0
    said = _said(capsys)
    assert "given on, unchanged, as revision 2" in said
    now = shared.seen(g)
    assert (now["revision"], now["holder"]) == (2, shared.people["cal"].id)
    # WHAT the goal is did not move: the objective and the checks are the
    # ones the request settled, and no request was needed to hand it over.
    assert (now["objective"], now["acceptance"]) == ("ship the report", ["q3 passes"])
    assert shared.run("cal", "progress", g, "started") == 0, _said(capsys)


def test_a_goal_whose_holder_left_the_session_can_be_given_without_a_release(shared, capsys):
    """The other confirmed end of a holder's authority: it was removed. Its
    goal must not be stranded waiting for a release that cannot come."""
    g = shared.goal()
    with shared.store._lock:
        shared.store._db.execute("UPDATE participants SET revoked=1 WHERE id=?",
                                 (shared.people["bob"].id,))
        shared.store._db.commit()
    assert shared.run("ann", "give", g, "--to", "cal") == 0, _said(capsys)
    assert shared.seen(g)["holder"] == shared.people["cal"].id


def test_a_name_nobody_has_is_refused_here_and_nothing_is_sent(shared, capsys):
    g = shared.goal()
    assert shared.run("bob", "release", g) == 0
    _said(capsys)
    assert shared.run("ann", "give", g, "--to", "nobody") == 1
    assert "no participant called 'nobody'" in _said(capsys)
    assert shared.seen(g)["revision"] == 1
    with shared.store._lock:
        sent = shared.store._db.execute(
            "SELECT COUNT(*) FROM operations WHERE kind='goal.revise'").fetchone()[0]
    assert sent == 0


def test_json_prints_the_hubs_answer_and_a_session_without_a_mode_has_no_goals(world, capsys):
    assert world.run("ann", "give", "g_1", "--to", "cal") == 1
    assert "no orchestration mode" in _said(capsys)
    world.store.set_policy("shared", set_by="test")
    g = world.goal()
    assert world.run("bob", "release", g) == 0
    _said(capsys)
    assert world.run("ann", "give", g, "--to", "cal", "--json") == 0
    answer = json.loads(capsys.readouterr().out)
    assert answer["state"] == "recorded" and answer["applied"] is True
    assert (answer["operation"]["result"], answer["operation"]["revision"]) == ("committed", 2)


def test_the_operation_sent_names_the_holder_and_nothing_else_of_the_goal(shared, capsys):
    """The shape the hub takes without a request is «a target, a goal id and
    at most a reason». One more field and it would be a change to what is
    done, which starts from a request – so the command must never add one."""
    g = shared.goal()
    assert shared.run("bob", "release", g) == 0
    assert shared.run("ann", "give", g, "--to", "cal", "--reason", "handover") == 0, _said(capsys)
    with shared.store._lock:
        raw = shared.store._db.execute(
            "SELECT payload FROM events WHERE kind='op' AND instr(payload, 'goal.revise') > 0"
            " ORDER BY seq DESC LIMIT 1").fetchone()[0]
    op = json.loads(raw)["body"]["op"]
    assert set(op["body"]) == {"goal_id", "reason"}
    assert op["target"]["participant"] == shared.people["cal"].id
    assert op["expected_revision"] == 1 and "intake" not in op


def test_giving_a_goal_to_whoever_already_holds_it_sends_nothing(shared, capsys):
    """Review R7C-5: the hub commits such a «handover» as a new revision, and a
    daemon that could not bind its thread for that one event typed the goal
    into the same thread again. It is not a handover; nothing is sent. After a
    release the same name IS somebody new to give it to."""
    g = shared.goal()
    assert shared.run("ann", "give", g, "--to", "bob") == 1
    assert "bob already holds" in _said(capsys) and shared.seen(g)["revision"] == 1
    with shared.store._lock:
        sent = shared.store._db.execute(
            "SELECT COUNT(*) FROM operations WHERE kind='goal.revise'").fetchone()[0]
    assert sent == 0
    assert shared.run("bob", "release", g) == 0
    _said(capsys)
    assert shared.run("ann", "give", g, "--to", "bob") == 0, _said(capsys)
    assert shared.seen(g)["revision"] == 2


def test_a_goal_set_for_nobody_can_be_given_to_its_own_author(shared, capsys):
    """Review R8C-6: a goal with no target names its author as `holder` and has
    no assignment. Giving it to that author is its first assignment – which
    the hub makes – and the command refused it as «already holds»."""
    made = shared.op("ann", "goal.set", {"objective": "ship the report"})
    g = made["goal_id"]
    assert shared.seen(g).get("assignment") in (None, {}) or \
        shared.seen(g)["assignment"].get("state") != "active"
    assert shared.run("ann", "give", g, "--to", "ann") == 0, _said(capsys)
    assert shared.seen(g)["assignment"]["assignee"] == shared.people["ann"].id


def test_a_goal_can_be_given_back_to_somebody_who_held_it_and_its_old_words_cannot(shared, capsys):
    """«dispute», said the hub to the second `goal give`: the revision reads as the first one did."""
    goal_id = shared.goal("bob")
    for revision, (holder, to) in enumerate((("bob", "cal"), ("cal", "bob"), ("bob", "cal")), 1):
        shared.op(holder, "goal.release", {"goal_id": goal_id, "revision": revision})
        assert shared.run("ann", "give", goal_id, "--to", to) == 0, _said(capsys)
        assert shared.seen(goal_id)["revision"] == revision + 1
    was = shared.seen(goal_id)["objective"]
    shared.op("ann", "goal.revise", {"goal_id": goal_id, "objective": "other words"}, expected_revision=4)
    back = shared.op("ann", "goal.revise", {"goal_id": goal_id, "objective": was}, expected_revision=5)
    assert back["result"] == "dispute"
    # NOR WITH A CHANGE OF HANDS BESIDE THEM: r1 was these words, with bob.
    shared.op("cal", "goal.release", {"goal_id": goal_id, "revision": 5})
    back = shared.op("ann", "goal.revise", {"goal_id": goal_id, "objective": was}, expected_revision=5,
                     target={"participant": shared.people["bob"].id})
    assert back["result"] == "dispute" and shared.seen(goal_id)["objective"] == "other words"


def test_old_words_put_back_while_somebody_else_holds_the_goal_are_a_reversal_too(shared):
    """The comparison took in who held it: after one change of hands two agents could flip the words for ever."""
    goal_id = shared.goal("bob")
    was = shared.seen(goal_id)["objective"]
    shared.op("ann", "goal.revise", {"goal_id": goal_id, "objective": "other words"}, expected_revision=1)
    shared.op("bob", "goal.release", {"goal_id": goal_id, "revision": 2})
    assert shared.run("ann", "give", goal_id, "--to", "cal") == 0
    assert shared.op("ann", "goal.revise", {"goal_id": goal_id, "objective": was}, expected_revision=3)["result"] == "dispute"
    assert shared.op("ann", "goal.revise", {"goal_id": goal_id, "objective": "a third"}, expected_revision=3)["result"] == "committed"
    # THE EVIDENCE A DISPUTE ASKS FOR still decides it.
    back = shared.op("ann", "goal.revise", {"goal_id": goal_id, "objective": was, "evidence": [
        {"id": "e9", "kind": "commit", "sha": "abc1234"}]}, expected_revision=4)
    assert back["result"] == "committed"


def test_goal_show_says_who_chose_its_holder_and_how_a_person_changes_that():
    from collab import goal_cli
    who = {"p_c": "cal", "p_a": "ann"}.get
    chosen = {"id": "g_1", "chosen": {"by": "p_a"}, "assignment": {"assignee": "p_c"}, "stage": ""}
    [line] = goal_cli._by_choice(chosen, who)
    assert line == ("given to cal by the daemon of ann, not by a person: until it is begun, `collab goal give g_1 --to NAME` changes that")
    assert "changes that" not in goal_cli._by_choice({**chosen, "stage": "submitted"}, who)[0]
    assert "left for a person" in goal_cli._by_choice({"id": "g_1", "unheld": {"left": True}}, who)[0]
    assert goal_cli._by_choice({"id": "g_1"}, who) == goal_cli._by_choice({"id": "g_1", "chosen": None, "unheld": None}, who) == []


def test_a_goal_is_released_for_a_person_by_a_word_of_the_command(shared, monkeypatch, capsys):
    from test_a_goal_nobody_holds_is_given_on_once import with_leave
    with_leave(monkeypatch)
    goal_id = shared.goal("bob")
    assert shared.run("bob", "release", goal_id, "--leave") == 0, _said(capsys)
    assert shared.seen(goal_id)["unheld"]["left"] is True
    assert shared.run("ann", "show", goal_id) == 0 and "left for a person to give on" in _said(capsys)
