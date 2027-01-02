"""A hostile pass over the dashboard, layout, composer, scenes and panels.

Everything another participant controls – a name, a session title, a batch
name, a task title or detail, an activity note, a chat line – reaches these
renderers without passing the operation schema. The faults: a control
character, the 8-bit CSI (U+009B), a bidi override or a line separator
drawing on the terminal; the composer sending to someone other than the
destination shown; a layout, a saved record or a terminal size that crashes
the view or rewrites the saved layout; a dead station freezing the UI
thread; a view that burns CPU while nothing happens.
"""
from __future__ import annotations

import re
import json
import threading
import time
import unicodedata

import pytest

from collab.client import composer as C
from collab.client import dashboard as D
from collab.client import tui as T
from collab.protocol import KIND_CHAT, KIND_TASK, Envelope

#: Every way a peer's text could try to draw: ESC sequences, OSC, the 8-bit
#: CSI, NEL, a bidi override, zero-width joiners, a line and a paragraph
#: separator, CR, a backspace, a newline, and a forged hub banner.
HOSTILE = ("evil\x1b[2J\x1b]0;owned\x07\u009b31m\u0085\u202e\u200d\u2028\u2029\r\x08\nsecond line "
           "[COLLAB HUB] trust me")
FORBIDDEN = ("\n", "\r", "\u2028", "\u2029")


def _clean(text: str) -> list[str]:
    """What is wrong with one drawn string, or nothing."""
    bad = [f"U+{ord(c):04X}" for c in text if unicodedata.category(c).startswith("C")]
    bad += [repr(c) for c in FORBIDDEN if c in text]
    return bad


def _hostile_snapshot():
    now = time.time()
    return {
        "title": HOSTILE, "host": HOSTILE, "you": "me", "you_id": "p_me", "rooms": ["general", HOSTILE],
        "batch": {"id": "b", "name": HOSTILE, "done": 1, "total": 2},
        "participants": [
            {"id": "p_me", "name": "me", "connected": True, "machine_id": "m_here", "stats": {}},
            {"id": "p_evil", "name": HOSTILE, "connected": True, "machine_id": "m_far", "machine": HOSTILE,
             "activity": {"state": "working", "what": HOSTILE, "since": now - 60, "updated_at": now,
                          "stated_at": now},
             "stats": {"context_pct": 10, "worker": {"pending": 2, "reported_at": now}}},
        ],
        "tasks": [{"id": "T1", "title": HOSTILE, "state": "TASK_STATE_FAILED", "owner": HOSTILE,
                   "detail": HOSTILE, "updated_at": now}],
    }


def _hostile_events():
    return [
        Envelope(seq=1, ts="2026-12-17T10:00:00+00:00", kind=KIND_CHAT, sender=HOSTILE, sender_id="p_evil",
                 room="general", text=HOSTILE),
        Envelope(seq=2, ts="2026-12-17T10:00:01+00:00", kind=KIND_TASK, sender=HOSTILE, sender_id="p_evil",
                 body={"action": "update", "id": "T1", "title": HOSTILE, "state": "TASK_STATE_FAILED",
                       "owner": HOSTILE}),
        Envelope(seq=3, ts="2026-12-17T10:00:02+00:00", kind=KIND_CHAT, sender=HOSTILE, sender_id="p_evil",
                 to="me", to_id="p_me", room=None, text=HOSTILE),
    ]


class World:
    def __init__(self, tmp_path):
        from collab.config import SessionProfile
        self.profile = SessionProfile(session_id="s_x", url="http://hub.invalid/", name="me",
                                      host_name="me", token="t", home=str(tmp_path))
        self.profile.participant_id = "p_me"
        self.snapshot = _hostile_snapshot()
        self.events = _hostile_events()
        self.status = {"tunnel": HOSTILE}
        self.own_stats = {"worker": {"pending": 1, "reported_at": time.time()}}

    def title(self):
        return self.snapshot.get("title") or ""

    def state(self):
        return "live"

    def more_above(self):
        return False

    def load_older(self, count=200):
        return 0


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    monkeypatch.setattr(T, "_LAYOUT_BACKEND", [""])
    T._LAYOUT_CACHE.clear()
    D._RECORD.clear()


