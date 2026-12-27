"""A disagreement is opened, seen, decided and reopened from the command line (R3.5).

The hub had `dispute.open`, `decision.record` and `decision.reopen`, and the
dashboard told somebody that a dispute was theirs to decide; no command could
do any of it. These drive the REAL parser and command against a real hub over
HTTP, through this machine's outbox. Which participant decides is asked of the
hub's own list, never worked out here.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from collab import cli, launch_cli
from collab import orchestration_schema as schema
from collab.client.hub_client import HubClient
from collab.client.inbox import Inbox
from collab.decision_cli import EVIDENCE_KINDS, NEXT, _list
from collab.protocol import Envelope

THREAD = "where do refunds live"
PEOPLE = ("ann", "bob", "cal", "dan")
ASK = ("--question", "where do refunds live?", "--option", "move them", "--option", "keep them")


class World:
    def __init__(self, server, monkeypatch, tmp_path):
        self.base, self.store, self.tmp, self.patch = server["base"], server["store"], tmp_path, monkeypatch
        self.people, self.who = {}, "ann"
        for name in PEOPLE:
            joined = httpx.post(f"{self.base}/ext/collab/v1/join", json={
                "protocol_major": 2, "version": "2.0.0", "invite": server["invite"], "name": name,
                "hello": {"machine_id": "m_00000000000000aa", "orchestration": 1}})
            assert joined.status_code == 200, joined.text
            self.people[name] = joined.json()
        hub = lambda profile=None: HubClient(self.base, self.people[self.who]["token"])  # noqa: E731
        monkeypatch.setattr(cli, "_client", hub)
        monkeypatch.setattr(launch_cli, "_hub", hub)

    def profile(self, who):
        found = SimpleNamespace(name=who, participant_id=self.people[who]["id"], session_id="s_test",
                                dir=self.tmp / who, orchestration=None)
        found.dir.mkdir(exist_ok=True)
        return found

    def run(self, who, *argv):
        self.who = who
        self.patch.setattr(cli, "_require_own_profile", lambda args: self.profile(who))
        args = cli.build_parser().parse_args(list(argv))
        return args.func(args)

    def post(self, who, path, body):
        r = httpx.post(f"{self.base}/ext/collab/v1{path}", json=body, headers={
            "Collab-Protocol-Major": "2", "Collab-Version": "2.0.0",
            "Authorization": f"Bearer {self.people[who]['token']}"})
        assert r.status_code == 200, r.text

    def say(self, who, text, thread=THREAD, **extra):
        self.post(who, "/messages", {"text": text, "thread": thread, **extra})
        with self.store._lock:
            return self.store._db.execute("SELECT MAX(seq) FROM events").fetchone()[0]

    def rows(self, who):
        with HubClient(self.base, self.people[who]["token"]) as hub:
            return hub.disputes()

    def op(self, who, kind, body, **extra):
        with HubClient(self.base, self.people[who]["token"]) as hub:
            return hub.submit_op({"op_id": schema.new_op_id(), "kind": kind, "session": "s_test",
                                  "body": body, **extra})["operation"]

    def judge(self, dispute):
        return next(n for n in PEOPLE for row in self.rows(n) if row["id"] == dispute and row["yours"])

    def ops(self, kind):
        with self.store._lock:
            found = [json.loads(r[0]) for r in self.store._db.execute("SELECT payload FROM events ORDER BY seq")]
        ops = [(p.get("body") or {}).get("op") or {} for p in found]
        return [op for op in ops if op.get("kind") == kind]


@pytest.fixture()
def without_a_mode(live_server, monkeypatch, tmp_path):
    return World(live_server, monkeypatch, tmp_path)


@pytest.fixture()
def world(live_server, monkeypatch, tmp_path):
    live_server["store"].set_policy("shared", set_by="test")
    for limiter in live_server["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    return World(live_server, monkeypatch, tmp_path)


@pytest.fixture()
def said(capsys):
    def read():
        out = capsys.readouterr()
        return out.out + out.err
    return read


@pytest.fixture()
def disputed(world, said):
    """A thread ann and bob went round in, and ann's dispute over it."""
    world.say("ann", "move refunds")
    world.seq = world.say("bob", "keep refunds")
    assert world.run("ann", "dispute", "open", "--thread", THREAD, "--seq", str(world.seq), *ASK) == 0
    world.dispute = world.rows("ann")[0]["id"]
    assert world.dispute in (told := said()) and "ann" in told and "bob" in told
    return world


