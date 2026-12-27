"""A standby is enrolled by a gesture, and everybody is told (H6.2) – who may hold a copy.

The hub's real routes over loopback HTTP, a software key in place of the host's
Hello, and the standby's real client code. Both machines are one machine here:
only their ids differ. The copy itself is held by
test_a_replica_holds_every_acknowledged_write.py.
"""

from __future__ import annotations

import base64
import json
import socket
import sqlite3
import threading
import time
import tracemalloc
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from collab import succession
from collab.client import standby
from collab.protocol import KIND_CHAT, Envelope
from collab.server import authority, replica, replica_routes
from collab.server.policy import DEFAULT_SESSION_POLICY
from collab.server.replica import ReplicaError
from stand_in import hang_up
from test_approval_store import proof, signer, spki  # noqa: F401

V1 = "/ext/collab/v1"
CANARY = "the merger is on friday"


def _h(token):
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0", "Authorization": f"Bearer {token}"}


class World:
    def __init__(self, live, key, tmp_path):
        self.base, self.store, self.app, self.key = live["base"], live["store"], live["app"], key
        self.store.set_policy("shared", set_by="test")
        self.tokens = {"alice": live["host_token"]}
        self.ids = {"alice": self.store.participant_for_token(live["host_token"]).id}
        with self.store.edit_meta(self.ids["alice"]) as meta:
            meta["machine_id"] = "m_00000000000000aa"
        for name, machine in (("bob", "m_00000000000000bb"), ("cal", "m_00000000000000cc")):
            self.tokens[name] = f"{name}-token"
            self.ids[name] = self.store.add_participant(name, self.tokens[name], meta={
                "machine_id": machine, "orchestration": 1}).id
        self.clock = [time.time()]
        self.app.state.approvals.clock = lambda: self.clock[0]
        self.profile = SimpleNamespace(url=self.base, token=self.tokens["bob"], session_id="s_test",
                                       dir=tmp_path / "bobs machine", participant_id=self.ids["bob"])
        self.keys = standby.Keys(self.profile.dir / "standby")

    def ask(self, who, method, path, body=None, **params):
        return httpx.request(method, self.base + V1 + path, headers=_h(self.tokens[who]), json=body,
                             params=params or None, timeout=30)

    def ok(self, who, method, path, body=None, **params):
        r = self.ask(who, method, path, body, **params)
        assert r.status_code == 200, r.text
        return r.json()

    def say(self, text, room="general"):
        return self.store.append(Envelope(kind=KIND_CHAT, sender="alice", sender_id=self.ids["alice"],
                                          room=room, text=text)).seq

    def host_enrols_a_key(self):
        begin = self.ok("alice", "POST", "/approval/enrol/begin", {"method": "hello"})
        self.ok("alice", "POST", "/approval/enrol/finish", {
            "challenge_id": begin["challenge_id"], "credential_id": "hello.key", "algorithm": -257,
            "public_key_spki": spki(self.key), "proof": proof(self.key, begin)})
        self.clock[0] += 601

    def gesture(self, request_id):
        c = self.ok("alice", "POST", f"/approval/requests/{request_id}/challenge", {"credential_id": "hello.key"})
        return self.ok("alice", "POST", f"/approval/requests/{request_id}/approve", {
            "challenge_id": c["challenge_id"], "credential_id": "hello.key",
            "proof": proof(self.key, c)})["receipt"]

    def offer(self, who="bob", public=None, signing=None):
        return self.ask(who, "POST", "/replica/offer", {"public": public or self.keys.mine()[1],
                                                              "signing": signing or self.keys.signing()[1]})

    def approved(self, who="bob"):
        """(the body that enrols `who`), with the host's gesture made."""
        prepared = self.ok("alice", "POST", "/replica/prepare", {"participant": self.ids[who]})
        return {"participant": self.ids[who], "approval_request_id": prepared["request_id"],
                "receipt": self.gesture(prepared["request_id"])}

    def enrol(self):
        assert self.offer().status_code == 200
        self.host_enrols_a_key()
        return self.ok("alice", "POST", "/replica/enrol", self.approved())

    def told(self):
        with self.store._lock:
            rows = [json.loads(r[0]) for r in self.store._db.execute(
                "SELECT payload FROM events WHERE kind='system' ORDER BY seq")]
        return [r for r in rows if str((r.get("body") or {}).get("event", "")).startswith("standby-")]

    def status(self, who="cal"):
        return self.ok(who, "GET", "/replica")

    def policy(self, **changed):
        self.store.set_policy("shared", set_by="test", body={"policy": {**DEFAULT_SESSION_POLICY, **changed}})


