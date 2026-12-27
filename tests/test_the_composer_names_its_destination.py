"""The viewer's composer: where a message goes is visible, chosen, and kept by id.

The faults these prevent are the ones a person cannot see after the fact: a
message that went to the wrong participant because a name changed, a «sent»
that was never stored, a draft lost to a refused send, a viewer that quit
because the message contained a «q».
"""
from __future__ import annotations

import curses
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import threading
import time

import pytest

from collab.client import composer as C
from collab.client import tui as T
from collab.config import SessionProfile
from collab.protocol import KIND_CHAT, Envelope

HERE = "machine-id-local-0001"
THERE = "machine-id-remote-002"


def _profile(tmp_path, name="claude-1", pid="p_me"):
    profile = SessionProfile(session_id="s", url="http://hub.invalid/", name=name,
                             host_name="host", token="t", home=str(tmp_path))
    profile.participant_id = pid
    return profile


def _snapshot(**changes):
    snap = {"you_id": "p_me", "rooms": ["general", "design"], "participants": [
        {"id": "p_me", "name": "claude-1", "machine_id": HERE},
        {"id": "p_codex", "name": "codex-1", "machine_id": HERE},
        {"id": "p_friday", "name": "friday", "machine_id": THERE, "machine": "machine-3f2a91"},
        {"id": "p_ghost", "name": "ghost", "machine_id": ""},
    ]}
    snap.update(changes)
    return snap


class Recorder:
    """A send function that records each call and answers as told."""

    def __init__(self, receipt=None, gate=None):
        self.calls = []
        self.receipt = receipt or C.Receipt(True, "stored by hub #7 · recipient status unknown")
        self.gate = gate
        self.thread_names = []
        self.entered = threading.Event()

    def __call__(self, profile, **kwargs):
        self.thread_names.append(threading.current_thread().name)
        self.entered.set()
        if self.gate is not None:
            self.gate.wait(5)
        self.calls.append(kwargs)
        return self.receipt


def _composer(tmp_path, snap=None, send=None):
    state = {"snap": snap if snap is not None else _snapshot()}
    composer = C.Composer(_profile(tmp_path), snapshot=lambda: state["snap"],
                          send=send or Recorder(), local_machine=HERE)
    return composer, state


def _type(composer, text):
    for byte in text.encode("utf-8"):
        composer.handle(byte)


def _enter(composer):
    """Enter, then the frame that follows it: a send happens at the next poll."""
    composer.handle(10)
    composer.poll()


def _settle(composer, seconds=3.0):
    until = time.monotonic() + seconds
    while (composer.busy or composer._worker.thread is not None) and time.monotonic() < until:
        composer.poll()
        time.sleep(.01)
    composer.poll()
    thread = composer._worker.thread
    if thread is not None:
        thread.join(1)


def _choose(composer, key):
    for _ in range(10):
        if composer.destination is not None and composer.destination.key == key:
            return
        composer.handle(curses.KEY_DOWN)
    raise AssertionError(f"{key} is not among the destinations")


# --- the label -----------------------------------------------------------------------

def test_every_destination_names_where_it_goes_and_how():
    """Room, local, remote and unknown each read differently; nothing is implied."""
    snap = _snapshot()
    assert C.label(C.Destination("room", "general", "general"), snap, HERE) == "to: room general"
    assert C.label(C.Destination("direct", "p_codex", "codex-1"), snap, HERE) == "to: codex-1 (local) · direct"
    assert C.label(C.Destination("direct", "p_friday", "friday"), snap, HERE) == \
        "to: friday (REMOTE machine-3f2a91) · direct"
    assert C.label(C.Destination("direct", "p_ghost", "ghost"), snap, HERE) == \
        "to: ghost (location unknown) · direct"
    assert C.label(None, snap, HERE) == "to: (choose a destination)"


def test_the_destination_line_is_on_screen_before_anything_can_be_sent(tmp_path):
    """Opening the composer shows sender and destination at once, before a key is typed."""
    composer, _ = _composer(tmp_path)
    composer.open()
    head = [text for text, _tone in composer.lines(120) if "to:" in text]
    assert head and "from claude-1" in head[0] and "to: room general" in head[0]


def test_yourself_is_not_offered_as_a_destination(tmp_path):
    """The roster includes the viewer; messaging yourself is never the intent."""
    keys = [d.key for d in C.choices(_snapshot(), _profile(tmp_path)) if d.kind != "request"]
    assert keys == ["general", "design", "p_codex", "p_friday", "p_ghost"]


# --- choosing and typing ----------------------------------------------------------------

def test_an_at_sign_in_the_text_is_text_and_does_not_redirect(tmp_path):
    """Destinations come from the field, never from parsing «@name» out of the message."""
    composer, _ = _composer(tmp_path)
    composer.open()
    _choose(composer, "p_codex")
    composer.handle(C.TAB)
    _type(composer, "ask @friday about it")
    assert composer.text == "ask @friday about it"
    assert composer.destination.key == "p_codex"


