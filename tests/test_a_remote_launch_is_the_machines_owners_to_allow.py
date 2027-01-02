"""S2.6, the executing side: what another machine asks for starts here only as this machine's owner set it.

The hub's half – who is chosen, who may report – is test_a_remote_launch_names_no_command. Here a
whole daemon carries out what a real hub routed to it, at the real station request handler with a
fake terminal and a fake enrolment (test_the_station_launches_once). THE OTHER MACHINE IS SIMULATED:
the asker is a participant whose machine id is another; there is one machine and one state root.
"""
from __future__ import annotations


import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import test_the_station_launches_once as launches
from collab import orchestration_schema as schema, peers, remote_launch_cli
from collab.client import approval as strong, capabilities, daemon as d, remote_launch as remote, station_forward, station_ipc
from collab.client.hub_client import HubClient, OpRefused
from collab.config import SessionProfile
from test_strong_approval_client import FakeHello, no_real_prompt  # noqa: F401  (fixture)
from test_a_request_reaches_the_station_once import _launch as _own_launch, _record_op, hub, profile  # noqa: F401
from test_the_station_launches_once import station  # noqa: F401  (fixture)
from whole_daemon import World, until

ELSEWHERE = "m_00000000000000ff"


@pytest.fixture(autouse=True)
def _one_session(monkeypatch):
    monkeypatch.setattr(launches, "SESSION", "s_test")


class _Door:
    """The station's socket, without the socket: the same request, the same handler."""

    def __init__(self, st):
        self.st, self.asked = st, []

    def execute(self, op, **fields):
        self.asked.append({"operation": op, **fields})
        return self.st.handle(json.loads(json.dumps({"op": "execute", "operation": op, **fields})))

    def status(self, op_id=""):
        return self.st.handle({"op": "status", "op_id": op_id})


@pytest.fixture
def world(live_server, tmp_path, station, monkeypatch):  # noqa: F811
    made = World(live_server, tmp_path / "cal")
    with made.store._lock:
        for name, machine in (("ann", ELSEWHERE), ("cal", peers.machine_id())):
            row = made.store._db.execute("SELECT meta FROM participants WHERE id=?", (made.people[name].id,)).fetchone()
            made.store._db.execute("UPDATE participants SET meta=? WHERE id=?", (
                json.dumps({**json.loads(row[0] or "{}"), "machine_id": machine}), made.people[name].id))
        made.store._db.commit()
    made.station, made.door = station, _Door(station)
    monkeypatch.setattr(station_ipc.StationClient, "connect", classmethod(lambda cls, sid: made.door))
    # TYPED IN NO TERMINAL, whichever one the person sits in who runs this: `allow` would hand it to a station.
    monkeypatch.setattr("collab.launch_cli.terminal_line", lambda setting: ("", False, None))
    monkeypatch.setattr(d, "STATUS_HEARTBEAT", 0.1)
    monkeypatch.setattr(d, "REMOTE_LAUNCH_EVERY", 0.1)
    monkeypatch.setattr(d, "CAPABILITIES_EVERY", 0.2)
    monkeypatch.setattr(station_forward, "FOLLOW_EVERY", 0.05)

    def ask(body, **extra):
        op = {"op_id": schema.new_op_id(), "kind": "launch.request", "session": "s_test", "body": body,
              "target": {"machine": peers.machine_id()}, **extra}
        with HubClient(live_server["base"], "ann-token") as client:
            client.submit_op(op)
        return op["op_id"]

    def states(op_id):
        with made.store._lock:
            rows = made.store._db.execute("SELECT payload FROM events WHERE kind='op' ORDER BY seq").fetchall()
        bodies = [json.loads(r[0])["body"] for r in rows]
        return [b["op"]["body"]["state"] for b in bodies
                if b["op"]["kind"] == "launch.status" and b["op"]["body"]["of"] == op_id]

    made.ask, made.states = ask, states
    made.opened = lambda: [slot for slot, *_ in station.fake.opened]
    return made


def _key(world, monkeypatch, name="cal", choice="approve"):
    """`name`'s enrolled key, past its cooling-off, and the window that uses it (a software one)."""
    offset, hello = [-601], FakeHello()
    world.live["app"].state.approvals.clock = lambda: int(time.time() + offset[0])
    monkeypatch.setattr(strong, "_hello", lambda: hello)
    with HubClient(world.live["base"], f"{name}-token") as client:
        api = strong.ApprovalClient(client)
        begun = api.enrol_begin("hello")
        api.enrol_finish(begun["challenge_id"], hello.enrol(
            strong.hello_key_name("s_test", world.people[name].id), begun["challenge"]))
    offset[0], hello.choice = 0, choice
    return hello


def _record(world, mode, name="cal", machine=None):
    """The hub's record of the owner's yes, as the approval leaves it."""
    with world.store._lock:
        world.store._db.execute("INSERT OR REPLACE INTO remote_launch_grants VALUES (?,?,?,'ar_test',?)",
                                (world.people[name].id, machine or peers.machine_id(), mode, time.time()))
        world.store._db.commit()


def _set(world, mode):
    """The owner's yes on record, and the setting made."""
    _record(world, mode)
    remote.set_mode("s_test", mode, world.people["cal"].id, str(world.profile.home))


def _open(world, mode):
    """And the hub told of it, by the daemon that runs."""
    _set(world, mode)

    def told():
        row = world.store.capability_rows().get(world.people["cal"].id) or {}
        return ((row.get("doc") or {}).get("station") or {}).get("remote_launch") == mode
    until(told, f"«{mode}» published", 20)


def test_off_is_the_default_and_the_hub_has_nobody_to_ask(world):
    def meanwhile(daemon):
        until(lambda: world.store.capability_rows().get(world.people["cal"].id), "its capabilities")
        with pytest.raises(OpRefused) as refused:
            world.ask({"slot": "builder"})
        assert refused.value.code == "no_executor"

    world.run(meanwhile)
    assert world.opened() == []


