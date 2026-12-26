"""The dashboard, at both sizes the plan draws: five questions answerable, nothing private shown.

Plan section 3 («Dashboard at 120×40» and «at 80×24») and row D4.2. The
five questions: what is the goal, who owns what, what is blocked or waiting
for me, who is communicating, what happened since I left. The faults: a
layout that drops the one panel answering one of them at 80×24; a
«needs you» that a layout can hide; a direct message between two other
participants leaking through a count, a name or a time; a recap that marks
messages read; a dashboard that costs more idle than the plan allows.
"""
from __future__ import annotations

import gc
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time
import weakref

import pytest

from collab.client import dashboard as D
from collab.client import tui as T
from collab.client.inbox import Inbox
from collab.client.panels import since
from collab.config import SessionProfile
from collab.protocol import KIND_CHAT, KIND_TASK, Envelope

HERE = "machine-id-here-0001"
THERE = "machine-id-there-002"
TS = "2026-12-17T10:30:00+00:00"


def _env(seq, kind=KIND_CHAT, **kw):
    return Envelope(seq=seq, ts=TS, kind=kind, **kw)


EVENTS = [
    _env(1, sender="friday", sender_id="p_friday", room="general", text="the ledger join drops voided invoices"),
    _env(2, sender="claude-1", sender_id="p_me", to="codex-1", to_id="p_codex", room=None,
         text="please rerun the reporting tests"),
    # A direct message between two OTHER participants. It must not exist here.
    _env(3, sender="codex-1", sender_id="p_codex", to="friday", to_id="p_friday", room=None,
         text="SECRET-PLAN between codex and friday"),
    _env(4, kind=KIND_TASK, sender="codex-1", sender_id="p_codex",
         body={"action": "update", "id": "T3", "title": "reporting tests", "state": "TASK_STATE_FAILED",
               "owner": "codex-1"}),
]

SNAPSHOT = {
    "title": "billing-api", "host": "claude-1", "you": "claude-1", "you_id": "p_me",
    "rooms": ["general"],
    "participants": [
        {"id": "p_me", "name": "claude-1", "connected": True, "machine_id": HERE,
         "activity": {"state": "working", "what": "reporting join", "since": time.time() - 60,
                      "updated_at": time.time(), "stated_at": time.time()},
         "stats": {"context_pct": 61, "reported_at": time.time()}},
        {"id": "p_codex", "name": "codex-1", "connected": True, "machine_id": HERE, "stats": {}},
        {"id": "p_friday", "name": "friday", "connected": True, "machine_id": THERE,
         "machine": "machine-3f2a91", "stats": {"context_pct": 48}},
        {"id": "p_dana", "name": "dana", "connected": False, "machine_id": THERE, "stats": {}},
    ],
    "tasks": [
        {"id": "T2", "title": "reporting job fix", "state": "TASK_STATE_WORKING", "owner": "claude-1",
         "updated_at": time.time() - 120, "detail": "checkpoint due 10:55"},
        {"id": "T3", "title": "reporting tests", "state": "TASK_STATE_FAILED", "owner": "codex-1",
         "updated_at": time.time() - 30, "detail": "last result FAILED"},
        {"id": "T5", "title": "rollback note", "state": "TASK_STATE_SUBMITTED", "owner": None},
    ],
    "batch": {"id": "b1", "name": "ledger migration", "done": 1, "total": 6},
    # The hub's count of ALL chat, other people's DMs included. Never drawn.
    "messages": 977,
}


class FakeModel:
    def __init__(self, directory, events=EVENTS, snapshot=SNAPSHOT):
        self.profile = SessionProfile(session_id="s_793f", url="http://hub.invalid/", name="claude-1",
                                      host_name="claude-1", token="t", home=str(directory))
        self.profile.participant_id = "p_me"
        self.events = list(events)
        self.snapshot = dict(snapshot)
        self.status = {}
        self.own_stats = {"worker": {"pending": 1, "reported_at": time.time()}}
        self._inbox = None

    @property
    def inbox(self):
        if self._inbox is None:
            Path(self.profile.dir).mkdir(parents=True, exist_ok=True)
            self._inbox = Inbox(Path(self.profile.dir))
        return self._inbox

    def title(self):
        return self.snapshot.get("title") or self.profile.session_id

    def state(self):
        return "live"

    def more_above(self):
        return False

    def load_older(self, count=200):
        return 0

    def load_start(self):
        pass


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    monkeypatch.setattr(T, "_LAYOUT_BACKEND", [""])
    T._LAYOUT_CACHE.clear()


