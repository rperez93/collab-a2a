"""A connection is lost as the first pass sends its question, its brief or the goal (`refine._submit`, `intake_notices.on_its_way`).

ITS AGENT HAD THE SAME WORK TWICE: the step took the loss for «not recorded» and gave the request to the agent, and seconds later the listener's outbox sent
the goal of it, or the person had the question as well. Now the request is handed over at once, as before, and the one line that says so waits for as long as
the write may still arrive: six minutes at the most, by the time alone. THE FAULT TO LOOK FOR IS THE OTHER ONE, a request that nobody is told of.
"""
from __future__ import annotations

import contextlib
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest

from collab.client import intake, intake_notices, operations, refine as F
from collab.client.hub_client import HubClient, HubError
from collab.client.paid_turn import Settings
from test_a_request_is_settled_by_a_first_pass_or_goes_to_the_agent import (  # noqa: F401 – `team` and `world` are fixtures
    GIVES_UP, OBJECTIVE, QUESTION, Died, Scripted, _changes, clarify, here_only, ready, team, wire, world)

SENDS = ("intake.clarify", "intake.ready", "goal.set")
TAKEN = pytest.mark.parametrize("taken", [False, True], ids=["never arrived", "answer lost"])


@pytest.fixture
def clock(monkeypatch):
    """The one clock of this machine, the outbox's and the hub's with it: `clock.ahead` moves it."""
    real, moved = time.time, SimpleNamespace(ahead=0.0)
    monkeypatch.setattr(time, "time", lambda: real() + moved.ahead)
    return moved


def _loses(monkeypatch, kind, taken=False, times=1, how=HubError):
    """The next `times` of `kind` that hal sends get no answer; `taken`: the hub has them all the same."""
    real, lost = HubClient.submit_op, []

    def sends(self, op, *a, **k):
        if op["kind"] == kind and len(lost) < times:
            lost.append(op["op_id"])
            if taken:
                real(self, op, *a, **k)
            raise how("the connection was lost")
        return real(self, op, *a, **k)
    monkeypatch.setattr(HubClient, "submit_op", sends)
    return lost


def _goes_first(monkeypatch, kind, who, lost):
    """Two may send what is in the outbox: the step, which has just put it there, and the listener's own sender, which looks every three seconds. `who` has the
    first attempt at `kind`. LEFT TO CHANCE THE LOSS HIT THE SENDER ONCE IN EIGHT, in a test whose clock runs ahead: it sent once more, the step read
    «recorded» and went on, and the test waited for a line that is rightly never made."""
    due, attempt = operations.Outbox.due, operations._first_attempt

    def leaves_it(self, **more):
        return [one for one in due(self, **more) if lost or self.get(one)["op"].get("kind") != kind]

    def stands_still(profile, box, op, row):
        began = time.monotonic()
        while op["kind"] == kind and not lost and time.monotonic() - began < 20:
            time.sleep(0.01)
        return attempt(profile, box, op, row)
    if who == "the step":
        monkeypatch.setattr(operations.Outbox, "due", leaves_it)
    else:
        monkeypatch.setattr(operations, "_first_attempt", stands_still)


def _outbox(world):
    return operations.Outbox(world.profiles["hal"].dir)


def _sends_again(world):
    """What hal's listener does every three seconds."""
    with HubClient(world.live["base"], "hal-token") as hub:
        return [operations.send(_outbox(world), one, hub, background=True)["state"] for one in _outbox(world).due(now=time.time() + 61)]


def _told(world, refining):
    return [key.rpartition(":q_")[0] or key for _, key, _ in world.show(refining)]


def _lost(world, monkeypatch, kind, taken=False, **how):
    """A request whose first pass has just lost its write, and what is its agent's now."""
    made = world.request()
    refining = world.refining(Scripted(clarify() if kind == "intake.clarify" else ready()))
    assert _told(world, refining) == []
    lost = _loses(monkeypatch, kind, taken, **how)
    assert refining.tick().did == "handed" and lost
    return made, refining


def _answers(world, made):
    [question] = [q for q in world.row(made)["questions"] if not q.get("answer")]
    world.op("ann", "intake.respond", {"intake": {"id": made, "revision": 1}, "question_id": question["question_id"], "answer": "the API"})


# --- the write lands ----------------------------------------------------------------------------

