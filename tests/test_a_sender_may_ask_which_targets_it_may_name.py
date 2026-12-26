"""S2.7, A6: «which targets may I name on your machine?» is answered by a member's listener, to whom that machine lets start agents.

The sender of a remote request names its target in advance and had to guess it. The answer permits nothing: the request is
still reviewed and approved by the receiver, which its own tests hold (test_remote_*, test_approval_remote), unedited.

A real hub and a whole daemon on loopback. The approval that opens the machine is put on record as it leaves it, by the
helpers of test_a_remote_launch_is_the_machines_owners_to_allow, which hold the approval itself.
"""
from __future__ import annotations

import asyncio
import json
import resource
import shutil
import socket
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from collab import __version__, peers, remote_cli, wake
from collab.client import daemon as d, remote_launch, remote_targets
from collab.client.hub_client import HubError
from collab.compatibility import PROTOCOL_MAJOR, request_headers
from collab.config import SessionProfile
from collab.remote_delivery import working_directory
from collab.remote_requests import Inbox, make_offer
from collab.server import remote_targets as asked
from older import Older
from test_a_remote_launch_is_the_machines_owners_to_allow import _one_session, _record, _set, station, world  # noqa: F401
from test_older_clients_meet_this_hub import released  # noqa: F401  (fixture)
from whole_daemon import until

ROUTE = "/ext/collab/v1/remote-targets"
THREAD = "019f-thread.7"


def _command(target=THREAD):
    return [shutil.which("collab"), "wake", "deliver", "--to", "codex", "--target", target]


def _bind(profile, target=THREAD):
    wake.write_config(profile.dir, wake.WakeConfig(command=_command(target)))
    Inbox(profile.dir).bind(target, _command(target), working_directory(profile))


def _ask(world, who="ann", to=None):  # noqa: F811
    return httpx.get(world.live["base"] + ROUTE, params={"to": to or world.people["cal"].id},
                     headers=request_headers(f"{who}-token"), timeout=20)


def _asker(world, tmp_path):  # noqa: F811
    return world.profile_of("ann", tmp_path / "ann")


def _events(world):  # noqa: F811
    with world.store._lock:
        return world.store._db.execute("SELECT COUNT(*) FROM events").fetchone()[0]


# -- 1: exactly the names, and a request built from them ------------------------------------------------

def test_whoever_is_trusted_with_launches_is_told_the_name_and_a_request_that_names_it_is_the_one_typed_by_hand(
        world, tmp_path, capsys, monkeypatch):  # noqa: F811
    _set(world, "allow")
    _bind(world.profile)
    ann = _asker(world, tmp_path)

    def meanwhile(daemon):
        assert remote_cli.run(SimpleNamespace(action="targets", to="cal"), ann) == 0
    world.run(meanwhile)
    said = json.loads(capsys.readouterr().out)
    assert said["targets"] == [THREAD] and said["recipient_id"] == world.people["cal"].id
    # AND IT IS THE NAME THE RECEIVER'S OWN CHECK WANTS: what `remote accept` compares a request's target with.
    assert Inbox(world.profile.dir).bound_target(_command(), working_directory(world.profile)) == said["targets"][0]


def test_with_nothing_bound_the_answer_is_no_names_and_says_whose_move_it_is(world, tmp_path, capsys):  # noqa: F811
    _set(world, "allow")
    world.run(lambda daemon: remote_cli.run(SimpleNamespace(action="targets", to="cal"), _asker(world, tmp_path)))
    said = json.loads(capsys.readouterr().out)
    assert said["targets"] == [] and "collab remote bind" in said["next"]


def test_a_question_does_not_end_what_was_approved(world):  # noqa: F811
    """`bound_target` revokes the approvals that stand when the command has changed. Asked from outside, it only reads."""
    _bind(world.profile)
    box, ann, cal = Inbox(world.profile.dir), world.people["ann"].id, world.people["cal"].id
    offer = make_offer(session_id="s_test", sender_id=ann, recipient_id=cal, target=THREAD, kind="prompt", text="x")
    box.receive(offer, session_id="s_test", sender_id=ann, recipient_id=cal, source_seq=1)
    with box._db() as db:                                      # as an approval leaves it
        db.execute("UPDATE offers SET state='accepted',approval_version=3")
    wake.write_config(world.profile.dir, wake.WakeConfig(command=_command("another")))
    assert remote_targets.names(world.profile) == [] and box.list()[0]["state"] == "accepted"
    with pytest.raises(ValueError):                            # and this is what the other one does
        box.bound_target(_command("another"), working_directory(world.profile))
    assert box.list()[0]["state"] != "accepted"