def _screen(model, width, height):
    viewer = T.Tui(model, view="dashboard")
    viewer.dash.local_machine = HERE
    return _paint(viewer, width, height), viewer


def _paint(viewer, width, height, now=None):
    grid = [[" "] * width for _ in range(height)]
    for y, x, text, _tone in D.frame(viewer, width, height, now=now):
        col = x
        for ch in text:
            if col >= width or y >= height:
                break
            grid[y][col] = ch
            col += 1
    return "\n".join("".join(row) for row in grid)


@pytest.mark.parametrize("size", [(120, 40), (80, 24)])
def test_the_five_questions_are_answerable_at_both_plan_sizes(tmp_path, size):
    """Goal, owners, blocked/waiting for me, who is talking, what happened since – all on screen."""
    model = FakeModel(tmp_path / "me")
    for env in EVENTS:
        model.inbox.record(env)
    since.write_cursor(model.profile.dir, 0, now=time.time() - 3600)
    viewer = T.Tui(model, view="dashboard")
    viewer.dash.local_machine = HERE
    viewer.dash.recap = T._dashboard_recap(model)
    screen = _paint(viewer, *size)
    # 1 the goal (the batch, until versioned goals exist)
    assert "ledger migration · 1 of 6 done" in screen
    # 2 who owns what
    assert "T2" in screen and "claude-1" in screen and "T3" in screen and "codex-1" in screen
    # 3 blocked, and waiting for me
    assert "failed" in screen and "NEEDS YOU (1)" in screen and "worker decision" in screen
    # 4 who is communicating. NOT «please rerun the» as one string: that held
    # only while the fixture's fixed date was TODAY. From the next day the time
    # column reads «17 dec 05:30», the text column is that much narrower, and
    # at 80×24 the line wraps after «please» – the words were all on screen and
    # the test failed two days after it was written. The fixture's date is in
    # the past for good now, so this is the narrow case every run; what is
    # asserted is who spoke, to whom, and the words either side of the wrap.
    assert "friday" in screen and "→codex-1" in screen and "rerun the" in screen
    assert "voided" in screen, "the other speaker's line is on screen too"
    # 5 what happened since
    assert "since" in screen.lower() and ("messages" in screen or "failed" in screen)


@pytest.mark.parametrize("size", [(120, 40), (80, 24), (60, 16)])
def test_needs_you_is_on_screen_at_every_size_and_layout(tmp_path, size, monkeypatch):
    """Pinned under the header: no layout and no screen size can take it away."""
    import json
    (tmp_path / "config.json").write_text(json.dumps({"dashboard_layout": {
        "default": {"panel": "conversation"}, "hidden": ["team", "tasks"]}}))
    screen, _ = _screen(FakeModel(tmp_path / "me"), *size)
    assert "NEEDS YOU" in screen.splitlines()[2]


def test_a_direct_message_between_others_leaves_no_trace(tmp_path):
    """Not its text, its endpoints pairing, its time or its count – in any panel, at either size."""
    import json
    (tmp_path / "config.json").write_text(json.dumps({"dashboard_layout": {
        "default": {"split": "rows", "sizes": [50, 50], "children": [
            {"split": "columns", "sizes": [50, 50], "children": [{"panel": "timeline"}, {"panel": "scene"}]},
            {"split": "columns", "sizes": [50, 50], "children": [{"panel": "conversation"},
                                                                 {"panel": "since_you_left"}]}]}}}))
    model = FakeModel(tmp_path / "me")
    for env in EVENTS:
        model.inbox.record(env)
    since.write_cursor(model.profile.dir, 0)
    for size in ((120, 40), (80, 24)):
        viewer = T.Tui(model, view="dashboard")
        viewer.dash.recap = T._dashboard_recap(model)
        screen = _paint(viewer, *size)
        assert "SECRET" not in screen and "977" not in screen
        assert "codex-1 → friday" not in screen and "codex-1 ──" not in screen
    recap = T._dashboard_recap(model)
    assert recap.counts["messages"] == 2      # the room message and my own DM; not theirs