def test_a_letter_in_the_destination_field_jumps_to_that_name(tmp_path):
    """Reaching «friday» must not take a dozen arrow presses."""
    composer, _ = _composer(tmp_path)
    composer.open()
    composer.handle(ord("f"))
    assert composer.destination.key == "p_friday"


def test_a_draft_without_a_destination_is_not_sent(tmp_path):
    """No destination, no send: the draft stays and the person is told what is missing."""
    send = Recorder()
    composer, _ = _composer(tmp_path, snap={"you_id": "p_me", "participants": [], "rooms": []}, send=send)
    composer.open()
    composer.destination = None
    composer.field = "text"
    _type(composer, "hello")
    _enter(composer)
    assert not send.calls and composer.text == "hello"
    assert "choose a destination" in composer.notice


def test_unicode_typed_a_byte_at_a_time_arrives_whole(tmp_path):
    """getch delivers UTF-8 one byte per call; «revisión ✓» must not become mojibake."""
    composer, _ = _composer(tmp_path)
    composer.open()
    composer.handle(C.TAB)
    _type(composer, "revisión ✓")
    assert composer.text == "revisión ✓"


# --- by participant id --------------------------------------------------------------------

def test_a_renamed_participant_does_not_redirect_the_draft(tmp_path):
    """codex-1 renamed to codex-2 and a newcomer called codex-1: the draft follows the id."""
    send = Recorder()
    composer, state = _composer(tmp_path, send=send)
    composer.open()
    _choose(composer, "p_codex")
    composer.handle(C.TAB)
    _type(composer, "rerun the test")
    people = [p for p in _snapshot()["participants"] if p["id"] != "p_codex"]
    people += [{"id": "p_codex", "name": "codex-2", "machine_id": HERE},
               {"id": "p_new", "name": "codex-1", "machine_id": HERE}]
    state["snap"] = _snapshot(participants=people)
    head = next(text for text, _ in composer.lines(200) if "to:" in text)
    assert "to: codex-2 (local, was codex-1) · direct" in head
    _enter(composer)
    _settle(composer)
    assert send.calls == [{"text": "rerun the test", "to": "codex-2", "to_id": "p_codex", "room": ""}]


def test_a_recipient_who_left_is_refused_and_the_draft_kept(tmp_path):
    """The id is gone: no send, no fallback to a namesake, draft intact."""
    send = Recorder()
    composer, state = _composer(tmp_path, send=send)
    composer.open()
    _choose(composer, "p_friday")
    composer.handle(C.TAB)
    _type(composer, "still there?")
    state["snap"] = _snapshot(participants=[p for p in _snapshot()["participants"] if p["id"] != "p_friday"]
                              + [{"id": "p_other", "name": "friday"}])
    _enter(composer)
    assert not send.calls and composer.text == "still there?"
    assert "no longer in the roster" in composer.notice


def test_a_sender_the_hub_does_not_confirm_is_refused(tmp_path):
    """A viewer whose profile id differs from the hub's you_id must not speak for someone."""
    send = Recorder()
    composer, _ = _composer(tmp_path, snap=_snapshot(you_id="p_somebody_else"), send=send)
    composer.open()
    composer.handle(C.TAB)
    _type(composer, "hi")
    _enter(composer)
    assert not send.calls and composer.text == "hi" and "identity" in composer.notice


# --- off the UI thread, confirmed states only -------------------------------------------------

def test_sending_returns_at_once_and_the_network_runs_on_another_thread(tmp_path):
    """A hub that takes seconds must not freeze the viewer: submit is a queue put."""
    gate = threading.Event()
    send = Recorder(gate=gate)
    composer, _ = _composer(tmp_path, send=send)
    composer.open()
    composer.handle(C.TAB)
    _type(composer, "hello")
    started = time.monotonic()
    _enter(composer)
    assert time.monotonic() - started < 0.5      # the gate holds the send for up to 5 s
    assert composer.text == "" and composer.items[-1].state == "sending"
    gate.set()
    _settle(composer)
    assert send.thread_names == ["collab-composer-send"]
    assert composer.items[-1].state == "stored by hub #7 · recipient status unknown"


def test_no_state_claims_delivery_or_reading(tmp_path):
    """Queue success proves submission only; «delivered» or «read» would be invented."""
    for receipt in (C.Receipt(True, "stored by hub #3"), C.Receipt(True, "queued for your worker wo_1"),
                    C.Receipt(False, "not sent", "hub unreachable")):
        composer, _ = _composer(tmp_path, send=Recorder(receipt))
        composer.open()
        composer.handle(C.TAB)
        _type(composer, "x")
        _enter(composer)
        _settle(composer)
        shown = " ".join(text for text, _ in composer.lines(200)).lower()
        assert "delivered" not in shown and " read" not in shown and "seen" not in shown


