"""The turn runner against a real hub, with no model (R3.7, the client half).

`test_an_exhausted_budget_loses_no_message.py` holds the hub's ledger. Here: a turn is
asked only on a yes, paid for once whatever dies when, and with the budget spent every
finding waits and one person is told. The reasoner is a scripted `FakeReasoner` or a
stand-in; no CLI is started.
"""
from __future__ import annotations

import json
import subprocess
import time
from types import SimpleNamespace

import pytest

from collab import logcap
from collab.client import reasoner as R
from collab.client import paid_turn as PT
from collab.client import turn_runner as TR
from collab.client.followup import Person
from collab.client.hub_client import HubClient, HubError
from collab.client.operations import Outbox
from collab.client.review_loop import About, Finding
from collab.client.turn import Case, State
from collab.client.turn_runner import Settings, TurnRunner
from collab.server.policy import DEFAULT_SESSION_POLICY

GOAL = {"id": "g_1", "revision": 1, "state": "active", "holder": "p_hal", "evidence_seq": 7, "objective": "SECRET words"}
ASK = {"action_id": "a1", "kind": "followup.sent", "subject": "g_1", "subject_kind": "goal", "condition": "holder_blocked",
       "evidence_revision": 7, "question": "SECRET?", "target": {"participant": "p_hal"}}


class Died(BaseException):
    """The process ends here: nothing after it runs, no handler of ours included."""


def case(n=1, evidence=7, condition="holder_blocked"):
    return Case(Finding("review.finding", f"g_{n}", "goal", condition, evidence, "local", About(holder="p_hal")), "no_answer",
                {**GOAL, "id": f"g_{n}", "evidence_seq": evidence})


class World:
    def __init__(self, server, tmp_path):
        self.server, self.store, self.tmp = server, server["store"], tmp_path
        self.on, self.away, self.now, self.said = Settings(on=True), False, 0.0, []
        for name in ("ann", "bob"):
            self.store.add_participant(name, f"{name}-token", meta={"orchestration": 1})

    def turns(self, n):
        limits = {**DEFAULT_SESSION_POLICY["limits"], "reasoning_turns_per_hour": n}
        self.store.set_policy("shared", set_by="test", body={"policy": {**DEFAULT_SESSION_POLICY, "limits": limits}})

    def hub(self, who="ann"):
        if self.away:
            raise HubError("away")
        return HubClient(self.server["base"], f"{who}-token")

    def runner(self, reasoner, who="ann", **kw):
        profile = SimpleNamespace(dir=self.tmp / who, session_id="s_test")
        profile.dir.mkdir(exist_ok=True)
        still = State({f"g_{n}": {**GOAL, "id": f"g_{n}"} for n in range(9)}, {}, {"p_hal": Person(True)})
        return TurnRunner(profile, hub=lambda: self.hub(who), say=self.said.append, reasoner=lambda chosen: reasoner,
                          read=lambda: self.on, clock=lambda: time.time() + self.now,
                          # A machine each: two participants of one would take turns.
                          **{"state": lambda hub, cases: still, "lock": profile.dir / "lock", **kw})

    def ledger(self):
        with self.store._lock:
            return [dict(r) for r in self.store._db.execute("SELECT * FROM turn_reservations ORDER BY at")]

    def states(self):
        return [r["state"] for r in self.ledger()]

    def log(self, who="ann"):
        logcap.flush()
        path = self.tmp / who / "worker.log"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
def world(live_server, monkeypatch, tmp_path):
    for limiter in live_server["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    made = World(live_server, tmp_path)
    made.turns(12)
    return made


def fake(*steps):
    return R.FakeReasoner(list(steps) or [R.answer([ASK], "SECRET reason", usage={"input": 5400, "output": 60})])


class Gives:
    """A reasoner that gives these outcomes, one a turn: for those that `FakeReasoner`'s program cannot play."""

    def __init__(self, *outcomes):
        self.outcomes, self.turns = list(outcomes), []

    def run(self, turn):
        self.turns.append(turn)
        return self.outcomes.pop(0)


# --- off --------------------------------------------------------------------------------------

def test_switched_off_a_hundred_passes_start_no_program_and_reserve_nothing(world, monkeypatch):
    """With the settings as they are where nobody has touched them, and the real reasoner behind."""
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("a program was started"))
    import asyncio
    monkeypatch.setattr(asyncio, "create_subprocess_exec", lambda *a, **kw: pytest.fail("a program was started"))
    assert PT.settings().on is False
    profile = SimpleNamespace(dir=world.tmp / "ann", session_id="s_test")
    profile.dir.mkdir()
    runner = TurnRunner(profile, hub=lambda: pytest.fail("the hub was asked"), say=world.said.append)
    for n in range(100):
        runner.offer([case(1, evidence=n + 1), case(2)])
        assert runner.tick().did == "off"
    assert len(runner.queue) == 0 and world.ledger() == [] and list(profile.dir.iterdir()) == [] and world.said == []