def test_the_recap_moves_no_read_position(tmp_path):
    """Asking what happened since must leave every unread message unread."""
    model = FakeModel(tmp_path / "me")
    for env in EVENTS:
        model.inbox.record(env)
    since.write_cursor(model.profile.dir, 0)
    before = model.inbox.unread_count()
    T._dashboard_recap(model)
    T._dashboard_recap(model)
    assert model.inbox.unread_count() == before
    T._dashboard_closed(model)
    assert since.read_cursor(model.profile.dir)[0] == model.inbox.last_seq()
    assert model.inbox.unread_count() == before


def test_b_filters_to_blocked_with_the_count_in_the_header(tmp_path):
    """Plan «Show only blocked work»: the panel says how many, and shows only those."""
    model = FakeModel(tmp_path / "me")
    viewer = T.Tui(model, view="dashboard")
    viewer.dash.local_machine = HERE
    viewer.handle(ord("b"))
    screen = _paint(viewer, 120, 40)
    assert "TASKS · blocked (1)" in screen and "T3" in screen
    assert "T2 " not in screen and "T5 " not in screen


def test_p_says_pause_is_not_available_and_changes_nothing(tmp_path):
    """Pausing everybody wants a reason, so the key names the command and does nothing itself."""
    viewer = T.Tui(FakeModel(tmp_path / "me"), view="dashboard")
    viewer.handle(ord("p"))
    assert 'collab pause "reason"' in _paint(viewer, 120, 40)


def test_c_without_a_station_gives_a_reason_not_a_guess(tmp_path, monkeypatch):
    """No station, a remote agent, no selection: each is one line saying why."""
    from collab.client import station_ipc
    monkeypatch.setattr(station_ipc.StationClient, "connect",
                        classmethod(lambda cls, s: (_ for _ in ()).throw(station_ipc.StationNotRunning(s))))
    monkeypatch.setattr("collab.peers.machine_id", lambda: HERE)
    viewer = T.Tui(FakeModel(tmp_path / "me"), view="dashboard")
    viewer.dash.selected = "p_codex"
    assert "no station is running" in D.go_to_agent(viewer)
    viewer.dash.selected = "p_friday"
    assert "not on this machine" in D.go_to_agent(viewer)


def test_c_focuses_the_window_the_station_recorded(tmp_path, monkeypatch):
    """With a station status naming the slot's identity, focus goes through the backend."""
    from collab.client import station_ipc, terminal_backend
    focused = []

    class Station:
        def status(self):
            return {"terminal": {"backend": "tmux", "decision": "tmux", "reason": "ok", "automation": True,
                                 "stop": False, "socket": "/tmp/s", "pane": "%0"},
                    "slots": [{"participant_id": "p_codex", "identity": {
                        "backend": "tmux", "slot": "codex-1", "session": "s_793f", "socket": "/tmp/s",
                        "window": "@2", "pane": "%3", "pid": 42, "stamp": "42\x1f1\x1fb"}}]}

    class Backend:
        def focus(self, identity):
            focused.append(identity.pane)
            return terminal_backend.Outcome(True, "focused codex-1 (%3)")

    monkeypatch.setattr(station_ipc.StationClient, "connect", classmethod(lambda cls, s: Station()))
    monkeypatch.setattr(terminal_backend, "backend_for", lambda ctx, session: Backend())
    monkeypatch.setattr("collab.peers.machine_id", lambda: HERE)
    viewer = T.Tui(FakeModel(tmp_path / "me"), view="dashboard")
    viewer.dash.selected = "p_codex"
    assert D.go_to_agent(viewer) == "focused codex-1 (%3)" and focused == ["%3"]