def test_a_dispute_is_opened_seen_decided_and_reopened(disputed, said):
    w, d = disputed, disputed.dispute
    judge = w.judge(d)
    assert judge in ("cal", "dan")

    assert w.run("ann", "dispute", "list") == 0
    seen = said()
    assert f"{judge} decides" in seen and "YOURS" not in seen and "collab decide" not in seen
    assert w.run(judge, "dispute") == 0
    seen = said()
    for part in ("YOURS TO DECIDE", THREAD, "where do refunds live?", "- move them", "- keep them",
                 f"collab decide {d} --revision 1"):
        assert part in seen, seen

    assert w.run(judge, "decide", d, "--choose", "keep them", "--reason", "the move breaks billing",
                 "--evidence", "test:run_93", "pr:https://github.com/o/r/pull/239", "--dissent", "ann",
                 "--next-owner", "bob", "--verify", "refund suite passes") == 0
    assert "decided (revision 1)" in said()
    body = w.ops("decision.record")[-1]["body"]
    assert body["evidence"] == [{"id": "run_93", "kind": "test"}, {"id": "239", "kind": "pr"}]
    assert body["dissent"] == [w.people["ann"]["id"]] and body["next_owner"] == w.people["bob"]["id"]
    assert (body["chosen"], body["rationale"], body["verify"]) == (
        "keep them", "the move breaks billing", "refund suite passes")
    assert w.rows("ann") == []

    # Reopened by somebody who has to be told nothing: the revision is found.
    assert w.run("ann", "dispute", "reopen", d, "--reason", "it was fixed", "--evidence", "commit:3FA9C1D") == 0
    assert "open again as revision 2" in said()
    assert w.run(w.judge(d), "decide", d, "--choose", "move them", "--reason", "fixed") == 0
    assert "decided (revision 2)" in said()
    assert w.run("bob", "dispute", "reopen", d, "--reason", "again", "--evidence", "event:12") == 0
    assert "revision 3" in said()


def test_one_reopened_and_left_to_expire_can_be_reopened_again(disputed, said):
    """It stands at the revision before, so the highest revision on record is
    the wrong one, and every reopening after it was refused as stale."""
    from collab.server import thread_disputes
    w, d = disputed, disputed.dispute
    assert w.run(w.judge(d), "decide", d, "--choose", "keep them", "--reason", "r") == 0
    assert w.run("ann", "dispute", "reopen", d, "--reason", "r", "--evidence", "test:a") == 0
    with w.store._lock:
        w.store._db.execute("UPDATE disputes SET opened_at = 0")
        assert thread_disputes.end(w.store._db, d, 1e9) is True
        w.store._db.commit()
    said()
    assert w.run("ann", "dispute", "reopen", d, "--reason", "r", "--evidence", "test:b") == 0, said()
    assert "open again as revision 2" in said()


def test_a_goals_dispute_shows_both_sides_and_its_decision_leaves_the_goal_alone(world, said, monkeypatch):
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    goal = world.op("ann", "goal.set", {"objective": "ship version A"})["goal_id"]
    world.op("bob", "goal.revise", {"goal_id": goal, "objective": "ship version B"}, expected_revision=1)
    back = world.op("ann", "goal.revise", {"goal_id": goal, "objective": "ship version A",
                                           "reason": "B is slower"}, expected_revision=2)
    assert back["result"] == "dispute", back
    d = back["proposal_id"]
    judge = world.judge(d)
    assert world.run(judge, "dispute", "list") == 0
    seen = said()
    for part in (f"goal {goal}", "the goal is: ship version B", "instead: ship version A", "because: B is slower"):
        assert part in seen, seen
    assert world.run(judge, "decide", d, "--choose", "version A", "--reason", "measured") == 0
    assert f"{goal} is unchanged until somebody carries it out" in said()
    with HubClient(world.base, world.people["ann"]["token"]) as hub:
        assert hub.goal(goal)["objective"] == "ship version B"
    # Filed under its GOAL in the record, and still found by its own id.
    assert world.run("bob", "dispute", "reopen", d, "--reason", "r", "--evidence", "review:rv_1") == 0, said()