def test_a_failed_send_restores_the_draft_and_says_why(tmp_path):
    """The words typed are not lost to a hub that refused them."""
    composer, _ = _composer(tmp_path, send=Recorder(C.Receipt(False, "not sent", "hub unreachable")))
    composer.open()
    _choose(composer, "p_codex")
    composer.handle(C.TAB)
    _type(composer, "important")
    _enter(composer)
    _settle(composer)
    assert composer.text == "important" and composer.destination.key == "p_codex"
    assert "hub unreachable" in composer.notice and composer.items[-1].failed


def test_a_failure_does_not_overwrite_a_new_draft_but_keeps_the_old_one(tmp_path):
    """Typing the next message while the first fails: both survive, Ctrl-R brings the first back."""
    gate = threading.Event()
    composer, _ = _composer(tmp_path, send=Recorder(C.Receipt(False, "not sent", "hub unreachable"), gate=gate))
    composer.open()
    composer.handle(C.TAB)
    _type(composer, "first")
    _enter(composer)
    _type(composer, "second")
    gate.set()
    _settle(composer)
    assert composer.text == "second" and "Ctrl-R" in composer.notice
    for _ in "second":
        composer.handle(127)
    composer.handle(C.CTRL_R)
    assert composer.text == "first"


def test_a_full_queue_refuses_and_keeps_the_draft(tmp_path):
    """Eight sends behind a silent hub is the limit; the ninth waiting is refused, not piled."""
    gate = threading.Event()
    send = Recorder(gate=gate)
    composer, _ = _composer(tmp_path, send=send)
    composer.open()
    composer.handle(C.TAB)
    try:
        # The first send is in the thread's hands before the queue is filled,
        # so the count below does not depend on scheduling.
        _type(composer, "first")
        accepted = composer.submit()
        assert send.entered.wait(2)
        for n in range(C.QUEUE_SIZE + 3):
            _type(composer, f"m{n}")
            accepted += composer.submit()
            if composer.text:
                break
        assert composer.text and "too many sends" in composer.notice
        # One in the thread's hands, QUEUE_SIZE waiting.
        assert accepted == C.QUEUE_SIZE + 1
    finally:
        gate.set()
        _settle(composer, 5)


def test_escape_closes_and_keeps_the_draft_and_destination(tmp_path):
    """Esc is «not now», never «discard»."""
    composer, _ = _composer(tmp_path)
    composer.open()
    _choose(composer, "p_friday")
    composer.handle(C.TAB)
    _type(composer, "half a thought")
    composer.handle(C.ESC)
    assert not composer.is_open
    composer.open()
    assert composer.text == "half a thought" and composer.destination.key == "p_friday"


# --- the send path itself, against a real hub -------------------------------------------------

def test_a_direct_message_is_stored_by_id_on_a_real_hub(live_server, tmp_path):
    """By id through /messages/by-id: the hub commits it to that principal and returns its seq."""
    from collab.client.hub_client import HubClient
    store = live_server["store"]
    bob = store.add_participant("bob", "bob-token")
    profile = SessionProfile(session_id="s_test", url=live_server["base"], name="alice",
                             host_name="alice", token=live_server["host_token"], home=str(tmp_path))
    with HubClient(live_server["base"], live_server["host_token"]) as client:
        receipt = C.send_chat(profile, "check the failing test", to="bob", to_id=bob.id, client=client)
        room = C.send_chat(profile, "for everyone", room="general", client=client)
    assert receipt.ok and receipt.state.startswith("stored by hub #")
    assert receipt.state.endswith("recipient status unknown")
    assert room.ok and room.state.startswith("stored by hub")
    seq = int(receipt.state.split("#")[1].split()[0])
    stored = [e for e in store.history(limit=50) if e.seq == seq]
    assert stored and stored[0].to_id == bob.id and stored[0].text == "check the failing test"


def test_a_message_over_the_limit_is_refused_locally_in_the_hubs_words(tmp_path):
    """The same refusal `collab send` gives, before any network."""
    from collab.protocol import MAX_MESSAGE, message_refusal
    text = "x" * (MAX_MESSAGE + 1)
    receipt = C.send_chat(_profile(tmp_path), text, room="general", client=object())
    assert not receipt.ok and receipt.detail == message_refusal(text)


def test_with_a_worker_enabled_the_text_goes_to_its_outbox(tmp_path, monkeypatch):
    """While a worker is this participant's voice, a direct post would race it (cmd_send)."""
    from collab import worker
    from collab.client import onboard
    sent = []
    monkeypatch.setattr(worker.Store, "enabled", lambda self: True)
    monkeypatch.setattr(worker.Store, "send", lambda self, text, **kw: sent.append((text, kw)) or "wo_9")
    monkeypatch.setattr(onboard, "ensure_daemon", lambda *a, **k: None)
    receipt = C.send_chat(_profile(tmp_path), "via the worker", to="codex-1", to_id="p_codex",
                          client=object())
    assert receipt.ok and receipt.state == "queued for your worker wo_9"
    assert sent == [("via the worker", {"to": "codex-1", "to_id": "p_codex", "room": ""})]


