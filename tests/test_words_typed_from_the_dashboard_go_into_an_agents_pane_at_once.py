"""A person types into a local agent's pane from the dashboard (D4.3; the owner's word: «local person, type regardless»).

The faults looked for: a way in for anybody but the person at the dashboard; words that wait for a prompt to be free, are
typed twice, or go off as several; words that a shell runs, because the agent had ended; a refusal of an agent that its
person had only started again; and a line that claims more than «typed».

In a real tmux, with a program of an agent's name that writes down what it reads.
"""
from __future__ import annotations

import ast
import contextlib
import os
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

import collab
from collab.client import composer as C
from collab.client import pane_front
from collab.client import pane_typing as T
from collab.client.exclusive import stamp_for
from collab.wake import SHELLS
from whole_lines import written

needs_tmux = pytest.mark.skipif(not shutil.which("tmux") or not shutil.which("ps"), reason="needs tmux and ps")
PROFILE = SimpleNamespace(session_id="s_x", home="/nowhere", dir="/nowhere", name="ann", participant_id="p_a", token="")

#: It asks for pastes to be marked, as the agents do, and writes each read on a line of its own. A second argument: how
#: long it does not read once there is something to read, as an agent that is drawing does not. Three words have it start
#: something, as agents do: an editor and a shell with its own terminal, a tool with pipes. Two more start one whose files
#: cannot be read, as another user's.
AGENT = r'''
import os, select, subprocess, sys, termios, time, tty
before = termios.tcgetattr(0)
tty.setraw(0)
sys.stdout.write("\x1b[?2004h? "); sys.stdout.flush()
with open(sys.argv[1], "a", buffering=1) as log:
    print("up", file=log)
    while True:
        select.select([0], [], [])
        time.sleep(float(sys.argv[2]) if len(sys.argv) > 2 else 0)
        got = os.read(0, 65536)
        if got in (b"\x04", b""):                          # nothing at all: the pane has gone, and `/dev/tty` says it so
            break
        if got == b"!edit":
            subprocess.call([sys.executable, os.path.join(os.path.dirname(sys.argv[0]), "less-known"), sys.argv[1] + ".edited"])
            continue
        if got in (b"!shell", b"!shell+m"):                 # with a group of its own in front, and in the agent's
            termios.tcsetattr(0, termios.TCSANOW, before)
            subprocess.call(["/bin/sh", *(["+m"] if b"+" in got else [])])
            continue
        if got == b"!tool":
            subprocess.Popen(["sleep", "5"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            continue
        if got == b"!edit</dev/tty":                        # as a wrapper of $EDITOR's does
            with open("/dev/tty", "rb") as keys, open("/dev/tty", "wb") as screen:
                subprocess.call([sys.executable, os.path.join(os.path.dirname(sys.argv[0]), "less-known"), sys.argv[1] + ".edited"], stdin=keys, stdout=screen)
            continue
        if got == b"!|less":
            subprocess.run(["less"], input=b"line\n" * 500)
            continue
        if got == b"!stderr":                               # a server with pipes, whose errors go to the terminal
            subprocess.Popen(["sleep", "5"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
            continue
        if got in (b"!theirs", b"!password"):
            # As another user's process looks from here: its files cannot be read. The kernel does that to one that says so.
            theirs = "import ctypes, sys; ctypes.CDLL(None).prctl(4, 0); print('up', file=open(sys.argv[1], 'a'), flush=True); sys.stdin.readline()"
            command = [sys.executable, "-c", theirs, sys.argv[1] + ".theirs"]
            if got == b"!theirs":                           # for as long as this lives, with pipes: an MCP server under sudo
                server = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            else:                                           # with the terminal, for a line of it: sudo's password
                termios.tcsetattr(0, termios.TCSANOW, before)
                subprocess.call(command)
                tty.setraw(0)
            continue
        print(repr(got), file=log)
termios.tcsetattr(0, termios.TCSANOW, before)       # or the shell behind it would run nothing, whatever was typed
'''


