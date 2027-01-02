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
        if pid in pids and what in ("cmdline", "environ"):       # what stands in the kernel, and nothing else
            go.wait(60)
        return real(proc, pid, what, limit, mine)
    monkeypatch.setattr(process_reads, "_fetch", fetch)
    monkeypatch.setattr(process_reads, "SECONDS", 0.3)
    monkeypatch.setattr(owner, "_SAID", [])
    monkeypatch.setattr(owner, "SAME_COMMAND", 0.0)            # what it answered a moment ago is not what is asked here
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
def test_what_the_thread_costs(monkeypatch):
    """Measured 2026-12-27 at a load of 9: a read 0.30 ms by the clock and 0.25 ms of processor, 0.03 ms without the thread. Held to ten
    times that, in PROCESSOR time: by the clock a busy machine would fail it. A thread left behind by each would show here as well."""
    monkeypatch.setattr(owner, "SAME_COMMAND", 0.0)
    before, began = threading.active_count(), time.process_time()
    for _ in range(300):
        process_reads.words(os.getppid())
    each = (time.process_time() - began) / 300
    began = time.process_time()
    for _ in range(30):
        owner.current()
    whole = (time.process_time() - began) / 30
    assert each < 0.0025 and whole < 0.015, f"{each * 1e3:.2f} ms a read, {whole * 1e3:.1f} ms for `owner.current`"
    until = time.monotonic() + 5
    while threading.active_count() > before and time.monotonic() < until:
        time.sleep(0.01)
    assert threading.active_count() <= before and not process_reads._STANDING


@needs_proc
@pytest.mark.parametrize("command", [["status"], ["sessions"], ["statusline", "render"]], ids=" ".join)
def test_a_command_asks_who_runs_it_once(command, tmp_path):
    """One question was measured at first and not one command: `status` asked for 150 command lines on 150 threads, and took 249 ms where
    it had taken 181 (medians of 40 at a load of 13; `sessions` 247 for 205, `statusline render` 193 for 169). Now it is each ancestor
    once, on one thread: 146.4 ms for 145.9, 139.6 for 138.9 and 127.5 for 123.6."""
    done = subprocess.run([sys.executable, "-c", """
import sys, threading
from collab import lockfile, process_reads
reads, threads, real, start = [], [], process_reads._fetch, threading.Thread.start
process_reads._fetch = lambda *a: (reads.append(a[2]), real(*a))[1]
threading.Thread.start = lambda self: (self.name.startswith("reads") and threads.append(1), start(self))[1]
from collab.cli import main
try: main(sys.argv[1:])
except SystemExit: pass
print("ASKED", len(reads), len(threads), len(lockfile.ancestry()))""", *command], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL, cwd=tmp_path,
                          env={**{k: v for k, v in os.environ.items() if not k.startswith("COLLAB_") and k not in config.AGENT_SESSION_KEYS},
                               "PYTHONPATH": str(ROOT / "src"), "HOME": str(tmp_path), "COLLAB_CONFIG": str(tmp_path / "c.toml")})
    reads, threads, ancestors = map(int, done.stdout.rsplit("ASKED", 1)[1].split())
    # TWICE is let by: a machine so loaded that the command takes longer than the second for which an answer holds.
    assert 0 < reads <= 2 * ancestors and 0 < threads <= 2, done.stdout[-300:]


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
    assert not owner.nobody_above() and len(asked) == 1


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
    for ends in (None, 0):                      # 0: put into a container from outside, and by whom is not seen from inside
        monkeypatch.setattr(lockfile, "_parent_of", lambda pid: ends)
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
            rows = pane_front._processes(tty)
        # A NUMBER OF A TERMINAL COMES ROUND AGAIN, and what was left behind in the one before it still has it.
        [(number, parent, state, args)] = [row for row in rows if row[0] == pid]
        assert child not in [row[0] for row in rows]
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


# --- process 1, and what an agent is called ----------------------------------------------------------

