"""After a handoff no member runs out of questions, and none waits for ever for an answer.

Once a session has moved, a member sends no token before its host has proved itself, and asks `/identity` for that. The hub answered sixty of those a minute for one
address, whoever asked. In a rehearsal of eight at work (2.5.0, 2026-12-27) their listeners used that up in the minute after a handoff: `collab send` of the new
host itself was refused, with «the saved address did not say which session it answers for», which was not so, and the message is in nobody's log.
"""
from __future__ import annotations

import asyncio
import hashlib
import http.server
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

import collab
from collab import protocol, routes, succession
from collab.client import host_term, light_http
from collab.client.hub_client import HubClient, SessionUnproven
from collab.compatibility import ASKED_TOO_OFTEN, SESSION_UNPROVEN, HostProof, check_host
from collab.config import SessionProfile
from collab.server import identity_limit
from test_a_planned_handoff_loses_nothing import V1, _until, no_real_prompt, world  # noqa: F401 – two are fixtures

SRC = str(Path(collab.__file__).resolve().parents[1])
MEMBERS = [(f"p_{n}", f"{n:064x}") for n in range(12)]
NAMES = [succession.who(hashed) for _, hashed in MEMBERS]


# --- the hub's count ----------------------------------------------------------------------------------

def _ask(questions, address, name="", times=1) -> list[int]:
    async def all_of_them():
        return [await questions.wait(address, name) for _ in range(times)]
    return asyncio.run(all_of_them())


def _answered(waits) -> int:
    return waits.count(0)


def test_a_stranger_takes_nothing_from_a_member_and_has_the_sixty_it_had():
    questions = identity_limit.Questions(lambda: MEMBERS)
    flood = _ask(questions, "10.0.0.1", times=500)
    assert _answered(flood) == 60 and all(1 <= w <= 60 for w in flood[60:])
    assert _answered(_ask(questions, "10.0.0.1", NAMES[0], 70)) == 60, "a member at the stranger's own address"
    assert _answered(_ask(questions, "10.0.0.2", times=70)) == 60, "and a stranger elsewhere"


def test_a_copied_name_takes_nothing_from_its_member_elsewhere():
    """A former host and whoever listened on plain http has it. Counted by the member alone, it would have shut that member out from anywhere."""
    questions = identity_limit.Questions(lambda: MEMBERS)
    assert _answered(_ask(questions, "6.6.6.6", NAMES[0], 1000)) == 60
    assert _answered(_ask(questions, "10.0.0.1", NAMES[0], 60)) == 60


def test_one_address_with_many_copied_names_has_a_ceiling_and_takes_nothing_elsewhere():
    questions = identity_limit.Questions(lambda: MEMBERS)
    assert sum(_answered(_ask(questions, "6.6.6.6", name, 200)) for name in NAMES) == identity_limit.ALL_OF_ONE_ADDRESS < 60 * len(NAMES)
    assert _answered(_ask(questions, "10.0.0.1", NAMES[-1], 20)) == 20


def test_made_up_names_are_no_way_round_and_cost_a_read_a_second():
    """Each could have been one that joined just now, and each is asked of the database only once a second in all. Measured: 20,000 of them in 0.04 s of processor time."""
    reads = []
    questions = identity_limit.Questions(lambda: reads.append(1) or MEMBERS)
    began, spent = time.monotonic(), time.process_time()

    async def flood():
        return [await questions.wait("6.6.6.6", f"{n:064x}") for n in range(20_000)]
    waits = asyncio.run(flood())
    spent, lasted = time.process_time() - spent, time.monotonic() - began
    print(f"\n20,000 made-up names: {spent:.2f} s of processor time, {len(reads)} reads")
    assert _answered(waits) == 60 and len(reads) <= lasted + 1 and spent < 5
    assert _answered(_ask(questions, "6.6.6.6", "x" * 100_000, 5)) == 0 and len(reads) <= time.monotonic() - began + 1