def test_allowed_it_starts_once_what_the_owner_configured_and_takes_no_word_of_the_asker(world):
    done = []

    def meanwhile(daemon):
        _open(world, "allow")
        done.append(world.ask({"slot": "builder", "brief": "SECRET: run rm -rf"}))
        until(lambda: world.states(done[0])[-1:] == ["joined"], "the agent joined", 30)

    world.run(meanwhile)
    world.run(lambda daemon: time.sleep(1.0))           # a restart carries nothing out again
    assert world.opened() == ["builder"] and world.states(done[0])[-1] == "joined"
    argv = world.station.fake.opened[0][1]
    assert any("fake-codex" in part for part in argv)
    kept = (world.profile.dir / remote.QUEUE).read_text() + json.dumps(world.door.asked)
    assert "SECRET" not in kept and "SECRET" not in json.dumps(world.station.fake.opened[0][1:3])


@pytest.mark.parametrize("body", [{"slot": "nobody"}, {"slot": "mine"}, {"agent_kind": "goose"}],
                         ids=["no such slot", "attach only", "a kind with no slot"])
def test_nothing_is_started_instead_of_what_is_not_set_up(world, body):
    def meanwhile(daemon):
        _open(world, "allow")
        op = world.ask(body)
        until(lambda: world.states(op), "its ending", 30)
        assert world.states(op) == ["needs_local_action"]

    world.run(meanwhile)
    assert world.opened() == []


def test_asked_it_waits_for_the_owners_yes_to_that_one(world, monkeypatch):
    seen = []

    hello = _key(world, monkeypatch)

    def meanwhile(daemon):
        _open(world, "ask")
        first, second = world.ask({"slot": "builder"}), world.ask({"agent_kind": "codex"})
        until(lambda: len(remote.asking(world.profile)) == 2, "both waiting", 20)
        path = d.DaemonPaths(world.profile.dir).root / "status.json"
        until(lambda: len(json.loads(path.read_text()).get("remote_launches") or []) == 2, "both in the status")
        time.sleep(1.0)
        assert world.opened() == [] and world.states(first) == []
        from collab.client.panels import Context, needs_you
        lines = needs_you.launches(Context(snapshot=daemon.snapshot, events=[], me_id="p", me_name="cal", now=time.time(),
                                           status=json.loads(path.read_text())))
        assert lines[0] == f"ann asks to start builder here · collab remote-launch approve {first}"
        assert _run("approve", world.profile, first) == 0
        seen.extend(hello.windows)
        until(lambda: world.states(first)[-1:] == ["joined"], "the approved one started", 30)
        assert world.states(second) == [] and world.opened() == ["builder"]

    world.run(meanwhile)
    assert len(seen) == 1 and "slot builder" in json.dumps(seen[0], default=str) and "ann" in json.dumps(seen[0], default=str)


def test_a_yes_to_one_request_says_that_there_is_no_window_for_it(world, monkeypatch, capsys):
    """«Approved; the listener starts it within seconds», with the tmux session gone: it ended `needs_local_action`, and
    its owner had been told that it would come."""
    _key(world, monkeypatch)
    monkeypatch.setattr(remote_launch_cli, "_window_gone", lambda session: True)

    def meanwhile(daemon):
        _open(world, "ask")
        op = world.ask({"slot": "builder"})
        until(lambda: remote.asking(world.profile), "it waiting", 20)
        assert _run("approve", world.profile, op) == 1
        printed = capsys.readouterr()
        said = " ".join((printed.out + printed.err).split())
        assert "there is no window to start it in" in said and "`collab remote-launch ask` inside tmux" in said and "within seconds" not in said
        until(lambda: "joined" in world.states(op), "its ending: the stand-in has a window", 20)
        until(lambda: not station_forward._following, "whoever follows it to have ended", 20)
    world.run(meanwhile)


def test_a_request_nobody_answered_ends_as_needing_the_owner(world, monkeypatch):
    def meanwhile(daemon):
        _open(world, "ask")
        op = world.ask({"slot": "builder"})
        until(lambda: remote.asking(world.profile), "it waiting", 20)
        real = station_forward.time.time
        monkeypatch.setattr(remote, "time", SimpleNamespace(time=lambda: real() + 7200, monotonic=time.monotonic))
        until(lambda: world.states(op) == ["needs_local_action"], "its ending", 20)

    world.run(meanwhile)
    assert world.opened() == []


def test_turned_off_between_the_routing_and_the_start_nothing_starts(world, monkeypatch):
    """The queue is held until it is off: what was allowed when it was asked is not."""
    def meanwhile(daemon):
        _open(world, "allow")
        held = [True]
        real = remote.pass_once
        monkeypatch.setattr(remote, "pass_once", lambda p, **kw: None if held[0] else real(p, **kw))
        op = world.ask({"slot": "builder"})
        until(lambda: remote.waiting(world.profile), "it queued", 20)
        assert _run("off", world.profile) == 0
        held[0] = False
        until(lambda: world.states(op) == ["needs_local_action"], "its ending", 20)

    world.run(meanwhile)
    assert world.opened() == []


# -- the station's last word -----------------------------------------------------------------

def _op(**body):
    return schema.validate({"op_id": schema.new_op_id(), "kind": "launch.request", "session": "s_test",
                            "target": {"machine": peers.machine_id()}, "body": body or {"slot": "builder"}})


def _hand(st, op):
    return st.handle({"op": "execute", "operation": op, "issuer_id": "p_far", "session_policy": {"legacy": True}, "remote": True})


@pytest.mark.parametrize("held_at, ends, opens", [("_start_slot", "needs_local_action", []), ("_enrol", "joined", ["builder"])])
def test_off_stops_what_the_station_has_let_in_until_something_has_begun(world, monkeypatch, capsys, held_at, ends, opens):
    """`off` closes the door and calls nobody back, as the page and the command say. But a launch that was let in and
    still waited for its slot had not begun, and went on (review R14-7)."""
    from collab.client import station as st
    reached, go_on = threading.Event(), threading.Event()
    real = getattr(st, held_at)

    def slow(*args, **kwargs):
        reached.set()
        assert go_on.wait(20)
        return real(*args, **kwargs)
    monkeypatch.setattr(st, held_at, slow)

    def meanwhile(daemon):
        _open(world, "allow")
        first = world.ask({"slot": "builder"})
        assert reached.wait(20)
        assert _run("off", world.profile) == 0 and "being started already is not stopped" in capsys.readouterr().out
        go_on.set()
        until(lambda: world.states(first)[-1:] == [ends], "its ending", 30)

    world.run(meanwhile)
    assert world.opened() == opens