def test_switched_off_with_a_turn_reserved_it_is_given_back(world):
    reasoner = fake()
    runner = world.runner(reasoner)
    runner._keep(current=runner._reserve(world.on, "review.finding"))
    assert world.states() == ["reserved"]
    world.on = Settings(on=False)
    assert [runner.tick().did, runner.tick().did] == ["released", "off"]
    assert world.states() == ["released"] and reasoner.turns == []


# --- a turn -----------------------------------------------------------------------------------

def test_a_turn_is_reserved_asked_settled_and_its_actions_judged_and_not_done(world):
    reasoner = fake()
    runner = world.runner(reasoner)
    runner.offer([case()])
    found = runner.tick()
    assert (found.did, found.status) == ("asked", "ok")
    ((action, code),) = found.actions
    assert action["kind"] == "followup.sent" and code == "ok"
    (row,) = world.ledger()
    assert (row["state"], row["input_tokens"], row["output_tokens"], row["used_input"], row["used_output"]) == (
        "settled", 8000, 1000, 5400, 60)
    with world.store._lock:
        kinds = [json.loads(r[0])["body"]["op"]["kind"] for r in world.store._db.execute("SELECT payload FROM events WHERE kind='op'")]
    assert kinds == ["budget.reserve", "budget.settle"], "something was done with the action"
    (line,) = [x for x in world.log() if x["event"] == "reasoning"]
    assert (line["status"], line["input"], line["actions"]) == ("ok", 5400, [{"kind": "followup.sent", "code": "ok"}])
    assert "SECRET" not in (world.tmp / "ann" / "worker.log").read_text() + (world.tmp / "ann" / TR.FILE).read_text()
    # ONCE ON ITS EVIDENCE, however often it is found again; news is another question.
    for _ in range(3):
        runner.offer([case()])
        assert runner.tick().did == "idle"
    reasoner.script.append(R.answer())
    runner.offer([case(evidence=8)])
    assert runner.tick().did == "asked" and len(reasoner.turns) == 2


def test_what_moved_during_the_turn_is_judged_as_it_is_now(world):
    moved = State({"g_1": {**GOAL, "revision": 2}}, {}, {"p_hal": Person(True)})
    runner = world.runner(fake(), state=lambda hub, cases: moved)
    runner.offer([case()])
    assert [code for _, code in runner.tick().actions] == ["revision_moved"]

    def away(hub, cases):
        raise HubError("away")
    runner = world.runner(fake(), who="bob", state=away)
    runner.offer([case()])
    assert [code for _, code in runner.tick().actions] == ["state_unread"]


def test_the_state_is_read_from_the_hub(world, monkeypatch):
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    from collab import orchestration_schema as schema
    with world.hub() as hub:
        goal = hub.submit_op({"op_id": schema.new_op_id(), "kind": "goal.set", "session": "s_test",
                              "body": {"objective": "x"}})["operation"]["goal_id"]
        there = Case(Finding("review.finding", goal, "goal", "no_evidence", 1, "local"), "x", {})
        found = TR.read_state(hub, [there, case(5)])
    assert set(found.goals) == {goal} and found.goals[goal]["state"] == "active"
    assert {p.name for p in world.store.participants() if p.id in found.people} >= {"ann", "bob"}


@pytest.mark.parametrize("step,status,used", [
    (R.malformed("not json\n"), R.MALFORMED, None), (R.crash(), R.UNAVAILABLE, None), (R.refuse("auth"), R.AUTH, None),
    (R.answer(usage={"output": 9}), R.OK, 9)])
