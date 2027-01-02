"""A host was asked who it is before it was given a token, and was then believed in how much it says. `snapshot()`, `participants()`, the join's
answer and every other request kept whatever came until it ended; the listener read the roster so every few seconds for days. A host that did
not stop had all of the machine's memory, and one that sent a byte now and then had the command for good.

THREE LIMITS, held here for each reader against a host that never stops, one that says nothing and one that dribbles: the bytes, the whole
exchange, and the silence. And the hub's own side: what it says is not as large as the board any more, and a join is no answer that can be
too large to be read."""

from __future__ import annotations

from this_version import OUR_JOIN

import asyncio
import functools
import gzip
import json
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from collab import bring_on, cli
from collab.client import bounded_answer, daemon, hub_client, kept, onboard
from collab.client.hub_client import ANSWER_MOST, JOIN_MOST, ROSTER_MOST, SNAPSHOT_MOST, WHOLE_MOST, HubClient, HubError, TooLarge
from collab.compatibility import request_headers
from collab.config import SessionProfile

V1 = "/ext/collab/v1"
SRC = str(Path(cli.__file__).resolve().parent.parent)


#: Made once: packing it is a second of processor, and some of these are measured.
BOMB = functools.cache(lambda: gzip.compress(b" " * (256 * 1024 * 1024), 9))


class Host:
    """`how`: "endless", "silent" once its head is out, "dribbles", "mute" from the start, "bomb": gzip that becomes a gigabyte. "tail": a whole
    small gzip and then more; "nothing": gzip of empty blocks; "head": a head at a few bytes a second; "interim": «103» for ever."""

    def __init__(self, how):
        self.how, self.sent, self.closing = how, 0, threading.Event()
        self.listening = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.listening.getsockname()[1]}"
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.listening.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn):
        with conn:
            try:
                conn.recv(65536)
                if self.how == "mute":
                    self.closing.wait(30)
                    return
                if self.how in ("head", "interim"):
                    piece = b"HTTP/1.1 103 Early Hints\r\nLink: </a>\r\n\r\n" * 500 if self.how == "interim" else b"x"
                    conn.sendall(b"" if self.how == "interim" else b"HTTP/1.1 200 OK\r\nX: ")
                    began = time.monotonic()
                    while not self.closing.is_set() and time.monotonic() - began < 12:
                        conn.sendall(piece)
                        self.sent += len(piece)
                        self.closing.wait(0 if self.how == "interim" else 0.05)
                    return
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: " + (b"text/event-stream" if self.how.startswith("feed") else b"application/json") + b"\r\n"
                             + (b"Content-Encoding: gzip\r\n" if self.how in ("bomb", "tail", "nothing") else b"") + b"Connection: close\r\n\r\n")
                more = {"tail": gzip.compress(b"{}"), "nothing": b"\x1f\x8b\x08\0\0\0\0\0\0\xff", "feed line": b"data: "}.get(self.how, b"")
                conn.sendall(more)
                again = {"tail": b"x" * 65536, "nothing": b"\0\0\0\xff\xff" * 13_000, "feed line": b"x" * 65536, "feed event": b"data: x\r\n" * 7_000}.get(self.how)
                while again and not self.closing.is_set():
                    conn.sendall(again)
                    self.sent += len(again)
                if self.how == "silent":
                    self.closing.wait(30)
                elif self.how == "bomb":
                    conn.sendall(BOMB())
                began = time.monotonic()
                while self.how in ("endless", "dribbles") and not self.closing.is_set() and time.monotonic() - began < 12:
                    piece = b" " * (65536 if self.how == "endless" else 1)
                    conn.sendall(piece)
                    self.sent += len(piece)
                    if self.how == "dribbles":
                        time.sleep(0.05)
            except OSError:
                pass

    def close(self):
        self.closing.set()
        self.listening.shutdown(socket.SHUT_RDWR)               # or `accept` goes on waiting
        self.listening.close()


@pytest.fixture()
def host():
    hosts = []

    def one(how):
        if how == "bomb":
            BOMB()
        hosts.append(Host(how))
        return hosts[-1]
    yield one
    for each in hosts:
        each.close()


@pytest.fixture()
def believed(monkeypatch):
    """The host has been asked who it is, and is the right one."""
    monkeypatch.setattr(HubClient, "check_host", lambda self, **kw: None)
    monkeypatch.setattr(HubClient, "recheck_session", lambda self: None, raising=False)