def test_tab_zoom_and_number_keys_move_focus(tmp_path):
    """Tab cycles the placed panels, 3 jumps to tasks, z zooms the focused one alone."""
    viewer = T.Tui(FakeModel(tmp_path / "me"), view="dashboard")
    viewer.dash.local_machine = HERE
    _paint(viewer, 120, 40)
    viewer.handle(ord("3"))
    assert viewer.dash.focus == "tasks"
    viewer.handle(ord("z"))
    screen = _paint(viewer, 120, 40)
    assert "▶ TASKS" in screen and "─ TEAM" not in screen
    viewer.handle(ord("z"))
    viewer.handle(9)
    assert viewer.dash.focus != "tasks"


def test_an_idle_dashboard_builds_no_frame_twice(tmp_path, monkeypatch):
    """Four frames a second of nothing new must not lay out the panels again.

    The goals poll runs here for real, on its thread. It used to replace `{}`
    with the same nothing spelled in zeros, so the panels were laid out twice
    whenever it landed among these paints: 19 of 40 runs on a quiet machine, 4
    of 40 on a loaded one («10 renders against 5», 2026-12-21). It is sent after
    the first paint and waited for, so that fault fails EVERY run instead of
    some: a read that ends before the first frame hides it. The clock is held
    still because ages on screen move with a 30-second bucket, and a run that
    crossed one was rightly painted again (1 of 200 viewers).
    """
    calls = _count_renders(monkeypatch)
    viewer = T.Tui(FakeModel(tmp_path / "me"), view="dashboard")
    viewer.dash.local_machine = HERE
    now = time.time()
    viewer.dash.goals_at = time.monotonic()             # held back for the first paint only
    _paint(viewer, 120, 40, now=now)
    first = len(calls)
    viewer.dash.goals_at = float("-inf")
    _paint(viewer, 120, 40, now=now)                    # this one sends it
    assert viewer.dash.goals_at > float("-inf"), "the goals poll never ran"
    _settle(viewer)
    for _ in range(20):
        _paint(viewer, 120, 40, now=now)
    assert first > 0 and len(calls) == first


def test_a_step_of_the_scene_lays_out_the_scene_and_nothing_else(tmp_path, monkeypatch):
    """Every panel was, twice a second, for the one that moves. What else a scene is drawn from has to be seen all the same:
    that it is to stand still, and that it is another."""
    from collab.client import scenes
    from collab.config import load_config, save_config

    def set_(**more):
        found = load_config()
        found.update(more)
        save_config(found)
    set_(dashboard_layout={"default": {"split": "rows", "sizes": [30, 70], "children": [{"panel": "scene"}, {"panel": "conversation"}]},
                           "hidden": [], "pinned": ["needs_you"]})
    calls, tick = _count_renders(monkeypatch), [0]
    monkeypatch.setattr(scenes, "frame_tick", lambda *a: tick[0])
    for poll in ("poll_goals", "poll_station", "poll_intakes"):
        monkeypatch.setattr(D, poll, lambda tui: None)
    viewer = T.Tui(FakeModel(tmp_path / "me"), view="dashboard")
    viewer.dash.local_machine = HERE
    now = time.time()
    D.frame(viewer, 120, 40, now=now)                       # which settles which panel has the focus
    first = D.frame(viewer, 120, 40, now=now)
    calls.clear()
    tick[0] = 1
    stepped = D.frame(viewer, 120, 40, now=now)
    assert calls == ["scene"] and stepped != first
    viewer.dash.frame_key = ()
    assert D.frame(viewer, 120, 40, now=now) == stepped, "the same as if all of it had been laid out"
    set_(watch_reduced_motion=True)
    calls.clear()
    D.frame(viewer, 120, 40, now=now)
    tick[0] = 2
    D.frame(viewer, 120, 40, now=now)
    assert calls == ["scene", "conversation"], "it stands still, from the next paint on"
    set_(dashboard_scene="quiet")
    D.frame(viewer, 120, 40, now=now)
    assert calls == ["scene", "conversation"] * 2, "another scene is drawn at once"