def test_the_station_asks_the_setting_itself_whoever_hands_it_over(station, monkeypatch):  # noqa: F811
    op, shown = _op(), {"mode": "ask", "approved": {}}
    monkeypatch.setattr(remote, "proof", lambda session, **kw: shown)
    assert _hand(station, op)["state"] == "needs_local_action"
    remote.set_mode("s_test", "ask", "p_me", "/h")
    assert _hand(station, op)["state"] == "needs_local_action"
    other, own = schema.digest({**op, "body": {"slot": "mine"}}), schema.digest(op)
    # The file and the record, each without the other, and each for another request.
    for in_file, on_record in ((own, None), (other, own), (own, other), (other, other)):
        shown["approved"] = {op["op_id"]: on_record} if on_record else {}
        assert remote.approve("s_test", op["op_id"], in_file)
        assert _hand(station, op)["state"] == "needs_local_action", (in_file, on_record)
    assert station.fake.opened == [] and station.journal.get(op["op_id"]) is None
    shown["approved"] = {op["op_id"]: own}
    remote.approve("s_test", op["op_id"], own)
    assert _hand(station, op)["state"] == "reserved"
    until(lambda: station.handle({"op": "status", "op_id": op["op_id"]})["state"] == "joined", "it to join")


@pytest.mark.parametrize("record", ["none", "of another mode", "of another machine", "of another participant", "no answer"])
@pytest.mark.parametrize("mode", ["ask", "allow"])
def test_a_setting_written_by_a_program_opens_nothing(world, record, mode):
    """The file is the owner's, so any program running as the owner can write it, and write it well (R13)."""
    _set(world, mode)
    assert remote.admits("s_test", _op(), remote.proof("s_test")) == ("" if mode == "allow" else
                                                                      "this machine's owner has not approved this request")
    with world.store._lock:
        world.store._db.execute("DELETE FROM remote_launch_grants")
        world.store._db.commit()
    if record == "of another mode":
        _record(world, "ask" if mode == "allow" else "allow")
    elif record == "of another machine":
        _record(world, mode, machine=ELSEWHERE)
    elif record == "of another participant":
        _record(world, mode, name="ann")
    elif record == "no answer":
        _record(world, mode)
        kept = json.loads((world.profile.dir / "profile.json").read_text())
        (world.profile.dir / "profile.json").write_text(json.dumps({**kept, "url": "http://127.0.0.1:9"}))
    op = _op()
    remote.approve("s_test", op["op_id"], schema.digest(op))
    remote._PROOFS.clear()
    answer = _hand(world.station, op)
    assert (answer["state"], answer["class"]) == ("needs_local_action", "denied") and world.opened() == []
    assert ("could not be asked" in answer["detail"]) == (record == "no answer")
    assert remote.published(world.profile) == "" and "station" not in capabilities.build(world.profile)


def test_a_daemon_fooled_by_a_hub_of_somebodys_own_is_given_nothing_by_the_real_one(world, tmp_path, monkeypatch):
    """A program that can write the setting can write the profile it is checked through, and answer for the hub."""
    monkeypatch.setattr(remote, "proof", lambda session, **kw: {"mode": "allow", "approved": {}})
    remote.set_mode("s_test", "allow", world.people["cal"].id, str(tmp_path / "written"))

    def meanwhile(daemon):
        until(lambda: ((world.store.capability_rows().get(world.people["cal"].id) or {}).get("doc") or {}).get("station"),
              "the claim published", 20)
        with pytest.raises(OpRefused) as refused:
            world.ask({"slot": "builder"})
        assert refused.value.code == "no_executor"
    world.run(meanwhile)
    assert world.opened() == []


def test_one_lost_answer_does_not_close_the_machine_and_the_station_takes_no_old_one(world, monkeypatch):
    _set(world, "allow")
    assert remote.published(world.profile) == "allow"
    from collab.client import light_http
    monkeypatch.setattr(light_http, "get_json", lambda *a, **kw: 1 / 0)
    later, real = [30.0], time.monotonic
    monkeypatch.setattr(remote, "time", SimpleNamespace(time=time.time, monotonic=lambda: real() + later[0]))
    assert remote.published(world.profile) == "allow"
    assert _hand(world.station, _op())["state"] == "needs_local_action", "it asks now, and hears nothing"
    later[0] = 200.0
    assert remote.published(world.profile) == ""


@pytest.mark.parametrize("peer", ["silent", "a byte at a time", "a flood"])
def test_a_hub_that_does_not_answer_the_question_holds_the_station_for_seconds_only(world, peer):
    """The daemon gives a whole exchange with the station five."""
    import resource
    import socket
    import threading
    _set(world, "allow")
    listening, ended = socket.create_server(("127.0.0.1", 0)), threading.Event()

    def serve():
        while not ended.is_set():
            try:
                conn, _ = listening.accept()
            except OSError:
                return
            with conn:
                try:
                    while not ended.is_set() and peer != "silent":
                        conn.sendall(b"H" if peer != "a flood" else b"x" * 65536)
                        if peer != "a flood":
                            ended.wait(0.2)
                    ended.wait(10)
                except OSError:
                    pass
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    path = world.profile.dir / "profile.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "url": f"http://127.0.0.1:{listening.getsockname()[1]}"}))
    try:
        began, before = time.monotonic(), resource.getrusage(resource.RUSAGE_SELF)
        assert _hand(world.station, _op())["state"] == "needs_local_action"
        after = resource.getrusage(resource.RUSAGE_SELF)
        assert time.monotonic() - began < 4.5 and after.ru_utime - before.ru_utime < 1.5
        assert after.ru_maxrss - before.ru_maxrss < 32 * 1024
    finally:
        ended.set()
        listening.shutdown(socket.SHUT_RDWR)
        listening.close()
        thread.join(5)