@needs_proc
@pytest.mark.parametrize("first", [["claude"], ["node", "/x/@anthropic-ai/claude-code/cli.js"], [sys.executable, "-m", "collab.daemon_main", "s"], [], None])
def test_process_1_is_asked_too(child, monkeypatch, first):
    """`docker run -it image claude`: the agent is process 1 of its container, and the way up ended one short of it. A command below it
    was a person's, and could approve what that agent had asked for."""
    real = exclusive.argv

    def argv(pid):
        if pid == 1 and first is None:
            raise process_reads.Unread(1)
        return first if pid == 1 else real(pid)
    monkeypatch.setattr(lockfile, "ancestry", lambda limit=12: [os.getpid(), child])
    monkeypatch.setattr(lockfile, "_parent_of", lambda pid: {os.getpid(): child, child: 1}.get(pid, 0))
    assert owner.nobody_above() and consent.operator_chain() == [os.getpid(), child, 1]
    monkeypatch.setattr(exclusive, "argv", argv)
    assert not owner.nobody_above()
    with pytest.raises(consent.ConsentRefused):
        consent.operator_chain()


@needs_proc
def test_a_daemon_of_ours_above_is_somebody_too(child, monkeypatch):
    """In a turn that a listener started nobody sits at the terminal, and no agent need be above."""
    monkeypatch.setattr(lockfile, "ancestry", lambda limit=12: [os.getpid(), child])
    monkeypatch.setattr(lockfile, "_parent_of", lambda pid: 1)
    real = exclusive.argv
    monkeypatch.setattr(exclusive, "argv", lambda pid: ["python3", "-m", "collab.daemon_main", "s"] if pid == child else real(pid))
    monkeypatch.setattr(owner, "owner_in", lambda chain: None)
    assert not owner.nobody_above()


def test_a_person_below_many_shells_is_still_one(monkeypatch):
    """Twelve is as far as `owner.current` looks. For «nobody all the way up» it is no way up."""
    monkeypatch.setattr(lockfile, "_parent_of", lambda pid: 1 if pid == 540 else 501 if pid == os.getpid() else pid + 1)
    monkeypatch.setattr(exclusive, "argv", lambda pid: ["bash"])
    assert owner.nobody_above()


@pytest.mark.parametrize("line, program", [
    ("/x/claude/versions/2.1.358", "claude"), ("node /x/@anthropic-ai/claude-code/cli.js", "claude"),
    ("node --max-old-space-size=8192 /usr/bin/gemini", "gemini"), ("node -r ./x.js /usr/bin/gemini.js -p hello", "gemini"),
    ("python3.13 /x/bin/goose", "goose"), ("claude --resume", "claude"), ("sh /x/bin/codex", "codex"),
    ("grep claude notes.txt", ""), ("node /x/server.js claude", ""), ("python3 -m pytest claude", ""), ("sh -c claude", ""), ("vim claude.md", ""),
    ("python3 /x/codex.py", ""), ("node", ""), ("node --version", ""), ("", "")])
def test_what_is_an_agent_in_a_pane_is_one_above_a_command(monkeypatch, line, program):
    """They were two readings. Three command lines were an agent to the first and nobody to the second."""
    assert pane_front.is_agent(line) == program
    monkeypatch.setattr(exclusive, "argv", lambda pid: line.split())
    assert owner._wearing_the_name(2 ** 22 + 7, owner.known_names()) is bool(program)
    assert owner._named_in(["x", *line.split()], owner.known_names()) is bool(program)


# --- without /proc -----------------------------------------------------------------------------------

@pytest.fixture()
def no_proc(monkeypatch):
    """A machine without /proc, and a `ps` that answers by `says[pid]`; one that is not in it does not answer."""
    says, asked = {}, []

    def run(command, **how):
        asked.append(command)
        pid = int(re.search(r"-p (\d+)", command)[1])
        if pid not in says:
            raise subprocess.TimeoutExpired(command, how["timeout"])
        return subprocess.CompletedProcess(command, 0, says[pid]["lstart" in command] + "\n", "")
    monkeypatch.setattr(source_command, "run", run)
    monkeypatch.setattr(process_reads, "_PS", {"until": 0.0})
    monkeypatch.setattr(exclusive, "_HAVE_PROC", False)
    monkeypatch.setattr(exclusive, "_boot", "b")
    monkeypatch.setattr(lockfile, "process_alive", lambda pid: True)
    monkeypatch.setattr(daemon, "_alive", lambda pid: True)
    monkeypatch.setattr(exclusive, "taken", lambda *a, **kw: True)
    return SimpleNamespace(says=says, asked=asked)


