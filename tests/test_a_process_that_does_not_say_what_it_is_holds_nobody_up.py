"""One process stood in the kernel and could not be ended (2026-12-27), and everything that asked for its command line stood behind it
for good. Collab asks that of its own ancestors at the start of almost every command.

Two things are held here for each caller: that it comes back, and WHAT IT TAKES THE SILENCE FOR. An ancestor that does not say what
it is was the same as none, and with none an agent passes for a person.

The process that never answers is a stand-in: the read stands on its thread until the test lets it go."""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from collab import compaction, config, consent, hosttool, hub_main, launch_cli, lockfile, memory_cli, owner, process_reads, source_command, wake
from collab.client import auto_start, daemon, exclusive, pane_front, pane_typing, thread_binding, tmux_context

ROOT = Path(__file__).resolve().parent.parent
needs_proc = pytest.mark.skipif(not Path("/proc/self/environ").exists(), reason="reads /proc")
#: What one caller may take, with the machine under load: some of them ask twice.
SOON = 3 * process_reads.SECONDS


@pytest.fixture()
def silent(monkeypatch):
    """`silent.add(pid)`: from now on this one does not answer. Every other is read as it is."""
    real, go, pids = process_reads._fetch, threading.Event(), set()

    def fetch(proc, pid, what, limit, mine):
        if pid in pids and what != "stat":
            go.wait(60)
        return real(proc, pid, what, limit, mine)
    monkeypatch.setattr(process_reads, "_fetch", fetch)
    monkeypatch.setattr(process_reads, "SECONDS", 0.3)
    monkeypatch.setattr(owner, "_SAID", [])
    yield pids
    go.set()
    until = time.monotonic() + 5
    while process_reads._STANDING and time.monotonic() < until:
        time.sleep(0.01)
    assert not process_reads._STANDING


@pytest.fixture()
def child():
    proc = subprocess.Popen([sys.executable, "-c", "import time; print('up', flush=True); time.sleep(60)"], stdout=subprocess.PIPE)
    proc.stdout.readline()
    yield proc.pid
    proc.kill()
    proc.wait()
    proc.stdout.close()


@contextlib.contextmanager
def soon():
    began = time.monotonic()
    yield
    assert time.monotonic() - began < SOON


# --- the reader --------------------------------------------------------------------------------------

@needs_proc
def test_it_says_what_a_process_is_and_an_ended_one_is_no_silence(child):
    assert process_reads.words(child)[1] == "-c" and Path(process_reads.program(child)).name.startswith("python")
    assert b"PATH=" in process_reads.read(child, "environ") and len(process_reads.read(child, "environ", limit=7)) == 7
    with pytest.raises(OSError):
        process_reads.words(2 ** 22 + 7)
    assert not process_reads._STANDING


def test_no_link_is_followed_and_nothing_but_a_file_is_read(tmp_path):
    """Whoever could put a link or a FIFO there would choose what is read, or have the read wait for a writer that never comes."""
    (tmp_path / "7").mkdir()
    (tmp_path / "said").write_bytes(b"somebody else's words")
    (tmp_path / "7" / "environ").symlink_to(tmp_path / "said")
    os.mkfifo(tmp_path / "7" / "cmdline")
    (tmp_path / "7" / "stat").write_bytes(b"its own")
    assert process_reads.read(7, "stat", proc=tmp_path, mine=True) == b"its own"
    for what in ("environ", "cmdline"):
        with pytest.raises(OSError):
            process_reads.read(7, what, proc=tmp_path, mine=True)


@needs_proc
def test_one_that_stands_costs_one_wait_and_one_thread_however_often_it_is_asked(silent, child):
    """A listener looks every few seconds, for days. A thread and a second for each look would have been thousands."""
    silent.add(child)
    before, began = threading.active_count(), time.monotonic()
    for n in range(100):
        with pytest.raises(process_reads.Unread):
            process_reads.words(child) if n % 2 else process_reads.read(child, "environ")
    assert time.monotonic() - began < 1.0 and threading.active_count() == before + 1
    assert process_reads.words(os.getpid()), "and nobody else waits for it"