# --- inside the viewer ----------------------------------------------------------------------

class FakeModel:
    def __init__(self, tmp_path, n=60):
        self.profile = _profile(tmp_path)
        self.events = [Envelope(seq=i + 1, ts="2026-12-17T10:00:00+00:00", kind=KIND_CHAT,
                                sender="alice", body={"text": f"message {i + 1}"}) for i in range(n)]
        self.snapshot = _snapshot()
        self.status = {}

    def more_above(self):
        return False

    def load_older(self, count=200):
        return 0

    def load_start(self):
        pass


def test_q_inside_the_composer_is_a_letter_not_quit(tmp_path):
    """A message containing «q» must not close the viewer."""
    tui = T.Tui(FakeModel(tmp_path))
    assert tui.handle(ord("m")) and tui.composer.is_open
    tui.handle(C.TAB)
    assert tui.handle(ord("q")) is True
    assert tui.composer.text == "q"


def test_outside_the_composer_the_old_keys_still_work(tmp_path):
    """`g` jumps to the top and `q` quits once the composer is closed."""
    tui = T.Tui(FakeModel(tmp_path))
    tui._chat_rows = tui._conversation(80)
    tui.chat.rows, tui.chat.total = 10, len(tui._chat_rows)
    tui.chat.to_end()
    tui.handle(ord("m"))
    tui.handle(C.ESC)
    tui.handle(ord("g"))
    assert tui.chat.offset == 0
    assert tui.handle(ord("q")) is False


def test_typing_a_message_does_not_lay_the_conversation_out_again(tmp_path, monkeypatch):
    """The composer must not cost the viewer a layout per keystroke (test_tui_cost's budget)."""
    calls = []
    real = T.conversation_rows
    monkeypatch.setattr(T, "conversation_rows",
                        lambda *a, **k: calls.append(1) or real(*a, **k))
    tui = T.Tui(FakeModel(tmp_path))
    tui._conversation(80)
    tui.handle(ord("m"))
    tui.handle(C.TAB)
    for ch in "a fairly long message typed one key at a time":
        tui.handle(ord(ch))
        tui._conversation(80)
    assert len(calls) == 1


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed")
def test_in_a_real_terminal_the_composer_shows_its_destination_and_the_hubs_receipt(tmp_path):
    """Keys through a real tmux pty into curses: m, a destination, text with «q» and «@», Enter."""
    harness = tmp_path / "viewer.py"
    harness.write_text(f'''
import time
from collab import demo
from collab.client import composer, tui
m = demo.model()
m.profile.participant_id = "p_me"
m.snapshot["you_id"] = "p_me"
m.snapshot["rooms"] = ["general"]
m.snapshot["participants"] = [
    {{"id": "p_me", "name": "claude-1"}},
    {{"id": "p_codex", "name": "codex-1", "machine_id": "{HERE}"}}]
def fake(profile, **kw):
    open({str(tmp_path / "sent.txt")!r}, "w").write(repr(kw))
    return composer.Receipt(True, "stored by hub #42 · recipient status unknown")
composer.send_chat = fake
composer.Composer.__init__.__kwdefaults__.update(send=fake, local_machine="{HERE}")
m.refresh_side = lambda: None
raise SystemExit(tui.run(m.profile, view="chat", model=m))
''')
    name = f"collab-test-{os.getpid()}-{time.monotonic_ns() % 100000}"
    env = dict(os.environ, COLLAB_CONFIG=str(tmp_path / "config.json"),
               COLLAB_STATE_DIR=str(tmp_path / "state"), COLLAB_HOME=str(tmp_path / "home"),
               COLLAB_PEERS_DIR=str(tmp_path / "peers"),
               PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
               TERM="xterm-256color")
    env.pop("TMUX", None)

    def call(*args):
        return subprocess.run(["tmux", "-L", name, "-f", "/dev/null", *args], env=env, check=True,
                              capture_output=True, text=True, timeout=5).stdout

    def expect(needle):
        until, text = time.monotonic() + 8, ""
        while time.monotonic() < until:
            text = call("capture-pane", "-p")
            if needle in text:
                return text
            time.sleep(.05)
        pytest.fail(f"never showed {needle!r}:\n{text}")

    try:
        call("new-session", "-d", "-x", "120", "-y", "30",
             shlex.join(["env", "TERM=xterm-256color", sys.executable, str(harness)]))
        expect("message")                     # the viewer is up
        call("send-keys", "m")
        expect("to: room general")
        call("send-keys", "c")               # jump to codex-1
        expect("to: codex-1 (local) · direct")
        call("send-keys", "Tab")
        call("send-keys", "-l", "ping @x q")
        expect("ping @x q")
        # A pasted line break arrives in the same burst as the text after it:
        # it must become part of the message, not send half of it.
        call("send-keys", "-l", " and\nmore")
        expect("ping @x q and⏎more")
        assert not (tmp_path / "sent.txt").exists()
        call("send-keys", "Enter")
        expect("stored by hub #42")
        sent = (tmp_path / "sent.txt").read_text()
        assert "'to_id': 'p_codex'" in sent and "'text': 'ping @x q and\\nmore'" in sent
        call("send-keys", "Escape")
        time.sleep(.3)
        assert "to: codex-1" not in call("capture-pane", "-p")    # closed, viewer still alive
    finally:
        subprocess.run(["tmux", "-L", name, "kill-server"], env=env, capture_output=True, timeout=5)
        sock = Path(f"/tmp/tmux-{os.getuid()}") / name
        until = time.monotonic() + 3
        while sock.exists() and time.monotonic() < until:
            if subprocess.run(["tmux", "-L", name, "list-sessions"], env=env,
                              capture_output=True, timeout=5).returncode:
                sock.unlink(missing_ok=True)
            time.sleep(.05)


