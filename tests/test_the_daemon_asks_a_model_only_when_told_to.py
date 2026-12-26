"""R3.7 in the daemon: a stalled goal that went to a person is asked about once, and only where the owner said so.

The runner is test_a_reasoning_turn_is_paid_for_once; this is what the daemon gives it, and when. Whole
daemons and a real hub; the reasoner is a script (`FakeReasoner`), and no CLI is started.
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from collab import peers, runtime_settings
from collab.client import daemon as d, followup, followup_taken, reasoner as R, review_turns, turn_runner
from collab.client.followup import Person
from collab.client.review_loop import About, Finding
from collab.client.review_turns import ReviewTurns
from collab.client.turn import State
from test_a_finding_is_told_once_by_the_confirmed_reviewer import world  # noqa: F401  (fixture)
from test_the_daemon_reviews_without_a_model import _quiet_for, every  # noqa: F401  (fixture)
from whole_daemon import until


@pytest.fixture
def switch(monkeypatch):
    """`switch("cli")`, as `collab config orchestration_reasoner cli` would."""
    real, now = runtime_settings.get, {}
    monkeypatch.setattr(runtime_settings, "get", lambda name: now[name] if name in now else real(name))
    return lambda value: now.update(orchestration_reasoner=value)


@pytest.fixture
def stalled(world, tmp_path, monkeypatch, switch):  # noqa: F811
    """dee's daemon reviews; cal holds a goal and answers nothing. The ladder's waits are a second."""
    for module in (followup, followup_taken):
        monkeypatch.setattr(module, "WAIT", 1.0)
    monkeypatch.setattr(d.Daemon, "REVIEW_TURNS_EVERY", 0.0)
    for limiter in world.live["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    world.profile = world.member("dee", tmp_path / "dee", machine_id=peers.machine_id())
    goal = world.goal("the SECRET objective")
    _quiet_for(world, goal, 3600)
    world.reservations = lambda: [r[0] for r in world.store._db.execute("SELECT state FROM turn_reservations ORDER BY at")]
    return SimpleNamespace(world=world, goal=goal, on=switch)


def _script(monkeypatch, reasoner):
    monkeypatch.setattr(turn_runner, "CliReasoner", lambda root, model="": reasoner)
    return reasoner


def _person(world):
    path = d.DaemonPaths(world.profile.dir).root / "status.json"
    return (json.loads(path.read_text()).get("review") or {}).get("needs_person") or []


def _more(daemon, passes):
    want = daemon._review_followups.passes + passes
    until(lambda: daemon._review_followups.passes >= want, f"{passes} more whole passes", 60)


def test_not_told_to_it_reserves_nothing_and_the_person_has_the_goal_all_the_same(stalled, monkeypatch):
    asked = _script(monkeypatch, R.FakeReasoner([R.answer([], "")]))

    def meanwhile(daemon):
        until(lambda: _person(stalled.world), "the line for the person", 40)
        _more(daemon, 5)
        assert not daemon._review_turns.due() and daemon._review_turns._runner is None

    stalled.world.run(meanwhile)
    assert asked.turns == [] and stalled.world.reservations() == []


def test_told_to_it_asks_once_and_does_nothing_with_the_answer(stalled, monkeypatch):
    """Many passes and a restart: one turn, one reservation; the action it wants is judged and not sent."""
    wants = {"action_id": "a1", "kind": "followup.sent", "subject": stalled.goal, "subject_kind": "goal",
             "condition": "no_evidence", "question": "SECRET?", "target": {"participant": stalled.world.people["cal"].id}}
    from collab.client.hub_client import HubClient
    with HubClient(stalled.world.live["base"], "hal-token") as hub:
        wants["evidence_revision"] = hub.goal(stalled.goal)["evidence_seq"]
    asked = _script(monkeypatch, R.FakeReasoner([R.answer([wants], "", usage={"input": 5000, "output": 50})]))
    did, real = [], turn_runner.TurnRunner.tick
    monkeypatch.setattr(turn_runner.TurnRunner, "tick", lambda self: did.append(real(self)) or did[-1])
    stalled.on("cli")

    def meanwhile(daemon):
        until(lambda: "settled" in stalled.world.reservations(), "a turn asked and settled", 40)
        _more(daemon, 10)

    stalled.world.run(meanwhile)
    stalled.world.run(lambda daemon: (until(lambda: _person(stalled.world), "the line again", 40), _more(daemon, 5)))
    assert len(asked.turns) == 1 and stalled.world.reservations() == ["settled"]
    with stalled.world.store._lock:
        log = "".join(r[0] for r in stalled.world.store._db.execute("SELECT payload FROM events WHERE kind='op'"))
    assert log.count('"followup.sent"') == 1 and "SECRET?" not in log, "the ladder's own question, and no other"
    [(action, code)] = next(r.actions for r in did if r.did == "asked")
    assert action["kind"] == "followup.sent" and code in ("ok", "target_gone")
    assert _person(stalled.world), "the turn is beside the person and not instead"


def test_a_stop_ends_the_turn_that_runs(stalled, monkeypatch):
    class Slow:
        turns, ended = [], threading.Event()

        def run(self, turn):
            self.turns.append(turn)
            self.ended.wait(30)
            return R.Outcome(R.UNAVAILABLE, detail="cancelled", sent=True)

        def cancel(self):
            self.ended.set()

    slow, at = _script(monkeypatch, Slow()), []
    stalled.on("cli")

    def meanwhile(daemon):
        until(lambda: slow.turns, "the turn begun", 40)
        at.append(time.monotonic())

    stalled.world.run(meanwhile, ended=lambda: at.append(time.monotonic()))
    assert slow.ended.is_set() and at[1] - at[0] < 4


# -- piece by piece ----------------------------------------------------------------------------

def _stall(n=1, kind="goal", evidence=7, private=False):
    return Finding("review.finding", f"g_{n}", kind, "holder_blocked", evidence, "local",
                   About(holder="p_bob", private=private))


class _Runner:
    def __init__(self, profile, *, hub, say):
        self.offered, self.say, self.did, self.stopped = [], say, "idle", False

    def offer(self, cases):
        self.offered.append(list(cases))

    def tick(self):
        return SimpleNamespace(did=self.did)

    def stop(self):
        self.stopped = True


@pytest.fixture
def turns(tmp_path, monkeypatch, switch):
    """`turns.told` is what the ladder put to a person; `turns.reads` what was read of the hub."""
    ladder = SimpleNamespace(passes=1, with_a_person=lambda: made.told)
    made = ReviewTurns(SimpleNamespace(dir=tmp_path), ladder, hub=_NoHub, make=_Runner)
    made.told, made.reads, made.ladder, made.switch = [], [], ladder, switch
    made.goals = {f"g_{n}": {"id": f"g_{n}", "state": "active", "holder": "p_bob", "evidence_seq": 7} for n in range(5)}
    tasks = {"t_1": {"id": "t_1", "owner_id": "p_bob"}, "t_2": {"id": "t_2", "owner_id": "p_cal"}}

    def read(hub, cases):
        made.reads.append([c.finding.subject for c in cases])
        return State({k: made.goals[k] for k in made.reads[-1] if k in made.goals}, tasks, {"p_bob": Person(True)})
    monkeypatch.setattr(turn_runner, "read_state", read)
    switch("cli")
    return made


class _NoHub:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_a_case_is_the_goal_as_it_is_with_its_holders_tasks_and_who_could_take_it(turns):
    turns.told = [(_stall(1), "unreachable", ("p_cal", "p_dee")), (_stall(2, kind="thread"), "no_answer", ()),
                  (_stall(3, private=True), "no_answer", ())]
    turns.round()
    [[case]] = turns._runner.offered
    assert (case.goal, case.why, case.candidates) == (turns.goals["g_1"], "unreachable", ("p_cal", "p_dee"))
    assert [t["id"] for t in case.tasks] == ["t_1"]


def test_a_goal_is_read_once_and_offered_again_at_each_pass_for_as_long_as_it_stands(turns):
    turns.told = [(_stall(1), "no_answer", ())]
    turns.round(), turns.round()
    assert len(turns._runner.offered) == 1, "nothing new between two passes"
    turns.ladder.passes, turns.told = 2, [*turns.told, (_stall(2), "no_answer", ())]
    turns.round()
    turns.ladder.passes, turns.told = 3, turns.told[1:]
    turns.round()
    assert [[c.finding.subject for c in cases] for cases in turns._runner.offered] == [["g_1"], ["g_1", "g_2"], ["g_2"]]
    assert turns.reads == [["g_1"], ["g_2"]]


def test_a_goal_whose_evidence_moved_since_the_pass_is_not_asked_about(turns):
    turns.goals["g_1"]["evidence_seq"] = 8
    turns.told = [(_stall(1), "no_answer", ()), (_stall(9), "no_answer", ())]
    turns.round()
    assert turns._runner.offered == [[]], "moved, and gone"


def test_what_the_runner_says_is_for_the_person_for_an_hour(turns, monkeypatch):
    turns.round()
    turns._runner.say("the budget is spent")
    assert turns.lines() == ["the budget is spent"]
    now = time.time()
    monkeypatch.setattr(review_turns.time, "time", lambda: now + review_turns.SHOWN_FOR + 1)
    assert turns.lines() == []


@pytest.mark.parametrize("record, looks", [('{"current": {"state": "reserved"}}', True), ('{"current": null}', False),
                                           ("{", True), (None, False)])
def test_switched_off_only_a_turn_left_open_is_looked_after_and_once(tmp_path, switch, record, looks):
    if record is not None:
        (tmp_path / review_turns.FILE).write_text(record)
    turns = ReviewTurns(SimpleNamespace(dir=tmp_path), SimpleNamespace(passes=1), hub=_NoHub, make=_Runner)
    assert turns.due() is looks
    if looks:
        turns.round()
        turns._runner.did = "off"
        turns.round()
        assert not turns.due() and turns._runner is None


def test_no_step_begins_after_a_stop(turns):
    turns.round()
    turns.stop()
    assert turns._runner.stopped and not turns.due() and turns.round() is None and turns.at_rest.is_set()


def test_switched_off_nothing_that_could_start_a_program_is_loaded(tmp_path):
    code = ("import sys\nfrom types import SimpleNamespace as S\nfrom collab.client.review_turns import ReviewTurns\n"
            "t = ReviewTurns(S(dir=sys.argv[1]), None, hub=None)\nassert not t.due()\n"
            "print([m for m in sys.modules if m.split('.')[-1] in ('turn_runner', 'cli_reasoner', 'reasoner', 'worker_runtime')])")
    out = subprocess.run([sys.executable, "-c", code, str(tmp_path)], capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "[]", out.stdout + out.stderr
