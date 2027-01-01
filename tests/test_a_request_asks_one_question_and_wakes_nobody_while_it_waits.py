"""R3.13's three sentences on TODAY'S PATH, where the handler's own agent refines and no model is asked.

«One private question reaches the originating user. A clear goal runs without extra
confirmation. An unanswered request wakes nobody.» And test F of the plan (5.3): the
handler restarted, the answer given twice, a cancelled draft, a stale reply, a request
for a plan only, a requester on another machine.

WHAT IS REAL: the hub, on loopback; a whole daemon for each participant – ann asks, hal
handles, bob looks on – with its feed, heartbeat, review loop and wake; the steps an agent
takes, by the functions its commands call. WHAT STANDS IN: for an agent's pane, a program
named `collab` that is started as the wake's own adapter is and writes down what it was
handed; for an agent, this file. «Another machine» is SIMULATED: another machine id and
another home, in this process.

TIME IS MOVED, not waited for: the daemons' clock and the hub's (`Clock`). What is not
moved is the network's: its deadlines are about real answers.
"""
from __future__ import annotations

import contextvars
import functools
import importlib
import json
import re
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from collab import diagnostics, goal_cli, orchestration_schema as schema, peers, wake
from collab.client import daemon as d, goal_delivery, intake, intake_notices, thread_binding
from collab.client.hub_client import HubClient, OpRefused
from collab.client.review_wiring import ReviewWiring
from collab.protocol import KIND_OP
from test_the_dashboard_shows_private_intake import _polled, _viewer
from whole_daemon import World, until
from whole_lines import written

WORDS, QUESTION, ANSWER, SECOND = "zqREQUESTwords", "zqQUESTIONwords", "zqANSWERwords", "zqSECONDanswer"
OBJECTIVE, CHECKS = "fix the q3 report", ["q3 totals unchanged", "no new warnings"]

#: Where a party's own copy may be: what it received, what it sends, its last wake's prompt.
PARTYS_OWN = r"(inbox|operations)\.db(-wal|-shm)?|inbox\.jsonl|intake-notice-[0-9a-f]+\.txt"

#: Every module whose clock decides whether something is due. THE HUB'S OWN AMONG THEM: a
#: reviewer counts from the time the hub says it is, and with that standing still a day went
#: by in which nothing could be called quiet. Silence proved nothing (see the control below).
#: Every module of the two sides that writes a time the other reads. ONE THAT IS MISSING TELLS THE REAL ONE: without
#: `server.goals` a reviewer that had just read the list of goals believed it was two hours earlier, and nothing was
#: overdue until it read the roster. «Never asked» was the end of it, once in some fifteen runs.
CLOCKED = ("attention", "server.goals", "wake", "task_pickup", "worker_notices", "client.daemon", "client.review_wiring", "client.review_sender",
           "client.goal_delivery", "client.goal_trace", "client.followup_notices", "client.capabilities", "server.operations",
           "server.store", "server.review", "server.budget", "server.authority", "server.hub", "server.app",
           "server.auth", "server.capabilities")


class Clock:
    """`time`, ahead of the real one by what it was moved."""

    def __init__(self):
        self.ahead = 0.0

    def __getattr__(self, name):
        return getattr(time, name)

    def time(self):
        return time.time() + self.ahead

    def monotonic(self):
        return time.monotonic() + self.ahead


#: The machine whose code runs: set in each daemon's own task, and carried into the threads it starts.
MACHINE: contextvars.ContextVar[str] = contextvars.ContextVar("machine", default="")


def _machines_of_their_own(team, monkeypatch):
    """A daemon SAYS which machine it is on, at every connect, and the hub takes its word. Given only to the
    hub at the join, «another machine» lasted until the feed opened: every test of one was of one machine."""
    real, run, thread = peers.machine_id, d.Daemon.run, d._on_its_own_thread
    monkeypatch.setattr(peers, "machine_id", lambda: MACHINE.get() or real())

    async def on_its_machine(daemon, *args, **kw):
        MACHINE.set(team.machines.get(daemon.profile.name, ""))
        return await run(daemon, *args, **kw)
    monkeypatch.setattr(d.Daemon, "run", on_its_machine)
    monkeypatch.setattr(d, "_on_its_own_thread",
                        lambda work: thread(functools.partial(contextvars.copy_context().run, work)))