@pytest.fixture()
def world(live_server, signer, tmp_path):  # noqa: F811
    return World(live_server, signer, tmp_path)


def _refused(response, status, code):
    assert (response.status_code, response.json()["detail"]["code"]) == (status, code), response.text


# --- who may hold a copy -------------------------------------------------------------------------

def test_a_standby_is_approved_told_to_everybody_and_then_holds_the_session(world):
    world.store.add_room("secret", "alice", private=True, creator_id=world.ids["alice"])
    world.say(CANARY, room="secret")
    assert world.offer().json()["fingerprint"] == replica.fingerprint(
        world.keys.mine()[1], world.keys.signing()[1])
    world.host_enrols_a_key()
    prepared = world.ok("alice", "POST", "/replica/prepare", {"participant": world.ids["bob"]})
    assert prepared["standby_key"] == world.keys.mine()[1] and prepared["machine"] == "m_00000000000000bb"
    assert "private rooms" in prepared["the_copy_contains"][0]
    review = world.ok("alice", "GET", f"/approval/requests/{prepared['request_id']}/review")["review"]
    assert review["payload"]["the_copy_contains"] == prepared["the_copy_contains"], "read before the gesture"
    assert world.told() == [] and world.status()["standby"] is None
    body = {"participant": world.ids["bob"], "approval_request_id": prepared["request_id"],
            "receipt": world.gesture(prepared["request_id"])}
    assert world.ok("alice", "POST", "/replica/enrol", body)["state"] == "enrolled"
    (said,) = world.told()
    assert said["body"]["participant"] == world.ids["bob"] and "private rooms" in said["text"]
    assert world.status()["standby"]["state"] == "empty"

    done = standby.one_round(world.profile)
    assert done.state.ready and done.fetched > 0
    copy = sqlite3.connect(world.profile.dir / "standby" / "replica.db")
    assert authority.read(copy)["state"] == "standby"
    assert CANARY in str(copy.execute("SELECT payload FROM events WHERE room='secret'").fetchone())
    copy.close()
    assert world.status()["standby"]["state"] == "ready"
    world.say("one more")
    seen = world.status()["standby"]
    assert (seen["state"], seen["behind"]) == ("behind", 1)
    assert standby.one_round(world.profile).fetched < done.fetched + 3
    assert world.status()["standby"]["state"] == "ready"


@pytest.mark.parametrize("who", ["bob", "cal"])
def test_a_token_enrols_nobody_and_neither_does_a_flag(world, who):
    world.offer()
    body = {"participant": world.ids["bob"], "approval_request_id": "ar_x", "receipt": "r" * 43,
            "human": True}
    _refused(world.ask(who, "POST", "/replica/prepare", body), 403, "human_required")
    _refused(world.ask(who, "POST", "/replica/enrol", body), 403, "human_required")
    _refused(world.ask("alice", "POST", "/replica/prepare", body), 409, "no_approval_surface")
    assert world.ask("alice", "POST", "/replica/enrol", body).status_code in (403, 404, 409)
    assert world.status()["standby"] is None and world.told() == []