class Room:
    """A shell in a pane of a tmux of its own, and agents started in it."""

    def __init__(self, tmp):
        self.tmp, self.socket, self.log = tmp, str(tmp / "t.sock"), tmp / "log"
        self.edited, self.started = tmp / "log.edited", []
        for log in (self.log, self.edited):
            log.write_text("")
        for name in ("codex", "less-known"):
            (tmp / name).write_text(AGENT)
        self.tmux("new-session", "-d", "-x", "100", "-y", "20", "-c", str(tmp), "/bin/sh")
        self.pane = self.tmux("display-message", "-p", "#{pane_id}")
        self.pid = int(self.tmux("display-message", "-p", "#{pane_pid}"))
        self.target = T.Pane("p_c", "codex-1", self.socket, self.pane, self.pid, stamp_for(self.pid).encode(), home="/nowhere/ann", folder=str(tmp))

    def tmux(self, *args):
        return subprocess.run(["tmux", "-S", self.socket, "-f", "/dev/null", *args], capture_output=True, text=True, timeout=10, check=True).stdout.strip()

    def front(self):
        return pane_front.look(self.tmux("display-message", "-p", "-t", self.pane, "#{pane_tty}"))

    def record(self):
        """As the agent does by any command of Collab's."""
        self.target = replace(self.target, agent=stamp_for(self.front().agents[0].pid).encode())

    def start(self, name="codex", slow="", record=True):
        ups = self.log.read_text().count("up")
        self.tmux("send-keys", "-t", self.pane, f"{sys.executable} {self.tmp / name} {self.log} {slow}", "Enter")
        self.until(lambda: self.log.read_text().count("up") > ups)
        self.started += [stamp_for(one.pid) for one in self.front().agents]
        if record and self.front().agents:
            self.record()

    def read(self, log=None):
        return b"".join(ast.literal_eval(line) for line in written(log or self.log).splitlines() if line.startswith("b"))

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
        for one in made.started:                            # behind a shell of its own it outlived the pane
            if one.alive():
                with contextlib.suppress(ProcessLookupError):       # gone since that look, with its pane: as good
                    os.kill(one.pid, signal.SIGKILL)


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
    room.until(lambda: not room.front().agents)
    ran = room.tmp / "ran"
    said = T.type_words(PROFILE, "p_c", f"touch {ran}")
    assert not said.ok and said.state == T.NOT_TYPED and "no agent there" in said.detail and "collab bring" in said.detail and not said.unknown
    assert "a shell (sh)" in said.detail and said.anyway == "", "certain, and so not to be overruled"
    time.sleep(0.3)
    assert not ran.exists()
    room.tmux("send-keys", "-t", room.pane, f"touch {ran}", "Enter")
    room.until(ran.exists)                                  # the control: typed there, it would have run


@needs_tmux
def test_a_program_that_is_no_agent_is_not_typed_into(room):
    """AND NO KEY OVERRULES IT, on a list of shells or not: with `mksh` in the pane one key had it run the words, and `ssh` or
    `docker` may have a shell inside. The first half of the owner's rule is an agent that is there."""
    room.start("less-known")
    name = Path(sys.executable).name
    now = room.front()
    assert not now.agents and now.other is not None and now.other.name == name and name not in SHELLS
    said = T.type_words(PROFILE, "p_c", "hello")
    assert not said.ok and "no agent there" in said.detail and f"is {name}, which would take your words" in said.detail and said.anyway == ""
    for forged in (f"{name}:{now.other.pid}", f"{name}:{now.other.pid}:lines"):
        assert not T.type_words(PROFILE, "p_c", "hello", anyway=forged).ok
    assert room.read() == b""