def test_one_that_does_not_answer_makes_no_stranger_ours(no_proc, tmp_path):
    """For five seconds after it no `ps` was started for anybody: a stranger's start time was «not known», which was read as «trust the
    number», and `collab join` would have ended it."""
    profile = SimpleNamespace(session_id="s_1", home=str(tmp_path), dir=tmp_path)
    record = exclusive.Stamp(4242, "Sun Nov 2 09:00:00 2026", "b")
    daemon.DaemonPaths(tmp_path).pid.write_text(record.text())
    no_proc.says[4242] = ("vim notes.txt", "Mon Dec 1 10:00:00 2026")
    assert daemon.provably_ours(profile) is None and not record.alive()
    with pytest.raises(process_reads.Unread):
        exclusive.argv(777)
    assert process_reads.ps_rests()
    assert daemon.provably_ours(profile) is None and not record.alive() and not record.ours_to_signal()


def test_one_that_does_not_say_when_it_began_is_not_signalled_and_not_dead(no_proc, tmp_path):
    profile = SimpleNamespace(session_id="s_1", home=str(tmp_path), dir=tmp_path)
    record = exclusive.Stamp(4242, "Sun Nov 2 09:00:00 2026", "b")
    daemon.DaemonPaths(tmp_path).pid.write_text(record.text())
    assert record.alive() and not record.ours_to_signal()
    assert daemon.provably_ours(profile) is None and daemon._is_somebody_else(profile) is None
    assert not process_reads.ps_rests(), "and nobody else is kept waiting for it"
    no_proc.says[4242] = ("python3", "Sun Nov 2 09:00:00 2026")
    assert record.ours_to_signal() and daemon.provably_ours(profile) == 4242


@pytest.mark.parametrize("kept_from", ["a listener", "a hub", "the waiting process", "the ngrok", "the shared proxy", "a window"])
def test_nothing_on_record_is_signalled_while_it_does_not_say_when_it_began(no_proc, tmp_path, monkeypatch, kept_from):
    from collab import proxy_host, proxy_main, standby_main
    from collab.client import tmux_backend
    from collab.server import session
    signals, record = [], exclusive.Stamp(4242, "Sun Nov 2 09:00:00 2026", "b")
    monkeypatch.setattr(os, "kill", lambda pid, sig: signals.append(pid) if sig else None)
    monkeypatch.setattr(os, "killpg", lambda pid, sig: signals.append(pid))
    monkeypatch.setattr(os, "getpgid", lambda pid: pid)

    def act():
        if kept_from == "a listener":
            profile = SimpleNamespace(session_id="s_1", home=str(tmp_path), dir=tmp_path)
            daemon.DaemonPaths(tmp_path).pid.write_text(record.text())
            monkeypatch.setattr(daemon, "is_running", lambda profile: 4242)
            monkeypatch.setattr(daemon, "_terminate", lambda pid: signals.append(pid) or True)
            with contextlib.suppress(daemon.NotTheListener):
                daemon.stop(profile)
        elif kept_from == "a hub":
            cfg = SimpleNamespace(dir=tmp_path, session_id="s_1", pid=4242, hub_stamp=lambda: record, tunnel_process=lambda: exclusive.Stamp(0, "", ""))
            monkeypatch.setattr(session, "update_fields", lambda *a, **kw: None)
            monkeypatch.setattr(session, "_daemon_pid", lambda cfg: exclusive.Stamp(0, "", ""))
            monkeypatch.setattr(session, "lock_holder", lambda cfg: exclusive.Stamp(4242, record.started, "b"))
            session.stop_session(cfg)
            cfg.pid, cfg.hub_stamp = 1, lambda: exclusive.Stamp(0, "", "")          # and by the lock, where hub.json names another
            session.stop_session(cfg)
        elif kept_from == "the waiting process":
            monkeypatch.setattr(standby_main, "last_said", lambda directory: {"stamp": record.encode()})
            standby_main.stop(tmp_path, wait=0.05)
        elif kept_from == "the ngrok":
            monkeypatch.setattr(proxy_main.time, "sleep", lambda s: None)
            clock = iter(range(0, 1000, 2))
            monkeypatch.setattr(proxy_main.time, "monotonic", lambda: next(clock))
            proxy_main._stop_orphaned_ngrok(SimpleNamespace(ngrok_pid=4242, ngrok_stamp=record.encode()))
        elif kept_from == "the shared proxy":
            state = SimpleNamespace(version="", stamp=record.encode(), pid=4242)
            monkeypatch.setattr(proxy_host, "older_than_this", lambda version: True)
            monkeypatch.setattr(proxy_host, "proved", lambda state: True)
            monkeypatch.setattr(proxy_host.proxy, "Routes", lambda: SimpleNamespace(table=lambda: {}))
            clock = iter(range(0, 1000, 20))
            monkeypatch.setattr(proxy_host.time, "monotonic", lambda: next(clock))
            proxy_host.SharedProxy._make_way(SimpleNamespace(session_id="s_1"), state)
        else:
            marks = {"pane": "%1", "pid": 4242, "session": "s_1", "slot": "a"}
            here = SimpleNamespace(socket="x", session="s_1", _rows=lambda: [SimpleNamespace(**marks, dead=False, state="running", stamp="")])
            checked = tmux_backend.TmuxBackend.verify(here, SimpleNamespace(**marks, backend="tmux", socket="x", stamp=record.encode()))
            signals.extend([4242] if checked else [])
    act()
    assert signals == []
    no_proc.says[4242] = ("python3", record.started)
    act()
    assert set(signals) == {4242}, "and one that says it is"