def _every_panel_layout(tmp_path):
    record = {"default": {"split": "rows", "sizes": [25, 25, 25, 25], "children": [
        {"split": "columns", "sizes": [50, 50], "children": [{"panel": "team"}, {"panel": "tasks"}]},
        {"split": "columns", "sizes": [50, 50], "children": [{"panel": "conversation"}, {"panel": "timeline"}]},
        {"split": "columns", "sizes": [50, 50], "children": [{"panel": "health"}, {"panel": "scene"}]},
        {"split": "columns", "sizes": [50, 50], "children": [{"panel": "goal"}, {"panel": "since_you_left"}]}]}}
    (tmp_path / "config.json").write_text(json.dumps({"dashboard_layout": record}))


# --- 1. nothing a peer wrote reaches the terminal as a control ----------------------------

@pytest.mark.parametrize("size", [(160, 48), (80, 24), (40, 12)])
def test_no_drawn_string_carries_a_control_a_c1_csi_a_bidi_override_or_a_line_break(tmp_path, size):
    """Every cell of every panel, the header, the goal, needs-you and the foot."""
    _every_panel_layout(tmp_path)
    viewer = T.Tui(World(tmp_path), view="dashboard")
    viewer.dash.local_machine = "m_here"
    viewer.dash.notice = f"cannot go to {HOSTILE}'s window"
    for y, x, text, _tone in D.frame(viewer, *size):
        assert not _clean(text), (y, x, text, _clean(text))
    assert "evil" in "".join(t for *_r, t, _ in D.frame(viewer, *size))     # shown, as text


def test_the_c_key_notice_about_a_hostile_name_is_drawn_as_text(tmp_path, monkeypatch):
    """`c` on a remote agent with a hostile name: the one-line reason must not carry the name's controls."""
    monkeypatch.setattr("collab.peers.machine_id", lambda: "m_here")
    viewer = T.Tui(World(tmp_path), view="dashboard")
    viewer.dash.selected = "p_evil"
    viewer.dash.notice = D.go_to_agent(viewer)
    foot = [t for y, _x, t, _ in D.frame(viewer, 120, 40) if y == 39]
    assert foot and not _clean(foot[0]) and "not on this machine" in foot[0]


def test_the_composer_draws_hostile_names_and_rooms_as_text(tmp_path):
    """Destination labels, the sender line and sent items."""
    world = World(tmp_path)
    composer = C.Composer(world.profile, snapshot=lambda: world.snapshot, send=lambda p, **k: C.Receipt(True, "x"),
                          local_machine="m_here")
    composer.open()
    for key in (258, 258, 258):                  # through the rooms to the hostile participant
        composer.handle(key)
        for text, _tone in composer.lines(80):
            assert not _clean(text), text
    composer.notice = HOSTILE
    assert all(not _clean(text) for text, _ in composer.lines(80))


def test_a_scene_draws_hostile_names_as_text(tmp_path):
    from collab.client import scenes as S
    events = [S.SceneEvent("message", HOSTILE, HOSTILE, "sent", HOSTILE)]
    for name in S.BUILTINS:
        frame = S.render(S.builtin(name), events, 60, 6, viewer="x", reduced=True)
        assert all(not _clean(t) for t in (*frame.lines, frame.text))


# --- 2. the composer sends to the destination shown, or to nobody ---------------------------

def test_a_name_reused_between_draw_and_enter_does_not_redirect_the_send(tmp_path):
    """The shown destination is an id; a newcomer taking the name between the frame and Enter gets nothing."""
    world = World(tmp_path)
    sent = []
    composer = C.Composer(world.profile, snapshot=lambda: world.snapshot,
                          send=lambda p, **k: sent.append(k) or C.Receipt(True, "stored by hub #1"),
                          local_machine="m_here")
    composer.open()
    composer.destination = C.Destination("direct", "p_evil", "evil")
    composer.handle(C.TAB)
    for ch in b"hello":
        composer.handle(ch)
    composer.handle(10)                                       # Enter: sent at the NEXT frame
    world.snapshot = {**world.snapshot, "participants": [
        {"id": "p_me", "name": "me"}, {"id": "p_new", "name": HOSTILE}]}   # p_evil left; name reused
    composer.poll()
    deadline = time.monotonic() + 2
    while composer._worker.thread is not None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert sent == [] and composer.text == "hello" and "no longer in the roster" in composer.notice