@pytest.mark.parametrize("name, inside", [("vim", False), ("ssh", True)])
def test_what_may_have_a_shell_inside_is_named_so_before_it_is_overruled(monkeypatch, name, inside):
    front = pane_front.Front((pane_front.Program(7, "codex"),), pane_front.Program(8, name), line_mode=False)
    monkeypatch.setattr(pane_front, "look", lambda tty: front)
    with pytest.raises(T.NotTyped) as no:
        T._look(T.Pane("p_c", "codex-1", "/s", "%1", 7, launched=True), 7, "/dev/pts/0")
    assert ("in a shell inside it" in str(no.value)) is inside and no.value.anyway == f"{name}:8"


@pytest.mark.parametrize("name", ["mksh", "yash", "pwsh", "rbash"])
def test_a_shell_opened_over_the_agent_is_known_by_these_names_too(monkeypatch, name):
    """Missing from the list, one key had it run the words."""
    front = pane_front.Front((pane_front.Program(7, "codex"),), pane_front.Program(8, name), line_mode=False)
    monkeypatch.setattr(pane_front, "look", lambda tty: front)
    with pytest.raises(T.NotTyped) as no:
        T._look(T.Pane("p_c", "codex-1", "/s", "%1", 7, launched=True), 7, "/dev/pts/0")
    assert "would run your words as commands" in str(no.value) and no.value.anyway == ""


@needs_tmux
def test_an_agent_that_is_only_stopped_behind_its_shell_is_not_in_front(room):
    """Ctrl-Z: it lives, and the shell has the keys."""
    room.tmux("send-keys", "-t", room.pane, "set -m", "Enter")
    room.start()
    pid = room.front().agents[0].pid
    os.kill(pid, signal.SIGSTOP)
    try:
        room.until(lambda: not room.front().agents)
        assert "no agent there" in T.type_words(PROFILE, "p_c", "hello").detail
    finally:
        os.kill(pid, signal.SIGKILL)                        # not left to the end of the pane: stopped, it outlived it


@needs_tmux
def test_an_agent_that_is_stopped_behind_a_script_is_not_typed_into(room):
    """A script has no job control: the stopped agent stays «in front», and what is typed would wait unread. (Stopped as the
    pane's own program it does not stay so: tmux wakes it.)"""
    room.tmux("respawn-pane", "-k", "-t", room.pane, "/bin/sh", "-c", f"{sys.executable} {room.tmp / 'codex'} {room.log}; true")
    room.until(lambda: "up" in room.log.read_text())
    room.target = replace(room.target, stamp=stamp_for(int(room.tmux("display-message", "-p", "-t", room.pane, "#{pane_pid}"))).encode())
    pid = room.front().agents[0].pid
    os.kill(pid, signal.SIGSTOP)
    try:
        room.until(lambda: not room.front().agents)
        assert not T.type_words(PROFILE, "p_c", "hello").ok
    finally:
        os.kill(pid, signal.SIGKILL)                        # not left to the end of the pane: stopped, it outlived it


def _rows(room, *names):
    """The processes at the room's terminal whose command line has all of `names`."""
    tty = room.tmux("display-message", "-p", "-t", room.pane, "#{pane_tty}")
    said = subprocess.run(["ps", "-t", tty.removeprefix("/dev/"), "-o", "pid=", "-o", "args="], capture_output=True, text=True, check=False).stdout
    return [int(row.split()[0]) for row in said.splitlines() if all(name in row for name in names)]


@needs_tmux
def test_an_agent_that_its_person_started_again_is_typed_into_and_the_line_says_so(room):
    """Refusing it would be the guard that the owner declined. In the shell it was in, and in its folder."""
    room.start()
    assert "codex, as on record" in T.type_words(PROFILE, "p_c", "one").state
    room.tmux("send-keys", "-t", room.pane, "C-d")
    room.until(lambda: not room.front().agents)
    room.start(record=False)
    said = T.type_words(PROFILE, "p_c", "two")
    assert said.ok and "codex, another process than the one on record" in said.state