def test_a_paint_reads_the_settings_once(monkeypatch, tmp_path):
    """A dozen times, and three files each time: 85% of what an unchanged paint took, four times a second."""
    import threading

    from collab import config
    read = []
    real = config.load_machine_config
    monkeypatch.setattr(config, "load_machine_config", lambda: read.append(threading.get_ident()) or real())
    viewer, seen = T.Tui(FakeModel(tmp_path / "me"), view="dashboard"), []

    def painted(win):
        seen.extend(config.load_config().get("watch_layout") for _ in range(12))
        other = threading.Thread(target=config.load_config)
        other.start()
        other.join()
        raise T.curses.error
    monkeypatch.setattr(viewer, "_draw", painted)
    window = type("W", (), {"refresh": lambda self: None})()
    read.clear()                                            # what building it read
    viewer.draw(window)
    assert read.count(threading.get_ident()) == 1 and len(read) == 2, "another thread reads for itself"
    viewer.draw(window)
    assert read.count(threading.get_ident()) == 2, "the next paint sees what has changed, though the last one failed"


def _count_renders(monkeypatch) -> list:
    from collab.client import panels
    calls = []
    real = panels.render
    monkeypatch.setattr(panels, "render", lambda *a, **k: calls.append(a[0]) or real(*a, **k))
    return calls


def _settle(viewer) -> None:
    """Until no poll is out. A deadline, so a poll that never ends fails here by name."""
    dash, until = viewer.dash, time.monotonic() + 10
    while dash.goals_busy or dash.intakes_busy or dash.station_busy:
        assert time.monotonic() < until, "a dashboard poll did not finish in 10 s"
        time.sleep(.005)


def test_a_poll_that_reads_the_same_answer_again_builds_no_frame(tmp_path, monkeypatch):
    """Catches a poll storing an equal but new dict: with a station or a hub answering, every
    panel was laid out again each ten seconds for a frame identical to the last. The second
    half is the other side: an answer that DID change is drawn at once."""
    from collab.client import goal_delivery, light_http, station_ipc
    held = {"pending": 0, "delivered": 0, "uncertain": [], "unsupported": [], "held": [], "refused": 0}
    station = {"state": "live", "slots": {"a": {"pid": 1}}, "listener_left": [], "uncertain": []}
    open_requests: list = []

    class Client:
        def status(self):
            return dict(station)
    monkeypatch.setattr(goal_delivery, "figures", lambda profile: {
        k: (list(v) if isinstance(v, list) else v) for k, v in held.items()})
    monkeypatch.setattr(station_ipc.StationClient, "connect", classmethod(lambda cls, session: Client()))
    monkeypatch.setattr(station_ipc, "station_dir", lambda session, create=False: tmp_path)
    monkeypatch.setattr(light_http, "get_json", lambda *a, **k: {"intakes": [dict(r) for r in open_requests]})
    calls = _count_renders(monkeypatch)
    viewer = T.Tui(FakeModel(tmp_path / "me"), view="dashboard")
    viewer.dash.local_machine = HERE
    now = time.time()

    def after_every_poll() -> str:
        dash = viewer.dash
        dash.goals_at = dash.station_at = dash.intakes_at = float("-inf")
        _paint(viewer, 400, 40, now=now)                # this paint sends all three
        assert float("-inf") not in (dash.goals_at, dash.station_at, dash.intakes_at)
        _settle(viewer)
        return _paint(viewer, 400, 40, now=now)         # wide: NEEDS YOU is one clipped line

    after_every_poll()
    first = len(calls)
    for _ in range(3):
        after_every_poll()
    # Nor do figures no panel draws: a delivery counted, a slot's process replaced.
    held["delivered"], station["slots"] = 1, {"a": {"pid": 2}}
    after_every_poll()
    assert first > 0 and len(calls) == first

    open_requests.append({"id": "in_77", "requester_id": "p_codex"})
    assert "team request in_77 from codex-1" in after_every_poll()
    held["uncertain"] = [{"goal_id": "g_88", "revision": 1}]
    assert "goal g_88 r1: did it reach you?" in after_every_poll()
    station["journal_error"] = "OperationalError"
    assert "station journal unreadable" in after_every_poll()
    del station["journal_error"]
    held["uncertain"], open_requests[:] = [], []
    screen = after_every_poll()
    assert "g_88" not in screen and "in_77" not in screen and "journal unreadable" not in screen