# --- bursts, closed view, unknown outcomes ------------------------------------------------------

def test_a_pasted_paragraph_is_one_message_not_one_per_line(tmp_path):
    """A paste's newlines arrive as Enters in one burst; only a final Enter sends."""
    send = Recorder()
    composer, _ = _composer(tmp_path, send=send)
    composer.open()
    composer.handle(C.TAB)
    _type(composer, "line one")
    composer.handle(10)                      # same burst: more text follows
    _type(composer, "line two")
    assert composer.text == "line one\nline two" and not send.calls
    _enter(composer)
    _settle(composer)
    assert [c["text"] for c in send.calls] == ["line one\nline two"]


def test_a_failure_after_escape_is_still_on_screen(tmp_path):
    """Closing the composer must not hide that the message did not go."""
    gate = threading.Event()
    composer, _ = _composer(tmp_path, send=Recorder(C.Receipt(False, "not sent", "hub unreachable"), gate=gate))
    composer.open()
    composer.handle(C.TAB)
    _type(composer, "important")
    _enter(composer)
    composer.handle(C.ESC)
    gate.set()
    _settle(composer)
    shown = " ".join(text for text, _ in composer.lines(200))
    assert not composer.is_open and "not sent" in shown and "draft restored" in shown


def test_a_send_with_no_answer_settles_as_unknown_and_a_late_receipt_corrects_it(tmp_path, monkeypatch):
    """«sending» may not stay on screen for ever; and unknown is never called «not sent»."""
    monkeypatch.setattr(C, "STUCK_SECONDS", 0.05)
    gate = threading.Event()
    composer, _ = _composer(tmp_path, send=Recorder(C.Receipt(True, "stored by hub #9"), gate=gate))
    composer.open()
    composer.handle(C.TAB)
    _type(composer, "maybe")
    _enter(composer)
    time.sleep(.1)
    composer.poll()
    item = composer.items[-1]
    assert item.state == "outcome unknown" and composer.text == "maybe"
    assert "check the conversation before resending" in composer.notice
    gate.set()
    _settle(composer)
    assert item.state == "stored by hub #9" and "after all" in composer.notice


def test_a_viewer_in_a_repository_two_agents_share_refuses_to_speak(tmp_path, monkeypatch):
    """The guard `collab send` applies: nothing proves which agent this viewer is."""
    from collab import config
    monkeypatch.delenv("COLLAB_HOME", raising=False)
    monkeypatch.setattr(config, "bound_home", lambda cwd=None: None)
    monkeypatch.setattr(config, "claimed_home", lambda cwd=None: None)
    monkeypatch.setattr(config, "held_homes", lambda cwd=None: [(tmp_path / "a", 1), (tmp_path / "b", 2)])
    send = Recorder()
    composer, _ = _composer(tmp_path, send=send)
    composer.open()
    composer.handle(C.TAB)
    _type(composer, "hi")
    _enter(composer)
    assert not send.calls and composer.text == "hi" and "COLLAB_HOME" in composer.notice


def test_wide_characters_never_run_past_a_narrow_pane(tmp_path):
    """Columns, not characters: twenty kanji are forty columns."""
    from collab.columns import width
    composer, _ = _composer(tmp_path)
    composer.open()
    composer.handle(C.TAB)
    _type(composer, "漢字" * 20)
    for cols in (12, 20, 33):
        for text, _tone in composer.lines(cols):
            assert width(text) < cols, (cols, text)
    assert composer.lines(20)[-1][0].endswith("▏")