@needs_tmux
def test_another_agent_in_that_pane_is_not_taken_for_this_one(room):
    """Somebody else's, started by hand in the shell that this one had. Collab's own mark ties one to it wherever it works."""
    (room.tmp / "other").mkdir()
    room.tmux("send-keys", "-t", room.pane, f"cd {room.tmp / 'other'}", "Enter")
    room.start(record=False)
    said = T.type_words(PROFILE, "p_c", "hello")
    assert not said.ok and "nothing says that it is codex-1" in said.detail and said.anyway == "" and room.read() == b""
    room.tmux("send-keys", "-t", room.pane, "C-d")
    room.until(lambda: not room.front().agents)
    room.tmux("send-keys", "-t", room.pane, "export COLLAB_HOME=/nowhere/ann", "Enter")
    room.start(record=False)
    assert T.type_words(PROFILE, "p_c", "hello").ok


@needs_tmux
@pytest.mark.skipif(not Path("/proc/self/environ").exists(), reason="needs /proc")
def test_an_agent_that_says_it_is_somebody_elses_is_not_this_one_for_working_in_its_folder(room):
    """Two agents of one repository: bob's was started in the shell that ann's had, and ann's words went to it."""
    room.tmux("send-keys", "-t", room.pane, "export COLLAB_HOME=/nowhere/bob", "Enter")
    room.start(record=False)
    said = T.type_words(PROFILE, "p_c", "hello")
    assert not said.ok and "nothing says that it is codex-1" in said.detail and said.anyway == "" and room.read() == b""


@needs_tmux
def test_the_number_of_a_pane_on_a_new_server_is_another_pane(room):
    """Each counts from %0, at the same socket. An agent runs there too: another project's."""
    room.start()
    room.tmux("kill-server")
    room.until(lambda: not _alive(room.pid))
    room.tmux("new-session", "-d", "-x", "100", "-y", "20", "-c", str(room.tmp), "/bin/sh")
    assert room.tmux("display-message", "-p", "#{pane_id}") == room.pane
    room.start(record=False)
    before = room.read()
    said = T.type_words(PROFILE, "p_c", "hello")
    assert not said.ok and "is not the one codex-1 had" in said.detail and said.anyway == "" and room.read() == before
    room.target = replace(room.target, stamp="")
    assert "is not on record" in T.type_words(PROFILE, "p_c", "hello").detail and room.read() == before


def _alive(pid):
    return Path(f"/proc/{pid}").exists()


@needs_tmux
def test_a_pane_that_shares_its_keys_with_the_others_of_its_window_is_not_typed_into(room):
    """The control shows what tmux does with them: a shell beside the agent runs the words."""
    room.start()
    room.tmux("split-window", "-t", room.pane, "/bin/sh")
    room.tmux("set-option", "-w", "-t", room.pane, "synchronize-panes", "on")
    ran = room.tmp / "ran"
    said = T.type_words(PROFILE, "p_c", f"touch {ran}")
    assert not said.ok and "synchronize-panes" in said.detail
    time.sleep(0.3)
    assert not ran.exists()
    room.tmux("send-keys", "-t", room.pane, "-l", "--", f"touch {ran}")
    room.tmux("send-keys", "-t", room.pane, "Enter")
    room.until(ran.exists)


# -- who has the keys ----------------------------------------------------------------------------------------

@needs_tmux
def test_an_editor_opened_from_the_agents_prompt_is_not_typed_into_unless_its_person_says_so_for_that_once(room):
    """Both are in front, and the words were commands to it, on an open file."""
    room.start()
    room.tmux("send-keys", "-t", room.pane, "-l", "!edit")
    room.until(lambda: "up" in room.edited.read_text())
    said = T.type_words(PROFILE, "p_c", "dd")
    name = Path(sys.executable).name
    assert not said.ok and f"{name} has the keys in codex-1's pane" in said.detail and said.anyway.startswith(f"{name}:")
    assert room.read(room.edited) == b""
    assert not T.type_words(PROFILE, "p_c", "dd", anyway=f"{name}:1").ok, "the leave was for another program"
    said = T.type_words(PROFILE, "p_c", "dd", anyway=said.anyway)
    assert said.ok and f"at your word into {name}, not into codex-1" in said.state and "on record" not in said.state
    room.until(lambda: room.read(room.edited) == b"dd\r")
    room.tmux("send-keys", "-t", room.pane, "C-d")
    room.until(lambda: room.front().other is None)
    assert T.type_words(PROFILE, "p_c", "hello").ok, "and with the editor closed it is the agent's again"


