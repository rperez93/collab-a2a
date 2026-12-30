"""A session handed to its standby: one host before, one after, and every acknowledged write (H6.3).

The old host's hub is the suite's, over loopback. The standby's waiting process
and the hub that follows it are real processes. The host's gesture is the
approval client's software Hello. A crash is an exception that nothing catches,
raised at each step in turn; afterwards only what is on the disk goes on.
"""

from __future__ import annotations

from this_version import OUR_HEADERS, OUR_JOIN

import argparse
import asyncio
import contextlib
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

from collab import cli, handoff_cli, routes, standby_cli, standby_main, succession
from collab.client import approval as strong
from collab.client import host_term, standby, takeover
from collab.client.daemon import Daemon
from collab.client.exclusive import decode
from collab.client.hub_client import HubClient, HubError
from collab.config import SessionProfile
from collab.server import authority, handoff, replica
from collab.server.replica import ReplicaError
from collab.server.session import HubConfig, stop_session
from test_strong_approval_client import FakeHello, no_real_prompt  # noqa: F401  (fixture)

V1 = "/ext/collab/v1"
NAMES = {"alice": "m_00000000000000aa", "bob": "m_00000000000000bb", "cal": "m_00000000000000cc"}


def _port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class World:
    """alice hosts; bob keeps the copy; cal is a member. Each has a home of its own."""

    def __init__(self, live, tmp_path, monkeypatch):
        self.store, self.app, self.old = live["store"], live["app"], live["base"]
        self.store.set_policy("shared", set_by="test")
        self.app.state.public_url = lambda: self.old
        self.tokens, self.ids, self.profiles = {"alice": live["host_token"]}, {}, {}
        self.ids["alice"] = self.store.participant_for_token(live["host_token"]).id
        for name, machine in NAMES.items():
            if name != "alice":
                self.tokens[name] = f"{name}-token"
                self.ids[name] = self.store.add_participant(name, self.tokens[name], meta={"orchestration": 1}).id
            with self.store.edit_meta(self.ids[name]) as meta:
                meta.update(machine_id=machine, orchestration=1)
            self.profiles[name] = p = SessionProfile(
                session_id="s_test", url=self.old, name=name, host_name="alice", token=self.tokens[name],
                home=str(tmp_path / name), participant_id=self.ids[name], is_host=name == "alice")
            p.save(make_current=False)
        # alice's hub keeps its files where the fixture put them; her profile is there too.
        here = Path(self.store.path).parent
        self.host_dir = here
        monkeypatch.setattr(SessionProfile, "dir", property(
            lambda s: here if s.is_host and s.name == "alice" else Path(s.home) / "sessions" / s.session_id))
        self.bob, self.cal = self.profiles["bob"], self.profiles["cal"]
        self.here = self.bob.dir / "standby"
        self.offset, self.hello = [-601], FakeHello()
        self.app.state.approvals.clock = lambda: int(time.time() + self.offset[0])
        monkeypatch.setattr(strong, "_hello", lambda: self.hello)
        monkeypatch.setattr(cli, "_client", self.client)

    @staticmethod
    def client(p):
        return HubClient(p.url, p.token, session=p.session_id, state_dir=p.dir)

    def run(self, who, *argv):
        p = argparse.ArgumentParser()
        sub = p.add_subparsers()
        standby_cli.add_parser(sub, lambda s: s.add_argument("--session"), standby_cli.run)
        handoff_cli.add_parser(sub, lambda s: s.add_argument("--session"), handoff_cli.run)
        args = p.parse_args(argv)
        return args.func(args, self.profiles[who])

    def ask(self, who, method, path, body=None, base=None, **params):
        return httpx.request(method, (base or self.old) + V1 + path, json=body, params=params or None, timeout=30,
                             headers={**OUR_HEADERS,
                                      "Authorization": f"Bearer {self.tokens[who]}"})

    def say(self, who, text, base=None):
        """The message's place in the log if it was acknowledged, else None."""
        try:
            r = self.ask(who, "POST", "/messages", {"text": text, "room": "general"}, base=base)
        except httpx.HTTPError:
            return None
        return r.json()["seq"] if r.status_code == 200 else None

    def standby(self, serve=True):
        with self.client(self.profiles["alice"]) as hub:
            api = strong.ApprovalClient(hub)
            begun = api.enrol_begin("hello")
            api.enrol_finish(begun["challenge_id"], self.hello.enrol(
                strong.hello_key_name("s_test", self.ids["alice"]), begun["challenge"]))
        self.offset[0] = 0
        assert self.run("bob", "standby", "offer") == 0
        assert self.run("alice", "standby", "approve", "bob") == 0
        assert self.run("bob", "standby", "sync") == 0
        if serve:
            port = _port()
            self.new = f"http://127.0.0.1:{port}"
            assert self.run("bob", "standby", "serve", "--url", self.new, "--port", str(port)) == 0

    def member_knows_the_way(self, who="cal"):
        """What a listener does while it is connected: keep the host's key and the routes."""
        p = self.profiles[who]
        with self.client(p) as hub:
            routes.remember(p, hub.snapshot()["routes"], original_url=p.url)
        assert host_term.known(p.dir) == 1 and routes.load(p)["standby_url"] == self.new

    def told(self, path):
        db = sqlite3.connect(path)
        try:
            return [(b["event"], b) for (raw,) in db.execute("SELECT payload FROM events WHERE kind='system' ORDER BY seq")
                    if str((b := json.loads(raw).get("body") or {}).get("event", "")).startswith("handoff-")]
        finally:
            db.close()

    def close(self):
        standby_main.stop(self.here)
        cfg = HubConfig.load("s_test", self.bob.home)
        if cfg is not None:
            stop_session(cfg)


@pytest.fixture()
def world(live_server, tmp_path, monkeypatch):
    w = World(live_server, tmp_path, monkeypatch)
    yield w
    w.close()


def _until(what, seconds=30):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := what():
            return found
        time.sleep(0.05)
    raise AssertionError("it never came")


# --- the whole of it --------------------------------------------------------------------------------

def _with_a_listener(profile, meanwhile):
    """cal's whole daemon, connected, while `meanwhile(daemon)` runs; every state it was in."""
    failed, states = [], []

    async def life():
        daemon, loop = Daemon(profile), asyncio.get_running_loop()

        def drive():
            try:
                _until(lambda: daemon.state == "live")
                meanwhile(daemon)
            except BaseException as exc:                      # noqa: BLE001
                failed.append(exc)
            finally:
                loop.call_soon_threadsafe(daemon._stop.set)

        async def watch():
            while True:
                if not states or states[-1] != daemon.state:
                    states.append(daemon.state)
                await asyncio.sleep(0.005)
        threading.Thread(target=drive, daemon=True).start()
        watching = asyncio.create_task(watch())
        await daemon.run()
        watching.cancel()
    asyncio.run(life())
    if failed:
        raise failed[0]
    return states


def test_a_listener_follows_the_session_to_its_new_host_by_itself(world, capsys):
    """Told to people in as many words. It was never «removed from the session» on the way, which
    is what a feed that merely closes means to a daemon."""
    world.standby()
    waited = []

    def meanwhile(daemon):
        _until(lambda: routes.load(world.cal).get("standby_url") == world.new)
        _until(lambda: world.ids["cal"] in world.app.state.can_check_a_host)
        assert world.run("alice", "handoff", "bob") == 0
        began = time.monotonic()
        _until(lambda: daemon.state == "live" and daemon.profile.url == world.new, 60)
        waited.append(time.monotonic() - began)
        assert world.say("bob", "from the new host", base=world.new)
        _until(lambda: any("from the new host" in (m.text or "") for m in daemon.inbox.all_events(50)))
    states = _with_a_listener(world.cal, meanwhile)
    assert "everybody follows by themselves" in capsys.readouterr().out
    assert "unauthorized" not in states, states
    assert host_term.known(world.cal.dir) == 2
    print(f"\nthe listener was back {waited[0]:.1f} s after the command ended; {states}")


def test_a_handoff_keeps_every_acknowledged_write_and_leaves_one_host(world, capsys):
    world.standby()
    world.member_knows_the_way()
    world.store.add_room("secret", "alice", private=True, creator_id=world.ids["alice"])
    kept, refused, stop = {}, [], threading.Event()

    def write():
        n = 0
        while not stop.is_set():
            text = f"line {n}"
            if (seq := world.say("cal", text)) is None:
                refused.append(text)
            else:
                kept[text] = seq
            n += 1
            time.sleep(0.02)
    writer = threading.Thread(target=write)
    writer.start()
    _until(lambda: len(kept) > 5)
    began = time.monotonic()
    code = world.run("alice", "handoff", "bob")
    took = time.monotonic() - began
    stop.set()
    writer.join(20)
    said = capsys.readouterr().out
    assert code == 0, said
    assert "except: cal" in said and world.new in said, "cal has no listener here"
    assert "if its disk is lost the session cannot continue" in said, "before the gesture"
    assert "if its disk is lost the session cannot continue" in world.hello.windows[-1]["review_text"]
    assert kept and refused, "writing went on until the freeze, and was refused after it"

    # EVERY ACKNOWLEDGED WRITE, where it was; and none that was refused.
    new = _until(lambda: world.ask("cal", "GET", "/health", base=world.new)).json()
    assert new["authority"] == "active"
    db = sqlite3.connect(world.bob.dir / "hub.db")
    there = {json.loads(p).get("text"): seq for seq, p in db.execute("SELECT seq, payload FROM events WHERE kind='chat'")}
    hosts = [r[0] for r in db.execute("SELECT id FROM participants WHERE is_host=1")]
    db.close()
    assert {t: there.get(t) for t in kept} == kept
    assert not set(refused) & set(there)
    assert hosts == [world.ids["bob"]]
    assert [e for e, _ in world.told(world.bob.dir / "hub.db")] == ["handoff-started", "handoff-done"]

    # THE OLD HOST: no new write, and every read still answered.
    held = world.store.authority()
    assert (held["state"], held["term"], held["grant_term"]) == ("relinquished", 1, 2)
    assert world.ask("cal", "POST", "/messages", {"text": "x", "room": "general"}).status_code == 503
    assert world.ask("cal", "GET", "/snapshot").status_code == 200

    # A MEMBER finds the new host by itself, believes it, and writes with the token it had.
    assert asyncio.run(routes.select(world.cal)) == world.new
    world.cal.url = world.new
    with world.client(world.cal) as hub:
        snapshot = hub.snapshot()
    assert host_term.known(world.cal.dir) == 2
    assert snapshot["host"] == "bob"
    assert world.say("cal", "after", base=world.new) > max(kept.values())
    # The one who hosted it is a member there, with the token it had.
    assert world.say("alice", "a member now", base=world.new)
    assert world.ask("alice", "POST", "/revoke", {"name": "cal"}, base=world.new).status_code == 403
    print(f"\n{len(kept)} acknowledged, {len(refused)} refused; the command took {took:.1f} s")


def test_a_shared_file_and_a_used_approval_move_and_an_unused_one_does_not(world, tmp_path):
    world.standby()
    raw = b"the plan" * 1000
    up = httpx.post(f"{world.old}{V1}/files", files={"file": ("plan.txt", raw)}, timeout=20, headers={
        **OUR_HEADERS, "Authorization": f"Bearer {world.tokens['cal']}"})
    file_id = up.json()["file"]["id"] if "file" in up.json() else up.json()["id"]
    op = {"subject": "x", "destination": "y", "authority": "z", "payload": {}}
    waiting = world.app.state.approvals.create_request(world.tokens["alice"], target_id=world.ids["alice"], operation=op)
    with world.store._lock:
        world.store._db.execute("INSERT INTO turn_reservations VALUES ('p_x','r_1','a','why','reserved',10,1,NULL,NULL,?)",
                                (time.time(),))
        world.store._db.commit()
    assert world.run("alice", "handoff", "bob") == 0
    db = sqlite3.connect(world.bob.dir / "hub.db")
    states = dict(db.execute("SELECT id, state FROM approval_requests").fetchall())
    subjects = dict(db.execute("SELECT subject, state FROM approval_requests").fetchall())
    assert states[waiting["request_id"]] == "declined"
    assert subjects["session.handoff"] == "consumed" == subjects["standby.enrol"], "used stays used"
    assert db.execute("SELECT COUNT(*) FROM approval_challenges").fetchone()[0] == 0
    assert db.execute("SELECT state FROM turn_reservations").fetchone()[0] == "settled", "and is paid for"
    db.close()
    got = world.ask("bob", "GET", f"/files/{file_id}/content", base=world.new)
    assert got.status_code == 200 and got.content == raw