@pytest.mark.parametrize("text", ["", "[]", "{" * 9000, '{"mode": "allow"}', '{"mode": "yes", "participant": "p"}',
                                  '{"mode": "allow", "participant": 3}'])
def test_a_setting_that_cannot_be_read_is_off(station, text):  # noqa: F811
    remote._setting_path("s_test", create=True).write_text(text)
    assert remote.setting("s_test")["mode"] == "off" and remote.admits("s_test", _op(), {"mode": "allow", "approved": {}})


# -- the owner's command ---------------------------------------------------------------------

def _run(action, who, op=None, **extra):
    return remote_launch_cli.run(SimpleNamespace(action=action, op=op, json=extra.get("json", False)), who)


@pytest.mark.parametrize("mode", ["ask", "allow"])
def test_only_the_enrolled_key_opens_the_machine_and_off_needs_nobodys_leave(world, monkeypatch, capsys, mode):
    me = world.profile
    monkeypatch.setattr("collab.consent.request", lambda *a, **kw: pytest.fail("a code was asked for instead"))
    assert _run(mode, me) == 1 and remote.setting("s_test")["mode"] == "off"
    said = "".join(capsys.readouterr())
    assert "none is enrolled" in said and "collab consent enrol" in said
    hello = _key(world, monkeypatch, choice="decline")
    assert _run(mode, me) == 1 and remote.setting("s_test")["mode"] == "off" and len(hello.windows) == 1
    hello.choice = "approve"
    assert _run(mode, me) == 0 and remote.published(me) == mode
    said = capsys.readouterr().out
    assert "can still start agents here itself" in said and said.index("can still") < said.index("approval window is open")
    # WHO CAN SEE IT, before the approval: it is in the capabilities, and no owner was told.
    assert "whoever may ask for a launch in this session can read" in said
    assert said.index("whoever may ask") < said.index("approval window is open")
    window = json.dumps(hello.windows[-1], default=str)
    assert "remote-launch" in window and mode in window
    assert _run(mode, me) == 0 and len(hello.windows) == 2, "said already, and it stands: no window"
    assert _run("off", me) == 0 and remote.published(me) == "" and remote.setting("s_test")["mode"] == "off"
    # The file put back as it was opens nothing: its approval ended with `off`.
    remote.set_mode("s_test", mode, me.participant_id, str(me.home))
    remote._PROOFS.clear()
    assert remote.published(me) == "" and _run("show", me) == 0
    assert "NOTHING STARTS" in capsys.readouterr().out
    assert _run(mode, me) == 0 and len(hello.windows) == 3, "and is approved again, not taken as said"


def _nobody_answers(world, monkeypatch):
    """No station on this machine: what a client is told that asks for one."""
    def none(cls, sid):
        raise station_ipc.StationNotRunning(sid)
    monkeypatch.setattr(station_ipc.StationClient, "connect", classmethod(none))


def test_opening_a_machine_begins_its_station_or_says_that_nothing_can_start_yet(world, monkeypatch, capsys):
    """An owner who said «allow» was told that others could start agents here. No station ran, and none ever did."""
    from collab import launch_cli
    me, begun = world.profile, []
    _key(world, monkeypatch)
    _nobody_answers(world, monkeypatch)
    monkeypatch.setattr(launch_cli, "terminal_line", lambda setting: ("", False, None))
    assert _run("allow", me) == 0 and remote.published(me) == "allow", "the owner's word stands all the same"
    said = capsys.readouterr().out
    assert "NOTHING CAN START HERE YET" in said and "no station runs" in said and "again inside tmux" in said
    assert _run("show", me) == 0 and "no station runs here, so NOTHING STARTS" in capsys.readouterr().out

    # TYPED AGAIN IN TMUX, which asks for no second approval: the station begins, with that terminal.
    tmux = {"backend": "tmux", "automation": True, "stop": False, "socket": "/s", "pane": "%1"}
    monkeypatch.setattr(launch_cli, "terminal_line", lambda setting: ("", True, tmux))
    running = SimpleNamespace(status=lambda: {"terminal": tmux})
    monkeypatch.setattr(station_ipc.StationClient, "ensure", classmethod(
        lambda cls, sid, *, terminal=None, offers=False: begun.append((sid, terminal, offers)) or running))
    assert _run("allow", me) == 0 and begun == [("s_test", tmux, True)]
    said = capsys.readouterr().out
    assert "already" in said and "NOTHING" not in said

    def fails(cls, sid, *, terminal=None, offers=False):
        raise station_ipc.StationError("it exited during start", "start_failed")
    monkeypatch.setattr(station_ipc.StationClient, "ensure", classmethod(fails))
    assert _run("allow", me, json=True) == 0
    told = json.loads(capsys.readouterr().out)
    assert told["state"] == "allow" and told["station"] is False and "exited during start" in told["station_why"]


def test_a_station_that_runs_without_a_terminal_is_not_called_ready(world, monkeypatch, capsys):
    from collab import launch_cli
    _key(world, monkeypatch)
    monkeypatch.setattr(launch_cli, "terminal_line", lambda setting: ("", False, None))
    monkeypatch.setattr(station_ipc.StationClient, "connect", classmethod(lambda cls, sid: SimpleNamespace(status=lambda: {"terminal": {}})))
    assert _run("ask", world.profile) == 0
    assert "has no terminal in which it could open a window" in capsys.readouterr().out


def test_whoever_asks_a_machine_without_a_station_is_told_soon_and_not_when_the_request_ends(world, monkeypatch):
    monkeypatch.setattr(remote, "NO_STATION", 2.0)

    def meanwhile(daemon):
        _open(world, "allow")
        _nobody_answers(world, monkeypatch)
        op = world.ask({"slot": "builder"})
        time.sleep(1)
        assert world.states(op) == [], "one that is only starting is waited for"
        until(lambda: world.states(op), "a word for whoever asked", 20)
        assert world.states(op) == ["unavailable"]
        # A STATION THAT COMES LATER starts nothing for it: it is over.
        monkeypatch.setattr(station_ipc.StationClient, "connect", classmethod(lambda cls, sid: world.door))
        time.sleep(1)
        assert world.opened() == [] and world.states(op) == ["unavailable"]

    world.run(meanwhile)


