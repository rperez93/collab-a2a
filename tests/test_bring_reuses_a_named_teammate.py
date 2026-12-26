"""`collab start` and `collab bring` ask; they never start a program themselves.

Three asks sound alike — «wake Friday», «bring in another agent», «give this to
a teammate already here» — and the faults this file prevents are the ones where
they blur: a named teammate who is here gets a second copy launched beside it;
«another agent» with two possible slots is settled by a guess; a retry after a
lost answer becomes a second request; and an agent that ran `collab start` has
its own slot filled again by a fresh process.

The station and the hub are fakes here on purpose: what is held is the DECISION
this module makes and the operation it writes. That a real station then starts
exactly one real process is held by execution in
`test_an_agent_that_starts_collab_appears_once.py`.
"""

from __future__ import annotations

import argparse
from types import SimpleNamespace

import pytest

from collab import launch_cli, orchestration_schema as schema, team_settings
from collab.client.hub_client import HubError, OpRefused

TEAM = team_settings.parse_team([
    {"slot": "claude-1", "agent": "claude-code"},
    {"slot": "codex-1", "agent": "codex"},
    {"slot": "spare", "agent": "antigravity", "launch": "on_demand"},
])
PROFILE = SimpleNamespace(session_id="s_1", participant_id="p_me", name="me", url="http://127.0.0.1:1",
                          token="t", home="/nowhere", is_host=True)


POLICY = {"revision": 3, "doc": {"limits": {"launches_per_hour": 2}}}


class Station:
    """Records what it was asked. Never starts anything, as the real one would for a repeat."""

    def __init__(self, slots=(), state="started", settles_as="joined"):
        self.executed, self.adopted, self.slots, self.state = [], [], list(slots), state
        self.policies = []
        self.settles_as = settles_as

    def status(self, op_id=""):
        if op_id:       # one request's own record, as the real station answers `status(op_id=…)`
            return next(({"op_id": op_id, "state": slot["state"], "detail": slot.get("detail", "")}
                         for slot in self.slots if slot.get("op_id") == op_id), {"op_id": op_id, "state": "unknown"})
        return {"slots": self.slots}

    def execute(self, op, *, issuer_id, session_policy=None):
        self.executed.append((op, issuer_id))
        self.policies.append(session_policy)
        # As the real station does: the launch shows in its own status under the
        # operation that asked for it, so whoever is following sees it settle.
        self.slots.append({"slot": op["body"].get("slot", "new"), "op_id": op["op_id"],
                           "state": self.settles_as})
        return {"op_id": op["op_id"], "state": self.state}

    def adopt(self, slot, participant_id, stamp, *, name="", agent=""):
        self.adopted.append((slot, participant_id))
        self.adopted_as = name
        return {"slot": slot, "state": "attached"}