@here_only
@TAKEN
@pytest.mark.parametrize("kind", ["intake.clarify", "goal.set"])
def test_one_lost_connection_gives_an_agent_no_work_twice(team, monkeypatch, kind, taken):  # noqa: F811
    """Three whole listeners, and nothing sent again by hand. It was `['goal', 'intake', 'goal']`: told that the request is its own, and a second later the
    goal of it. After a question the agent has the request with the answer to it, and nothing before."""
    model, lost = Scripted(clarify() if kind == "intake.clarify" else ready()), _loses(monkeypatch, kind, taken)
    _goes_first(monkeypatch, kind, "the step", lost)
    wire(monkeypatch, lambda daemon: None if daemon.profile.name != "hal" else F.Refining(
        daemon.profile, hub=lambda: HubClient(team.live["base"], "hal-token"), reasoner=lambda c: model, read=lambda: Settings(on=True),
        first=lambda: True, clock=team.clock.time, lock=team.home / "lock"))

    def life(daemons):
        ann = team.profiles["ann"]
        made = intake.create(ann, "review the pull requests", to=team.people["hal"].id)["id"]
        if kind == "goal.set":
            team.until(lambda: team.handed("hal", OBJECTIVE), "the goal before its holder")
        else:
            team.until(lambda: team.lines("ann", QUESTION), "the question before the person who asked")
            team.quiet(daemons)
            assert team.typed("hal") == []
            intake.answer(ann, made, intake.show(ann, made)["questions"][0]["question_id"], "the API")
            team.until(lambda: team.lines("hal", "the API"), "the answer before its handler")
        team.quiet(daemons)
    team.live_with(life, 200)
    typed = [kind for kind, _ in team.typed("hal")]
    assert len(lost) == 1 and len(model.turns) == 1
    assert typed == ["goal"] if kind == "goal.set" else set(typed) == {"intake"} and len(team.lines("ann", QUESTION)) == 1, team.typed("hal")


@here_only
@TAKEN
@pytest.mark.parametrize("kind", SENDS)
def test_where_the_listeners_sender_had_it_first_the_pass_goes_on_and_the_work_is_done_once(team, monkeypatch, kind, taken):  # noqa: F811
    """The same loss, and nothing was lost for the step: the sender sent it once more, and the step reads that it is recorded. So the request stays the pass's,
    which takes the person's answer itself. The agent is typed the goal, once, and nothing else.

    GREEN WITHOUT THE LINE BEING HELD BACK TOO: it proves nothing of that. It is here so that this road stays as it is; what the holding mends where the sender
    goes first is asked by the next one."""
    model, lost = Scripted(*([clarify(), ready()] if kind == "intake.clarify" else [ready()])), _loses(monkeypatch, kind, taken)
    _goes_first(monkeypatch, kind, "the sender", lost)
    wire(monkeypatch, lambda daemon: None if daemon.profile.name != "hal" else F.Refining(
        daemon.profile, hub=lambda: HubClient(team.live["base"], "hal-token"), reasoner=lambda c: model, read=lambda: Settings(on=True),
        first=lambda: True, clock=team.clock.time, lock=team.home / "lock"))

    def life(daemons):
        ann = team.profiles["ann"]
        made = intake.create(ann, "review the pull requests", to=team.people["hal"].id)["id"]
        if kind == "intake.clarify":
            team.until(lambda: team.lines("ann", QUESTION), "the question before the person who asked")
            intake.answer(ann, made, intake.show(ann, made)["questions"][0]["question_id"], "the API")
        team.until(lambda: team.handed("hal", OBJECTIVE), "the goal before its holder")
        team.quiet(daemons)
    team.live_with(life, 200)
    asked = kind == "intake.clarify"
    assert len(lost) == 1 and [kind for kind, _ in team.typed("hal")] == ["goal"], team.typed("hal")
    assert len(team.rows("SELECT goal_id FROM goals")) == 1 and len(model.turns) == 1 + asked and len(team.lines("ann", QUESTION)) == asked