READERS = {
    "snapshot": (lambda hub: hub.snapshot(), SNAPSHOT_MOST), "bounded_snapshot": (lambda hub: hub.bounded_snapshot(), SNAPSHOT_MOST),
    "participants": (lambda hub: hub.participants(), ROSTER_MOST), "resolve_recipient": (lambda hub: hub.resolve_recipient("bob"), ROSTER_MOST),
    "bring --on's roster": (lambda hub: bring_on._roster(hub), ROSTER_MOST), "join": (lambda hub: hub.join("i", "ann", {}), JOIN_MOST),
    "tasks": (lambda hub: hub.tasks(), WHOLE_MOST), "history": (lambda hub: hub.history(), WHOLE_MOST), "a write": (lambda hub: hub.rename("ann"), ANSWER_MOST), "health": (lambda hub: hub.health(), 256 * 1024)}


@pytest.mark.parametrize("reader", READERS)
def test_a_host_that_does_not_stop_is_read_to_the_bound(host, believed, reader):
    there, (ask, most) = host("endless"), READERS[reader]
    with HubClient(there.url, "t") as hub, pytest.raises(TooLarge, match=f"{most // (1024 * 1024)} MiB|{most // 1024} KiB"):
        ask(hub)
    assert most <= there.sent < most + 16 * 1024 * 1024, "what the sockets hold besides, and no more"


@pytest.mark.parametrize("reader", ["snapshot", "participants", "a write"])
@pytest.mark.parametrize("how", ["silent", "mute", "dribbles", "bomb", "head", "interim", "tail", "nothing"])
def test_nor_is_one_waited_for_that_says_nothing_or_a_byte_at_a_time(host, believed, monkeypatch, reader, how):
    monkeypatch.setattr(hub_client, "ANSWER_WITHIN", 1.0)
    began = time.monotonic()
    with HubClient(host(how).url, "t", timeout=0.5) as hub, pytest.raises(HubError) as said:
        READERS[reader][0](hub)
    assert time.monotonic() - began < 5
    if how in ("dribbles", "head"):
        assert "not at its end after 1 seconds" in str(said.value)


def test_the_recipients_look_up_is_held_to_the_rosters_bound(host, believed):
    """What it says names that bound by itself: here it is what was read."""
    with HubClient(host("endless").url, "t") as hub, pytest.raises(TooLarge) as said:
        hub.resolve_recipient("bob")
    assert f"{ROSTER_MOST // 1024} KiB" in str(said.value.__cause__)


def test_a_write_whose_answer_was_too_large_may_have_been_done(host, believed):
    """Taken for refused, the same words were said again."""
    with HubClient(host("endless").url, "t") as hub:
        hub._verified_url = hub.base_url
        with pytest.raises(TooLarge, match="what was asked may have been done") as said:
            hub.rename("ann")
        assert kept.may_have_arrived(hub, said.value) and not kept.unreached(hub, said.value)


@pytest.mark.skipif(not Path("/proc/self/status").exists(), reason="reads /proc")
@pytest.mark.parametrize("how", ["endless", "bomb", "tail", "nothing", "interim"])
def test_what_an_endless_answer_costs(host, how):
    """MEASURED, `snapshot()` in a process of its own: a host that sends as fast as it can, 0.06 s of processor and 10 MiB; 256 MiB of blanks in
    256 KB of gzip, 0.05 s and 13 MiB, where a piece that is unpacked whole takes 34. Without a bound it was all there is. What becomes
    nothing (bytes behind the end of a gzip, empty blocks, «103») had a core for the whole minute, and the first of them 235 MiB: 0.1 s now."""
    there = host(how)
    done = subprocess.run([sys.executable, "-c", """
import re, sys, time
from collab.client.hub_client import HubClient, HubError
HubClient.check_host = lambda self, **kw: None
import httpx, json, zlib
def peak(): return int(re.search(r"VmHWM:\\s+(\\d+)", open("/proc/self/status").read())[1])     # `ru_maxrss` begins with the parent's
before, began, cpu = peak(), time.monotonic(), time.process_time()
with HubClient(sys.argv[1], "t") as hub:
    try: hub.snapshot()
    except HubError as exc: print(str(exc)[:80])
print("COST", (peak() - before) // 1024, round(time.monotonic() - began, 2), round(time.process_time() - cpu, 2))
""", there.url], capture_output=True, text=True, timeout=60, env={"PYTHONPATH": SRC, "PATH": "/usr/bin:/bin"})
    grew, took, cpu = map(float, done.stdout.rsplit("COST", 1)[1].split())
    assert grew < 25 and cpu < 2.0 and took < 10, done.stdout + done.stderr


# --- the listener, which reads it all day ------------------------------------------------------------