@pytest.mark.parametrize("other", ["public", "signing"])
def test_a_gesture_covers_one_machine_and_its_two_keys(world, other):
    """The signing key is what would speak as the session's host one day: put in
    after the gesture, it would hand the session to whoever put it there."""
    world.offer()
    world.host_enrols_a_key()
    body = world.approved()
    # The same participant offers another key after the host has approved.
    world.offer(**{other: replica.new_key()[1]})
    assert world.ask("alice", "POST", "/replica/enrol", body).status_code == 403
    assert world.ask("alice", "POST", "/replica/enrol", {**body, "participant": world.ids["cal"]}
                     ).status_code == 404
    assert world.status()["standby"] is None and world.told() == []
    world.offer()
    world.ok("alice", "POST", "/replica/enrol", world.approved())
    _refused(world.ask("alice", "POST", "/replica/prepare", {"participant": world.ids["bob"]}), 409,
             "standby_exists")


def test_what_is_no_second_machine_is_no_standby(world):
    _refused(world.ask("alice", "POST", "/replica/offer", {
        "public": world.keys.mine()[1], "signing": world.keys.signing()[1]}), 409, "host_is_no_standby")
    for machine in ("m_00000000000000aa", ""):
        with world.store.edit_meta(world.ids["bob"]) as meta:
            meta["machine_id"] = machine
        _refused(world.offer(), 409, "not_another_machine")
    for bad in ("", "short", "!" * 44, 7, None):
        for keys in ({"public": bad, "signing": world.keys.signing()[1]},
                     {"public": world.keys.mine()[1], "signing": bad}, {"public": world.keys.mine()[1]}):
            _refused(world.ask("cal", "POST", "/replica/offer", keys), 400, "bad_key")


def test_offers_are_bounded_and_end(world, monkeypatch):
    monkeypatch.setattr(replica_routes, "MAX_OFFERS", 1)
    assert world.offer().status_code == 200 and world.offer().status_code == 200, "its own, again"
    _refused(world.offer("cal"), 429, "offers_full")
    monkeypatch.setattr(replica_routes, "OFFER_SECONDS", -1.0)
    _refused(world.ask("alice", "POST", "/replica/prepare", {"participant": world.ids["bob"]}), 404, "no_offer")
    assert world.status("alice")["offers"] == []


# --- who is sent it --------------------------------------------------------------------------------

def _fetches(world, who):
    snapshot = getattr(world, "snapshot", "x" * 64)
    return [world.ask(who, "GET", "/replica/manifest"),
            world.ask(who, "GET", "/replica/blocks", snapshot=snapshot, n="0"),
            world.ask(who, "GET", "/replica/file", snapshot=snapshot, id="f_1", part=0),
            world.ask(who, "GET", "/replica/held", snapshot=snapshot, missing=0)]


def test_nobody_else_is_sent_a_byte_the_host_included(world):
    world.enrol()
    done = standby.one_round(world.profile)
    world.snapshot = done.state.snapshot
    for who in ("alice", "cal"):
        for answer in _fetches(world, who):
            _refused(answer, 403, "not_the_standby")
    assert world.ask("bob", "GET", "/replica/blocks", snapshot=world.snapshot, n="0").status_code == 200
    # Members see that there is one; keys and offers are for those concerned.
    assert "host_key" not in world.status("cal") and "offers" not in world.status("cal")
    assert world.status("bob")["host_key"] and "private" not in json.dumps(world.status("bob")).replace(
        "private rooms", "")


@pytest.mark.parametrize("by", ["alice", "bob", "revoked"])
def test_a_removed_standby_is_sent_nothing_more_and_everybody_is_told(world, by):
    world.enrol()
    world.snapshot = standby.one_round(world.profile).state.snapshot
    _refused(world.ask("cal", "POST", "/replica/remove"), 404, "no_standby")
    if by == "revoked":
        world.store.revoke(world.ids["bob"])
        assert all(a.status_code == 401 for a in _fetches(world, "bob"))
        assert world.status()["standby"]["state"] == "removed"
        return
    assert world.ok(by, "POST", "/replica/remove")["state"] == "removed"
    for answer in _fetches(world, "bob"):
        _refused(answer, 403, "not_the_standby")
    assert [t["body"]["event"] for t in world.told()] == ["standby-enrolled", "standby-removed"]
    assert "still there" in world.told()[1]["text"], "it does not promise what it cannot do"
    assert not (Path(world.store.path).parent / "replica" / "snapshot.db").exists()
    with pytest.raises(ReplicaError):
        standby.one_round(world.profile)


