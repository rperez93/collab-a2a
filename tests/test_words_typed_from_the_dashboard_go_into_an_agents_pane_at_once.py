"""A person types into a local agent's pane from the dashboard (D4.3; the owner's word: «local person, type regardless»).

The faults looked for: a way in for anybody but the person at the dashboard; words that wait for a prompt to be free, are
typed twice, or go off as several; words that a shell runs, because the agent had ended; a refusal of an agent that its
person had only started again; and a line that claims more than «typed».

In a real tmux, with a program of an agent's name that writes down what it reads.
"""
from __future__ import annotations

import ast
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import collab
from collab.client import composer as C
from collab.client import pane_typing as T

needs_tmux = pytest.mark.skipif(not shutil.which("tmux") or not shutil.which("ps"), reason="needs tmux and ps")
PROFILE = SimpleNamespace(session_id="s_x", home="/nowhere", dir="/nowhere", name="ann", participant_id="p_a", token="")

#: It asks for pastes to be marked, as the agents do, and writes each read on a line of its own. A second argument: how
#: long it does not read once there is something to read, as an agent that is drawing does not.
AGENT = r'''
import os, select, sys, termios, time, tty
before = termios.tcgetattr(0)
tty.setraw(0)
sys.stdout.write("\x1b[?2004h? "); sys.stdout.flush()
with open(sys.argv[1], "a", buffering=1) as log:
    print("up", file=log)
    while True:
        select.select([0], [], [])
        time.sleep(float(sys.argv[2]) if len(sys.argv) > 2 else 0)
        got = os.read(0, 65536)
        if got == b"\x04":
            break
        print(repr(got), file=log)
termios.tcsetattr(0, termios.TCSANOW, before)       # or the shell behind it would run nothing, whatever was typed
'''


class Room:
    """A shell in a pane of a tmux of its own, and agents started in it."""

    def __init__(self, tmp):
        self.tmp, self.socket, self.log = tmp, str(tmp / "t.sock"), tmp / "log"
        self.log.write_text("")
        for name in ("codex", "less-known"):
            (tmp / name).write_text(AGENT)
        self.tmux("new-session", "-d", "-x", "100", "-y", "20", "/bin/sh")
        self.pane = self.tmux("display-message", "-p", "#{pane_id}")
        self.pid = int(self.tmux("display-message", "-p", "#{pane_pid}"))
        self.target = T.Pane("p_c", "codex-1", self.socket, self.pane, self.pid)

    def tmux(self, *args):
        return subprocess.run(["tmux", "-S", self.socket, "-f", "/dev/null", *args], capture_output=True, text=True, timeout=10, check=True).stdout.strip()

    def start(self, name="codex", slow=""):
        ups = self.log.read_text().count("up")
        self.tmux("send-keys", "-t", self.pane, f"{sys.executable} {self.tmp / name} {self.log} {slow}", "Enter")
        self.until(lambda: self.log.read_text().count("up") > ups)

    def read(self):
        return b"".join(ast.literal_eval(line) for line in self.log.read_text().splitlines() if line.startswith("b"))

    @staticmethod
    def until(ready, seconds=8.0):
        end = time.monotonic() + seconds
        while not ready():
            assert time.monotonic() < end, "it never came"
            time.sleep(0.02)


@pytest.fixture
def room(tmp_path, monkeypatch):
    made = Room(tmp_path)
    monkeypatch.setattr(T, "known", lambda profile: [made.target])
    try:
        yield made
    finally:
        subprocess.run(["tmux", "-S", made.socket, "kill-server"], capture_output=True, timeout=10)


@needs_tmux
def test_a_line_is_typed_as_keys_and_entered_by_itself(room):
    room.start()
    said = T.type_words(PROFILE, "p_c", "/compact now; and then;")
    assert said.ok and said.state.startswith(f"typed into pane {room.pane} ") and said.state.endswith("read or begun: not reported")
    room.until(lambda: room.read().endswith(b"\r"))
    assert room.read() == b"/compact now; and then;\r"
    assert repr(b"\r") in room.log.read_text().splitlines(), "the Enter was read together with the words"