@needs_tmux
@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="needs /proc")
@pytest.mark.parametrize("word", ["!edit</dev/tty", pytest.param("!|less", marks=pytest.mark.skipif(not shutil.which("less"), reason="needs less"))])
def test_a_program_that_opened_the_terminal_by_its_other_name_or_ends_a_pipe_is_not_typed_into(room, word):
    """Neither has the terminal's own name as its input, so neither was seen, and the words were commands to it while the line
    said «as on record»."""
    room.start()
    room.tmux("send-keys", "-t", room.pane, "-l", word)
    room.until(lambda: "up" in room.edited.read_text() or _rows(room, "less") and not _rows(room, "less-known"))
    said = T.type_words(PROFILE, "p_c", "dd")
    assert not said.ok and "has the keys in codex-1's pane" in said.detail and said.anyway
    assert room.read(room.edited) == b""


@needs_tmux
def test_a_server_whose_errors_go_to_the_terminal_does_not_have_the_keys(room):
    """THE LIMIT THE OTHER WAY: an MCP server may inherit the agent's errors, and is there for as long as it lives."""
    room.start()
    room.tmux("send-keys", "-t", room.pane, "-l", "!stderr")
    room.until(lambda: _rows(room, "sleep 5"))
    assert room.front().other is None and T.type_words(PROFILE, "p_c", "hello").ok


@pytest.mark.parametrize("name, no_keys", [("codex", True), ("goose", False)])
def test_an_agent_that_reads_lines_is_not_refused_for_being_busy(monkeypatch, name, no_keys):
    """goose's prompt is a line editor's: between two of them its terminal takes whole lines, as a program's does that reads no
    keys at all. The owner declined twice that an agent is refused because it works."""
    front = pane_front.Front((pane_front.Program(7, name),), line_mode=True)
    monkeypatch.setattr(pane_front, "look", lambda tty: front)
    target = T.Pane("p_c", "it", "/s", "%1", 7, launched=True)
    assert pane_front.reads_no_keys(front) is no_keys
    if no_keys:
        with pytest.raises(T.NotTyped):
            T._look(target, 7, "/dev/pts/0")
    else:
        assert T._look(target, 7, "/dev/pts/0") == "goose, as on record"
    assert pane_front.reads_no_keys(pane_front.Front((), pane_front.Program(9, "my-agent"), line_mode=True)) is False, "one not known here"


@needs_tmux
@pytest.mark.skipif(not Path("/proc/self/fd").is_dir() or os.geteuid() == 0, reason="needs /proc, and a user from whom something is hidden")
def test_a_server_of_the_agents_that_runs_as_another_user_keeps_nobody_from_typing(room):
    """`sudo docker run -i …` as an MCP server is there for the agent's whole life, and cannot be asked what it has. Taken for a
    program with the keys, it cost a second key for every draft, and THE LISTENER NEVER WOKE THAT AGENT AGAIN."""
    from collab import wake
    room.start()
    room.tmux("send-keys", "-t", room.pane, "-l", "!theirs")
    theirs = room.tmp / "log.theirs"
    room.until(theirs.exists)
    now = room.front()
    assert now.other is None and now.unseen is not None and now.agents
    with pytest.raises(PermissionError):                    # the control: it is hidden, as another user's would be
        os.readlink(f"/proc/{now.unseen.pid}/fd/0")
    said = T.type_words(PROFILE, "p_c", "hello")
    assert said.ok and "codex, as on record" in said.state
    assert wake._not_to_the_agent(room.tmux("display-message", "-p", "-t", room.pane, "#{pane_tty}")) == ""