def test_the_new_host_is_a_host_and_its_link_lets_a_newcomer_in(world):
    world.standby()
    world.app.state.hub.title = "the release"               # kept in no table of the session (R9-9)
    assert world.run("alice", "handoff", "bob") == 0
    cfg = HubConfig.load("s_test", world.bob.home)
    assert (cfg.host_name, cfg.host_token, cfg.public_url) == ("bob", world.tokens["bob"], world.new)
    assert cfg.title == "the release"
    joined = httpx.post(f"{world.new}{V1}/join", timeout=10, json={
        **OUR_JOIN, "invite": cfg.invite, "name": "dan", "hello": {"orchestration": 1}})
    assert joined.status_code == 200, joined.text
    assert SessionProfile(**json.loads((world.bob.dir / "profile.json").read_text())).is_host
    assert not (world.here / "replica.db").exists()
    # The command ends when the new hub ANSWERS. The waiting process sees that at its next look, a tenth of a
    # second apart, and only then lets the grant go: 42 ms after the command at most in 12 runs, and 334 ms in 12
    # with every fsync and commit held up (measured 2026-12-22).
    _until(lambda: not (world.here / takeover.PENDING).exists(), 10)
    assert "host" not in json.loads((world.here / "key.json").read_text()), "its host was another, before"


# --- before anything moves ------------------------------------------------------------------------------

def test_members_who_cannot_follow_are_named_before_the_gesture(world, capsys):
    """An older collab never asks a host to prove itself; neither does somebody away."""
    world.standby()
    world.app.state.can_check_a_host.pop(world.ids["cal"], None)
    world.hello.choice = "decline"
    assert world.run("alice", "handoff", "bob") == 1
    said = capsys.readouterr()
    assert "except: cal" in said.out and "nothing was handed over" in said.err
    assert '"cal"' in world.hello.windows[-1]["review_text"]
    assert world.store.authority()["state"] == "active" and world.told(world.store.path) == []
    # One more than the human read is refused; the approval is still there to use.
    prepared = world.ask("alice", "POST", "/handoff/prepare", {"participant": world.ids["bob"]}).json()
    assert prepared["members_who_will_need_a_fresh_link"] == ["cal"]
    r = world.ask("alice", "POST", "/handoff/start", {
        "participant": world.ids["bob"], "approval_request_id": prepared["request_id"], "receipt": "r" * 43,
        "members_who_will_need_a_fresh_link": []})
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "members_changed") and "cal" in r.text


@pytest.mark.parametrize("knew", [True, False], ids=["its daemon had been served", "it had not"])
def test_the_former_hosts_daemon_finds_the_new_host_after_the_standbys_day(world, monkeypatch, knew):
    """Restarted then, it had its own hub's routes.json, whose standby address was over, and never tried the
    address its profile names. Both hosts here have no https address, as on one machine or a private net."""
    from collab.server import host_role
    monkeypatch.setattr(routes, "trusted_local", lambda *a, **k: "")          # no registry says it either
    world.standby()
    alice = world.profiles["alice"]
    alice.save(make_current=False)
    with world.client(alice) as hub:
        routes.remember(alice, hub.snapshot()["routes"], original_url=alice.url)
    if not knew:
        (alice.dir / host_term.FILE).unlink()
    assert world.run("alice", "handoff", "bob") == 0
    _until(lambda: world.ask("cal", "GET", "/health", base=world.new).json().get("authority") == "active")
    cfg = HubConfig(session_id="s_test", host_name="alice", port=_port(), bind="127.0.0.1", invite="i" * 32,
                    host_token=world.tokens["alice"], no_tunnel=True, home=alice.home)
    monkeypatch.setattr(HubConfig, "dir", property(lambda s: world.host_dir))
    role = host_role.look(cfg)
    assert role.successor == world.new
    host_role.retire(cfg, role)
    alice.url = json.loads((alice.dir / "profile.json").read_text())["url"]
    assert alice.url == world.new
    now = time.time()
    monkeypatch.setattr(routes.time, "time", lambda: now + 3 * 86400)
    assert asyncio.run(routes.select(alice)) == world.new


def test_an_address_in_the_profile_is_believed_only_when_it_proves_the_handoff(world, monkeypatch):
    """Whoever answers there with the session's id and no grants is sent nothing."""
    monkeypatch.setattr(routes, "trusted_local", lambda *a, **k: "")
    world.standby()
    world.member_knows_the_way()
    state = json.loads((world.cal.dir / "routes.json").read_text())
    state.update(original_user_url="http://127.0.0.1:9", public_url="", local_url="", standby_until=1)
    (world.cal.dir / "routes.json").write_text(json.dumps(state))
    world.cal.url = world.old                       # it does serve the session, under term 1
    assert routes.url(world.cal.url) and asyncio.run(routes.select(world.cal)) == ""


def test_what_cannot_be_finished_is_not_begun(world, capsys):
    def refused(code):
        r = world.ask("alice", "POST", "/handoff/prepare", {"participant": world.ids["bob"]})
        assert (r.status_code, r.json()["detail"]["code"]) == (409, code), r.text
    refused("not_the_standby")
    world.standby(serve=False)
    refused("no_route")
    enrolment = world.app.state.replica_enrolment
    enrolment.publish(world.ids["bob"], f"http://127.0.0.1:{_port()}", time.time() + 60)
    refused("route_not_reached")
    held = enrolment.held
    enrolment._doc["held"] = {**held, "missing": 1}
    refused("copy_incomplete")
    enrolment._doc["held"] = None
    refused("no_copy")
    for who in ("bob", "cal"):
        r = world.ask(who, "POST", "/handoff/prepare", {"participant": world.ids["bob"]})
        assert (r.status_code, r.json()["detail"]["code"]) == (403, "human_required")
    body = {"participant": world.ids["bob"], "approval_request_id": "ar_x", "receipt": "r" * 43,
            "members_who_will_need_a_fresh_link": ["bob", "cal"]}
    assert world.ask("alice", "POST", "/handoff/start", body).status_code == 409
    assert world.store.authority()["state"] == "active" and world.told(world.store.path) == []


def test_a_receipt_covers_one_handoff_and_a_token_covers_none(world):
    world.standby()
    prepared = world.ask("alice", "POST", "/handoff/prepare", {"participant": world.ids["bob"]}).json()
    body = {"participant": world.ids["bob"], "approval_request_id": prepared["request_id"], "receipt": "r" * 43,
            "members_who_will_need_a_fresh_link": prepared["members_who_will_need_a_fresh_link"]}
    r = world.ask("alice", "POST", "/handoff/start", body)
    assert r.status_code == 409 and world.store.authority()["state"] == "active"


# --- a crash on each side of the grant --------------------------------------------------------------------

class Crash(BaseException):
    """The process is gone: nothing on the way up handles it."""


def _publish(world):
    world.app.state.replica_enrolment.publish(world.ids["bob"], "http://127.0.0.1:9", time.time() + 600)


def _freeze(world, monkeypatch):
    """The host's side up to the freeze, with nobody woken at the standby."""
    monkeypatch.setattr(standby_main, "ask", lambda *a, **k: "")
    _publish(world)
    with world.client(world.profiles["alice"]) as hub:
        prepared = hub.handoff("prepare", {"participant": world.ids["bob"]})
        links = prepared["members_who_will_need_a_fresh_link"]
        request, receipt = standby_cli.gesture(hub, prepared, "session.handoff", lambda p: True, lambda p: None,
                                               world.profiles["alice"], "")
        hub.handoff("start", {"participant": world.ids["bob"], "approval_request_id": request, "receipt": receipt,
                              "members_who_will_need_a_fresh_link": links, "files_left_behind": prepared["files_left_behind"], "all_of": prepared["all_of"]})
    assert world.store.authority()["state"] == "frozen"


CLAIM = "c" * 48
CHOSEN = {"url": "http://127.0.0.1:9", "bind": "127.0.0.1"}


def test_frozen_and_never_finished_the_host_goes_on_by_itself(world, monkeypatch):
    monkeypatch.setattr(handoff, "WAIT", 1.5)
    world.standby(serve=False)
    last = world.say("cal", "before")
    _freeze(world, monkeypatch)
    assert world.say("cal", "during") is None
    assert _until(lambda: world.say("cal", "after")) > last
    assert [e for e, _ in world.told(world.store.path)] == ["handoff-started", "handoff-abandoned"]
    # The standby comes back too late: there is nothing for it to take.
    assert takeover.attempt(world.bob, CHOSEN) is False
    assert world.store.authority()["grant"] == "" and world.store.authority()["term"] == 1


def test_a_round_that_still_moves_is_waited_for_and_not_for_ever(world, monkeypatch):
    monkeypatch.setattr(handoff, "WAIT", 1.5)
    monkeypatch.setattr(handoff, "LONGEST", 6.0)
    world.standby(serve=False)
    _freeze(world, monkeypatch)
    began = time.monotonic()
    while world.store.authority()["state"] == "frozen" and time.monotonic() - began < 20:
        world.app.state.replica_touched = time.monotonic()
        time.sleep(0.05)
    assert 5.0 < time.monotonic() - began < 10


@pytest.mark.parametrize("lost", ["the host's answer", "the standby, before it kept the grant"])
def test_a_grant_that_never_arrived_is_the_same_one_when_asked_again(world, monkeypatch, lost):
    """There is one. A second, to whomever, would be a second host."""
    world.standby(serve=False)
    _freeze(world, monkeypatch)
    if lost == "the host's answer":
        async def broken(hub):
            raise RuntimeError("the line went dead")
        with monkeypatch.context() as m:
            m.setattr(handoff, "_end_feeds", broken)
            with pytest.raises(ReplicaError):
                takeover.attempt(world.bob, CHOSEN)
    else:
        with monkeypatch.context() as m:
            m.setattr(takeover, "_check", lambda *a: (_ for _ in ()).throw(Crash()))
            with pytest.raises(Crash):
                takeover.attempt(world.bob, CHOSEN)
    held = world.store.authority()
    assert held["state"] == "relinquished" and takeover.pending(world.here) == {}
    assert world.say("cal", "nobody can write now") is None
    assert takeover.attempt(world.bob, CHOSEN) is True
    db = sqlite3.connect(world.bob.dir / "hub.db")
    assert json.loads(held["grant"])["link"] == json.loads(db.execute("SELECT link FROM succession").fetchone()[0])
    db.close()
    assert world.store.authority() == held


def _texts(path):
    db = sqlite3.connect(path)
    try:
        return [json.loads(p).get("text") for (p,) in db.execute("SELECT payload FROM events ORDER BY seq")]
    finally:
        db.close()


@pytest.mark.parametrize("change", ["a message", "a name, which is no event of its own"])
def test_a_copy_from_a_handoff_that_was_given_up_is_not_enough_for_the_next(world, monkeypatch, change):
    """Both sides had it on record as «frozen». The standby skipped its last round and the host, which still held
    that snapshot, gave the session away for it: two events short, one of them acknowledged to cal."""
    world.standby(serve=False)
    _freeze(world, monkeypatch)
    first = standby.one_round(world.bob).state
    assert first.authority == "frozen"
    world.store.move_authority("thaw")
    if change == "a message":
        assert world.say("cal", "in between")
    else:
        with world.store.edit_meta(world.ids["cal"]) as meta:
            meta["focus"] = "in between"
    _freeze(world, monkeypatch)
    signature = succession.sign(standby.Keys(world.here).signing()[0], "holds", {
        "session": "s_test", "snapshot": first.snapshot, "missing": 0, "lost": 0, "claim": CLAIM})
    r = world.ask("bob", "GET", "/handoff/finish", snapshot=first.snapshot, missing=0, lost=0, claim=CLAIM,
                  signature=signature)
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "not_the_last_round"), "the host's own judgement"
    assert world.store.authority()["state"] == "frozen"
    assert takeover.attempt(world.bob, CHOSEN) is True, "and the standby brings the rest"
    if change == "a message":
        assert "in between" in _texts(world.bob.dir / "hub.db")
    else:
        db = sqlite3.connect(world.bob.dir / "hub.db")
        assert "in between" in db.execute("SELECT meta FROM participants WHERE name='cal'").fetchone()[0]
        db.close()


def test_a_host_that_died_with_the_grant_unheard_hands_the_same_one_over_when_it_is_back(
        world, monkeypatch, tmp_path):
    """The one bad moment, and its way out: a new process on the relinquished file, and nothing in memory."""
    world.standby(serve=False)
    _freeze(world, monkeypatch)
    with monkeypatch.context() as m:
        m.setattr(takeover, "_check", lambda *a: (_ for _ in ()).throw(Crash()))
        with pytest.raises(Crash):
            takeover.attempt(world.bob, CHOSEN)
    held = world.store.authority()
    assert held["state"] == "relinquished"
    home = tmp_path / "alice again"
    (home / "sessions").mkdir(parents=True)
    (home / "sessions" / "s_test").symlink_to(world.host_dir)
    cfg = HubConfig(session_id="s_test", host_name="alice", port=_port(), bind="127.0.0.1", invite="i" * 32,
                    host_token=world.tokens["alice"], no_tunnel=True, home=str(home))
    cfg.save()
    process = subprocess.Popen([sys.executable, "-m", "collab.hub_main", "s_test"], stdin=subprocess.DEVNULL,
                               env={**os.environ, "COLLAB_HOME": str(home), "COLLAB_NO_TUNNEL": "1"})
    try:
        _until(lambda: HubConfig.load("s_test", home).ready_pid == process.pid)
        world.bob.url = HubConfig.load("s_test", home).local_url         # where it serves: it moves on where somebody has the port meanwhile
        assert takeover.attempt(world.bob, CHOSEN) is True
    finally:
        process.terminate()
        process.wait(timeout=20)
    db = sqlite3.connect(world.bob.dir / "hub.db")
    assert json.loads(held["grant"])["link"] == json.loads(db.execute("SELECT link FROM succession").fetchone()[0])
    db.close()