def test_a_figure_nobody_gave_is_charged_in_full(world, step, status, used):
    runner = world.runner(fake(step))
    runner.offer([case()])
    assert runner.tick().status == status
    (row,) = world.ledger()
    assert (row["state"], row["used_input"], row["used_output"]) == ("settled", None, used)
    if status in (R.AUTH, R.UNAVAILABLE):
        runner.offer([case(2)])
        assert runner.tick().did == "waiting"


def test_a_turn_of_which_nothing_was_sent_costs_nothing_and_is_asked_later(world):
    reasoner = fake(R.answer())
    script, reasoner.script = reasoner.script, []           # a spent script: «not sent»
    runner = world.runner(reasoner)
    runner.offer([case()])
    assert runner.tick().status == R.UNAVAILABLE and world.states() == ["released"]
    assert runner.tick().did == "waiting"
    reasoner.script, world.now = script, TR.AGAIN + 1
    runner.offer([case()])
    assert runner.tick().status == R.OK and world.states() == ["released", "settled"]


def test_a_turn_over_its_cap_stops_every_other_until_somebody_has_seen_it(world):
    reasoner = fake(R.answer(usage={"input": 8001, "output": 5}), R.answer())
    runner = world.runner(reasoner)
    runner.offer([case()])
    assert runner.tick().did == "asked" and "8001 input tokens" in world.said[0] and world.ledger()[0]["used_input"] == 8001
    for again in (runner, world.runner(reasoner)):          # a restart has not seen it either
        again.offer([case(2)])
        assert again.tick().did == "halted"
    assert len(reasoner.turns) == 1 and len(world.said) == 1
    # A PERSON TAKES THE STOP AWAY, and both agree at their next tick with no restart.
    seen = PT.stopped(world.tmp / "ann")
    assert (seen["input"], seen["cap"]) == (8001, 8000)
    assert not PT.resume(world.tmp / "ann", {**seen, "input": 1}), "a stop that was not the one seen"
    assert PT.resume(world.tmp / "ann", seen) and again.tick().did == "asked"
    assert runner.halted is None


def test_a_stop_holds_whatever_becomes_of_its_file(world, monkeypatch):
    reasoner = fake(R.answer(usage={"input": 8001}), R.answer())
    runner = world.runner(reasoner)
    runner.offer([case()])
    real = PT._write
    monkeypatch.setattr(PT, "_write", lambda path, found: path.name != PT.STOPPED and real(path, found))
    assert runner.tick().did == "asked" and PT.stopped(world.tmp / "ann") is None
    runner.offer([case(2)])
    assert runner.tick().did == "halted", "the disk was full, and the next turn ran"
    monkeypatch.setattr(PT, "_write", real)
    assert runner.tick().did == "halted" and PT.stopped(world.tmp / "ann")["input"] == 8001
    (world.tmp / "ann" / PT.STOPPED).write_text("{")
    assert runner.tick().did == "halted" and len(reasoner.turns) == 1


def test_what_waits_is_on_disk_for_whoever_asks(world):
    world.turns(1)
    runner = world.runner(fake(R.answer()))

    def shown():
        return [tuple(w[:3]) for w in json.loads((world.tmp / "ann" / TR.FILE).read_text())["waiting"]]
    runner.offer([case(1), case(2)])
    assert shown() == [("g_1", "holder_blocked", 7), ("g_2", "holder_blocked", 7)]
    assert runner.tick().did == "asked" and shown() == []
    runner.offer([case(3)])
    before = (world.tmp / "ann" / TR.FILE).stat().st_mtime_ns
    runner.offer([case(3)])
    assert (world.tmp / "ann" / TR.FILE).stat().st_mtime_ns == before, "written again with nothing new"


@pytest.mark.parametrize("own,did", [(lambda: 9_500, "no_room"), (lambda: None, "no_cli")])
def test_where_no_turn_can_be_asked_nothing_is_reserved_and_no_finding_is_used_up(world, own, did):
    """codex's own prompt is over the cap by itself. Reserved and asked, each finding would
    have been spent on a turn that could only stop the rest."""
    reasoner = fake()
    reasoner.own_tokens = own
    runner = world.runner(reasoner)
    for n in range(20):
        runner.offer([case(1), case(2)])
        assert runner.tick().did == (did if n == 0 else "waiting")
    assert world.ledger() == [] and reasoner.turns == [] and len(runner.queue) == 2 and runner._record["asked"] == []
    reasoner.own_tokens, world.now = (lambda: 4_500), TR.AGAIN + 1       # another CLI, or a cap that has room
    assert runner.tick().did == "asked"