# -- 2: everybody else, in one word ---------------------------------------------------------------------

def test_every_no_is_the_same_no(world):  # noqa: F811
    """Not opened, opened with a question each time, a machine's setting without its owner's key on record, a record without
    the setting, oneself, nobody of that id: the same status and the same words, whether a target is bound or not."""
    _bind(world.profile)
    cal, said = world.people["cal"].id, {}

    def meanwhile(daemon):
        said["off"] = _ask(world)
        said["nobody"] = _ask(world, to="p_nobody")
        _set(world, "ask")
        said["ask"] = _ask(world)
        _record(world, "allow")
        said["the machine's own setting says ask"] = _ask(world)
        remote_launch.set_mode("s_test", "allow", cal, str(world.profile.home))
        with world.store._lock:
            world.store._db.execute("DELETE FROM remote_launch_grants")
            world.store._db.commit()
        said["no key on record"] = _ask(world)
        _set(world, "allow")
        said["oneself"] = _ask(world, who="cal")
        said["told"] = _ask(world, who="hal")
    world.run(meanwhile)
    told = said.pop("told")
    assert told.status_code == 200 and told.json() == {"to": cal, "targets": [THREAD]}
    assert {(answer.status_code, answer.text) for answer in said.values()} == {(409, said["off"].text)}
    assert asked.NOT_TOLD in said["off"].text
    assert THREAD not in said["off"].text


def test_each_side_asks_for_itself_and_takes_the_others_word_for_nothing(world, monkeypatch):  # noqa: F811
    """With either check gone the other still refused, so the test of the whole did not see it. The listener, alone: asked by a
    hub that passes everything on. The hub, alone: a listener that would tell anybody is not asked."""
    _bind(world.profile)
    cal, home = world.people["cal"].id, str(world.profile.home)
    remote_launch.set_mode("s_test", "allow", cal, home)
    assert remote_targets.told(world.profile) is None          # no key's record at the hub
    _set(world, "ask")
    assert remote_targets.told(world.profile) is None
    _record(world, "allow")
    assert remote_targets.told(world.profile) is None          # the setting here still says ask
    _set(world, "allow")
    assert remote_targets.told(world.profile) == [THREAD]
    _record(world, "ask")
    put = []
    monkeypatch.setattr(remote_targets, "answer", lambda profile, said: put.append(said))
    world.run(lambda daemon: _is_refused(_ask(world)))
    assert put == []


@pytest.mark.parametrize("during", [False, True])
def test_whom_the_session_does_not_let_launch_is_not_told(world, monkeypatch, during):  # noqa: F811
    """With one orchestrator a launch asked for by anybody else is refused, and the name was told to everybody all the same."""
    _set(world, "allow")
    _bind(world.profile)
    hal = world.people["hal"].id

    def single():
        world.store.set_policy("single", orchestrator_id=hal, set_by="test")
    refused = _ask(world, to="p_nobody")
    if during:
        monkeypatch.setattr(remote_targets, "told", lambda profile: (single(), [THREAD])[1])
        world.run(lambda daemon: _same_no(_ask(world), refused))
        return
    single()

    def meanwhile(daemon):
        assert _ask(world, who="hal").json()["targets"] == [THREAD]
        _same_no(_ask(world), refused)
    world.run(meanwhile)


@pytest.mark.parametrize("policy", [{"agents_from_other_machines": False}, {"kinds": ["goal.set"]}])
def test_where_the_session_lets_nobody_launch_from_elsewhere_nobody_is_told(world, policy):  # noqa: F811
    from collab.server.policy import DEFAULT_SESSION_POLICY
    _set(world, "allow")
    _bind(world.profile)
    refused = _ask(world, to="p_nobody")
    world.store.set_policy("shared", set_by="test", body={"policy": {**DEFAULT_SESSION_POLICY, **policy}})
    world.run(lambda daemon: _same_no(_ask(world), refused))