def test_with_private_rooms_kept_home_no_block_leaves_at_all(world):
    world.enrol()
    world.policy(replicate_private_rooms=False)
    for answer in _fetches(world, "bob"):
        _refused(answer, 409, "private_rooms_not_replicated")
    seen = world.status()["standby"]
    assert seen["state"] == "excluded" and "private rooms" in seen["why"]
    with pytest.raises(ReplicaError) as refusal:
        standby.one_round(world.profile)
    assert refusal.value.code == "private_rooms_not_replicated"
    world.policy()
    assert standby.one_round(world.profile).state.ready
    # Turned off afterwards: nothing newer, and never «ready» again.
    world.policy(replicate_private_rooms=False)
    assert world.status()["standby"]["state"] == "excluded"


def test_a_frozen_host_still_hands_over_its_last_round(world):
    """Everything but GET is refused by then, and nothing was read before."""
    world.enrol()
    last = world.say("the last word")
    with world.store._lock:
        authority.freeze(world.store._db, "handoff")
        world.store._db.commit()
    assert world.ask("bob", "POST", "/replica/remove").status_code == 503
    done = standby.one_round(world.profile)
    assert done.state.ready and done.state.authority == "frozen" and done.state.seq >= last
    assert world.status()["standby"]["state"] == "ready"


@pytest.mark.parametrize("which", ["sealing", "signing"])
def test_a_host_that_answers_with_another_key_is_not_believed(world, which, monkeypatch):
    world.enrol()
    standby.one_round(world.profile)
    if which == "sealing":                      # another's, that the host's own key did not sign
        enrolment = world.app.state.replica_enrolment
        enrolment._doc["host"] = dict(zip(("private", "public"), replica.new_key()))
        monkeypatch.setattr(replica_routes, "sign", lambda *a: "x" * 88)
    else:
        (Path(world.store.path).parent / succession.FILE).unlink()
    with pytest.raises(ReplicaError) as refusal:
        standby.one_round(world.profile)
    assert refusal.value.code == "host_key_changed"


def test_a_host_that_lost_its_sealing_key_is_still_the_same_host(world):
    """R10H-3. Its file unreadable, it made another key, and after a new offer and a new gesture every sync was
    refused, with no command to clear that. The key that IS the host now vouches for the new one."""
    world.enrol()
    standby.one_round(world.profile)
    enrolment = world.app.state.replica_enrolment
    before = enrolment.host_key()[1]
    enrolment.path.write_text("")
    enrolment._doc = enrolment._load()
    assert enrolment.standby is None and enrolment.host_key()[1] != before
    world.offer()
    world.ok("alice", "POST", "/replica/enrol", world.approved())
    assert standby.one_round(world.profile).state.ready
    # Not on its own word: another program with the token would say another key too.
    host = succession.host_key(Path(world.store.path).parent)
    other, good = replica.new_key()[1], succession.sign(host[0], "sealing", {"session": "s_test", "key": before})
    for said, signature in ((other, ""), (other, good), (other, "x" * 88), (before, succession.sign(
            succession.new_signing_key()[0], "sealing", {"session": "s_test", "key": before}))):
        with pytest.raises(ReplicaError) as refusal:
            world.keys.hosts(said, host[1], signature, "s_test")
        assert refusal.value.code == "host_key_changed"