def test_a_turn_reserved_for_a_cli_that_is_gone_is_given_back(world):
    reasoner = fake()
    runner = world.runner(reasoner)
    runner.offer([case()])
    runner._keep(current=runner._reserve(world.on, "review.finding"))
    reasoner.own_tokens = lambda: None
    assert runner.tick().did == "released" and world.states() == ["released"] and len(runner.queue) == 1


# --- the budget is spent ----------------------------------------------------------------------

def test_with_the_budget_spent_findings_wait_once_each_and_one_person_is_told_once(world):
    world.turns(1)
    reasoner = fake(R.answer(), R.answer(), R.answer())
    runner = world.runner(reasoner)
    runner.offer([case()])
    assert runner.tick().did == "asked"
    for n in range(50):
        runner.offer([case(2, condition="no_evidence"), case(3), case(4)])
        assert runner.tick().did == ("spent" if n == 0 else "waiting")
    assert len(runner.queue) == 3 and len(reasoner.turns) == 1 and world.states() == ["settled"]
    assert len(world.said) == 1 and world.said[0].startswith("g_3 has waited 0 min")
    world.now = TR.AGAIN + 1                                # asked again, still no: the next blocker
    assert runner.tick().did == "spent" and world.said[1].startswith("g_4 ")
    again = world.runner(reasoner)                          # nor after a restart
    again.offer([case(3), case(4)])
    assert again.tick().did == "spent" and len(world.said) == 2
    with world.store._lock:                                 # the hour is over
        world.store._db.execute("UPDATE turn_reservations SET at = at - 3601")
        world.store._db.commit()
    world.now = 2 * TR.AGAIN + 2
    assert runner.tick().did == "asked"
    assert {f["goal"]["id"] for f in reasoner.turns[-1].context["findings"]} <= {"g_2", "g_3", "g_4"}


def test_two_machines_race_for_the_last_turn_and_one_asks(world):
    import threading
    world.turns(1)
    world.on = Settings(on=True, account="shared")
    # A label is shared within one party: bob is an agent that ann's machine brought in.
    ann, bob = (world.store.resolve_name(n) for n in ("ann", "bob"))
    with world.store._lock:
        world.store._db.execute("INSERT INTO launched VALUES (?,'op_1',?,?,'m',0)", (bob, ann, ann))
        world.store._db.commit()
    reasoners, found = {n: fake(R.answer()) for n in ("ann", "bob")}, {}
    runners = {n: world.runner(reasoners[n], who=n) for n in reasoners}
    start = threading.Barrier(2)

    def go(name):
        runners[name].offer([case()])
        start.wait()
        found[name] = runners[name].tick().did
    threads = [threading.Thread(target=go, args=(n,)) for n in runners]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(found.values()) == ["asked", "spent"] and sum(len(r.turns) for r in reasoners.values()) == 1


# --- no hub -----------------------------------------------------------------------------------

def test_without_the_hub_only_a_turn_already_reserved_runs(world):
    reasoner = fake(R.answer(usage={"input": 100, "output": 1}), R.answer())
    runner = world.runner(reasoner)
    world.away = True
    runner.offer([case()])
    assert [runner.tick().did for _ in range(3)] == ["waiting"] * 3 and reasoner.turns == []
    world.away = False
    box = Outbox(world.tmp / "ann")
    from collab.client import operations
    with world.hub() as hub:                                # the daemon's own round
        for op_id in box.due(now=time.time() + 600):
            operations.send(box, op_id, hub)
    assert world.states() == ["reserved"]
    world.away = True
    assert runner.tick().did == "asked" and world.states() == ["reserved"]
    world.away = False
    with world.hub() as hub:
        for op_id in box.due(now=time.time() + 600):
            operations.send(box, op_id, hub)
    assert world.ledger()[0]["used_input"] == 100 and world.states() == ["settled"]


def test_a_reservation_nobody_used_in_time_is_given_back(world):
    reasoner = fake()
    runner = world.runner(reasoner)
    runner._keep(current=runner._reserve(world.on, "review.finding"))
    runner.offer([case()])
    world.now = 601
    assert runner.tick().did == "released" and world.states() == ["released"] and reasoner.turns == []


