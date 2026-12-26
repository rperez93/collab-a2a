"""A machine that hosted a session finds out whether it still does, before it publishes anything (H6.6).

Real hub processes (`collab.hub_main`) on loopback, with a stand-in `ngrok` that
only notes that it was started. The new host is a stand-in that can prove a
chain of grants, as in test_a_backup_route_expires_and_is_revocable.py.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from collab import routes, succession
from collab.client import host_term
from collab.config import SessionProfile
from collab.server import host_role
from collab.server.replica_routes import Enrolment
from collab.server.session import (HubConfig, InviteBusy, ResumeBusy, create_session, resume_session, rotate_invite,
                                   stop_session)
from collab.server.store import Store
from collab.server.tunnel import free_port
from test_a_former_host_is_sent_nothing import Host


class Machine:
    """The old host's: its session on disk, and hubs started on it as the daemon starts them."""

    def __init__(self, home, tools):
        self.cfg = create_session("alice", free_port())
        self.tools, self.started = tools, []
        SessionProfile(session_id=self.cfg.session_id, url=self.cfg.local_url, name="alice", host_name="alice",
                       token=self.cfg.host_token, is_host=True, home=self.cfg.home).save()
        self.key, self.next = succession.host_key(self.cfg.dir), succession.new_signing_key()
        self.new_host = None

    def store(self, *steps):
        store = Store(self.cfg.db_path)
        try:
            for step in steps:
                store.move_authority(*step)
            return store.authority()
        finally:
            store.close()

    def had_a_standby_at(self, url):
        kept = Enrolment(self.cfg.dir / "replica")
        kept.enrol("p_bob", {"public": "x", "signing": self.next[1], "machine": "m"}, time.time())
        assert kept.publish("p_bob", url, time.time() - 5)      # ended: it is still where to ask

    def moves_to_a_new_host(self, key=None, links=None):
        grant = {"v": 1, "session": self.cfg.session_id, "term": 2, "key": self.next[1], "at": 1}
        link = {"grant": grant, "signature": succession.sign(self.key[0], "grant", grant)}
        self.new_host = Host(term=2, key=key or self.next, links=[link] if links is None else links)
        self.new_host.identity_body["session_id"] = self.cfg.session_id
        self.had_a_standby_at(self.new_host.url)
        return self.new_host

    def start(self, seconds=20):
        """The process, once it serves or has ended."""
        env = {k: v for k, v in os.environ.items() if k != "COLLAB_NO_TUNNEL"}
        env.update(COLLAB_HOME=self.cfg.home, PATH=f"{self.tools}{os.pathsep}{env['PATH']}")
        p = subprocess.Popen([sys.executable, "-m", "collab.hub_main", self.cfg.session_id], env=env,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        self.started.append(p)
        until = time.monotonic() + seconds
        while p.poll() is None and self.now().ready_pid != p.pid and time.monotonic() < until:
            time.sleep(0.05)
        return p

    def now(self):
        return HubConfig.load(self.cfg.session_id, self.cfg.home)

    @property
    def tunnelled(self):
        return (self.tools / "started").exists()

    def ask(self, path):
        return httpx.get(f"{self.now().local_url}/ext/collab/v1{path}", timeout=10, headers={
            "Collab-Protocol-Major": "2", "Collab-Version": "2.5.0",
            "Authorization": f"Bearer {self.cfg.host_token}"})

    def close(self):
        for p in self.started:
            if p.poll() is None:
                p.terminate()
                p.wait(timeout=15)
        if self.new_host:
            self.new_host.close()


@pytest.fixture()
def machine(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    (tmp_path / "config.json").write_text(json.dumps({"proxy": "off"}))
    tools = tmp_path / "bin"
    tools.mkdir()
    ngrok = tools / "ngrok"
    ngrok.write_text(f"#!/bin/sh\ntouch {tools}/started\nexit 1\n")
    ngrok.chmod(0o755)
    m = Machine(tmp_path / "home", tools)
    yield m
    m.close()


HANDED = (("freeze", "handoff"), ("relinquish", "m_new"))


@pytest.mark.parametrize("file", ["relinquished", "a backup from before the handoff"])
def test_a_host_whose_session_moved_starts_nothing_and_becomes_a_member(machine, file):
    new = machine.moves_to_a_new_host()
    if file == "relinquished":
        machine.store(*HANDED)
    p = machine.start()
    assert p.wait(timeout=20) == 0
    assert machine.store()["state"] == "relinquished", "and the file says so from here on, whatever it said"
    now = machine.now()
    assert now.stopped["why"] == "handed_over" and not now.ready_pid and not machine.tunnelled
    profile = json.loads((machine.cfg.dir / "profile.json").read_text())
    assert (profile["is_host"], profile["url"]) == (False, new.url)
    assert profile["token"] == machine.cfg.host_token, "a member with the token it always had"
    assert new.leaked() == []
    with pytest.raises(host_role.HandedOver, match="handed to another host") as refusal:
        resume_session(machine.now(), free_port())
    assert isinstance(refusal.value, InviteBusy) and isinstance(refusal.value, ResumeBusy), \
        "both commands that meet it already print it and exit 1"


@pytest.mark.parametrize("who", ["nobody", "a liar", "another key"])
def test_a_host_goes_on_when_nobody_proves_the_session_moved(machine, who):
    """A standby that is switched off is the commonest silence there is."""
    if who == "nobody":
        machine.had_a_standby_at(f"http://127.0.0.1:{free_port()}")
    else:
        machine.moves_to_a_new_host(**({"links": []} if who == "a liar" else {"key": succession.new_signing_key()}))
    p = machine.start()
    assert p.poll() is None and machine.now().ready_pid == p.pid and machine.tunnelled
    assert machine.ask("/health").json()["authority"] == "active"


def test_a_session_without_a_standby_asks_nobody(machine, monkeypatch):
    monkeypatch.setattr(routes, "proved_at", lambda *a, **k: pytest.fail("asked"))
    assert host_role.look(machine.cfg) == host_role.Role("active")


@pytest.mark.parametrize("how", ["the hub starts", "a resume"])
def test_a_handoff_that_died_before_its_last_step_is_ended_and_said(machine, how):
    machine.store(("freeze", "handoff"))
    if how == "a resume":
        old = machine.cfg.invite
        assert resume_session(machine.now(), free_port()).invite != old
    else:
        assert machine.start().poll() is None
        assert machine.ask("/snapshot").status_code == 200
    assert machine.store()["state"] == "active" and machine.store()["term"] == 1
    db = sqlite3.connect(machine.cfg.db_path)
    said = [json.loads(r[0]) for r in db.execute("SELECT payload FROM events WHERE kind='system'")]
    db.close()
    assert [s["body"]["event"] for s in said if (s.get("body") or {}).get("event") == "handoff-abandoned"] == [
        "handoff-abandoned"]


def test_a_host_that_gave_the_session_away_unheard_comes_back_to_hand_over_the_grant(machine):
    """The new host may never have received it, and there is no other."""
    machine.had_a_standby_at(f"http://127.0.0.1:{free_port()}")
    machine.store(*HANDED)
    cfg = resume_session(machine.now(), free_port())
    assert cfg.invite == machine.cfg.invite, "a file that may not be written records no new link"
    p = machine.start()
    assert p.poll() is None
    assert machine.ask("/health").json()["authority"] == "relinquished"
    assert machine.ask("/snapshot").status_code == 200
    profile = SimpleNamespace(session_id=cfg.session_id)
    assert asyncio.run(routes.healthy(machine.now().local_url, profile.session_id, timeout=5)) is False, \
        "a daemon looks further instead of staying where nobody writes"
    with pytest.raises(host_role.HandedOver, match="no new link was made"):
        rotate_invite(machine.now())
    assert stop_session(machine.now()) is not None


def test_a_relinquished_hub_ends_once_the_new_host_serves(machine, monkeypatch):
    monkeypatch.setattr(host_role, "WATCH", 0.05)
    machine.had_a_standby_at(f"http://127.0.0.1:{free_port()}")
    store, ended = Store(machine.cfg.db_path), threading.Event()
    watch = host_role.Watch(machine.cfg, store, ended.set)
    watch.start()
    try:
        assert not ended.wait(0.4), "it holds the session"
        store.move_authority("freeze", "handoff")
        store.move_authority("relinquish", "m_new")
        assert not ended.wait(0.4), "and then nobody else has shown that it does"
        new = machine.moves_to_a_new_host()
        assert ended.wait(10)
        assert json.loads((machine.cfg.dir / "profile.json").read_text())["url"] == new.url
        watch.join(5)
        assert not watch.is_alive()
    finally:
        watch.quit.set()
        store.close()


@pytest.mark.parametrize("backup", ["active", "frozen"])
def test_a_restored_host_that_met_silence_goes_on_asking_and_then_lets_go_for_good(machine, backup):
    """R9-10, with a real hub. It was asked about once, at its start; both hosts then acknowledged writes for
    as long as they ran. And what it learnt is in the file: the next start does not depend on an answer."""
    if backup == "frozen":
        machine.store(("freeze", "handoff"))
    new = machine.moves_to_a_new_host()
    proves, new.key = new.key, None                     # it claims a term and proves nothing: as good as silent
    p = machine.start()
    say = lambda: httpx.post(f"{machine.now().local_url}/ext/collab/v1/messages", timeout=10,  # noqa: E731
                             json={"text": "x", "room": "general"}, headers={
        "Collab-Protocol-Major": "2", "Collab-Version": "2.5.0",
        "Authorization": f"Bearer {machine.cfg.host_token}"}).status_code
    assert p.poll() is None and say() == 200, "a host nobody contradicts goes on"
    new.key = proves
    began = time.monotonic()
    assert p.wait(timeout=60) == 0
    print(f"\nended {time.monotonic() - began:.0f} s after its successor could be heard")
    held = machine.store()
    assert (held["state"], held["term"], held["grant_target"]) == ("relinquished", 1, proves[1])
    assert machine.now().stopped["why"] == "handed_over"
    # The new one silent again, and somebody starts this one: it takes nothing more.
    new.key = None
    assert machine.start().poll() is None
    assert say() == 503 and machine.ask("/snapshot").status_code == 200


def test_a_file_that_was_replaced_lets_go_in_one_commit(machine, monkeypatch):
    """R9b-3. As two, a death between them left it `frozen`, and a start that met silence thawed that."""
    seen, store = [], Store(machine.cfg.db_path)
    store._db.set_trace_callback(lambda sql: seen.append(sql) if sql.strip().upper().startswith("COMMIT") else None)
    host_role.give_up(store, host_role.Role("active", "http://new", succession.Term(2, machine.next[1])))
    store._db.set_trace_callback(None)
    held = store.authority()
    store.close()
    assert len(seen) == 1 and (held["state"], held["grant_target"], held["grant"]) == (
        "relinquished", machine.next[1], "")
    assert host_role.settle(machine.now()).state == "relinquished"


def test_how_often_a_host_asks_depends_on_what_it_heard(machine, monkeypatch):
    """A standby that says it is waiting is asked twelve times an hour, and silence four times a minute."""
    monkeypatch.setattr(host_role, "WATCH", 0.02)
    monkeypatch.setattr(host_role, "UNSURE", 0.1)
    monkeypatch.setattr(host_role, "WAITING", 30.0)
    machine.had_a_standby_at(f"http://127.0.0.1:{free_port()}")
    asked, heard = [], [False]
    monkeypatch.setattr(host_role, "successor", lambda cfg, term: asked.append(time.monotonic()) or ("", 0))
    monkeypatch.setattr(host_role, "still_waiting", lambda cfg: heard[0])
    store = Store(machine.cfg.db_path)
    watch = host_role.Watch(machine.cfg, store, lambda: pytest.fail("ended"))
    watch.start()
    try:
        time.sleep(1.0)
        assert 5 <= len(asked) <= 11
        heard[0] = True
        time.sleep(0.3)
        since = len(asked)
        time.sleep(0.7)
        assert len(asked) == since
    finally:
        watch.quit.set()
        watch.join(5)
        store.close()


def test_a_copy_is_never_started_as_the_session(machine):
    db = sqlite3.connect(machine.cfg.db_path)
    db.execute("UPDATE authority SET state='standby'")
    db.commit()
    db.close()
    assert machine.start().wait(timeout=20) == 0
    assert not machine.tunnelled
    with pytest.raises(host_role.HandedOver, match="a copy of a session"):
        resume_session(machine.now(), free_port())


def test_a_file_that_cannot_be_read_starts_no_hub(machine):
    """It may be one that was handed over: «cannot tell» is not «still mine»."""
    machine.cfg.db_path.write_bytes(b"not a database at all" * 500)
    for name in ("hub.db-wal", "hub.db-shm"):
        (machine.cfg.dir / name).unlink(missing_ok=True)
    assert machine.start().wait(timeout=20) == 1
    assert not machine.tunnelled
    with pytest.raises(host_role.Unreadable, match="cannot be read"):
        resume_session(machine.now(), free_port())


def test_the_daemon_of_a_host_that_handed_over_revives_no_hub(machine, monkeypatch):
    from collab.client import daemon as d
    from collab.server import session
    machine.moves_to_a_new_host()
    machine.start().wait(timeout=20)
    monkeypatch.setattr(session, "spawn_hub", lambda *a, **k: pytest.fail("revived"))
    daemon = d.Daemon.__new__(d.Daemon)
    daemon.profile = SessionProfile(session_id=machine.cfg.session_id, url="", name="alice", host_name="alice",
                                    token="t", is_host=True, home=machine.cfg.home)     # as it was in memory
    daemon._revive_hub_if_host()


def test_a_host_away_during_the_handoff_reaches_the_new_one_as_a_member(machine):
    """Its own routes and the key it knows are a member's: nothing special is needed."""
    new = machine.moves_to_a_new_host()
    machine.start().wait(timeout=20)
    profile = SessionProfile.load(machine.cfg.session_id)
    host_term.remember(profile.dir, succession.Term(1, machine.key[1]))
    routes.remember(profile, {"session_id": profile.session_id, "public_url": machine.cfg.local_url,
                              "local_url": machine.cfg.local_url, "standby_url": new.url,
                              "standby_until": int(time.time()) + 60}, original_url=machine.cfg.local_url)
    assert routes.for_resume(profile) == new.url


@pytest.mark.parametrize("record, published", [
    ({}, False), ({"no_tunnel": None}, False), ({"tunnel": "none", "public_url": ""}, False), ({"tunnel": "ngrok", "public_url": "https://x.example"}, True),
    ({"tunnel_error": "ERR_NGROK_108"}, True)])
def test_a_hub_that_is_brought_back_from_a_record_that_does_not_say_is_published_only_if_it_was(machine, record, published):
    """From before 2.2.0. Its host's listener starts it with nobody to ask, and the missing word read as «publish it»: a
    session hosted `--no-tunnel` went on the internet, and was on record as public from then on."""
    path = machine.cfg.dir / "hub.json"
    kept = {k: v for k, v in json.loads(path.read_text()).items() if k != "no_tunnel"}
    path.write_text(json.dumps({**kept, **record}))
    p = machine.start()
    assert p.poll() is None and machine.now().ready_pid == p.pid
    assert machine.tunnelled is published
    assert json.loads(path.read_text())["no_tunnel"] is not published