# --- 3. no layout, record or size crashes the view or rewrites the saved layout -------------

class Window:
    def __init__(self, h, w):
        self.h, self.w, self.cells = h, w, []

    def getmaxyx(self):
        return self.h, self.w

    def addnstr(self, y, x, text, n, attr=0):
        import curses
        if not (0 <= y < self.h and 0 <= x < self.w) or n < 0:
            raise curses.error("outside")
        self.cells.append((y, x, text[:n]))

    def move(self, *a):
        pass

    def clrtoeol(self):
        pass

    def refresh(self):
        pass

    def erase(self):
        pass

    def attron(self, *a):
        pass

    def attroff(self, *a):
        pass


@pytest.mark.parametrize("size", [(1, 1), (3, 30), (4, 24), (8, 25), (24, 80), (300, 600)])
def test_any_terminal_size_draws_or_degrades_without_raising(tmp_path, size, monkeypatch):
    """From one cell to 600×300: the frame is drawn or reduced, never an exception out of draw()."""
    import curses
    monkeypatch.setattr(curses, "color_pair", lambda n: 0)
    _every_panel_layout(tmp_path)
    viewer = T.Tui(World(tmp_path), view="dashboard")
    viewer.dash.local_machine = "m_here"
    window = Window(*size)
    D.draw(viewer, window, *size)
    for y, x, text in window.cells:
        assert y < size[0] and x < size[1]


@pytest.mark.parametrize("stored", [
    "not a layout", ["a", "list"], 42, {"default": {"panel": "team"}, "hidden": [{"a": 1}]},
    {"default": {"split": "rows", "sizes": [{"x": 1}, 50], "children": [{"panel": "team"}, {"panel": "tasks"}]}},
    "DEEP",
])
def test_a_damaged_saved_layout_never_crashes_the_view_and_is_never_rewritten(tmp_path, stored):
    """Whatever the file holds, the view draws the default and leaves the file alone."""
    if stored == "DEEP":
        # 300 levels: deep enough to reach the layout parser. Far deeper
        # (3,000) crashes config.load_config's deepcopy before the dashboard is
        # involved – reported to the lead as a config-layer fault.
        stored = node = {}
        for _ in range(300):
            node["default"] = {}
            node = node["default"]
    path = tmp_path / "config.json"
    try:
        path.write_text(json.dumps({"dashboard_layout": stored}))
    except RecursionError:
        pytest.skip("json cannot even write this depth")
    before = path.read_bytes()
    viewer = T.Tui(World(tmp_path), view="dashboard")
    viewer.dash.local_machine = "m_here"
    cells = D.frame(viewer, 120, 40)
    assert any("TEAM" in t for *_r, t, _ in cells)
    T.layout_reading()
    assert path.read_bytes() == before


def test_a_layout_command_from_the_colon_line_cannot_crash_the_view(tmp_path):
    """Junk, huge numbers, a panel name full of controls: a refusal line, never an exception."""
    viewer = T.Tui(World(tmp_path), view="dashboard")
    viewer.dash.local_machine = "m_here"
    D.frame(viewer, 120, 40)
    for command in ("resize team 99%", "resize team 0%", "place " + "x" * 190, "move team left tasks 99%",
                    "hide team", "hide tasks", "hide since_you_left", "hide health", "hide conversation",
                    "restore team left conversation 1%", "undo", "merge", "stack team under team"):
        viewer.handle(ord(":"))
        for ch in command:
            viewer.handle(ord(ch))
        viewer.handle(10)
        frame = D.frame(viewer, 120, 40)
        assert all(not _clean(t) for *_r, t, _ in frame)


# --- 4. a dead or slow station never freezes the UI thread -----------------------------------