@pytest.mark.parametrize("kind", SENDS)
def test_where_the_sender_had_it_first_and_hangs_the_agent_is_not_told_before_it_lands(world, monkeypatch, kind):  # noqa: F811
    """The step waits for as long as the sender may have it in hand, gives up, and hands the request over; then the sender's attempt lands. The agent was told at
    once, and the goal or the question came all the same."""
    made, attempt, submit = world.request(), operations._first_attempt, HubClient.submit_op
    in_hand, lands, sender = threading.Event(), threading.Event(), threading.Thread(target=lambda: _sends_again(world))
    # NO RACE WITH A CLOCK: the sender holds it for as long as this test runs, and only the step's own waiting is short. With one half second for both, a step
    # that came 0.7 s late found it free and sent it itself.
    monkeypatch.setattr(operations, "LEASE", 600.0)

    def sends(self, op, *a, **k):
        if op["kind"] == kind and threading.current_thread() is sender:
            in_hand.set()
            assert lands.wait(30)
        return submit(self, op, *a, **k)

    def comes_second(profile, box, op, row):
        if op["kind"] == kind:
            sender.start()
            assert in_hand.wait(30)
            monkeypatch.setattr(operations, "LEASE", 0.2)
        return attempt(profile, box, op, row)
    monkeypatch.setattr(HubClient, "submit_op", sends)
    monkeypatch.setattr(operations, "_first_attempt", comes_second)
    refining = world.refining(Scripted(clarify() if kind == "intake.clarify" else ready()))
    assert _told(world, refining) == []
    did, before = refining.tick().did, _told(world, refining)
    lands.set()
    sender.join(30)
    assert (did, before) == ("handed", []), "it may still arrive"
    assert _told(world, refining) == (["yours:1"] if kind == "intake.ready" else []) and _told(world, refining) == []
    assert world.row(made)["state"] == {"intake.clarify": "awaiting_clarification", "intake.ready": "ready", "goal.set": "committed"}[kind]


@TAKEN
@pytest.mark.parametrize("kind", SENDS)
def test_the_agent_hears_of_it_as_the_hub_has_it_once_the_write_has_its_answer(world, monkeypatch, kind, taken):  # noqa: F811
    made, refining = _lost(world, monkeypatch, kind, taken)
    assert _told(world, refining) == [], "it may still arrive"
    assert _sends_again(world) == ["recorded"]
    assert _told(world, refining) == (["yours:1"] if kind == "intake.ready" else [])
    assert len(world.goals()) == (1 if kind == "goal.set" else 0)
    if kind == "intake.clarify":
        # WORSE THAN BEFORE, known and kept: the agent had the request at once, beside the person's question. Now it hears nothing until the person has
        # answered, and nothing if they never do. So it is with every question of the first pass.
        world.now += 24 * 3600
        assert refining.tick().did == "idle" and _told(world, refining) == [] and world.row(made)["state"] == "awaiting_clarification"
        _answers(world, made)
        assert _told(world, refining) == ["yours:1", "a:1"], "two lines of one piece of work"
    assert _told(world, refining) == [] and _outbox(world).untold() == []


def test_what_lands_between_the_two_looks_leaves_no_line(world, monkeypatch):  # noqa: F811
    """THE OUTBOX IS ASKED BEFORE THE HUB. The other way round the record was read, then the goal landed, then the outbox said that it had: a line, and a goal."""
    made, refining = _lost(world, monkeypatch, "goal.set")
    read = HubClient.intake

    def reads(self, intake_id):
        row = read(self, intake_id)
        monkeypatch.setattr(HubClient, "intake", read)
        assert _sends_again(world) == ["recorded"]
        return row
    monkeypatch.setattr(HubClient, "intake", reads)
    assert _told(world, refining) == [] and world.row(made)["state"] == "committed" and _told(world, refining) == []


# --- it does not --------------------------------------------------------------------------------

@pytest.mark.parametrize("why", ["nobody sends it", "the hub takes none", "the outbox is damaged", "the outbox is held", "the hub cannot be read"])
def test_what_never_arrives_is_told_once_after_six_minutes_and_not_before(world, monkeypatch, clock, why):  # noqa: F811
    """BY THE TIME ALONE. Whatever had to answer first could fail for good, and nobody was told: four times over in the forms before this one."""
    made, refining = _lost(world, monkeypatch, "goal.set", times=99)
    held, read = None, HubClient.intake
    if why == "the outbox is damaged":
        _outbox(world).path.write_bytes(b"this is no database. " * 400)
    if why == "the outbox is held":
        held = sqlite3.connect(_outbox(world).path, isolation_level=None)
        held.execute("BEGIN EXCLUSIVE")
        monkeypatch.setattr(intake_notices, "LOOKS", 0.05)
    if why == "the hub cannot be read":
        monkeypatch.setattr(HubClient, "intake", lambda *a: (_ for _ in ()).throw(HubError("away")))
    for ahead in (0, 60, 200, 301, 330, 355):
        clock.ahead = ahead
        if why == "the hub takes none":
            _sends_again(world)
        assert _told(world, refining) == [], ahead
    clock.ahead = 361
    if why == "the hub cannot be read":
        assert _told(world, refining) == []
        monkeypatch.setattr(HubClient, "intake", read)
        clock.ahead = 4_000
    assert _told(world, refining) == ["yours:1"] and _told(world, refining) == []
    if held is not None:
        held.close()