def test_a_new_hub_that_dies_on_its_way_up_is_started_again(world, monkeypatch):
    """The grant went once the hub was spawned, and with it the only thing that would have tried again."""
    from collab.server import session
    world.standby(serve=False)
    _freeze(world, monkeypatch)
    assert takeover.attempt(world.bob, CHOSEN)
    real = session.spawn_hub
    with monkeypatch.context() as m:
        m.setattr(session, "spawn_hub", lambda cfg, env, log: real(cfg, env, log, command=[sys.executable, "-c", ""]))
        assert takeover.start(world.bob) == 0
    assert takeover.pending(world.here)
    # Its host has rotated the link meanwhile, say: finishing again does not undo that.
    cfg = HubConfig.load("s_test", world.bob.home)
    fresh = session.rotate_invite(cfg).invite
    takeover.finish(world.bob)
    assert HubConfig.load("s_test", world.bob.home).invite == fresh
    assert takeover.start(world.bob) and not takeover.pending(world.here)


def test_what_an_older_host_stored_without_a_limit_does_not_strand_the_new_ones_members(world, monkeypatch):
    """A standby's copy is the older host's file, page by page, and holds what that one took: a colour, a task's room and what lies beside a
    message's words, of any size. The new host serves it, and nobody could have read who is here."""
    world.standby(serve=False)
    assert world.say("cal", "the words themselves")
    huge = "x" * 1_200_000
    store = world.store
    store.upsert_task("T_1", title="a task", state="TASK_STATE_SUBMITTED", owner=None, room="general", created_by="cal")
    with store._lock:
        db = store._db
        seq, payload = db.execute("SELECT seq, payload FROM events WHERE kind='chat' ORDER BY seq DESC LIMIT 1").fetchone()
        db.execute("UPDATE events SET payload=? WHERE seq=?", (json.dumps({**json.loads(payload), "body": {"k": huge}, "stats": {"k": huge}}), seq))
        db.execute("UPDATE tasks SET room=?", (huge,))
        meta = json.loads(db.execute("SELECT meta FROM participants WHERE id=?", (world.ids["cal"],)).fetchone()[0] or "{}")
        db.execute("UPDATE participants SET meta=? WHERE id=?", (json.dumps({**meta, "color": huge, "machine_id": huge}), world.ids["cal"]))
        db.commit()
    _freeze(world, monkeypatch)
    assert takeover.attempt(world.bob, CHOSEN)
    copied = sqlite3.connect(world.bob.dir / "hub.db")
    assert copied.execute("SELECT max(length(payload)) FROM events").fetchone()[0] > 2_000_000, "the copy has it as it was"
    copied.close()
    assert takeover.start(world.bob)
    new = HubConfig.load("s_test", world.bob.home).local_url
    for path in ("/participants", "/snapshot", "/history"):
        answer = _until(lambda path=path: world.ask("cal", "GET", path, base=new))
        assert answer.status_code == 200 and len(answer.content) < 60_000, f"{path}: {len(answer.content)} bytes"
        if path != "/participants":
            assert "the words themselves" in answer.text
        if path != "/history":
            assert [t["id"] for t in answer.json()["tasks"]] == ["T_1"]


def test_a_grant_left_beside_a_hub_that_serves_goes_and_takes_nothing_with_it(world, monkeypatch):
    """The process that starts the hub dies between its serving and the grant's going. The next to come by lets the
    grant go – and did away with a standby which the new host had enrolled meanwhile."""
    world.standby(serve=False)
    _freeze(world, monkeypatch)
    assert takeover.attempt(world.bob, CHOSEN)
    grant = (world.here / takeover.PENDING).read_text()
    pid = takeover.start(world.bob)
    assert pid and not (world.here / takeover.PENDING).exists()
    (world.here / takeover.PENDING).write_text(grant)
    enrolled = world.bob.dir / "replica" / "standby.json"
    enrolled.parent.mkdir(exist_ok=True)
    enrolled.write_text('{"participant": "p_dan"}')
    fresh = HubConfig.load("s_test", world.bob.home).invite
    # What the listener does, once a minute, by a process of its own.
    monkeypatch.setattr(standby_main, "spawn", lambda profile: (takeover.finish(profile), takeover.start(profile)))
    assert standby.keep_up(world.bob) is None
    assert not (world.here / takeover.PENDING).exists() and enrolled.exists()
    cfg = HubConfig.load("s_test", world.bob.home)
    assert (cfg.pid, cfg.invite) == (pid, fresh), "the same hub, by the same link"


def test_the_tunnel_and_the_port_are_free_before_the_new_hub_takes_them(world, monkeypatch):
    """The address members were told is the same domain, served by another process: a second ngrok on it is
    refused while the first is up. A stand-in tunnel; no ngrok is started here."""
    from collab.server import tunnel
    from collab.server.session import HubConfig as Config
    from collab.proxy_host import use_proxy
    world.standby(serve=False)
    _freeze(world, monkeypatch)
    port, order = _port(), []

    class Tunnel:
        last_error, public_url = "", "https://team.example.app"

        def __init__(self, at, *, log_path=None, domain=None):
            order.append(("tunnel for", at, domain))

        def start(self):
            order.append("tunnel up")
            return self.public_url

        def ensure(self):
            return self.public_url, False

        def stop(self):
            order.append("tunnel down")

    def start(profile):
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", port))
        order.append("hub")
        return 1
    monkeypatch.setattr(tunnel, "TunnelSupervisor", Tunnel)
    monkeypatch.setattr(takeover, "start", start)
    monkeypatch.setenv("COLLAB_HOME", world.bob.home)
    monkeypatch.setattr(sys, "argv", ["standby_main", "s_test"])
    # `main` is a process's own: its log handlers and watcher thread are not this one's to start.
    monkeypatch.setattr("collab.logcap.watch", lambda *paths: None)
    monkeypatch.setattr("collab.client.daemon_files.setup_logging", lambda: None)
    monkeypatch.setattr("collab.client.daemon_files.capture_logging_into", lambda path: None)
    succession.write_private(world.here / standby_main.CHOSEN, {
        "domain": "team.example.app", "url": "", "bind": "127.0.0.1", "port": port})
    kept = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        assert standby_main.main() == 0
    finally:
        for sig, handler in kept.items():
            signal.signal(sig, handler)
    assert order == [("tunnel for", port, "team.example.app"), "tunnel up", "tunnel down", "hub"]
    cfg = Config.load("s_test", world.bob.home)
    assert (cfg.port, cfg.domain, cfg.no_tunnel, cfg.fixed_url) == (port, "team.example.app", False, "")
    assert not use_proxy(cfg.tunnel_mode, "on"), "its own tunnel, whatever this machine's setting"


@pytest.mark.parametrize("left", ["the record of the round before", "an empty one", "none"])
def test_a_power_cut_that_takes_back_the_copys_record_does_not_take_the_session(world, monkeypatch, left):
    """R9-2. The host lets go on the strength of the snapshot the standby says it holds. The record of that was
    in a file beside the copy that nothing had synced; with an older one back, the grant was refused for good,
    and a new round was too, for a host that has let go offers none."""
    world.standby(serve=False)
    record = world.here / "replica.json"
    before = record.read_bytes()
    _freeze(world, monkeypatch)
    with monkeypatch.context() as m:
        m.setattr(takeover, "_check", lambda *a: (_ for _ in ()).throw(Crash()))
        with pytest.raises(Crash):
            takeover.attempt(world.bob, CHOSEN)
    assert world.store.authority()["state"] == "relinquished" and takeover.pending(world.here) == {}
    if left == "none":
        record.unlink()
    else:
        record.write_bytes(before if "before" in left else b"")
    assert takeover.attempt(world.bob, CHOSEN) is True
    assert authority.read(sqlite3.connect(world.bob.dir / "hub.db"))["term"] == 2


def test_after_a_restart_a_listener_asks_for_the_grant_by_itself(world, monkeypatch):
    """R9-3. The waiting process died after the host had let go and before the grant was here. The machine came
    back, its listener ran, and nothing asked."""
    world.standby()
    process = decode(standby_main.running(world.here)["stamp"])
    os.kill(process.pid, signal.SIGKILL)
    _until(lambda: not process.alive())
    port = json.loads((world.here / standby_main.CHOSEN).read_text())["port"]
    _freeze(world, monkeypatch)
    with monkeypatch.context() as m:
        m.setattr(takeover, "_check", lambda *a: (_ for _ in ()).throw(Crash()))
        with pytest.raises(Crash):
            takeover.attempt(world.bob, CHOSEN)
    assert takeover.pending(world.here) == {}
    with contextlib.suppress(ReplicaError):                 # its copy has nothing newer to fetch
        standby.keep_up(world.bob)
    _until(lambda: _try(lambda: world.ask("bob", "GET", "/health", base=f"http://127.0.0.1:{port}").json().get(
        "authority")) == "active", 60)
    # And once it hosts, the listener copies nothing and starts nothing.
    _until(lambda: not takeover.pending(world.here))
    assert standby.keep_up(world.bob) is None and not (world.here / standby_main.CHOSEN).exists()
    with pytest.raises(ReplicaError) as refusal:
        standby.one_round(world.bob)
    assert refusal.value.code == "hosted_here"


def test_the_command_finishes_a_takeover_with_the_old_host_gone(world, monkeypatch, capsys):
    world.standby(serve=False)
    _freeze(world, monkeypatch)
    port = _port()
    with monkeypatch.context() as m:
        _crash_at(m, "adopt")
        with pytest.raises(Crash):
            takeover.attempt(world.bob, {"url": f"http://127.0.0.1:{port}", "bind": "127.0.0.1", "port": port})
    monkeypatch.setattr(HubClient, "standby", lambda *a, **k: pytest.fail("the old host was asked"))
    assert world.run("bob", "standby", "serve", "--url", "http://127.0.0.1:9") == 0
    assert f"hosts the session now, at http://127.0.0.1:{port}" in capsys.readouterr().out


def test_no_round_runs_beside_a_takeover(world, monkeypatch):
    """R9-6: one that had begun before the grant put a second copy where the first had been."""
    world.standby(serve=False)
    _freeze(world, monkeypatch)
    copy = standby.Replica(world.here, "s_test")
    with monkeypatch.context() as m:
        _crash_at(m, "adopt")
        with pytest.raises(Crash):
            takeover.attempt(world.bob, CHOSEN)
    with copy.alone(), pytest.raises(ReplicaError) as refusal:
        takeover.finish(world.bob)
    assert refusal.value.code == "round_running"
    with pytest.raises(ReplicaError) as refusal:
        standby.one_round(world.bob)
    assert refusal.value.code == "hosted_here", "from the grant on, no round begins"
    takeover.finish(world.bob)
    assert not (world.here / "replica.db").exists()


@contextlib.contextmanager
def _no_lock(self):
    yield


@pytest.mark.parametrize("locks", [True, False])
def test_a_sync_held_across_the_takeover_cannot_replace_what_became_the_session(world, monkeypatch, locks):
    """R9b-1, the challenger's sequence: a sync listed before the host let go, going on between the commit that
    adopts the copy and its move. It read «nothing held», built the copy again over it, and there was no host.
    With the lock it cannot be there at all; without one it finds out for itself."""
    import dataclasses
    world.standby(serve=False)
    _freeze(world, monkeypatch)
    standby.one_round(world.bob)
    if not locks:
        monkeypatch.setattr(standby.Replica, "alone", _no_lock)
    listed, go, done, out = threading.Event(), threading.Event(), threading.Event(), []
    real_manifest, real_ask, real_move = standby.HubSource.manifest, takeover._ask, takeover._move_files

    def manifest(self):
        got = real_manifest(self)
        if threading.current_thread().name == "sync":
            listed.set()
            go.wait(20)
        return got

    def sync():
        try:
            out.append(standby.one_round(dataclasses.replace(world.bob)).fetched)
        except ReplicaError as exc:
            out.append(exc.code)
        listed.set()
        done.set()

    def ask(profile, path, params=None):
        if path.endswith("finish"):
            threading.Thread(target=sync, name="sync", daemon=True).start()
            listed.wait(20)
        return real_ask(profile, path, params)

    def move(source, target):
        go.set()
        done.wait(20)
        real_move(source, target)
    monkeypatch.setattr(standby.HubSource, "manifest", manifest)
    monkeypatch.setattr(takeover, "_ask", ask)
    monkeypatch.setattr(takeover, "_move_files", move)
    assert takeover.attempt(world.bob, CHOSEN) is True
    assert out == ["round_running" if locks else "hosted_here"], out
    held = authority.read(sqlite3.connect(world.bob.dir / "hub.db"))
    assert (held["state"], held["term"]) == ("active", 2)