@needs_tmux
@pytest.mark.skipif(not Path("/proc/self/fd").is_dir() or os.geteuid() == 0, reason="needs /proc, and a user from whom something is hidden")
def test_a_password_that_another_users_program_waits_for_is_not_given_the_words(room):
    """The case for which such a process was refused at all; one key overrules it, since it may be the agent that reads."""
    room.start()
    room.tmux("send-keys", "-t", room.pane, "-l", "!password")
    theirs = room.tmp / "log.theirs"
    room.until(theirs.exists)
    said = T.type_words(PROFILE, "p_c", "hello")
    name = Path(sys.executable).name
    assert not said.ok and f"{name} runs over codex-1" in said.detail and "password" in said.detail and said.anyway.startswith(f"{name}:")
    said = T.type_words(PROFILE, "p_c", "hello", anyway=said.anyway)
    assert said.ok and f"at your word: {name} may have read it" in said.state and "on record" not in said.state


@needs_tmux
@pytest.mark.parametrize("word", ["!shell", "!shell+m"])
def test_a_shell_opened_over_the_agent_is_never_typed_into(room, word):
    room.start()
    room.tmux("send-keys", "-t", room.pane, "-l", word)
    room.until(lambda: (room.front().other if "+" in word else room.front().shell) is not None)
    ran = room.tmp / "ran"
    said = T.type_words(PROFILE, "p_c", f"touch {ran}")
    time.sleep(0.3)
    assert not said.ok and "would run your words as commands" in said.detail and said.anyway == "" and not ran.exists()


@needs_tmux
def test_an_agents_program_that_reads_no_keys_leaves_no_words_for_the_shell(room):
    """`codex exec …`: the line waited in the terminal, and the shell ran it when that ended. The second half shows it, by the
    leave that a person can give."""
    ran = room.tmp / "ran"
    (room.tmp / "lines").mkdir()
    (room.tmp / "lines" / "codex").write_text("import sys, time\nopen(sys.argv[1], 'a').write('up\\n')\ntime.sleep(float(sys.argv[2]))\n")
    room.start("lines/codex", slow="4")
    said = T.type_words(PROFILE, "p_c", f"touch {ran}")
    assert not said.ok and "codex in codex-1's pane" in said.detail and "takes no keys" in said.detail and said.anyway
    assert "no agent there" not in said.detail
    said = T.type_words(PROFILE, "p_c", f"touch {ran}", anyway=said.anyway)
    assert said.ok and "at your word: codex was not seen to take keys" in said.state and not ran.exists()
    room.until(ran.exists)


@needs_tmux
def test_a_terminal_that_does_not_say_its_mode_is_refused_and_can_be_overruled(room, monkeypatch):
    room.start()
    monkeypatch.setattr(pane_front, "_line_mode", lambda tty: None)
    said = T.type_words(PROFILE, "p_c", "hello")
    assert not said.ok and "may take no keys" in said.detail
    assert T.type_words(PROFILE, "p_c", "hello", anyway=said.anyway).ok


@needs_tmux
def test_an_agent_that_runs_a_tool_or_was_started_by_a_script_is_typed_into(room):
    """THE LIMIT THE OTHER WAY: busy is no reason. A tool has pipes for its input and output, and a script that started the
    agent only waits for it."""
    script = room.tmp / "start.sh"
    script.write_text(f"{sys.executable} {room.tmp / 'codex'} {room.log}\ntrue\n")
    room.tmux("send-keys", "-t", room.pane, f"/bin/sh {script}", "Enter")
    room.until(lambda: "up" in room.log.read_text())
    room.record()
    assert T.type_words(PROFILE, "p_c", "one").ok
    room.tmux("send-keys", "-t", room.pane, "-l", "!tool")
    room.until(lambda: _rows(room, "sleep 5"))
    assert room.front().other is None and T.type_words(PROFILE, "p_c", "two").ok