class Hub:
    def __init__(self, answer=None, names=None):
        self.ops, self.sent, self.answer, self.names = [], [], answer, names or {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def submit_op(self, op):
        self.ops.append(schema.validate(op))        # only what the real hub could accept
        if self.answer is not None:
            raise self.answer
        return {"operation": {"op_id": op["op_id"]}, "replayed": False}

    def resolve_recipient(self, name):
        if name not in self.names:
            raise HubError(f"nobody here is called {name}")
        return self.names[name]

    def send(self, env):
        self.sent.append(env)


@pytest.fixture
def world(monkeypatch, tmp_path):
    # The outbox (S2.10) keeps each op in the profile's directory.
    monkeypatch.setattr(PROFILE, "dir", tmp_path, raising=False)
    station, hub = Station(), Hub(names={"friday": "p_friday"})
    from collab.client import station_ipc
    monkeypatch.setattr(station_ipc.StationClient, "ensure", classmethod(lambda cls, sid, **kw: station))
    monkeypatch.setattr(station_ipc.StationClient, "connect", classmethod(lambda cls, sid: station))
    monkeypatch.setattr(launch_cli, "_hub", lambda profile: hub)
    monkeypatch.setattr(launch_cli, "_session_policy", lambda profile: POLICY)
    return SimpleNamespace(station=station, hub=hub)


def bring(world, **kw):
    base = dict(team=TEAM, running={}, caller_slot="")
    return launch_cli.bring_new(PROFILE, kw.pop("brief", "Review the open PRs"), **{**base, **kw})


def test_another_agent_is_one_launch_request_for_the_one_slot_waiting(world):
    """«Bring in another agent» with one slot on demand has one answer, and it is recorded first."""
    state, said = bring(world)
    assert state == "started"
    (op,) = world.hub.ops
    assert op["kind"] == "launch.request" and op["body"] == {"brief": "Review the open PRs", "slot": "spare"}
    assert world.station.executed[0][0]["op_id"] == op["op_id"] and world.station.executed[0][1] == "p_me"
    assert op["op_id"] in said


def test_two_possible_slots_are_named_and_nothing_is_guessed(world):
    """A launcher that picks between two is a launcher that started the wrong program half the time."""
    team = TEAM + team_settings.parse_team([{"slot": "spare-2", "agent": "codex", "launch": "on_demand"}])
    state, said = bring(world, team=team)
    assert state == "refused" and "--slot spare" in said and "--slot spare-2" in said
    assert world.hub.ops == [] and world.station.executed == []


def test_no_slot_waiting_asks_for_a_kind_rather_than_inventing_one(world):
    """Nothing on demand and no kind named: say what is missing."""
    state, said = bring(world, team=TEAM[:2])
    assert state == "refused" and "--agent" in said and world.hub.ops == []


def test_a_slot_that_is_filled_is_not_launched_again(world):
    """The named teammate is here: a second copy beside it is the duplicate this rules out."""
    state, said = bring(world, slot="codex-1", running={"codex-1": "codex-1"})
    assert state == "refused" and "--wake" in said and world.hub.ops == []
    state, _ = bring(world, slot="codex-1", caller_slot="codex-1")
    assert state == "refused"


def test_a_retry_carries_the_same_id_so_it_is_the_same_request(world):
    """After a lost answer, `--request ID` must send THAT operation, not a new one."""
    first = schema.new_op_id()
    bring(world, request_id=first)
    bring(world, request_id=first)
    assert [op["op_id"] for op in world.hub.ops] == [first, first]
    assert schema.digest(world.hub.ops[0]) == schema.digest(world.hub.ops[1])
    bring(world)
    assert world.hub.ops[2]["op_id"] != first           # no id given: a deliberate new request


def test_a_refusal_from_the_hub_never_reaches_the_station(world):
    """The hub's «no» is definitive; an operation it refused must not be executed anyway."""
    world.hub.answer = OpRefused(403, "remote_not_enabled", "another machine")
    state, said = bring(world)
    assert state == "refused" and "remote_not_enabled" in said and world.station.executed == []


def test_no_answer_is_not_a_refusal_and_says_how_to_repeat_the_same_request(world):
    """«Nothing came back» must not be reported as «no», nor retried as something new."""
    world.hub.answer = HubError("connection reset")
    state, said = bring(world)
    assert state == "unanswered" and world.station.executed == []
    assert f"--request {world.hub.ops[0]['op_id']}" in said


def test_an_uncertain_launch_is_not_counted_as_started(world):
    """A crash between opening a window and writing it down is neither success nor failure."""
    world.station.state = "uncertain"
    state, _ = bring(world)
    assert state == "uncertain" and state not in launch_cli.GOING


def _args(**kw):
    return argparse.Namespace(**{"text": [], "wake": "", "to": "", "slot": "", "agent": "",
                                 "request": "", "session": None, **kw})


def test_wake_names_a_participant_who_is_here_and_launches_nobody(world, monkeypatch, capsys):
    """«Wake Friday» is a request to Friday's own machine about Friday. No new participant."""
    from collab import cli
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: PROFILE)
    assert launch_cli.cmd_bring(_args(wake="friday", text=["look", "at", "T3"])) == 0
    (op,) = world.hub.ops
    assert op["kind"] == "wake.request" and op["target"] == {"participant": "p_friday"}
    assert op["body"] == {"reason": "human", "brief": "look at T3"}
    assert world.hub.sent == [] and "friday:" in capsys.readouterr().out