def test_a_copy_in_use_is_busy_and_not_damaged(world, monkeypatch):
    """R9b-2: «check this machine's disk», for another process that was reading it."""
    monkeypatch.setattr(sqlite3, "connect", _impatient(sqlite3.connect))
    world.standby(serve=False)
    _freeze(world, monkeypatch)
    with monkeypatch.context() as m:
        _crash_at(m, "adopt")
        with pytest.raises(Crash):
            takeover.attempt(world.bob, CHOSEN)
    other = sqlite3.connect(world.here / "replica.db", isolation_level=None)
    other.execute("BEGIN EXCLUSIVE")
    for use in (lambda: takeover.finish(world.bob), lambda: standby.Replica(world.here, "s_test").state()):
        with pytest.raises(ReplicaError) as refusal:
            use()
        assert refusal.value.code == "busy" and "disk" not in refusal.value.detail
    other.execute("ROLLBACK")
    other.close()
    takeover.finish(world.bob)
    assert authority.read(sqlite3.connect(world.bob.dir / "hub.db"))["state"] == "active"


def _impatient(real):
    def connect(*a, **k):
        return real(*a, **{**k, "timeout": 0.2})
    return connect


def test_what_the_handoff_leans_on_is_on_the_disk_before_the_next_step(world, monkeypatch):
    """Every file it reads again after a crash, its bytes and its name. Order seen from the calls: no test here
    can cut the power."""
    world.standby(serve=False)
    synced, real = [], os.fsync

    def fsync(fd):
        synced.append(os.readlink(f"/proc/self/fd/{fd}"))
        return real(fd)
    if not Path("/proc/self/fd").exists():
        pytest.skip("no /proc to name what was synced")
    _freeze(world, monkeypatch)
    monkeypatch.setattr(os, "fsync", fsync)
    assert takeover.attempt(world.bob, CHOSEN) is True
    here, home, host = str(world.here), str(world.bob.dir), str(world.host_dir / "replica")
    at = {name: max((n for n, p in enumerate(synced) if p.startswith(name)), default=-1) for name in (
        f"{here}/replica.db.receiving", f"{here}/files", f"{here}/replica.json", f"{host}/standby.json",
        f"{here}/grant.json", f"{home}/host-signing.json", f"{home}/hub.json", f"{home}/profile.json")}
    assert min(at.values()) >= 0, at
    first_grant = min(n for n, p in enumerate(synced) if p.startswith(f"{here}/grant.json"))
    for name in ("replica.db.receiving", "files", "replica.json"):
        assert at[f"{here}/{name}"] < first_grant, (name, at)
    assert at[f"{home}/hub.json"] < at[f"{here}/grant.json"], "«settled» is said after it"
    assert here in synced and home in synced, "and the names in both directories"


def test_a_host_whose_enrolment_was_lost_still_knows_whom_it_gave_the_session_to(world, monkeypatch):
    world.standby(serve=False)
    _freeze(world, monkeypatch)
    with monkeypatch.context() as m:
        m.setattr(takeover, "_check", lambda *a: (_ for _ in ()).throw(Crash()))
        with pytest.raises(Crash):
            takeover.attempt(world.bob, CHOSEN)
    world.app.state.replica_enrolment._doc["standby"] = None
    assert world.ask("cal", "GET", "/handoff").json()["participant"] == world.ids["bob"]
    r = world.ask("cal", "GET", "/handoff/finish", snapshot="x", missing=0, claim=CLAIM, signature="s")
    assert (r.status_code, r.json()["detail"]["code"]) == (403, "not_the_standby")
    assert takeover.attempt(world.bob, CHOSEN) is True


STEPS = ["adopt", "adopted", "key", "files", "rename", "renamed", "forget", "settle", "settled"]


def _crash_at(m, step):
    def boom(*a, **k):
        raise Crash()

    def after(owner, name):
        real = getattr(owner, name)

        def run(*a, **k):
            real(*a, **k)
            raise Crash()
        m.setattr(owner, name, run)
    if step == "adopt":
        m.setattr(authority, "adopt", boom)
    elif step == "adopted":
        after(takeover, "_adopt")
    elif step == "key":
        real = succession.write_private
        m.setattr(succession, "write_private", lambda path, doc: boom() if path.name == succession.FILE else real(path, doc))
    elif step == "files":
        after(takeover, "_move_files")
    elif step == "rename":
        real_sync = takeover._sync
        m.setattr(takeover, "_sync", lambda d: boom() if (Path(d) / "hub.db").exists() else real_sync(d))
    elif step == "renamed":
        m.setattr(standby.Keys, "forget_host", boom)
    elif step == "forget":
        after(standby.Keys, "forget_host")
    elif step == "settle":
        m.setattr(HubConfig, "save", boom)
    else:
        after(takeover, "_settle")


@pytest.mark.parametrize("step", STEPS)
def test_a_standby_that_dies_with_the_grant_finishes_from_it_alone(world, monkeypatch, step):
    """The old host is not needed again: here it is gone for good."""
    world.standby(serve=False)
    last = world.say("cal", "the last word")
    _freeze(world, monkeypatch)
    with monkeypatch.context() as m:
        _crash_at(m, step)
        with pytest.raises(Crash):
            takeover.attempt(world.bob, CHOSEN)
    assert takeover.pending(world.here), "the grant is what the rest is done from"
    monkeypatch.setattr(takeover, "_ask", lambda *a, **k: pytest.fail("the old host was asked"))
    assert takeover.attempt(world.bob, CHOSEN) is True
    takeover.finish(world.bob)                              # and once more, for nothing
    db = sqlite3.connect(world.bob.dir / "hub.db")
    held = authority.read(db)
    assert (held["state"], held["term"]) == ("active", 2)
    assert db.execute("SELECT payload FROM events WHERE seq=?", (last,)).fetchone()[0].count("the last word")
    assert [r[0] for r in db.execute("SELECT id FROM participants WHERE is_host=1")] == [world.ids["bob"]]
    assert db.execute("SELECT COUNT(*) FROM succession").fetchone()[0] == 1
    db.close()
    assert [e for e, _ in world.told(world.bob.dir / "hub.db")] == ["handoff-started", "handoff-done"], "told once"
    assert succession.host_key(world.bob.dir)[1] == standby.Keys(world.here).signing()[1]
    cfg = HubConfig.load("s_test", world.bob.home)
    from collab.server.session import invite_state_unwritten
    assert invite_state_unwritten(cfg) == "live", "the link it will print opens the session"


#: A process that dies inside the adopting transaction, after SQLite has begun to write it into the file:
#: a cache of one page has it do so before the commit. What is left is what a kill inside COMMIT leaves.
DIES_IN_THE_COMMIT = """
import os, sqlite3, sys
from collab.server import authority
db = sqlite3.connect(sys.argv[1], isolation_level=None)
db.execute("PRAGMA synchronous=FULL")
db.execute("PRAGMA cache_size=1")
db.execute("BEGIN IMMEDIATE")
authority.adopt(db, 2)
db.execute("UPDATE participants SET is_host = 1 - is_host")
db.execute("UPDATE events SET payload = payload || ' '")
db.execute("CREATE TABLE more AS SELECT * FROM events")
os._exit(9)
"""


def test_a_standby_killed_inside_the_commit_itself_finishes_too(world, monkeypatch):
    """R9-1. SQLite repairs the file when it is opened to write, and it was only ever opened to read: every
    later try said that the copy did not become the session, and nobody could write again."""
    world.standby(serve=False)
    last = world.say("cal", "the last word")
    _freeze(world, monkeypatch)
    with monkeypatch.context() as m:
        _crash_at(m, "adopt")
        with pytest.raises(Crash):
            takeover.attempt(world.bob, CHOSEN)
    copy = world.here / "replica.db"
    assert subprocess.run([sys.executable, "-c", DIES_IN_THE_COMMIT, str(copy)], timeout=60).returncode == 9
    assert Path(f"{copy}-journal").stat().st_size, "it died too early to leave anything"
    with pytest.raises(sqlite3.OperationalError):
        sqlite3.connect(f"file:{copy}?mode=ro", uri=True).execute("SELECT * FROM authority").fetchone()
    assert takeover.attempt(world.bob, CHOSEN) is True
    db = sqlite3.connect(world.bob.dir / "hub.db")
    assert authority.read(db)["term"] == 2 and db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert "the last word" in db.execute("SELECT payload FROM events WHERE seq=?", (last,)).fetchone()[0]
    assert db.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='more'").fetchone()[0] == 0
    db.close()


def test_a_copy_that_cannot_be_read_is_never_nothing_to_do(world, monkeypatch):
    world.standby(serve=False)
    _freeze(world, monkeypatch)
    with monkeypatch.context() as m:
        _crash_at(m, "adopt")
        with pytest.raises(Crash):
            takeover.attempt(world.bob, CHOSEN)
    copy = world.here / "replica.db"
    whole = copy.read_bytes()
    copy.write_bytes(b"not a database at all" * 500)
    with pytest.raises(ReplicaError) as refusal:
        takeover.attempt(world.bob, CHOSEN)
    assert refusal.value.code == "damaged" and takeover.pending(world.here) and not (world.bob.dir / "hub.db").exists()
    copy.write_bytes(whole)
    assert takeover.attempt(world.bob, CHOSEN) is True


def test_whoever_comes_by_next_finishes_what_a_dead_standby_left(world, monkeypatch):
    """After a reboot: the daemon's round finds the grant and starts the process, which starts the hub."""
    world.standby(serve=False)
    port = _port()
    _freeze(world, monkeypatch)
    with monkeypatch.context() as m:
        _crash_at(m, "adopted")
        with pytest.raises(Crash):
            takeover.attempt(world.bob, {"url": f"http://127.0.0.1:{port}", "bind": "127.0.0.1", "port": port})
    assert standby.keep_up(world.bob) is None
    said = _until(lambda: _try(lambda: world.ask("bob", "GET", "/health", base=f"http://127.0.0.1:{port}").json()))
    assert said["authority"] == "active" and said["host"] == "bob"


def _try(ask):
    try:
        return ask()
    except (httpx.HTTPError, HubError):
        return None


# --- what may never happen ----------------------------------------------------------------------------------

def test_only_the_approved_key_is_given_the_session_and_only_for_the_frozen_copy(world, monkeypatch):
    world.standby(serve=False)
    key = standby.Keys(world.here).signing()[0]
    state = standby.Replica(world.here, "s_test").state()

    def finish(who="bob", snapshot=state.snapshot, missing=0, by=key, signed=None, claim=CLAIM):
        doc = {"session": "s_test", "snapshot": snapshot, "missing": missing, "lost": 0, "claim": claim, **(signed or {})}
        r = world.ask(who, "GET", "/handoff/finish", snapshot=snapshot, missing=missing, lost=0, claim=claim,
                      signature=succession.sign(by, "holds", doc))
        return r.status_code, r.json().get("detail", {}).get("code")
    assert finish() == (409, "not_frozen")
    _freeze(world, monkeypatch)
    assert finish("cal") == (403, "not_the_standby") and finish("alice") == (403, "not_the_standby")
    assert finish(by=succession.new_signing_key()[0]) == (403, "bad_signature")
    assert finish(signed={"session": "s_other"}) == (403, "bad_signature")
    assert finish() == (409, "not_the_last_round"), "the copy from before the freeze lacks what came after"
    state = standby.one_round(world.bob).state
    assert finish(snapshot=state.snapshot, missing=3) == (409, "not_the_last_round")
    assert world.store.authority()["state"] == "frozen"
    assert finish(claim="short") == (400, "bad_request")
    assert finish(snapshot=state.snapshot) == (200, None)
    assert finish(snapshot=state.snapshot) == (200, None), "the same one asks again"
    assert finish(snapshot=state.snapshot, claim="d" * 48) == (409, "granted_to_another")