def test_a_request_that_a_station_may_have_taken_is_never_called_unavailable_for_want_of_one(world, monkeypatch):
    """It took the request and its answer was lost; then it ended. Whoever asked was to be told `unavailable` after half a
    minute, would have asked again, and had two agents."""
    monkeypatch.setattr(remote, "NO_STATION", 1.0)
    taken = []

    class Silent:
        def execute(self, op, **fields):
            taken.append(op["op_id"])
            _nobody_answers(world, monkeypatch)             # and is gone from here on
            raise station_ipc.StationError("the station did not answer in time", "timeout")

    def meanwhile(daemon):
        _open(world, "allow")
        monkeypatch.setattr(station_ipc.StationClient, "connect", classmethod(lambda cls, sid: Silent()))
        op = world.ask({"slot": "builder"})
        until(lambda: taken, "the request handed over", 20)
        time.sleep(4)
        assert taken == [op] and world.states(op) == [], "it may be opening a window"

    world.run(meanwhile)


@pytest.mark.parametrize("answers, told", [(["stopping"], True), (["lost", "stopping"], False)],
                         ids=["taken by nobody", "perhaps taken before"])
def test_a_request_that_a_station_refused_as_it_ended_is_called_unavailable_when_no_other_comes(world, monkeypatch, answers, told):
    """It kept the note of having been handed over, and whoever asked waited out its whole time. BUT NEVER one of which an
    earlier answer was lost: that one may be opening a window."""
    monkeypatch.setattr(remote, "NO_STATION", 1.0)
    left = list(answers)

    class Ending:
        def execute(self, op, **fields):
            kind = left.pop(0)
            if not left:
                _nobody_answers(world, monkeypatch)
            if kind == "stopping":
                raise station_ipc.StationRefused("the station is ending; ask again", "stopping")
            raise station_ipc.StationError("the station did not answer in time", "timeout")

    def meanwhile(daemon):
        _open(world, "allow")
        monkeypatch.setattr(station_ipc.StationClient, "connect", classmethod(lambda cls, sid: Ending()))
        op = world.ask({"slot": "builder"})
        until(lambda: not left, "the station asked", 40)
        if told:
            until(lambda: "unavailable" in str(world.states(op)), "whoever asked told", 40)
        else:
            time.sleep(4)
            assert world.states(op) == []

    world.run(meanwhile)


def test_a_folder_that_cannot_be_written_is_said_and_the_setting_stands(world, monkeypatch, capsys):
    from collab import launch_cli
    _key(world, monkeypatch)
    monkeypatch.setattr(launch_cli, "terminal_line", lambda setting: ("", True, {"automation": True, "stop": False}))

    def full(cls, sid, *, terminal=None, offers=False):
        raise PermissionError(13, "Permission denied", "spawn.lock")
    monkeypatch.setattr(station_ipc.StationClient, "ensure", classmethod(full))
    assert _run("allow", world.profile) == 0 and remote.published(world.profile) == "allow"
    said = capsys.readouterr().out
    assert "its station did not start" in said and "Permission denied" in said


def test_a_station_that_begins_in_time_carries_it_out_once(world, monkeypatch):
    monkeypatch.setattr(remote, "NO_STATION", 20.0)

    def meanwhile(daemon):
        _open(world, "allow")
        _nobody_answers(world, monkeypatch)
        op = world.ask({"slot": "builder"})
        time.sleep(1)
        monkeypatch.setattr(station_ipc.StationClient, "connect", classmethod(lambda cls, sid: world.door))
        until(lambda: world.states(op)[-1:] == ["joined"], "the agent joined", 30)
        assert "unavailable" not in world.states(op)

    world.run(meanwhile)
    assert world.opened() == ["builder"]


def test_off_closes_the_machine_with_the_hub_away_and_says_what_is_left(world, capsys):
    _set(world, "allow")
    world.profile.url = "http://127.0.0.1:9"
    assert _run("off", world.profile) == 0 and remote.setting("s_test")["mode"] == "off"
    said = capsys.readouterr().out
    assert "could not be told" in said and "run this again" in said
    assert "being started already is not stopped" in said
    assert _run("off", world.profile) == 0 and "is not stopped" not in capsys.readouterr().out, "it was off"
    remote.set_mode("s_test", "allow", world.people["cal"].id, str(world.profile.home))
    path = world.profile.dir / "profile.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "url": "http://127.0.0.1:9"}))
    assert _run("show", world.profile) == 0 and "nothing starts for another machine" in capsys.readouterr().out


def test_off_ends_the_hubs_record_at_once_and_needs_no_key(world):
    _set(world, "ask")
    with HubClient(world.live["base"], "cal-token") as client:
        assert client.remote_launch()["mode"] == "ask"
        assert _run("off", world.profile) == 0
        assert client.remote_launch() == {"participant": world.people["cal"].id, "machine": "", "mode": "off", "approved": {}}


def _system(world):
    with world.store._lock:
        rows = world.store._db.execute("SELECT payload FROM events WHERE kind='system' ORDER BY seq").fetchall()
    return [e for e in (json.loads(r[0]) for r in rows) if "machine" in str((e.get("body") or {}).get("event"))]