def test_a_brief_to_a_teammate_already_here_is_a_message_and_a_wake_not_a_launch(world, monkeypatch):
    """«Give this to a teammate already here»: the brief goes to THEM, by id, and nothing is started."""
    from collab import cli
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: PROFILE)
    assert launch_cli.cmd_bring(_args(to="friday", text=["check", "the", "failing", "test"])) == 0
    (sent,) = world.hub.sent
    assert sent.to_id == "p_friday" and sent.text == "check the failing test"
    (op,) = world.hub.ops
    assert op["kind"] == "wake.request" and op["body"] == {"reason": "direct"}


def test_a_name_nobody_has_stops_before_anything_is_recorded(world, monkeypatch, capsys):
    """A misspelt name must not become a request aimed at nobody, or at whoever takes the name later."""
    from collab import cli
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: PROFILE)
    assert launch_cli.cmd_bring(_args(wake="frida")) == 1
    assert world.hub.ops == [] and "frida" in capsys.readouterr().out


def test_an_agent_that_starts_collab_takes_its_slot_and_only_the_rest_are_launched(world, monkeypatch, capsys):
    """Its slot is filled by the conversation that asked; launching it again is a duplicate."""
    from collab import cli, config, hosttool, runtime_settings
    monkeypatch.setattr(config.SessionProfile, "current", classmethod(lambda cls: PROFILE))
    monkeypatch.setattr(cli, "_is_listening", lambda profile, status: True)
    monkeypatch.setattr(cli, "read_status", lambda profile: {})
    monkeypatch.setattr(hosttool, "detect", lambda *a, **k: "codex")
    monkeypatch.setattr(runtime_settings, "get", lambda name: {"team": TEAM, "launch_profiles": {},
                                                               "terminal_backend": "auto"}[name])
    monkeypatch.setattr(launch_cli, "terminal_line", lambda setting: ("Agent windows open in tmux (%3)", True, None))
    monkeypatch.setattr(launch_cli.shutil, "which", lambda program: f"/usr/bin/{program}")
    args = argparse.Namespace(bring=None, slot="", agent="", request="", no_tunnel=False, terminal="")
    assert launch_cli.cmd_start(args) == 0
    assert world.station.adopted == [("codex-1", "p_me")] and world.station.adopted_as == "me"
    assert [op["body"]["slot"] for op in world.hub.ops] == ["claude-1"]      # not codex-1, not the on-demand spare
    said = capsys.readouterr().out
    assert "already running" in said and "you are me in slot codex-1" in said and "listening via wake" in said


def test_starting_twice_launches_nothing_the_station_already_runs(world, monkeypatch):
    """Run again, it finds the same session and the same team, and asks for nothing new."""
    from collab import cli, config, hosttool, runtime_settings
    world.station.slots = [{"slot": "claude-1", "state": "joined", "name": "claude-1"},
                           {"slot": "codex-1", "state": "attached", "name": "me"}]
    monkeypatch.setattr(config.SessionProfile, "current", classmethod(lambda cls: PROFILE))
    monkeypatch.setattr(cli, "_is_listening", lambda profile, status: True)
    monkeypatch.setattr(cli, "read_status", lambda profile: {})
    monkeypatch.setattr(hosttool, "detect", lambda *a, **k: "codex")
    monkeypatch.setattr(runtime_settings, "get", lambda name: {"team": TEAM, "launch_profiles": {},
                                                               "terminal_backend": "auto"}[name])
    monkeypatch.setattr(launch_cli, "terminal_line", lambda setting: ("tmux", True, None))
    monkeypatch.setattr(launch_cli.shutil, "which", lambda program: f"/usr/bin/{program}")
    args = argparse.Namespace(bring=None, slot="", agent="", request="", no_tunnel=False, terminal="")
    assert launch_cli.cmd_start(args) == 0
    assert world.hub.ops == [] and world.station.executed == [] and world.station.adopted == []