def test_expired_is_no_answer(world, monkeypatch, clock):  # noqa: F811
    """An attempt that began at 299 s took 26. The outbox lets go of one after 20, and called it «expired» at 321: the line went out, and the goal landed at 325."""
    _, refining = _lost(world, monkeypatch, "goal.set")
    [op_id] = _outbox(world).due(now=time.time() + 61)
    clock.ahead = 299
    under_way = _outbox(world).claim(op_id)
    clock.ahead = 321
    assert _sends_again(world) == ["expired"] and _told(world, refining) == []
    with HubClient(world.live["base"], "hal-token") as hub:
        hub.submit_op(under_way["op"])
    clock.ahead = 400
    assert _told(world, refining) == [] and len(world.goals()) == 1


def test_with_no_room_in_the_outbox_the_agent_has_it_at_once(world, monkeypatch):  # noqa: F811
    world.request()
    refining, enqueue = world.refining(Scripted()), operations.Outbox.enqueue

    def full(self, op, **more):
        if op["kind"] == "intake.ready":
            raise operations.Backpressure(1_000, 1, 1.0, 0.0)
        return enqueue(self, op, **more)
    monkeypatch.setattr(operations.Outbox, "enqueue", full)
    assert refining.tick().status == "not_recorded" and _told(world, refining) == ["yours:1"]


@pytest.mark.parametrize("kind", SENDS)
def test_what_is_sent_is_noted_before_the_outbox_has_it(world, monkeypatch, kind):  # noqa: F811
    """From then on the listener's sender may send it. Killed between the two the other way round, the listener left a write that nobody knew to be on its way."""
    made, enqueue, noted = world.request(), operations.Outbox.enqueue, []

    def queues(self, op, **more):
        if op["kind"] == kind:
            sent = intake.known(world.profiles["hal"])[made].get("sent") or {}
            noted.append((sent.get("op") == op["op_id"], sent.get("revision")))
        return enqueue(self, op, **more)
    monkeypatch.setattr(operations.Outbox, "enqueue", queues)
    assert world.refining(Scripted(clarify() if kind == "intake.clarify" else ready())).tick().did == "asked"
    assert noted and set(noted) == {(True, 1)}


def test_nothing_goes_out_that_could_not_be_noted(world, monkeypatch):  # noqa: F811
    """A disk that takes no writing: sent all the same, nobody would know that it is on its way."""
    made, sent, remember, submit = world.request(), [], intake.remember, HubClient.submit_op

    def full(profile, intake_id, **fields):
        if "sent" in fields:
            raise OSError(28, "No space left on device")
        return remember(profile, intake_id, **fields)
    monkeypatch.setattr(intake, "remember", full)
    monkeypatch.setattr(HubClient, "submit_op", lambda self, op, *a, **k: sent.append(op["kind"]) or submit(self, op, *a, **k))
    refining = world.refining(Scripted())
    with pytest.raises(OSError):
        refining.tick()
    monkeypatch.setattr(intake, "remember", remember)
    assert [kind for kind in sent if not kind.startswith("budget.")] == ["intake.claim"] and refining.tick().did == "handed" and _told(world, refining) == ["yours:1"]
    assert world.row(made)["state"] == "refining"


# --- every answer of the outbox -----------------------------------------------------------------

STATES = {"queued": True, "expired": True, "recorded": False, "refused": False, "withdrawn": False, "former_host": False,
          "no such row": False, "no file": False, "damaged": True, "held": True, "no table": True}