@needs_proc
def test_two_that_ask_at_once_have_one_answer_and_a_late_one_is_believed_again(silent, child):
    found = []
    askers = [threading.Thread(target=lambda: found.append(process_reads.words(child))) for _ in range(8)]
    [one.start() for one in askers]
    [one.join() for one in askers]
    assert len(found) == 8 and all(one == found[0] for one in found)
    silent.add(child)
    with pytest.raises(process_reads.Unread):
        process_reads.words(child)
    silent.discard(child)                       # it went on, and says it now: but the read that stood has to have ended first
    with pytest.raises(process_reads.Unread):
        process_reads.words(child)


@needs_proc
def test_the_thread_costs_a_read_a_third_of_a_millisecond(monkeypatch):
    """`owner.current` runs at almost every command, and makes twelve reads below nine ancestors. Measured 2026-12-27 at a load of 9: a
    read 0.30 ms by the clock and 0.25 ms of processor, `owner.current` 4.4 ms and 3.6 ms. Held to ten times that, in PROCESSOR time:
    by the clock a busy machine would fail it. A thread left behind by each read would show here as well."""
    before, began = threading.active_count(), time.process_time()
    for _ in range(300):
        process_reads.words(os.getppid())
    each = (time.process_time() - began) / 300
    began = time.process_time()
    for _ in range(30):
        owner.current()
    whole = (time.process_time() - began) / 30
    assert each < 0.0025 and whole < 0.036, f"{each * 1e3:.2f} ms a read, {whole * 1e3:.1f} ms for `owner.current`"
    until = time.monotonic() + 5
    while threading.active_count() > before and time.monotonic() < until:
        time.sleep(0.01)
    assert threading.active_count() <= before and not process_reads._STANDING


def test_a_ps_that_does_not_answer_is_not_started_for_each_ancestor(monkeypatch):
    """Twelve ancestors were twelve times two seconds."""
    asked = []

    def run(command, **how):
        asked.append(command)
        raise subprocess.TimeoutExpired(command, how["timeout"])
    monkeypatch.setattr(source_command, "run", run)
    monkeypatch.setattr(process_reads, "_PS", {"until": 0.0})
    monkeypatch.setattr(exclusive, "_HAVE_PROC", False)
    monkeypatch.setattr(owner, "_SAID", [])
    chain = list(range(100, 112))
    monkeypatch.setattr(lockfile, "ancestry", lambda limit=12: chain)
    assert owner.current() is None and len(asked) == 1
    with pytest.raises(process_reads.Unread):
        owner.started_by_a_daemon(chain)
    assert not owner.nobody_above() and exclusive._ps_started_at(100) == "" and len(asked) == 1


def test_a_command_whose_child_takes_no_signal_is_waited_for_a_second(monkeypatch):
    """After the deadline its group gets KILL, and it was waited for without a limit. One that stands in the kernel takes no signal."""
    monkeypatch.setattr(source_command.os, "killpg", lambda *a: None)
    began = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        source_command.run("exec sleep 6", timeout=0.2)
    assert time.monotonic() - began < 3


# --- who asks, and what it takes the silence for ---------------------------------------------------

@needs_proc
def test_an_ancestor_that_does_not_say_is_not_nobody(silent, child, monkeypatch, capsys):
    monkeypatch.setattr(lockfile, "ancestry", lambda limit=12: [os.getpid(), child])
    monkeypatch.setattr(lockfile, "_parent_of", lambda pid: 1)
    monkeypatch.setattr(launch_cli, "stdio_is_a_terminal", lambda: (True, True))
    for key in config.AGENT_SESSION_KEYS:
        monkeypatch.delenv(key, raising=False)
    assert owner.nobody_above() and memory_cli.a_person() and owner.current(or_raise=True) is None and config.agent_key()
    silent.add(child)
    with soon():
        assert not memory_cli.a_person(), "an agent may be what does not answer"
        assert owner.current() is None and owner.current() is None
        assert capsys.readouterr().err.count("could not tell which agent runs this") == 1, "said once"
        assert owner.ENV_OWNER not in owner.spawn_env({})
        with pytest.raises(config.HomeSelectionError, match="COLLAB_HOME"):
            config.agent_key()
        assert hosttool.agents_above() == []


@needs_proc
def test_a_way_up_that_ends_early_is_not_nobody_either(child, monkeypatch):
    monkeypatch.setattr(lockfile, "ancestry", lambda limit=12: [child])
    monkeypatch.setattr(lockfile, "_parent_of", lambda pid: None)
    assert not owner.nobody_above()