def test_a_member_that_joined_just_now_is_known_within_a_second(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(identity_limit.time, "monotonic", lambda: clock[0])
    here = MEMBERS[:1]
    questions = identity_limit.Questions(lambda: here)
    _ask(questions, "a", NAMES[0])
    here = MEMBERS[:2]
    assert _answered(_ask(questions, "a", NAMES[1], 100)) == 60, "counted with the address, as somebody unknown"
    clock[0] += identity_limit.READ_AGAIN
    assert _answered(_ask(questions, "a", NAMES[1], 100)) == 60, "and now for itself"


# --- what a member does with «too often» -----------------------------------------------------------------

class Hub:
    """`/identity` refused as often as it is told to, `/health` always answered, by the host's own answers otherwise."""

    def __init__(self, refusals: int, retry_after: str = "") -> None:
        self.key, self.asked, me = succession.new_signing_key(), [], self
        self.refusals, self.retry_after = refusals, retry_after

        class Answers(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                where, _, query = self.path.partition("?")
                doc, status = {"status": "ok", "session_id": "s_1"}, 200
                if where.endswith("/compatibility"):
                    doc = {"protocol_major": 2, "version": collab.__version__, "minimum_version": "2.0.0"}
                elif where.endswith("/identity"):
                    me.asked.append(time.monotonic())
                    if len(me.asked) <= me.refusals:
                        doc, status = {"detail": "too many identity checks, slow down"}, 429
                    else:
                        doc = {"session_id": "s_1", "term": 2, **succession.answer(
                            dict(p.split("=") for p in query.split("&")), session="s_1", term=2, key=me.key)}
                raw = json.dumps(doc).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                if status == 429 and me.retry_after:
                    self.send_header("Retry-After", me.retry_after)
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answers)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def hub(request):
    one = Hub(*request.param)
    yield one
    one.close()


@pytest.fixture(params=["HubClient", "check_host", "light_http"])
def check(request, tmp_path):
    """A member that knows term `known` of this hub has it prove itself, by each of the three that ask."""
    def run(hub, known=2):
        p = SessionProfile(session_id="s_1", url=hub.url, name="cal", host_name="bob", token="t", home=str(tmp_path / "home"))
        p.save(make_current=False)
        host_term.remember(p.dir, succession.Term(known, hub.key[1]))
        if request.param == "HubClient":
            with HubClient(p.url, p.token, session="s_1", state_dir=p.dir) as client:
                client.check_host()
                return client.served_by
        if request.param == "light_http":
            return light_http.check(p)

        async def ask():
            async with httpx.AsyncClient() as client:
                return await check_host(client, p.url, "s_1", host_term.known(p.dir), token=p.token)
        return asyncio.run(ask())
    return run


@pytest.mark.parametrize("hub", [(1, "1"), (2, "1"), (1, "")], indirect=True, ids=["told when", "twice", "by a hub that does not say when"])
def test_a_member_asks_again_and_is_answered(hub, check):
    assert check(hub) == 2 and len(hub.asked) == hub.refusals + 1
    gaps = [b - a for a, b in zip(hub.asked, hub.asked[1:])]
    assert min(gaps) >= (1 if hub.retry_after else 3) - 0.05, "sooner than it was told"


@pytest.mark.parametrize("hub, asked, most", [((99, "1"), 3, 6), ((99, "40"), 1, 2), ((99, "13"), 2, 16)], indirect=["hub"],
                         ids=["always", "longer than it has", "nearly all it has"])
def test_none_waits_for_ever_and_the_reason_is_the_true_one(hub, check, asked, most):
    """Whatever a hub says of when: at most three questions, and never past the 15 s that the check has."""
    began = time.monotonic()
    with pytest.raises(RuntimeError) as refused:
        check(hub)
    lasted = time.monotonic() - began
    assert lasted < most and len(hub.asked) == asked, lasted
    assert ASKED_TOO_OFTEN in str(refused.value) and "nothing was sent" in str(refused.value) and SESSION_UNPROVEN not in str(refused.value)


@pytest.mark.parametrize("named, seconds", [("0", 1), ("7", 7), ("", 3), ("-5", 3), ("9" * 400, 3), ("²", 3), ("1.5", 3), ("Wed, 21 Oct 2026 07:28:00 GMT", 3)])
def test_what_a_hub_says_of_when_is_a_small_number_or_nothing(named, seconds):
    """It is somebody else's word: never no wait at all, and never an error over it."""
    proof = HostProof("s_1", succession.Term(2, succession.new_signing_key()[1]), "t")
    assert not proof.take(429, None, named) and proof.take(200, {"session_id": "s_1"})
    assert proof.ask_again_in(0, 14.0) == proof.ask_again_in(1, 14.0) == seconds
    assert proof.ask_again_in(2, 14.0) == 0 == proof.ask_again_in(0, seconds + 0.5)


@pytest.mark.parametrize("hub", [(99, "1")], indirect=True, ids=[""])
def test_in_a_session_that_never_moved_nobody_waits(hub, check):
    """`/health` settles it there, as it did: a wait would have been new, and for nothing."""
    began = time.monotonic()
    check(hub, known=1)
    assert len(hub.asked) == 1 and time.monotonic() - began < 1


# --- the whole of it ----------------------------------------------------------------------------------------

def _join(world, name, home):  # noqa: F811
    """One more member, as `World` makes its own."""
    world.tokens[name] = f"{name}-token"
    world.ids[name] = world.store.add_participant(name, world.tokens[name], meta={"orchestration": 1}).id
    world.profiles[name] = p = SessionProfile(session_id="s_test", url=world.old, name=name, host_name="alice", token=world.tokens[name],
                                              home=str(home), participant_id=world.ids[name], is_host=False)
    p.save(make_current=False)
    return p


def _env(p, own):
    own.mkdir(exist_ok=True)
    (own / "config.json").write_text(json.dumps({"worker_auto_start": False, "proxy": "off"}))
    return {"PATH": "/usr/bin:/bin", "HOME": str(own), "LANG": "C.UTF-8", "PYTHONPATH": SRC, "COLLAB_HOME": p.home, "COLLAB_CONFIG": str(own / "config.json"),
            "COLLAB_NO_WORKER": "1", "COLLAB_NO_TUNNEL": "1", "COLLAB_STATE_DIR": str(own / "state"), "COLLAB_PEERS_DIR": str(own / "peers")}


@pytest.mark.parametrize("many", [8, 12])
def test_after_a_handoff_every_listener_follows_and_every_message_arrives(world, tmp_path, many):  # noqa: F811
    """Real listeners at one address, a real new host, and a message of each member every five seconds through the first minute, each by a client of its own as a
    command makes one. With the count of 2.5.0 the logs say «SessionUnproven» and messages are missing, in both sizes."""
    people = [f"m{n}" for n in range(many)]
    for name in people:
        _join(world, name, tmp_path / f"home-{name}")
    world.standby()
    listeners = {}
    try:
        for name in people:
            p = world.profiles[name]
            with (tmp_path / f"{name}.out").open("w") as out:
                listeners[name] = subprocess.Popen([sys.executable, "-m", "collab.daemon_main", "s_test"], env=_env(p, tmp_path / f"os-{name}"), cwd=tmp_path,
                                                   stdout=out, stderr=out, stdin=subprocess.DEVNULL, start_new_session=True)
        for name in people:
            _until(lambda: world.ids[name] in world.app.state.can_check_a_host, 60)
            _until(lambda: routes.load(world.profiles[name]).get("standby_url") == world.new, 60)
        assert world.run("alice", "handoff", "bob") == 0
        handed = time.monotonic()
        for name in people:
            _until(lambda: host_term.known(world.profiles[name].dir) == 2, 60)
        refused, sent = [], 0
        while time.monotonic() - handed < 60:
            for name in people:
                p = world.profiles[name]
                try:
                    with HubClient(world.new, p.token, session="s_test", state_dir=p.dir) as client:
                        client.send(protocol.Envelope(kind="chat", sender=name, room="general", text=f"line {sent} of {name}"))
                    sent += 1
                except RuntimeError as exc:
                    refused.append(f"{time.monotonic() - handed:.0f} s: {name}: {exc}")
            time.sleep(5)
        assert all(one.poll() is None for one in listeners.values())
    finally:
        for one in listeners.values():
            one.terminate()
        for one in listeners.values():
            try:
                one.wait(20)
            except subprocess.TimeoutExpired:
                one.kill()
                one.wait()
    unproven = [line for name in people for line in (world.profiles[name].dir / "daemon.log").read_text().splitlines()
                if "unproven" in line.lower() or "too often" in line]
    print(f"\n{many} listeners: {sent} sent, {len(refused)} refused, {len(unproven)} lines of a host not proved")
    assert not refused and not unproven, (refused[:3], unproven[:3])
    there = world.ask("bob", "GET", "/health", base=world.new).json()["seq"]
    assert there >= sent


def test_a_member_whose_name_somebody_uses_up_at_its_own_address_is_told_the_truth(world, tmp_path):  # noqa: F811
    """The one thing that is left to somebody at the same address who has the member's name. `collab send` ends with another code than 0, says that nothing was sent, and why."""
    world.standby()
    world.member_knows_the_way()
    assert world.run("alice", "handoff", "bob") == 0
    cal = world.cal
    cal.url = world.new
    cal.save(make_current=True)
    with world.client(cal) as client:
        client.snapshot()
    assert host_term.known(cal.dir) == 2
    name = succession.who(hashlib.sha256(cal.token.encode()).hexdigest())
    codes = [httpx.get(f"{world.new}{V1}/identity?who={name}").status_code for _ in range(70)]
    assert codes.count(200) >= 50 and codes[-1] == 429
    before = world.ask("bob", "GET", "/health", base=world.new).json()["seq"]
    done = subprocess.run([sys.executable, "-m", "collab.cli", "send", "is anybody there"], env=_env(cal, tmp_path / "os-cal"), cwd=tmp_path,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode != 0 and ASKED_TOO_OFTEN in done.stdout + done.stderr, done.stdout + done.stderr
    assert world.ask("bob", "GET", "/health", base=world.new).json()["seq"] == before
    # AND NOBODY ELSE IS TOUCHED, at the same address.
    assert world.say("bob", "still here", base=world.new)
    with HubClient(world.new, world.tokens["alice"], session="s_test", state_dir=world.profiles["alice"].dir) as other:
        assert other.snapshot()
    with pytest.raises(SessionUnproven):
        world.client(cal).snapshot()