def test_a_move_to_the_shared_proxy_ends_no_listener_that_does_not_say(no_proc, monkeypatch, tmp_path):
    from collab import cli, proxy_host
    from collab.server import session
    signals, record = [], exclusive.Stamp(4242, "Sun Nov 2 09:00:00 2026", "b")
    monkeypatch.setattr(os, "kill", lambda pid, sig: signals.append(pid) if sig else None)
    monkeypatch.setattr(proxy_host, "use_proxy", lambda *a: True)
    monkeypatch.setattr(session, "update_fields", lambda *a, **kw: None)
    monkeypatch.setattr(session, "daemon_stamp", lambda cfg: record)
    monkeypatch.setattr(session, "stop_session", lambda cfg: pytest.fail("the listener was not gone"))
    monkeypatch.setattr(cli, "CUTOVER_WAIT", 0.0)
    previous = SimpleNamespace(dir=tmp_path, tunnel_mode="proxy", public_url="", domain="", hub_stamp=lambda: record, tunnel_process=lambda: exclusive.Stamp(0, "", ""))
    with contextlib.suppress(SystemExit):
        cli._release_own_tunnel_for_the_proxy(previous, mode="proxy", primary=False, no_tunnel=False)
    assert signals == []
    no_proc.says[4242] = ("python3", record.started)
    with contextlib.suppress(SystemExit):
        cli._release_own_tunnel_for_the_proxy(previous, mode="proxy", primary=False, no_tunnel=False)
    assert signals == [4242]


def test_a_new_hub_that_does_not_say_when_it_began_is_waited_for(no_proc, monkeypatch, tmp_path):
    """It was taken for one that had died on its way up, and the start was given up."""
    from collab import standby_main
    from collab.client import takeover
    from collab.server import session
    looks = iter([0, 0, 0] + [4242] * 9)
    monkeypatch.setattr(session.HubConfig, "load", lambda *a: SimpleNamespace(dir=tmp_path, home=str(tmp_path), ready_pid=next(looks)))
    monkeypatch.setattr(session, "lock_holder", lambda cfg: exclusive.Stamp(4242, "", ""))
    monkeypatch.setattr(standby_main, "forget_choice", lambda directory: None)
    assert takeover.start(SimpleNamespace(session_id="s_1", home=str(tmp_path), dir=tmp_path)) == 4242


