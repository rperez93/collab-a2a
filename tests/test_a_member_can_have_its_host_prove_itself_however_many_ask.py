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
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

import collab
from collab import compatibility, protocol, routes, succession
from collab.client import host_term, light_http
from collab.client.hub_client import HubClient, SessionUnproven
from collab.compatibility import ASKED_TOO_OFTEN, SESSION_UNPROVEN, HostProof, check_host
from collab.config import SessionProfile
from collab.server import identity_limit
from test_a_planned_handoff_loses_nothing import V1, _until, no_real_prompt, world  # noqa: F401 – two are fixtures

SRC = str(Path(collab.__file__).resolve().parents[1])
MEMBERS = [(f"p_{n}", f"{n:064x}") for n in range(12)]
NAMES = [succession.who(hashed) for _, hashed in MEMBERS]
EACH, ALL = identity_limit.EACH, identity_limit.ALL_OF_ONE_ADDRESS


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
    assert _answered(_ask(questions, "10.0.0.1", NAMES[0], EACH + 10)) == EACH, "a member at the stranger's own address"
    assert _answered(_ask(questions, "10.0.0.2", times=70)) == 60, "and a stranger elsewhere"


def test_a_copied_name_takes_nothing_from_its_member_elsewhere():
    """A former host and whoever listened on plain http has it. Counted by the member alone, it would have shut that member out from anywhere."""
    questions = identity_limit.Questions(lambda: MEMBERS)
    assert _answered(_ask(questions, "6.6.6.6", NAMES[0], EACH + 1000)) == EACH
    assert _answered(_ask(questions, "10.0.0.1", NAMES[0], EACH)) == EACH


def test_one_address_with_many_copied_names_has_a_ceiling_and_takes_nothing_elsewhere():
    questions = identity_limit.Questions(lambda: MEMBERS)
    assert sum(_answered(_ask(questions, "6.6.6.6", name, EACH + 100)) for name in NAMES) == ALL < EACH * len(NAMES)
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
    assert _answered(_ask(questions, "a", NAMES[1], EACH + 40)) == 60, "counted with the address, as somebody unknown"
    clock[0] += identity_limit.READ_AGAIN
    assert _answered(_ask(questions, "a", NAMES[1], EACH + 40)) == EACH, "and now for itself"


def test_where_the_numbers_stop():
    """By what was counted, 2026-12-27. A listener asks twenty times in the minute after a handoff and five in any other. A command asks once, at a plain address of the network in any
    minute: twelve agents on one computer, each with a command every two seconds, were 352 in a minute there and none was refused; one agent that runs one after the other
    comes to some 200, and at sixty it was refused 24 of 70."""
    many = [(f"p_{n}", f"{n:064x}") for n in range(320)]
    names = [succession.who(hashed) for _, hashed in many]

    def served(members, each):
        questions = identity_limit.Questions(lambda: many)
        return sum(_answered(_ask(questions, "10.0.0.1", name, each)) == each for name in names[:members])
    assert served(12, 5 + 30) == 12 and served(48, 30) == 48, "four times the commands of the twelve"
    assert served(1, 5 + 200) == 1
    assert [served(n, 20) for n in (75, 76)] == [75, 75] and [served(n, 5) for n in (300, 301)] == [300, 300]


@pytest.mark.parametrize("peer, said, counted", [
    ("203.0.113.9", "1.1.1.{n}", "203.0.113.9"),             # a stranger that reaches the hub itself, and names another address each time
    ("127.0.0.1", "1.1.1.{n}, 198.51.100.7", "198.51.100.7"),  # through a tunnel's program here, which adds the address it was reached from
    ("127.0.0.1", "", "127.0.0.1"),                          # somebody on this computer
])
def test_a_stranger_does_not_choose_the_address_it_is_counted_by(session, peer, said, counted):
    """The hub's own wrapping, as `hub_main` serves it. Only from this computer is a forwarded address believed, and of a list the last one that is not this
    computer's. WHAT IS LEFT: a program ON this computer can say any address, as it always could."""
    from collab.server.connections import Crowd, behind_a_proxy, limit
    seen = []

    async def noted(scope, receive, send):
        if scope["type"] == "http":
            seen.append(scope["client"][0])
        await session["app"](scope, receive, send)

    async def ask():
        hub = httpx.ASGITransport(app=behind_a_proxy(noted, Crowd(limit())), client=(peer, 4000))
        async with httpx.AsyncClient(transport=hub, base_url="http://hub") as client:
            return [(await client.get(f"{V1}/identity", headers={"X-Forwarded-For": said.format(n=n)} if said else {})).status_code for n in range(70)]
    codes = asyncio.run(ask())
    assert set(seen) == {counted} and codes.count(200) == 60 and codes[60:] == [429] * 10