def test_the_one_second_refresh_of_unchanged_files_builds_no_frame(tmp_path, monkeypatch):
    """Catches the refresh storing a fresh copy of a snapshot nobody rewrote: the panels were
    laid out once a second on a session where nothing moved. The eight-participant budget below
    stubs the refresh, so it could not see it. A snapshot that changed is drawn at once."""
    monkeypatch.setenv("COLLAB_STATE_DIR", str(tmp_path / "state"))
    from collab.client import tui
    stats = {"worker": {"pending": 1}}
    monkeypatch.setattr(tui, "read_stats", lambda profile: {k: dict(v) for k, v in stats.items()})
    profile = FakeModel(tmp_path / "me").profile
    Path(profile.dir).mkdir(parents=True, exist_ok=True)
    model = T.Model(profile)
    model.paths.snapshot.write_text(json.dumps(SNAPSHOT))
    model.refresh_side()
    calls = _count_renders(monkeypatch)
    viewer = T.Tui(model, view="dashboard")
    viewer.dash.local_machine = HERE
    viewer.dash.intakes_gone = True                     # no hub in this test
    now = time.time()
    _paint(viewer, 120, 40, now=now)
    first = len(calls)
    _settle(viewer)
    for _ in range(5):
        model.refresh_side()
        _paint(viewer, 120, 40, now=now)
    assert first > 0 and len(calls) == first
    stats["worker"]["pending"] = 3
    model.refresh_side()
    assert "3 worker decisions pending" in _paint(viewer, 120, 40, now=now)
    model.paths.snapshot.write_text(json.dumps(dict(SNAPSHOT, title="renamed-session")))
    model.refresh_side()
    assert "renamed-session" in _paint(viewer, 120, 40, now=now)


def test_a_snapshot_at_a_reused_address_is_not_taken_for_the_one_drawn(tmp_path):
    """Another view is open: the snapshot is replaced every second and no dashboard is drawn. The
    key held its `id()`, and an address comes back once its object is gone, so the way back could
    show the old frame for up to 30 s (a loop that waited for the address met it in 4 runs of 6).
    Tested by its cause, which is the same every run: what the key refers to stays alive for as
    long as it does, and is let go when a newer one is drawn."""
    class Snapshot(dict):
        """A dict that can be watched."""
    model = FakeModel(tmp_path / "me")
    model.snapshot = Snapshot(SNAPSHOT)
    viewer = T.Tui(model, view="dashboard")
    viewer.dash.local_machine = HERE
    viewer.dash.goals_at = time.monotonic() + 3600
    now = time.time()
    _paint(viewer, 120, 40, now=now)
    drawn = weakref.ref(model.snapshot)
    model.snapshot = Snapshot(SNAPSHOT, title="renamed")
    gc.collect()
    assert drawn() is not None, "its address is free for the next snapshot, and the key would match it"
    assert "renamed" in _paint(viewer, 120, 40, now=now)
    gc.collect()
    assert drawn() is None, "one old snapshot is kept, never two"


def test_what_moves_by_itself_is_drawn_while_every_file_stands_still(tmp_path, monkeypatch):
    """Catches a countdown frozen at its first figure, or a lost record never shown, on a quiet
    session: neither was in the frame key, and only the needless one-second repaint hid it."""
    from collab import diagnostics
    own = {"recording": True, "lost": 0}
    monkeypatch.setattr(diagnostics, "status", lambda: dict(own))
    calls = _count_renders(monkeypatch)
    now = 1_800_000_000.0                               # the start of a 30-second bucket
    model = FakeModel(tmp_path / "me")
    model.status = {"operations": {"queued": 2, "deferred_until": now + 12.5}}
    viewer = T.Tui(model, view="dashboard")
    viewer.dash.local_machine = HERE
    assert "next try in 12s" in _paint(viewer, 400, 40, now=now)
    _settle(viewer)
    first = len(calls)
    _paint(viewer, 400, 40, now=now + 0.25)
    assert len(calls) == first, "the same second was laid out twice"
    assert "next try in 11s" in _paint(viewer, 400, 40, now=now + 1)
    assert "next try" not in _paint(viewer, 400, 40, now=now + 13)
    own["lost"] = 3
    assert "3 records lost" in _paint(viewer, 400, 40, now=now + 13)
    for absurd in (float("inf"), float("nan"), 10 ** 400):      # json reads all three
        model.status = {"operations": {"queued": 2, "deferred_until": absurd}}
        viewer.dash.frame_key = ()
        assert "next try" not in _paint(viewer, 400, 40, now=now + 13)