def test_a_ps_that_is_refused_is_not_a_terminal_with_nobody_above(no_proc, monkeypatch):
    """It ends at once and says nothing, of ourselves as well: and a command took the state of a plain terminal for its agent's."""
    monkeypatch.setattr(source_command, "run", lambda command, **how: subprocess.CompletedProcess(command, 1, "", "not permitted"))
    monkeypatch.setattr(lockfile, "ancestry", lambda limit=12: [os.getpid(), 100])
    for key in config.AGENT_SESSION_KEYS:
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(config.HomeSelectionError, match="COLLAB_HOME"):
        config.agent_key()


# --- a fresh session, where nobody can tell what is in front -----------------------------------------

def _daemon(tmp_path, monkeypatch):
    """A daemon with its own methods, whose pane does not say what is in front in it."""
    import asyncio

    def silent(root):
        raise process_reads.Unread(7)
    monkeypatch.setattr(compaction, "is_claude_code", silent)
    monkeypatch.setattr(compaction, "apply", lambda root, action, **kw: pytest.fail("typed at what nobody knows"))
    monkeypatch.setattr(config, "new_enabled", lambda: True)
    monkeypatch.setattr(daemon, "read_stats", lambda profile: {"context_pct": 95})

    async def no(self):
        return False
    monkeypatch.setattr(daemon.Daemon, "_alone_with_a_stranger", no)
    d = daemon.Daemon.__new__(daemon.Daemon)
    d.paths, d.profile, d.room, d.told, d.noted = SimpleNamespace(root=tmp_path), SimpleNamespace(dir=tmp_path, participant_id="p_b"), [], [], []

    async def say(text):
        d.room.append(text)
    d._say_in_the_room, d._how_it_came = say, lambda proposal: "everybody agreed to a fresh session"
    d._tell_of_a_fresh_session = lambda text, proposal: d.told.append(text)
    d._note_the_typing = lambda act, code, detail, **kw: d.noted.append((act, code, detail))
    return d, asyncio.run


def test_an_agreed_fresh_session_is_not_lost_where_nobody_can_tell_what_is_in_front(tmp_path, monkeypatch):
    """The proposal was taken for settled first, and then this came out as a fault: the others waited for an agent that had been told
    nothing, and it was never tried again."""
    d, run = _daemon(tmp_path, monkeypatch)
    run(d._start_a_fresh_session({"id": "fs_1", "by": "p_a", "votes": {}}))
    assert len(d.room) == 1 and "this agent kept its session" in d.room[0] and "collab new" in d.told[0]


def test_a_beat_goes_on_past_a_pane_that_does_not_say(tmp_path, monkeypatch):
    """With a fresh session due every beat broke off there, and the figures, the learnings and the decay behind it were not reached."""
    d, run = _daemon(tmp_path, monkeypatch)
    d._waking, d._tried_at, d._acted_at, d._under_since = None, {"new": 0.0, "compact": 0.0}, {"new": 0.0, "compact": 0.0}, {"new": 1.0, "compact": 1.0}
    d._told_at, d._put_off, d._boundary_at, d._which_act_is_due = 0.0, frozenset(), 0.0, lambda share: "new"
    run(d._maybe_type_at_the_agent())
    run(d._maybe_type_at_the_agent())
    assert [(act, code) for act, code, _ in d.noted] == [("new", 1)] and "cannot be told" in d.noted[0][2], "once a minute, as any that failed"


@needs_proc
def test_a_listener_of_the_stations_that_does_not_say_is_not_verified(silent, child, tmp_path, monkeypatch):
    from collab.client import station
    folder = tmp_path / "sessions" / "s_1"
    folder.mkdir(parents=True)
    daemon.DaemonPaths(folder).pid.write_text(exclusive.stamp_for(child).text())
    monkeypatch.setattr(station, "_station_home", lambda home: True)
    real = exclusive.argv
    monkeypatch.setattr(exclusive, "argv", lambda pid: ["python3", "-m", "collab.daemon_main", "s_1"] if real(pid) else [])
    monkeypatch.setattr(exclusive, "environ", lambda pid: {"COLLAB_HOME": str(tmp_path)})
    assert station._listener_pid(str(tmp_path), "s_1") == child
    silent.add(child)
    with soon():
        assert station._listener_pid(str(tmp_path), "s_1") is None