@pytest.mark.parametrize("state", STATES)
def test_only_an_answer_or_the_time_says_that_it_is_over(tmp_path, monkeypatch, clock, state):
    """In a home whose name has everything that means something else in an address."""
    home = tmp_path / "a#b %41?mode=rwc ä"
    home.mkdir()
    box, profile = operations.Outbox(home), SimpleNamespace(dir=home)
    op = {"op_id": "op_" + "1" * 32, "kind": "goal.set", "body": {}}
    if state != "no file":
        box.enqueue(op if state != "no such row" else {**op, "op_id": "op_" + "2" * 32}, told=True)
    holder = None
    if state in operations.FINISHED:
        box.settle(op["op_id"], state, {})
    elif state == "damaged":
        box.path.write_bytes(b"this is no database. " * 400)
    elif state == "no table":
        box.path.write_bytes(b"")
    elif state == "held":
        holder = sqlite3.connect(box.path, isolation_level=None)
        holder.execute("BEGIN EXCLUSIVE")
    before = sorted(p.name for p in home.iterdir())
    local = {"sent": {"op": op["op_id"], "at": time.time(), "revision": 3}}
    for gone, may in ((0, True), (299, True), (340, True), (361, False), (100_000, False), (-60, False), (-7200, False)):
        clock.ahead, began = gone, time.monotonic()
        assert intake_notices.on_its_way(profile, local, []) == (3 if may and STATES[state] else 0), gone
        assert time.monotonic() - began < 5, "ten seconds is what a command waits"
    clock.ahead = 0
    assert intake_notices.on_its_way(profile, local, [True]) == 3, "it could not be read a moment ago"
    assert sorted(p.name for p in home.iterdir()) == before, "a look makes no file"
    if holder is not None:
        holder.close()


@pytest.mark.parametrize("sent", [None, "op_1", [], {}, {"op": "op_1"}, {"op": "op_1", "at": "now", "revision": 1}, {"op": 1, "at": 0.0, "revision": 1},
                                  {"op": "op_1", "at": float("nan"), "revision": 1}, {"op": "op_1", "at": 0.0, "revision": "1"}])
def test_a_note_of_another_shape_is_none(tmp_path, sent, clock):
    clock.ahead = -time.time()                              # so that a time of 0.0 is now
    assert intake_notices.on_its_way(SimpleNamespace(dir=tmp_path), {"sent": sent}, [True]) == 0
    assert intake_notices.on_its_way(SimpleNamespace(dir=tmp_path), {}, [True]) == 0


# --- the request moves meanwhile ----------------------------------------------------------------

def _settled_by_its_agent(world, made):
    world.op("hal", "intake.ready", {"intake": {"id": made, "revision": 1}, "objective": "mine", "acceptance": ["c"]})


def _asked_by_its_agent(world, made):
    world.op("hal", "intake.clarify", {"intake": {"id": made, "revision": 1}, "question_id": "q_mine", "question": "mine?"})


#: What the agent is told, in all: for the question, the brief and the goal, each where it never arrived and where only its answer was lost.
MOVES = {"cancelled": (lambda world, made: world.op("ann", "intake.cancel", {"intake": {"id": made, "revision": 1}}),
                       [["cancelled"], ["cancelled"], ["cancelled"], ["cancelled"], ["cancelled"], []]),
         "changed": (_changes, [["changed:2"]] * 6),
         "settled by its agent": (_settled_by_its_agent, [["yours:1"], [], ["yours:1"], ["yours:1"], [], []]),
         "asked about by its agent": (_asked_by_its_agent, [[], [], [], ["yours:1"], [], []])}


@pytest.mark.parametrize("moved", MOVES)
@TAKEN
@pytest.mark.parametrize("kind", SENDS)
def test_a_request_that_moves_while_the_write_is_on_its_way_is_told_as_it_is(world, monkeypatch, clock, kind, taken, moved):  # noqa: F811
    """What is told of the change, the answer or the cancellation waits for nothing: a write names the revision that it was made for, and the hub refuses it
    for a later one. Never two goals, nor «claimed for you» twice; and the agent is not told that a request of «its own» was refused, which the pass had sent."""
    made, refining = _lost(world, monkeypatch, kind, taken)
    move, told = MOVES[moved]
    with contextlib.suppress(Exception):                    # the hub refuses some of them: it has the goal already
        move(world, made)
    first = _told(world, refining)
    assert "yours:1" not in first and (moved != "changed" or first == ["changed:2"]), "one that was changed is told at the next look"
    _sends_again(world)
    heard = list(first)
    for ahead in range(0, 900, 60):
        clock.ahead = ahead
        heard += _told(world, refining)
        refining.tick()
    assert heard == told[2 * SENDS.index(kind) + taken] and len(world.goals()) <= 1 and _outbox(world).untold() == []
    row = world.row(made)
    assert heard or row["state"] in ("committed", "awaiting_clarification"), "nobody was told"