def test_a_grant_for_another_machine_or_another_copy_is_not_kept(world, monkeypatch):
    world.standby(serve=False)
    _freeze(world, monkeypatch)
    real, other = takeover._ask, succession.new_signing_key()
    host = succession.host_key(world.host_dir)

    def lying(by=host, digest=None, details=None, **changed):
        def ask(profile, path, params=None):
            if not path.endswith("finish"):
                return real(profile, path, params)
            private = {"participant": world.ids["bob"], "snapshot": params["snapshot"], "claim": params["claim"],
                       **(details or {})}
            grant = {"v": 1, "session": "s_test", "term": 2, "key": standby.Keys(world.here).signing()[1],
                     "details": digest or succession.digest(private), **changed}
            return {"link": {"grant": grant, "signature": succession.sign(by[0], "grant", grant)}, "details": private}
        return ask
    for lie in ({"key": other[1]}, {"term": 3}, {"session": "s_other"}, {"by": other}, {"digest": "0" * 64},
                {"details": {"snapshot": "0" * 64}}, {"details": {"participant": "p_cal"}}, {"details": {"claim": "x"}}):
        monkeypatch.setattr(takeover, "_ask", lying(**lie))
        with pytest.raises(ReplicaError) as refusal:
            takeover.attempt(world.bob, CHOSEN)
        assert refusal.value.code == "bad_grant", lie
        assert takeover.pending(world.here) == {} and not (world.bob.dir / "hub.db").exists()


@pytest.mark.parametrize("trouble", ["another process uses it", "it cannot be read", "it is not there"])
def test_a_standby_that_cannot_read_its_copy_never_concludes_that_another_has_the_session(
        world, monkeypatch, trouble):
    """R9c-1. The host had let go and its answer was lost. The real standby could not read its own copy for a
    moment, took that for «another machine got it», deleted what would have started it again, and its owner was
    told to delete the key the grant is for."""
    monkeypatch.setattr(sqlite3, "connect", _impatient(sqlite3.connect))
    world.standby(serve=False)
    succession.write_private(world.here / standby_main.CHOSEN, {**CHOSEN, "port": _port(), "domain": ""})
    _freeze(world, monkeypatch)
    with monkeypatch.context() as m:
        m.setattr(takeover, "_check", lambda *a: (_ for _ in ()).throw(Crash()))
        with pytest.raises(Crash):
            takeover.attempt(world.bob, CHOSEN)
    assert world.store.authority()["state"] == "relinquished"
    copy, other = world.here / "replica.db", None
    whole = copy.read_bytes()
    if trouble == "another process uses it":
        other = sqlite3.connect(copy, isolation_level=None)
        other.execute("BEGIN EXCLUSIVE")
    elif trouble == "it cannot be read":
        copy.write_bytes(b"not a database at all" * 500)
    else:
        copy.unlink()
    monkeypatch.setenv("COLLAB_HOME", world.bob.home)
    ended = []
    publisher = standby_main.Publisher("s_test", world.here, "", None, ended.append)
    for _ in range(3):
        publisher.take_over()
    assert ended == [] and not publisher.took and (world.here / standby_main.CHOSEN).exists()
    assert not (world.bob.dir / "hub.db").exists() and (world.here / "key.json").exists()
    if other is not None:
        other.execute("ROLLBACK")
        other.close()
    copy.write_bytes(whole)
    publisher.take_over()
    assert publisher.took, "and once it can be read, the session is served"


@pytest.mark.parametrize("liar", ["signs nothing", "signs with another key", "repeats an old refusal"])
def test_only_the_host_can_tell_a_standby_that_another_machine_has_the_session(world, monkeypatch, liar):
    """R9d-2: at term 1 a program at the host's address said so, and the standby stopped."""
    from collab.client import light_http
    world.standby(serve=False)
    succession.write_private(world.here / standby_main.CHOSEN, {**CHOSEN, "port": _port(), "domain": ""})
    _freeze(world, monkeypatch)
    host, real = succession.host_key(world.host_dir), light_http.get_json

    def answers(profile, path, *, params=None, **k):
        if not path.endswith("/finish"):
            return real(profile, path, params=params, **k)
        detail = {"code": "granted_to_another", "detail": "x"}
        if liar == "signs with another key":
            detail["signature"] = succession.sign(succession.new_signing_key()[0], "refused", {
                "session": "s_test", "claim": params["claim"]})
        elif liar != "signs nothing":
            detail["signature"] = succession.sign(host[0], "refused", {"session": "s_test", "claim": "c" * 48})
        raise light_http.LightError(f"failed (409): {json.dumps({'detail': detail})}", 409)
    monkeypatch.setenv("COLLAB_HOME", world.bob.home)
    ended = []
    publisher = standby_main.Publisher("s_test", world.here, "", None, ended.append)
    with monkeypatch.context() as m:
        m.setattr(light_http, "get_json", answers)
        publisher.take_over()
        assert ended == [] and (world.here / standby_main.CHOSEN).exists() and "does not prove" in publisher.said
    publisher.take_over()
    assert publisher.took


def test_no_help_text_tells_anybody_to_delete_a_key():
    for text in (*standby_cli.NEXT.values(), *handoff_cli.NEXT.values()):
        assert "key.json" not in text and "delete `standby" not in text, text


def test_old_failures_never_put_off_a_session_the_host_has_let_go(world, monkeypatch):
    """R9d-1: seven failed starts, the last two minutes ago; the host let go, its grant did not arrive, and the
    listener waited 58 minutes."""
    world.standby(serve=False)
    succession.write_private(world.here / standby_main.CHOSEN, {**CHOSEN, "port": 1, "domain": ""})
    started = []
    monkeypatch.setattr(standby_main, "spawn", lambda profile: started.append(1))

    def left_over():
        succession.write_private(world.here / "tries.json", {"at": 1e9 - 120, "failed": 7})
    left_over()
    assert not standby_main.keep_running(world.bob, 1e9), "nothing is under way: it waits"
    _freeze(world, monkeypatch)
    assert standby_main.keep_running(world.bob, 1e9) and len(started) == 1, "frozen: the host is waiting"
    with monkeypatch.context() as m:
        m.setattr(takeover, "_check", lambda *a: (_ for _ in ()).throw(Crash()))
        with pytest.raises(Crash):
            takeover.attempt(world.bob, CHOSEN)
    left_over()
    assert standby_main.keep_running(world.bob, 1e9), "let go, and the grant not here"
    left_over()
    monkeypatch.setattr(takeover, "_ask", lambda *a, **k: (_ for _ in ()).throw(ReplicaError("unreachable", "x")))
    assert not standby_main.keep_running(world.bob, 1e9)


def test_a_process_that_serves_clears_what_failed_before(world):
    world.standby(serve=False)
    succession.write_private(world.here / "tries.json", {"at": time.time(), "failed": 9})
    port = _port()
    world.new = f"http://127.0.0.1:{port}"
    assert world.run("bob", "standby", "serve", "--url", world.new, "--port", str(port)) == 0
    assert not (world.here / "tries.json").exists()


def test_a_standby_whose_port_was_taken_still_takes_the_session(world, monkeypatch):
    """The host had let go; the process ended at the taken port before it had asked for the grant."""
    world.standby(serve=False)
    _freeze(world, monkeypatch)
    with socket.create_server(("127.0.0.1", 0)) as taken:
        succession.write_private(world.here / standby_main.CHOSEN, {
            "domain": "", "url": "", "bind": "127.0.0.1", "port": taken.getsockname()[1]})
        standby_main.spawn(world.bob)
        _until(lambda: world.store.authority()["state"] == "relinquished")
        cfg = _until(lambda: (c := HubConfig.load("s_test", world.bob.home)) and c.ready_pid and c)
        assert _try(lambda: world.ask("bob", "GET", "/health", base=cfg.local_url).json()["authority"]) == "active"


def test_a_waiting_process_that_cannot_start_is_tried_less_and_less_often(world, monkeypatch):
    """R9c-4: its port taken, a listener started one every minute for ever."""
    world.standby(serve=False)
    succession.write_private(world.here / standby_main.CHOSEN, {**CHOSEN, "port": 1, "domain": ""})
    started = []

    def fails(profile):
        started.append(1)
        succession.write_private(world.here / standby_main.RUNNING, {"state": "failed", "why": "port taken"})
    monkeypatch.setattr(standby_main, "spawn", fails)
    for minute in range(24 * 60):
        standby_main.keep_running(world.bob, 1e9 + minute * 60)
    assert 24 <= len(started) <= 32, len(started)
    # One that had served is started again at once; and a session handed over is never put off.
    (world.here / standby_main.RUNNING).unlink()
    assert standby_main.keep_running(world.bob, 1e9 + 90_000 + 3600)
    succession.write_private(world.here / standby_main.RUNNING, {"state": "failed"})
    succession.write_private(world.here / takeover.PENDING, {"link": {}})
    assert all(standby_main.keep_running(world.bob, 1e9 + 95_000 + n) for n in range(3))


@pytest.mark.parametrize("cloned", ["before the last round", "after it"])
def test_of_two_machines_with_the_same_keys_one_is_given_the_session(world, monkeypatch, tmp_path, cloned):
    """R9-4. A restored home or a cloned machine has the token, the key and the copy. Both became the host at
    term 2, and members could tell neither from the other."""
    import dataclasses
    import shutil
    world.standby(serve=False)
    twin = dataclasses.replace(world.bob, home=str(tmp_path / "twin"))
    twin.dir.parent.mkdir(parents=True)
    if cloned == "after it":
        _freeze(world, monkeypatch)
        standby.one_round(world.bob)
    shutil.copytree(world.bob.dir, twin.dir)
    if cloned != "after it":
        _freeze(world, monkeypatch)
    assert takeover.attempt(twin, CHOSEN) is True, "the first that asks"
    with pytest.raises(ReplicaError) as refusal:
        takeover.attempt(world.bob, CHOSEN)
    assert refusal.value.code == "granted_to_another"
    ended = []
    publisher = standby_main.Publisher("s_test", world.here, "", None, ended.append)
    monkeypatch.setenv("COLLAB_HOME", world.bob.home)
    publisher.take_over()
    assert len(ended) == 1 and not publisher.took, "and it stops asking"
    assert takeover.pending(world.here) == {} and not (world.bob.dir / "hub.db").exists()


def test_a_file_only_the_host_has_is_not_offset_by_one_only_the_standby_has(world, monkeypatch):
    """R9-7: one missing on each side made the counts equal, and the host's file stayed where nobody could
    fetch it any more."""
    def share(name):
        up = httpx.post(f"{world.old}{V1}/files", files={"file": (name, name.encode() * 50)}, timeout=20, headers={
            **OUR_HEADERS,
            "Authorization": f"Bearer {world.tokens['cal']}"}).json()
        return up["file"]["id"] if "file" in up else up["id"]
    first = share("first")
    world.standby(serve=False)
    _freeze(world, monkeypatch)
    world.store.move_authority("thaw")
    second = share("second")
    (world.host_dir / "files" / first).unlink()             # the host lost what the standby has
    _freeze(world, monkeypatch)
    with monkeypatch.context() as m:
        m.setattr(standby.Replica, "_file", lambda *a: False)
        with pytest.raises(ReplicaError):
            takeover.attempt(world.bob, CHOSEN)
    assert world.store.authority()["state"] == "frozen", "it lacks a file that is there to be had"
    assert takeover.attempt(world.bob, CHOSEN) is True
    assert all((world.bob.dir / "files" / i).exists() for i in (first, second))


def test_a_standby_of_the_host_before_can_be_the_new_hosts(world):
    """R9-8: its file still named the old host's keys, and every round with the new one was refused. And R9d-3: the
    new one's sealing key is taken with that host's signature and not without."""
    world.standby(serve=False)
    old, new, other = succession.host_key(world.host_dir), succession.new_signing_key(), succession.new_signing_key()
    keys = standby.Keys(world.here)
    sealing, theirs = json.loads(keys.path.read_text())["host"], replica.new_key()[1]

    def signed(by, key=theirs, session="s_test"):
        return succession.sign(by[0], "sealing", {"session": session, "key": key})
    assert keys.hosts(sealing, old[1], "", "s_test", proved=old[1]) == sealing, "the known one, as ever"
    for signing, signature, proved in ((new, signed(new), ""), (new, signed(new), old[1]), (new, signed(new), other[1]),
                                       (new, "", new[1]), (new, signed(other), new[1]), (new, signed(old), new[1]),
                                       (new, signed(new, sealing), new[1]), (new, signed(new, session="s_x"), new[1]),
                                       (old, "", old[1]), (old, signed(new), old[1])):
        with pytest.raises(ReplicaError) as refusal:
            keys.hosts(theirs, signing[1], signature, "s_test", proved=proved)
        assert refusal.value.code == "host_key_changed"
    assert keys.hosts(theirs, new[1], signed(new), "s_test", proved=new[1]) == theirs
    assert keys.hosts(theirs, new[1]) == theirs, "and is the one known from then on"
    keys.forget_host()
    with pytest.raises(ReplicaError):
        keys.hosts(theirs, new[1], "", "s_test")
    assert keys.hosts(theirs, new[1], signed(new), "s_test") == theirs