def test_a_removal_while_a_snapshot_is_taken_leaves_none_behind(world, monkeypatch):
    """R10H-9: it looked for the file a moment before it was there, and the session stayed on the disk twice."""
    world.enrol()
    here = Path(world.store.path).parent / "replica"
    real, taken = replica.Host._copy, threading.Event()

    def slow(self, making):
        taken.set()
        time.sleep(0.5)
        real(self, making)
    monkeypatch.setattr(replica.Host, "_copy", slow)
    out = []
    asking = threading.Thread(target=lambda: out.append(world.ask("bob", "GET", "/replica/manifest").status_code))
    asking.start()
    assert taken.wait(10)
    assert world.ok("alice", "POST", "/replica/remove")["state"] == "removed"
    asking.join(20)
    assert out == [403] and not list(here.glob("snapshot*"))


def test_no_signing_key_is_in_a_copy_or_an_answer(world):
    """The copy's holder could otherwise speak as the host it was copied from."""
    world.enrol()
    world.say("x")
    here = Path(world.store.path).parent
    private, public = succession.host_key(here)
    assert (here / succession.FILE).stat().st_mode & 0o077 == 0
    done = standby.one_round(world.profile)
    assert done.state.ready
    theirs = world.keys.signing()[0]
    secrets = [form for key in (private, theirs, world.keys.mine()[0],
                                world.app.state.replica_enrolment.host_key()[0])
               for form in (key.encode(), base64.b64decode(key), base64.b64decode(key).hex().encode())]
    copies = [p for p in (world.profile.dir / "standby").rglob("*") if p.is_file() and p.name != "key.json"]
    copies += [here / "replica" / "snapshot.db", here / "hub.db"]
    assert any(p.name == "replica.db" for p in copies)
    for path in copies:
        raw = path.read_bytes()
        assert not any(s in raw for s in secrets), path
    for who in ("alice", "bob", "cal"):
        said = json.dumps(world.status(who)).encode()
        assert not any(s in said for s in secrets)
    assert public in json.dumps(world.status("bob")), "its public half is for the standby"


def test_a_signing_key_that_cannot_be_read_is_never_replaced(tmp_path):
    """Members have pinned it: a new one in its place shuts every one of them out."""
    made = succession.host_key(tmp_path)
    assert succession.host_key(tmp_path) == made
    path = tmp_path / succession.FILE
    for bad in ("", "{", "[]", '{"private": "x"}', '{"private": "x", "public": "y"}'):
        path.write_text(bad)
        with pytest.raises(OSError):
            succession.host_key(tmp_path)
        assert path.read_text() == bad


def test_an_enrolment_survives_a_restart_and_one_that_cannot_be_read_is_nobodys(world):
    world.enrol()
    where = Path(world.store.path).parent / "replica"
    assert replica_routes.Enrolment(where).standby["participant"] == world.ids["bob"]
    assert (where / "standby.json").stat().st_mode & 0o077 == 0 and where.stat().st_mode & 0o077 == 0
    (where / "standby.json").write_text("{half")
    assert replica_routes.Enrolment(where).standby is None


def test_a_round_overtaken_by_a_newer_one_is_told_to_begin_again(world):
    world.enrol()
    first = world.ask("bob", "GET", "/replica/manifest")
    assert first.status_code == 200
    old = world.ok("bob", "GET", "/replica/manifest")  # the same content, a new round
    assert old["round"] != first.json()["round"]
    _refused(world.ask("bob", "GET", "/replica/blocks", snapshot="0" * 64, n="0"), 409, "snapshot_moved")
    for n in ("", "-1", "1e3", "999999", ",".join(["0"] * 65), "٣"):
        r = world.ask("bob", "GET", "/replica/blocks",
                      snapshot=world.app.state.replica_current().id, n=n)
        assert r.status_code == 400, (n, r.text)