def test_a_worker_send_to_an_id_with_no_name_is_still_direct(tmp_path, monkeypatch):
    """Keyed on to_id: an empty name must not turn a direct message into a room one."""
    from collab import worker
    from collab.client import onboard
    sent = []
    monkeypatch.setattr(worker.Store, "enabled", lambda self: True)
    monkeypatch.setattr(worker.Store, "send", lambda self, text, **kw: sent.append(kw) or "wo_1")
    monkeypatch.setattr(onboard, "ensure_daemon", lambda *a, **k: None)
    C.send_chat(_profile(tmp_path), "x", to="", to_id="p_codex", room="general", client=object())
    assert sent == [{"to": "", "to_id": "p_codex", "room": ""}]


def test_a_room_message_on_a_real_hub_carries_the_seq_it_was_stored_under(live_server, tmp_path):
    """The receipt's number is the hub's, checked against what the hub stored."""
    from collab.client.hub_client import HubClient
    profile = SessionProfile(session_id="s_test", url=live_server["base"], name="alice",
                             host_name="alice", token=live_server["host_token"], home=str(tmp_path))
    with HubClient(live_server["base"], live_server["host_token"]) as client:
        receipt = C.send_chat(profile, "for everyone", room="general", client=client)
    seq = int(receipt.state.split("#")[1])
    stored = [e for e in live_server["store"].history(limit=50) if e.seq == seq]
    assert stored and stored[0].text == "for everyone" and stored[0].room == "general"


# --- the send path's bounds, against misbehaving hubs ---------------------------------------------

class FakeHub:
    """A loopback socket that answers a POST the way it is told to."""

    def __init__(self, behave):
        import socket
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.sock.settimeout(10)
        self.base = f"http://127.0.0.1:{self.sock.getsockname()[1]}"
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._serve, args=(behave,), daemon=True)
        self.thread.start()

    def _serve(self, behave):
        try:
            conn, _ = self.sock.accept()
        except OSError:
            return
        with conn:
            conn.settimeout(10)
            data = b""
            while b"\r\n\r\n" not in data:
                data += conn.recv(65536)
            head, _, rest = data.partition(b"\r\n\r\n")
            length = int(next((l.split(b":")[1] for l in head.split(b"\r\n")
                               if l.lower().startswith(b"content-length")), b"0"))
            while len(rest) < length:
                rest += conn.recv(65536)
            try:
                behave(conn, self.stop)
            except OSError:
                pass

    def close(self):
        self.stop.set()
        self.sock.close()
        self.thread.join(5)


def _measure(base, monkeypatch, tmp_path, **bounds):
    from collab.client.hub_client import HubClient
    import resource
    for name, value in bounds.items():
        monkeypatch.setattr(C, name, value)
    before = [resource.getrusage(w) for w in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)]
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    started = time.monotonic()
    with HubClient(base, "t") as client:
        # The compatibility probe is HubClient's own bounded reader, tested
        # with it; these fakes exercise the send's reader alone.
        client._verified_url = client.base_url
        receipt = C.send_chat(_profile(tmp_path), "x", to="bob", to_id="p_bob", client=client)
    wall = time.monotonic() - started
    after = [resource.getrusage(w) for w in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)]
    cpu = sum(a.ru_utime + a.ru_stime - b.ru_utime - b.ru_stime for a, b in zip(after, before))
    growth = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - peak
    return receipt, wall, cpu, growth


def test_a_silent_hub_is_an_unknown_outcome_within_the_read_bound(tmp_path, monkeypatch):
    """The request left; the hub never answered. Unknown, not «not sent», and bounded.

    Measured here (WSL2, 2026-12-17, three runs) with READ_SECONDS at 0.5:
    0.524–0.527 s wall and 0.024–0.026 s CPU.
    """
    hub = FakeHub(lambda conn, stop: stop.wait(10))
    try:
        receipt, wall, cpu, _ = _measure(hub.base, monkeypatch, tmp_path, READ_SECONDS=0.5)
    finally:
        hub.close()
    assert receipt.unknown and receipt.state == "outcome unknown" and not receipt.ok
    assert wall < 2.0, wall
    assert cpu < 0.5, cpu


def test_a_trickling_hub_is_cut_off_at_the_whole_exchange_deadline(tmp_path, monkeypatch):
    """A byte every 0.1 s never trips the silence bound; the total deadline ends it.

    Measured here (WSL2, 2026-12-17, three runs) with SEND_SECONDS at 1.0:
    1.007–1.009 s wall and 0.007–0.008 s CPU.
    """
    def trickle(conn, stop):
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 100000\r\n\r\n")
        while not stop.wait(.1):
            conn.sendall(b" ")
    hub = FakeHub(trickle)
    try:
        receipt, wall, _cpu, _ = _measure(hub.base, monkeypatch, tmp_path, READ_SECONDS=0.5, SEND_SECONDS=1.0)
    finally:
        hub.close()
    assert receipt.unknown and "not at its end after 1 seconds" in receipt.detail
    assert wall < 2.5, wall