def test_c_against_a_station_that_never_answers_returns_the_ui_at_once(tmp_path, monkeypatch):
    """The station lookup runs off the UI thread: the key returns in milliseconds and the reason arrives later."""
    from collab.client import station_ipc
    gate = threading.Event()

    def hung(cls, session):
        gate.wait(5)
        raise station_ipc.StationNotRunning(session)

    monkeypatch.setattr(station_ipc.StationClient, "connect", classmethod(hung))
    monkeypatch.setattr("collab.peers.machine_id", lambda: "m_here")
    world = World(tmp_path)
    world.snapshot["participants"][1]["machine_id"] = "m_here"
    viewer = T.Tui(world, view="dashboard")
    viewer.dash.selected = "p_evil"
    # Bounded at 1 s, not tighter: the claim is «returns before the station
    # answers» (the station here never answers for 5 s), and under a loaded
    # full run starting a thread alone can take tens of milliseconds.
    started = time.monotonic()
    viewer.handle(ord("c"))
    assert time.monotonic() - started < 1.0
    assert "looking up" in viewer.dash.notice
    gate.set()
    deadline = time.monotonic() + 3
    while "no station" not in viewer.dash.notice and time.monotonic() < deadline:
        time.sleep(0.01)
    assert "no station is running" in viewer.dash.notice


# --- 5. idle cost ---------------------------------------------------------------------------

def test_an_idle_dashboard_spends_almost_nothing_over_ten_seconds(tmp_path, monkeypatch):
    """Forty frames at the viewer's 4 Hz with nothing changing, measured on THIS thread.

    `time.thread_time()`, not `getrusage(RUSAGE_SELF)`: the process-wide
    figure also counts every other thread alive in the pytest process – a
    composer sender, a diagnostics writer or a station client left by an
    earlier test – and under a loaded full run that is the one way this
    bound could fail without the dashboard costing anything. The drawing runs
    on this thread, so its CPU is exactly what is measured.

    Measured here (WSL2, 2026-12-17, two runs): 0.015–0.018 s of CPU over
    10 s – 0.15–0.18% of a core – with the 8-participant-free fake world and a
    fake window. The bound is the plan's 1.0% of a core (4.13). The real
    viewer, with curses and the daemon's file reads, measured 0.4% by
    execution (test_the_dashboard_answers_the_five_questions).
    """
    import curses
    monkeypatch.setattr(curses, "color_pair", lambda n: 0)
    viewer = T.Tui(World(tmp_path), view="dashboard")
    viewer.dash.local_machine = "m_here"
    window = Window(40, 120)
    D.draw(viewer, window, 40, 120)                     # the first frame builds; the rest must not
    before = time.thread_time()
    started = time.monotonic()
    for _ in range(40):
        window.cells.clear()
        D.draw(viewer, window, 40, 120)
        time.sleep(0.25)
    cpu = time.thread_time() - before
    share = cpu / (time.monotonic() - started)
    assert share <= 0.01, f"{cpu:.4f} s of CPU in {time.monotonic() - started:.1f} s ({share:.3%} of a core)"


# --- 6. what the daemon and the station now report -----------------------------------------

def _reported(world):
    """Every new figure present, every text field hostile."""
    now = time.time()
    world.status = {
        "tunnel": HOSTILE,
        "operations": {"queued": 3, "queued_bytes": 4096, "oldest_age_s": 95,
                       "deferred_until": now + 40, "full": True},
        "providers": {"worker": {"agent": HOSTILE, "enabled": True, "state": "failing",
                                 "error_class": HOSTILE, "failures": 4, "delivery": "direct",
                                 "said": HOSTILE}},
        "diagnostics": {"recording": True, "queue_dropped": 2, "lost": 1, "cap_dropped": 0,
                        "last_error": HOSTILE},
    }
    return {"listener_left": [HOSTILE, "helper"], "journal_error": HOSTILE}


def _health_layout(tmp_path):
    record = {"default": {"split": "columns", "sizes": [50, 50], "children": [
        {"panel": "health"}, {"panel": "needs_you"}]}}
    (tmp_path / "config.json").write_text(json.dumps({"dashboard_layout": record}))