def test_starting_again_keeps_the_slot_the_agent_already_holds(world, monkeypatch):
    """A second `collab start` must not take a second slot of its kind.

    The agent's own slot showed as filled, was skipped as «taken», and the
    agent was matched to the NEXT free slot of its kind: one agent holding two
    slots, and a teammate that was never launched because its slot looked used.
    """
    from collab import cli, config, hosttool, runtime_settings
    two = team_settings.parse_team([{"slot": "claude-1", "agent": "claude-code"},
                                    {"slot": "claude-2", "agent": "claude-code"}])
    world.station.slots = [{"slot": "claude-1", "state": "attached", "name": "me", "participant_id": "p_me"}]
    monkeypatch.setattr(config.SessionProfile, "current", classmethod(lambda cls: PROFILE))
    monkeypatch.setattr(cli, "_is_listening", lambda profile, status: True)
    monkeypatch.setattr(cli, "read_status", lambda profile: {})
    monkeypatch.setattr(hosttool, "detect", lambda *a, **k: "claude-code")
    monkeypatch.setattr(runtime_settings, "get", lambda name: {"team": two, "launch_profiles": {},
                                                               "terminal_backend": "auto"}[name])
    monkeypatch.setattr(launch_cli, "terminal_line", lambda setting: ("tmux", True, None))
    monkeypatch.setattr(launch_cli.shutil, "which", lambda program: f"/usr/bin/{program}")
    args = argparse.Namespace(bring=None, slot="", agent="", request="", no_tunnel=False, terminal="")
    assert launch_cli.cmd_start(args) == 0
    assert world.station.adopted == []                                       # it already holds claude-1
    assert [op["body"]["slot"] for op in world.hub.ops] == ["claude-2"]      # and claude-2 is still launched


def test_a_station_that_answers_no_is_a_refusal_and_not_a_request_in_flight(world):
    """«No» from the station was reported as «requested», so the command exited 0 on a refused launch."""
    from collab.client.station_ipc import StationRefused

    def refuse(op, *, issuer_id, session_policy=None):
        raise StationRefused("the journal is full", "capacity")
    world.station.execute = refuse
    state, said = bring(world)
    assert state == "refused" and state not in launch_cli.GOING
    assert "capacity" in said and "journal is full" in said


def test_a_station_that_cannot_be_reached_is_still_only_unconfirmed(world):
    """Silence is not a refusal: the daemon forwards the recorded request from the feed."""
    from collab.client.station_ipc import StationError

    def silent(op, *, issuer_id, session_policy=None):
        raise StationError("the exchange took too long", "timeout")
    world.station.execute = silent
    state, said = bring(world)
    assert state == "requested" and "did not confirm" in said


def test_a_brief_to_a_teammate_is_keyed_by_its_request_so_a_retry_is_not_a_second_brief(world, monkeypatch, capsys):
    """`--to` is a message and a wake. Told to repeat the request, a person repeats both."""
    from collab import cli
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: PROFILE)
    op_id = schema.new_op_id()
    for _ in range(2):
        launch_cli.cmd_bring(_args(to="friday", text=["check", "T3"], request=op_id))
    keys = {sent.body["collab_worker_delivery"] for sent in world.hub.sent}
    assert keys == {f"brief:{op_id}"}                  # one key: the hub records one brief
    assert {op["op_id"] for op in world.hub.ops} == {op_id}
    assert "brief delivered; wake" in capsys.readouterr().out


def test_no_answer_from_the_hub_is_not_reported_as_nothing_started(world):
    """The hub may have recorded the request and lost only its reply; then the daemon runs it."""
    world.hub.answer = HubError("timed out")
    state, said = bring(world)
    assert state == "unanswered" and "nothing was started" not in said
    assert "stays queued" in said and "--request" in said
    assert "repeat the SAME" not in said            # the listener resends it; the person need not