@needs_tmux
def test_an_agent_that_reads_a_tenth_of_a_second_late_has_the_enter_apart_from_the_words(room):
    """Two calls of tmux are some milliseconds apart: to a program that is not reading in them, one text with its Enter."""
    room.start(slow="0.1")
    assert T.type_words(PROFILE, "p_c", "hello").ok
    room.until(lambda: room.read().endswith(b"\r"))
    assert repr(b"hello") in room.log.read_text().splitlines(), room.log.read_text()


@needs_tmux
def test_several_lines_are_one_paste_and_one_enter(room):
    room.start()
    assert T.type_words(PROFILE, "p_c", "first\nsecond é\nthird").ok
    room.until(lambda: room.read().endswith(b"\r"))
    assert room.read().replace(b"\r", b"\n") == "\x1b[200~first\nsecond é\nthird\x1b[201~\n".encode()
    assert room.tmux("list-buffers") == "", "the words were left in tmux"


@needs_tmux
def test_words_are_typed_at_once_over_a_draft_and_over_whatever_is_shown(room, monkeypatch):
    """The owner declined the wait. Nothing looks at the screen, so nothing can wait for it."""
    from collab import wake
    monkeypatch.setattr(wake, "_look", lambda *a, **kw: pytest.fail("the screen was looked at"))
    room.start()
    room.tmux("send-keys", "-t", room.pane, "-l", "half a dra")
    room.tmux("copy-mode", "-t", room.pane)                 # and tmux itself has the keys
    began = time.monotonic()
    assert T.type_words(PROFILE, "p_c", "ft").ok
    print(f"\ntyped in {time.monotonic() - began:.2f} s")
    assert time.monotonic() - began < 2.0
    room.until(lambda: room.read().endswith(b"\r"))
    assert room.read() == b"half a draft\r"


@needs_tmux
def test_words_for_an_agent_that_has_ended_are_never_typed_into_its_shell(room):
    room.start()
    room.tmux("send-keys", "-t", room.pane, "C-d")
    room.until(lambda: T._agent_in_front(room.tmux("display-message", "-p", "-t", room.pane, "#{pane_tty}")) is False)
    ran = room.tmp / "ran"
    said = T.type_words(PROFILE, "p_c", f"touch {ran}")
    assert not said.ok and said.state == T.NOT_TYPED and "no agent there" in said.detail and "collab bring" in said.detail and not said.unknown
    time.sleep(0.3)
    assert not ran.exists()
    room.tmux("send-keys", "-t", room.pane, f"touch {ran}", "Enter")
    room.until(ran.exists)                                  # the control: typed there, it would have run


@needs_tmux
def test_a_program_that_is_no_agent_is_not_typed_into(room):
    room.start("less-known")
    assert "no agent there" in T.type_words(PROFILE, "p_c", "hello").detail and room.read() == b""


@needs_tmux
def test_an_agent_that_is_only_stopped_behind_its_shell_is_not_in_front(room):
    """Ctrl-Z: it lives, and the shell has the keys."""
    room.tmux("send-keys", "-t", room.pane, "set -m", "Enter")
    room.start()
    tty = room.tmux("display-message", "-p", "-t", room.pane, "#{pane_tty}")
    assert T._agent_in_front(tty) is True
    rows = subprocess.run(["ps", "-t", tty.removeprefix("/dev/"), "-o", "pid=", "-o", "args="], capture_output=True, text=True, check=True).stdout
    pid = next(int(row.split()[0]) for row in rows.splitlines() if "/codex " in row)
    import os
    import signal
    os.kill(pid, signal.SIGSTOP)
    try:
        room.until(lambda: T._agent_in_front(tty) is False)
        assert "no agent there" in T.type_words(PROFILE, "p_c", "hello").detail
    finally:
        os.kill(pid, signal.SIGKILL)                        # not left to the end of the pane: stopped, it outlived it