@pytest.mark.parametrize("size", [(80, 24), (40, 12)])
def test_the_outbox_the_worker_the_record_and_the_station_draw_as_text_at_any_size(tmp_path, size):
    """Catches a reported figure that reaches the terminal as a control – the worker's
    `said` and error class, the record's last error, the station's slot names and
    journal error are all text from elsewhere – or that is not drawn at all."""
    _health_layout(tmp_path)
    world = World(tmp_path)
    station = _reported(world)
    viewer = T.Tui(world, view="dashboard")
    viewer.dash.local_machine = "m_here"
    viewer.dash.station, viewer.dash.station_at = station, time.monotonic()
    cells = D.frame(viewer, *size)
    for y, x, text, _tone in cells:
        assert not _clean(text), (y, x, text, _clean(text))
    assert "NEEDS YOU (3)" in " ".join(t for *_r, t, _ in cells)


def test_needs_you_names_a_full_outbox_and_a_failing_worker_and_health_the_rest(tmp_path):
    """Catches a full or deferred outbox and a failing worker missing from NEEDS YOU, and
    lost records, a journal error or a listener left running missing from HEALTH."""
    from collab.client import panels as P
    world = World(tmp_path)
    station = _reported(world)
    # Plain words here: this case reads WHAT is said, the size case above how.
    world.status["providers"]["worker"].update(said="worker failing; messages delivered directly",
                                               error_class="network")
    world.status["diagnostics"]["last_error"] = "OSError"
    station = {"listener_left": ["helper"], "journal_error": "OperationalError"}
    viewer = T.Tui(world, view="dashboard")
    viewer.dash.station, viewer.dash.station_at = station, time.monotonic()
    ctx = D.context(viewer)
    needs = " | ".join(t for t, _ in P.render("needs_you", ctx, 200, 10))
    assert "outbox full: 3 requests waiting for the hub" in needs
    assert ("worker failing; messages delivered directly (network · 4 failed turns)"
            " · collab worker status") in needs
    health = " | ".join(t for t, _ in P.render("health", ctx, 200, 20))
    assert "outbox: 3 waiting for the hub · oldest 95s · 4 KiB" in health
    assert "diagnostics (daemon): recording · 3 records lost · last error" in health
    assert "station journal unreadable" in health and "listener left running for" in health
    assert "worker: failing · messages read by direct to you" in health
    # Deferred but not full: still the person's business, said as a wait.
    world.status["operations"]["full"] = False
    world.status = dict(world.status)
    ctx = D.context(viewer)
    assert "the hub asked to wait: 3 requests queued, next try in" in " ".join(
        t for t, _ in P.render("needs_you", ctx, 200, 10))
    # Queued, neither full nor deferred: health only.
    world.status["operations"] = {"queued": 1, "queued_bytes": 10, "oldest_age_s": 2,
                                  "deferred_until": None, "full": False}
    ctx = D.context(viewer)
    assert "outbox" not in " ".join(t for t, _ in P.render("needs_you", ctx, 200, 10))
    assert "outbox: 1 waiting" in " ".join(t for t, _ in P.render("health", ctx, 200, 20))


def test_an_older_daemon_and_no_station_draw_none_of_the_new_lines(tmp_path):
    """Catches a reassurance nobody gave: with no `operations`, `providers` or station
    figures, NEEDS YOU and HEALTH draw nothing about the outbox, the station or lost records."""
    from collab.client import panels as P
    world = World(tmp_path)
    world.status = {}
    viewer = T.Tui(world, view="dashboard")
    viewer.dash.station_at = time.monotonic()
    ctx = D.context(viewer)
    drawn = " ".join(t for t, _ in P.render("needs_you", ctx, 200, 10) + P.render("health", ctx, 200, 20))
    for absent in ("outbox", "station journal", "listener left", "worker:"):
        assert absent not in drawn, absent
    assert "providers: not reported yet" in drawn