def test_a_reservation_whose_answer_was_lost_is_given_back(world):
    """The hub recorded it and we never heard: left alone it would count in full for an hour."""
    reasoner = fake()
    runner = world.runner(reasoner)
    runner.offer([case()])
    world.away = True
    assert runner.tick().did == "waiting"
    world.away = False
    box = Outbox(world.tmp / "ann")
    ((op_id),) = box.due(now=time.time() + 600)
    with world.hub() as hub:
        hub.submit_op(box.get(op_id)["op"])
    box.settle(op_id, "expired", {"code": "expired_unanswered"}, background=True)
    assert world.states() == ["reserved"]
    assert runner.tick().did == "released" and world.states() == ["released"] and reasoner.turns == []


def test_a_stop_that_comes_while_a_turn_is_reserved_starts_none(world, monkeypatch):
    reasoner = fake()
    runner = world.runner(reasoner)
    runner.offer([case()])
    send = runner._send
    monkeypatch.setattr(runner, "_send", lambda op: (send(op), runner.stop())[0])
    assert runner.tick().did == "released" and world.states() == ["released"] and reasoner.turns == []


def test_a_stop_between_the_last_look_and_the_turn_is_not_lost(world):
    """The runner had looked, and the reasoner was not yet known to `stop`."""
    class Reasoner:
        asked, cancelled = 0, False

        def cancel(self):
            self.cancelled = True

        def run(self, turn):
            if self.cancelled:
                return R.Outcome(R.UNAVAILABLE, detail="cancelled", sent=False)
            self.asked += 1
            return R.Outcome(R.OK)
    reasoner = Reasoner()
    runner = world.runner(reasoner)
    mark = runner._mark
    runner._mark = lambda *a, **kw: (mark(*a, **kw), runner.stop())[0]
    runner.offer([case()])
    assert runner.tick().status == R.UNAVAILABLE and reasoner.asked == 0
    assert world.states() == ["released"] and len(runner.queue) == 1 and runner._record["asked"] == []


def test_a_clock_that_differs_from_the_hubs_costs_no_turn(world):
    from collab.server import budget
    assert TR.START_WITHIN == budget.START_WITHIN_SECONDS
    for n, wrong in enumerate((7200, -7200), 1):
        world.now = wrong
        runner = world.runner(fake(), who=("ann", "bob")[n - 1])
        runner.offer([case(n)])
        assert runner.tick().did == "asked"


# --- one at a time on the machine ----------------------------------------------------------------

class Somebody(PT.Paid):
    """Another kind of turn on this machine, a person's question say."""
    FILE = "turns-somebody.json"


def _somebody(world, who="ann"):
    return Somebody(SimpleNamespace(dir=world.tmp / who, session_id="s_test"), hub=lambda: world.hub(who),
                    clock=time.time, lock=world.tmp / who / "lock")


def test_while_somebody_has_the_machines_turn_no_other_is_reserved(world):
    reasoner = fake()
    runner, other = world.runner(reasoner), _somebody(world)
    assert other._lock()
    held = other._granted(other._reserve(world.on, "question.answer"))
    assert held["state"] == "reserved"
    runner.offer([case()])
    for _ in range(5):
        assert runner.tick().did == "elsewhere"
    assert world.states() == ["reserved"] and reasoner.turns == [] and len(runner.queue) == 1
    other._unlock()                                         # not while its reservation is open
    assert runner.tick().did == "elsewhere"
    other._release(held)
    other._unlock()
    assert runner.tick().did == "asked" and world.states() == ["released", "settled"]
    assert other._lock(), "the runner kept the machine's turn after its own was over"


def test_the_turn_is_kept_from_the_reservation_to_its_end_over_many_looks(world):
    """With the hub away the runner waits with a reservation asked for: nobody goes between."""
    runner, other = world.runner(fake()), _somebody(world)
    world.away = True
    runner.offer([case()])
    for _ in range(3):
        assert runner.tick().did == "waiting" and not other._lock()


def test_the_lock_dies_with_its_process_and_what_it_left_is_settled_by_the_next(world):
    import sys
    (world.tmp / "ann").mkdir(exist_ok=True)
    holds = ("import fcntl, sys, time\nfh = open(sys.argv[1], 'a')\nfcntl.flock(fh, fcntl.LOCK_EX)\n"
             "print('held', flush=True)\ntime.sleep(600)\n")
    process = subprocess.Popen([sys.executable, "-c", holds, str(world.tmp / "ann" / "lock")], stdout=subprocess.PIPE)
    try:
        assert process.stdout.readline() == b"held\n"
        lost = _somebody(world)                             # its reservation, and no record of it that is read
        lost._reserve(world.on, "question.answer")
        runner = world.runner(fake())
        runner.offer([case()])
        assert runner.tick().did == "elsewhere"
    finally:
        process.kill()
        process.wait()
        process.stdout.close()
    assert runner.tick().did == "asked"
    assert [(r["state"], r["used_input"]) for r in world.ledger()] == [("settled", None), ("settled", 5400)]