def test_a_flooding_hub_is_cut_off_at_the_receipt_cap(tmp_path, monkeypatch):
    """A hub writing without end costs a few milliseconds and no memory growth.

    Measured here (WSL2, 2026-12-17, three runs): 0.006–0.007 s wall,
    0.005–0.006 s CPU, 768–1,024 KiB peak-RSS growth – the reader stops at
    64 KiB plus one chunk, where a buffered read would grow without end.
    """
    def flood(conn, stop):
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n")
        block = b"x" * 65536
        while not stop.is_set():
            conn.sendall(block)
    hub = FakeHub(flood)
    try:
        receipt, wall, cpu, growth = _measure(hub.base, monkeypatch, tmp_path)
    finally:
        hub.close()
    assert receipt.unknown and "exceeded" in receipt.detail
    assert wall < 1.0, wall
    assert cpu < 0.5, cpu
    assert growth < 8 * 1024, growth


@pytest.mark.parametrize("status,unknown", [(409, False), (413, False), (500, True), (503, True)])
def test_a_refusal_is_not_sent_but_a_server_error_is_unknown(tmp_path, monkeypatch, status, unknown):
    """A 4xx was not stored; a 5xx may follow a store that succeeded."""
    def answer(conn, stop):
        body = b'{"detail": "recipient changed"}'
        conn.sendall(b"HTTP/1.1 %d X\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n%s"
                     % (status, len(body), body))
    hub = FakeHub(answer)
    try:
        receipt, *_ = _measure(hub.base, monkeypatch, tmp_path)
    finally:
        hub.close()
    assert receipt.unknown is unknown and not receipt.ok
    assert receipt.state == ("outcome unknown" if unknown else "not sent")
    if not unknown:
        assert "recipient changed" in receipt.detail


def test_an_unreachable_hub_is_not_sent(tmp_path, monkeypatch):
    """Nothing left this machine, so the draft may be resent safely."""
    import socket
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    receipt, *_ = _measure(f"http://127.0.0.1:{port}", monkeypatch, tmp_path)
    assert receipt.state == "not sent" and not receipt.unknown


def test_a_hub_that_fails_the_compatibility_check_is_not_sent(tmp_path):
    """The check runs before any bearer or message leaves, so its failure is «not sent»."""
    from collab.client.hub_client import HubClient

    def not_a_hub(conn, stop):
        conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 2\r\n\r\n{}")
    hub = FakeHub(not_a_hub)
    try:
        with HubClient(hub.base, "t") as client:
            receipt = C.send_chat(_profile(tmp_path), "x", to="bob", to_id="p_bob", client=client)
    finally:
        hub.close()
    assert receipt.state == "not sent" and not receipt.unknown and "nothing was sent" in receipt.detail


def test_a_send_waiting_behind_a_slow_one_is_not_settled_as_unknown(tmp_path, monkeypatch):
    """Its exchange has not begun, so it will be sent: giving its draft back invites a duplicate."""
    monkeypatch.setattr(C, "STUCK_SECONDS", 0.05)
    gate = threading.Event()
    send = Recorder(gate=gate)
    composer, _ = _composer(tmp_path, send=send)
    composer.open()
    composer.handle(C.TAB)
    try:
        _type(composer, "first")
        _enter(composer)
        assert send.entered.wait(2)
        _type(composer, "second")
        _enter(composer)
        time.sleep(.1)
        composer.poll()
        first, second = composer.items[-2:]
        assert first.state == "outcome unknown"          # its exchange began and ran over
        assert second.state == "sending" and composer.text == "first"
    finally:
        gate.set()
        _settle(composer)
    assert [c["text"] for c in send.calls] == ["first", "second"]


def test_after_escape_over_a_draft_q_must_be_pressed_twice(tmp_path):
    """A stray ESC closes the composer; the next «q» must not quit and lose the draft."""
    tui = T.Tui(FakeModel(tmp_path))
    tui.handle(ord("m"))
    tui.handle(C.TAB)
    _type(tui.composer, "half written")
    tui.handle(C.ESC)
    assert tui.handle(ord("q")) is True                 # first q: warned, not quit
    assert "press q again" in tui.composer.notice
    assert tui.handle(ord("q")) is False                # second q: quits


def test_the_quit_guard_is_disarmed_by_any_other_key_and_absent_without_a_draft(tmp_path):
    """The guard covers exactly the key after Esc over a draft, nothing more."""
    tui = T.Tui(FakeModel(tmp_path))
    tui.handle(ord("m"))
    tui.handle(C.TAB)
    _type(tui.composer, "draft")
    tui.handle(C.ESC)
    tui.handle(ord("x"))                                # any key that is not q
    assert tui.handle(ord("q")) is False
    empty = T.Tui(FakeModel(tmp_path))
    empty.handle(ord("m"))
    empty.handle(C.ESC)
    assert empty.handle(ord("q")) is False



