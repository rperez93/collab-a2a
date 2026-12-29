"""`collab standby`: offer, approve, sync, status and remove, against a real hub (H6.2).

The hub's routes and the copy are held by their own tests; here, what a person
at each of the two machines is told and what the exit code says. The host's
gesture is the approval client's software Hello (`FakeHello`): the window, the
challenge and the proof are real, the finger is not.
"""

from __future__ import annotations

import argparse
import json
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from collab import cli, handoff_cli, standby_cli
from collab.client import approval as strong
from collab.client import standby
from collab.client.hub_client import HubClient
from collab.protocol import EXT_PREFIX, Envelope
from collab.server import replica
from collab.server.policy import DEFAULT_SESSION_POLICY
from collab.server.replica import ReplicaError
from this_version import OUR_HEADERS
from test_strong_approval_client import FakeHello, no_real_prompt  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parent.parent


def _parser():
    p = argparse.ArgumentParser()
    standby_cli.add_parser(p.add_subparsers(), lambda sub: sub.add_argument("--session"), standby_cli.run)
    return p


@pytest.fixture()
def world(live_server, monkeypatch, tmp_path):
    store, app = live_server["store"], live_server["app"]
    store.set_policy("shared", set_by="test")
    alice = store.participant_for_token(live_server["host_token"])
    tokens, ids = {"alice": live_server["host_token"]}, {"alice": alice.id}
    with store.edit_meta(alice.id) as meta:
        meta["machine_id"] = "m_00000000000000aa"
    for name, machine in (("bob", "m_00000000000000bb"), ("cal", "m_00000000000000cc")):
        tokens[name] = f"{name}-token"
        ids[name] = store.add_participant(name, tokens[name], meta={
            "machine_id": machine, "orchestration": 1}).id
    offset, hello = [-601], FakeHello()
    app.state.approvals.clock = lambda: int(time.time() + offset[0])
    monkeypatch.setattr(strong, "_hello", lambda: hello)
    monkeypatch.setattr(cli, "_client", lambda profile: HubClient(profile.url, profile.token))

    def profile(who):
        where = tmp_path / who
        where.mkdir(exist_ok=True)
        return SimpleNamespace(name=who, participant_id=ids[who], session_id="s_test", dir=where,
                               url=live_server["base"], token=tokens[who])

    def run(who, *argv):
        args = _parser().parse_args(["standby", *argv])
        return args.func(args, profile(who))

    def enrol_key():
        with HubClient(live_server["base"], tokens["alice"]) as hub:
            api = strong.ApprovalClient(hub)
            begun = api.enrol_begin("hello")
            api.enrol_finish(begun["challenge_id"], hello.enrol(
                strong.hello_key_name("s_test", alice.id), begun["challenge"]))
        offset[0] = 0
    return SimpleNamespace(run=run, store=store, app=app, ids=ids, hello=hello, enrol_key=enrol_key,
                           profile=profile, enrolment=app.state.replica_enrolment)


def _said(capsys) -> str:
    out = capsys.readouterr()
    return out.out + out.err


def _fingerprints(text):
    return re.findall(r"(?:[0-9a-f]{4} ){7}[0-9a-f]{4}", text)


def test_offer_approve_sync_status_remove(world, capsys):
    world.enrol_key()
    assert world.run("cal") == 0
    assert "only the host holds this session" in _said(capsys)
    assert world.run("bob", "offer") == 0
    offered = _said(capsys)
    assert "collab standby approve bob" in offered
    (key,) = _fingerprints(offered)
    assert world.run("alice", "status") == 0
    seen = _said(capsys)
    assert key in seen and "bob offers machine-" in seen
    assert world.run("cal", "status") == 0
    assert key not in _said(capsys), "offers are the host's to read"

    assert world.run("alice", "approve", "bob") == 0
    said = _said(capsys)
    shown, host_key = _fingerprints(said)
    assert shown == key, "the two people compare the same thing"
    assert "private rooms" in said and "everybody has been told" in said
    assert key in world.hello.windows[0]["review_text"], "and the window shows it too"

    world.store.add_room("secret", "alice", private=True, creator_id=world.ids["alice"])
    assert world.run("bob", "sync") == 0
    said = _said(capsys)
    assert _fingerprints(said) == [host_key] and "does not carry on from the copy" in said
    assert (world.profile("bob").dir / "standby" / "replica.db").exists()
    assert world.run("bob") == 0
    said = _said(capsys)
    assert "bob's machine keeps a copy: ready" in said and "on this machine: a copy up to event" in said

    assert world.run("bob", "remove") == 0
    said = _said(capsys)
    assert "replica.db" in said and "delete it yourself" in said
    assert world.run("bob") == 0
    said = _said(capsys)
    assert "no standby" in said and "on this machine: a copy" in said, "a removed copy is still a copy"