@needs_proc
def test_an_ancestor_with_no_command_line_at_all_is_not_nobody(child, monkeypatch):
    """Where `ps` is refused the command line comes back empty and in time, and an agent with an empty one passed for a person."""
    monkeypatch.setattr(lockfile, "ancestry", lambda limit=12: [os.getpid(), child])
    monkeypatch.setattr(lockfile, "_parent_of", lambda pid: 1)
    assert owner.nobody_above()
    real = exclusive.argv
    monkeypatch.setattr(exclusive, "argv", lambda pid: [] if pid == child else real(pid))
    assert not owner.nobody_above()


@needs_proc
def test_an_agent_found_below_the_silent_one_is_named_only_if_no_daemon_may_be_above(silent, child, monkeypatch):
    """The daemon whose turn this is may be the one that does not answer. Named then, its woken agent's end ended the session."""
    monkeypatch.setattr(exclusive, "argv", lambda pid: ["claude"] if pid == 7 else process_reads.words(pid))
    monkeypatch.setattr(lockfile, "ancestry", lambda limit=12: [7, child])
    assert owner.current() is not None
    silent.add(child)
    assert owner.current() is None


@needs_proc
def test_nothing_is_approved_below_a_silent_ancestor(silent, child, monkeypatch):
    monkeypatch.setattr(consent.lockfile, "_parent_of", lambda pid: child if pid == os.getpid() else 1)
    monkeypatch.setattr(consent.owner, "known_names", lambda: ())
    silent.add(child)
    with soon(), pytest.raises(consent.ConsentRefused, match="did not say"):
        consent.operator_chain()


@needs_proc
def test_a_listener_that_does_not_say_is_not_shown_to_be_ours(silent, child, tmp_path, monkeypatch):
    profile = SimpleNamespace(session_id="s_1", home=str(tmp_path), dir=tmp_path)
    monkeypatch.setattr(exclusive, "argv", lambda pid: ["python3", "-m", daemon.DAEMON_MODULE, "s_1"])
    monkeypatch.setattr(exclusive, "environ", lambda pid: {"COLLAB_HOME": str(tmp_path)})
    assert daemon._names_itself_our_daemon(child, profile)
    monkeypatch.undo()
    monkeypatch.setattr(process_reads, "SECONDS", 0.3)
    monkeypatch.setattr(process_reads, "read", lambda pid, what, **kw: (_ for _ in ()).throw(process_reads.Unread(pid, what)))
    assert not daemon._names_itself_our_daemon(child, profile)


@needs_proc
def test_no_wake_is_armed_past_a_silent_process(silent, child, monkeypatch):
    assert thread_binding._agent_above(os.getpid(), child)[0] == "no_agent"
    silent.add(child)
    with soon():
        assert thread_binding._agent_above(os.getpid(), child)[0] == "unseen"
        assert thread_binding._outside(child) == "unseen"