def test_every_refusal_says_its_code_and_what_to_do(disputed, said):
    w, d = disputed, disputed.dispute
    judge = w.judge(d)

    def refused(code, who, *argv):
        assert w.run(who, *argv) == 1
        told = said()
        assert f"{code}:" in told and NEXT[code].format(dispute=d) in told, told

    decide = ("--choose", "x", "--reason", "y")
    refused("not_selected", "bob", "decide", d, *decide)
    refused("stale_revision", judge, "decide", d, "--revision", "2", *decide)
    refused("unknown_dispute", "bob", "decide", "d_none", *decide)
    refused("not_decided", "bob", "dispute", "reopen", d, "--reason", "r", "--evidence", "test:a")
    refused("unknown_message", "bob", "dispute", "open", "--thread", "another", "--seq", str(w.seq), *ASK)
    alone = w.say("ann", "only me", thread="alone")
    refused("not_a_debate", "bob", "dispute", "open", "--thread", "alone", "--seq", str(alone), *ASK)
    direct = w.say("ann", "between us", thread="direct", to="bob")
    refused("no_neutral", "ann", "dispute", "open", "--thread", "direct", "--seq", str(direct), *ASK)
    w.post("ann", "/rooms", {"name": "secret", "private": True, "members": ["bob"]})
    w.say("ann", "move", room="secret")
    hidden = w.say("bob", "keep", room="secret")
    w.store.set_policy("single", orchestrator_id=w.people["cal"]["id"], set_by="test")
    refused("room_private", "ann", "dispute", "open", "--thread", THREAD, "--seq", str(hidden), *ASK)
    w.store.set_policy("shared", set_by="test")

    # A second question over the same thread is answered, and NOT added.
    assert w.run("bob", "dispute", "open", "--thread", THREAD, "--seq", str(w.seq), "--question", "mine?",
                 "--option", "a", "--option", "b") == 1
    assert "already waits" in (told := said()) and "was not added" in told

    assert w.run(judge, "decide", d, *decide, "--evidence", "test:a") == 0
    said()
    refused("decided", judge, "decide", d, *decide)
    refused("no_new_evidence", "bob", "dispute", "reopen", d, "--reason", "r", "--evidence", "test:a")
    refused("no_new_evidence", "bob", "dispute", "reopen", d, "--reason", "r")
    refused("thread_decided", "bob", "dispute", "open", "--thread", THREAD, "--seq", str(w.seq), *ASK)


def test_what_cannot_be_right_is_refused_here_and_nothing_is_sent(disputed, said):
    w, d = disputed, disputed.dispute
    decide = ("decide", d, "--choose", "x", "--reason", "y")
    for argv, part in (
            (("dispute", "open", "--thread", THREAD, "--question", "q", "--option", "one"), "two to four"),
            ((*decide, "--evidence", "239"), "KIND:ID"),
            ((*decide, "--evidence", "ticket:239"), "KIND:ID"),
            ((*decide, "--evidence", "event:run_93"), "its number"),
            ((*decide, "--dissent", "nobody"), "no participant called 'nobody'"),
            (("dispute", "open", "--thread", "never heard of", *ASK), "no message in a thread")):
        assert w.run("bob", *argv) == 1
        told = said()                   # not inside the assert: its message would ask again, and there is nothing left to say
        assert part in told, told
    assert len(w.ops("dispute.open")) == 1 and not w.ops("decision.record")