def test_the_shared_proxy_passes_on_who_came_and_not_what_they_say_of_it():
    from starlette.datastructures import Headers

    from collab.proxy import forward_headers
    came = Headers(raw=[(b"x-forwarded-for", b"1.1.1.1"), (b"accept", b"*/*"), (b"x-forwarded-for", b"2.2.2.2")])
    out = forward_headers(came, "198.51.100.7", "https")
    assert [v for k, v in out.items() if k.lower() == "x-forwarded-for"] == ["198.51.100.7"], "a second one beside ours would be the stranger's word"


def test_those_who_come_while_the_names_are_read_wait_for_that_read():
    """Twelve at once at a hub just started, where strangers had used up what their address has for nobody: eleven were told «in 60 s»."""
    reads = []

    def slow():
        reads.append(1)
        time.sleep(0.05)
        return MEMBERS
    questions = identity_limit.Questions(slow)
    questions._nobody.limit = 0

    async def at_once():
        return await asyncio.gather(*(questions.wait("a", name) for name in NAMES))
    assert asyncio.run(at_once()) == [0] * 12 and len(reads) == 1


def test_a_question_that_is_refused_is_counted_nowhere():
    """Each count is looked at before any is added to. A member that the ceiling refused lost its own sixty; the other way round one member's surplus would use up
    what all of them have."""
    questions = identity_limit.Questions(lambda: MEMBERS)
    for name in NAMES[:10]:
        _ask(questions, "a", name, EACH + 40)                # the ceiling is met by the fifth of them, and the others are refused
    assert _answered(_ask(questions, "a", NAMES[10], 70)) == 0
    questions._all._hits.clear()                             # the minute is over for the ceiling
    assert _answered(_ask(questions, "a", NAMES[10], EACH + 10)) == EACH
    questions = identity_limit.Questions(lambda: MEMBERS)
    _ask(questions, "a", NAMES[0], 5000)
    assert _answered(_ask(questions, "a", NAMES[1], EACH + 10)) == EACH
    _ask(questions, "a", times=5000)                         # nobody's questions are none of theirs
    assert len(questions._all._hits["a"]) == 2 * EACH


def test_a_failed_read_is_no_refusal_and_is_not_tried_at_each_question(client, session, monkeypatch):
    """The database is held or gone for a moment: whoever asks is counted as nobody, and answered."""
    import sqlite3
    tried = []

    def broken():
        tried.append(1)
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(session["store"], "who_knows", broken)
    codes = [client.get(f"{V1}/identity?who={n:064x}").status_code for n in range(70)]
    assert codes == [200] * 60 + [429] * 10 and len(tried) <= 3


def test_the_hub_says_when_it_will_answer_again(client):
    answers = [client.get(f"{V1}/identity") for _ in range(61)]
    assert answers[59].status_code == 200 and answers[60].status_code == 429
    assert 55 <= int(answers[60].headers["Retry-After"]) <= 60


def test_the_hosts_person_can_see_it_and_a_flood_is_no_flood_of_lines(monkeypatch):
    """At most one line a minute for each of the three counts, with the member's id and neither the digest nor the address."""
    lines, clock = [], [1000.0]
    monkeypatch.setattr(identity_limit.diagnostics, "log", lambda event, **more: lines.append((event, more)))
    monkeypatch.setattr(identity_limit.time, "monotonic", lambda: clock[0])
    questions = identity_limit.Questions(lambda: MEMBERS)

    def flood():
        for name in NAMES:
            _ask(questions, "6.6.6.6", name, EACH + 40)
        _ask(questions, "6.6.6.6", times=5000)
    flood()
    assert [(e, m["count"]) for e, m in lines] == [("identity_limit", w) for w in ("member", "address", "nobody")]
    assert lines[0][1]["who"] == "p_0" and "who" not in lines[2][1]
    assert not any(NAMES[0] in str(line) or "6.6.6.6" in str(line) for line in lines)
    flood()
    assert len(lines) == 3
    clock[0] += 60
    flood()
    assert len(lines) == 6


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
                    doc = compatibility.advertisement()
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
    said = str(refused.value)
    assert ASKED_TOO_OFTEN in said and "nothing was sent" in said and SESSION_UNPROVEN not in said
    # WHEN, by the hub's own word: an agent that reads «run it again» does, at once and again.
    then = time.strptime(re.search(r"Before (\d\d:\d\d:\d\d) the answer is the same; run it once after that", said)[1], "%H:%M:%S")
    left = ((then.tm_hour * 60 + then.tm_min) * 60 + then.tm_sec - (lambda t: (t.tm_hour * 60 + t.tm_min) * 60 + t.tm_sec)(time.localtime())) % 86400
    assert int(hub.retry_after) - 2 <= left <= int(hub.retry_after) + 2