def test_the_entry_point_is_tui_run_with_view_dashboard():
    """What a bare `collab` calls; `collab watch` keeps its two-pane preset."""
    import inspect
    assert "view" in inspect.signature(T.run).parameters
    assert T.Tui.__new__(T.Tui) is not None
    assert T.Tui(FakeModel(Path("/tmp/collab-none")), view="both").dash is None


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed")
def test_an_idle_dashboard_with_eight_participants_stays_inside_the_plans_budget(tmp_path):
    """By execution: 120×40, eight participants, nothing happening, for ten seconds.

    Plan 4.13 targets: at most 1.0% of a core idle and 45 MiB resident.
    Measured here (WSL2, 2026-12-21, demo model, its one-second refresh
    stubbed), five runs: 3 to 5 clock ticks in 10 s (0.3-0.5% of a core) and
    34.6-39.1 MiB, four of the five within 34.6-34.8. It was 27.8 MiB on
    2026-12-17, before the viewer read anything from a hub by itself. Before
    frame caching the same harness took 0.9% of a core. The bounds below are
    the plan's.
    """
    harness = tmp_path / "dash.py"
    harness.write_text(
        "from collab import demo\nfrom collab.client import tui\n"
        "m = demo.model()\nbase = m.snapshot['participants'][0]\n"
        "m.snapshot['participants'] = [dict(base, id=f'p{i}', name=f'agent-{i}', connected=i % 3 != 0)"
        " for i in range(8)]\n"
        "m.refresh_side = lambda: None\n"
        "raise SystemExit(tui.run(m.profile, view='dashboard', model=m))\n")
    name = f"collab-test-{os.getpid()}-{time.monotonic_ns() % 100000}"
    env = dict(os.environ, COLLAB_CONFIG=str(tmp_path / "config.json"), COLLAB_STATE_DIR=str(tmp_path / "state"),
               COLLAB_HOME=str(tmp_path / "home"), COLLAB_PEERS_DIR=str(tmp_path / "peers"),
               PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"), TERM="xterm-256color")
    env.pop("TMUX", None)

    def call(*args):
        return subprocess.run(["tmux", "-L", name, "-f", "/dev/null", *args], env=env, check=True,
                              capture_output=True, text=True, timeout=5).stdout

    try:
        call("new-session", "-d", "-x", "120", "-y", "40",
             shlex.join(["env", "TERM=xterm-256color", sys.executable, str(harness)]))
        until = time.monotonic() + 10
        while "NEEDS YOU" not in call("capture-pane", "-p") and time.monotonic() < until:
            time.sleep(.1)
        pid = int(call("display-message", "-p", "#{pane_pid}").strip())
        time.sleep(1)                                   # past start-up work
        ticks = lambda: sum(int(x) for x in Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[11:13])
        before, started = ticks(), time.monotonic()
        time.sleep(10)
        used = (ticks() - before) / os.sysconf("SC_CLK_TCK")
        share = used / (time.monotonic() - started)
        rss_kib = int(next(l for l in Path(f"/proc/{pid}/status").read_text().splitlines()
                           if l.startswith("VmRSS")).split()[1])
        assert share <= 0.010, f"{share:.2%} of a core idle"
        assert rss_kib <= 45 * 1024, f"{rss_kib} KiB resident"
    finally:
        subprocess.run(["tmux", "-L", name, "kill-server"], env=env, capture_output=True, timeout=5)
        sock = Path(f"/tmp/tmux-{os.getuid()}") / name
        until = time.monotonic() + 3
        while sock.exists() and time.monotonic() < until:
            if subprocess.run(["tmux", "-L", name, "list-sessions"], env=env,
                              capture_output=True, timeout=5).returncode:
                sock.unlink(missing_ok=True)
            time.sleep(.05)