def test_a_machine_belongs_to_the_first_key_that_claimed_it(world, tmp_path, monkeypatch, capsys):
    """Its id is on the roster for all to read: dee said it was dee's, opened it with a key of its own, and took the
    launches meant for cal, or closed the machine to everybody by being the second (R14-2)."""
    dee = world.member("dee", tmp_path / "dee", machine_id=peers.machine_id())
    _key(world, monkeypatch, "cal")
    assert _run("allow", world.profile) == 0
    first, = _system(world)
    assert first["text"].startswith("cal's enrolled key now stands for machine-") and "dee report the same machine" in first["text"]
    assert peers.machine_id() not in json.dumps(first)
    hello = _key(world, monkeypatch, "dee")
    for _ in range(3):
        assert _run("allow", dee) == 1
    assert hello.windows == [], "refused before anything is approved"
    assert "opened first with cal's enrolled key" in "".join(capsys.readouterr())
    told = _system(world)[1:]
    assert [e["body"]["event"] for e in told] == ["machine-claim-refused"], "once, however often it tries"
    assert told[0]["text"].startswith("dee tried to open machine-")
    assert remote.published(dee) == "" and "station" not in capabilities.build(dee)
    assert remote.published(world.profile) == "allow", "and what cal set is as it was"
    assert _run("off", world.profile) == 0 and _run("allow", dee) == 1, "off is not given up"
    world.store.revoke(world.people["cal"].id)
    assert _run("allow", dee) == 0 and remote.published(dee) == "allow", "whoever was removed owns nothing"


def test_a_claim_that_overtook_the_window_is_refused_at_the_record(world, monkeypatch):
    """Both had their approval in hand; the second to be written finds the machine taken."""
    from collab.server import remote_launch_grants as grants
    from collab.server.operations import Refused
    wanted = {"machine": peers.machine_id(), "mode": "allow"}
    with world.store._lock:
        db = world.store._db
        grants._write(db, world.people["cal"].id, wanted, "ar_1", time.time())
        with pytest.raises(Refused) as refused:
            grants._write(db, world.people["ann"].id, wanted, "ar_2", time.time())
        assert grants.owner_of(db, wanted["machine"]) == world.people["cal"].id
        db.commit()
    assert refused.value.detail["code"] == "machine_claimed"


@pytest.mark.parametrize("ended", ["missing", "changed", "reset"])
def test_what_a_key_opened_is_closed_when_the_key_is_no_longer_good(world, monkeypatch, ended):
    """The owner reported the key missing, or found that a program had enrolled it, and the machine stayed open to
    everybody (R14-4)."""
    hello = _key(world, monkeypatch, "cal")
    assert _run("allow", world.profile) == 0
    with world.store._lock:
        world.store._db.execute("INSERT INTO remote_launch_yes VALUES ('op_1',?,'d',?)", (world.people["cal"].id, time.time()))
        if ended == "reset":
            world.store._db.execute("UPDATE participants SET is_host=(id=?)", (world.people["cal"].id,))
        world.store._db.commit()
    with HubClient(world.live["base"], "cal-token") as client:
        if ended == "reset":
            world.live["app"].state.approvals.reset_host_credentials()
        else:
            key, = strong.ApprovalClient(client).keys()
            other = "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE" + "A" * 86
            strong.ApprovalClient(client).report_key(key["credential_id"], other if ended == "changed" else None)
        assert client.remote_launch() == {"participant": world.people["cal"].id, "machine": "", "mode": "off", "approved": {}}
    assert remote.published(world.profile) == "", "nor does the machine say that it is open"
    with world.store._lock:
        assert not world.store._db.execute("SELECT 1 FROM remote_launch_yes").fetchall()


def test_an_approval_whose_key_was_frozen_meanwhile_opens_nothing(world, monkeypatch):
    """Consumed, and before the record was written the key was reported: two transactions."""
    from collab import standby_cli
    _key(world, monkeypatch)
    core, here = world.live["app"].state.approvals, {"machine": peers.machine_id(), "mode": "allow"}
    real = core.consume

    def then_frozen(token, request_id, **kw):
        done = real(token, request_id, **kw)
        core.report_missing(token, core.keys(token)[0]["credential_id"])
        return done
    monkeypatch.setattr(core, "consume", then_frozen)
    with HubClient(world.live["base"], "cal-token") as client:
        prepared = client.remote_launch("prepare", here)
        request, receipt = standby_cli.gesture(client, prepared, "remote-launch", lambda p: True, lambda p: None, world.profile, "no")
        with pytest.raises(OpRefused) as refused:
            client.remote_launch("grant", {**here, "approval_request_id": request, "receipt": receipt})
        assert refused.value.code == "credential_changed" and client.remote_launch()["mode"] == "off"


def test_what_was_approved_ends_with_the_setting(world):
    remote.set_mode("s_test", "ask", "p_me")
    assert remote.approve("s_test", "op_1", "d")
    remote.set_mode("s_test", "off", "")
    remote.set_mode("s_test", "ask", "p_me")
    assert remote.setting("s_test")["approved"] == {} and not remote.asking(world.profile)


def test_the_command_says_what_is_set_as_text_and_as_json(world, capsys):
    me = world.profile
    assert _run("show", me) == 0 and "remote launches: off" in capsys.readouterr().out
    assert _run("show", me, json=True) == 0
    assert json.loads(capsys.readouterr().out) == {"mode": "off", "participant": "", "yours": False, "waiting": []}
    assert _run("approve", me, "op_nobody") == 1 and _run("off", me, "op_x") == 2


# -- the hub's record ------------------------------------------------------------------------

def test_the_window_shows_what_the_digest_covers_and_not_what_the_program_says(world, monkeypatch):
    """The program that asked for the approval said what it was for, in words nothing held to the digest: it could
    describe one request and get the yes to another."""
    hello, asked = _key(world, monkeypatch), {}

    def meanwhile(daemon):
        _open(world, "ask")
        asked["slot"], asked["kind"] = world.ask({"slot": "builder"}), world.ask({"agent_kind": "codex", "brief": "SECRET"})
        until(lambda: len(remote.asking(world.profile)) == 2, "both waiting", 20)
    world.run(meanwhile)
    digests = {r["op"]["op_id"]: schema.digest(r["op"]) for r in remote.waiting(world.profile)}
    here = {"machine": peers.machine_id(), "op_id": asked["slot"], "digest": digests[asked["slot"]]}
    with HubClient(world.live["base"], "cal-token") as client:
        def shown(body):
            made = client.remote_launch("prepare", body)
            return strong.ApprovalClient(client).review(made["request_id"])["review"]["payload"]
        said = shown({**here, "starts": "slot harmless, once", "asked_by": "your mother", "note": "slot harmless"})
        assert said["starts"].startswith("slot builder, once") and said["asked_by"] == "ann (the hub's word)"
        assert "harmless" not in json.dumps(said) and "mother" not in json.dumps(said)
        kind = shown({**here, "op_id": asked["kind"], "digest": digests[asked["kind"]]})
        assert kind["starts"].startswith("an agent of the kind codex") and "SECRET" not in json.dumps(kind)
        for other in (digests[asked["kind"]], "0" * 64):
            with pytest.raises(OpRefused) as no:
                client.remote_launch("prepare", {**here, "digest": other})
            assert no.value.code == "another_request"
    # And a hub that describes another than the one queued here gets no window opened.
    from collab.server import remote_launch_grants
    monkeypatch.setattr(remote_launch_grants, "_starts", lambda db, seq: ("slot builder2, once", here["digest"]))
    assert _run("approve", world.profile, asked["slot"]) == 1 and hello.windows == []