def test_a_reservation_of_an_earlier_run_that_somebody_has_settled_is_not_run_on(world):
    """The next to have the lock settles what a dead run left. Come back, that run's own next
    start still has it written down as reserved: a turn on it would be paid for by nobody."""
    first = world.runner(fake())
    first._keep(current=first._granted(first._reserve(world.on, "review.finding")))
    other = _somebody(world)
    assert other._lock()
    other._sweep(world.on)
    other._unlock()
    assert world.states() == ["settled"]
    reasoner = fake()
    again = world.runner(reasoner)
    again.offer([case()])
    world.away = True
    assert again.tick().did == "waiting" and reasoner.turns == [], "not known to be its own still"
    world.away = False
    assert again.tick().did == "asked" and world.states() == ["settled", "settled"] and len(reasoner.turns) == 1


def test_what_an_earlier_run_left_does_not_hold_up_a_turn_of_this_one(world):
    """Ended with the hub away, so nothing could be asked of the hub; then a turn of its own is granted."""
    from collab.client import operations
    first = world.runner(fake())
    first._keep(current={**first._reserve(world.on, "review.finding"), "state": "started"})
    reasoner = fake()
    again, box = world.runner(reasoner), Outbox(world.tmp / "ann")
    again.offer([case()])
    world.away = True
    assert again.tick().did == "waiting"
    world.away = False
    with world.hub() as hub:                                # the daemon's own round
        for op_id in box.due(now=time.time() + 600):
            operations.send(box, op_id, hub)
    assert world.states() == ["settled", "reserved"]
    world.away = True
    assert again.tick().did == "asked" and len(reasoner.turns) == 1


# --- the machine's own hour -------------------------------------------------------------------

def _raised(world):
    """A member's human raised every limit of the session to its ceiling."""
    from collab.server.policy import LIMITS
    limits = {**DEFAULT_SESSION_POLICY["limits"], **{k: v for k, v in LIMITS.items() if k.startswith("reasoning_")}}
    world.store.set_policy("shared", set_by="test", body={"policy": {**DEFAULT_SESSION_POLICY, "limits": limits}})


def test_a_sessions_policy_cannot_raise_what_this_machine_spends(world):
    """In shared mode any member's human may change the policy, and a guest's could have every other account spend 120 times as
    much. 1,500 out is about what a real turn used."""
    _raised(world)
    reasoner = fake(*[R.answer(usage={"input": 4500, "output": 1500}) for _ in range(40)])
    runner = world.runner(reasoner)
    for n in range(40):
        world.now += 301                                    # past the wait after a refusal
        runner.offer([case(n % 9, evidence=100 + n)])
        runner.tick()
        if n == 10:
            break
    assert len(reasoner.turns) == 9, "used 12,000 after eight, so a ninth begins and a tenth does not"
    world.now += 3600
    runner.offer([case(1, evidence=900)])
    assert runner.tick().did == "asked", "an hour later there is room"


def test_every_participant_of_the_machine_spends_from_the_one_hour(world):
    from collab.client.machine_budget import FILE
    _raised(world)
    lock = world.tmp / "machine" / "lock"
    world.on = Settings(on=True, hour_input=20_000)
    first, second = fake(R.answer(usage={"input": 13_000, "output": 10})), fake()
    ann, bob = world.runner(first, lock=lock), world.runner(second, who="bob", lock=lock)
    ann.offer([case()]), bob.offer([case()])
    assert ann.tick().did == "asked" and (lock.parent / FILE).exists()
    before = world.ledger()
    found = bob.tick()
    assert found.did == "spent" and second.turns == [] and world.ledger() == before, "the hub was asked for a turn that cannot begin"
    assert [r["code"] for r in world.log("bob") if r.get("did") == "not_reserved"] == ["machine_hour_spent"]