@pytest.mark.parametrize("named, seconds", [("0", 1), ("7", 7), ("", 3), ("-5", 3), ("9" * 400, 3), ("²", 3), ("1.5", 3), ("Wed, 21 Oct 2026 07:28:00 GMT", 3)])
def test_what_a_hub_says_of_when_is_a_small_number_or_nothing(named, seconds):
    """It is somebody else's word: never no wait at all, and never an error over it."""
    proof = HostProof("s_1", succession.Term(2, succession.new_signing_key()[1]), "t")
    assert not proof.take(429, None, named) and proof.take(200, {"session_id": "s_1"})
    assert proof.too_often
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


@pytest.mark.parametrize("hub", [(99, "4")], indirect=True, ids=[""])
def test_the_reason_stands_where_the_next_try_runs_out_of_time(hub, check, monkeypatch):
    """Each try was judged by itself, and the last one's silence hid what the hub had said before: «did not say which session», or an error without a word."""
    real = hub.server.RequestHandlerClass.do_GET

    def slow_later(self):
        if hub.asked:                                        # the first refusal comes at once, and all after it so
            time.sleep(4.5)
        return real(self)
    monkeypatch.setattr(hub.server.RequestHandlerClass, "do_GET", slow_later)
    began = time.monotonic()
    with pytest.raises(RuntimeError) as refused:
        check(hub)
    assert ASKED_TOO_OFTEN in str(refused.value) and time.monotonic() - began < 21


def test_a_command_waits_no_longer_for_all_its_tries_than_for_one(tmp_path):
    """`HubClient` gives each read of the first try fifteen seconds of its own, as ever; the tries after it share what is left of one."""
    hub, given = Hub(99, "2"), []
    try:
        with HubClient(hub.url, "t", session="s_1") as client:
            real = client._bounded_request
            client._bounded_request = lambda *a, **k: given.append(k.get("deadline")) or real(*a, **k)
            began = time.monotonic()
            client._ask_host(succession.Term(2, hub.key[1]))
        later = [d for d in given if d is not None]
        assert len(given) == 6 and given[:2] == [None, None] and len(later) == 4 and max(later) <= began + 15.5
    finally:
        hub.close()


def test_a_request_the_hub_refused_is_not_said_to_have_stayed_here(tmp_path):
    """«Nothing was sent» is true of the question before a request, and not of the one after its refusal."""
    hub = Hub(99, "50")
    try:
        with HubClient(hub.url, "t", session="s_1") as client:
            client.state_dir = tmp_path
            host_term.remember(tmp_path, succession.Term(2, hub.key[1]))
            with pytest.raises(SessionUnproven) as refused:
                client.recheck_session()
        assert "the host refused this request, and is asked too often" in str(refused.value) and "nothing was sent" not in str(refused.value)
    finally:
        hub.close()


def test_what_says_429_to_everything_has_not_said_whose_address_it_is():
    """A tunnel over its own limit does, and no hub of ours. Nor is it waited for: that was not so before, and it says nothing of a proof."""
    proof = HostProof("s_1", succession.Term(2, succession.new_signing_key()[1]), "t")
    assert not proof.take(429, None, "2") and not proof.take(429, None, "2")
    assert not proof.too_often and proof.why == SESSION_UNPROVEN and proof.ask_again_in(0, 14.0) == 0