@needs_tmux
def test_an_agent_that_is_stopped_behind_a_script_is_not_typed_into(room):
    """A script has no job control: the stopped agent stays «in front», and what is typed would wait unread. (Stopped as the
    pane's own program it does not stay so: tmux wakes it.)"""
    import os
    import signal
    room.tmux("respawn-pane", "-k", "-t", room.pane, "/bin/sh", "-c", f"{sys.executable} {room.tmp / 'codex'} {room.log}; true")
    room.until(lambda: "up" in room.log.read_text())
    tty = room.tmux("display-message", "-p", "-t", room.pane, "#{pane_tty}")
    assert T._agent_in_front(tty) is True
    rows = subprocess.run(["ps", "-t", tty.removeprefix("/dev/"), "-o", "pid=", "-o", "args="], capture_output=True, text=True, check=True).stdout
    pid = next(int(row.split()[0]) for row in rows.splitlines() if row.split()[1] == sys.executable)
    os.kill(pid, signal.SIGSTOP)
    try:
        room.until(lambda: T._agent_in_front(tty) is False)
        assert not T.type_words(PROFILE, "p_c", "hello").ok
    finally:
        os.kill(pid, signal.SIGKILL)                        # not left to the end of the pane: stopped, it outlived it


@needs_tmux
def test_an_agent_that_its_person_started_again_is_typed_into_and_the_line_says_so(room):
    """Refusing it would be the guard that the owner declined."""
    room.target = T.Pane("p_c", "codex-1", room.socket, room.pane, room.pid + 1)
    room.start()
    said = T.type_words(PROFILE, "p_c", "hello")
    assert said.ok and "another process than the one on record" in said.state
    room.until(lambda: room.read() == b"hello\r")


@needs_tmux
def test_a_pane_that_is_gone_and_one_that_cannot_be_told_are_refused_with_the_reason(room, monkeypatch):
    room.start()
    monkeypatch.setattr(T, "_agent_in_front", lambda tty: None)
    assert "cannot be told" in T.type_words(PROFILE, "p_c", "x").detail
    room.target = T.Pane("p_c", "codex-1", room.socket, "%99", 1)
    assert "its pane is gone" in T.type_words(PROFILE, "p_c", "x").detail
    assert "control character (U+001B)" in T.type_words(PROFILE, "p_c", "x\x1b[A").detail
    assert "no pane on record" in T.type_words(PROFILE, "p_z", "x").detail and room.read() == b""


@needs_tmux
def test_one_that_may_have_been_typed_is_not_called_not_typed_and_is_not_tried_again(room, monkeypatch):
    room.start()
    real, calls = T._tmux, []

    def tmux(socket, *args):
        calls.append(args)
        if args[-1] == "Enter":
            raise RuntimeError("tmux did not answer (TimeoutExpired)")
        return real(socket, *args)
    monkeypatch.setattr(T, "_tmux", tmux)
    said = T.type_words(PROFILE, "p_c", "hello")
    assert not said.ok and said.unknown and said.state == "perhaps typed" and "before you type it again" in said.detail
    assert sum("-l" in args for args in calls) == 1


# -- beside the listener ------------------------------------------------------------------------------------

@needs_tmux
def test_a_line_of_the_listeners_is_waited_for_a_second_and_then_typed_beside_and_said(room, monkeypatch):
    """Held for as long as a line of its may take: a person is not kept, and is told."""
    from collab.client import pane_lock
    room.start()
    monkeypatch.setattr(T, "LISTENER", 0.3)
    with pane_lock.typing(room.socket, room.pane) as listener:
        assert listener is True
        began = time.monotonic()
        said = T.type_words(PROFILE, "p_c", "hello")
        assert 0.3 <= time.monotonic() - began < 2.0 and said.ok and "collab's listener was typing there too" in said.state
    room.until(lambda: room.read() == b"hello\r")
    assert "listener" not in T.type_words(PROFILE, "p_c", "again").state