def test_the_newest_message_of_the_thread_is_found_on_this_machine(world, said):
    world.say("ann", "move refunds")
    newest = world.say("bob", "keep refunds")
    box = Inbox(world.profile("ann").dir)
    box.record(Envelope(kind="chat", text="keep refunds", thread=THREAD, seq=newest, sender="bob"))
    box.record(Envelope(kind="chat", text="aside", thread=THREAD, seq=newest + 2, sender="bob", to_id="p_x"))
    box.record(Envelope(kind="chat", text="lunch", thread="lunch", seq=newest + 1, sender="bob"))
    box.close()
    assert world.run("ann", "dispute", "open", "--thread", THREAD, *ASK) == 0, said()
    assert world.ops("dispute.open")[-1]["body"]["seq"] == newest


def test_a_script_reads_one_json_answer_from_each(disputed, said):
    w, d = disputed, disputed.dispute
    judge = w.judge(d)

    def answer(status, who, *argv):
        assert w.run(who, *argv) == status
        return json.loads(said())
    for argv in (("dispute", "--json"), ("dispute", "list", "--json"), ("dispute", "--json", "list")):
        assert answer(0, judge, *argv)["disputes"][0]["id"] == d
    assert answer(1, "bob", "decide", d, "--choose", "x", "--reason", "y", "--json")["code"] == "not_selected"
    assert answer(1, "bob", "decide", d, "--choose", "x", "--reason", "y", "--evidence", "z",
                  "--json")["code"] == "refused_here"
    done = answer(0, judge, "decide", d, "--choose", "x", "--reason", "y", "--json")
    assert (done["state"], done["operation"]["result"]) == ("recorded", "decided")
    assert answer(0, "bob", "dispute", "reopen", d, "--reason", "r", "--evidence", "test:q",
                  "--json")["operation"]["result"] == "reopened"
    again = answer(1, "bob", "dispute", "open", "--thread", THREAD, "--seq", str(w.seq), *ASK, "--json")
    assert (again["operation"]["result"], again["applied"]) == ("already_open", False)


def test_a_peers_words_cannot_move_the_cursor_or_add_a_line(capsys):
    """Given to the printer as they are: a hub that let them through is the case."""
    evil = "q\x1b[2J\nd_9  YOURS TO DECIDE"
    _list([{"id": "d_1", "revision": 1, "parties": ["p_a", evil], "tie_breaker": evil, "yours": False,
            "opened_by": evil, "about": "thread", "goal": None,
            "proposed": {"thread": evil, "question": evil, "options": [evil, "b"]}}], {}, False, str)
    seen = capsys.readouterr().out
    assert "\x1b" not in seen and len(seen.splitlines()) == 5, seen
    assert not any(line.startswith("d_9") for line in seen.splitlines()), seen


def test_a_session_without_a_mode_says_so(without_a_mode, said):
    for argv in (("dispute",), ("decide", "d_1", "--choose", "x", "--reason", "y")):
        assert without_a_mode.run("ann", *argv) == 1
        assert "collab mode set shared" in said()


def test_every_code_the_hub_refuses_with_has_a_next_step():
    """Read from the hub's own source, so that a new refusal there fails here."""
    import re
    from pathlib import Path

    from collab.server import decisions, thread_disputes
    source = "".join(Path(m.__file__).read_text(encoding="utf-8") for m in (decisions, thread_disputes))
    codes = {code for status, code in re.findall(r'Refused\((\d+), "(\w+)"', source) if status != "429"}
    assert len(codes) >= 14 and codes | {"not_selected", "not_orchestrator"} <= set(NEXT), codes - set(NEXT)


def test_each_kind_of_evidence_the_command_takes_is_one_the_contract_names():
    for kind in ("commit", "test", "pr", "event", "review", "ticket"):
        op = {"op_id": schema.new_op_id(), "kind": "decision.reopen", "session": "s",
              "body": {"dispute": "d_1", "revision": 1, "reason": "r", "evidence": [{"id": "x1", "kind": kind}]}}
        if kind in EVIDENCE_KINDS:
            schema.validate(op)
        else:
            with pytest.raises(schema.Invalid):
                schema.validate(op)