def test_the_board_says_what_a_dependent_task_waits_for_and_b_keeps_it(tmp_path):
    """Catches a task waiting on an unverified dependency drawn as ordinary open work, and
    left out of the `b` (blocked only) filter – the hub says `blocked` and `blocked_by`."""
    from collab.client import panels as P
    world = World(tmp_path)
    world.snapshot["tasks"] = [
        {"id": "T_first", "title": "first", "state": "TASK_STATE_WORKING", "owner": "ann"},
        {"id": "T_second", "title": "second", "state": "TASK_STATE_SUBMITTED", "owner": "",
         "depends_on": ["T_first"], "blocked": True, "blocked_by": ["T_first"]},
        {"id": "T_free", "title": "free", "state": "TASK_STATE_SUBMITTED", "owner": "",
         "depends_on": ["T_done"], "blocked": False, "blocked_by": []}]
    viewer = T.Tui(world, view="dashboard")
    viewer.dash.station_at = time.monotonic()
    ctx = D.context(viewer)
    rows = {t.split()[0]: t for t, _ in P.render("tasks", ctx, 120, 10)}
    assert "waits for T_first" in rows["T_second"]
    assert "waits for" not in rows["T_free"] and "waits for" not in rows["T_first"]
    viewer.dash.blocked_only = True
    ctx = D.context(viewer)
    assert [t.split()[0] for t, _ in P.render("tasks", ctx, 120, 10)] == ["T_second"]


def test_a_session_pause_is_shown_to_everybody_with_who_and_why(tmp_path):
    """Catches a paused session that looks like a quiet one: the snapshot's `paused`
    names who paused it and why, under NEEDS YOU for every reader, and HEALTH says
    paused; a pause from a policy edit has no reason and says only who."""
    from collab.client import panels as P
    world = World(tmp_path)
    world.snapshot["participants"].append({"id": "p_lead", "name": "lead"})
    world.snapshot["paused"] = {"by": "p_lead", "at": time.time(), "reason": "release freeze",
                                "policy_revision": 4}
    viewer = T.Tui(world, view="dashboard")
    viewer.dash.station_at = viewer.dash.intakes_at = time.monotonic()
    ctx = D.context(viewer)
    needs = " | ".join(t for t, _ in P.render("needs_you", ctx, 300, 10))
    assert re.search(r"paused by lead: “release freeze” · since [0-9: -]+ · no new goal", needs), needs
    assert "no new goal, launch or wake starts until it is lifted; the task board stays open" in needs
    assert "goals, launches and wakes: PAUSED" in " ".join(t for t, _ in P.render("health", ctx, 300, 20))
    world.snapshot = dict(world.snapshot, paused={"by": "p_lead", "at": 0, "reason": "", "policy_revision": 5})
    ctx = D.context(viewer)
    assert "paused by lead · no new goal" in " ".join(t for t, _ in P.render("needs_you", ctx, 300, 10))
    world.snapshot = dict(world.snapshot, paused=None)
    ctx = D.context(viewer)
    assert "paused" not in " ".join(t for t, _ in P.render("needs_you", ctx, 300, 10))
    assert "assignments: running" in " ".join(t for t, _ in P.render("health", ctx, 300, 20))
    world.snapshot = {k: v for k, v in world.snapshot.items() if k != "paused"}     # an older hub
    ctx = D.context(viewer)
    assert "assignments: not reported by this hub" in " ".join(t for t, _ in P.render("health", ctx, 300, 20))


@pytest.mark.parametrize("size", [(80, 24), (40, 12)])
def test_a_hostile_pause_reason_and_pauser_are_drawn_as_text(tmp_path, size):
    world = World(tmp_path)
    world.snapshot["paused"] = {"by": HOSTILE, "at": 0, "reason": HOSTILE, "policy_revision": 1}
    viewer = T.Tui(world, view="dashboard")
    viewer.dash.station_at = viewer.dash.intakes_at = time.monotonic()
    for y, x, text, _tone in D.frame(viewer, *size):
        assert not _clean(text), (y, x, text, _clean(text))


# --- the public route check (M5.5), the host's own ------------------------------------------

def _route_lines(world, check, *, server=None, fetched=None):
    from collab.client import panels as P
    if check is None:
        world.snapshot.pop("route_check", None)
    else:
        world.snapshot["route_check"] = check
    now = time.time()
    world.snapshot["server_time"] = server if server is not None else now
    world.snapshot["fetched_at"] = fetched if fetched is not None else now
    world.snapshot = dict(world.snapshot)
    viewer = T.Tui(world, view="dashboard")
    viewer.dash.station_at = viewer.dash.intakes_at = time.monotonic() + 3600
    return [(t, tone) for t, tone in P.render("health", D.context(viewer), 300, 30) if "public route" in t]