def _listener(tmp_path, url):
    d = daemon.Daemon.__new__(daemon.Daemon)
    d.profile = SessionProfile(session_id="s_x", url=url, name="ann", host_name="h", token="t", home=str(tmp_path), participant_id="p_ann")
    d.profile.save(make_current=False)
    d.paths, d.snapshot = SimpleNamespace(root=tmp_path), {"participants": ["as it was"]}
    return d


@pytest.mark.parametrize("how, says", [("endless", "was over 2 MiB"), ("bomb", "was over 2 MiB"), ("dribbles", "not at its end after 1 seconds"),
                                       ("head", "not at its end after 1 seconds"), ("interim", "far larger on the wire"), ("tail", "behind its end")])
def test_the_listeners_own_reading_of_the_roster_has_an_end(host, tmp_path, monkeypatch, how, says):
    """The fourth reader and the worst: every few seconds, for days. What it had stays, and why there is nothing newer is said."""
    d, there = _listener(tmp_path, ""), host(how)
    d.profile.url = there.url
    monkeypatch.setattr(daemon.Daemon, "ROSTER_WITHIN", 1.0 if how in ("dribbles", "head") else 20.0)

    async def looks():
        async with httpx.AsyncClient() as client:
            began, cpu = time.monotonic(), time.process_time()
            for _ in range(1 if how in ("dribbles", "head") else 5):
                await d._fetch_snapshot(client)
            return time.monotonic() - began, time.process_time() - cpu
    wall, cpu = asyncio.run(looks())
    assert says in d._snapshot_error and d.snapshot == {"participants": ["as it was"]} and wall < 10 and cpu < 3
    assert there.sent < 5 * (ROSTER_MOST + 16 * 1024 * 1024)


def test_the_listener_waits_for_a_host_that_says_nothing_no_longer_than_ten_seconds(host, tmp_path, monkeypatch):
    """Its own bound on silence, and not the 45 s that the feed has."""
    asked, real = [], bounded_answer.ask

    async def noted(*args, **how):
        asked.append(how["timeout"])
        return await real(*args, **{**how, "timeout": 0.3})
    monkeypatch.setattr(bounded_answer, "ask", noted)
    d = _listener(tmp_path, host("mute").url)

    async def looks():
        async with httpx.AsyncClient(timeout=daemon.READ_TIMEOUT) as client:
            await d._fetch_snapshot(client)
    began = time.monotonic()
    asyncio.run(looks())
    assert asked == [10.0] and time.monotonic() - began < 5 and d._snapshot_error


TELLS = {"activity": lambda d, client: d._send_current_activity(client), "a learning": lambda d, client: d._post_chat({"kind": "chat", "text": "x"})}


@pytest.mark.parametrize("tells", TELLS)
@pytest.mark.parametrize("how", ["endless", "dribbles", "head"])
def test_what_the_listener_tells_is_answered_within_bounds_too(host, tmp_path, monkeypatch, tells, how):
    """Six posts of its own read a whole answer each: 1.4 GiB in four seconds, for a status of three words."""
    monkeypatch.setattr("collab.activity.read_local", lambda profile: {"state": "working", "what": "x"})
    monkeypatch.setattr(daemon, "TOLD_WITHIN", 1.0)
    there = host(how)
    d = _listener(tmp_path, there.url)
    d._last_activity, d._activity_sent_at = None, 0

    async def told():
        async with httpx.AsyncClient() as d._http:
            await TELLS[tells](d, d._http)
    began = time.monotonic()
    if tells == "activity":
        asyncio.run(told())
        assert d._last_activity is None, "not taken for told"
    else:
        with pytest.raises(httpx.ReadError):
            asyncio.run(told())
    assert time.monotonic() - began < 5 and there.sent < 16 * 1024 * 1024


@pytest.mark.parametrize("how", ["feed line", "feed event", "interim"])
def test_no_line_and_no_event_of_the_feed_is_without_an_end(host, tmp_path, monkeypatch, how):
    """1.4 GiB in five seconds, for a line that never ended and for lines that never made an event."""
    there = host(how)
    d = _listener(tmp_path, there.url)
    d.failures, d._ever_live, d._stop = 0, True, asyncio.Event()
    monkeypatch.setattr(daemon.Daemon, "inbox", SimpleNamespace(last_seq=lambda: 0))
    monkeypatch.setattr(d, "write_status", lambda: None, raising=False)

    async def nothing(response):
        return None
    monkeypatch.setattr(d, "_remember_term", nothing)

    async def listens():
        async with httpx.AsyncClient() as client:
            await asyncio.wait_for(d._stream_once(client), 20)
    with pytest.raises(bounded_answer.Over):
        asyncio.run(listens())
    assert there.sent < bounded_answer.EVENT_MOST + 16 * 1024 * 1024