@needs_proc
def test_nothing_is_typed_where_what_is_in_front_does_not_say(silent, child, monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(wake, "pane_identity", lambda target, runner=None: (str(child), "node"))
    monkeypatch.setattr(wake, "pane_holds_an_agent", lambda *a, **kw: (True, "node"))
    monkeypatch.setattr(wake, "send_keys", lambda *a, **kw: (sent.append(a), (0, ""))[1])
    monkeypatch.setattr(wake, "_is_claude_code", lambda pid, real=wake._is_claude_code: real(child))
    assert wake.deliver_to_tmux("%1", "p")[0] == 0 and len(sent) == 1
    monkeypatch.setattr(compaction, "armed_pane", lambda command: (SimpleNamespace(target="%1", command="node"), ""))
    silent.add(child)
    with soon():
        code, why = wake.deliver_to_tmux("%1", "p")
        assert code == wake.TRY_AGAIN and "cannot be told" in why
        code, why = compaction.apply(tmp_path, next(iter(compaction.ACTIONS)))
        assert code == 1 and "nothing was typed" in why and len(sent) == 1


@needs_proc
def test_the_folder_alone_does_not_tie_a_silent_agent_to_this_participant(silent, child):
    target = SimpleNamespace(home="/a/home", folder=os.getcwd())
    assert pane_typing._is_tied(child, target), "it names no home, and works in the folder"
    silent.add(child)
    with soon():
        assert not pane_typing._is_tied(child, target)


@needs_proc
def test_a_silent_child_of_an_agents_counts_as_its_work(silent, child, monkeypatch):
    monkeypatch.setattr(auto_start, "JOB_AFTER", -1e9)
    monkeypatch.setattr(process_reads, "words", lambda pid: ["collab", "listen"])
    row = {"window": {"pid": os.getpid()}}
    assert not auto_start._jobs(row), "a listener of ours is no work"

    def words(pid):
        raise process_reads.Unread(pid)
    monkeypatch.setattr(process_reads, "words", words)
    assert auto_start._jobs(row)


@needs_proc
def test_a_silent_child_of_the_hubs_is_left_alone_and_said(silent, monkeypatch, caplog):
    proc = subprocess.Popen([sys.executable, "-c", "import time; print('up', flush=True); time.sleep(60)"], stdout=subprocess.PIPE, start_new_session=True)
    try:
        proc.stdout.readline()
        assert proc.pid in [pid for pid, _ in hub_main._own_session_children()]
        silent.add(proc.pid)
        with soon(), caplog.at_level("WARNING"):
            assert proc.pid not in [pid for pid, _ in hub_main._own_session_children()]
        assert "may be the shared proxy" in caplog.text
    finally:
        proc.kill()
        proc.wait()
        proc.stdout.close()


@needs_proc
def test_the_terminal_of_a_silent_ancestor_is_not_known(silent, child):
    silent.add(child)
    with soon(), pytest.raises(OSError, match="not known"):
        tmux_context._proc_read(child, "environ", 100, [1000])


@needs_proc
def test_of_a_terminal_only_its_own_processes_are_asked(silent, child):
    """`ps -t` read the command line of every process first, so that one in no terminal held up every wake. And one that IS in this
    terminal and does not say what it is may be the editor: nobody types."""
    import pty
    pid, at = pty.fork()
    if pid == 0:
        os.execv(sys.executable, [sys.executable, "-c", "import time; print('up', flush=True); time.sleep(60)", "an argument"])
    try:
        assert b"up" in os.read(at, 100)
        tty = os.readlink(f"/proc/{pid}/fd/0")
        silent.add(child)                                       # in another terminal, or in none
        with soon():
            [(number, parent, state, args)] = pane_front._processes(tty)
        assert (number, parent) == (pid, os.getpid()) and "+" in state and args.endswith("an argument")
        silent.add(pid)
        with soon(), pytest.raises(process_reads.Unread):
            pane_front.look(tty)
        why = wake._not_to_the_agent(tty)
        assert wake.what_waits(why) == "unknown" and "cannot be told" in why
        with pytest.raises(pane_typing.NotTyped, match="cannot be told"):
            pane_typing._look(SimpleNamespace(pane="%1", name="ann"), pid, tty)
    finally:
        os.kill(pid, 9)
        os.waitpid(pid, 0)
        os.close(at)


# --- and nobody else reads ---------------------------------------------------------------------------

def test_no_other_place_reads_a_process_or_starts_ps():
    """The next one would have no end again. `stat`, `comm` and `cwd` are not read out of the other's memory, and are not meant."""
    reads = re.compile(r"""/proc/\S*(?:cmdline|environ|/exe)\b|,\s*["'](?:cmdline|environ|exe)["']\)\s*\.read|["'](?:exec )?ps["']\s*,|\bpsutil\b|\bpgrep\b""")
    found = []
    for path in sorted((ROOT / "src" / "collab").rglob("*.py")):
        if path.name == "process_reads.py":
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if reads.search(line) and re.search(r"open\(|Path\(|readlink\(|\brun\(|Popen\(|\[\s*[\"']ps|import psutil|pgrep", line):
                found.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()}")
    assert found == [], "\n".join(found)
    # AND THIS WOULD FIND THEM: as each stood here before.
    for line in ('with open(f"/proc/{pid}/cmdline", "rb") as fh:', 'env = Path(f"/proc/{pid}/environ").read_bytes()',
                 'program = os.readlink(f"/proc/{pid}/exe")', 'out = subprocess.run(["ps", "-p", str(pid)],',
                 'done = run("exec " + shlex.join(["ps", "-t", tty]))'):
        assert reads.search(line), line