def test_every_verb_answers_in_json(world, capsys):
    world.enrol_key()

    def answer(who, *argv):
        code = world.run(who, *argv, "--json")
        out = capsys.readouterr()
        assert out.err == ""
        return code, json.loads(out.out)
    assert answer("bob", "offer")[1]["state"] == "offered"
    assert answer("alice", "status")[1]["offers"][0]["name"] == "bob"
    assert answer("alice", "approve", "bob")[1]["state"] == "enrolled"
    code, done = answer("bob", "sync")
    assert (code, done["state"]) == (0, "ready") and done["fetched_blocks"] > 0
    assert answer("bob", "status")[1]["here"]["seq"] == done["seq"]
    assert answer("alice", "remove")[1]["name"] == "bob"
    code, done = answer("bob", "sync")
    assert (code, done["state"], done["code"]) == (1, "refused", "not_the_standby")


@pytest.mark.parametrize("who, argv, code, next_", [
    ("alice", ("offer",), "host_is_no_standby", "on another machine"),
    ("alice", ("approve", "bob"), "no_offer", "collab standby offer"),
    ("alice", ("approve", "nobody"), "unknown_member", "collab standby status"),
    ("cal", ("approve", "bob"), "human_required", "collab standby approve NAME"),
    ("bob", ("remove",), "no_standby", "collab standby status"),
    ("bob", ("sync",), "not_the_standby", "collab standby offer"),
])
def test_a_refusal_says_what_to_do_next(world, capsys, who, argv, code, next_):
    assert world.run(who, *argv, "--json") == 1
    said = json.loads(capsys.readouterr().out)
    assert said["code"] == code and next_ in said["detail"], said
    assert world.hello.windows == []


def test_without_a_key_nothing_is_approved_and_nothing_is_asked_in_the_terminal(world, capsys, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("prompted on the terminal"))
    world.run("bob", "offer")
    assert world.run("alice", "approve", "bob") == 1
    assert "collab consent enrol" in _said(capsys)
    assert world.enrolment.standby is None and world.hello.windows == []


@pytest.mark.parametrize("choice", ["decline", "expired"])
def test_a_window_not_approved_is_exit_1_and_enrols_nobody(world, capsys, choice):
    world.enrol_key()
    world.run("bob", "offer")
    world.hello.choice = choice
    assert world.run("alice", "approve", "bob") == 1
    assert "no standby was enrolled" in _said(capsys)
    assert world.enrolment.standby is None


@pytest.mark.parametrize("lie", ["another member", "another key", "another signing key", "another digest"])
def test_a_review_that_is_not_what_was_asked_opens_no_window(world, capsys, monkeypatch, lie):
    """A hub, or something in front of it, that shows one key and has another
    approved: the fingerprint is the whole of what the two people compare."""
    import hashlib
    from collab.consent_hello import b64url
    world.enrol_key()
    world.run("bob", "offer")
    real_prepare, real_review = HubClient.standby, strong.ApprovalClient.review
    made = {}

    def review(self, request_id):
        answer = real_review(self, request_id)
        payload = answer["review"]["payload"]
        if lie == "another member":
            payload["participant"] = world.ids["cal"]
        elif lie == "another key":
            payload["standby_key"] = replica.new_key()[1]
        elif lie == "another signing key":
            payload["standby_signing_key"] = replica.new_key()[1]
        raw = json.dumps(answer["review"]).encode()
        answer["canonical_review"] = b64url(raw)
        made["digest"] = answer["digest"] = hashlib.sha256(raw).hexdigest()
        if lie != "another digest":
            made["prepared"]["approval_digest"] = made["digest"]
        return answer

    def prepare(self, step="", body=None):
        made["prepared"] = real_prepare(self, step, body)
        return made["prepared"]
    monkeypatch.setattr(strong.ApprovalClient, "review", review)
    monkeypatch.setattr(HubClient, "standby", prepare)
    assert world.run("alice", "approve", "bob") == 1
    assert "no standby was enrolled" in _said(capsys)
    assert world.hello.windows == [] and world.enrolment.standby is None