@pytest.mark.parametrize("allowed", [True, False, None], ids=["said yes", "denied", "never said"])
def test_whether_agents_may_enter_goes_with_the_session_and_no_invite_given_before_does(world, allowed):
    """A «no» stays a «no» at the new host. An invite the former host gave still admitted its agent there (R12-3)."""
    from collab.server.launch_invites import found
    from collab.server.policy import DEFAULT_SESSION_POLICY
    from collab.server.store import token_hash
    said = {} if allowed is None else {"agents_from_other_machines": allowed}
    world.store.set_policy("shared", set_by=world.ids["alice"], body={
        "policy": {**DEFAULT_SESSION_POLICY, "stop": ["human_pause"], **said}, "approved": {"request_id": "ar_1"}})
    before = world.store.policy()
    world.standby()
    with world.store._lock:
        world.store._db.execute("INSERT INTO launch_invites (op_id, code_hash, executor_id, machine_id, agent_kind, name,"
                                " expires_at, asks) VALUES ('op_1',?,?,'m','codex','late',?,1)",
                                (token_hash("LATE"), world.ids["cal"], time.time() + 900))
        world.store._db.commit()
    assert world.run("alice", "handoff", "bob") == 0
    assert found(world.store, "LATE")["expires_at"] == 0, "void where it was given as well"
    db = sqlite3.connect(world.bob.dir / "hub.db")
    db.row_factory = sqlite3.Row
    assert db.execute("SELECT expires_at FROM launch_invites").fetchone()[0] == 0
    row = db.execute("SELECT * FROM session_policy ORDER BY revision DESC LIMIT 1").fetchone()
    db.close()
    policy = json.loads(row["body"])["policy"]
    assert policy.get("agents_from_other_machines") is allowed and policy["stop"] == ["human_pause"]
    assert (row["mode"], row["set_by"]) == (before.mode, before.set_by)
    assert row["revision"] == before.revision, "nobody changed the policy"
    _until(lambda: _try(lambda: world.ask("cal", "GET", "/health", base=world.new).status_code) == 200)
    served = world.ask("cal", "GET", "/policy", base=world.new).json()
    assert served["revision"] == row["revision"]
    from collab.server.policy import Layer, narrowest
    assert narrowest(Layer("s", served["policy"]))["agents_from_other_machines"] is (allowed is not False)


def test_nothing_of_an_ended_approval_reaches_the_new_host(world):
    """Asked of the new host and of the bytes of its file: the command line and the folder that a member's
    machine would have run something with, which its person never approved."""
    secret = "ZQX-command-line-and-folder-ZQX"
    world.standby()
    core, now = world.app.state.approvals, int(time.time())
    made = {}
    with world.store._lock:
        db = world.store._db
        for name, state in (("waiting", "pending"), ("given", "approved")):
            made[name] = f"ar_{name}"
            db.execute("INSERT INTO approval_requests (id, session_id, requester_id, target_id, canonical, digest,"
                       " subject, created_at, expires_at, state, receipt_hash, receipt_expires, kind)"
                       " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'remote-deliver')",
                       (made[name], "s_test", world.ids["cal"], world.ids["alice"], secret.encode() * 40, "d" * 64,
                        "remote", now, now + 3000, state, "h" * 64 if state == "approved" else None, now + 3000))
        db.commit()
    with world.client(world.cal) as hub:
        reserved = {"request_id": "rq_1", "account": "a", "reason": "review.finding", "input_tokens": 100,
                    "output_tokens": 10}
        with world.store._lock:
            world.store._db.execute("INSERT INTO turn_reservations VALUES (?,?,?,?,'reserved',?,?,NULL,NULL,?)", (
                world.ids["cal"], reserved["request_id"], reserved["account"], reserved["reason"], 100, 10, time.time()))
            world.store._db.commit()
        hub.snapshot()
    assert core is not None and world.run("alice", "handoff", "bob") == 0
    _until(lambda: _try(lambda: world.ask("cal", "GET", "/health", base=world.new).status_code) == 200)
    for name in made:
        for step, body in (("challenge", {"credential_id": "x"}), ("approve", {})):
            r = world.ask("alice", "POST", f"/approval/requests/{made[name]}/{step}", body, base=world.new)
            assert r.status_code >= 400, (name, step, r.text)
        assert secret not in world.ask("alice", "GET", f"/approval/requests/{made[name]}/review", base=world.new).text
    # THE TAKEOVER HAS TO BE OVER, or a file goes between the list and its reading: the new host answers, and its last act, some 0.05 s later, is to take the grant away
    # (`takeover.start`). It was there when listed and gone when read, once on GitHub (2026-12-30). Then EVERY file is read, and one that is gone is a fault.
    _until(lambda: not (world.here / takeover.PENDING).exists())
    files = [p for p in world.bob.dir.rglob("*") if p.is_file()]
    assert {"hub.db", "hub.json", succession.FILE} <= {p.name for p in files}, "or there was nothing to read"
    for path in files:
        assert secret.encode() not in path.read_bytes(), path
    db = sqlite3.connect(world.bob.dir / "hub.db")
    assert db.execute("SELECT state, used_input FROM turn_reservations").fetchone() == ("settled", None)
    assert {r[0] for r in db.execute("SELECT state FROM approval_requests WHERE id LIKE 'ar_waiting' OR id='ar_given'")} \
        <= {"declined"}
    db.close()
    budget = world.ask("cal", "GET", "/budget", base=world.new).json()
    assert "rq_1" not in json.dumps(budget), "no open reservation of anybody's is left"


def _opened(world, mode="allow"):
    """cal's machine as its key left it, at the hub of alice and in the machine's own setting."""
    from collab.client import remote_launch as remote
    world.member_knows_the_way()
    with world.store._lock:
        db = world.store._db
        db.execute("INSERT INTO remote_launch_grants VALUES (?,?,?,'r',1)", (world.ids["cal"], NAMES["cal"], mode))
        db.execute("INSERT INTO machine_owners VALUES (?,?,1)", (NAMES["cal"], world.ids["cal"]))
        db.execute("INSERT INTO remote_launch_yes VALUES ('op_1',?,?,?)", (world.ids["cal"], "d" * 64, time.time()))
        db.commit()
    remote.set_mode("s_test", mode, world.ids["cal"], world.cal.home)
    assert remote.setting("s_test")["mode"] == mode
    return remote


def test_a_handoff_that_is_given_up_ends_the_yes_to_one_launch_and_not_the_machines_permission(world, monkeypatch):
    from collab.server import remote_launch_grants
    world.standby()
    remote = _opened(world, "ask")
    _freeze(world, monkeypatch)
    with world.store._lock:
        left = remote_launch_grants.current(world.store._db, world.ids["cal"], time.time())
    assert (left["mode"], left["machine"], left["approved"]) == ("ask", NAMES["cal"], {})
    assert remote.setting("s_test")["mode"] == "ask", "the same host goes on"


@pytest.mark.parametrize("mode", ["allow", "ask"])
def test_no_machine_is_open_to_a_new_host_that_was_opened_to_the_one_before(world, monkeypatch, mode):
    """A host routes the launches and holds the records of who allowed them: whom the owner allowed was alice (R14-8)."""
    from collab import peers
    from collab.server import remote_launch_grants
    world.standby()
    remote = _opened(world, mode)
    assert world.run("alice", "handoff", "bob") == 0
    path = world.bob.dir / "hub.db"
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    assert remote_launch_grants.current(db, world.ids["cal"], time.time())["mode"] == "off"
    assert remote_launch_grants.owner_of(db, NAMES["cal"]) == world.ids["cal"], "whose the machine is stays"
    said = [json.loads(r[0]) for r in db.execute("SELECT payload FROM events WHERE kind='system'")]
    db.close()
    told, = [e for e in said if (e.get("body") or {}).get("event") == "remote-launch-ended"]
    assert told["body"]["participants"] == [world.ids["cal"]]
    assert "the machine of cal." in told["text"] and "collab remote-launch allow" in told["text"]
    # And a new host that writes the record itself opens nothing: this machine knows that its host is another.
    _until(lambda: _try(lambda: world.ask("cal", "GET", "/health", base=world.new).status_code) == 200)
    monkeypatch.setattr(peers, "machine_id", lambda: NAMES["cal"])
    db = sqlite3.connect(path, timeout=10)
    db.execute("INSERT INTO remote_launch_grants VALUES (?,?,?,'forged',1)", (world.ids["cal"], NAMES["cal"], mode))
    db.commit()
    db.close()
    assert asyncio.run(routes.select(world.cal)) == world.new
    world.cal.url = world.new                                # as the listener and every command do from here
    world.cal.save(make_current=False)
    with world.client(world.cal) as hub:
        assert hub.remote_launch()["mode"] == mode, "the forged record"
    profile = SessionProfile.load_from(world.cal.dir)
    assert host_term.known(profile.dir) == 2
    remote._PROOFS.clear()
    op = {"op_id": "op_1", "kind": "launch.request"}
    forged = {"mode": mode, "approved": {}}
    assert remote.setting("s_test")["mode"] == "off" and remote.published(profile) == ""
    assert "has not let other machines" in remote.admits("s_test", op, forged)
    assert not remote.approve("s_test", "op_1", "d")
    remote.set_mode("s_test", mode, world.ids["cal"], world.cal.home)
    assert remote.published(profile) == mode, "allowed again, to this one"


def test_nobody_is_told_of_machines_when_none_was_open(world):
    world.standby()
    assert world.run("alice", "handoff", "bob") == 0
    db = sqlite3.connect(world.bob.dir / "hub.db")
    assert not [r for r in db.execute("SELECT payload FROM events WHERE kind='system'") if "remote-launch-ended" in r[0]]
    db.close()


def test_the_former_hosts_agents_are_an_ordinary_members_from_there(world):
    """Marked as the host's own they went on verifying the work of whoever is a guest now, under the host's label, and
    each brought in sixteen an hour beside that member's own (R14-3)."""
    from collab.parties import independent
    from collab.server import launch_invites
    alice, cal, now = world.ids["alice"], world.ids["cal"], time.time()
    ids = {n: world.store.add_participant(n, f"{n}-token", meta={"orchestration": 1}).id for n in ("h1", "h2", "g1")}
    with world.store._lock:
        db = world.store._db
        for one, on in (("h1", alice), ("h2", ids["h1"])):      # the second was started by the first
            db.execute("INSERT INTO launched_by_host VALUES (?,?,?,?,?)", (ids[one], f"op_{one}", on, on, now))
        db.execute("INSERT INTO launched VALUES (?,'op_g1',?,?,?,?)", (ids["g1"], cal, cal, NAMES["cal"], now))
        db.commit()
        assert launch_invites.within_the_host(db, ids["h1"], {alice})
    world.standby()
    assert world.run("alice", "handoff", "bob") == 0
    db = sqlite3.connect(world.bob.dir / "hub.db")
    db.row_factory = sqlite3.Row
    marks, own = launch_invites.marks(db), launch_invites.host_marks(db)
    entered = {n: launch_invites._entered(db, who, now - 60) for n, who in (("alice", alice), ("h2", ids["h2"]), ("cal", cal))}
    db.close()
    assert own == {} and {one: marks[one]["party"] for one in marks} == {ids["h1"]: alice, ids["h2"]: alice, ids["g1"]: cal}
    assert marks[ids["h2"]]["by"] == ids["h1"] and marks[ids["h2"]]["op"] == "op_h2"
    assert not independent(marks, ids["h1"], alice) and not independent(marks, ids["h1"], ids["h2"])
    assert independent(marks, ids["h1"], world.ids["bob"]), "and of the host there is now they are apart"
    assert entered == {"alice": 2, "h2": 2, "cal": 1}, "one limit for all of them, and no longer none"
    _until(lambda: _try(lambda: world.ask("cal", "GET", "/health", base=world.new).status_code) == 200)
    shown = {p["name"]: p.get("launched") for p in world.ask("cal", "GET", "/participants", base=world.new).json()["participants"]}
    assert shown["h1"] == {"op": "op_h1", "by": alice, "on": alice, "party": alice, "asked": [alice]}


@pytest.mark.parametrize("tables", [(), ("launched",)])
def test_a_copy_from_a_build_that_marked_nobody_changes_hands_all_the_same(tables):
    from collab.server import launch_invites
    db = sqlite3.connect(":memory:")
    for table in tables:
        db.execute(f"CREATE TABLE {table} (participant_id TEXT)")
    assert launch_invites.change_hands(db, "p_new") == 0


def test_strangers_learn_nothing_of_who_was_handed_the_session(world, monkeypatch):
    """R9-11. Whoever asks a host for its proof is shown the grants that led to it."""
    world.standby()
    assert world.run("alice", "handoff", "bob") == 0
    said = httpx.get(f"{world.new}{V1}/identity", params={"nonce": "0" * 32}, timeout=10).json()
    (link,) = said["links"]
    assert set(link["grant"]) == {"v", "session", "from", "term", "key", "details"}
    assert not any(secret in json.dumps(said) for secret in (*NAMES.values(), *world.ids.values()))