def _same_no(answer, refused):
    assert (answer.status_code, answer.text) == (refused.status_code, refused.text) and answer.status_code == 409


def test_another_members_yes_does_not_open_the_owners_machine(world, monkeypatch):  # noqa: F811
    """The machine's id is only what a member says of itself, so a grant for it counts from its owner alone."""
    _set(world, "allow")
    put = []
    monkeypatch.setattr(remote_targets, "answer", lambda profile, said: put.append(said))
    with world.store._lock:
        db = world.store._db
        db.execute("INSERT OR REPLACE INTO machine_owners (machine_id, participant_id, at) VALUES (?,?,?)", (
            peers.machine_id(), world.people["cal"].id, time.time()))
        db.execute("UPDATE remote_launch_grants SET participant_id=?", (world.people["hal"].id,))
        db.commit()
    world.run(lambda daemon: _is_refused(_ask(world)))
    assert put == []


def test_whoever_was_removed_while_the_answer_was_on_its_way_does_not_get_it(world, monkeypatch):  # noqa: F811
    _set(world, "allow")

    def late(profile):
        with world.store._lock:
            world.store._db.execute("UPDATE participants SET revoked=1 WHERE id=?", (world.people["ann"].id,))
            world.store._db.commit()
        return [THREAD]
    monkeypatch.setattr(remote_targets, "told", late)
    world.run(lambda daemon: _is_refused(_ask(world)))


def test_no_member_no_answer(world):  # noqa: F811
    _set(world, "allow")
    _bind(world.profile)

    def meanwhile(daemon):
        assert _ask(world, who="a-stranger").status_code == 401
        assert _ask(world).status_code == 200
        with world.store._lock:
            world.store._db.execute("UPDATE participants SET revoked=1 WHERE id=?", (world.people["ann"].id,))
            world.store._db.commit()
        assert _ask(world).status_code == 401
    world.run(meanwhile)


def test_trust_in_one_session_is_none_in_another_and_ends_when_it_is_taken_back(world):  # noqa: F811
    """The listener asks for itself, whatever the hub passes on."""
    _set(world, "allow")
    _bind(world.profile)
    assert remote_targets.told(world.profile) == [THREAD]
    other = SimpleNamespace(**{**vars(world.profile), "session_id": "s_other", "dir": world.profile.dir})
    assert remote_targets.told(other) is None
    remote_launch.set_mode("s_test", "off", world.people["cal"].id, str(world.profile.home))
    assert remote_targets.told(world.profile) is None
    world.run(lambda daemon: _is_refused(_ask(world)))


def _is_refused(answer):
    assert answer.status_code == 409 and THREAD not in answer.text


def test_an_answer_that_comes_after_the_trust_was_taken_back_is_nobodys(world, monkeypatch):  # noqa: F811
    _set(world, "allow")
    _bind(world.profile)

    def late(profile):
        with world.store._lock:
            world.store._db.execute("DELETE FROM remote_launch_grants")
            world.store._db.commit()
        return [THREAD]
    monkeypatch.setattr(remote_targets, "told", late)
    world.run(lambda daemon: _is_refused(_ask(world)))


def test_only_the_member_that_was_asked_can_answer(world, monkeypatch):  # noqa: F811
    _set(world, "allow")
    got = []

    def answer(profile, said):
        for who in ("hal", "ann", "cal", "cal"):
            got.append(httpx.post(f"{world.live['base']}{ROUTE}/{said['id']}", json={"targets": [f"by-{who}"]},
                                  headers=request_headers(f"{who}-token")).status_code)
    monkeypatch.setattr(remote_targets, "answer", answer)
    world.run(lambda daemon: got.append(_ask(world).json()["targets"]))
    until(lambda: len(got) == 5, "every answer")
    assert [one for one in got if isinstance(one, int)] == [404, 404, 200, 404] and ["by-cal"] in got