def test_keeping_up_asks_for_a_snapshot_only_when_one_is_due(world, monkeypatch, capsys):
    """A snapshot is the host's whole file written again, whatever changed. The
    daemon asks every minute; an idle 543 MB session would have cost its host
    780 GB of writes a day."""
    asked, clock = [], [time.time()]
    real = standby.HubSource.manifest
    monkeypatch.setattr(standby.HubSource, "manifest", lambda self: asked.append(1) or real(self))
    statuses, real_status = [], standby._status
    monkeypatch.setattr(standby, "_status", lambda *a: statuses.append(1) or real_status(*a))

    def due():
        asked.clear()
        statuses.clear()
        done = standby.keep_up(world.profile, now=lambda: clock[0])
        assert bool(done) == bool(asked)
        return bool(done), len(statuses)
    fresh = SimpleNamespace(**{**vars(world.profile), "dir": world.profile.dir / "never offered"})
    assert standby.keep_up(fresh) is None and statuses == [] and not fresh.dir.exists()
    world.offer()
    assert due() == (False, 1), "offered, not approved"
    world.host_enrols_a_key()
    world.ok("alice", "POST", "/replica/enrol", world.approved())
    assert due() == (True, 2), "nothing held yet"
    clock[0] = time.time()
    world.say("news")
    assert due() == (False, 0), "too soon, and the host is not even asked"
    clock[0] += standby.LEAST_GAP + 1
    assert due() == (True, 2), "behind"
    clock[0] = time.time() + standby.LEAST_GAP + 1
    wall, cpu = time.monotonic(), time.thread_time()
    assert due() == (False, 1), "nothing new"
    print(f"\nat rest: {time.monotonic() - wall:.3f} s wall, {time.thread_time() - cpu:.3f} s CPU")
    assert time.thread_time() - cpu < 0.5
    clock[0] = time.time() + standby.REFRESH + 1
    assert due() == (True, 2), "rows change without an event"
    clock[0] = time.time() - 9999
    assert due() == (True, 2), "a clock put back does not stop it"
    clock[0] = time.time() + standby.LEAST_GAP + 1
    world.say("more")
    monkeypatch.setattr(standby, "DISK_RATE", 1)
    assert due() == (False, 0), "a large file waits longer"
    monkeypatch.setattr(standby, "DISK_RATE", 256 * 1024)
    world.policy(replicate_private_rooms=False)
    assert due() == (False, 1), "nothing would be sent"


# --- a hub that misbehaves ----------------------------------------------------------------------------

class Rogue:
    """Accepts, says which session it is, reads the request, and then does one thing for ever. With `asked`, it does that
    in the place of saying which session it is."""

    def __init__(self, first=b"", again=b"", pause=0.0, asked=False):
        self.server = socket.create_server(("127.0.0.1", 0))
        self.first, self.again, self.pause, self.asked = first, again, pause, asked
        self.sent, self.requests = 0, []
        self.stop = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        # EVERY CONNECTION. It took one, and that one was the question which session this is: the flood ended there at its
        # 256 KiB, the second try found nobody, and no answer to a request for the copy was ever larger than nothing.
        while not self.stop.is_set():
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _request(self, conn):
        head = b""
        while b"\r\n\r\n" not in head:
            if not (more := conn.recv(65536)):
                return ""
            head += more
        self.requests.append(path := head.split()[1].decode().partition("?")[0])
        return path

    def _one(self, conn):
        with conn:
            try:
                path = self._request(conn)
                if path.endswith("/health") and not self.asked:
                    said = b'{"session_id": "s_test"}'
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(said) + said)
                    path = self._request(conn)
                if not path:
                    return
                conn.sendall(self.first)
                while self.again and not self.stop.is_set():
                    conn.sendall(self.again)
                    self.sent += len(self.again)
                    if self.pause:
                        time.sleep(self.pause)
            except OSError:
                return
            self.stop.wait(30)

    @property
    def profile(self):
        return SimpleNamespace(url=f"http://127.0.0.1:{self.server.getsockname()[1]}", token="t",
                               session_id="s_test", dir=None)