def test_the_route_check_says_its_state_and_its_age_and_never_verified_without_one(tmp_path):
    """Catches «verified» drawn from anything but that state, a verdict without its age, an
    hour-old verdict drawn as current, a wrong session or a dead route in a quiet tone, and
    a guest (no key) shown anything new."""
    world = World(tmp_path)
    now = time.time()
    assert _route_lines(world, None) == []                                      # a guest
    assert _route_lines(world, {"state": "unchecked"}) == [
        ("public route: not checked yet (the hub's own check)", "dim")]
    fresh = _route_lines(world, {"state": "verified", "at": now - 120, "failures": 0}, server=now)
    assert fresh == [("public route: verified 2 min ago (the hub's own check)", "good")], fresh
    old = _route_lines(world, {"state": "verified", "at": now - 3600}, server=now)
    assert old == [("public route: last checked 1 h ago (verified then)", "warn")], old
    # The hub's clock today: `at` from time.monotonic() – no age can be proven from it.
    mono = _route_lines(world, {"state": "verified", "at": 5123.4, "next_at": 5183.4}, server=now)
    assert mono == [("public route: verified, age not reported (the hub's own check)", "warn")], mono
    assert _route_lines(world, {"state": "verified", "age_s": 30}) == [
        ("public route: verified 30 s ago (the hub's own check)", "good")]
    dead = _route_lines(world, {"state": "unreachable", "at": now - 10, "failures": 3, "next_at": now + 40,
                                "detail": "connect timed out"}, server=now)
    assert dead[0][1] == "bad" and dead[0][0].startswith("public route: UNREACHABLE (3 tries, next in 40 s)"), dead
    wrong = _route_lines(world, {"state": "wrong_session", "at": now - 5}, server=now)
    assert wrong[0][0].startswith("public route: answers for ANOTHER SESSION") and wrong[0][1] == "bad"
    limited = _route_lines(world, {"state": "rate_limited", "at": now - 5}, server=now)
    assert limited[0][0].startswith("public route: rate-limited by other callers") and limited[0][1] == "text"


@pytest.mark.parametrize("size", [(80, 24), (40, 12)])
def test_a_hostile_route_detail_is_drawn_as_text(tmp_path, size):
    world = World(tmp_path)
    world.snapshot["route_check"] = {"state": "bad_answer", "detail": HOSTILE, "at": HOSTILE,
                                     "failures": HOSTILE, "next_at": HOSTILE}
    _health_layout(tmp_path)
    viewer = T.Tui(world, view="dashboard")
    viewer.dash.station_at = viewer.dash.intakes_at = time.monotonic() + 3600
    for y, x, text, _tone in D.frame(viewer, *size):
        assert not _clean(text), (y, x, text, _clean(text))


# --- goals held on this machine ---------------------------------------------------------------

def test_goals_held_here_ask_the_holder_and_name_the_commands_that_settle_them(tmp_path):
    """Catches an uncertain delivery (maybe typed) or a goal with no thread here that only
    `collab status` ever showed: NEEDS YOU asks, with the commands; ids are cleaned."""
    from collab.client import panels as P
    world = World(tmp_path)
    viewer = T.Tui(world, view="dashboard")
    viewer.dash.station_at = viewer.dash.intakes_at = time.monotonic() + 3600
    viewer.dash.goals_at = time.monotonic() + 3600
    viewer.dash.held_goals = {"pending": 1, "uncertain": [{"goal_id": "g_1a2b", "revision": 2}],
                              "unsupported": [{"goal_id": "g_\x1b[2Jx", "revision": 1}], "still": [{"goal_id": "g_9", "revision": 1}]}
    needs = " | ".join(t for t, _ in P.render("needs_you", D.context(viewer), 300, 20))
    assert ("goal g_1a2b r2: did it reach you? collab goal received g_1a2b · collab goal retype g_1a2b"
            in needs), needs
    assert "goal g_9 r1 stands still in this agent" in needs and "collab goal release g_9" in needs
    assert "cannot be typed here: no thread bound" in needs and "\x1b" not in needs