# -- 3: names and nothing else --------------------------------------------------------------------------

@pytest.mark.parametrize("answer", [
    {"targets": [{"name": THREAD, "cwd": "/srv/work"}]}, {"targets": ["/srv/work"]}, {"targets": [THREAD], "model": "m"},
    {"targets": ["a b"]}, {"targets": [THREAD] * 9}, {"targets": ["x" * 201]}, {"targets": THREAD}, {}, [THREAD]])
def test_a_listener_can_pass_on_names_only(world, monkeypatch, answer):  # noqa: F811
    _set(world, "allow")
    status = []

    def say(profile, said):
        status.append(httpx.post(f"{world.live['base']}{ROUTE}/{said['id']}", json=answer,
                                 headers=request_headers("cal-token")).status_code)
    monkeypatch.setattr(remote_targets, "answer", say)
    monkeypatch.setattr(asked, "ANSWERS_WITHIN", 0.5)
    world.run(lambda daemon: _is_refused(_ask(world)))
    assert status == [400]


# -- 4: by the listener, never the agent -----------------------------------------------------------------

def test_nothing_is_typed_nothing_is_kept_and_no_turn_is_spent(world, tmp_path):  # noqa: F811
    """The wake adapter here leaves a mark when it is run. A slot marked for `auto_start` is in
    test_asking_for_a_target_starts_no_agent."""
    _set(world, "allow")
    _bind(world.profile)
    mark = tmp_path / "woken"
    wake.write_config(world.profile.dir, wake.WakeConfig(command=["/bin/sh", "-c", f"echo x >> {mark}"]))

    def meanwhile(daemon):
        until(lambda: daemon.state == "live", "the feed")
        time.sleep(0.5)
        seq, kept, inbox, asked_of_it = daemon.inbox.last_seq(), _events(world), len(daemon.inbox.all_events(500)), len(world.door.asked)
        assert _ask(world).json()["targets"] == []             # what is armed is no longer what was bound
        time.sleep(0.5)
        assert (daemon.inbox.last_seq(), _events(world), len(daemon.inbox.all_events(500)), len(world.door.asked)) == (
            seq, kept, inbox, asked_of_it)
    world.run(meanwhile)
    assert not mark.exists() and world.opened() == []


def test_a_hub_that_asks_without_end_has_two_answers_at_a_time(monkeypatch):
    """Each answer is a thread and three requests. Measured with 10,000 questions put to one listener in a row: two answers,
    and the rest dropped in 0.02 s of processor time."""
    began, go = [], threading.Event()
    monkeypatch.setattr(remote_targets, "answer", lambda profile, said: (began.append(said), go.wait(10)))

    async def flood():
        daemon = d.Daemon.__new__(d.Daemon)
        daemon.profile = None
        before = time.process_time()
        for _ in range(10_000):
            daemon._answer_the_hub('{"what": "remote-targets"}')
        used = time.process_time() - before
        await asyncio.sleep(0.2)
        go.set()
        await asyncio.gather(*daemon._answering)
        daemon._answer_the_hub('{"what": "remote-targets"}' + " " * 1000)       # a good one, and too long
        assert all(task.done() for task in daemon._answering)
        return used
    assert asyncio.run(flood()) < 1.0 and len(began) == 2


@pytest.mark.parametrize("data", ['{"what": "remote-targets"}', "not json"])
def test_a_hub_that_asks_again_as_each_answer_ends_has_twelve_a_minute(monkeypatch, data):
    """Two at once let one follow the other for ever: a thread and a connection each, on a machine that is closed too."""
    began, now = [], [1000.0]
    monkeypatch.setattr(d, "time", SimpleNamespace(**{**vars(time), "monotonic": lambda: now[0]}))
    monkeypatch.setattr(remote_targets, "answer", lambda profile, said: began.append(said))

    async def one_after_the_other():
        daemon = d.Daemon.__new__(d.Daemon)
        daemon.profile, tasks = None, 0
        for step in range(60):
            if step == 40:
                assert tasks == d.Daemon.ANSWERS_A_MINUTE == asked.ASKED_PER_MINUTE
                now[0] += 61
            daemon._answer_the_hub(data)
            tasks += len(daemon._answering)
            await asyncio.gather(*daemon._answering)
        return tasks
    assert asyncio.run(one_after_the_other()) == 24 and len(began) == (24 if data[0] == "{" else 0)