def test_the_feed_is_read_as_it_was(live_server):
    """The events, their names and their numbers, from the hub itself, in whatever pieces they come."""
    async def pieces(data, size):
        class Cut(httpx.AsyncByteStream):
            async def __aiter__(self):
                for at in range(0, len(data), size):
                    yield data[at:at + size]
        answer = httpx.Response(200, headers={"content-type": "text/event-stream; charset=utf-8"}, stream=Cut())
        return [(e.event, e.data, e.id) async for e in bounded_answer.events(answer)]
    said = "id: 7\r\nevent: collab\r\ndata: {\"text\": \"ein Bär\"}\r\n\r\n: ping\r\n\r\nevent: ask\ndata: a\ndata:b\n\n".encode()
    for size in (1, 7, 1000):
        assert asyncio.run(pieces(said, size)) == [("collab", '{"text": "ein Bär"}', "7"), ("ask", "a\nb", "7")]


# --- files, and what is no answer at all --------------------------------------------------------------

@pytest.mark.parametrize("how", ["endless", "head"])
def test_an_upload_and_a_download_end(host, believed, tmp_path, monkeypatch, how):
    """The upload's answer was kept whole (1.4 GiB in 2.6 s) and a file written for as long as it came, though none is over 10 MiB."""
    monkeypatch.setattr(hub_client, "FILE_WITHIN", 1.0 if how == "head" else 10.0)
    monkeypatch.setattr(hub_client, "MAX_FILE_BYTES", 1024 * 1024)
    (tmp_path / "f").write_text("x")
    there = host(how)
    with HubClient(there.url, "t") as hub:
        with pytest.raises(HubError, match="over 64 KiB|not at its end after 1 seconds") as said:
            hub.upload_file(tmp_path / "f")
        assert kept.may_have_arrived(hub, said.value) or not hub._verified_url
        with pytest.raises(HubError, match="over 1 MiB, which no file|not at its end after 1 seconds"):
            hub.download_file("f_1", tmp_path / "got")
    assert not (tmp_path / "got").exists() or not list((tmp_path / "got").iterdir()), "and nothing is left of it"


@pytest.fixture()
def one_answer():
    """A host whose every answer is these bytes; and the paths it was asked for."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    servers = []

    def of(status, body, **headers):
        asked = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append((self.path, self.headers.get("authorization"), self.headers.get("accept-encoding")))
                self.send_response(status)
                for name, value in {**headers, "content-length": str(len(body))}.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass
        servers.append(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        threading.Thread(target=servers[-1].serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{servers[-1].server_port}", asked
    yield of
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("body", [b"<html>sign in</html>", b"[" * 100_000, b""], ids=["a page", "nested", "empty"])
def test_a_good_answer_that_is_none_is_said_in_a_sentence(one_answer, believed, body):
    """A page of whatever stands between: a join that had been made ended in a traceback, without a word on how to listen."""
    url, asked = one_answer(200, body)
    with HubClient(url, "t") as hub, pytest.raises(hub_client.MalformedAnswer, match="could not be read: it is not JSON"):
        hub.snapshot()
    assert [encoding for _, _, encoding in asked] == ["gzip"], "no other is asked for, since no other is taken apart in pieces"


def test_no_reader_follows_a_redirect(one_answer, believed):
    """The token goes in a header, and would go wherever one points."""
    away, there = one_answer(200, b"{}")
    url, _ = one_answer(302, b"", location=f"{away}/elsewhere")
    with HubClient(url, "secret") as hub, pytest.raises(HubError, match="302"):
        hub.snapshot()

    async def listener():
        async with httpx.AsyncClient(follow_redirects=True) as client:
            return await bounded_answer.ask(client, "GET", url, headers={"authorization": "secret"}, within=5, timeout=5)
    assert asyncio.run(listener()).status_code == 302
    assert there == []


def test_a_client_that_nobody_prepared_is_timed_too(host):
    """The question to ngrok's local port is asked with a client of its own: whoever reads through the reader has its clock."""
    began = time.monotonic()
    with httpx.Client(timeout=5) as client, pytest.raises(bounded_answer.Over, match="not at its end after 1 seconds"):
        bounded_answer.request(client, "GET", host("head").url, headers={}, maximum=1024, within=1.0)
    assert time.monotonic() - began < 4