class Team(World):
    """ann, hal and bob, each with a daemon and a stand-in pane."""

    def __init__(self, live, tmp_path, monkeypatch):
        self.live, self.store, self.home, self.people = live, live["store"], tmp_path, {}
        self.store.set_policy("shared", set_by="test")
        self.clock, self.beats, self.passes, self.panes, self.profiles = Clock(), {}, {}, [], {}
        for name in CLOCKED:
            monkeypatch.setattr(importlib.import_module(f"collab.{name}"), "time", self.clock)
        monkeypatch.setattr(d, "STATUS_HEARTBEAT", 0.02)
        self.machines = {}
        _machines_of_their_own(self, monkeypatch)
        started = wake.Waker.__init__

        def waker(self, *args, **kw):
            started(self, *args, **{"now": self_clock, **kw})
        self_clock = self.clock.time
        monkeypatch.setattr(wake.Waker, "__init__", waker)
        # AND NOT BY THE WEB SERVER'S Date header, which is the real time and is what a daemon has where the roster did not change.
        told = ReviewWiring.note_clock
        monkeypatch.setattr(ReviewWiring, "note_clock", lambda review, headers, body, wall: told(review, {}, body, wall))
        write, look = d.Daemon.write_status, intake_notices.pass_once

        def beat(daemon):
            self.beats[daemon.profile.name] = self.beats.get(daemon.profile.name, 0) + 1
            write(daemon)

        def passed(profile, hub, names, **kw):
            found = look(profile, hub, names, **kw)
            self.passes[profile.name] = self.passes.get(profile.name, 0) + 1
            return found
        monkeypatch.setattr(d.Daemon, "write_status", beat)
        monkeypatch.setattr(intake_notices, "pass_once", passed)

    def join(self, name, **meta):
        profile = self.profiles[name] = self.member(name, self.home / name, **meta)
        self.machines[name] = meta.get("machine_id", "")
        pane = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
        self.panes.append(pane)
        adapter = self.home / "panes" / name / "collab"
        adapter.parent.mkdir(parents=True)
        adapter.write_text(f"#!{sys.executable}\nimport json, os, sys\n"
                           "row = [os.environ['COLLAB_WAKE_KIND'], sys.stdin.read()]\n"
                           f"open({str(adapter.parent / 'typed')!r}, 'a').write(json.dumps(row) + chr(10))\n")
        adapter.chmod(0o700)
        root = d.DaemonPaths(profile.dir).root
        root.mkdir(parents=True, exist_ok=True)
        wake.write_config(root, wake.WakeConfig(settle=0, min_gap=0, delivery="full", command=[
            str(adapter), "wake", "deliver", "--to", "tmux", "--target", "%3", "--expect-pid", str(pane.pid),
            "--expect-command", "python3"]))
        assert thread_binding.bind_from_wake(profile)
        return profile

    def typed(self, name):
        """[(kind, text)] of everything this participant's agent was handed."""
        path = self.home / "panes" / name / "typed"
        return [tuple(json.loads(x)) for x in written(path).splitlines()]

    def lines(self, name, needle):
        return [text for _, text in self.typed(name) if needle in text]

    def handed(self, name, needle):
        """The GOALS this participant's agent was handed, by the kind of the line and not by its words: the
        objective stands in other lines too, and «your request is settled» was counted for a goal."""
        return [text for kind, text in self.typed(name) if kind == "goal" and needle in text]

    def until(self, ready, what, seconds=60):
        """Time passes while it is waited for: two wakes are fifteen seconds apart."""
        def look():
            self.clock.ahead += 1
            return ready()
        until(look, what, seconds)

    def pass_time(self, daemons, seconds, step=60):
        """`seconds` go by, and each daemon has a beat of its own in every `step` of them."""
        for _ in range(int(seconds // step)):
            self.clock.ahead += step
            was = dict(self.beats)
            until(lambda: all(self.beats.get(n, 0) >= was.get(n, 0) + 2 for n in daemons), "a beat of every daemon")

    def quiet(self, daemons):
        """Long enough for anything that is due to have been handed over."""
        self.pass_time(daemons, 600, 20)

    def live_with(self, meanwhile, seconds=120):
        def ready(daemons):
            with HubClient(self.live["base"], "hal-token") as hub:
                self.until(lambda: goal_cli._binding(hub, self.people["hal"].id), "hal's thread published")
            meanwhile(daemons)
            said = dict(self.rows("SELECT name, json_extract(meta, '$.machine_id') FROM participants"))
            assert {n: said[n] for n in self.machines} == {n: m or peers.machine_id() for n, m in self.machines.items()}
        self.run_all(list(self.profiles.values()), ready, seconds)

    # -- what an agent does ----------------------------------------------------------------

    def ask_for(self, text=f"please {WORDS}"):
        made = intake.create(self.profiles["ann"], text, to=self.people["hal"].id)["id"]
        self.until(lambda: self.lines("hal", f"Collab intake {made}:"), "the request before its handler")
        intake.claim(self.profiles["hal"], made)
        return made

    def question(self, made):
        asked = intake.ask(self.profiles["hal"], made, f"which one? {QUESTION}")["question_id"]
        self.until(lambda: self.lines("ann", asked), "the question before the person who asked")
        return asked

    def settle(self, made, objective=OBJECTIVE, checks=CHECKS):
        assert intake.ready(self.profiles["hal"], made, objective, list(checks))["result"] == "ready"

    def commit(self, made):
        return goal_cli.run(SimpleNamespace(goal_action="set", intake=made, to="hal", json=False), self.profiles["hal"])

    # -- what there is ---------------------------------------------------------------------

    def rows(self, sql):
        with self.store._lock:
            return [tuple(r) for r in self.store._db.execute(sql)]

    def goals(self, made):
        return self.rows(f"SELECT goal_id FROM intake_goals WHERE intake_id = '{made}'")

    def operations(self):
        """Every operation the hub recorded, by its event: the ledger itself is pruned."""
        found = self.rows("SELECT seq, json_extract(payload, '$.body.op.kind') FROM events "
                          f"WHERE kind = '{KIND_OP}' ORDER BY seq")
        assert "intake.create" in {kind for _, kind in found}, "not looking at the operations"
        return found

    def reservations(self):
        return self.rows("SELECT * FROM turn_reservations")

    def shown(self, who):
        """`who`'s NEEDS YOU, by the dashboard's own poll."""
        import httpx
        with httpx.Client(base_url=self.live["base"], timeout=10) as client:
            person = {"id": self.people[who].id, "name": who, "token": f"{who}-token"}
            return _polled(_viewer({"client": client, "base": self.live["base"], "people": {who: person}}, who))


@pytest.fixture(params=["one machine", "ann on another machine (simulated)"])
def team(request, live_server, tmp_path, monkeypatch):
    made = Team(live_server, tmp_path, monkeypatch)
    monkeypatch.setattr(diagnostics, "tracing_enabled", lambda: True)
    here = peers.machine_id()
    try:
        for name in ("ann", "hal", "bob"):
            away = name == "ann" and request.param != "one machine"
            made.join(name, machine_id="m_00000000000000ff" if away else here)
        yield made
    finally:
        for pane in made.panes:
            pane.kill()
            pane.wait()


here_only = pytest.mark.parametrize("team", ["one machine"], indirect=True)


# --- one private question reaches the originating user -------------------------------------------

def test_one_private_question_reaches_the_person_who_asked_and_nobody_else(team, tmp_path, capfd):
    """One line and one dashboard row for ann; a restart of every daemon and an answer given
    twice leave one question, one answer and one goal; and no word of it is anywhere but where
    its two parties keep it."""
    kept = {}

    def first(daemons):
        kept["made"] = made = team.ask_for()
        assert WORDS not in json.dumps(team.typed("hal")), "the words before the request was taken"
        kept["asked"] = team.question(made)
        assert team.shown("ann").count(QUESTION) == 1
        for other in ("hal", "bob"):
            assert QUESTION not in team.shown(other)
        team.quiet(daemons)

    def after_a_restart(daemons):
        made, asked = kept["made"], kept["asked"]
        team.quiet(daemons)
        assert len(team.lines("ann", asked)) == 1 and team.shown("ann").count(QUESTION) == 1
        assert intake.answer(team.profiles["ann"], made, asked, ANSWER)["result"] == "answered"
        assert intake.answer(team.profiles["ann"], made, asked, SECOND)["result"] == "already_answered"
        team.until(lambda: team.lines("hal", ANSWER), "the answer before the handler")
        assert QUESTION not in team.shown("ann")
        team.settle(made)
        assert team.commit(made) == 0 and team.commit(made) != 0
        team.until(lambda: team.lines("hal", "Collab goal"), "the goal before its holder")
        team.quiet(daemons)

    team.live_with(first)
    team.live_with(after_a_restart)
    made, asked = kept["made"], kept["asked"]
    assert [len(team.lines("ann", asked)), len(team.lines("hal", ANSWER)), len(team.goals(made))] == [1, 1, 1]
    assert len(team.lines("hal", f"Collab intake {made}:")) == 1 and len(team.lines("hal", "Collab goal")) == 1
    assert SECOND not in json.dumps(team.typed("hal")) and OBJECTIVE in team.lines("hal", "Collab goal")[0]
    assert team.typed("bob") == []

    # NO WORD OF IT ELSEWHERE: every file there is, but the hub's store, the two parties' own
    # inbox and outbox, and what their agents were handed.
    diagnostics.flush()
    private = [w.encode() for w in (WORDS, QUESTION, ANSWER, SECOND)]
    holding = {str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.is_file()
               and any(w in p.read_bytes() for w in private)}
    allowed = ("hub.db", "ann/", "hal/", "panes/ann/typed", "panes/hal/typed")
    assert holding and not [p for p in holding if not p.startswith(allowed)], sorted(holding)
    theirs = {p.rsplit("/", 1)[1] for p in holding if p.startswith(("ann/", "hal/"))}
    assert all(re.fullmatch(PARTYS_OWN, n) for n in theirs), sorted(theirs)
    assert not any((tmp_path / who).stat().st_mode & 0o077 for who in ("ann", "hal")), "open to others on the machine"
    assert "intake.asked" in "".join(p.read_text() for p in tmp_path.rglob("diagnostics/*.jsonl")), "nothing was traced"
    said = capfd.readouterr()
    assert not any(w.decode() in said.out + said.err for w in private), "on a daemon's own output"


# --- a clear goal runs without extra confirmation -----------------------------------------------

def test_a_clear_request_becomes_a_goal_typed_once_with_nobody_asked_again(team):
    """From the request on, ann does nothing, and is asked nothing: hal takes it, settles it
    and commits it, and it is in the holder's thread once."""
    kept = {}

    def life(daemons):
        kept["made"] = made = team.ask_for()
        team.settle(made)
        assert team.commit(made) == 0
        team.until(lambda: team.lines("hal", "Collab goal"), "the goal before its holder")
        team.quiet(daemons)
        box = goal_delivery.Deliveries(team.profiles["hal"].dir)
        kept["row"] = box.get(team.goals(made)[0][0], 1)

    team.live_with(life)
    assert [kind for kind, _ in team.typed("hal")] == ["intake", "goal"], team.typed("hal")
    goal = team.lines("hal", "Collab goal")[0]
    assert OBJECTIVE in goal and all(c in goal for c in CHECKS) and kept["row"]["state"] == "delivered"
    # ANN IS TOLD, NOT ASKED: one line, that it is settled.
    [(kind, told)] = team.typed("ann")
    assert kind == "intake" and "is settled" in told and "collab intake answer" not in told
    mine = team.rows(f"SELECT json_extract(payload, '$.body.op.kind') FROM events WHERE kind = '{KIND_OP}' AND "
                     f"json_extract(payload, '$.body.issuer') = '{team.people['ann'].id}'")
    assert [k for k, in mine if k.startswith(("intake.", "goal."))] == ["intake.create"], mine
    assert team.typed("bob") == [] and team.reservations() == []


# --- an unanswered request wakes nobody ---------------------------------------------------------

@here_only
def test_the_clock_of_these_tests_is_the_review_loops_too(team):
    """The control for the day below: a GOAL that is quiet for half an hour is asked about, so
    the reviewers do look, and by this clock."""
    def life(daemons):
        made = team.ask_for()
        team.settle(made)
        assert team.commit(made) == 0
        team.until(lambda: team.lines("hal", "Collab goal"), "the goal before its holder")
        team.pass_time(daemons, 2_400, 30)
        assert len(team.lines("hal", "asked by this session's review loop")) == 1, team.typed("hal")

    team.live_with(life, 200)


@here_only
def test_a_question_nobody_answers_wakes_nobody_for_a_day_and_holds_up_nothing(team):
    """A day: an hour by the minute, the rest by ten. After the question was shown once: not a line to anybody, not an
    operation – so no launch, wake or follow-up – and no turn reserved. At the end of the day
    another request runs to its goal, and the answer, a day late, is still the answer.
    By the minute all through, 1,428 looks at the request instead of some 200, it took 303 s
    and said the same (2026-12-22)."""
    kept = {}

    def life(daemons):
        kept["made"] = made = team.ask_for()
        kept["asked"] = asked = team.question(made)
        team.quiet(daemons)
        lines = {n: team.typed(n) for n in daemons}
        done = team.operations()
        began = team.clock.time()
        looks = [dict(team.passes)]                         # of the first hour, of the rest, and of its last ten steps
        team.pass_time(daemons, 3_600)
        looks.append(dict(team.passes))
        team.pass_time(daemons, 76_800, 600)
        looks.append(dict(team.passes))
        team.pass_time(daemons, 6_000, 600)
        looks.append(dict(team.passes))
        assert team.clock.time() - began >= 86_400
        first, middle, last = ({n: now.get(n, 0) - was.get(n, 0) for n in daemons} for was, now in zip(looks, looks[1:]))
        kept["passes"] = {n: (first[n], middle[n] + last[n], last[n]) for n in daemons}
        assert {n: team.typed(n) for n in daemons} == lines
        assert team.operations() == done and team.reservations() == []
        assert team.shown("ann").count(QUESTION) == 1, "still there to be answered"

        other = team.ask_for("an unrelated and clear one")
        team.settle(other, "tidy the changelog")
        assert team.commit(other) == 0
        team.until(lambda: team.lines("hal", "tidy the changelog"), "the other request's goal")
        assert intake.show(team.profiles["ann"], made)["state"] == "awaiting_clarification"
        intake.answer(team.profiles["ann"], made, asked, ANSWER)
        team.until(lambda: team.lines("hal", ANSWER), "the late answer before the handler")

    team.live_with(life, 400)
    print("\npasses over the open request in the day:", kept["passes"])
    # EVERY OTHER STEP AT LEAST, of the 60 of the first hour and of the 138 of the rest APART, and one of the last ten. A look
    # runs on a thread and may fall into the next step: 155 and 157 in all in one good run, 148 in one that failed at the
    # bound there was, 150 of the sum (2026-12-24). And in a sum the first hour hid a reviewer that stopped looking.
    for name in ("ann", "hal"):
        first, rest, last = kept["passes"][name]
        assert first >= 30 and rest >= 69 and last >= 1, f"{name} did not look the day through: {kept['passes'][name]}"
    assert len(team.lines("ann", kept["asked"])) == 1


# --- the rest of test F -------------------------------------------------------------------------

@here_only
def test_a_cancelled_draft_starts_nothing_and_does_not_come_back(team):
    kept = {}

    def cancelled(daemons):
        kept["made"] = made = team.ask_for()
        kept["asked"] = asked = team.question(made)
        intake.cancel(team.profiles["ann"], made, "changed my mind")
        team.until(lambda: team.lines("hal", "was cancelled"), "the cancellation before the handler")
        for step in (lambda: intake.answer(team.profiles["ann"], made, asked, ANSWER), lambda: team.settle(made)):
            with pytest.raises(intake.IntakeError, match="cancelled"):
                step()
        assert team.commit(made) != 0
        team.quiet(daemons)
        kept["typed"] = {n: team.typed(n) for n in daemons}

    team.live_with(cancelled)
    team.live_with(team.quiet)
    assert {n: team.typed(n) for n in kept["typed"]} == kept["typed"], "typed again after a restart"
    assert team.goals(kept["made"]) == [] and team.lines("hal", "Collab goal") == []
    assert len(team.lines("hal", "was cancelled")) == 1 and QUESTION not in team.shown("ann")


@here_only
def test_a_reply_to_what_was_asked_before_the_request_changed_settles_nothing(team):
    """ann changes the request while the question is open; her reply to the old one is
    refused, and the goal is what was settled on the new revision."""
    def life(daemons):
        made = team.ask_for()
        asked = team.question(made)
        new = intake.create(team.profiles["ann"], "the frontend, not the API", supersedes={"id": made, "revision": 1})
        assert new["id"] == made and new["revision"] == 2
        with HubClient(team.live["base"], "ann-token") as hub, pytest.raises(OpRefused) as stale:
            hub.submit_op({"op_id": schema.new_op_id(), "kind": "intake.respond", "session": "s_test", "body": {
                "intake": {"id": made, "revision": 1}, "question_id": asked, "answer": ANSWER}})
        assert stale.value.code == "stale_revision"
        with pytest.raises(intake.IntakeError, match="unknown_question"):
            intake.answer(team.profiles["ann"], made, asked, ANSWER)
        assert QUESTION not in team.shown("ann")
        team.settle(made, "review the frontend pull requests")
        assert team.commit(made) == 0
        team.until(lambda: team.lines("hal", "Collab goal"), "the goal before its holder")
        team.quiet(daemons)
        assert len(team.goals(made)) == 1

    team.live_with(life)
    assert "review the frontend pull requests" in team.lines("hal", "Collab goal")[0]
    assert ANSWER not in json.dumps([team.typed(n) for n in ("ann", "hal", "bob")])


@here_only
def test_a_request_for_a_plan_only_stops_at_the_plan(team):
    """What collab holds of «only a plan»: the holder is handed the settled words whole, and
    when it reports the plan done and that is verified, NOTHING follows by itself – no second
    goal, launch or line. That an agent keeps to the words is the agent's, and not tested here."""
    limit = "write a plan for the migration; change no code and open no pull request"
    kept = {}

    def life(daemons):
        made = team.ask_for("only a plan, please: how would we migrate the cron jobs?")
        team.settle(made, limit, ["the plan is written down", "no commit beside it"])
        assert team.commit(made) == 0
        team.until(lambda: team.lines("hal", "Collab goal"), "the goal before its holder")
        goal = team.goals(made)[0][0]
        team.op("hal", "goal.progress", {"goal_id": goal, "revision": 1, "stage": "working"})
        team.op("hal", "goal.complete", {"goal_id": goal, "revision": 1, "evidence": [
            {"id": "e1", "kind": "commit", "sha": "abc1234"}]})
        team.op("bob", "goal.verify", {"goal_id": goal, "revision": 1, "result": "verified"})
        team.quiet(daemons)
        typed, done = {n: team.typed(n) for n in daemons}, team.operations()
        team.pass_time(daemons, 6 * 3600, 300)
        kept["new"] = [k for _, k in team.operations()[len(done):]]
        assert {n: team.typed(n) for n in daemons} == typed and team.goals(made) == [(goal,)]

    team.live_with(life, 200)
    assert kept["new"] == [], kept
    assert limit in team.lines("hal", "Collab goal")[0]