# -- 5: older ones --------------------------------------------------------------------------------------

def test_a_released_listener_does_not_know_the_question_and_loses_nothing_by_it(world, tmp_path, released):  # noqa: F811
    """2.4.4 itself, whole, in a process of its own: it passes over the question, the asker is refused in time and asks once,
    and the listener goes on hearing the room."""
    _set(world, "allow")
    cal = world.people["cal"].id
    old = Older(released("v2.4.4"), tmp_path / "older")
    try:
        old(f"SessionProfile(session_id='s_test', url={world.live['base']!r}, name='cal', host_name='alice', token='cal-token', "
            f"participant_id={cal!r}, home=str(Path('state').resolve())).save()")
        old("L = Listener(SessionProfile.load('s_test'))")
        assert old("until(lambda: L.daemon.state == 'live')")
        with world.store._lock:                                # joining, it has said nothing of its machine: as this one's
            row = world.store._db.execute("SELECT meta FROM participants WHERE id=?", (cal,)).fetchone()
            world.store._db.execute("UPDATE participants SET meta=? WHERE id=?", (
                json.dumps({**json.loads(row[0] or "{}"), "machine_id": peers.machine_id()}), cal))
            world.store._db.commit()
        began = time.monotonic()
        with pytest.raises(remote_targets.NotTold, match="ask them which one to name"):
            remote_targets.ask(_asker(world, tmp_path), cal, "cal")
        assert asked.ANSWERS_WITHIN - 0.5 < time.monotonic() - began < asked.ANSWERS_WITHIN + 3
        httpx.post(world.live["base"] + "/ext/collab/v1/messages", json={"text": "still there?"},
                   headers=request_headers("ann-token")).raise_for_status()
        assert old("until(lambda: 'still there?' in L.heard())") and old("L.error") == "" and old("L.states[-1]") == "live"
    finally:
        old.close()


# -- 6: what the asker reads ---------------------------------------------------------------------------

@pytest.fixture
def peer():
    """A hub that says whose it is, truly, and then does `how` with the question."""
    how, listening, ended = {}, socket.create_server(("127.0.0.1", 0)), threading.Event()
    how["asked"] = 0

    def one(conn):
        with conn:
            try:
                while not ended.is_set():
                    head = b""
                    while b"\r\n\r\n" not in head:
                        if not (got := conn.recv(65536)):
                            return
                        head += got
                    if how.get("on", ROUTE).encode() not in head.split(b"\r\n")[0]:
                        said = (b'{"session_id": "s_test", "term": 1}' if b"/identity" in head
                                else json.dumps({"session_id": "s_test", "protocol_major": PROTOCOL_MAJOR, "version": __version__}).encode())
                        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(said) + said)
                        continue
                    how["asked"] += 1
                    if how["does"] == "unknown":
                        conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 2\r\n\r\n{}")
                        continue
                    if how["does"] in ("lies", "of another"):
                        said = json.dumps({"to": "p_cal", "targets": ["\x1b[31m"]} if how["does"] == "lies"
                                          else {"to": "p_hal", "targets": [THREAD]}).encode()
                        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(said) + said)
                        continue
                    if how["does"] != "silent":
                        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n")
                    while not ended.is_set():
                        if how["does"] == "a flood":
                            conn.sendall(b"[" * 65536)
                        else:
                            if how["does"] == "a drip":
                                conn.sendall(b" ")
                            ended.wait(0.1)
            except OSError:
                pass

    def serve():
        while not ended.is_set():
            try:
                conn, _ = listening.accept()
            except OSError:
                return
            threading.Thread(target=one, args=(conn,), daemon=True).start()
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    how["url"] = f"http://127.0.0.1:{listening.getsockname()[1]}"
    yield how
    ended.set()
    listening.shutdown(socket.SHUT_RDWR)
    listening.close()
    thread.join(5)