# --- the thread, and what it costs --------------------------------------------------------------------

def test_a_command_ends_while_a_read_of_its_stands():
    """Python waits for every thread that is no daemon before it ends: a command would have stood as long as the read, which is for good."""
    began = time.monotonic()
    done = subprocess.run([sys.executable, "-c", """
import time
from collab import process_reads
process_reads._fetch = lambda *a: time.sleep(20)
process_reads.SECONDS = 0.2
for ask in (lambda: process_reads.words(7), lambda: process_reads.together([8, 9]).__enter__()):
    try: ask()
    except process_reads.Unread: pass
print("over")"""], capture_output=True, text=True, timeout=60, env={**os.environ, "PYTHONPATH": str(ROOT / "src")})
    assert done.stdout == "over\n" and time.monotonic() - began < 10, done.stderr


def test_where_no_thread_is_to_be_had_nobody_was_asked(monkeypatch):
    class None_left(threading.Thread):
        def start(self):
            raise RuntimeError("can't start new thread")
    monkeypatch.setattr(process_reads.threading, "Thread", None_left)
    for _ in range(2):
        with pytest.raises(process_reads.Unread):
            process_reads.words(os.getpid())
        with process_reads.together([os.getpid()]), pytest.raises(process_reads.Unread):
            process_reads.words(os.getpid())
    assert not process_reads._STANDING


@needs_proc
def test_a_chain_is_read_by_one_thread_and_one_that_stands_costs_only_itself(silent, child, monkeypatch):
    begun, real = [], threading.Thread.start
    monkeypatch.setattr(threading.Thread, "start", lambda self: (begun.append(self.name), real(self))[1])
    chain = [os.getpid(), child, os.getppid(), 2 ** 22 + 7]
    with process_reads.together(chain):
        assert process_reads.words(child)[1] == "-c" and process_reads.words(os.getpid())
        with process_reads.together(chain[:2]):              # asked within the same question
            assert process_reads.words(os.getppid())
        with pytest.raises(OSError):
            process_reads.words(chain[-1])
    assert len(begun) == 1
    silent.add(child)
    with soon(), process_reads.together(chain):
        with pytest.raises(process_reads.Unread):
            process_reads.words(child)
        assert process_reads.words(os.getpid()) and process_reads.words(os.getppid()), "those after it were read all the same"
    assert len(begun) == 3
    assert process_reads._HELD.get() is None


@needs_proc
def test_who_runs_a_command_is_asked_once_and_who_approves_it_each_time(silent, child, monkeypatch):
    """`collab status` asks it fifteen times. An approval rests on what is so now: a process keeps its number when the shell that it was
    becomes the agent."""
    monkeypatch.setattr(owner, "SAME_COMMAND", 5.0)
    asked, real = [], process_reads._fetch
    monkeypatch.setattr(process_reads, "_fetch", lambda *a: (asked.append(a[2]), real(*a))[1])
    monkeypatch.setattr(lockfile, "ancestry", lambda limit=12: [os.getpid(), child])
    monkeypatch.setattr(lockfile, "_parent_of", lambda pid: 1)
    for _ in range(10):
        owner.current()
        hosttool.agents_above()
    assert len(asked) == 2
    assert owner.nobody_above() and len(asked) == 5
    assert owner.nobody_above() and len(asked) == 8
    silent.add(child)
    assert not owner.nobody_above(), "whatever was remembered"
    process_reads._LAST[0] = (0.0, {})
    assert owner.current() is None and process_reads._LAST[0] == (0.0, {}), "and a silence is not kept"


@needs_proc
def test_somebody_elses_file_is_not_read_for_the_terminal(monkeypatch, tmp_path):
    (tmp_path / "7").mkdir()
    (tmp_path / "7" / "stat").write_bytes(b"x")
    uid = os.getuid()
    monkeypatch.setattr(process_reads.os, "getuid", lambda: uid + 1)
    with pytest.raises(OSError, match="not a file of this user"):
        process_reads.read(7, "stat", proc=tmp_path, mine=True)