@needs_tmux
def test_an_agent_that_ends_while_the_listener_is_waited_for_is_not_typed_into(room):
    """Looked at before the wait, it was in front; the words went to its shell."""
    import threading

    from collab.client import pane_lock
    room.start()
    ran, held = room.tmp / "ran", threading.Event()

    def listener():
        with pane_lock.typing(room.socket, room.pane):
            held.set()
            time.sleep(0.2)
            room.tmux("send-keys", "-t", room.pane, "C-d")
            room.until(lambda: not room.front().agents)
    other = threading.Thread(target=listener)
    other.start()
    held.wait(5)
    said = T.type_words(PROFILE, "p_c", f"touch {ran}")
    other.join(10)
    time.sleep(0.3)
    assert not said.ok and "no agent there" in said.detail and not ran.exists()


@needs_tmux
def test_a_pane_that_is_gone_and_one_that_cannot_be_told_are_refused_with_the_reason(room, monkeypatch):
    room.start()
    with monkeypatch.context() as patched:
        patched.setattr(pane_front, "look", lambda tty: None)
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
    assert "pane_typing" not in (root / "client/pane_front.py").read_text(encoding="utf-8")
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


def test_what_is_on_record_of_a_pane_is_read_where_it_is_written(tmp_path, monkeypatch):
    """Both records, in the shape that the listener and the station write: which process, whose folder. And the pane of an
    agent that has ended gives way to the one that the agent has armed its wake on since."""
    from collab import wake
    from collab.client import thread_binding
    from collab.client.daemon_files import DaemonPaths
    from collab.client.station_ipc import StationClient
    from collab.client.terminal_backend import WindowIdentity
    from collab.config import SessionProfile
    ann = SessionProfile(session_id="s_x", url="http://127.0.0.1:1", name="ann", host_name="h", token="t", home=str(tmp_path / "ann"),
                         participant_id="p_a", working_path=str(tmp_path / "work"))
    ann.save(make_current=False)
    wake.write_config(DaemonPaths(ann.dir).root, wake.WakeConfig(command=[
        "/usr/bin/collab", "wake", "deliver", "--to", "tmux", "--target", "%3", "--expect-pid", str(os.getpid()), "--expect-command", "codex"]))
    thread_binding.bind_from_wake(ann)
    slot = {"slot": "ann", "participant_id": "p_a", "name": "ann", "identity": WindowIdentity(
        backend="tmux", session="s_x", slot="ann", socket="/s", window="@1", pane="%9", pid=5, stamp="5\x1f1\x1fb").to_dict()}
    state = {}
    monkeypatch.setattr(StationClient, "connect", classmethod(lambda cls, sid: SimpleNamespace(status=lambda: {"slots": [{**slot, **state}]})))
    state["state"] = "joined"
    [pane] = T.known(ann)
    assert (pane.pane, pane.socket, pane.stamp, pane.launched) == ("%9", "/s", "5\x1f1\x1fb", True)
    state["state"] = "exited"
    [pane] = T.known(ann)
    assert (pane.pane, pane.stamp, pane.folder, pane.home, pane.launched) == (
        "%3", stamp_for(os.getpid()).encode(), str(tmp_path / "work"), str(tmp_path / "ann"), False)


def test_a_tmux_of_somebody_else_is_not_asked(tmp_path, monkeypatch):
    from collab.client import tmux_context
    monkeypatch.setattr(tmux_context, "_owned_socket", lambda path: (_ for _ in ()).throw(ValueError("not owned")))
    monkeypatch.setattr(T, "_tmux", lambda *a: pytest.fail("it was asked"))
    with pytest.raises(T.NotTyped, match="gone"):
        T._where(T.Pane("p_c", "codex-1", str(tmp_path / "sock"), "%1", 1))


