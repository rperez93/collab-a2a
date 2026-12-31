"""R3.13's first pass (`client/refine.py`), against a real hub, with a scripted reasoner and no CLI.

A short, clear request becomes its goal and an ambiguous one a question, with the handler's
agent not woken; everything else goes to the agent, as every request does with the pass
off. The faults looked for: a turn whose answer does more than it was asked; an action
carried out on a request that has changed; somebody's words settled who could not have
set that goal; a request held back from the agent for good; a turn paid for twice.
"""
from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest

from collab import logcap
from collab.client import daemon as d, intake, intake_notices, paid_turn as PT, reasoner as R, refine as F
from collab.client.hub_client import HubClient, HubError, OpRefused
from collab.client.paid_turn import Settings
from collab.server.policy import DEFAULT_SESSION_POLICY
from test_a_request_asks_one_question_and_wakes_nobody_while_it_waits import QUESTION, WORDS, team  # noqa: F401
from test_a_request_asks_one_question_and_wakes_nobody_while_it_waits import here_only
from test_every_model_turn_has_an_outcome_record import traced  # noqa: F401 – a fixture
from whole_daemon import World as Whole

OBJECTIVE, CHECKS = "tidy the changelog", ["it is in order of date"]
USED = {"input": 5000, "output": 60}


class Died(BaseException):
    """The process ends here."""


class Scripted:
    """Fills in the form with the ids it was given, as a model does. A step is (kind, more fields),
    a whole step of `FakeReasoner`, or a list of either as the actions."""

    def __init__(self, *steps):
        self.steps, self.turns, self.meanwhile = list(steps), [], lambda: None

    def run(self, turn):
        self.turns.append(turn)
        step = self.steps.pop(0) if self.steps else ready()
        self.meanwhile()
        if isinstance(step, dict):
            return R.FakeReasoner([step]).run(turn)
        given = [{"action_id": f"a{n}", "kind": kind, "intake": turn.context["intake"], **more}
                 for n, (kind, more) in enumerate(step if isinstance(step, list) else [step])]
        return R.FakeReasoner([R.answer(given, "because", usage=dict(USED))]).run(turn)


def ready(**more):
    return ("intake.ready", {"objective": OBJECTIVE, "acceptance": CHECKS, **more})


def clarify(**more):
    return ("intake.clarify", {"question_id": "q_x", "question": f"which one? {QUESTION}", "recommendation": "the API", **more})