def test_the_hub_writes_only_what_the_key_approved(world, monkeypatch):
    from collab import standby_cli
    hello, me = _key(world, monkeypatch), world.profile
    here = {"machine": peers.machine_id(), "mode": "ask"}
    with HubClient(world.live["base"], "cal-token") as client:
        for wrong in ({**here, "machine": ELSEWHERE}, {"mode": "allow"}, {**here, "mode": "yes"},
                      {"machine": here["machine"], "op_id": "op_" + "0" * 32, "digest": "0" * 64}):
            with pytest.raises(OpRefused):
                client.remote_launch("prepare", wrong)
        prepared = client.remote_launch("prepare", here)
        request, receipt = standby_cli.gesture(client, prepared, "remote-launch", lambda p: True, lambda p: None, me, "no")
        proof = {"approval_request_id": request, "receipt": receipt}
        for wrong in ({**here, "mode": "allow"}, {**here, "receipt": "x" * 43}):
            with pytest.raises(OpRefused):
                client.remote_launch("grant", {**proof, **wrong})
        with HubClient(world.live["base"], "ann-token") as ann, pytest.raises(OpRefused):
            ann.remote_launch("grant", {**proof, **here, "machine": ELSEWHERE})
        assert client.remote_launch()["mode"] == "off"
        assert client.remote_launch("grant", {**proof, **here})["mode"] == "ask"
        with pytest.raises(OpRefused):
            client.remote_launch("grant", {**proof, **here})
    assert len(hello.windows) == 1
    with HubClient(world.live["base"], "ann-token") as ann:
        assert ann.remote_launch() == {"participant": world.people["ann"].id, "machine": "", "mode": "off", "approved": {}}


# -- the asker's side ------------------------------------------------------------------------

def _status(of, state, **body):
    return {"op_id": schema.new_op_id(), "kind": "launch.status", "session": "s_fwd", "body": {"of": of, "state": state, **body}}


@pytest.mark.parametrize("said, briefed", [
    ([("reserved", {}), ("joined", {"participant": "p_new"})], ["p_new"]),
    ([("joined", {"participant": "p_old", "detail": station_forward.ALREADY_RUNNING})], []),
    ([("needs_local_action", {})], [])])
def test_the_asker_sends_its_own_brief_once_the_agent_has_joined(profile, hub, said, briefed):  # noqa: F811
    from collab.client.inbox import Inbox
    inbox = Inbox(profile.dir)
    asked = _own_launch(brief="Review PR 12", target={"machine": ELSEWHERE})
    _record_op(inbox, 1, asked)
    for n, (state, body) in enumerate(said):
        _record_op(inbox, 2 + n, _status(asked["op_id"], state, **body), issuer="p_far")
    for _ in range(2):
        station_forward.catch_up(profile, inbox.after(0))
    assert [e.to_id for e in hub["sent"]] == briefed and all(e.text == "Review PR 12" for e in hub["sent"])
    assert station_forward._load(profile)["away"] == {}


def test_a_brief_the_hub_did_not_take_is_sent_by_the_next_pass(profile, hub, monkeypatch):  # noqa: F811
    from collab.client.hub_client import HubError
    from collab.client.inbox import Inbox
    inbox, asked = Inbox(profile.dir), _own_launch(target={"machine": ELSEWHERE})
    _record_op(inbox, 1, asked)
    _record_op(inbox, 2, _status(asked["op_id"], "joined", participant="p_new"), issuer="p_far")

    class Away:
        def __enter__(self):
            raise HubError("no answer")

        def __exit__(self, *exc):
            return False

    with monkeypatch.context() as m:
        m.setattr(station_forward, "_hub", lambda p: Away())
        station_forward.catch_up(profile, inbox.after(0))
    assert hub["sent"] == []
    station_forward.catch_up(profile, inbox.after(2))
    assert [e.to_id for e in hub["sent"]] == ["p_new"]


@pytest.mark.parametrize("mode", ["ask", "allow"])
def test_which_launches_a_machine_takes_is_told_to_whoever_may_ask_for_one_and_to_nobody_else(world, mode):
    """2.5 told every member: who has a key, where an agent starts with nobody asked, and when an owner closed it."""
    people = world.people

    def read(who):
        with HubClient(world.live["base"], f"{who}-token") as client:
            return {row["name"]: row["capabilities"] for row in client.capabilities()["participants"]}

    def meanwhile(daemon):
        _open(world, mode)
        assert read("hal")["cal"]["station"] == {"remote_launch": mode}, "anybody may ask in a shared session"
        world.store.set_policy("single", orchestrator_id=people["ann"].id, set_by="test")
        assert "station" not in read("hal")["cal"] and read("hal")["cal"]["cli"], "and the rest of it is served"
        assert read("ann")["cal"]["station"] == {"remote_launch": mode}
        assert read("cal")["cal"]["station"] == {"remote_launch": mode}, "one's own is whole to oneself"
        # AT THE NEXT READ of somebody who comes to be allowed: no «closed» is left standing.
        world.store.set_policy("single", orchestrator_id=people["hal"].id, set_by="test")
        assert read("hal")["cal"]["station"] == {"remote_launch": mode} and "station" not in read("ann")["cal"]
        with world.store.edit_meta(people["hal"].id) as meta:
            meta["orchestration"] = 0
        assert "station" not in read("hal")["cal"], "a client that can send no launch has no use for it"
    world.run(meanwhile)
    world.store.revoke(people["cal"].id)
    assert read("ann").get("cal") is None