@needs_tmux
def test_a_line_that_is_nearly_done_is_let_finish(room):
    import threading

    from collab.client import pane_lock
    room.start()
    held, order = threading.Event(), []

    def listener():
        with pane_lock.typing(room.socket, room.pane):
            held.set()
            time.sleep(0.3)
            order.append(room.read())
    other = threading.Thread(target=listener)
    other.start()
    held.wait(5)
    said = T.type_words(PROFILE, "p_c", "hello")
    other.join(5)
    assert said.ok and "listener" not in said.state and order == [b""], "the words went in between"


def test_both_sides_have_one_name_for_a_pane_however_its_server_is_spelt(tmp_path, monkeypatch):
    """Under two names there is no lock. And a pane of the same number on another server is another pane."""
    from collab.client import pane_lock
    monkeypatch.setattr(pane_lock, "FILES", 2 ** 60)
    (tmp_path / "a.sock").touch()
    (tmp_path / "b.sock").touch()
    (tmp_path / "link").symlink_to(tmp_path / "a.sock")
    name = pane_lock.path(str(tmp_path / "a.sock"), "%3")
    assert pane_lock.path(str(tmp_path / "link"), "%3") == name == pane_lock.path(str(tmp_path / "." / "a.sock"), "%3")
    assert len({name, pane_lock.path(str(tmp_path / "b.sock"), "%3"), pane_lock.path(str(tmp_path / "a.sock"), "%4")}) == 3


def test_whoever_does_not_wait_is_told_at_once_and_one_that_died_holds_nothing(tmp_path):
    """Two real processes."""
    import threading

    from collab.client import pane_lock
    server = tmp_path / "a.sock"
    server.touch()
    code = ("import sys, time\nfrom collab.client import pane_lock\nwith pane_lock.typing(sys.argv[1], '%3') as got:\n"
            "    print(got, flush=True)\n    time.sleep(60)\n")
    other = subprocess.Popen([sys.executable, "-c", code, str(server)], stdout=subprocess.PIPE, text=True)
    try:
        assert other.stdout.readline().strip() == "True"
        began = time.monotonic()
        with pane_lock.typing(str(server), "%3") as got:
            assert got is False and time.monotonic() - began < 0.1
        began = time.monotonic()
        with pane_lock.typing(str(server), "%3", wait=1.0) as got:
            assert got is False and 1.0 <= time.monotonic() - began < 1.5, "a second, and no longer"
        # KILLED WHILE SOMEBODY WAITS: the system lets go of it, and the one that waits has it.
        threading.Timer(0.3, other.kill).start()
        began = time.monotonic()
        with pane_lock.typing(str(server), "%3", wait=5.0) as got:
            assert got is True and time.monotonic() - began < 2.0
    finally:
        other.kill()
        other.wait()
        other.stdout.close()
    with pane_lock.typing(str(server), "%3") as got:
        assert got is True
    with pane_lock.typing(str(tmp_path / "gone"), "%3") as got:
        assert got is None, "no server, no lock, and no error"


# -- who can cause it, and where the pane comes from -------------------------------------------------------

def test_nothing_but_the_dashboards_composer_leads_here():
    """No route, message, station request, command or listener: there is no request that a participant could forge."""
    root = Path(collab.__file__).parent
    found = {str(path.relative_to(root)) for path in root.rglob("*.py") if "pane_typing" in path.read_text(encoding="utf-8")}
    assert found == {"client/composer.py", "client/dashboard.py"}, found
    asked = {str(path.relative_to(root)) for path in root.rglob("*.py") if "type_words" in path.read_text(encoding="utf-8")}
    assert asked == {"client/composer.py", "client/pane_typing.py"}, asked
    users = {str(path.relative_to(root)) for path in root.rglob("*.py")
             if any(isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "Composer"
                    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))))}
    assert users == {"client/tui.py"}, users