class World(Whole):
    def __init__(self, live, tmp_path):
        self.live, self.store, self.people, self.now, self.away = live, live["store"], {}, 0.0, False
        self.on, self.first, self.tmp, self.wall = Settings(on=True), True, tmp_path, 0.0      # `now` moves the story, `wall` the clock alone
        self.policy()
        self.profiles = {n: self.member(n, tmp_path / n) for n in ("ann", "hal", "bob")}

    def policy(self, mode="shared", **more):
        limits = {**DEFAULT_SESSION_POLICY["limits"], "reasoning_turns_per_hour": more.pop("turns", 100)}
        self.store.set_policy(mode, set_by="test", body={"policy": {**DEFAULT_SESSION_POLICY, "limits": limits}}, **more)

    def hub(self):
        if self.away:
            raise HubError("away")
        return HubClient(self.live["base"], "hal-token")

    def refining(self, reasoner, **kw):
        return F.Refining(self.profiles["hal"], hub=self.hub, reasoner=lambda chosen: reasoner, read=lambda: self.on,
                          first=lambda: self.first, clock=lambda: time.time() + self.now + self.wall,
                          steady=lambda: time.monotonic() + self.now, lock=self.tmp / "lock", **kw)

    def request(self, text=f"please {WORDS}", who="ann", to="hal"):
        """It is made, and its event reaches hal's daemon."""
        made = self.op(who, "intake.create", {"text": text}, **({"target": {"participant": self.people[to].id}} if to else {}))["intake_id"]
        intake.remember(self.profiles["ann"], made, role="requester", revision=1, state="received")
        intake_notices.note_event(self.profiles["hal"], {"kind": "intake.create", "body": {"id": made}},
                                  self.people[who].id, self.people[to].id if to else "")
        return made

    def lines(self):
        """What hal's daemon would put to its agent now, and marks as shown."""
        with HubClient(self.live["base"], "hal-token") as hub:
            due = intake_notices.pass_once(self.profiles["hal"], hub, {self.people["ann"].id: "ann"})
        return due

    def show(self, refining):
        shown = [(i, k, line) for i, k, line in self.lines() if not refining.holds(i)]
        for made, key, _ in shown:
            intake_notices.mark(self.profiles["hal"], made, key)
        return shown

    def row(self, made, who="ann"):
        with HubClient(self.live["base"], f"{who}-token") as hub:
            return hub.intake(made)

    def row_of(self, refining, made):
        return refining._record["requests"].get(made, {})

    def goals(self):
        with self.store._lock:
            return [json.loads(r[0]) for r in self.store._db.execute("SELECT record FROM goals")]

    def ledger(self):
        with self.store._lock:
            return [r[0] for r in self.store._db.execute("SELECT state FROM turn_reservations ORDER BY at")]

    def codes(self):
        logcap.flush()
        path = self.profiles["hal"].dir / "worker.log"
        return [json.loads(x).get("code") for x in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
def world(live_server, monkeypatch, tmp_path):
    for limiter in live_server["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    return World(live_server, tmp_path)


# --- the two things it does ---------------------------------------------------------------------

def test_a_clear_request_is_its_goal_after_one_turn_and_the_agent_is_told_of_no_request(world):
    made, model = world.request(), Scripted()
    refining = world.refining(model)
    assert world.show(refining) == [] and refining.holds(made)
    assert refining.tick() == PT.Result("asked", "goal.set")
    row, [goal] = world.row(made), world.goals()
    assert row["state"] == "committed" and row["brief"] == {"objective": OBJECTIVE, "acceptance": CHECKS}
    assert (goal["objective"], goal["acceptance"], goal["target"]["participant"]) == (OBJECTIVE, CHECKS, world.people["hal"].id)
    assert world.ledger() == ["settled"] and len(model.turns) == 1
    assert [refining.tick().did for _ in range(20)] == ["idle"] * 20 and world.show(refining) == []
    [turn] = model.turns
    assert turn.context["text"] == f"please {WORDS}" and turn.allowed == {"intake.clarify", "intake.ready"}
    kept = b"".join(p.read_bytes() for p in (world.profiles["hal"].dir / n for n in ("turns-refine.json", "worker.log", "intakes.json")))
    assert WORDS.encode() not in kept and OBJECTIVE.encode() not in kept


def test_a_first_pass_leaves_one_record(world, traced):  # noqa: F811
    world.request()
    refining = world.refining(Scripted())
    for _ in range(4):
        refining.tick()
    assert [(r["outcome"], r["tokens_in"], r["tokens_out"]) for r in traced()] == [("action", 5000, 60)]


def test_an_ambiguous_one_is_asked_about_once_and_settled_on_the_answer(world):
    """And while nobody answers: no turn, no reservation, no line."""
    made, model = world.request(), Scripted(clarify(), ready())
    refining = world.refining(model)
    assert refining.tick() == PT.Result("asked", "intake.clarify")
    [question] = world.row(made)["questions"]
    assert QUESTION in question["question"] and question["recommendation"] == "the API" and question["question_id"] != "q_x"
    # What a pass that read the hub just before the question leaves behind: it started the
    # clock that the answer is timed by, and an answer hours later was «too long».
    intake.remember(world.profiles["hal"], made, state="refining")
    assert refining.tick().did == "waiting"
    for _ in range(50):
        world.now += 3600
        assert refining.tick().did == "idle" and world.show(refining) == []
    assert len(model.turns) == 1 and world.ledger() == ["settled"]
    world.op("ann", "intake.respond", {"intake": {"id": made, "revision": 1}, "question_id": question["question_id"], "answer": "the API"})
    assert world.show(refining) == [], "the answer was put to an agent that knows of no question"
    assert refining.tick() == PT.Result("asked", "goal.set")
    assert model.turns[1].allowed == {"intake.ready"} and model.turns[1].context["asked"][0]["answer"] == "the API"
    assert len(world.goals()) == 1 and world.show(refining) == [] and world.ledger() == ["settled"] * 2


# --- what is not carried out --------------------------------------------------------------------

@pytest.mark.parametrize("step,code", [
    ([ready(), clarify()], "too_many"), ([ready(), ready()], "too_many"), ([], "nothing_proposed"),
    (ready(ownership={"mode": "exclusive"}), "malformed"), (ready(target={"participant": "p_bob"}), "malformed"),
    (ready(depends_on=["g_1"]), "not_asked_for"), (ready(acceptance=[]), "no_checks"),
    (ready(intake={"id": "in_other", "revision": 1}), "another_request"), (ready(intake={"id": "", "revision": 1}), "malformed"),
    (("goal.set", {"objective": "x"}), "malformed"), (("launch.request", {"agent_kind": "codex", "brief": "x"}), "malformed"),
    (("wake.request", {"reason": "goal"}), "malformed"), (R.malformed("{not json\n"), "malformed"), (R.crash(), "unavailable"),
    (R.refuse("rate_limit"), "refused")])
def test_anything_but_one_of_the_two_forms_does_nothing_and_the_agent_has_the_request(world, step, code):
    made = world.request()
    before = world.store.max_seq()
    refining = world.refining(Scripted(step))
    assert refining.tick().did == "handed"
    row = world.row(made)
    assert row["state"] == "refining" and row["questions"] == [] and world.goals() == []
    assert world.codes()[-1] == code
    kinds = [json.loads(e)["body"]["op"]["kind"] for e, in world.store._db.execute(
        "SELECT payload FROM events WHERE kind = 'op' AND seq > ?", (before,)).fetchall()]
    assert set(kinds) <= {"intake.claim", "budget.reserve", "budget.settle", "budget.release"}
    [(_, key, line)] = world.show(refining)
    assert key == "yours:1" and "claimed for you" in line and f"collab intake show {made}" in line and WORDS not in line
    assert [refining.tick().did for _ in range(5)] == ["idle"] * 5 and world.show(refining) == []
    assert len(world.ledger()) == 1, "asked again after a turn that was thrown away"


def test_a_step_that_names_somebody_is_refused_here_too():
    """The contract refuses it before this is reached. Were it to let one through, nobody is named."""
    said = {"action_id": "a1", "kind": "intake.ready", "body": {"intake": {"id": "in_1", "revision": 1}, "objective": "o", "acceptance": ["c"]}}
    row = {"id": "in_1", "revision": 1}
    assert F.Refining._judge(SimpleNamespace(actions=(said,)), row) == (said, "ok")
    for more in ({"target": {"participant": "p_bob"}}, {"expected_revision": 1}):
        assert F.Refining._judge(SimpleNamespace(actions=({**said, **more},)), row) == (None, "not_asked_for")


def test_a_second_question_is_not_asked(world):
    made = world.request()
    refining = world.refining(Scripted(clarify(), clarify()))
    refining.tick()
    world.op("ann", "intake.respond", {"intake": {"id": made, "revision": 1},
                                       "question_id": world.row(made)["questions"][0]["question_id"], "answer": "both"})
    world.show(refining)
    assert refining.tick().did == "handed" and len(world.row(made)["questions"]) == 1
    [(_, key, _)] = world.show(refining)
    assert key == "yours:1"


@pytest.mark.parametrize("kind", ["ready", "clarify"])
@pytest.mark.parametrize("what", ["changed", "cancelled", "settled by its agent", "asked by its agent", "policy"])
def test_an_action_is_dropped_when_what_it_was_decided_on_has_moved(world, what, kind):
    made, model = world.request(), Scripted(ready() if kind == "ready" else clarify())
    ref = {"id": made, "revision": 1}
    model.meanwhile = {
        "changed": lambda: world.op("ann", "intake.create", {"text": "another thing", "supersedes": ref}),
        "cancelled": lambda: world.op("ann", "intake.cancel", {"intake": ref}),
        "settled by its agent": lambda: world.op("hal", "intake.ready", {"intake": ref, "objective": "mine", "acceptance": ["c"]}),
        "asked by its agent": lambda: world.op("hal", "intake.clarify", {"intake": ref, "question_id": "q_1", "question": "mine?"}),
        "policy": lambda: world.policy("single", orchestrator_id=world.people["hal"].id)}[what]
    refining = world.refining(model)
    refining.tick()
    row = world.row(made)
    if what == "policy" and kind == "clarify":
        assert len(row["questions"]) == 1                   # a question needs nobody's permission
        return
    assert world.goals() == [] and [q["question"] for q in row["questions"]] in ([], ["mine?"])
    assert (row["brief"] or {}).get("objective") != OBJECTIVE and "moved" in world.codes()


# --- whose request, and which -------------------------------------------------------------------

def test_the_request_of_somebody_who_could_not_set_the_goal_is_never_settled(world):
    """Single mode: only hal may. ann's request may be asked about, and is then the agent's."""
    world.policy("single", orchestrator_id=world.people["hal"].id)
    made, model = world.request(), Scripted(ready())
    refining = world.refining(model)
    assert refining.tick().did == "handed" and model.turns[0].allowed == {"intake.clarify"}
    assert world.row(made)["state"] == "refining" and world.goals() == []
    second = world.request("another")
    model.steps = [clarify()]
    refining.tick()
    world.op("ann", "intake.respond", {"intake": {"id": second, "revision": 1},
                                       "question_id": world.row(second)["questions"][0]["question_id"], "answer": "yes"})
    world.show(refining)
    assert refining.tick() == PT.Result("handed", "not_theirs_to_commit") and len(model.turns) == 2


@pytest.mark.parametrize("snapshot,may", [
    ({"mode": "shared"}, True), ({"mode": "single", "orchestrator_id": "p_ann"}, True),
    ({"mode": "single", "orchestrator_id": "p_hal"}, False), ({"mode": "legacy"}, False), ({}, False),
    ({"mode": "shared", "participants": []}, False), ({"mode": ["shared"]}, False)])
def test_who_could_have_committed_it_is_the_policys_to_say(snapshot, may):
    assert F.may_commit({"participants": [{"id": "p_ann"}], **snapshot}, "p_ann") is may


@pytest.mark.parametrize("then", ["settles it", "gives up"])
def test_a_request_changed_while_the_pass_has_it_is_asked_about_anew_and_no_news_to_the_agent(world, then):
    """Two turns more, on what it says now; and the agent hears at most that it is his."""
    made, model = world.request(), Scripted(clarify(), ready() if then == "settles it" else [])
    refining = world.refining(model)
    refining.tick()
    new = {"kind": "intake.create", "body": {"id": made, "supersedes": {"id": made, "revision": 1}}}
    world.op("ann", "intake.create", {**new["body"], "text": "the frontend, then"})
    intake_notices.note_event(world.profiles["hal"], new, world.people["ann"].id, world.people["hal"].id)
    assert world.show(refining) == []
    assert refining.tick().did == ("asked" if then == "settles it" else "handed")
    assert model.turns[1].context["text"] == "the frontend, then" and "asked" not in model.turns[1].context
    assert [k for _, k, _ in world.show(refining)] == ([] if then == "settles it" else ["yours:2"])
    assert len(world.goals()) == (then == "settles it")


def test_one_request_changed_again_and_again_does_not_take_the_hour(world):
    """Two turns for each revision, and as many revisions as one likes: one requester took 12 turns of 12, and the next
    member's honest request had none (review R26-7)."""
    world.policy(turns=12)
    made, model = world.request(), Scripted(*[clarify() for _ in range(12)])
    refining, told = world.refining(model), []
    for revision in range(1, 9):
        for _ in range(3):
            refining.tick()
            told += [k.partition(":")[0] for _, k, _ in world.show(refining)]
        new = {"kind": "intake.create", "body": {"id": made, "supersedes": {"id": made, "revision": revision}}}
        world.op("ann", "intake.create", {**new["body"], "text": f"no, number {revision}"})
        intake_notices.note_event(world.profiles["hal"], new, world.people["ann"].id, world.people["hal"].id)
    assert len(model.turns) == F.IN_ALL == 3 and refining._record["requests"][made]["with"] == "agent"
    assert told[0] == "yours" and set(told[1:]) == {"changed"}, "the agent has it, and its later changes"
    model.steps = [ready()]
    world.request("an honest one", who="bob")
    assert refining.tick() == PT.Result("asked", "goal.set") and len(world.goals()) == 1


def test_the_answer_to_a_question_about_a_changed_request_goes_to_the_agent(world):
    """One turn for a change: the question may be asked, and its answer is the agent's to read."""
    made, model = world.request(), Scripted(clarify(), clarify(), ready())
    refining = world.refining(model)
    refining.tick()
    new = {"kind": "intake.create", "body": {"id": made, "supersedes": {"id": made, "revision": 1}}}
    world.op("ann", "intake.create", {**new["body"], "text": "the frontend, then"})
    intake_notices.note_event(world.profiles["hal"], new, world.people["ann"].id, world.people["hal"].id)
    assert refining.tick() == PT.Result("asked", "intake.clarify")
    asked = world.row(made)["questions"][-1]["question_id"]
    world.op("ann", "intake.respond", {"intake": {"id": made, "revision": 2}, "question_id": asked, "answer": "all of it"})
    world.show(refining)
    assert refining.tick() == PT.Result("handed", "enough") and len(model.turns) == 2 and world.goals() == []


def test_a_request_to_the_team_and_one_the_agent_was_told_of_are_left_alone(world):
    world.request(to="")
    made = world.request("told already")
    intake_notices.mark(world.profiles["hal"], made, "new:1")
    model = Scripted()
    refining = world.refining(model)
    assert refining.tick().did == "idle" and not refining.holds(made) and model.turns == [] and world.ledger() == []


def test_a_request_too_long_for_a_turn_goes_to_the_agent_whole(world):
    """Never cut. At the default cap, with what claude's own prompt is taken to be."""
    model = Scripted()
    refining = world.refining(model)
    made = world.request("x" * 4000)
    assert refining.tick() == PT.Result("handed", "too_large")
    assert model.turns == [] and world.ledger() == [] and world.row(made)["text"] == "x" * 4000
    assert [k for _, k, _ in world.show(refining)] == ["yours:1"]
    text = "y" * 1500
    world.request(text)
    assert refining.tick().status == "goal.set" and model.turns[0].context["text"] == text
    world.request("z" * 1790)                               # beside a goal now, and that is what is left out
    assert refining.tick().status == "goal.set" and model.turns[1].context["text"] == "z" * 1790
    world.request("short")
    refining.tick()
    assert ["session_goal" in t.context for t in model.turns] == [False, False, True]


# --- off, away, stopped, dead -------------------------------------------------------------------

@pytest.mark.parametrize("reasoner_on,first", [(False, True), (True, False), (False, False)])
def test_with_either_switch_off_a_hundred_requests_are_what_they_always_were(world, reasoner_on, first, monkeypatch):
    """The same lines, the same record byte for byte, and nothing started, asked or written."""
    world.on, world.first = Settings(on=reasoner_on), first
    refining = F.Refining(world.profiles["hal"], hub=lambda: pytest.fail("the hub was asked"), read=lambda: world.on,
                          first=lambda: world.first, reasoner=lambda chosen: pytest.fail("a model was asked for"))
    root = world.profiles["hal"].dir
    for n in range(100):
        intake.remember(world.profiles["hal"], f"in_{n:04d}", role="candidate", requester_id="p_ann", revision=1, state="received")
    before = {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}
    lines = world.lines()
    assert len(lines) == intake.MAX_KEPT and not any(refining.holds(i) for i, _, _ in lines)
    assert not refining.wanted() and {refining.tick().did for _ in range(100)} == {"off"}
    assert {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()} == before
    assert all("asks you to handle a request. Take it with" in line for _, _, line in lines)


def test_it_is_off_where_nobody_has_set_it():
    assert F.first_pass() is False


@pytest.mark.parametrize("why", ["stopped", "no_cli", "no_room", "paused"])
def test_where_no_turn_can_run_the_request_is_not_even_claimed(world, why):
    made, model = world.request(), Scripted()
    refining = world.refining(model)
    if why == "stopped":
        (world.profiles["hal"].dir / PT.STOPPED).write_text("{}")
    elif why == "paused":
        world.op("bob", "assignments.pause", {"reason": "freeze"})
    else:
        model.own_tokens = lambda: None if why == "no_cli" else 9_500
    assert refining.tick() == PT.Result("handed", why)
    [(_, key, line)] = world.show(refining)
    assert key == "new:1" and "Take it with" in line and world.ledger() == [] and world.row(made)["handler_id"] == ""


def test_with_the_budget_spent_the_agent_has_it_at_once(world):
    world.policy(turns=1)
    refining = world.refining(Scripted())
    world.request()
    assert refining.tick().status == "goal.set"
    world.request("the next")
    assert refining.tick() == PT.Result("handed", "spent") and [k for _, k, _ in world.show(refining)] == ["yours:1"]
    world.request("and the next")
    assert refining.tick() == PT.Result("handed", "waiting") and [k for _, k, _ in world.show(refining)] == ["new:1"]


@pytest.mark.parametrize("why", ["away", "elsewhere"])
def test_the_agents_line_does_not_wait_for_good(world, why):
    made, model = world.request(), Scripted()
    refining, other = world.refining(model), world.refining(Scripted())
    if why == "away":
        world.away = True
    else:
        assert other._lock()
    assert refining.holds(made)
    for _ in range(5):
        assert refining.tick().did in ("waiting", "elsewhere") and refining.holds(made)
        world.now += 30
    world.now += 60
    assert not refining.holds(made) and refining.tick() == PT.Result("handed", "too_long") and model.turns == []
    world.away = False
    assert [k for _, k, _ in world.show(refining)] == ["new:1"]


def test_switched_off_with_a_request_claimed_the_agent_is_told_of_it(world):
    made = world.request()
    refining = world.refining(Scripted(clarify()))
    refining.tick()
    world.first = False
    assert refining.wanted() and refining.tick().did == "off" and not refining.holds(made) and not refining.wanted()
    world.op("ann", "intake.respond", {"intake": {"id": made, "revision": 1},
                                       "question_id": world.row(made)["questions"][0]["question_id"], "answer": "both"})
    assert "yours:1" in [k for _, k, _ in world.show(refining)]


def _changes(world, made, revision=1):
    """Its requester says it anew, and the event of that is here."""
    ref = {"id": made, "revision": revision}
    world.op("ann", "intake.create", {"text": f"please another thing {revision}", "supersedes": ref})
    intake_notices.note_event(world.profiles["hal"], {"kind": "intake.create", "body": {"id": made, "supersedes": ref}},
                              world.people["ann"].id, world.people["hal"].id)


#: What makes a step give a request up before it has read the hub. FOUR OF THE SEVEN ARE SET BY HAND and do not come about as in life: the time that is over,
#: the CLI that is missing, the reasoner that stopped, and the wait after a refused turn.
GIVES_UP = {
    "switched off": lambda world, refining, model, patch: setattr(world, "on", Settings(on=False)),
    "a monitor armed": lambda world, refining, model, patch: setattr(world, "first", False),
    "its time is over": lambda world, refining, model, patch: patch.setattr(refining, "_in_time", lambda *a: False),
    "no CLI": lambda world, refining, model, patch: patch.setattr(model, "own_tokens", lambda: None, raising=False),
    "the reasoner stopped": lambda world, refining, model, patch: patch.setattr(type(refining), "halted", property(lambda self: "stopped")),
    "after a refused turn": lambda world, refining, model, patch: setattr(refining, "_not_before", refining._clock() + 1e6),
    "the session paused": lambda world, refining, model, patch: world.op("ann", "assignments.pause", {"reason": "lunch"}),
    "": lambda *a: None}


@pytest.mark.parametrize("why", GIVES_UP, ids=[why or "it goes on" for why in GIVES_UP])
@pytest.mark.parametrize("changed", ["not at all", "with its question asked", "once claimed", "before the claim, and the read after it fails", "before the claim, and killed after it"])
def test_a_request_that_was_changed_before_it_is_handed_over_is_told_once(world, monkeypatch, changed, why):
    """NOBODY WAS TOLD, FOR GOOD: 28 of 28, and in 2.5.0 and 2.5.1 as well. One that was NOT changed has its line once, as before. The line of its own was refused for the old revision, which the pass still had, and
    «changed» stood marked as said for the new one, by the hand-over itself or by the pass's own claim. Where the pass goes on there is no line at all."""
    made, model, claim, read = world.request(), Scripted(*[clarify()] * (changed == "with its question asked")), intake.claim, HubClient.intake
    refining = world.refining(model)
    if changed == "with its question asked":
        assert refining.tick().status == "intake.clarify"
        _changes(world, made)
    elif changed in ("once claimed", "not at all"):
        refining._put(made)
        claim(world.profiles["hal"], made)
        refining._put(made, claimed=True)
        if changed == "once claimed":
            _changes(world, made)
    else:
        def fails(self, intake_id):
            monkeypatch.setattr(HubClient, "intake", read)
            raise HubError("away")

        def claims(*a, **k):
            done = claim(*a, **k)
            if changed.endswith("killed after it"):
                raise Died
            monkeypatch.setattr(HubClient, "intake", fails)
            return done
        _changes(world, made)
        monkeypatch.setattr(intake, "claim", claims)
        if changed.endswith("killed after it"):
            with pytest.raises(Died):
                refining.tick()
            refining = world.refining(model)
        else:
            assert refining.tick().did == "waiting"
        monkeypatch.setattr(intake, "claim", claim)
    revision = 1 if changed == "not at all" else 2
    assert world.show(refining) == [] and world.row(made)["revision"] == revision
    GIVES_UP[why](world, refining, model, monkeypatch)
    told = []
    for _ in range(4):
        refining.tick()
        told += [key for _, key, _ in world.show(refining)]
        world.now += 3600
    assert told == ([f"yours:{revision}"] if why else []) and len(world.goals()) == (0 if why else 1)
    if why:
        _changes(world, made, revision)
        assert [key for _, key, _ in world.show(refining)] == [f"changed:{revision + 1}"], "and of the next change as of any"


@pytest.mark.parametrize("settled", [False, True], ids=["to be settled", "settled"])
@pytest.mark.parametrize("why", ["the hub says that it has a goal", "switched off"])
def test_an_agent_that_is_given_a_request_with_a_goal_reads_which_it_is(world, monkeypatch, why, settled):
    """A listener killed between making the goal and noting it; then its requester changes the request. The agent was told of a request, and nothing of the goal
    that runs; and of one that is settled, that it «has no goal yet». The words are those of «changed», from one place."""
    made, refining, over = world.request(), world.refining(Scripted()), F.Refining._over
    monkeypatch.setattr(F.Refining, "_over", lambda *a, **k: (_ for _ in ()).throw(Died()))
    with pytest.raises(Died):
        refining.tick()
    monkeypatch.setattr(F.Refining, "_over", over)
    goal = world.row(made)["goal_id"]
    _changes(world, made)
    refining = world.refining(Scripted())
    if why == "switched off":
        world.on = Settings(on=False)
    assert refining.tick() == (PT.Result("off") if why == "switched off" else PT.Result("handed", "has_a_goal"))
    if settled:
        world.op("hal", "intake.ready", {"intake": {"id": made, "revision": 2}, "objective": "mine", "acceptance": ["c"]})
    [(_, key, line)] = world.show(refining)
    words = f" It has become goal {goal}: `collab goal set --intake {made}` changes that goal, or, if it was cancelled, makes a new one (then with `--to NAME`)."
    assert goal and key == "yours:2" and line.endswith(words) and "no goal yet" not in line and ("It is settled." in line) is settled
    _changes(world, made, 2)
    [(_, key, line)] = world.show(refining)
    assert key == "changed:3" and line.endswith(words)


@pytest.mark.parametrize("cancelled", [False, True])
def test_what_the_line_says_of_its_goal_is_so_whether_it_stands_or_was_cancelled(world, cancelled):
    """Followed as it was written, «changes it» made a new goal beside a cancelled one, with nobody to do it."""
    from collab import goal_cli
    made, refining, hal = world.request(), world.refining(Scripted()), world.people["hal"].id
    assert refining.tick().status == "goal.set"
    goal = world.row(made)["goal_id"]
    if cancelled:
        world.op("ann", "goal.cancel", {"goal_id": goal, "reason": "no longer"}, expected_revision=1)
    _changes(world, made)
    [(_, key, line)] = world.show(refining)
    assert key == "changed:2" and f"It has become goal {goal}: `collab goal set --intake {made}` changes that goal, or, if it was cancelled, makes a new one" in line
    world.op("hal", "intake.ready", {"intake": {"id": made, "revision": 2}, "objective": "mine", "acceptance": ["c"]})
    now = {row["goal_id"]: row["revision"] for row in world.goals()}
    said = goal_cli.run(SimpleNamespace(goal_action="set", intake=made, to="hal" if cancelled else None, json=False), world.profiles["hal"])
    after = {row["goal_id"]: (row["revision"], (row.get("target") or {}).get("participant")) for row in world.goals()}
    assert said == 0 and list(now) == [goal]
    if cancelled:
        [new] = set(after) - {goal}
        assert after[goal][0] == now[goal] and after[new] == (1, hal)
    else:
        assert after == {goal: (2, hal)}


def test_a_request_that_newer_ones_pushed_out_is_told_of_as_the_pass_knows_it(world):
    """Switched off meanwhile: it is handed over before it is put back into `intakes.json`, and the pass alone knows its revision."""
    made, refining = world.request(), world.refining(Scripted())
    _changes(world, made)
    refining._put(made, revision=2)
    intake.claim(world.profiles["hal"], made)
    refining._put(made, claimed=True)
    for n in range(intake.MAX_KEPT):
        intake.remember(world.profiles["hal"], f"in_newer{n}", state="cancelled", notified=["cancelled"])
    assert made not in intake.known(world.profiles["hal"])
    world.on = Settings(on=False)
    assert refining.tick().did == "off" and [key for _, key, _ in world.show(refining)] == ["yours:2"]


def test_a_request_is_told_of_where_the_hub_is_behind_what_was_known_here(world):
    """A new host that began from a copy without the last change. And changed again there, that is told.

    A STAND-IN AND NO TAKEOVER: revision 2 is written into `intakes.json` by hand, and the hub, which has 1, is the same one all the time."""
    made, refining = world.request(), world.refining(Scripted())
    refining._put(made)
    intake.claim(world.profiles["hal"], made)
    refining._put(made, claimed=True)
    intake.remember(world.profiles["hal"], made, revision=2, state="refining")
    world.on = Settings(on=False)
    assert refining.tick().did == "off" and [key for _, key, _ in world.show(refining)] == ["yours:1"]
    _changes(world, made)
    assert [key for _, key, _ in world.show(refining)] == ["yours:2"] and world.show(refining) == []


@pytest.mark.parametrize("status,code", [(429, "rate_limited"), (404, "http_404"), (403, "not_permitted"), (409, "stale_term")])
def test_a_read_refused_for_the_moment_does_not_lose_a_claimed_request(world, monkeypatch, status, code):
    """Any refusal was «no longer ours»: a hub that said «ask again in a minute» once had the request
    forgotten here, claimed there, and never put to the agent."""
    made, model = world.request(), Scripted()
    refining, reads = world.refining(model), HubClient.intake

    def refused(self, intake_id):
        raise OpRefused(status, code, "not now")
    monkeypatch.setattr(HubClient, "intake", refused)
    assert refining.tick().did == "waiting" and world.row_of(refining, made)["with"] == "pass"
    for _ in range(3):
        assert refining.tick().did == "waiting"
    monkeypatch.setattr(HubClient, "intake", reads)
    assert refining.tick().status == "goal.set" and len(world.goals()) == 1


def test_a_read_refused_for_good_puts_the_request_to_the_agent(world, monkeypatch):
    made = world.request()
    refining, reads = world.refining(Scripted()), HubClient.intake
    monkeypatch.setattr(HubClient, "intake", lambda self, intake_id: (_ for _ in ()).throw(OpRefused(429, "rate_limited", "x")))
    assert refining.tick().did == "waiting"
    world.now += F.HOLD + 1
    assert not refining.holds(made), "a step was at work on it, and has ended"
    assert refining.tick() == PT.Result("handed", "too_long")
    monkeypatch.setattr(HubClient, "intake", reads)
    assert [k for _, k, _ in world.show(refining)] == ["yours:1"]


@pytest.mark.parametrize("hangs", [False, True])
@pytest.mark.parametrize("which", ["the one that asks", "the one after the answer"])
def test_a_request_is_not_put_to_the_agent_while_a_step_is_at_work_on_it(world, which, hangs):
    """The step had begun in time, and the time ran out in the middle: hal's agent was told «take it with `collab intake claim`», or that ann had answered
    and to settle it, and the same step then asked ann, or made the goal. The same work twice (seen on a slow machine). One that hangs is another thing."""
    made, model = world.request(), Scripted(clarify(), ready())
    refining = world.refining(model)
    assert refining.holds(made)                             # its time begins
    if which != "the one that asks":
        assert refining.tick().status == "intake.clarify"
        world.op("ann", "intake.respond", {"intake": {"id": made, "revision": 1}, "question_id": world.row(made)["questions"][0]["question_id"], "answer": "the API"})
        intake.remember(world.profiles["hal"], made, state="refining")
        assert refining.holds(made)
    real, seen = refining._lock, []

    def slow():
        world.now += F.HOLD * (2 if hangs else 1) + 1       # the time has been looked at already: now the turn, or the hub, is slow
        seen.append(([key for _, key, _ in world.lines()], refining.holds(made)))
        return real()
    refining._lock = slow
    assert refining.tick().did == "asked"
    [(due, held)] = seen
    assert due and held is not hangs, "there was a line to keep back"
    refining._lock = real
    if not hangs:
        assert world.show(refining) == [], "and it is told of neither afterwards"


async def test_a_line_is_not_typed_for_what_a_step_did_between_the_two_looks(world, monkeypatch):
    """The listener read what had been shown, a step made the goal, and `holds` said that nobody has the request any more: «take it with `collab intake
    claim`», of a request that was a goal by then."""
    made, refining = world.request(), world.refining(Scripted())
    with HubClient(world.live["base"], "hal-token") as hub:
        due = intake_notices.pass_once(world.profiles["hal"], hub, {})
    assert [key for _, key, _ in due] == ["new:1"]
    daemon, put, holds, looked = d.Daemon.__new__(d.Daemon), [], refining.holds, []
    daemon.profile, daemon._waking, daemon._refining, daemon._intake_due = world.profiles["hal"], None, refining, list(due)
    daemon.waker = SimpleNamespace(last_attempt=0.0, failed_at=0.0, last_delivery=0.0, config=lambda: SimpleNamespace(enabled=True))

    async def wake(batch, line):
        put.append(line)
    daemon._wake = wake

    def between(intake_id):
        looked.append(refining.tick().status)               # what had been shown is read already
        return holds(intake_id)
    monkeypatch.setattr(refining, "holds", between)
    assert not await daemon._maybe_intake_notice()
    assert looked == ["goal.set"] and put == [] and daemon._intake_due == [] and len(world.goals()) == 1


def test_what_a_step_did_is_marked_as_shown_before_its_request_is_let_go(world, monkeypatch):
    """THE LISTENER'S SECOND LOOK RESTS ON THIS ORDER (`_over`). Let go first, the request was nobody's for a moment, with its line unmarked: the agent
    would be told to claim what was a goal already."""
    made, refining, marked = world.request(), world.refining(Scripted()), []
    keep = refining._keep

    def lets_go(**changed):
        if made in refining._record["requests"] and made not in changed.get("requests", {made: 1}):
            marked.append("new:1" in (intake.known(world.profiles["hal"])[made].get("notified") or []))
        return keep(**changed)
    monkeypatch.setattr(refining, "_keep", lets_go)
    assert refining.tick().status == "goal.set"
    assert marked == [True]


@pytest.mark.parametrize("where", ["before its claim", "after its claim", "after the answer", "after a change"])
def test_the_agent_is_told_after_six_minutes_of_a_step_where_there_is_a_line(world, where):
    """Begun at the end of its three minutes, a step has six of its own; the turn is counted in the middle and does not begin them anew. Claimed by the pass
    there is no line before the step has ended. WHAT IS LEFT, known: a step that wakes up after all goes on with what the agent was told of."""
    made, looks, told = world.request(), [], []
    asked = where in ("after the answer", "after a change")
    model = Scripted(clarify(), ready()) if asked else Scripted()
    refining = world.refining(model)
    if asked:
        assert refining.tick().status == "intake.clarify"
    if where == "after the answer":
        world.op("ann", "intake.respond", {"intake": {"id": made, "revision": 1}, "question_id": world.row(made)["questions"][0]["question_id"], "answer": "the API"})
        intake.remember(world.profiles["hal"], made, state="refining")
    if where == "after a change":
        world.op("ann", "intake.create", {"text": "please another thing", "supersedes": {"id": made, "revision": 1}})
        intake_notices.note_event(world.profiles["hal"], {"kind": "intake.create", "body": {"id": made, "supersedes": {"id": made, "revision": 1}}},
                                  world.people["ann"].id, world.people["hal"].id)
    began, in_time, real = refining._steady(), refining._in_time, refining._lock
    assert refining.holds(made)
    world.now += F.HOLD - 2

    def look(intake_id, turns):
        looks.append(refining._at)
        return in_time(intake_id, turns)

    def hangs():
        assert refining.holds(made)
        for _ in range(int(3 * F.HOLD)):
            if not refining.holds(made):
                break
            world.now += 1
        assert 2.9 * F.HOLD < refining._steady() - began < 3 * F.HOLD + 5
        told.extend(key.partition(":")[0] for _, key, _ in world.show(refining))

    def slow():
        if where == "before its claim":
            hangs()
        else:
            world.now += 1.6 * F.HOLD                       # so that the turn is counted late in the step
        return real()
    refining._in_time, refining._lock = look, slow
    if where != "before its claim":
        model.meanwhile = hangs
    assert refining.tick().status == "goal.set" and looks[0] == made
    assert told == {"before its claim": ["new"], "after its claim": [], "after the answer": ["a"], "after a change": ["changed"]}[where]
    assert len(world.goals()) == 1 and world.show(refining) == []


def test_a_step_makes_no_more_requests_of_the_hub_than_is_said(world, monkeypatch):
    """The counts that `holds` names: each of them may take as long as an answer may."""
    import httpx
    _, model, calls, send = world.request(), Scripted(), [], httpx.Client.send

    def counts(self, request, *a, **kw):
        calls.append(request.url.path)
        return send(self, request, *a, **kw)
    monkeypatch.setattr(httpx.Client, "send", counts)
    refining, at = world.refining(model), []
    model.meanwhile, commit = lambda: at.append(len(calls)), refining._commit
    refining._commit = lambda _: PT.Result("waiting")       # the hub does not answer just then
    assert refining.tick().did == "waiting"
    refining._commit, first = commit, len(calls)
    assert refining.tick().status == "goal.set"
    before, goal = at[0], len(calls) - first
    assert before <= 13 and goal <= 10


@pytest.mark.parametrize("by", [-2, 3_600], ids=["put back by two seconds", "put forward by an hour"])
def test_a_clock_that_is_set_in_the_middle_of_a_step_gives_its_request_to_nobody(world, by):
    """Put back, it said at once that the time was over: the agent was told of the request, and the step asked ann or made the goal, well inside its time."""
    made, model, seen = world.request(), Scripted(), []
    refining = world.refining(model)
    assert refining.holds(made)

    def is_set():
        world.wall += by
        seen.append((refining._in_time(made, 0), refining.holds(made)))
    model.meanwhile = is_set
    assert refining.tick().status == "goal.set"
    assert seen == [(False, True)], "by the clock on the wall it was over"
    assert world.show(refining) == [] and len(world.goals()) == 1


class Looked(F.Refining):
    """Something happens right behind one of the things that the LISTENER looks at: whether a step is at work, or the time."""
    between, behind = None, ""

    def _seen(self, what):
        if self.between is not None and what == self.behind and threading.current_thread() is threading.main_thread():
            happens, self.between = self.between, None
            happens()

    @property
    def _at(self):
        found = self.__dict__.get("at", "")
        self._seen("the mark")
        return found

    @_at.setter
    def _at(self, intake_id):
        self.__dict__["at"] = intake_id

    def _in_time(self, intake_id, turns):
        found = super()._in_time(intake_id, turns)
        self._seen("the time")
        return found


@pytest.mark.parametrize("does", ["makes the goal", "asks"])
@pytest.mark.parametrize("step", ["begins", "ends"])
@pytest.mark.parametrize("behind", ["the mark", "the time"])
def test_a_step_that_begins_or_ends_while_the_listener_looks_is_seen(world, behind, step, does):
    """Each order of the two looks let the line out in one of these: `_at` first where a step began between them, the time first where one had asked ann."""
    made, refining = world.request(), world.refining(Scripted(ready() if does == "makes the goal" else clarify()))
    refining.__class__, refining.behind = Looked, behind
    assert refining.holds(made)
    entered, on, real = threading.Event(), threading.Event(), refining._lock

    def waits():
        entered.set()
        assert on.wait(30)
        return real()
    refining._lock = waits
    at_work = threading.Thread(target=refining.tick)

    def begins():
        at_work.start()
        assert entered.wait(30)
        world.now += 1

    def ends():
        on.set()
        at_work.join(30)
    if step == "begins":
        world.now += F.HOLD - 0.5
        refining.between = begins
    else:
        begins()
        world.now += F.HOLD
        refining.between = ends
    try:
        held = refining.holds(made)
        marked = "new:1" in (intake.known(world.profiles["hal"])[made].get("notified") or [])
        assert refining.between is None and (held or marked), "the line would be typed"
    finally:
        on.set()
        at_work.join(30)
    if does == "asks":
        assert len(world.row(made)["questions"]) == 1 and world.show(refining) == []


@pytest.mark.parametrize("killed", ["before it had written anything down", "in its turn, with the request claimed"])
def test_a_listener_killed_in_the_middle_of_a_step_keeps_no_request_from_the_agent(world, killed):
    """What says that a step is at work is in its process and nowhere else: there is no record of it to clear, of this boot or another. The next listener
    has its own three minutes from its first look, and with no step that ends the agent has the request then."""
    made, model = world.request(), Scripted()
    first = world.refining(model)

    def dies(*_):
        assert first._at == made
        raise Died
    if killed.startswith("in its turn"):
        model.meanwhile = dies
    else:
        first._lock = dies
    with pytest.raises(Died):
        first.tick()
    second = world.refining(Scripted())
    world.now += 5 * F.HOLD                                 # however long nobody was there
    assert second.holds(made)                               # its first look
    world.now += F.HOLD - 1
    assert second.holds(made)
    world.now += 2
    assert not second.holds(made)
    told = [k for _, k, _ in world.show(second)]
    second.tick()
    told += [k for _, k, _ in world.show(second)]
    assert told == (["yours:1"] if killed.startswith("in its turn") else ["new:1"]) and world.goals() == []
    assert second.tick().did == "idle" and world.show(second) == []


@pytest.mark.parametrize("then", ["on", "off", "stopped"])
@pytest.mark.parametrize("dies", ["before it is known here", "before it is written down", "never: the answer is lost"])
def test_a_claim_that_landed_is_ours_whatever_died_after_it(world, monkeypatch, dies, then):
    """The claim was recorded at the hub and not yet here. The next run was told that the request is
    not open, took that for somebody else's, and the agent never heard of a request it handles."""
    made, real, written = world.request(), intake.claim, intake.remember

    def claim(profile, intake_id, revision=None):
        if dies == "before it is known here":
            monkeypatch.setattr(intake, "remember", lambda *a, **kw: (_ for _ in ()).throw(Died()))
        real(profile, intake_id, revision)
        if dies.startswith("never"):
            raise intake.IntakeError("no answer from the hub yet")
        raise Died
    monkeypatch.setattr(intake, "claim", claim)
    if dies.startswith("never"):
        assert world.refining(Scripted()).tick().status == "goal.set"
        return
    with pytest.raises(Died):
        world.refining(Scripted()).tick()
    monkeypatch.setattr(intake, "claim", real)
    monkeypatch.setattr(intake, "remember", written)
    assert world.row(made)["handler_id"] == world.people["hal"].id
    model = Scripted()
    refining = world.refining(model)
    if then == "on":
        assert refining.tick().status == "goal.set" and len(world.goals()) == 1 and world.show(refining) == []
        return
    if then == "off":
        world.first = False
        assert refining.tick().did == "off"
    else:
        (world.profiles["hal"].dir / PT.STOPPED).write_text("{}")
        assert refining.tick() == PT.Result("handed", "stopped")
    [(_, key, line)] = world.show(refining)
    assert made in line and key in ("yours:1", "new:1") and model.turns == []
    assert intake.claim(world.profiles["hal"], made) and world.show(refining) == [], "told again of what it has taken"


def test_a_run_that_dies_in_its_turn_pays_once_and_the_agent_has_the_request(world):
    made, model = world.request(), Scripted()

    def dies():
        raise Died
    model.meanwhile = dies
    with pytest.raises(Died):
        world.refining(model).tick()
    after = Scripted()
    refining = world.refining(after)
    assert refining.tick() == PT.Result("handed", "enough") and after.turns == []
    assert world.ledger() == ["settled"] and [k for _, k, _ in world.show(refining)] == ["yours:1"]
    assert world.row(made)["state"] == "refining"


def test_a_run_that_dies_between_the_brief_and_the_goal_commits_it_after_and_pays_nothing(world, monkeypatch):
    made = world.request()
    with monkeypatch.context() as m:
        m.setattr(F.Refining, "_commit", lambda *a: (_ for _ in ()).throw(Died()))
        with pytest.raises(Died):
            world.refining(Scripted()).tick()
    assert world.row(made)["state"] == "ready" and world.goals() == []
    after = Scripted()
    refining = world.refining(after)
    assert refining.tick().status == "goal.set" and after.turns == [] and len(world.goals()) == 1
    assert world.show(refining) == [] and world.ledger() == ["settled"]


@pytest.mark.parametrize("crash", [False, True])
@pytest.mark.parametrize("what", ["policy", "removed", "settled by its agent"])
def test_the_goal_is_not_set_when_its_requester_may_no_longer_set_one_or_the_brief_is_anothers(world, monkeypatch, what, crash):
    """Asked again at the goal itself, which is what runs. The hub cannot object: the operation is
    the handler's own. And a brief that its AGENT settled is the agent's to give to whom it meant."""
    made = world.request()

    def meanwhile():
        if what == "policy":
            world.policy("single", orchestrator_id=world.people["hal"].id)
        elif what == "removed":
            world.store.revoke(world.people["ann"].id)
        else:
            world.op("hal", "intake.ready", {"intake": {"id": made, "revision": 1}, "objective": "for bob", "acceptance": ["c"]})
    commit, submit = F.Refining._commit, F.Refining._submit
    with monkeypatch.context() as m:
        if what == "settled by its agent":                  # the pass dies as it is about to say «ready»
            def died(self, kind, *a, **kw):
                raise Died
            m.setattr(F.Refining, "_submit", died)
        else:
            def then(self, *a):
                meanwhile()
                if crash:
                    raise Died
                return commit(self, *a)
            m.setattr(F.Refining, "_commit", then)
        refining = world.refining(Scripted())
        if crash or what == "settled by its agent":
            with pytest.raises(Died):
                refining.tick()
        else:
            refining.tick()
    assert submit is F.Refining._submit
    if what == "settled by its agent":
        meanwhile()
    if crash or what == "settled by its agent":
        world.lines()
        refining = world.refining(Scripted())
        refining.tick()
    assert world.goals() == [] and world.row(made, "hal")["state"] == "ready"
    [(_, key, line)] = world.show(refining)
    assert key == "yours:1" and "has no goal yet" in line


def test_a_policy_changed_after_the_last_look_and_before_the_goal_leaves_no_goal(world, monkeypatch):
    """The gap that was left (R13b-2). The goal names the policy it was decided under, and the hub
    checks that inside its commit."""
    made, submit = world.request(), F.Refining._submit

    def then(self, kind, *a, **kw):
        if kind == "goal.set":
            world.policy("single", orchestrator_id=world.people["hal"].id)
        return submit(self, kind, *a, **kw)
    monkeypatch.setattr(F.Refining, "_submit", then)
    refining = world.refining(Scripted())
    assert refining.tick() == PT.Result("handed", "not_committed")
    assert world.goals() == [] and world.row(made)["state"] == "ready"
    [(_, key, line)] = world.show(refining)
    assert key == "yours:1" and "has no goal yet" in line
    assert refining.tick().did == "idle" and world.goals() == []


def test_a_requester_removed_after_the_last_look_leaves_no_goal_and_a_line_that_can_be_followed(world, monkeypatch, capsys):
    from collab import goal_cli
    made, submit = world.request(), F.Refining._submit

    def then(self, kind, *a, **kw):
        if kind == "goal.set":
            world.store.revoke(world.people["ann"].id)
        return submit(self, kind, *a, **kw)
    monkeypatch.setattr(F.Refining, "_submit", then)
    refining = world.refining(Scripted())
    assert refining.tick() == PT.Result("handed", "requester_gone") and world.goals() == []
    with HubClient(world.live["base"], "hal-token") as hub:
        here = {p["id"]: p["name"] for p in hub.bounded_snapshot()["participants"]}
        [(_, key, line)] = [x for x in intake_notices.pass_once(world.profiles["hal"], hub, here) if x[0] == made]
    assert key == "yours:1" and "has left the session" in line and "collab goal set" not in line, line
    # An agent that tries all the same reads what happened, and what can be done.
    assert goal_cli.run(SimpleNamespace(goal_action="set", intake=made, to=None, json=False), world.profiles["hal"]) == 1
    said = capsys.readouterr()
    said = " ".join((said.out + said.err).split())
    assert "requester_gone" in said and "has been removed from the session" in said and "collab intake show ID" in said


def test_a_request_changed_between_its_brief_and_its_goal_is_begun_anew(world, monkeypatch):
    """It has no brief then, and that came out of the tick as a TypeError."""
    made, commit, once = world.request(), F.Refining._commit, []

    def then(self, *a):
        if not once:
            once.append(1)
            world.op("ann", "intake.create", {"text": "the frontend", "supersedes": {"id": made, "revision": 1}})
        return commit(self, *a)
    monkeypatch.setattr(F.Refining, "_commit", then)
    model = Scripted(ready(), ready(objective="the frontend"))
    refining = world.refining(model)
    assert refining.tick() == PT.Result("asked", "moved") and world.goals() == []
    assert refining.tick().status == "goal.set" and [g["objective"] for g in world.goals()] == ["the frontend"]
    assert model.turns[1].context["text"] == "the frontend"


def test_a_request_that_waits_for_its_answer_is_not_forgotten_for_newer_ones(world):
    """64 are kept, here and among this machine's requests. Its answer was then put to an agent
    that had asked nothing, and the pass had let go of it."""
    made, hal = world.request(), world.profiles["hal"]
    refining = world.refining(Scripted(clarify(), ready()))
    assert refining.tick().status == "intake.clarify"
    for n in range(2 * intake.MAX_KEPT):
        intake.remember(hal, f"in_{n:04d}", role="candidate", requester_id="p_ann", revision=1, state="received", notified=["new:1"])
        refining._put(f"in_{n:04d}", **{"with": "agent"})
    assert len(refining._record["requests"]) <= F.REMEMBERED and made not in intake.known(hal)
    refining.tick()
    assert refining._record["requests"][made]["with"] == "pass" and made in intake.known(hal)
    world.op("ann", "intake.respond", {"intake": {"id": made, "revision": 1},
                                       "question_id": world.row(made)["questions"][0]["question_id"], "answer": "both"})
    assert [i for i, _, _ in world.show(refining) if i == made] == []
    assert refining.tick().status == "goal.set"


def test_it_has_a_bounded_number_of_requests_under_way_and_the_agent_the_others(world):
    refining = world.refining(Scripted(*[clarify()] * F.UNDER_WAY))
    for n in range(F.UNDER_WAY):
        world.request(f"request {n}")
        assert refining.tick().status == "intake.clarify"
    made = world.request("one more")
    assert refining.tick() == PT.Result("handed", "enough_under_way") and world.row(made)["handler_id"] == ""
    assert [(i, k) for i, k, _ in world.show(refining)] == [(made, "new:1")]


def test_a_request_cancelled_while_it_waits_is_no_news_to_an_agent_that_never_heard_of_it(world):
    made = world.request()
    refining = world.refining(Scripted(clarify()))
    refining.tick()
    world.op("ann", "intake.cancel", {"intake": {"id": made, "revision": 1}})
    world.lines()                                           # the daemon's pass learns of it
    refining.tick()
    assert world.show(refining) == [] and refining._record["requests"] == {}


def test_the_log_of_it_is_shown_by_collab_reasoning(world):
    from collab import reasoning_cli
    world.request()
    refining = world.refining(Scripted([]))
    refining.tick()
    logcap.flush()
    turns = reasoning_cli._turns(world.profiles["hal"].dir)
    assert [(t["did"], t["code"]) for t in turns] == [("refined", "nothing_proposed"), ("handed", "nothing_proposed")]
    found = reasoning_cli.gather(world.profiles["hal"], world.hub)
    assert found["turns"] == turns and WORDS not in json.dumps(found)


# --- in the daemon ------------------------------------------------------------------------------

def wire(monkeypatch, made):
    """The daemon's own wiring; `made(daemon)` is the pass it is given, or None for the one it makes itself."""
    real = d.Daemon._make_refining
    monkeypatch.setattr(d.Daemon, "_make_refining", lambda daemon: made(daemon) or real(daemon))
    monkeypatch.setattr(d.Daemon, "_refine_on", lambda daemon: True)
    monkeypatch.setattr(d.Daemon, "REFINE_EVERY", 0.0)      # the clock of these tests is moved, the scheduler's is not


@here_only
def test_in_whole_daemons_the_agent_is_handed_the_goal_and_nothing_before_it(team, monkeypatch):  # noqa: F811
    """Three daemons. A clear request: hal's agent is handed one line in all, the goal. An
    ambiguous one: ann has one question, and until she answers nothing at all happens."""
    model = Scripted(ready(), clarify(), ready(objective="review the API pull requests"))
    # NO STORY OF THE TIME IT HAS: its three minutes are some four seconds of ours, in which a loaded machine does not get through a step.
    monkeypatch.setattr(F, "HOLD", 3_600.0)

    def refining(daemon):
        if daemon.profile.name != "hal":
            return None                                     # as it comes, with both settings off
        return F.Refining(daemon.profile, hub=lambda: HubClient(team.live["base"], "hal-token"), reasoner=lambda c: model,
                          read=lambda: Settings(on=True), first=lambda: True, clock=team.clock.time, lock=team.home / "lock")
    wire(monkeypatch, refining)

    def life(daemons):
        ann, hal = team.profiles["ann"], team.people["hal"].id
        intake.create(ann, "tidy the changelog", to=hal)
        team.until(lambda: team.handed("hal", OBJECTIVE), "the goal before its holder")
        [(kind, line)] = team.typed("hal")
        assert kind == "goal" and 'asked for by "ann" in request in_' in line and "A model read the request for you" in line
        assert 'from "hal"' not in line and "their words" not in line, "it told hal that hal had asked (review R26-6)"
        # Done and verified: left quiet, its reviewer would rightly ask about it.
        first = team.op("hal", "goal.complete", {"goal_id": team.rows("SELECT goal_id FROM goals")[0][0], "revision": 1, "evidence": [
            {"id": "e1", "kind": "commit", "sha": "abc1234"}]})["goal_id"]
        team.op("bob", "goal.verify", {"goal_id": first, "revision": 1, "result": "verified"})
        made = intake.create(ann, "review the pull requests", to=hal)["id"]
        team.until(lambda: team.lines("ann", QUESTION), "the question before the person who asked")
        team.quiet(daemons)
        typed, done, turns = {n: team.typed(n) for n in daemons}, team.operations(), team.reservations()
        team.pass_time(daemons, 6 * 3600, 600)
        assert ({n: team.typed(n) for n in daemons}, team.operations(), team.reservations()) == (typed, done, turns)
        asked = intake.show(ann, made)["questions"][0]["question_id"]
        intake.answer(ann, made, asked, "the API")
        team.until(lambda: team.lines("hal", "review the API pull requests"), "the second goal")
        team.quiet(daemons)

    team.live_with(life, 200)
    assert [kind for kind, _ in team.typed("hal")] == ["goal", "goal"] and len(model.turns) == 3
    assert len(team.lines("ann", QUESTION)) == 1 and team.typed("bob") == []


@here_only
def test_an_acknowledgement_that_came_too_late_is_told_to_no_agent(team, monkeypatch):  # noqa: F811
    """Between hal's two goals its agent was typed «Collab request: your goal.ack request op_… was refused by the hub», seen on a slow machine: the listener's
    own word, of which the first try had no answer, met a goal that was verified by then. It is nobody's request, and each line is a turn that is paid for."""
    from collab.client.operations import Outbox
    model, verified = Scripted(ready()), []
    send = HubClient.submit_op

    def slow(self, op, *a, **kw):
        # UNTIL THE GOAL IS VERIFIED, and not the first try alone: a second that went out before that was taken, and nothing was refused.
        if op["kind"] == "goal.ack" and not verified:
            raise HubError("no answer in time")
        return send(self, op, *a, **kw)
    monkeypatch.setattr(HubClient, "submit_op", slow)

    def refining(daemon):
        return None if daemon.profile.name != "hal" else F.Refining(
            daemon.profile, hub=lambda: HubClient(team.live["base"], "hal-token"), reasoner=lambda c: model, read=lambda: Settings(on=True),
            first=lambda: True, clock=team.clock.time, lock=team.home / "lock")
    wire(monkeypatch, refining)
    refused = []

    def life(daemons):
        intake.create(team.profiles["ann"], "tidy the changelog", to=team.people["hal"].id)
        team.until(lambda: team.handed("hal", OBJECTIVE), "the goal before its holder")
        first = team.op("hal", "goal.complete", {"goal_id": team.rows("SELECT goal_id FROM goals")[0][0], "revision": 1, "evidence": [
            {"id": "e1", "kind": "commit", "sha": "abc1234"}]})["goal_id"]
        team.op("bob", "goal.verify", {"goal_id": first, "revision": 1, "result": "verified"})
        verified.append(first)
        box = Outbox(team.profiles["hal"].dir)

        def late():
            with box._db() as db:
                refused[:] = db.execute("SELECT op_id FROM ops WHERE state='refused' AND background=1").fetchall()
            return refused
        team.until(late, "the acknowledgement refused")
        team.pass_time(daemons, 1_200)
        team.quiet(daemons)
        assert box.untold() == [] and box.figures()["not_run"] == []
    team.live_with(life, 200)
    assert refused and [kind for kind, _ in team.typed("hal")] == ["goal"], team.typed("hal")


async def test_a_request_that_the_pass_has_holds_up_no_line_behind_it(world):
    daemon = d.Daemon.__new__(d.Daemon)
    daemon.profile, daemon._waking, put = world.profiles["hal"], None, []
    asked = SimpleNamespace(last_attempt=0.0, failed_at=0.0, last_delivery=0.0, config=lambda: SimpleNamespace(enabled=True))
    daemon.waker = asked

    async def wake(batch, line):
        put.append(line)
        asked.last_delivery += 1
    daemon._wake = wake
    held = {"in_held"}
    daemon._refining = SimpleNamespace(holds=lambda made: made in held)
    daemon._intake_due = [("in_held", "new:1", "held"), ("in_next", "new:1", "next")]
    assert await daemon._maybe_intake_notice()
    await daemon._waking
    assert put == ["next"] and not await daemon._maybe_intake_notice() and len(daemon._intake_due) == 1
    held.clear()                                            # given up, or `HOLD` went by
    assert await daemon._maybe_intake_notice()
    await daemon._waking
    assert put == ["next", "held"] and not daemon._intake_due


async def test_off_it_is_not_made_nor_what_a_model_is_called_through_loaded(world, monkeypatch):
    """Every daemon loaded the reasoner at its start, for a pass that is off."""
    import sys
    from collab import runtime_settings
    real, chosen = runtime_settings.get, {}
    monkeypatch.setattr(runtime_settings, "get", lambda name: chosen.get(name, real(name)))
    monkeypatch.delitem(sys.modules, "collab.client.reasoner")
    daemon = d.Daemon.__new__(d.Daemon)
    daemon.profile, daemon._hub_client = world.profiles["hal"], world.hub
    chosen["orchestration_refine"] = "first-pass"
    assert await daemon._the_refining() is None and "collab.client.reasoner" not in sys.modules, "both settings, or none"
    (daemon.profile.dir / F.Refining.FILE).write_text("{}")
    assert await daemon._the_refining() is not None, "an earlier run left something"
    (daemon.profile.dir / F.Refining.FILE).unlink()
    daemon._refining = None
    chosen["orchestration_reasoner"] = "cli"
    assert (await daemon._the_refining()).wanted()


def test_with_a_monitor_armed_the_agent_has_every_request_and_the_pass_none(world, monkeypatch):
    """`collab listen` shows each request itself: the agent and the pass would settle the same one."""
    from collab.client import refine
    armed = []
    monkeypatch.setattr(d, "watchers", lambda profile: armed)
    monkeypatch.setattr(refine, "first_pass", lambda: True)
    daemon = d.Daemon.__new__(d.Daemon)
    daemon.profile = world.profiles["hal"]
    daemon._hub_client = world.hub
    refining, model = daemon._make_refining(), Scripted(clarify())
    refining._read, refining._reasoner, refining._lock_at = lambda: world.on, lambda chosen: model, world.tmp / "lock"
    first = world.request("before it was armed")
    assert refining.holds(first) and refining.tick().status == "intake.clarify"
    armed.append(4242)
    assert not refining.holds(first) and refining.wanted() and refining.tick().did == "off"
    assert refining._record["requests"][first]["with"] == "agent"
    second = world.request("and after")
    assert not refining.holds(second) and not refining.wanted() and len(model.turns) == 1


def test_only_a_goal_of_the_pass_itself_is_said_to_be_one(world):
    """Not one that the agent settled itself, one of another revision of the request, nor one that somebody else set."""
    from collab.client import goal_delivery as G
    hal, ann, names = world.profiles["hal"], world.people["ann"].id, {world.people["ann"].id: "ann"}

    def row(issuer=hal.participant_id, revision=1, of=1, objective=OBJECTIVE):
        return {"goal_id": "g_1", "revision": revision, "issuer": issuer, "intake": json.dumps({"id": "in_1", "revision": of}),
                "brief": json.dumps({"objective": objective, "acceptance": CHECKS})}
    intake.remember(hal, "in_1", role="handler", requester_id=ann)
    assert G.first_passed(hal, row(), names) == ""
    intake.remember(hal, "in_1", first_pass=F.made_as(1, {"objective": OBJECTIVE, "acceptance": CHECKS}))
    assert G.first_passed(hal, row(), names) == '"ann"' and "no record of" in G.first_passed(hal, row(), {})
    assert [G.first_passed(hal, one, names) for one in (row(issuer=ann), row(revision=2), row(of=2), row(objective="mine"))] == [""] * 4


def test_an_agent_that_no_goal_can_be_typed_to_is_told_of_every_request(world):
    """Its wake a command of its own (`codex-exec`, `claude-exec`, `agy`): the request was made a goal that nobody could
    hand over, and the agent heard of neither (review R26-5)."""
    from collab import wake
    refining, root = world.refining(Scripted()), world.profiles["hal"].dir
    first = world.request("before the wake was armed")
    assert refining.holds(first)
    wake.write_config(root, wake.WakeConfig(command=["/usr/bin/true", "{line}"]))
    assert not refining.holds(first) and refining.tick().did == "off"
    made = world.request()
    assert not refining.holds(made) and refining.tick().did == "off" and world.ledger() == [] and world.goals() == []
    assert {i for i, _, _ in world.show(refining)} == {first, made}
    wake.write_config(root, wake.WakeConfig(command=["collab", "wake", "deliver", "--to", "tmux", "--target", "%0", "--expect-pid", "7",
                                                     "--expect-command", "claude"]))
    assert refining._on(world.on)


async def test_a_stop_ends_the_turn_that_runs_and_waits_for_it(world):
    """A daemon that left at once would leave the CLI running, and paid for."""
    import asyncio
    import threading
    daemon, ended = d.Daemon.__new__(d.Daemon), threading.Event()
    daemon.profile, daemon._check_intakes = world.profiles["hal"], lambda: None
    daemon._make_refining = lambda: SimpleNamespace(tick=lambda: (ended.wait(20), PT.Result("asked"))[1], stop=ended.set)
    daemon._refine_on = lambda: True
    assert await daemon._the_refining() is daemon._refining is not None
    running = asyncio.create_task(daemon._refine_pass())
    while daemon._refine_at_rest.is_set():
        await asyncio.sleep(0.01)
    daemon._refining.stop()
    assert await asyncio.to_thread(daemon._refine_at_rest.wait, 3.0)
    await running