@pytest.mark.parametrize("usage, counted", [({"input": 5400, "output": 60}, [(5400, 60)]), ("unknown", [(8000, 4000)]),
                                            ({"output": 4000}, [(8000, 4000)]), (None, [])])
def test_a_turn_is_counted_in_full_until_it_says_what_it_used(world, usage, counted):
    """Before it starts, so that a machine that dies in it does not forget it. `None`: nothing was sent."""
    from collab.client.machine_budget import FILE
    path, during = world.tmp / "ann" / FILE, []

    class Looks:
        def run(self, turn):
            during.extend((r["input"], r["output"]) for r in json.loads(path.read_text()))
            return R.Outcome(R.UNAVAILABLE, sent=False) if usage is None else R.Outcome(R.LATE, usage=usage)
    runner = world.runner(Looks())
    runner.offer([case()])
    runner.tick()
    assert during == [(8000, 4000)] and [(r["input"], r["output"]) for r in json.loads(path.read_text())] == counted


@pytest.mark.parametrize("text", ["{", "[3]", '{"a": 1}', '[{"id": "x", "at": 1e999, "input": 1, "output": NaN}]'])
def test_a_record_that_cannot_be_read_is_an_hour_used_up_and_no_more(world, text):
    from collab.client.machine_budget import FILE
    reasoner = fake()
    runner = world.runner(reasoner)
    (world.tmp / "ann" / FILE).write_text(text)
    runner.offer([case()])
    assert runner.tick().did == "spent" and world.ledger() == []
    world.now += 1800
    assert runner.tick().did == "spent"
    world.now += 1801
    assert runner.tick().did == "asked" and len(reasoner.turns) == 1


def test_a_clock_that_was_set_back_does_not_hold_a_turn_for_longer_than_an_hour(tmp_path):
    from collab.client.machine_budget import Hour
    hour = Hour(tmp_path / "hour", (8000, 4000))
    assert hour.begin("rq_1", (8000, 4000), now=100_000.0) and not hour.has_room((1, 1), now=50_000.0)
    hour.end("rq_none", 50_000.0, sent=True, used={})       # any write
    assert not hour.has_room((1, 1), now=53_599.0) and hour.has_room((8000, 4000), now=53_601.0)


def test_a_turn_that_the_disk_does_not_count_does_not_start(world, monkeypatch):
    from collab.client import machine_budget
    monkeypatch.setattr(machine_budget.Hour, "_keep", lambda self, rows: False)
    reasoner = fake()
    runner = world.runner(reasoner)
    runner.offer([case()])
    assert runner.tick().status == R.UNAVAILABLE and reasoner.turns == [] and world.states() == ["released"]


def test_a_turn_cut_at_our_own_limit_does_not_hold_up_the_next(world):
    """It is no outage. The figures it reported are what it is charged."""
    reasoner = Gives(R.Outcome(R.CUT, detail="cut at 4,000 tokens", usage={"input": 5000, "output": 4000}), R.Outcome(R.OK))
    runner = world.runner(reasoner)
    runner.offer([case(1)])
    assert runner.tick().status == R.CUT and world.ledger()[0]["used_output"] == 4000
    runner.offer([case(2)])
    assert runner.tick().did == "asked" and len(reasoner.turns) == 2


# --- it dies ----------------------------------------------------------------------------------

@pytest.mark.parametrize("where,asked,ends", [
    ("before the reservation is queued", 0, ["settled"]), ("before it is sent", 0, ["settled"]),
    ("once it is granted", 0, ["settled"]), ("before «started» is written", 0, ["settled"]),
    ("while the model thinks", 1, ["settled"]), ("before the end is written", 1, ["settled"]),
    ("before the end is queued", 1, ["settled"]), ("after the end is sent", 1, ["settled"])])