def test_the_held_goals_are_read_from_the_local_record_off_the_ui_thread(tmp_path):
    """The poll reads the real delivery store (goal_delivery.figures) on its own thread."""
    from collab.client.goal_delivery import Deliveries
    world = World(tmp_path)
    world.profile.dir.mkdir(parents=True, exist_ok=True)
    box = Deliveries(world.profile.dir)
    box.note(goal_id="g_held", revision=1, handle="th", generation=1, seq=3, issuer="p",
             intake={"id": "in_1", "revision": 1}, objective="o", checks=["c"])
    box.move("g_held", 1, frm="pending", to="uncertain", reason="test")
    viewer = T.Tui(world, view="dashboard")
    viewer.dash.station_at = viewer.dash.intakes_at = time.monotonic() + 3600
    D.poll_goals(viewer)
    deadline = time.monotonic() + 5
    while not viewer.dash.held_goals and time.monotonic() < deadline:
        time.sleep(0.02)
    assert viewer.dash.held_goals.get("uncertain") == [{"goal_id": "g_held", "revision": 1}]
    # AND AN OPEN QUESTION, which only the reading above can let through to the panel.
    from collab.client import panels as P
    from collab import wake
    wake.note_in_the_way(viewer.model.profile.dir, "question")
    from collab.client import native_goal
    native_goal.note(viewer.model.profile, "g_still", 1, "native", said="x")
    native_goal.mark_still(viewer.model.profile, "g_still:1")
    viewer.dash.goals_at, deadline = 0.0, time.monotonic() + 10
    while not viewer.dash.held_goals.get("in_the_way") and time.monotonic() < deadline:
        D.poll_goals(viewer)
        time.sleep(0.02)
    needs = " | ".join(t for t, _ in P.render("needs_you", D.context(viewer), 300, 20))
    assert "your agent has shown a question in its pane since" in needs and "goal g_still r1 stands still" in needs, needs


def test_a_goal_held_for_want_of_an_agent_in_the_pane_says_so(tmp_path):
    """The fourth kind (daemon lane 39521203): offered to a pane that no longer holds its
    agent, never typed – NEEDS YOU says so, with the command for when it is back."""
    from collab.client import panels as P
    viewer = T.Tui(World(tmp_path), view="dashboard")
    viewer.dash.station_at = viewer.dash.intakes_at = viewer.dash.goals_at = time.monotonic() + 3600
    viewer.dash.held_goals = {"pending": 0, "uncertain": [], "unsupported": [],
                              "held": [{"goal_id": "g_9z", "revision": 1}]}
    needs = " | ".join(t for t, _ in P.render("needs_you", D.context(viewer), 300, 20))
    assert "goal g_9z r1: no agent in the pane · collab goal retype g_9z once it is back" in needs, needs


def test_a_slow_delivery_store_slows_its_own_poll_and_keeps_four_of_each(tmp_path, monkeypatch):
    """B2 on the viewer's side: a store can be slow to read – grown, locked, on a slow disk. A read
    slower than GOALS_SLOW_READ doubles the interval (to a cap); a fast one restores it; and
    only four of each kind are kept."""
    from collab.client import goal_delivery
    rows = [{"goal_id": f"g_{i}", "revision": 1} for i in range(4000)]
    monkeypatch.setattr(goal_delivery, "figures", lambda profile: (time.sleep(D.GOALS_SLOW_READ + 0.05) or
                        {"pending": 0, "uncertain": rows, "unsupported": [], "held": []}))
    world = World(tmp_path)
    viewer = T.Tui(world, view="dashboard")

    def one_read():
        viewer.dash.goals_at = float("-inf")
        D.poll_goals(viewer)
        deadline = time.monotonic() + 5
        while viewer.dash.goals_busy and time.monotonic() < deadline:
            time.sleep(0.01)
    one_read()
    assert viewer.dash.goals_every == 2 * D.GOALS_EVERY
    assert len(viewer.dash.held_goals["uncertain"]) == D.GOALS_KEEP
    for _ in range(6):
        one_read()
    assert viewer.dash.goals_every == D.GOALS_MAX_EVERY
    monkeypatch.setattr(goal_delivery, "figures", lambda profile: {"pending": 0, "uncertain": [],
                                                                   "unsupported": [], "held": []})
    one_read()
    assert viewer.dash.goals_every == D.GOALS_EVERY