def test_a_foreground_request_carries_the_sessions_policy_to_the_station(world):
    """Handed none, the station re-checked a request against this machine's limits alone."""
    bring(world)
    assert world.station.policies == [POLICY]


def test_a_slot_that_was_already_running_is_not_reported_as_a_launch(world):
    """«joined» for a slot nobody started reads as success, and its brief went to nobody."""
    def already(op, *, issuer_id, session_policy=None):
        return {"op_id": op["op_id"], "state": "joined", "name": "codex-1", "already_running": True}
    world.station.execute = already
    state, said = bring(world, brief="Review the open PRs")
    assert state in launch_cli.GOING
    assert said.startswith("already running as codex-1") and "brief was not delivered" in said
    assert "collab bring --to codex-1" in said


def test_a_wake_still_in_flight_is_watched_to_where_it_settles(world, monkeypatch, capsys):
    """«reserved» and exit 0 for a wake the station refused a moment later.

    The daemon forwards the same request from the feed; when it reaches the
    station first, this command is told only that the request is in hand.
    """
    from collab import cli
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: PROFILE)
    world.station.state, world.station.settles_as = "reserved", "needs_local_action"
    assert launch_cli.cmd_bring(_args(wake="friday")) == 1
    said = capsys.readouterr().out
    assert "friday: reserved" in said and "needs_local_action" in said


def test_a_retry_refused_because_the_policy_moved_says_so(world, monkeypatch):
    """The hub answers «id reused» and nothing else; the person cannot see that the policy changed."""
    monkeypatch.setattr(launch_cli, "_with_policy", lambda profile, op: {**op, "policy_revision": 4},
                        raising=False)
    world.hub.answer = OpRefused(409, "op_id_reused", "that op_id is already recorded with other content")
    op = {"op_id": schema.new_op_id(), "kind": "launch.request", "session": "s_1",
          "target": {"machine": "m_here"}, "body": {"slot": "spare", "agent_kind": "antigravity"},
          "policy_revision": 4}
    state, said = launch_cli.request(PROFILE, op)
    assert state == "refused" and "policy may have changed" in said and "revision 4" in said
    assert "without --request" in said and world.station.executed == []
    # Without a stamped revision there is nothing to infer, and the hub's own words are shown.
    plain = {key: value for key, value in op.items() if key != "policy_revision"}
    state, said = launch_cli.request(PROFILE, {**plain, "op_id": schema.new_op_id()})
    assert state == "refused" and "op_id_reused" in said and "policy may have changed" not in said


def test_an_attached_slot_is_a_slot_that_is_going():
    """`attached` is an agent sitting in its slot; counting it as a failure exits 1 on success."""
    assert set(launch_cli.FILLED) <= set(launch_cli.GOING) | {"orphaned"}
    assert "attached" in launch_cli.GOING


class Progress:
    """A station whose launch moves on each time it is asked, as a real one does over seconds."""

    def __init__(self, *steps):
        self.steps, self.asked = list(steps), 0

    def status(self):
        step = self.steps[min(self.asked, len(self.steps) - 1)]
        self.asked += 1
        if isinstance(step, Exception):
            raise step
        return {"slots": step}


def _clock(step=1.0):
    now = [0.0]

    def tick():
        now[0] += step
        return now[0]
    return tick


def test_a_launch_is_followed_through_each_state_until_it_settles():
    """«reserved» is where a launch starts, not how it ended; the person is shown the rest."""
    said = []
    station = Progress([{"slot": "codex-1", "op_id": "op_a", "state": "reserved"}],
                       [{"slot": "codex-1", "op_id": "op_a", "state": "started"}],
                       [{"slot": "codex-1", "op_id": "op_a", "state": "joined"}])
    final = launch_cli.follow(station, {"op_a": "codex-1"}, seconds=30, out=said.append,
                              sleep=lambda _s: None, clock=_clock(0.1))
    assert final == {"op_a": "joined"}
    assert [line.strip() for line in said] == ["codex-1: reserved", "codex-1: started", "codex-1: joined"]