def test_a_compressed_roster_is_read_as_before(tmp_path, live_server):
    d = _listener(tmp_path, live_server["base"])
    d.profile.token, took = live_server["host_token"], []
    real = bounded_answer.ask

    async def looks():
        async with httpx.AsyncClient() as client:
            answer = await real(client, "GET", f"{live_server['base']}{V1}/participants", headers=request_headers(d.profile.token), maximum=ROSTER_MOST, within=5, timeout=5)
            took.append(answer)
    for n in range(20):
        live_server["store"].upsert_task(f"T_{n}", title="t" * 200, state="TASK_STATE_SUBMITTED", owner=None, room="general", created_by="alice")
    asyncio.run(looks())
    assert took[0].status_code == 200 and len(took[0].json()["tasks"]) == 20 and took[0].headers["etag"]


@pytest.mark.parametrize("pieces, says", [([gzip.compress(b"x" * 50)[:-4]], "ended before its end"), ([b"no gzip"], "could not be unpacked")])
def test_a_compressed_answer_that_is_broken_is_no_answer(pieces, says):
    taking = bounded_answer.Taking("gzip", 1_000, 5)
    with pytest.raises(bounded_answer.Over, match=says):
        for piece in pieces:
            taking.take(piece)
        taking.end()
    with pytest.raises(bounded_answer.Over, match="not asked for"):
        bounded_answer.Taking("br", 1_000, 5)


# --- what the hub says ------------------------------------------------------------------------------

def test_the_roster_is_not_as_large_as_the_board(live_server):
    """500 tasks with 8,000 characters of three bytes were 12.3 MB, sent to everybody every few seconds; and the TASKS panel drew the last line."""
    store, headers = live_server["store"], request_headers(live_server["host_token"])
    long = "\u4e2d" * 7_900 + "\n  the last line of it, " + "z" * 100 + "\n\n"
    for n in range(100):
        store.upsert_task(f"T_{n}", title="a title", state="TASK_STATE_SUBMITTED", owner=None, room="general", created_by="alice", detail=long if n else None)
    store.upsert_project("P_1", title="p", detail=long, owner=None, created_by="alice")
    for path in ("participants", "snapshot"):
        answer = httpx.get(f"{live_server['base']}{V1}/{path}", headers=headers, timeout=20)
        said = answer.json()
        assert len(answer.content) < 80_000 and "\u4e2d" not in answer.text
        assert not any("detail" in row for row in said["tasks"] + said["projects"])
        assert "last_line" not in said["tasks"][0] and said["tasks"][1]["last_line"] == ("the last line of it, " + "z" * 100)[:60]
    whole = httpx.get(f"{live_server['base']}{V1}/tasks", headers=headers, timeout=20).json()["tasks"]
    assert whole[1]["detail"] == long, "and whoever wants one reads the task"


def test_the_tasks_panel_draws_that_line():
    from collab.client.panels import tasks
    assert "the last line of it" in tasks._evidence({"last_line": "the last line of it"}, SimpleNamespace(now=0.0))


# --- the join ---------------------------------------------------------------------------------------

def test_a_join_whose_snapshot_is_too_large_is_a_join(live_server, tmp_path, monkeypatch, capsys):
    """The snapshot was IN its answer: refused for its size, the invite was spent, the token was in the answer that nobody had read, and the
    name was taken by somebody who was not there."""
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    for n in range(50):
        live_server["store"].upsert_task(f"T_{n}", title="t" * 200, state="TASK_STATE_SUBMITTED", owner=None, room="general", created_by="alice")
    monkeypatch.setattr(hub_client, "SNAPSHOT_MOST", 8 * 1024)
    assert cli.main(["join", f"{live_server['base']}#{live_server['invite']}", "--name", "bob", "--no-daemon"]) == 0
    said = capsys.readouterr()
    text = " ".join((said.out + said.err).split())
    assert "joined" in text and "you are in the session, and only who is here could not be read just now" in text and "`collab who` asks again" in text
    [bob] = [p for p in live_server["store"].participants() if p.name == "bob"]
    profile = SessionProfile.load("s_test")
    assert profile.participant_id == bob.id and profile.token
    monkeypatch.undo()
    with HubClient(live_server["base"], profile.token, session="s_test", state_dir=profile.dir) as hub:
        assert hub.snapshot()["you"] == "bob", "and the token is good"


def test_a_joins_answer_has_a_size_that_no_board_makes(live_server):
    for n in range(200):
        live_server["store"].upsert_task(f"T_{n}", title="t" * 200, state="TASK_STATE_SUBMITTED", owner=None, room="general", created_by="alice", detail="d" * 8_000)
    answer = httpx.post(f"{live_server['base']}{V1}/join", timeout=20, json={**OUR_JOIN, "invite": live_server["invite"], "name": "bob", "hello": {}})
    assert answer.status_code == 200 and len(answer.content) < 8_000 and answer.json()["token"] and type(answer.json()["seq"]) is int