# --- the fifth kind: a work request (D4.8) ------------------------------------------------

class RequestRecorder:
    def __init__(self, receipt=None):
        self.calls, self.receipt = [], receipt or C.Receipt(True, "request in_abc recorded (revision 1) · unclaimed")

    def __call__(self, profile, **kwargs):
        self.calls.append(kwargs)
        return self.receipt


def test_a_request_is_its_own_kind_to_the_team_or_to_the_orchestrator(tmp_path):
    """Catches a work request that looks like a message, and an orchestrator offered in a
    session that has none – or offered to itself."""
    snap = _snapshot()
    kinds = [(d.kind, d.key) for d in C.choices(snap, _profile(tmp_path))]
    assert kinds[-1] == ("request", "") and ("request", "p_codex") not in kinds
    assert C.label(C.Destination("request", "", "team"), snap, HERE) == "to: team · private request"
    single = _snapshot(mode="single", orchestrator_id="p_codex")
    assert ("request", "p_codex") in [(d.kind, d.key) for d in C.choices(single, _profile(tmp_path))]
    assert C.label(C.Destination("request", "p_codex", "codex-1"), single, HERE) == \
        "to: orchestrator codex-1 · private request"
    mine = _snapshot(mode="single", orchestrator_id="p_me")
    assert all(d.key != "p_me" for d in C.choices(mine, _profile(tmp_path)))


def test_a_request_goes_through_client_intake_never_chat_and_names_its_id(tmp_path):
    """Catches a request sent as a chat line (its words in the room), and a receipt that
    does not name the request it made."""
    chat, request = RequestRecorder(), RequestRecorder()
    composer = C.Composer(_profile(tmp_path), snapshot=lambda: _snapshot(), send=chat,
                          request=request, local_machine=HERE)
    composer.open()
    composer.destination = C.Destination("request", "", "team")
    composer.field = "text"
    for ch in "fix the q3 report":
        composer.handle(ord(ch))
    _enter(composer)
    _settle(composer)
    assert chat.calls == [] and request.calls == [{"text": "fix the q3 report", "to_id": ""}]
    shown = " ".join(t for t, _ in composer.lines(160))
    assert "to: team · private request" in shown and "request in_abc recorded" in shown


def test_a_request_with_no_answer_names_its_id_and_keeps_the_draft(tmp_path):
    """Catches the fault the review found in `collab intake new`: no answer, the id lost,
    and the same text sent again made a second request. The composer names the id and
    gives the draft back; client.intake sends the SAME request when it is sent again."""
    failing = RequestRecorder(C.Receipt(False, "not answered",
                                        "request in_9f – no answer from the hub; the same command again "
                                        "sends the same request, not a second one", unknown=True))
    composer = C.Composer(_profile(tmp_path), snapshot=lambda: _snapshot(), send=RequestRecorder(),
                          request=failing, local_machine=HERE)
    composer.open()
    composer.destination = C.Destination("request", "", "team")
    composer.field = "text"
    for ch in "fix it":
        composer.handle(ord(ch))
    _enter(composer)
    _settle(composer)
    assert composer.text == "fix it"
    assert "in_9f" in composer.notice and "same request" in composer.notice


def test_send_request_is_client_intake_create(tmp_path, monkeypatch):
    """The one path: `collab intake new`'s own function, with the composer's text and target."""
    from collab.client import intake
    seen = []
    monkeypatch.setattr(intake, "create", lambda profile, text, *, to="", **kw:
                        seen.append((text, to)) or {"id": "in_x1", "revision": 1, "result": "received"})
    receipt = C.send_request(_profile(tmp_path), "fix it", to_id="p_codex")
    assert seen == [("fix it", "p_codex")]
    assert receipt.ok and receipt.state.startswith("request in_x1 recorded (revision 1)")

    def no_answer(profile, text, *, to="", **kw):
        raise intake.IntakeError("no answer from the hub – request in_x2; the same command again "
                                 "sends the same request, not a second one")
    monkeypatch.setattr(intake, "create", no_answer)
    failed = C.send_request(_profile(tmp_path), "fix it")
    assert not failed.ok and failed.unknown and "in_x2" in failed.detail


def test_a_request_refused_before_it_left_is_not_sent_not_unknown(tmp_path, monkeypatch):
    """A4: a request over the schema's 4,000 characters, refused locally, was shown as
    «outcome unknown – check the conversation before resending»."""
    from collab.client import intake
    monkeypatch.setattr(intake, "create", lambda profile, text, *, to="", **kw: (_ for _ in ()).throw(
        intake.IntakeError("not sent: body.text is over 4000 characters")))
    receipt = C.send_request(_profile(tmp_path), "x" * 5000)
    assert not receipt.ok and not receipt.unknown and receipt.state == "not sent", receipt