def test_a_failed_launch_says_why_and_is_not_waited_on_further():
    """A missing program settles at once; the launcher must not sit out the whole window on it."""
    said = []
    station = Progress([{"slot": "codex-1", "op_id": "op_a", "state": "failed", "class": "missing_cli"}])
    final = launch_cli.follow(station, {"op_a": "codex-1"}, seconds=30, out=said.append,
                              sleep=lambda _s: None, clock=_clock(0.1))
    assert final == {"op_a": "failed"} and station.asked == 1
    assert "missing_cli" in said[0]


def test_following_stops_at_its_deadline_and_says_what_is_still_starting():
    """The dashboard must open even when an agent is slow; the person is told which one."""
    said = []
    station = Progress([{"slot": "codex-1", "op_id": "op_a", "state": "reserved"}])
    final = launch_cli.follow(station, {"op_a": "codex-1"}, seconds=3, out=said.append,
                              sleep=lambda _s: None, clock=_clock(1.0))
    assert final == {"op_a": "reserved"}
    assert "still starting: codex-1" in said[-1]


def test_a_station_that_stops_answering_ends_the_watch_not_the_command():
    """What was asked is recorded; a watcher that raised here would hide that from the person."""
    said = []
    station = Progress(RuntimeError("socket gone"))
    assert launch_cli.follow(station, {"op_a": "codex-1"}, seconds=30, out=said.append,
                             sleep=lambda _s: None, clock=_clock(0.1)) == {}
    assert "still starting: codex-1" in said[-1]


# -- S2.10: through the outbox ---------------------------------------------------------

def test_no_answer_leaves_the_request_in_the_outbox_and_the_daemon_sends_the_same_op(world, monkeypatch):
    """The command's one attempt got nothing; the op stays on disk and the
    daemon's sender loop sends it again — the SAME op_id, the same content —
    until the hub answers. It is not executed here: the station gets it from
    the feed, where its journal claims the op_id once."""
    import asyncio
    from collab.client import operations
    from collab.client.daemon import Daemon
    world.hub.answer = HubError("connection reset")
    state, said = bring(world)
    op_id = world.hub.ops[0]["op_id"]
    assert state == "unanswered" and f"--request {op_id}" in said
    box = operations.Outbox(PROFILE.dir)
    assert box.get(op_id)["state"] == "queued"

    world.hub.answer = None
    monkeypatch.setattr("collab.client.hub_client.HubClient", lambda *a, **k: world.hub)
    monkeypatch.setattr("collab.routes.options", lambda profile: {})
    monkeypatch.setattr(operations.Outbox, "due", lambda self, **k: [op_id])
    subject = Daemon.__new__(Daemon)
    subject.profile = PROFILE

    async def run():
        subject._send_outbox()
        await subject._outbox_sending

    asyncio.run(run())
    assert box.get(op_id)["state"] == "recorded"
    assert [op["op_id"] for op in world.hub.ops] == [op_id, op_id]
    assert schema.digest(world.hub.ops[0]) == schema.digest(world.hub.ops[1])
    assert world.station.executed == [], "the daemon records; the feed hands it to the station"


def test_a_full_outbox_is_said_and_the_command_fails(world, monkeypatch):
    from collab.client import operations
    monkeypatch.setattr(operations, "MAX_QUEUED", 0)
    state, said = bring(world)
    assert state == "full" and state not in launch_cli.GOING
    assert "already waiting to reach the hub" in said and "Nothing was dropped" in said
    assert world.hub.ops == [] and world.station.executed == []


def test_a_request_the_hub_deferred_stays_queued_and_says_when(world):
    from collab.client.hub_client import OpDeferred
    world.hub.answer = OpDeferred(45)
    state, said = bring(world)
    assert state == "deferred" and "45 s" in said and world.station.executed == []


