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
    keys = [d.key for d in C.choices(_snapshot(), _profile(tmp_path))]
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
    composer.handle(10)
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
    composer.handle(10)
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
    composer.handle(10)
    assert not send.calls and composer.text == "still there?"
    assert "no longer in the roster" in composer.notice


def test_a_sender_the_hub_does_not_confirm_is_refused(tmp_path):
    """A viewer whose profile id differs from the hub's you_id must not speak for someone."""
    send = Recorder()
    composer, _ = _composer(tmp_path, snap=_snapshot(you_id="p_somebody_else"), send=send)
    composer.open()
    composer.handle(C.TAB)
    _type(composer, "hi")
    composer.handle(10)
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
    composer.handle(10)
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
        composer.handle(10)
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
    composer.handle(10)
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
    composer.handle(10)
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
        call("send-keys", "Enter")
        expect("stored by hub #42")
        sent = (tmp_path / "sent.txt").read_text()
        assert "'to_id': 'p_codex'" in sent and "'text': 'ping @x q'" in sent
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