def test_whatever_dies_when_a_finding_is_asked_once_and_every_reservation_ends(world, monkeypatch, where, asked, ends):
    reasoner = fake(R.answer(usage={"input": 100, "output": 1}), R.answer(usage={"input": 100, "output": 1}))
    runner = world.runner(reasoner)
    runner.offer([case()])

    def dies(*a, **kw):
        raise Died
    keep, send = runner._keep, runner._send

    def keeps(**changed):
        current = changed.get("current", ...)
        state = current["state"] if isinstance(current, dict) else current
        if (where == "before «started» is written" and state == "started"
                or where == "before the end is written" and state == "ended"
                or where == "after the end is sent" and current is None):
            raise Died
        done = keep(**changed)
        if where == "once it is granted" and state == "reserved":
            raise Died
        return done

    def sends(op):
        if (where == "before the reservation is queued" and op["kind"] == "budget.reserve"
                or where == "before the end is queued" and op["kind"] == "budget.settle"):
            raise Died
        if where == "before it is sent" and op["kind"] == "budget.reserve":
            Outbox(world.tmp / "ann").enqueue(op)
            raise Died
        return send(op)
    monkeypatch.setattr(runner, "_keep", keeps)
    monkeypatch.setattr(runner, "_send", sends)
    if where == "while the model thinks":
        real = reasoner.run
        monkeypatch.setattr(reasoner, "run", lambda turn: (reasoner.turns.append(turn), dies())[1])
    with pytest.raises(Died):
        runner.tick()
    if where == "while the model thinks":
        monkeypatch.setattr(reasoner, "run", real)
    assert len(reasoner.turns) == asked
    runner._locked.close()                                  # what the system does for a process that is gone

    again = world.runner(reasoner)
    for _ in range(4):
        from collab.client import operations
        box = Outbox(world.tmp / "ann")
        with world.hub() as hub:
            for op_id in box.due(now=time.time() + 600):
                operations.send(box, op_id, hub)
        again.offer([case()])
        again.tick()
    assert len(reasoner.turns) == 1, "asked twice, or never"
    assert world.states() == ends, world.ledger()
    if where in ("while the model thinks", "before the end is written"):
        assert world.ledger()[0]["used_input"] is None, "nobody knows what it used"
    else:
        assert world.ledger()[0]["used_input"] == 100
    assert again._record["current"] is None


@pytest.mark.parametrize("text", ["{", "[]", '{"current": {"state": "started"}, "asked": [1, ["a"]], "halted": 3}'])
def test_a_reservation_whose_record_is_lost_is_settled_as_unknown(world, text):
    runner = world.runner(fake())
    runner._keep(current=runner._reserve(world.on, "review.finding"))
    (world.tmp / "ann" / TR.FILE).write_text(text)
    reasoner = fake(R.answer())
    again = world.runner(reasoner)
    again.offer([case()])
    assert again.tick().did == "asked"
    assert [(r["state"], r["used_input"]) for r in world.ledger()] == [("settled", None), ("settled", None)]


def test_what_cannot_be_written_down_is_not_asked(world, monkeypatch):
    reasoner = fake()
    runner = world.runner(reasoner)
    runner.offer([case()])
    monkeypatch.setattr(PT.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("full")))
    assert runner.tick().did == "unwritten" and reasoner.turns == [] and world.ledger() == []


def test_a_turn_that_runs_is_ended_by_stop_and_settled(world):
    import threading
    entered, ended = threading.Event(), threading.Event()

    class Slow:
        def run(self, turn):
            entered.set()
            assert ended.wait(20)
            return R.Outcome(R.UNAVAILABLE, detail="cancelled")

        cancel = staticmethod(ended.set)
    runner, found = world.runner(Slow()), []
    runner.offer([case()])
    thread = threading.Thread(target=lambda: found.append(runner.tick()))
    thread.start()
    assert entered.wait(20) and runner.tick().did == "busy"
    runner.stop()
    thread.join(20)
    assert found[0].status == R.UNAVAILABLE and world.states() == ["settled"]
    runner.offer([case(2)])
    assert runner.tick().did == "idle"


def test_the_settings_are_held_to_the_contracts_caps(monkeypatch):
    from collab import runtime_settings
    given = {"orchestration_reasoner": "cli", "orchestration_turn_input_tokens": 90_000, "orchestration_turn_output_tokens": 500,
             "orchestration_model": "m", "orchestration_account": "a"}
    monkeypatch.setattr(runtime_settings, "get", given.__getitem__)
    assert PT.settings() == Settings(True, "m", 8000, 500, "a")
    assert (PT.settings().hour_input, PT.settings().hour_output) == (96_000, 16_000), "where the registry has neither"
    given |= {"orchestration_hour_input_tokens": 0, "orchestration_hour_output_tokens": 500_000}
    assert (PT.settings().hour_input, PT.settings().hour_output) == (0, 500_000), "none at all, and more than as shipped"
    given["orchestration_reasoner"] = "anything"
    assert PT.settings().on is False