@pytest.mark.parametrize("negotiated, kinds, said", [
    (0, ["launch.request"], "version_not_negotiated"),
    (1, ["wake.request"], "does not run launch.request"),
])
def test_a_request_the_hub_did_not_agree_to_is_refused_here_and_never_queued(
        world, monkeypatch, negotiated, kinds, said):
    """S2.10: what the hub negotiated at join is checked before the outbox;
    the hub's own answer stays final for a profile that was told nothing."""
    from collab.client import operations
    monkeypatch.setattr(PROFILE, "orchestration", negotiated, raising=False)
    monkeypatch.setattr(PROFILE, "orchestration_kinds", kinds, raising=False)
    state, text = bring(world)
    assert state == "refused" and said in text
    assert world.hub.ops == [] and world.station.executed == []
    assert operations.Outbox(PROFILE.dir).figures()["queued"] == 0


def test_a_profile_told_nothing_is_not_checked_here(world, monkeypatch):
    monkeypatch.setattr(PROFILE, "orchestration", None, raising=False)
    state, _ = bring(world)
    assert state in launch_cli.GOING and len(world.hub.ops) == 1


def test_start_rearms_an_agent_replaced_in_its_pane_and_says_so_once(world, monkeypatch, capsys):
    """`collab start` is what a new agent in an old pane runs.

    The wake stayed armed on the pid of the agent that had gone, so the
    replacement could never be typed into, and its thread record moved to a
    generation naming the dead process. The binding module decides whether to
    re-arm and answers a sentence or nothing; this holds that `collab start`
    asks it, with the caller's own profile, says what it answered, and that a
    failure there never stops the start.
    """
    from collab import cli, config, hosttool, runtime_settings
    from collab.client import thread_binding
    monkeypatch.setattr(config.SessionProfile, "current", classmethod(lambda cls: PROFILE))
    monkeypatch.setattr(cli, "_is_listening", lambda profile, status: True)
    monkeypatch.setattr(cli, "read_status", lambda profile: {})
    monkeypatch.setattr(hosttool, "detect", lambda *a, **k: "codex")
    monkeypatch.setattr(runtime_settings, "get", lambda name: {"team": TEAM, "launch_profiles": {},
                                                               "terminal_backend": "auto"}[name])
    monkeypatch.setattr(launch_cli, "terminal_line", lambda setting: ("tmux", True, None))
    monkeypatch.setattr(launch_cli.shutil, "which", lambda program: f"/usr/bin/{program}")
    asked = []
    answers = iter(["the agent in pane %7 was replaced (process 41 → 42): the wake now reaches "
                    "the new one, thread generation 2", ""])

    def rearm(profile):
        asked.append(profile)
        return next(answers)

    monkeypatch.setattr(thread_binding, "rearm_if_replaced", rearm)
    args = argparse.Namespace(bring=None, slot="", agent="", request="", no_tunnel=False, terminal="")
    assert launch_cli.cmd_start(args) == 0
    assert asked == [PROFILE]
    assert "was replaced (process 41 → 42)" in capsys.readouterr().out
    assert launch_cli.cmd_start(args) == 0
    assert "was replaced" not in capsys.readouterr().out, "nothing to say the second time"

    def broken(profile):
        raise RuntimeError("tmux is gone")

    monkeypatch.setattr(thread_binding, "rearm_if_replaced", broken)
    assert launch_cli.cmd_start(args) == 0, "a fault while re-arming never stops a start"
    said = capsys.readouterr().out
    assert "could not check whether this agent replaced another" in said and "RuntimeError" in said
    assert "collab wake set" in said, "and it is said, with the way to re-arm by hand"


def test_a_repeated_request_id_with_other_content_while_queued_runs_nothing(world):
    """C18, the reviewer's sequence: the first attempt got no answer and is
    queued; `--request <id>` is repeated with a changed brief. The station used
    to run the NEW content while the hub recorded the OLD."""
    first = schema.new_op_id()
    world.hub.answer = HubError("connection reset")
    assert bring(world, request_id=first)[0] == "unanswered"
    world.hub.answer = None
    state, said = bring(world, request_id=first, brief="a different brief")
    assert state == "refused" and "different content" in said and "nothing was replaced" in said
    assert world.station.executed == []
    assert [op["op_id"] for op in world.hub.ops] == [first], "the changed op was sent"