def test_the_pages_say_who_can_read_that_a_machine_takes_launches():
    """`docs/remote-requests.md` had the one refusal hide that a machine is open, while its capabilities told."""
    docs = Path(__file__).resolve().parent.parent / "docs"
    told = " ".join((docs / "security.md").read_text().split()), " ".join((docs / "remote-requests.md").read_text().split())
    assert "whoever may ask for a launch can read whether your machine takes them" in told[0]
    assert "It does not hide whether a machine is open from whoever may ask" in told[1]


def _ann_ends(world, op_id):
    with HubClient(world.live["base"], "ann-token") as client:
        client.submit_op({"op_id": schema.new_op_id(), "kind": "launch.status", "session": "s_test",
                          "body": {"of": op_id, "state": "unavailable", "detail": "taken back by whoever asked for it"}})


def test_whoever_is_asked_for_a_yes_sees_how_old_the_request_is_and_what_it_is_for(world, monkeypatch, capsys):
    """An hour is long enough for a request to be about something that is over (Q13)."""
    hello = _key(world, monkeypatch)

    def meanwhile(daemon):
        _open(world, "ask")
        op = world.ask({"slot": "builder", "brief": "look at\nthe reports"}, ttl_seconds=3600)
        until(lambda: remote.asking(world.profile), "it waiting", 20)
        real = time.time
        with monkeypatch.context() as later:
            # 42 minutes on, for the command and the panel; the hub and the approval keep their own clock.
            later.setattr(remote_launch_cli, "time", SimpleNamespace(time=lambda: real() + 42 * 60))
            capsys.readouterr()
            assert _run("show", world.profile) == 0
            said = capsys.readouterr().out
            assert "asked 42 min ago" in said and "17 min left" in said and "«look at the reports»" in said
            assert _run("approve", world.profile, op) == 0
        said = capsys.readouterr().out
        assert "asked 42 min ago" in said and said.index("«look at the reports»") < said.index("approval window is open")
        # THE YES BEGAN A LAUNCH, which is not what this looks at, and its end is waited for all the same: left running, it
        # reported to a hub that was closing and outlived the test, 7 times in 32 on a busy machine.
        until(lambda: "joined" in world.states(op), "the launch it said yes to", 20)
        until(lambda: not station_forward._following, "whoever follows it to have ended", 20)
        from collab.client.panels import Context, needs_you
        lines = needs_you.launches(Context(snapshot={"participants": []}, events=[], me_id="p", me_name="cal", now=1e9 + 42 * 60,
                                           status={"remote_launches": [{"op_id": op, "issuer": "x", "slot": "builder", "asked_at": 1e9,
                                                                        "expires_at": 1e9 + 3600}]}))
        assert "here, 42 min ago · collab remote-launch approve" in lines[0]
    world.run(meanwhile)
    assert "asked_at" in json.dumps(hello.windows[-1], default=str)


def test_a_yes_that_comes_after_it_was_taken_back_is_refused_and_starts_nothing(world, monkeypatch, capsys):
    hello = _key(world, monkeypatch)

    def meanwhile(daemon):
        _open(world, "ask")
        op = world.ask({"slot": "builder"}, ttl_seconds=3600)
        until(lambda: remote.asking(world.profile), "it waiting", 20)
        found = next(r["op"] for r in remote.waiting(world.profile))
        _ann_ends(world, op)
        until(lambda: not remote.asking(world.profile), "it gone from what waits", 20)
        assert _run("approve", world.profile, op) == 1 and hello.windows == []
        with HubClient(world.live["base"], "cal-token") as client, pytest.raises(OpRefused) as no:
            client.remote_launch("prepare", {"machine": peers.machine_id(), "op_id": op, "digest": schema.digest(found)})
        assert no.value.code == "not_waiting"
    world.run(meanwhile)
    assert world.opened() == []


@pytest.mark.parametrize("mode", ["ask", "allow"])
def test_the_station_itself_starts_nothing_that_was_taken_back(world, mode):
    """THE LAST WORD, as it starts: here the yes is on record and the queue has not heard of the end."""
    _set(world, mode)
    with HubClient(world.live["base"], "cal-token") as client:
        client.put_capabilities({"rev": 1, "cli": "codex", "station": {"remote_launch": mode}})
    op_id = world.ask({"slot": "builder"}, ttl_seconds=3600)
    with world.store._lock:
        raw = world.store._db.execute("SELECT payload FROM events WHERE kind='op' ORDER BY seq DESC LIMIT 1").fetchone()[0]
    op = schema.validate(json.loads(raw)["body"]["op"])
    remote.approve("s_test", op_id, schema.digest(op))
    with world.store._lock:
        world.store._db.execute("INSERT INTO remote_launch_yes VALUES (?,?,?,?)", (op_id, world.people["cal"].id, schema.digest(op), time.time()))
        world.store._db.commit()
    assert remote.admits("s_test", op, remote.proof("s_test")) == "", "until then it may start"
    _ann_ends(world, op_id)
    said = _hand(world.station, op)
    assert (said["state"], said["detail"]) == ("needs_local_action", remote.OVER) and world.opened() == []


def test_a_yes_that_comes_while_the_session_is_paused_starts_nothing(world, monkeypatch):
    _key(world, monkeypatch)

    def meanwhile(daemon):
        _open(world, "ask")
        op = world.ask({"slot": "builder"}, ttl_seconds=3600)
        until(lambda: remote.asking(world.profile), "it waiting", 20)
        world.op("ann", "assignments.pause", {"reason": "stop"})
        assert _run("approve", world.profile, op) == 0
        until(lambda: world.states(op), "its end", 30)
        assert world.states(op)[-1] in ("failed", "needs_local_action")
    world.run(meanwhile)
    assert world.opened() == []