def test_a_machine_that_holds_a_session_file_does_not_lose_it(world, monkeypatch):
    """A file under the name a hub opens, that says it holds a session: whatever it is, it is not replaced."""
    world.standby(serve=False)
    _freeze(world, monkeypatch)
    live = world.bob.dir / "hub.db"
    db = sqlite3.connect(live)
    authority.install(db)
    db.commit()
    db.close()
    before = live.read_bytes()
    with pytest.raises(ReplicaError) as refusal:
        takeover.attempt(world.bob, CHOSEN)
    assert refusal.value.code == "live_file" and live.read_bytes() == before
    assert world.store.authority()["state"] == "frozen", "found before the host gave the session up, not after"


def test_the_session_can_come_back_to_a_machine_that_hosted_it_before(world, monkeypatch):
    """There the old file is in the way, and says itself that it may go – with what was in its log and
    never folded in, which the next hub would otherwise read as part of the new file."""
    world.standby(serve=False)
    old, live = sqlite3.connect(world.host_dir / "hub.db"), world.bob.dir / "hub.db"
    before = sqlite3.connect(live)
    old.backup(before)
    old.close()
    before.execute("UPDATE authority SET state='relinquished'")
    before.commit()
    before.close()
    for name in ("hub.db-wal", "hub.db-shm"):
        (world.bob.dir / name).write_bytes(b"of the file that goes")
    (world.bob.dir / "replica").mkdir()
    (world.bob.dir / "replica" / "standby.json").write_text(json.dumps({"offers": {}, "standby": {}}))
    succession.host_key(world.bob.dir)                              # the key it hosted under then
    last = world.say("cal", "since it left")
    _freeze(world, monkeypatch)
    assert takeover.attempt(world.bob, CHOSEN)
    db = sqlite3.connect(live)
    assert (authority.read(db)["state"], authority.read(db)["term"]) == ("active", 2)
    assert "since it left" in db.execute("SELECT payload FROM events WHERE seq=?", (last,)).fetchone()[0]
    db.close()
    assert succession.host_key(world.bob.dir)[1] == standby.Keys(world.here).signing()[1]
    assert not (world.bob.dir / "replica" / "standby.json").exists()


def test_a_member_who_missed_two_handoffs_follows_both(world, monkeypatch):
    world.standby(serve=False)
    _freeze(world, monkeypatch)
    assert takeover.attempt(world.bob, CHOSEN)
    first, third = succession.host_key(world.host_dir)[1], succession.new_signing_key()
    db = sqlite3.connect(world.bob.dir / "hub.db")
    links = [json.loads(r[0]) for r in db.execute("SELECT link FROM succession ORDER BY term")]
    db.close()
    grant = {"v": 1, "session": "s_test", "term": 3, "key": third[1], "at": 1}
    links.append({"grant": grant, "signature": succession.sign(succession.host_key(world.bob.dir)[0], "grant", grant)})
    reached = succession.follow("s_test", succession.Term(1, first), links)
    assert (reached, reached.key) == (3, third[1])


def test_the_voiding_and_the_freeze_are_one_step(world, monkeypatch):
    """Either all of it or none: a freeze that failed must not have ended everybody's approvals."""
    world.standby(serve=False)
    op = {"subject": "x", "destination": "y", "authority": "z", "payload": {}}
    made = world.app.state.approvals.create_request(world.tokens["alice"], target_id=world.ids["alice"], operation=op)
    monkeypatch.setattr(authority, "freeze", lambda *a: (_ for _ in ()).throw(sqlite3.OperationalError("disk I/O error")))
    with pytest.raises(HubError):
        _freeze(world, monkeypatch)
    with world.store._lock:
        state = world.store._db.execute("SELECT state FROM approval_requests WHERE id=?", (made["request_id"],)).fetchone()[0]
    assert state == "pending" and world.store.authority()["state"] == "active"
    assert world.told(world.store.path) == [], "and nobody was told of a move"


def _shared(world, name, raw):
    up = httpx.post(f"{world.old}{V1}/files", files={"file": (name, raw)}, timeout=20, headers={**OUR_HEADERS, "Authorization": f"Bearer {world.tokens['cal']}"}).json()
    return up["file"]["id"] if "file" in up else up["id"]


def test_a_file_damaged_since_the_last_sync_ends_a_handoff_at_once_and_is_named(world, capsys, monkeypatch):
    """THE SESSION STOOD FROZEN FOR TEN MINUTES. The host asks before a handoff what the standby lacked after its last round, and a file shared or damaged
    since is not in that. The last round could not bring it, each try of the standby's counted as movement, and at the end nobody was told which file.
    A NEW FILE THAT IS WHOLE is brought by that last round. Measured: 2.0 s frozen over the damaged one, 2.2 without (2026-12-29)."""
    monkeypatch.setattr(handoff, "LONGEST", 90.0)               # or a red would come after ten minutes
    world.standby()
    whole, hurt = _shared(world, "whole", b"whole" * 50), _shared(world, "hurt", b"hurt" * 50)
    path = world.host_dir / "files" / hurt
    good = path.read_bytes()
    path.write_bytes(b"x" * len(good))
    capsys.readouterr()
    began = time.monotonic()
    assert world.run("alice", "handoff", "bob") == 1
    assert time.monotonic() - began < 60                        # ten minutes; a slow machine has its part of one
    said = " ".join(capsys.readouterr().err.split())
    assert "nothing was handed over, this host still holds the session" in said and f"is damaged: {hurt}." in said and whole not in said
    assert f"`collab file rm {hurt}`, and shares it again; then `collab standby sync` on the standby's machine, and the handoff again" in said
    assert world.store.authority()["state"] == "active" and world.say("cal", "after") is not None
    ended = [e for e in world.store.history(limit=20) if e.kind == "system" and (e.body or {}).get("event") == "handoff-abandoned"]
    assert len(ended) == 1 and "damaged" in ended[0].text and hurt not in ended[0].text, "everybody is told once, and of no file that may be for one of them"
    assert "damaged" not in world.ask("cal", "GET", "/handoff").json() and world.ask("alice", "GET", "/handoff").json()["damaged"] == {hurt: ["wrong_bytes", ""]}
    _until_it_says(world, hurt)
    # NOT A WORD OF IT where the file is mended and the handoff made again: what was said of the one before is not said of this one.
    path.write_bytes(good)
    assert world.run("bob", "standby", "sync") == 0 and world.run("alice", "handoff", "bob") == 0
    assert all((world.bob.dir / "files" / one).exists() for one in (whole, hurt)) and world.app.state.handoff_damaged == {}


def test_a_file_the_host_may_not_read_ends_a_handoff_and_is_not_to_be_removed(world, capsys, monkeypatch):
    """ITS SIZE IS THERE, so each list has it as present, and the read failed as «no longer kept»: the session stood frozen for the whole limit, `sync` said «run it
    again» for ever, and no side named the file. AND THE WAY OUT first said to remove it. After a restore by another user such a file is whole: made readable,
    it comes over byte for byte."""
    if os.geteuid() == 0:
        pytest.skip("whoever runs this reads a file of any mode")
    monkeypatch.setattr(handoff, "LONGEST", 90.0)               # or a red would come after ten minutes
    world.standby()
    good = b"good" * 50
    hurt = _shared(world, "hurt", good)
    path = world.host_dir / "files" / hurt
    path.chmod(0)
    capsys.readouterr()
    began = time.monotonic()
    assert world.run("alice", "handoff", "bob") == 1
    assert time.monotonic() - began < 60
    said = " ".join(capsys.readouterr().err.split())
    assert f"the host may not read a shared file: {hurt} (Permission denied)." in said and world.store.authority()["state"] == "active"
    readable, removed = said.index("the host's owner makes it readable"), said.index(f"Only if that does not help: `collab file rm {hurt}` deletes it")
    assert readable < removed and f"`files/{hurt}` in the session's directory here" in said, "its reader is at the host"
    _until_it_says(world, hurt)
    assert world.run("bob", "standby", "sync", "--json") == 1
    assert json.loads(capsys.readouterr().out)["damaged_why"] == {hurt: {"kind": "not_allowed", "why": "Permission denied"}}
    path.chmod(0o600)
    assert world.run("bob", "standby", "sync") == 0 and world.run("alice", "handoff", "bob") == 0
    assert (world.bob.dir / "files" / hurt).read_bytes() == good


@pytest.mark.parametrize("trouble", ["shut", "away"])
def test_no_handoff_goes_ahead_from_a_host_that_cannot_enter_its_folder_of_files(world, capsys, trouble):
    """EVERY SHARED FILE WAS LEFT BEHIND, and every command ended with 0: the host took each for lost. Three good files, played on the version before
    (2026-12-29): the new host answered 410 for each, and nobody had been told a word."""
    if os.geteuid() == 0 and trouble == "shut":
        pytest.skip("whoever runs this enters any folder")
    world.standby()
    raw = {_shared(world, f"f{n}", f"good {n}".encode() * 40): f"good {n}".encode() * 40 for n in range(3)}
    folder = world.host_dir / "files"
    away = folder.with_name("away")
    folder.chmod(0o600) if trouble == "shut" else folder.rename(away)
    why = "the host cannot get into its folder of shared files (Permission denied)" if trouble == "shut" else "the host's folder of shared files is not there – is its disk?"
    try:
        capsys.readouterr()
        for who, argv in (("bob", ("standby", "sync")), ("alice", ("handoff", "bob"))):
            assert world.run(who, *argv) == 1
            said = " ".join(capsys.readouterr().err.split())
            assert why in said and "Remove no file for it" in said
            assert ("in this session's directory accessible" if who == "alice" else "in the session's directory there accessible") in said
            assert not any(one in said for one in raw), "one trouble, and not three files"
        assert world.store.authority()["state"] == "active" and "handoff-started" not in str([e.body for e in world.store.history(limit=20)])
    finally:
        folder.chmod(0o700) if trouble == "shut" else away.rename(folder)
    assert world.run("bob", "standby", "sync") == 0 and world.run("alice", "handoff", "bob") == 0
    assert {one: (world.bob.dir / "files" / one).read_bytes() for one in raw} == raw


@pytest.mark.parametrize("lost", [0, 1, 2, 3])
def test_what_stays_behind_is_said_before_anybody_says_yes(world, capsys, lost):
    """The files that the host itself has lost: a handoff goes ahead without them, and that stood nowhere but in `sync` on the other machine.
    ALL THREE AT ONCE is more likely a disk that is away, with an empty folder in its place, and is said so on both sides."""
    world.standby()
    for one in [_shared(world, f"f{n}", b"f" * 50) for n in range(3)][:lost]:
        (world.host_dir / "files" / one).unlink()
    capsys.readouterr()
    assert world.run("bob", "standby", "sync") == 0
    assert ("all shared files of this session are gone from the host at once: is its disk" in capsys.readouterr().out) == (lost == 3)
    assert world.run("alice", "handoff", "bob") == 0
    said = " ".join(capsys.readouterr().out.split())
    before, after = said[:said.index("the session is frozen")], said[said.index("the session is frozen"):]
    assert ("will not be there" in before) == bool(lost) == ("did not come along" in after)
    assert ("all 3 shared files of this session are gone from this host at once: is its disk where it should be?" in before) == (lost == 3)
    assert not lost or f"{lost} shared file{'' if lost == 1 else 's'} will not be there: this host no longer has {'it' if lost == 1 else 'them'}, or not whole" in before
    assert not lost or "as of its last sync. If nobody took" in before and "do not hand over yet: look at the folder `files`" in before


def test_who_fetches_a_file_that_the_host_cannot_read_is_told_so(world):
    """«500 Internal Server Error», where the folder or the file is not the hub's to read. It is not gone, and nothing is marked: readable again, it is fetched."""
    if os.geteuid() == 0:
        pytest.skip("whoever runs this reads a file of any mode")
    one = _shared(world, "one", b"one" * 50)
    folder = world.host_dir / "files"
    for path, shut in ((folder, 0o600), (folder / one, 0)):
        mode = path.stat().st_mode & 0o777
        path.chmod(shut)
        try:
            r = world.ask("cal", "GET", f"/files/{one}/content")
            assert r.status_code == 503 and "the host has this file and cannot read it (Permission denied)" in r.json()["detail"]
        finally:
            path.chmod(mode)
        assert world.ask("cal", "GET", f"/files/{one}/content").content == b"one" * 50
    away = folder.rename(folder.with_name("away"))
    r = world.ask("cal", "GET", f"/files/{one}/content")
    assert r.status_code == 503 and "its folder of files is not there" in r.json()["detail"]
    away.rename(folder)
    assert world.ask("cal", "GET", f"/files/{one}/content").content == b"one" * 50