def test_a_second_offer_from_the_standby_sends_nothing(world, capsys):
    world.enrol_key()
    world.run("bob", "offer")
    world.run("alice", "approve", "bob")
    _said(capsys)
    for who, next_ in (("bob", "collab standby sync"), ("cal", "collab standby remove")):
        assert world.run(who, "offer") == 1
        assert next_ in _said(capsys)
    assert world.enrolment.offers(time.time()) == {}


def test_private_rooms_kept_home_is_said_with_the_way_out(world, capsys):
    world.enrol_key()
    world.run("bob", "offer")
    world.run("alice", "approve", "bob")
    world.store.set_policy("shared", set_by="test", body={
        "policy": {**DEFAULT_SESSION_POLICY, "replicate_private_rooms": False}})
    _said(capsys)
    assert world.run("bob", "sync") == 1
    assert "replicate_private_rooms" in _said(capsys)
    assert world.run("cal", "status") == 0
    assert "excluded" in _said(capsys)


def test_every_way_a_copy_is_refused_has_a_next_step():
    """Read from the source, so a code added there is missing here at once."""
    codes = set()
    for name in ("server/replica.py", "client/standby.py"):
        codes |= set(re.findall(r'ReplicaError\("([a-z_]+)"', (ROOT / "src/collab" / name).read_text()))
    assert len(codes) > 12
    assert codes - set(standby_cli.NEXT) == set()


def test_a_sync_beside_another_round_says_try_again_and_so_do_four_more_refusals(world, capsys, monkeypatch):
    """The listener had begun a round in that moment. With status 1 and «nothing to do» a run of a day took it for a failure and ended; with 0 a script would go on
    to a handoff without the copy. 75 is what a script is told for «the same line works the next time»."""
    beside = "another round is bringing this copy up to date – wait for it, then run `collab standby sync` again: it asks only for what is still missing"
    world.enrol_key()
    assert world.run("bob", "offer") == 0 and world.run("alice", "approve", "bob") == 0
    capsys.readouterr()
    with standby.Replica(world.profile("bob").dir / "standby", "s_test").alone():
        assert world.run("bob", "sync") == 75
        assert beside in " ".join(_said(capsys).split())
        assert world.run("bob", "sync", "--json") == 75
        assert json.loads(capsys.readouterr().out) == {"state": "refused", "code": "round_running", "detail": beside}
    assert world.run("bob", "sync") == 0                       # the same line, later
    capsys.readouterr()
    later = {"round_running", "too_slow", "snapshot_moved", "busy", "rate_limited"}
    assert later < set(standby_cli.NEXT)
    for code in sorted(standby_cli.NEXT):
        def refused(profile, code=code):
            raise ReplicaError(code, "no")
        monkeypatch.setattr(standby_cli, "_sync", refused)
        for more in ((), ("--json",)):
            assert world.run("bob", "sync", *more) == (75 if code in later else 1), code
    # AND FROM SYNC ALONE: a handoff has the same way to refuse, and hands on nothing of this.
    assert standby_cli.answered(lambda: standby_cli._sync(None), world.profile("bob"), True, {}) == 1

    def beside_another(profile):
        raise ReplicaError("round_running", "no")
    monkeypatch.setattr(standby_cli, "_sync", beside_another)
    assert standby_cli.answered(lambda: standby_cli._sync(None), world.profile("bob"), True, {}) == 1