@pytest.mark.parametrize("many", [8, 20])
def test_after_a_handoff_every_listener_follows_and_every_message_arrives(world, tmp_path, many):  # noqa: F811
    """Real listeners at one address, a real new host, and a message of each member every five seconds through the first minute, each by a client of its own as a
    command makes one. With the count of 2.5.0 eight of them had 85 of 96 messages refused, and 32 lines «SessionUnproven» in their logs."""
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
            # CONNECTED, AND WITH THE HOST'S KEY KEPT: one that is neither when the session goes needs a fresh link, and the command says so by name.
            _until(lambda: world.ids[name] in world.app.state.hub.connected() and host_term.known(world.profiles[name].dir) == 1, 60)
        assert world.run("alice", "handoff", "bob") == 0
        handed = time.monotonic()
        for name in people:
            try:
                _until(lambda: host_term.known(world.profiles[name].dir) == 2, 60)
            except AssertionError:
                # WITH EVERY LOG. It came once in some fifty runs, 2026-12-27, and the logs had gone with the folder.
                said = {n: (world.profiles[n].dir / "daemon.log").read_text(errors="replace")[-3000:] for n in people}
                behind = [n for n in people if host_term.known(world.profiles[n].dir) != 2]
                pytest.fail(f"{behind} did not follow in 60 s\n" + "\n".join(f"=== {n}\n{said[n]}" for n in (*behind, *(n for n in people if n not in behind))))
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
    codes = [httpx.get(f"{world.new}{V1}/identity?who={name}").status_code for _ in range(EACH + 20)]
    assert codes.count(200) >= EACH - 10 and codes[-1] == 429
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


def test_a_listener_that_was_shut_out_so_comes_back_by_itself(world, tmp_path):  # noqa: F811
    """Its name is used up at its own address when it starts, and for as long as somebody goes on. It says why, in its log and to its person; and when they stop it is at its
    host again, with what was said meanwhile, and nobody did anything.

    THE STATUS SPEAKS OF AN ABSENCE AFTER A MINUTE, and by then a question of its own may have got through: sixty a minute come free for whoever is quicker. So what
    it would say is asked of the words themselves, from what the listener's own fault was."""
    from collab import routes as R
    from collab.client import away
    from collab.client.daemon import NoRoute
    assert R.worst(["says_moved", "", "too_often"]) == "too_often" == away.answered(NoRoute("x", "too_often"))
    world.standby()
    world.member_knows_the_way()
    assert world.run("alice", "handoff", "bob") == 0
    cal = world.cal
    cal.url = world.new
    cal.save(make_current=False)
    with world.client(cal) as client:
        client.snapshot()
    name, stop = succession.who(hashlib.sha256(cal.token.encode()).hexdigest()), threading.Event()

    def use_up():
        with httpx.Client() as other:
            while not stop.is_set():
                other.get(f"{world.new}{V1}/identity?who={name}")
                stop.wait(0.05)
    somebody = threading.Thread(target=use_up)
    somebody.start()
    _until(lambda: httpx.get(f"{world.new}{V1}/identity?who={name}").status_code == 429)
    status = cal.dir / "status.json"
    with (tmp_path / "out").open("w") as out:
        listener = subprocess.Popen([sys.executable, "-m", "collab.daemon_main", "s_test"], env=_env(cal, tmp_path / "os-cal"), cwd=tmp_path, stdout=out, stderr=out,
                                    stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        log = cal.dir / "daemon.log"
        _until(lambda: log.exists() and "could not prove itself" in log.read_text(), 60)
        assert json.loads(status.read_text())["state"] == "reconnecting"
        long_ago = {"state": "reconnecting", "away": {"since": time.time() - 90, "ever": True, "last_seq": 1, "how": "too_often"}}
        assert "asked too often" in " ".join(away.lines(away.seen(long_ago, state="reconnecting"), time.time()))
        assert world.say("bob", "while cal was shut out", base=world.new)
        stop.set()
        somebody.join(10)
        stopped = time.monotonic()
        _until(lambda: json.loads(status.read_text())["state"] == "live", 120)
        print(f"\nat its host again {time.monotonic() - stopped:.0f} s after they stopped")
        inbox = cal.dir / "inbox.jsonl"                     # made with the first message, a moment after the state says «live»
        _until(lambda: inbox.exists() and "while cal was shut out" in inbox.read_text(), 30)
        assert not json.loads(status.read_text()).get("away")
    finally:
        stop.set()
        listener.terminate()
        listener.wait(20)