def test_the_pane_is_this_machines_own_record_and_not_what_the_roster_claims(tmp_path, monkeypatch):
    """A participant elsewhere may say that it is on this machine, under any name."""
    from collab import peers, wake
    from collab.client.daemon_files import DaemonPaths
    from collab.client.station_ipc import StationClient, StationNotRunning

    def none(cls, sid):
        raise StationNotRunning(sid)
    monkeypatch.setattr(StationClient, "connect", classmethod(none))
    for home, pane in (("ann", "%3"), ("bob", "%5")):
        root = DaemonPaths(tmp_path / home / "sessions" / "s_x").root
        root.mkdir(parents=True, exist_ok=True)
        wake.write_config(root, wake.WakeConfig(command=["collab", "wake", "deliver", "--to", "tmux", "--target", pane, "--expect-pid", "77"]))
    monkeypatch.setattr(peers, "live_records", lambda session: [
        SimpleNamespace(home=str(tmp_path / "bob"), participant_id="p_b", name="bob"),
        SimpleNamespace(home=str(tmp_path / "mallory"), participant_id="p_m", name="mallory")])
    found = T.known(SimpleNamespace(**{**vars(PROFILE), "home": str(tmp_path / "ann")}))
    assert [(p.participant_id, p.pane, p.pid) for p in found] == [("p_a", "%3", 77), ("p_b", "%5", 77)]


def test_a_tmux_of_somebody_else_is_not_asked(tmp_path, monkeypatch):
    from collab.client import tmux_context
    monkeypatch.setattr(tmux_context, "_owned_socket", lambda path: (_ for _ in ()).throw(ValueError("not owned")))
    monkeypatch.setattr(T, "_tmux", lambda *a: pytest.fail("it was asked"))
    with pytest.raises(T.NotTyped, match="gone"):
        T._where(T.Pane("p_c", "codex-1", str(tmp_path / "sock"), "%1", 1))


# -- in the composer ------------------------------------------------------------------------------------------

@pytest.fixture
def composer(monkeypatch):
    typed = []
    monkeypatch.setattr(T, "type_words", lambda profile, who, text: typed.append((who, text)) or typed.answer)

    class Typed(list):
        answer = C.Receipt(True, "typed into pane %5 10:42 · read or begun: not reported")
    typed = Typed()
    made = C.Composer(PROFILE, snapshot=lambda: {"rooms": ["general"], "participants": []}, local_machine="",
                      send=lambda *a, **kw: pytest.fail("it was sent as a message"), panes=lambda: [T.Pane("p_c", "codex-1", "", "%5", 1)])
    made.typed = typed
    made.open()
    made._destination_key(ord("c"))
    return made


def _say(composer, text):
    composer.field = "text"
    for key in text.encode():
        composer.handle(key)
    composer.handle(10)
    composer.poll()
    Room.until(lambda: composer.poll() or not composer.busy)


def test_the_destination_says_what_it_does_and_the_line_what_was_typed_and_where(composer):
    assert composer.destination == C.Destination("pane", "p_c", "codex-1")
    assert "to: codex-1 · TYPED INTO ITS PANE on this machine" in composer.lines(160)[0][0]
    _say(composer, "run the q3 test")
    assert composer.typed == [("p_c", "run the q3 test")]
    line = next(text for text, _ in composer.lines(200) if "%5" in text)
    assert "«run the q3 test»" in line and "read or begun: not reported" in line


@pytest.mark.parametrize("unknown, words", [(False, "not typed: no agent there"), (True, "perhaps typed: no agent there")])
def test_what_was_refused_stays_in_the_composer(composer, unknown, words):
    composer.typed.answer = C.Receipt(False, T.NOT_TYPED, "no agent there", unknown=unknown)
    _say(composer, "run it")
    assert composer.text == "run it" and words in composer.notice and len(composer.typed) == 1


def test_a_viewer_that_is_not_the_dashboard_offers_no_pane():
    assert not any(d.kind == "pane" for d in C.Composer(PROFILE, snapshot=lambda: {}, local_machine="")._choices())