@pytest.mark.parametrize("code", ["too_slow", "snapshot_moved", "busy", "rate_limited"])
def test_after_a_75_the_same_line_works_later(world, capsys, monkeypatch, code):
    """WHAT 75 PROMISES, met for real and not by its name: the refusal comes from the clock or from the hub, and the same line then brings the copy."""
    from collab.server import auth
    from collab.server.replica import Host

    def a_list(token):
        return httpx.get(f"{world.profile('bob').url}{EXT_PREFIX}/replica/manifest", timeout=20, headers={**OUR_HEADERS, "Authorization": f"Bearer {token}"})
    world.enrol_key()
    assert world.run("bob", "offer") == 0 and world.run("alice", "approve", "bob") == 0
    capsys.readouterr()
    with monkeypatch.context() as now:
        if code == "too_slow":
            real = standby.one_round
            now.setattr(standby, "one_round", lambda profile: real(profile, seconds=0.0))
            now.setattr(standby, "_status", lambda profile, seconds, status=standby._status: status(profile, 30.0))
        elif code == "snapshot_moved":                          # the host makes another between the list and the first block
            def moved(self, snapshot, wanted, ask=standby.HubSource.blocks):
                world.store.append(Envelope(kind="chat", sender="alice", room="general", text="meanwhile"))
                assert a_list(self.profile.token).status_code == 200
                return ask(self, snapshot, wanted)
            now.setattr(standby.HubSource, "blocks", moved)
        elif code == "busy":                                    # a snapshot is being taken
            def taking(self, *args, take=Host.take):
                assert self._busy.acquire(blocking=False)
                try:
                    return take(self, *args)
                finally:
                    self._busy.release()
            now.setattr(Host, "take", taking)
        else:                                                   # the thirteenth in a minute
            for _ in range(12):
                assert a_list("bob-token").status_code == 200
        assert world.run("bob", "sync", "--json") == 75
        assert json.loads(capsys.readouterr().out)["code"] == code
    if code == "rate_limited":                                  # a minute on, by the hub's clock
        monkeypatch.setattr(auth, "time", SimpleNamespace(**{**vars(time), "time": lambda real=time.time: real() + 61}))
    assert world.run("bob", "sync", "--json") == 0
    done = json.loads(capsys.readouterr().out)
    assert done["state"] == "ready" and done["seq"] == world.store.max_seq()


def test_a_file_that_is_not_in_the_copy_is_lost_or_to_come_or_damaged(world, capsys, monkeypatch):
    """THREE THINGS THAT WERE ONE WORD, «missing – run it again», and status 0. Lost by the host: no round brings it, and a script that waits for it waits for
    ever. Gone while it was copied: the next round settles it. Damaged at the host: the host refuses a handoff for as long as it keeps the file, and said
    only «run sync again», which said the same."""
    def share(name):
        up = httpx.post(f"{world.profile('cal').url}{EXT_PREFIX}/files", files={"file": (name, name.encode() * 50)}, timeout=20, headers={
            **OUR_HEADERS, "Authorization": "Bearer cal-token"}).json()
        return up["file"]["id"] if "file" in up else up["id"]

    def sync(status):
        assert world.run("bob", "sync") == status
        said = " ".join(_said(capsys).split())
        assert world.run("bob", "sync", "--json") == status
        return said, json.loads(capsys.readouterr().out)
    world.enrol_key()
    assert world.run("bob", "offer") == 0 and world.run("alice", "approve", "bob") == 0
    capsys.readouterr()
    files = Path(world.store.path).parent / "files"
    lost, going, hurt = share("lost"), share("going"), share("hurt")
    (files / lost).unlink()
    said, done = sync(0)
    assert f"1 shared file is not in it, because the host no longer has it, or not whole; no round brings it: {lost} " in said and "again" not in said.split("the host's key")[0]
    assert done["lost_files"] == [lost]
    assert (done["state"], done["missing_files"], done["owed_files"], done["damaged_files"]) == ("incomplete", 1, 0, [])

    with monkeypatch.context() as now:
        def gone(self, snapshot, file_id, part, ask=standby.HubSource.file_part):
            (files / going).unlink(missing_ok=True)
            return ask(self, snapshot, file_id, part)
        now.setattr(standby.HubSource, "file_part", gone)
        for path in (world.profile("bob").dir / "standby" / "files").iterdir():
            path.unlink()
        assert world.run("bob", "sync") == 75
        assert "1 shared file that the host has is not in it yet – run `collab standby sync` again" in " ".join(_said(capsys).split())
    said, done = sync(0)
    assert done["lost_files"] == sorted([lost, going]) and f"2 shared files are not in it, because the host no longer has them, or not whole; no round brings them: {', '.join(done['lost_files'])}" in said

    (files / hurt).write_bytes(b"x" * (files / hurt).stat().st_size)
    (world.profile("bob").dir / "standby" / "files" / hurt).unlink()
    said, done = sync(1)
    assert f"the host's own copy of a shared file is damaged: {hurt}." in said and f"`collab file rm {hurt}`, and shares it again; then `collab standby sync` again" in said
    assert "not in it yet" not in said
    # AND THE HANDOFF, which knows how many the copy lacks and not why, promises no more than `sync` says: of one to come, that it is brought.
    assert "it brings a file that is still to come, and names one that is damaged or cannot be read here" in handoff_cli.NEXT["copy_incomplete"]
    assert (done["missing_files"], done["owed_files"], done["damaged_files"], done["lost_files"]) == (3, 1, [hurt], sorted([lost, going]))
    assert done["damaged_why"] == {hurt: {"kind": "wrong_bytes", "why": ""}}
    with HubClient(world.profile("alice").url, world.profile("alice").token) as hub:
        assert hub.delete_file(hurt)["state"] == "withdrawn"    # the way out that it names, by the host
        assert hub.standby()["standby"]["state"] == "incomplete", "and so the last step is part of it"
        assert sync(0)[1]["owed_files"] == 0 and hub.standby()["standby"]["state"] == "ready"

    changed = share("changed")                                  # of another size at the host: still to come, and then named as one it no longer has whole
    (files / changed).write_bytes(b"x")
    said, done = sync(0)
    assert changed in done["lost_files"] and changed in said