def test_a_handoff_begun_as_another_was_given_up_has_its_own_time(world, monkeypatch):
    """THE WAITER OF THE FIRST LOOKS ONCE A SECOND, and by «frozen» alone it took the second for its own: that one was cut short by as long as the first had
    lasted, after 1.6 s of its 9 in the trial that showed it. By its number it ends with its own."""
    monkeypatch.setattr(handoff, "LONGEST", 4.0)
    world.standby(serve=False)
    _freeze(world, monkeypatch)
    time.sleep(3.2)
    world.store.move_authority("thaw")                          # given up, by whatever it may be
    _freeze(world, monkeypatch)                                 # at once: the first waiter has not looked since
    began = time.monotonic()
    while world.store.authority()["state"] == "frozen":
        assert time.monotonic() - began < 20
        time.sleep(0.05)
    assert time.monotonic() - began > 3.5, "on the clock of the one before"
    assert world.run("bob", "standby", "sync") == 0             # and the hub goes on


def _until_it_says(world, word):
    until = time.monotonic() + 20
    while word not in (log := (world.here / "serve.log").read_text() if (world.here / "serve.log").exists() else ""):
        assert time.monotonic() < until, log[-800:]
        time.sleep(0.1)


def _says_it_lacks(world, state, missing, by=None, signature=None, lost=0):
    doc = {"session": "s_test", "snapshot": state.snapshot, "missing": missing, "lost": lost, "claim": CLAIM}
    by = by or standby.Keys(world.here).signing()[0]
    return world.ask("bob", "GET", "/handoff/finish", snapshot=state.snapshot, missing=missing, lost=lost, claim=CLAIM,
                     signature=succession.sign(by, "holds", doc) if signature is None else signature).json()["detail"]["code"]


def test_a_handoff_is_given_up_over_a_damaged_file_by_the_hosts_own_measure(world, monkeypatch):
    """THE STANDBY'S WORD HAS A NUMBER AND NO NAMES, and a hundred gigabytes may be kept here. The host reads nothing for it, the first time or the hundredth:
    it knows from what it sent. And nobody else can say it: unsigned, or signed with another key, it ends nothing."""
    world.standby(serve=False)
    ids = [_shared(world, f"f{n}", f"f{n}".encode() * 50) for n in range(3)]
    files = world.host_dir / "files"
    _freeze(world, monkeypatch)
    state = standby.one_round(world.bob).state
    assert state.owed == [] and {_says_it_lacks(world, state, n) for n in (1, 3, 9)} == {"not_the_last_round"}, "one that lies gains nothing"
    assert world.store.authority()["state"] == "frozen"
    (files / ids[1]).write_bytes(b"x" * (files / ids[1]).stat().st_size)
    (world.here / "files" / ids[1]).unlink()                    # the standby has to ask for it, and is sent what is here
    state = standby.one_round(world.bob).state
    assert state.owed == [ids[1]]
    for one in files.iterdir():
        one.unlink()                                            # whatever is said from here on, it is said without a look at a file
    assert _says_it_lacks(world, state, 1, by=succession.new_signing_key()[0]) == "bad_signature" == _says_it_lacks(world, state, 1, signature="")
    assert world.store.authority()["state"] == "frozen" and world.app.state.handoff_damaged == {}
    assert _says_it_lacks(world, state, 1) == "file_damaged" and world.store.authority()["state"] == "active"
    assert world.app.state.handoff_damaged == {ids[1]: ("wrong_bytes", "")}
    assert _says_it_lacks(world, state, 1) == "not_frozen", "once"


def test_a_file_cut_short_at_the_host_as_it_is_sent_is_in_nobodys_yes(world, monkeypatch):
    """Of another size than on record. Cut short WHILE IT IS SENT it is still owed, and the standby tries again; the next list has it as lost, and nobody had said
    yes to that: given up. Approved with the count, the session goes on without it."""
    world.standby(serve=False)
    short = _shared(world, "short", b"short" * 50)
    _freeze(world, monkeypatch)
    with monkeypatch.context() as now:
        def cut(self, snapshot, file_id, part, ask=standby.HubSource.file_part):
            (world.host_dir / "files" / short).write_bytes(b"short")
            return ask(self, snapshot, file_id, part)
        now.setattr(standby.HubSource, "file_part", cut)
        with pytest.raises(ReplicaError, match="not_the_last_round"):
            takeover.attempt(world.bob, CHOSEN)
    assert world.store.authority()["state"] == "frozen"
    with pytest.raises(ReplicaError, match="1 more shared file is gone from this host, or not whole"):
        takeover.attempt(world.bob, CHOSEN)
    assert world.store.authority()["state"] == "active"
    _freeze(world, monkeypatch)
    assert takeover.attempt(world.bob, CHOSEN) is True
    assert world.store.authority()["state"] == "relinquished" and not (world.bob.dir / "files" / short).exists()


@pytest.mark.parametrize("before, after", [(0, 3), (1, 1), (2, 0)])
def test_a_handoff_leaves_no_more_behind_than_the_person_said_yes_to(world, capsys, before, after):
    """WHAT WENT SINCE THE STANDBY'S LAST SYNC WAS IN NO COUNT. Three good files, shared after it, stayed behind an empty folder: every command ended with 0, not a word
    of files, and this host had «3 lost» on record as it gave the session away (2026-12-29). Now it is given up, and the next one asks with the true count."""
    world.standby()
    folder = world.host_dir / "files"

    def lose(n):
        ids = [_shared(world, f"f{k}", b"f" * 50) for k in range(n)]
        for one in ids:
            (folder / one).unlink()
        return ids
    gone = lose(before)
    assert world.run("bob", "standby", "sync") == 0
    gone += lose(after)
    here = _shared(world, "here", b"here" * 50)
    capsys.readouterr()
    began = time.monotonic()
    if after:
        assert world.run("alice", "handoff", "bob") == 1 and time.monotonic() - began < 60
        said = " ".join(capsys.readouterr().err.split())
        assert f"since the standby's last sync {after} more shared file{' is' if after == 1 else 's are'} gone from this host" in said
        assert world.store.authority()["state"] == "active" and world.say("cal", "after") is not None
        ended = [e for e in world.store.history(limit=20) if e.kind == "system" and (e.body or {}).get("event") == "handoff-abandoned"]
        assert len(ended) == 1 and "nobody had said yes" in ended[0].text and not any(one in ended[0].text for one in gone)
        assert "gone_since" not in world.ask("cal", "GET", "/handoff").json()
    # THE NEXT ONE KNOWS: the last round told the host. And whoever says yes in the window reads it there, also where the command is silent.
    windows = len(world.hello.windows)
    assert world.run("alice", "handoff", "bob", "--json") == 0
    assert json.loads(capsys.readouterr().out)["files_left_behind"] == before + after
    [window] = world.hello.windows[windows:]
    assert f"{before + after} shared file{'' if before + after == 1 else 's'} will not be there" in window["review_text"]
    # KNOWN AND LEFT: the new host's list goes on with what did not come. Its record stays as it is, for the way back (the test below).
    listed = {f["id"] for f in world.ask("cal", "GET", "/files", base=world.new).json()["files"]}
    assert listed == {here, *gone}
    assert {world.ask("cal", "GET", f"/files/{one}/content", base=world.new).status_code for one in gone} <= {410}
    assert world.ask("cal", "GET", f"/files/{here}/content", base=world.new).content == b"here" * 50


def test_a_session_that_comes_back_to_where_its_files_lie_has_them_again(world):
    """THE WAY TO REPAIR IT DELETED THEM. A disk was away as the session went, and its files stayed behind, approved with their count. The new host then had them as
    ended; that record came back with the session, and the first `collab file list` unlinked the bytes, the last good ones there were (2026-12-29).
    The standby here is that former host: its old session file, which may go, and the file whole in its folder."""
    world.standby()
    good = b"good" * 50
    one = _shared(world, "good", good)
    (world.bob.dir / "files").mkdir(mode=0o700, exist_ok=True)
    (world.host_dir / "files" / one).rename(world.bob.dir / "files" / one)
    old, before = sqlite3.connect(world.host_dir / "hub.db"), sqlite3.connect(world.bob.dir / "hub.db")
    old.backup(before)
    old.close()
    before.execute("UPDATE authority SET state='relinquished'")
    before.commit()
    before.close()
    assert world.run("bob", "standby", "sync") == 0 and world.run("alice", "handoff", "bob") == 0
    for _ in range(2):                                          # each look at the list sweeps the folder
        assert [(f["id"], f["state"]) for f in world.ask("cal", "GET", "/files", base=world.new).json()["files"]] == [(one, "available")]
    r = world.ask("cal", "GET", f"/files/{one}/content", base=world.new)
    assert r.status_code == 200 and r.content == good == (world.bob.dir / "files" / one).read_bytes()


def test_a_standby_that_says_too_many_are_gone_ends_no_handoff(world, monkeypatch):
    """Its word alone is not enough: this host's own list has none as gone, and the session is given away as approved."""
    world.standby(serve=False)
    _shared(world, "here", b"here" * 50)
    _freeze(world, monkeypatch)
    state = standby.one_round(world.bob).state
    doc = {"session": "s_test", "snapshot": state.snapshot, "missing": 0, "lost": 9, "claim": CLAIM}
    r = world.ask("bob", "GET", "/handoff/finish", snapshot=state.snapshot, missing=0, lost=9, claim=CLAIM,
                  signature=succession.sign(standby.Keys(world.here).signing()[0], "holds", doc))
    assert r.status_code == 200 and world.store.authority()["state"] == "relinquished"


def test_the_count_after_a_handoff_is_what_truly_stayed(world, capsys):
    """Two were gone as the person said yes, and one of them was back on the host's disk by the last round: it comes along."""
    world.standby()
    back, gone = (_shared(world, name, name.encode() * 50) for name in ("back", "gone"))
    files = world.host_dir / "files"
    (files / gone).unlink()
    (files / back).rename(world.host_dir / "away")
    assert world.run("bob", "standby", "sync") == 0
    (world.host_dir / "away").rename(files / back)
    windows = len(world.hello.windows)
    capsys.readouterr()
    assert world.run("alice", "handoff", "bob", "--json") == 0
    assert "2 shared files will not be there" in world.hello.windows[windows]["review_text"]
    assert json.loads(capsys.readouterr().out)["files_left_behind"] == 1
    assert (world.bob.dir / "files" / back).read_bytes() == b"back" * 50


def test_the_count_that_was_approved_is_the_one_that_holds(world, monkeypatch):
    """More of them between the question and the start: asked again."""
    monkeypatch.setattr(standby_main, "ask", lambda *a, **k: "")
    world.standby(serve=False)
    _publish(world)
    gone = _shared(world, "gone", b"gone" * 50)
    prepared = world.ask("alice", "POST", "/handoff/prepare", {"participant": world.ids["bob"]}).json()
    assert prepared["files_left_behind"] == 0 and prepared["files_that_will_not_be_there"] == "none"
    (world.host_dir / "files" / gone).unlink()
    assert world.run("bob", "standby", "sync") == 0
    body = {"participant": world.ids["bob"], "approval_request_id": prepared["request_id"], "receipt": "r" * 43,
            "members_who_will_need_a_fresh_link": prepared["members_who_will_need_a_fresh_link"], "files_left_behind": 0, "all_of": 0}
    for wrong, code in (({}, "files_changed"), ({"files_left_behind": -1}, "missing_field"), ({"all_of": "3"}, "missing_field")):
        r = world.ask("alice", "POST", "/handoff/start", {**body, **wrong})
        assert r.json()["detail"]["code"] == code and world.store.authority()["state"] == "active"


@pytest.mark.parametrize("missing, said", [(1, "lacks 1 shared file this host has"), (2, "lacks 2 shared files this host has")])
def test_one_file_that_the_standby_lacks_is_said_as_one(world, capsys, missing, said):
    world.standby()
    world.app.state.replica_enrolment._doc["held"]["missing"] = missing
    capsys.readouterr()
    assert world.run("alice", "handoff", "bob") == 1
    assert said in " ".join(capsys.readouterr().err.split())


def test_every_refusal_of_a_handoff_says_what_to_do_next(world, capsys):
    import re
    src = (Path(__file__).parent.parent / "src/collab/server/handoff.py").read_text()
    codes = set(re.findall(r'Refused\(\s*\d+, "([a-z_]+)"', src))
    known = set(handoff_cli.NEXT) | set(standby_cli.NEXT)
    # What a person never meets: the command sends whole bodies, and the standby's own step has no person at it.
    never = {"missing_field", "bad_request", "granted_to_another", "not_frozen", "not_the_last_round", "file_damaged", "files_gone", "bad_signature"}
    assert len(codes) > 10 and codes - known - never - {"no_approval_surface"} == set()
    assert world.run("alice", "handoff", "bob") == 1
    assert "collab standby approve NAME" in capsys.readouterr().err