def test_words_that_were_not_pasted_do_not_stay_in_tmux(room, monkeypatch):
    real = T._tmux
    monkeypatch.setattr(T, "_tmux", lambda socket, *args: (_ for _ in ()).throw(RuntimeError("no")) if args[0] == "paste-buffer" else real(socket, *args))
    with pytest.raises(RuntimeError):
        T._paste(room.socket, room.pane, "one\ntwo")
    assert room.tmux("list-buffers") == ""


# -- in the composer ------------------------------------------------------------------------------------------

@pytest.fixture
def composer(monkeypatch):
    typed = []
    monkeypatch.setattr(T, "type_words", lambda profile, who, text, anyway="": typed.append((who, text, *([anyway] if anyway else []))) or typed.answer)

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


def test_a_refusal_that_can_be_overruled_is_by_one_key_for_that_draft_and_once(composer):
    refused = C.Receipt(False, T.NOT_TYPED, "vim has the keys", anyway="vim:7")
    composer.typed.answer = refused
    _say(composer, "dd")
    # The key first: the notice is cut at its end in a narrow terminal, and the key was the first thing to go.
    assert composer.notice.startswith("not typed: Ctrl-G types it into vim all the same, this once · vim has the keys") and composer.text == "dd"
    composer.handle(C.CTRL_G)
    Room.until(lambda: composer.poll() or not composer.busy)
    assert composer.typed[1:] == [("p_c", "dd", "vim:7")]
    composer.handle(ord("x"))                               # another draft than the one that was refused
    composer.handle(C.CTRL_G)
    composer.poll()
    assert len(composer.typed) == 2 and composer.text == "ddx"
    composer.text, composer.cursor = "", 0
    _say(composer, "dd")
    composer.close()                                        # nor is it remembered
    composer.open()
    composer.field = "text"
    composer.handle(C.CTRL_G)
    assert len(composer.typed) == 3
    composer.text, composer.cursor, composer.typed.answer = "", 0, C.Receipt(False, T.NOT_TYPED, "a shell")
    _say(composer, "ls")
    composer.handle(C.CTRL_G)
    composer.poll()
    assert len(composer.typed) == 4 and "Ctrl-G" not in composer.notice, "what is certain is not to be overruled"


def test_words_for_a_pane_do_not_wait_behind_a_hub_that_does_not_answer(monkeypatch):
    """They came twenty seconds late, into whatever the pane showed by then."""
    import threading
    answers, typed = threading.Event(), []
    monkeypatch.setattr(T, "type_words", lambda profile, who, text, anyway="": typed.append(text) or C.Receipt(True, "typed into pane %5"))
    made = C.Composer(SimpleNamespace(**{**vars(PROFILE), "token": "t"}), snapshot=lambda: {"rooms": ["general"], "participants": []}, local_machine="",
                      send=lambda *a, **kw: answers.wait(10) and C.Receipt(True, "stored by hub"), panes=lambda: [T.Pane("p_c", "codex-1", "", "%5", 1)])
    monkeypatch.setattr(made, "sender_problem", lambda: "")
    try:
        made.open()
        made.destination, made.text = C.Destination("room", "general"), "to the room"
        assert made.submit()
        made.destination, made.text = C.Destination("pane", "p_c", "codex-1"), "to the pane"
        assert made.submit()
        Room.until(lambda: typed == ["to the pane"], 2)
        Room.until(lambda: made.poll() or any(i.state.startswith("typed") for i in made.items), 2)
        assert [i.state for i in made.items] == ["sending", "typed into pane %5"]
    finally:
        answers.set()


def test_a_viewer_that_closes_lets_the_words_have_their_enter(composer, monkeypatch):
    done = []
    monkeypatch.setattr(T, "type_words", lambda profile, who, text, anyway="": time.sleep(0.3) or done.append(text) or C.Receipt(True, "typed"))
    composer.text = "hello"
    assert composer.submit()
    composer.finish()
    assert done == ["hello"]


def test_a_viewer_that_is_not_the_dashboard_offers_no_pane():
    assert not any(d.kind == "pane" for d in C.Composer(PROFILE, snapshot=lambda: {}, local_machine="")._choices())