def test_a_silent_ps_is_no_answer_about_a_terminal_or_a_panel(no_proc):
    from collab.client import script_panels, terminal_context
    with pytest.raises(OSError):
        terminal_context._ps_parent_and_name(7)
    monitor = script_panels.Memory.__new__(script_panels.Memory)
    monitor.pid = 7
    process_reads._PS["until"] = time.monotonic() + 5
    assert monitor._by_group() == 0


@needs_proc
def test_a_claude_code_behind_a_script_that_does_not_say_is_not_taken_for_the_script(silent, monkeypatch):
    """The shell in front answers, and what it runs does not. Passed over, that was typed to as a shell's: unlooked at, with its Enter."""
    import pty
    pid, at = pty.fork()
    if pid == 0:
        os.execv("/bin/sh", ["sh", "-c", "sleep 63; true"])
    behind = []
    try:
        until = time.monotonic() + 10
        while not behind and time.monotonic() < until:
            with contextlib.suppress(OSError):
                behind = list(wake._in_front(pid)) if process_reads.words(pid)[:1] == ["sh"] else []
        monkeypatch.setattr(wake, "pane_identity", lambda target, runner=None: (str(pid), "0", "sh"))
        assert len(behind) == 1 and not wake.runs_claude_code("%1", "sh")
        silent.add(behind[0])
        with soon(), pytest.raises(process_reads.Unread):
            wake.runs_claude_code("%1", "sh")
    finally:
        for one in (*behind, pid):
            with contextlib.suppress(OSError):
                os.kill(one, 9)
        os.waitpid(pid, 0)
        os.close(at)


@needs_proc
def test_in_a_terminal_one_behind_is_not_asked_and_one_without_words_has_its_name(silent):
    """`sleep 60 &` that did not answer held up every wake into that pane, though its `stat` says that it is behind."""
    import pty
    pid, at = pty.fork()
    if pid == 0:
        os.execv("/bin/bash", ["bash", "--norc", "-ic", "sleep 61 & (exit 0) & exec sleep 62"])
    try:
        until, rows = time.monotonic() + 10, []
        # ASKED AGAIN EACH TIME: until the child has been given its terminal this is still the runner's own input. AND UNTIL IT IS `bash` IT MAY NOT BE
        # ASKED AT ALL, where whoever runs this test has made itself not dumpable (`prctl`, so that no crash is written down): a forked child is so
        # too until its `exec`, and its files are refused even to its parent. Red 30 times of 30 that way, and none of 30 without it (2027-01-02).
        tty = ""
        while time.monotonic() < until and not (len(rows) >= 2 and any(args == "sleep 62" for *_, args in rows)):
            try:
                tty = os.readlink(f"/proc/{pid}/fd/0")
            except PermissionError:
                tty = ""
            rows = pane_front._processes(tty) if tty.startswith("/dev/pts/") else []
            time.sleep(0.05)
        front = [row for row in rows if "+" in row[2]]
        behind = [row for row in rows if "+" not in row[2]]
        assert [row[3] for row in front] == ["sleep 62"] and "[sleep]" in [row[3] for row in behind], rows
        silent.update(row[0] for row in behind)
        with soon():
            assert pane_front.look(tty) is not None
    finally:
        os.kill(pid, 9)
        os.waitpid(pid, 0)
        for row in rows:
            with contextlib.suppress(OSError):
                if row[0] != pid and row[3].startswith(("[sleep", "sleep 6")):
                    os.kill(row[0], 9)
        os.close(at)


def test_a_terminal_past_the_two_hundred_and_fifty_fifth_is_found():
    """The kernel writes the minor in two pieces, and by the lower one alone /dev/pts/300 was /dev/pts/44."""
    for minor in (0, 44, 255, 256, 300, 70_000):
        assert pane_front._device((minor & 0xFFF00) << 12 | 136 << 8 | minor & 0xFF) == os.makedev(136, minor)
    assert pane_front._device(0) == -1


# --- and nobody else reads ---------------------------------------------------------------------------