@pytest.mark.parametrize("does, within", [("a flood", 1.0), ("silent", 3.0), ("a drip", 3.0), ("unknown", 1.0), ("lies", 1.0), ("of another", 1.0)])
def test_whatever_the_other_side_does_the_question_ends_soon_and_is_put_once(peer, tmp_path, monkeypatch, does, within):
    """With the ten seconds of the real deadline cut to two. Measured: a flood 0.01 s and 0.004 s of processor time, silence and
    a byte at a time 2.00 s and 0.003 s, no memory to speak of (under 1 MiB) in any."""
    assert remote_targets.DEADLINE > asked.ANSWERS_WITHIN + 3
    monkeypatch.setattr(remote_targets, "DEADLINE", 2.0)
    peer["does"] = does
    ann = SessionProfile(session_id="s_test", url=peer["url"], name="ann", host_name="alice", token="ann-token",
                         home=str(tmp_path / "ann"), participant_id="p_ann")
    began, before = time.monotonic(), resource.getrusage(resource.RUSAGE_SELF)
    with pytest.raises(remote_targets.NotTold):
        remote_targets.ask(ann, "p_cal", "cal")
    after = resource.getrusage(resource.RUSAGE_SELF)
    took, used = time.monotonic() - began, after.ru_utime - before.ru_utime
    print(f"{does}: {took:.2f} s, {used:.3f} s of processor, {(after.ru_maxrss - before.ru_maxrss) // 1024} MiB more")
    assert peer["asked"] == 1
    assert took < within and used < 0.5 and after.ru_maxrss - before.ru_maxrss < 16 * 1024


@pytest.mark.parametrize("does, within", [("a flood", 3.0), ("a drip", 18.0)])
def test_the_command_reads_who_is_there_within_bounds_too(peer, tmp_path, does, within):
    """The command asks for the roster before it asks its question, and read it whole and for as long as it came. Measured: a
    flood is cut at 4 MiB, a byte at a time after fifteen seconds."""
    peer.update(does=does, on="/snapshot")
    ann = SessionProfile(session_id="s_test", url=peer["url"], name="ann", host_name="alice", token="ann-token",
                         home=str(tmp_path / "ann"), participant_id="p_ann")
    began, before = time.monotonic(), resource.getrusage(resource.RUSAGE_SELF)
    with pytest.raises(HubError):
        remote_cli.run(SimpleNamespace(action="targets", to="cal"), ann)
    after = resource.getrusage(resource.RUSAGE_SELF)
    print(f"{does}: {time.monotonic() - began:.2f} s, {after.ru_utime - before.ru_utime:.3f} s of processor, "
          f"{(after.ru_maxrss - before.ru_maxrss) // 1024} MiB more, asked {peer['asked']}")
    assert peer["asked"] and time.monotonic() - began < within and after.ru_maxrss - before.ru_maxrss < 32 * 1024


def test_one_member_is_asked_twelve_times_a_minute_whoever_asks(world, monkeypatch):  # noqa: F811
    _set(world, "allow")
    _bind(world.profile)
    world.people["ida"] = world.store.add_participant("ida", "ida-token", meta={"orchestration": 1})

    def meanwhile(daemon):
        assert {_ask(world, who=who).status_code for who in ("ann", "hal") for _ in range(6)} == {200}
        began = time.monotonic()
        _is_refused(_ask(world, who="ida"))
        # AT ONCE, by the hub: the listener has the same limit, and its silence would be a refusal after six seconds.
        assert time.monotonic() - began < asked.ANSWERS_WITHIN / 2
    world.run(meanwhile)


def test_no_more_questions_are_open_than_the_session_has_room_for(world, monkeypatch):  # noqa: F811
    _set(world, "allow")
    _bind(world.profile)
    monkeypatch.setattr(asked, "OPEN", 0)
    world.run(lambda daemon: _is_refused(_ask(world)))


def test_a_member_asks_six_times_a_minute(world):  # noqa: F811
    codes = [_ask(world).status_code for _ in range(asked.ASKS_PER_MINUTE + 1)]
    assert codes == [409] * asked.ASKS_PER_MINUTE + [429] and _ask(world, who="hal").status_code == 409
