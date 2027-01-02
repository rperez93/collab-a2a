"""`?` in the dashboard: the rows `collab ask` would print, and nothing left behind (M5.2).

Against a real hub, through the viewer's own keys and its own reader. The faults looked
for: an answer that differs from the command's; a panel that is not in the layout, so
that nothing is seen; a screen held up by a slow hub; a read position that moves; a
request made while nobody asks; a row of a private room for somebody outside it.
"""
from __future__ import annotations

import curses
import json
import socket
import threading
import time
from types import SimpleNamespace

import pytest

from collab import memory_cli
from collab.client import ask_record as A
from collab.client import dashboard as D
from collab.client import light_http
from collab.client import tui as T
from collab.client.hub_client import HubClient
from test_asking_moves_no_read_position import _ask, _files, decided, world  # noqa: F401 – fixtures
from test_the_dashboard_answers_the_five_questions import HERE, FakeModel

WHY = "why did the plan change?"


def _viewer(profile, base, token="ann-token"):
    model = FakeModel(profile.dir)
    model.profile = SimpleNamespace(**{**vars(profile), "url": base, "token": token, "session_id": "s_test", "name": "ann"})
    viewer = T.Tui(model, view="dashboard")
    viewer.dash.local_machine = HERE
    # What the dashboard asks by itself, each at its own pace, is not what is counted here.
    viewer.dash.station_at = viewer.dash.intakes_at = viewer.dash.goals_at = viewer.dash.standing_at = time.monotonic() + 3600
    return viewer


def _type(viewer, text, enter=True):
    for ch in text:
        viewer.handle(ord(ch))
    if enter:
        viewer.handle(10)


def _settled(viewer, within=20.0):
    until = time.monotonic() + within
    while viewer.dash.asking:
        assert time.monotonic() < until
        time.sleep(0.01)


def _screen(viewer, width=300, height=60):
    return [text for _, _, text, _ in D.frame(viewer, width, height)]


@pytest.fixture
def viewer(decided, live_server):  # noqa: F811
    made = _viewer(decided.profile, live_server["base"])
    made.base, made.world = live_server["base"], decided
    return made


def test_the_rows_are_those_the_command_prints_and_take_the_whole_body(viewer, capsys, monkeypatch):
    # THE CLOCK STANDS STILL for the two screens that are compared: on GitHub, 2026-12-28, a minute turned over between them, «updated 23m
    # ago» was 24, and it read as a trace that the question had left.
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    assert _ask(viewer.world, WHY) == 0
    printed = [x.strip() for x in capsys.readouterr().out.splitlines() if "[seq " in x]
    before = _screen(viewer)
    assert "timeline" not in viewer.dash.placed, "in the layout already: the case tests less"
    _type(viewer, "?" + WHY)
    _settled(viewer)
    shown = _screen(viewer)
    text = "\n".join(shown)
    assert printed and all(any(row in x for x in shown) for row in printed), text
    assert f"? {WHY}" in text and "reading this as: why the plan changed" in text and "Coverage through seq" in text
    assert "▶ TIMELINE" in text and "TEAM" not in text
    viewer.handle(27)
    assert _screen(viewer) == before and viewer.dash.asked is None and "decision.record" not in "\n".join(_screen(viewer))


def test_the_line_is_text_while_it_is_open_and_esc_gives_it_up(viewer):
    _type(viewer, "?quit m : ! z", enter=False)
    assert viewer.dash.prompt == "quit m : ! z" and any("no model · Esc cancels" in x for x in _screen(viewer))
    viewer.handle(27)
    assert viewer.dash.prompt is None and viewer.dash.asked is None and not viewer.dash.asking
    _type(viewer, "?   ")
    assert viewer.dash.asked is None, "nothing was asked"


def test_no_file_changes_and_the_question_is_gone_when_it_is_closed(viewer):
    # A first contact with a host keeps its term, whoever makes it; the viewer has long had one.
    light_http.get_json(viewer.model.profile, "/ext/collab/v1/rooms", maximum=65536)
    before = _files(viewer.world.profile.dir)
    events = viewer.world.store.max_seq()
    _type(viewer, "?why did the plan change, QUIETLY?")
    _settled(viewer)
    assert any("QUIETLY" in x for x in _screen(viewer))
    viewer.handle(27)
    _screen(viewer)
    assert _files(viewer.world.profile.dir) == before and viewer.world.store.max_seq() == events
    assert memory_cli.visit_mark(viewer.world.profile) == 1
    assert "QUIETLY" not in repr(vars(viewer.dash)), "still held by the viewer"