OK = b"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\n\r\n"
#: What it says first, what it says for ever, the pause between; the time it is given, and how it ends.
ROGUES = {
    "silent": (b"", b"", 0.0, 1.5, "deadline"),
    "a flood": (OK, b"x" * 65536, 0.0, 20.0, "over 4100 KiB"),
    "an endless head": (b"HTTP/1.1 200 OK\r\n", b"X-A: " + b"y" * 1000 + b"\r\n", 0.0, 20.0, "headers are over 32 KiB"),
    "a line of head without an end": (b"HTTP/1.1 200 OK\r\nX-A: ", b"y" * 65536, 0.0, 20.0, "headers are over 32 KiB"),
    "one byte at a time": (OK, b"\0", 0.001, 1.5, "deadline"),
    "single bytes without a pause": (OK, b"\0", 0.0, 1.5, "")}


@pytest.mark.parametrize("asked", [False, True], ids=["for the copy", "which session it is"])
@pytest.mark.parametrize("rogue", ROGUES)
def test_a_hub_that_floods_or_says_nothing_costs_a_bounded_amount(rogue, asked):
    """IT NEVER FLOODED THE ANSWER THAT IS LARGE. The stand-in took one connection, on which the standby asks which session
    this is; that question has 256 KiB, and its second try found nobody for 5 s. So the host now says who it is, or
    misbehaves there, and what was asked and sent is held too. For the copy, 20 s allowed (2026-12-27, Python 3.13):

    | the host sends | wall | processor | resident, more |
    |---|---|---|---|
    | without an end | 0.03 s | 0.021 s | 6 MiB, of an answer of 4 |
    | head without an end, in lines or in one | 0.02 s | 0.012 s | 1 MiB |
    | single bytes without a pause, all 4.2 MB of them | 3.05 s | 0.43 s | 6 MiB |
    | a byte every millisecond | 20 s | 0.73 s | 1 MiB |

    WITH A MILLISECOND BETWEEN TWO SINGLE BYTES the figure is the reader's. Without one it was the host's speed: a read costs
    30 to 60 µs whatever it brings, here the bytes gathered between two reads (0.05 to 0.09 s in 1.5 s), and on GitHub's
    machines they seem not to have (1.0 to 1.47 s, against a limit of 1.0). What must not happen is a reader that is busy
    WHILE IT WAITS, and that one shows with a pause: a byte every second costs 0.3 % of a core, one every millisecond 3.4 %.
    The limit is a third of a core, ten times that. WITHOUT A PAUSE nothing is promised of the processor."""
    first, again, pause, seconds, ends = ROGUES[rogue]
    made = Rogue(first, again, pause, asked)
    floods = seconds > 10
    if floods:                                  # not `ru_maxrss`: this process has been larger than that before
        tracemalloc.start()
    began, cpu = time.monotonic(), time.thread_time()
    try:
        with pytest.raises(ReplicaError) as refused:
            standby.HubSource(made.profile, time.monotonic() + seconds).blocks("0" * 64, list(range(64)))
        wall, spent = time.monotonic() - began, time.thread_time() - cpu
        most = tracemalloc.get_traced_memory()[1] / 1024 ** 2 if floods else 0
    finally:
        if floods:
            tracemalloc.stop()
        made.stop.set()
        hang_up(made.server)
    asks = [path.rsplit("/", 1)[1] for path in made.requests]
    print(f"\n{rogue}: {wall:.2f} s wall, {spent:.3f} s CPU, {most:.0f} MiB at most, {made.sent / 1e6:.2f} MB sent, asked {asks}")
    assert set(asks) == {"health"} if asked else asks == ["health", "blocks"]
    assert asked or ends in str(refused.value)
    assert wall < (5.0 if floods else seconds + 1.5) and most < 16
    if rogue == "a flood":
        assert made.sent > (0 if asked else 4 * 10 ** 6), "it was a flood"
    if pause or floods:
        assert spent < (0.5 if pause else 1.0)