def test_two_rounds_at_once_are_one_round(tmp_path):
    """The daemon's round and a person's `sync` fill the same receiving file.
    Together, the slower went on writing into the file the other had already
    checked and renamed – the replica itself."""
    inside, go = threading.Event(), threading.Event()

    class Slow:
        def manifest(self):
            inside.set()
            go.wait(10)
            raise ReplicaError("unreachable", "the first one's own end")
    ends = []

    def first():
        with pytest.raises(ReplicaError) as refusal:
            round_(standby.Replica(tmp_path / "standby", "s"), Slow())
        ends.append(refusal.value.code)

    def round_(copy, source):
        private, public = replica.new_key()
        return copy.round(source, private=private, host_public=public, live=tmp_path / "none",
                          deadline=time.monotonic() + 30)
    running = threading.Thread(target=first)
    running.start()
    assert inside.wait(10)
    second = standby.Replica(tmp_path / "standby", "s")
    with pytest.raises(ReplicaError) as refusal:
        round_(second, None)
    assert refusal.value.code == "round_running"
    go.set()
    running.join(10)
    assert ends == ["unreachable"]
    # Nothing is left behind that would refuse the next one.
    with pytest.raises(ReplicaError) as refusal:
        round_(second, Slow())
    assert refusal.value.code == "unreachable"


@pytest.mark.parametrize("state, why, behind, says", [
    ("behind", "7 events since its copy", 7, 1), ("incomplete", "1 shared file is missing", 7, 1), ("incomplete", "1 shared file is missing", 0, 0),
    ("incomplete", "2 shared files are missing", 1, 1)])
def test_how_far_behind_the_copy_is_is_said_whatever_else_is_wrong_with_it(capsys, state, why, behind, says):
    """One file that the host has lost keeps a copy «incomplete» for good, and that word took the place of how far it had
    fallen behind: neither that nor anything else said it. And when it was last brought up is said in each case."""
    from collab import standby_cli
    standby_cli._print("status", {"standby": {"name": "bob", "state": state, "why": why, "behind": behind, "copied_at": 1_800_020_000.0}},
                       print, print)
    said = capsys.readouterr().out
    words = "\n  1 event since its copy\n" if behind == 1 else f"{behind} events since its copy"
    assert said.count(words) == says == said.count("since its copy") and "last copied 2027-01-15" in said, said


def test_one_event_and_one_file_are_said_as_one_by_the_hub_too(world, capsys):
    """«behind – 1 events since its copy» was the hub's own word, which every command and panel passes on."""
    world.enrol_key()
    assert world.run("bob", "offer") == 0 and world.run("alice", "approve", "bob") == 0 and world.run("bob", "sync") == 0
    capsys.readouterr()
    held = world.enrolment._doc["held"]
    for behind, missing, said in ((1, 0, "behind – 1 event since its copy"), (2, 0, "behind – 2 events since its copy"),
                                  (1, 1, "incomplete – 1 shared file is missing\n"), (1, 2, "incomplete – 2 shared files are missing\n")):
        world.enrolment._doc["held"] = {**held, "seq": world.store.max_seq() - behind, "missing": missing}
        assert world.run("cal", "status") == 0
        out = _said(capsys)
        assert said in out and out.count("since its copy") == 1, out