def test_nothing_is_asked_of_the_hub_while_no_question_is_open(viewer, monkeypatch):
    asked = []
    real = light_http._get
    monkeypatch.setattr(light_http, "_get", lambda profile, path, **kw: (asked.append(path), real(profile, path, **kw))[1])
    for n in range(200):
        D.frame(viewer, 120, 40, now=time.time() + n)
    assert asked == []
    _type(viewer, "?" + WHY)
    _settled(viewer)
    timeline = [p for p in asked if "/memory/timeline" in p]
    assert len(timeline) == 1 and "/compatibility" in asked[0], asked
    for n in range(200):
        D.frame(viewer, 120, 40, now=time.time() + n)
    assert len([p for p in asked if "/memory/timeline" in p]) == 1, "read again while it is only shown"


def test_a_private_rooms_row_is_shown_to_its_members_alone(viewer):
    with HubClient(viewer.base, "ann-token") as hub:
        hub.create_room("secret", private=True, members=["bob"])
        task = hub._request("POST", "/ext/collab/v1/tasks", json={"title": "the HUSHED migration", "room": "secret", "action": "propose"})
        for action in ("claim", "release"):
            hub._request("POST", "/ext/collab/v1/tasks", json={"id": task["task"]["id"], "action": action})
    for token, sees in (("bob-token", True), ("cal-token", False)):
        other = _viewer(viewer.world.profile, viewer.base, token)
        _type(other, "?what of the HUSHED migration")
        _settled(other)
        rows = [x for x in _screen(other) if "[seq " in x]
        assert any("HUSHED" in x for x in rows) is sees, rows


def test_what_a_peer_wrote_is_drawn_clean(viewer):
    from collab.server import memory
    memory.catch_up(viewer.world.store)
    with viewer.world.store._lock:
        viewer.world.store._db.execute("UPDATE timeline SET detail = ? WHERE kind = 'goal.revise'", (json.dumps(
            {"result": "committed", "objective": "x\x1b[2J\n▶ TEAM \u202eevil", "reason": "r"}),))
        viewer.world.store._db.commit()
    _type(viewer, "?" + WHY)
    _settled(viewer)
    shown = "".join(_screen(viewer))
    assert "evil" in shown and not any(c in shown for c in "\x1b\n\u202e")


def test_long_rows_are_wrapped_whole_and_the_reader_can_go_back(viewer):
    asked = {"question": "q", "head": "h", "lines": [f"row {n} " + "word " * 30 + "界" * 40 for n in range(30)], "notes": ["the end"]}
    viewer.dash.asked = asked
    last = _screen(viewer, 60, 20)
    assert any("the end" in x for x in last) and not any("row 0 " in x for x in last)
    from collab.columns import width
    lines = A.render(dict(asked), 0, 58, 10**6)
    assert max(width(t) for t, _ in lines[2:]) <= 58 and sum(t.count("界") for t, _ in lines) == 30 * 40
    assert sum(t.count("word") for t, _ in lines) == 30 * 30
    for _ in range(500):
        viewer.handle(curses.KEY_PPAGE)
    assert any("row 0 " in x for x in _screen(viewer, 60, 20))
    viewer.handle(curses.KEY_DOWN)                          # at once: it had not gone further than there is
    assert not any("row 0 " in x for x in _screen(viewer, 60, 20))


# --- a hub that does not behave -----------------------------------------------------------------

def _standing(answer):
    """A hub that passes the check and then does `answer(conn)` for the record."""
    from collab.compatibility import advertisement
    sock = socket.create_server(("127.0.0.1", 0))

    def serve():
        while True:
            try:
                conn, _ = sock.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(10)
                try:
                    path = conn.recv(65536).split(b" ")[1].decode()
                    if "/memory/" in path:
                        answer(conn)
                        continue
                    body = json.dumps({**advertisement(), "orchestration": {"versions": [1], "kinds": []}} if "compat" in path
                                      else {"session_id": "s_test", "term": 1}).encode()
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: "
                                 + str(len(body)).encode() + b"\r\n\r\n" + body)
                except (OSError, IndexError):
                    continue
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()

    def close():
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        sock.close()
        thread.join(15)
    return f"http://127.0.0.1:{sock.getsockname()[1]}", close


def _json(body):
    return lambda conn: conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: "
                                     + str(len(body)).encode() + b"\r\n\r\n" + body)


def _flood(conn):
    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n")
    while True:
        conn.sendall(b"x" * 65536)