def test_the_agents_own_that_is_refused_is_still_told(world):  # noqa: F811
    """By the operation and not by its kind: the agent's own commands use the same ones."""
    made = world.request()
    intake.claim(world.profiles["hal"], made)
    op = intake.build(world.profiles["hal"], "intake.ready", {"intake": {"id": made, "revision": 7}, "objective": "x", "acceptance": ["y"]})
    _outbox(world).enqueue(op)
    assert _sends_again(world) == ["refused"] and [one["kind"] for one in _outbox(world).untold()] == ["intake.ready"]


# --- the listener is killed ---------------------------------------------------------------------

DIES = ["before it is noted", "before the outbox has it", "before it goes", "before its answer is here"]


@pytest.mark.parametrize("after", ["the pass on", "the pass off", "a monitor armed"])
@pytest.mark.parametrize("dies", DIES)
@pytest.mark.parametrize("kind", SENDS)
def test_a_listener_killed_as_it_sends_leaves_neither_two_works_nor_none(world, monkeypatch, clock, kind, dies, after):  # noqa: F811
    """The next one finds the note and hands the request over with its line held back. It sent a second goal while the first was still queued."""
    made, refining = world.request(), world.refining(Scripted(clarify() if kind == "intake.clarify" else ready()))
    remember, enqueue, noted = intake.remember, operations.Outbox.enqueue, []

    def notes(profile, intake_id, **more):
        noted.extend(["sent"] * ("sent" in more))
        if len(noted) == (2 if kind == "goal.set" else 1):  # the brief is noted before the goal
            raise Died
        return remember(profile, intake_id, **more)

    def queues(self, op, **more):
        if op["kind"] == kind:
            raise Died
        return enqueue(self, op, **more)
    with monkeypatch.context() as patch:
        if dies == DIES[0]:
            patch.setattr(intake, "remember", notes)
        elif dies == DIES[1]:
            patch.setattr(operations.Outbox, "enqueue", queues)
        else:
            _loses(patch, kind, dies == DIES[3], how=Died)
        with pytest.raises(Died):
            refining.tick()
    refining = world.refining(Scripted())
    if after != "the pass on":
        GIVES_UP["switched off" if after == "the pass off" else after](world, refining, None, monkeypatch)
    heard = []
    for ahead in range(0, 900, 30):
        clock.ahead = ahead
        refining.tick()
        heard += _told(world, refining)
        if ahead:
            _sends_again(world)
    row = world.row(made)
    assert heard.count("yours:1") <= 1 and len(world.goals()) <= 1
    assert bool(heard) != (row["state"] in ("committed", "awaiting_clarification")), (heard, row["state"])


@pytest.mark.parametrize("kind", SENDS)
def test_the_next_listener_sends_no_second_write_beside_one_that_may_still_arrive(world, monkeypatch, kind):  # noqa: F811
    """ONE AT A TIME, for the note has room for one. It set the goal a second time while the first still waited in the outbox: the hub takes one of the two, but of
    the first nobody would have known any more that it is on its way. It asks no model again either."""
    made, refining = world.request(), world.refining(Scripted(clarify() if kind == "intake.clarify" else ready()))
    with monkeypatch.context() as patch:
        _loses(patch, kind, how=Died)
        with pytest.raises(Died):
            refining.tick()
    noted, model = intake.known(world.profiles["hal"])[made]["sent"], Scripted()
    refining = world.refining(model)
    did = refining.tick()
    assert (did.did, did.status) == ("handed", "unanswered")
    with _outbox(world)._db() as db:
        waits = [op_id for op_id, op in db.execute("SELECT op_id, op FROM ops WHERE state='queued'") if '"%s"' % kind in op]
    assert waits == [noted["op"]] and intake.known(world.profiles["hal"])[made]["sent"] == noted and model.turns == []
    assert _told(world, refining) == [] and _sends_again(world) == ["recorded"]