#: The names of what is read out of another process's memory, or beside it, and of the programs that read it for one.
_READ = re.compile(r"(?:^|/)(?:cmdline|environ|exe|maps|smaps|smaps_rollup)$|^(?:exec )?(?:ps|pgrep|pidof|pkill)(?: |$)")


def _reads_a_process(source):
    """The lines that name one, from the syntax tree: however the path or the command is put together, that word is in it."""
    import ast
    tree, passed = ast.parse(source), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            passed.add(id(node.value))                      # a docstring
        if isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-2:][0] in ("process_reads", "_proc_read"):
            passed.update(id(part) for part in ast.walk(node))
    return sorted({node.lineno for node in ast.walk(tree) if id(node) not in passed and (
        isinstance(node, ast.Constant) and isinstance(node.value, str) and _READ.search(node.value)
        or isinstance(node, (ast.Import, ast.ImportFrom)) and "psutil" in ast.unparse(node))})


@pytest.fixture()
def nobody_can_tell(monkeypatch, tmp_path):
    """No variable names the session, and a process above does not answer: whose state a command would use is not known."""
    for name in (*config.AGENT_SESSION_KEYS, "COLLAB_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)

    def current(*, or_raise=False):
        if or_raise:
            raise process_reads.Unread(4242)
        return None
    monkeypatch.setattr(owner, "current", current)


@pytest.mark.parametrize("terminal", [False, True])
@pytest.mark.parametrize("argv", [[], ["status"]], ids=["the word alone", "a command"])
def test_the_word_alone_says_it_as_every_command_does(nobody_can_tell, monkeypatch, capsys, argv, terminal):
    """`collab` by itself is looked after before the guard that the commands stand in, and ended in a traceback."""
    from collab import cli
    monkeypatch.setattr(launch_cli, "stdio_is_a_terminal", lambda: (terminal, terminal))
    monkeypatch.setattr(hosttool, "detect", lambda *_a, **_k: "")
    assert cli.main(argv) == 1
    assert "cannot tell which agent runs this command" in "".join(capsys.readouterr())


def test_a_viewer_whose_agent_cannot_be_told_refuses_to_send_and_stays(nobody_can_tell):
    """Its composer asks whose words these would be, on the thread that draws: the error took the whole viewer with it, and the draft."""
    from collab.client import composer
    assert composer._stranger() == "cannot establish which agent this viewer speaks for"


def test_no_other_place_reads_a_process_or_starts_ps():
    """The next one would have no end again. `stat`, `comm` and `cwd` are not read out of the other's memory, and are not meant."""
    found = [f"{path.relative_to(ROOT)}:{line}" for path in sorted((ROOT / "src" / "collab").rglob("*.py")) if path.name != "process_reads.py"
             for line in _reads_a_process(path.read_text(encoding="utf-8"))]
    assert found == []


@pytest.mark.parametrize("text", [
    'raw = (Path("/proc") / str(pid) / "cmdline").read_bytes()', 'raw = open(os.path.join("/proc", str(pid), "environ"), "rb").read()',
    'base = f"/proc/{pid}"\nwith open(base + "/cmdline", "rb") as fh: pass', 'out = subprocess.run(\n    ["ps", "-o", "args=", "-p", str(pid)],\n    capture_output=True)',
    'out = subprocess.run("ps -o args= -p %d" % pid, shell=True)', 'argv = ["ps", "-A"]\nsubprocess.run(argv)',
    'path = f"/proc/{pid}/cmdline"\nraw = Path(path).read_bytes()', 'exe = os.readlink(_PROC / str(pid) / "exe")',
    'raw = Path(f"/proc/{pid}/maps").read_text()', 'raw = Path(f"/proc/{pid}/cmdline").read_bytes()', 'import psutil',
    'done = run("exec " + shlex.join(["ps", "-t", tty]))', 'subprocess.run(["pgrep", "-f", "collab"])'])
def test_and_it_would_be_found_however_it_is_written(text):
    assert _reads_a_process(text)
    assert not _reads_a_process(f'"""{chr(10).join(["/proc/1/cmdline"])}"""\nprocess_reads.read(pid, "cmdline")\nos.environ["ps_x"]')