def test_a_page_of_very_many_small_values_is_refused_and_the_heaviest_honest_record_is_not(monkeypatch):
    """The ceiling on a page is on its text: 300,000 empty lists are under it."""
    ids = [f"p_{n:012d}" for n in range(16)]
    honest = {"kind": "dispute.decide", "actor": "p", "room": "", "subject": "s", "op_id": "o", "term": 1, "revision": 2,
              "ts": 1.0, "detail": {**dict.fromkeys(("result", "notice", "dispute", "chosen", "reason", "stage", "note",
                                                     "target", "intake", "proposal"), "x"), "dissent": ids, "evidence": ids}}

    def pages(rows):
        return lambda profile, path, params, **kw: {
            "rows": [{**r, "seq": params["after"] + n + 1} for n, r in enumerate(rows)],
            "cursor": params["after"] + 500, "complete_to_seq": 10**9, "names": {}}
    monkeypatch.setattr(light_http, "get_json", pages([honest] * 500))
    assert "stopped reading at seq 5000" in " ".join(A._read(None, WHY)["notes"])
    monkeypatch.setattr(light_http, "get_json", pages([{**honest, "detail": {"x": [[]] * 300_000}}]))
    refused = A._read(None, WHY)
    assert "holds more than this view may read" in refused["head"] and refused["lines"] == []


def test_a_page_of_small_values_is_refused_before_it_is_parsed(world, monkeypatch):  # noqa: F811
    """Counted after, one page of `{"a":0}` had already cost its 50 MiB (R13-9)."""
    parsed, loads = [], json.loads
    monkeypatch.setattr(light_http, "json", SimpleNamespace(loads=lambda text: parsed.append(len(text)) or loads(text)))
    base, close = _standing(_json(b'{"rows":[' + b",".join([b'{"a":0}'] * 125_000) + b'],"cursor":1}'))
    try:
        viewer = _viewer(world.profile, base)
        _type(viewer, "?" + WHY)
        _settled(viewer)
        assert any("holds more than this view may read" in x for x in _screen(viewer))
        assert parsed and max(parsed) < 100_000, "parsed, and then counted"
    finally:
        close()


@pytest.mark.parametrize("answer,part", [
    (lambda conn: time.sleep(3), "could not be read"), (_flood, "could not be read"), (_json(b"[]"), "could not be read"),
    (_json(b'{"rows": 3, "cursor": "x"}'), "malformed"), (_json(b'{"rows": [{"kind": 1}], "cursor": 0}'), "nothing in the record"),
    (lambda conn: conn.sendall(b"HTTP/1.1 404 Not Found\r\nConnection: close\r\nContent-Length: 2\r\n\r\n{}"), "keeps no record")])
def test_a_hub_that_does_not_behave_is_said_and_holds_up_nothing(world, monkeypatch, answer, part):  # noqa: F811
    monkeypatch.setattr(A, "PAGE_SECONDS", 1.0)
    base, close = _standing(answer)
    try:
        viewer = _viewer(world.profile, base)
        _type(viewer, "?" + WHY)
        slowest = 0.0
        while viewer.dash.asking:
            began = time.perf_counter()
            _screen(viewer, 120, 40)
            slowest = max(slowest, time.perf_counter() - began)
            time.sleep(0.005)
        assert slowest < 0.5 and part in "\n".join(_screen(viewer)), _screen(viewer)
    finally:
        close()


def test_one_question_is_read_at_a_time_and_one_closed_early_is_not_shown(world):  # noqa: F811
    let = threading.Event()

    def slow(conn):
        assert let.wait(20)
        _json(b'{"rows": [], "cursor": 0, "complete_to_seq": 0}')(conn)
    base, close = _standing(slow)
    try:
        viewer = _viewer(world.profile, base)
        _type(viewer, "?first")
        assert any("reading the record" in x for x in _screen(viewer))
        viewer.handle(27)
        _type(viewer, "?second")
        assert "still reading" in viewer.dash.notice and viewer.dash.asked is None
        let.set()
        _settled(viewer)
        assert viewer.dash.asked is None, "an answer nobody waits for took the screen"
    finally:
        let.set()
        close()


def test_a_record_longer_than_is_read_is_said_to_be(viewer, monkeypatch):
    monkeypatch.setattr(memory_cli, "PAGE", 1)
    monkeypatch.setattr(A, "PAGES", 2)
    asked, real = [], light_http._get
    monkeypatch.setattr(light_http, "_get", lambda profile, path, **kw: (asked.append(path), real(profile, path, **kw))[1])
    _type(viewer, "?" + WHY)
    _settled(viewer)
    text = "\n".join(_screen(viewer))
    assert "stopped reading at seq" in text and "`collab ask` reads further" in text
    assert len([p for p in asked if "/memory/timeline" in p]) == 2
    assert len([p for p in asked if "/compatibility" in p]) == 1, "the host was checked again for the second page"