@pytest.mark.parametrize("after", ["the pass on", "the pass off"])
def test_a_request_changed_after_the_kill_does_not_wait_for_the_write_of_its_old_revision(world, monkeypatch, clock, after):  # noqa: F811
    """Taken for one that is on its way, the changed request was taken from the pass and told after six minutes."""
    made, refining = world.request(), world.refining(Scripted(clarify()))
    with monkeypatch.context() as patch:
        _loses(patch, "intake.clarify", how=Died)
        with pytest.raises(Died):
            refining.tick()
    _changes(world, made)
    model = Scripted(ready())
    refining = world.refining(model)
    if after == "the pass off":
        world.on = Settings(on=False)
    refining.tick()
    assert _told(world, refining) == ([] if after == "the pass on" else ["yours:2"])
    assert len(world.goals()) == len(model.turns) == (1 if after == "the pass on" else 0)


# --- and the others -----------------------------------------------------------------------------

def _another(world):
    """A request of another first pass's, handed over and not told yet."""
    made = world.request("another")
    intake.claim(world.profiles["hal"], made)
    intake.remember(world.profiles["hal"], made, handed=1)
    return made


def test_in_a_monitor_a_held_outbox_and_a_record_that_hangs_take_nobodys_line(world, monkeypatch):  # noqa: F811
    """A monitor has twenty seconds for all. By the outbox's own look ten of them went to the file, the rest to the record that hung, and that request stood
    first each time: three looks, and no line of any other. Here in small: eight seconds, and two for the record."""
    made, refining = _lost(world, monkeypatch, "goal.set")
    others, read = {_another(world), _another(world)}, HubClient.intake

    def hangs(self, intake_id):
        if intake_id == made:
            time.sleep(2)
            raise HubError("nothing came")
        return read(self, intake_id)
    monkeypatch.setattr(HubClient, "intake", hangs)
    with contextlib.closing(sqlite3.connect(_outbox(world).path, isolation_level=None)) as holder:
        holder.execute("BEGIN EXCLUSIVE")
        for _ in range(2):
            with HubClient(world.live["base"], "hal-token") as hub:
                due = intake_notices.pass_once(world.profiles["hal"], hub, {}, deadline=time.monotonic() + 8)
            assert {intake_id for intake_id, _, _ in due} == others


def test_an_outbox_that_cannot_be_read_is_asked_once_a_look(world, monkeypatch):  # noqa: F811
    """Sixteen requests may be under way: a second for each is longer than a monitor's look."""
    asked, connect = [], sqlite3.connect
    for _ in range(3):
        made = _another(world)
        intake.remember(world.profiles["hal"], made, sent={"op": "op_1", "at": time.time(), "revision": 1})
    told = _another(world)
    _outbox(world).path.write_bytes(b"this is no database. " * 400)

    def connects(address, *a, **k):
        if "operations.db" in str(address):
            asked.append(threading.get_ident())
        return connect(address, *a, **k)
    monkeypatch.setattr(sqlite3, "connect", connects)
    assert [intake_id for intake_id, _, _ in world.lines()] == [told] and asked.count(threading.get_ident()) == 1


def test_whatever_the_look_fails_with_the_others_have_their_lines(world, monkeypatch):  # noqa: F811
    made, refining = _lost(world, monkeypatch, "goal.set")
    told, connect = _another(world), sqlite3.connect

    def breaks(address, *a, **k):
        if "mode=ro" in str(address) and "operations.db" in str(address):
            raise RuntimeError("something else")
        return connect(address, *a, **k)
    monkeypatch.setattr(sqlite3, "connect", breaks)
    assert [intake_id for intake_id, _, _ in world.lines()] == [told]


def test_newer_requests_do_not_push_out_the_one_whose_line_waits(world, monkeypatch, clock):  # noqa: F811
    """`intakes.json` keeps 64. Passed over before the hub is asked, it was never put back to the end, and with it went what was to be told."""
    made, refining = _lost(world, monkeypatch, "goal.set", times=99)
    for ahead in range(0, 360, 60):
        clock.ahead = ahead
        for n in range(40):
            intake.remember(world.profiles["hal"], f"in_{ahead}x{n}", state="cancelled", notified=["cancelled"])
        assert _told(world, refining) == []
    clock.ahead = 361
    assert _told(world, refining) == ["yours:1"]
