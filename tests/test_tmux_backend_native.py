"""The tmux backend, run against a real private tmux server.

A string we believe tmux accepts is a guess until tmux has parsed it, so every
case here drives a disposable server (``tmux -L collab-test-<random>``) that
is killed by that name in teardown. The bound cases use a fake ``tmux`` that
hangs or floods, and carry the measured figures.
"""
from __future__ import annotations

import dataclasses
import os
from pathlib import Path
import resource
import secrets
import shutil
import subprocess
import sys
import time

import pytest

from collab.client import terminal_backend as tb
from collab.client.terminal_context import TerminalContext
from collab.client.tmux_backend import TmuxBackend

native = pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed")
SESSION = "s_test01"


class Server:
    def __init__(self, name: str) -> None:
        self.name = name
        self.env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}

    def tmux(self, *args: str, check: bool = True) -> str:
        return subprocess.run(["tmux", "-L", self.name, "-f", "/dev/null", *args], env=self.env,
                              check=check, capture_output=True, text=True, timeout=5).stdout

    def start(self) -> None:
        self.tmux("new-session", "-d", "-s", "main", "-x", "120", "-y", "40",
                  "--", "/bin/sh", "-c", "sleep 600")
        self.socket = self.tmux("display-message", "-p", "-t", "main:", "#{socket_path}").strip()
        self.anchor = self.tmux("display-message", "-p", "-t", "main:", "#{pane_id}").strip()

    def stop(self) -> None:
        """Kill the server by its name, wait for it to go, and remove its socket.

        kill-server returns before the server has exited: a new-session sent
        straight after it failed with exit 1. And the dead server's socket file
        stayed in /tmp/tmux-<uid>, twenty of them after two runs – the very
        directory tmux_context scans with a 256-entry cap.
        """
        self.tmux("kill-server", check=False)
        until = time.monotonic() + 5
        while time.monotonic() < until:
            if subprocess.run(["tmux", "-L", self.name, "list-sessions"], env=self.env,
                              capture_output=True, timeout=5).returncode:
                break
            time.sleep(.02)
        path = getattr(self, "socket", "")
        if path and Path(path).name == self.name:
            Path(path).unlink(missing_ok=True)

    def windows(self) -> list[str]:
        return self.tmux("list-windows", "-a", "-F", "#{window_id}").split()

    def panes(self) -> list[str]:
        return self.tmux("list-panes", "-a", "-F", "#{pane_id}").split()


@pytest.fixture
def server():
    s = Server(f"collab-test-{secrets.token_hex(4)}")
    s.start()
    try:
        yield s
    finally:
        s.stop()


@pytest.fixture
def agent(tmp_path):
    """A fake agent CLI: records argv, env, cwd and pid, then sleeps."""
    script = tmp_path / "agent.sh"
    script.write_text('#!/bin/sh\n'
                      'printf "%s\\n" "$@" > "$OUT/argv.$SLOT"\n'
                      'env > "$OUT/env.$SLOT"\n'
                      'pwd > "$OUT/cwd.$SLOT"\n'
                      'echo $$ > "$OUT/pid.$SLOT"\n'
                      'exec sleep 300\n')
    script.chmod(0o755)
    out = tmp_path / "out"
    out.mkdir()
    return script, out


def _env(out, slot):
    return {"PATH": "/usr/bin:/bin", "OUT": str(out), "SLOT": slot, "FOO": "value; with = signs;"}


def _wait_for(path: Path, seconds: float = 5.0) -> str:
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if path.exists() and path.read_text():
            time.sleep(.05)
            return path.read_text()
        time.sleep(.02)
    pytest.fail(f"{path.name} never appeared")


def _backend(server, **kw):
    return TmuxBackend(server.socket, session=SESSION, anchor_pane=server.anchor, **kw)


@native
def test_two_agents_get_two_windows_with_exactly_their_argv_env_and_cwd(server, agent, tmp_path):
    """Each slot gets its own window; tmux's parser and the server's env must not leak in.

    Arguments ending in «;» are tmux command separators unless escaped, a
    directory holding «#{…}» is expanded by «new-window -c», and the server's
    global environment can carry another agent's markers. All three were
    measured on tmux 3.4 before this backend was written.
    """
    script, out = agent
    server.tmux("set-environment", "-g", "LEAKED_FROM_SERVER", "1")
    odd = tmp_path / "d#{pane_id}x"
    odd.mkdir()
    backend = _backend(server)
    args = ["two words", ";", "a;", "b\\;", "it's"]
    first = backend.open("agent-1", [str(script), *args], env=_env(out, "agent-1"), cwd=str(odd))
    second = backend.open("agent-2", [str(script)], env=_env(out, "agent-2"), cwd=str(tmp_path))
    assert first.created and second.created
    assert first.identity.window != second.identity.window
    assert _wait_for(out / "argv.agent-1").splitlines() == args
    assert _wait_for(out / "cwd.agent-1").strip() == str(odd)
    env = dict(line.split("=", 1) for line in _wait_for(out / "env.agent-1").splitlines() if "=" in line)
    assert env["FOO"] == "value; with = signs;"
    assert "LEAKED_FROM_SERVER" not in env
    assert env["TMUX_PANE"] == first.identity.pane and env["TERM"]
    # exec all the way down: the pane's pid is the agent's own pid.
    assert int(_wait_for(out / "pid.agent-1")) == first.identity.pid
    owned = {i.slot: i for i in backend.list_owned()}
    assert owned == {"agent-1": first.identity, "agent-2": second.identity}
    assert backend.verify(first.identity) and backend.verify(second.identity)
    names = server.tmux("list-windows", "-a", "-F", "#{window_name}").split()
    assert {"agent-1", "agent-2"} <= set(names)


@native
def test_opening_the_same_slot_twice_creates_no_second_window(server, agent):
    """Attaching twice – even from a restarted station with no memory – opens nothing new."""
    script, out = agent
    first = _backend(server).open("agent-1", [str(script)], env=_env(out, "agent-1"), cwd="/")
    before = server.windows()
    again = _backend(server).open("agent-1", [str(script)], env=_env(out, "agent-1"), cwd="/")
    assert not again.created and again.identity == first.identity
    assert server.windows() == before


@native
def test_another_collab_session_on_the_same_server_is_neither_listed_nor_reused(server, agent):
    """Two Collab sessions sharing a tmux server each see only their own windows."""
    script, out = agent
    mine = _backend(server).open("agent-1", [str(script)], env=_env(out, "agent-1"), cwd="/")
    theirs = TmuxBackend(server.socket, session="s_other", anchor_pane=server.anchor).open(
        "agent-1", [str(script)], env=_env(out, "other"), cwd="/")
    assert theirs.created and theirs.identity.pane != mine.identity.pane
    assert _backend(server).list_owned() == [mine.identity]
    assert not _backend(server).close(theirs.identity)


@native
def test_a_crash_between_placeholder_and_launch_resumes_instead_of_duplicating(server, agent):
    """A marked placeholder left by a dead launcher is reused: one window, one agent."""
    script, out = agent
    backend = _backend(server)
    pane, window = backend._placeholder("agent-1")   # the launcher «dies» here
    before = server.windows()
    assert window in before and backend.list_owned() == []   # pending is not owned yet
    result = backend.open("agent-1", [str(script)], env=_env(out, "agent-1"), cwd="/")
    assert result.identity.pane == pane and server.windows() == before


@native
def test_focus_selects_the_window_and_pane_named_by_the_identity(server, agent):
    """Focus moves to exactly the recorded window; nothing is typed into any pane."""
    script, out = agent
    backend = _backend(server)
    one = backend.open("agent-1", [str(script)], env=_env(out, "agent-1"), cwd="/").identity
    two = backend.open("agent-2", [str(script)], env=_env(out, "agent-2"), cwd="/").identity
    current = lambda: server.tmux("display-message", "-p", "-t", "main:", "#{window_id}").strip()
    assert backend.focus(one) and current() == one.window
    assert backend.focus(two) and current() == two.window


@native
def test_close_removes_only_the_agent_pane_and_leaves_the_users_windows_and_splits(server, agent):
    """A window the person made, and a pane they split beside an agent, survive close."""
    script, out = agent
    backend = _backend(server)
    identity = backend.open("agent-1", [str(script)], env=_env(out, "agent-1"), cwd="/").identity
    user_window = server.tmux("new-window", "-d", "-P", "-F", "#{pane_id}", "-t", "main:",
                              "--", "/bin/sh", "-c", "sleep 600").strip()
    user_split = server.tmux("split-window", "-d", "-P", "-F", "#{pane_id}", "-t", identity.pane,
                             "--", "/bin/sh", "-c", "sleep 600").strip()
    assert [i.slot for i in backend.list_owned()] == ["agent-1"]
    forged = dataclasses.replace(identity, pane=user_window)
    assert not backend.close(forged)
    assert backend.close(identity)
    panes = server.panes()
    assert identity.pane not in panes
    assert user_window in panes and user_split in panes and server.anchor in panes
    assert backend.list_owned() == []


@native
def test_a_respawned_pane_keeps_its_id_and_marks_but_fails_the_identity_check(server, agent):
    """The marks alone are not identity: a new process in the same pane is refused."""
    script, out = agent
    backend = _backend(server)
    identity = backend.open("agent-1", [str(script)], env=_env(out, "agent-1"), cwd="/").identity
    server.tmux("respawn-pane", "-k", "-t", identity.pane, "--", "/bin/sh", "-c", "sleep 600")
    checked = backend.verify(identity)
    assert not checked and "another process" in checked.reason
    assert not backend.close(identity) and not backend.focus(identity)
    assert identity.pane in server.panes()


@native
def test_a_forged_or_missing_stamp_is_refused(server, agent):
    """Same pane and pid with another start time is a reused pid; no stamp is no proof."""
    script, out = agent
    backend = _backend(server)
    identity = backend.open("agent-1", [str(script)], env=_env(out, "agent-1"), cwd="/").identity
    pid, _started, boot = identity.stamp.split("\x1f")
    assert not backend.verify(dataclasses.replace(identity, stamp=f"{pid}\x1f1\x1f{boot}"))
    assert not backend.verify(dataclasses.replace(identity, stamp=""))


@native
def test_an_identity_from_a_restarted_server_names_nothing(server, agent):
    """A new server on the same socket restarts pane numbering; the old identity must fail."""
    script, out = agent
    old = _backend(server).open("agent-1", [str(script)], env=_env(out, "agent-1"), cwd="/").identity
    server.stop()
    server.start()
    reopened = _backend(server).open("agent-1", [str(script)], env=_env(out, "agent-1b"), cwd="/")
    new = reopened.identity
    assert reopened.created and new.pid != old.pid
    checked = _backend(server).verify(old)
    assert not checked, (old, new)


@native
def test_an_identity_round_trips_through_json_and_still_verifies(server, agent):
    """The dispatch journal stores the identity as JSON; it must come back usable."""
    import json
    script, out = agent
    backend = _backend(server)
    identity = backend.open("agent-1", [str(script)], env=_env(out, "agent-1"), cwd="/").identity
    back = tb.WindowIdentity.from_dict(json.loads(json.dumps({**identity.to_dict(), "future": 1})))
    assert back == identity and backend.verify(back)


# --- bounds, against fakes -----------------------------------------------------------

def _fake_tmux(tmp_path, body: str) -> Path:
    fake = tmp_path / "tmux"
    # Every backend asks `tmux -V` once before anything else.
    fake.write_text('#!/bin/sh\n[ "$1" = -V ] && { echo "tmux 3.4"; exit 0; }\n' + body)
    fake.chmod(0o755)
    return fake


def test_a_hung_tmux_is_bounded_and_a_launch_is_never_retried(tmp_path):
    """A wedged server costs one deadline, the hung client dies, and new-window is sent once.

    Measured here (WSL2, tmux 3.4, 2026-12-17, three runs): 2.004–2.008 s wall
    – the deadline itself – and 0.006–0.007 s of CPU across this process and
    its children. Retrying a
    timed-out new-window could start a second agent, so the error says
    «uncertain» instead.
    """
    log = tmp_path / "calls"
    fake = _fake_tmux(tmp_path, f'''
case "$*" in
  *session_created*) printf '%%0\\t$0\\t1\\t100\\n'; exit 0;;
  *list-panes*) printf '%%0\\t@0\\t$0\\t100\\t0\\t\\t\\t\\t\\n'; exit 0;;
esac
echo "$$ $*" >> "{log}"
exec sleep 30
''')
    backend = TmuxBackend("/tmp/collab-test-none", session=SESSION, anchor_pane="%0", executable=str(fake))
    self_before, kids_before = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
    started = time.monotonic()
    with pytest.raises(tb.BackendError) as caught:
        backend.open("agent-1", ["/bin/true"], env={}, cwd="/")
    wall = time.monotonic() - started
    self_after, kids_after = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = sum(getattr(a, f) - getattr(b, f) for a, b in ((self_after, self_before), (kids_after, kids_before))
              for f in ("ru_utime", "ru_stime"))
    assert caught.value.uncertain
    calls = log.read_text().splitlines()
    assert len(calls) == 1 and "new-window" in calls[0]
    assert 1.9 <= wall < 3.0, wall
    assert cpu < 0.2, cpu
    hung = int(calls[0].split()[0])
    with pytest.raises(ProcessLookupError):
        os.kill(hung, 0)   # the process group was killed, not left asleep


def test_a_silent_tmux_listing_is_bounded_and_certain(tmp_path):
    """A read that times out is not «uncertain»: nothing could have changed."""
    fake = _fake_tmux(tmp_path, "exec sleep 30\n")
    backend = TmuxBackend("/tmp/collab-test-none", session=SESSION, executable=str(fake), timeout=.5)
    started = time.monotonic()
    with pytest.raises(tb.BackendError) as caught:
        backend.list_owned()
    assert not caught.value.uncertain and time.monotonic() - started < 1.5


def test_a_flooding_tmux_is_cut_off_at_the_output_cap(tmp_path):
    """A server writing without end costs milliseconds and no memory growth.

    Measured here (WSL2, 2026-12-17, three runs): 0.0027–0.0028 s wall,
    0.0028–0.0029 s CPU including the flooding child, and 0 KiB growth of
    this process's peak RSS – the cap stops the read at 64 KiB + one block.
    The assertions leave two orders of magnitude for a loaded machine.
    """
    fake = _fake_tmux(tmp_path, "exec yes collab-flood\n")
    backend = TmuxBackend("/tmp/collab-test-none", session=SESSION, executable=str(fake))
    peak_before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    self_before, kids_before = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
    started = time.monotonic()
    with pytest.raises(tb.BackendError, match="bounds"):
        backend.list_owned()
    wall = time.monotonic() - started
    self_after, kids_after = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = sum(getattr(a, f) - getattr(b, f) for a, b in ((self_after, self_before), (kids_after, kids_before))
              for f in ("ru_utime", "ru_stime"))
    growth_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - peak_before
    assert wall < 0.5, wall
    assert cpu < 0.2, cpu
    assert growth_kib < 8 * 1024, growth_kib


def test_one_oversized_row_is_refused_rather_than_parsed(tmp_path):
    """A row beyond MAX_LINE is damage or forgery, never a pane."""
    fake = _fake_tmux(tmp_path, "head -c 5000 /dev/zero | tr '\\0' x; echo\n")
    backend = TmuxBackend("/tmp/collab-test-none", session=SESSION, executable=str(fake))
    with pytest.raises(tb.BackendError, match="malformed"):
        backend.list_owned()


# --- the interface around the backend ---------------------------------------------

def test_the_in_place_backend_opens_nothing_and_says_how_to_start_by_hand():
    """«In place» must not claim it launched anything."""
    backend = tb.InPlaceBackend("Ghostty on Linux has no automation")
    result = backend.open("agent-1", ["codex", "--model", "x y"], env={}, cwd="/work dir")
    assert result.identity is None and not result.created
    assert "by hand" in result.detail and "'x y'" in result.detail and "Ghostty" in result.detail
    identity = tb.WindowIdentity("tmux", "agent-1", SESSION)
    assert not backend.focus(identity) and not backend.close(identity) and not backend.verify(identity)
    assert backend.list_owned() == []


def test_a_context_that_says_stop_gets_no_backend_at_all():
    """A conflict must not quietly become the in-place backend."""
    with pytest.raises(tb.BackendError, match="not settled"):
        tb.backend_for(TerminalContext("none", "conflict", "TMUX set, pane not found", stop=True),
                       session=SESSION)


def test_only_a_verified_tmux_context_gets_the_tmux_backend():
    """Ghostty and unknown contexts are in place until a backend proves automation."""
    tmux = tb.backend_for(TerminalContext("tmux", "tmux", "ok", automation=True,
                                          socket="/tmp/s", pane="%3"), session=SESSION)
    assert isinstance(tmux, TmuxBackend) and tmux.anchor_pane == "%3"
    ghostty = tb.backend_for(TerminalContext("ghostty", "ghostty-macos", "no automation"), session=SESSION)
    assert isinstance(ghostty, tb.InPlaceBackend)


@pytest.mark.parametrize("slot", ["", "a\tb", "x\ny", "-lead", "a" * 65, "a;"])
def test_a_slot_name_that_could_forge_a_row_is_refused(slot):
    """Names travel through tab-separated tmux rows; a tab or newline could forge one."""
    backend = TmuxBackend("/tmp/s", session=SESSION, anchor_pane="%0", executable="/bin/false")
    with pytest.raises(ValueError):
        backend.open(slot, ["/bin/true"], env={}, cwd="/")


@native
def test_a_window_shared_by_a_session_group_is_one_window_not_two(server, agent):
    """list-panes -a repeats a grouped window per session; one agent must stay one slot."""
    script, out = agent
    server.tmux("new-session", "-d", "-s", "grouped", "-t", "main")
    backend = _backend(server)
    first = backend.open("agent-1", [str(script)], env=_env(out, "agent-1"), cwd="/")
    assert backend.list_owned() == [first.identity]
    again = backend.open("agent-1", [str(script)], env=_env(out, "agent-1"), cwd="/")
    assert not again.created and again.identity == first.identity


@native
def test_a_title_that_looks_like_a_flag_is_a_title(server, agent):
    """rename-window would read «-k» as an option and fail every open of that slot."""
    script, out = agent
    identity = _backend(server).open("agent-1", [str(script)], env=_env(out, "agent-1"),
                                     cwd="/", title="-k reviewer").identity
    name = server.tmux("display-message", "-p", "-t", identity.window, "#{window_name}").strip()
    assert name == "-k reviewer"


@native
@pytest.mark.parametrize("argv,cwd", [(["/nonexistent/agent"], "/"), (None, "/nonexistent/dir")])
def test_a_launch_that_fails_at_once_leaves_no_slot_behind(server, agent, argv, cwd):
    """A missing CLI or directory must not leave a marked pane that blocks the slot.

    The pane exits with the agent, so open either reports the exit or returns
    an identity that stops verifying; either way the slot is free again and
    the next open creates a fresh window.
    """
    script, out = agent
    backend = _backend(server)
    try:
        result = backend.open("agent-1", argv or [str(script)], env=_env(out, "agent-1"), cwd=cwd)
    except tb.BackendError:
        result = None
    until = time.monotonic() + 5
    while backend.list_owned() and time.monotonic() < until:
        time.sleep(.05)
    assert backend.list_owned() == []
    if result is not None:
        assert not backend.verify(result.identity)
    fresh = backend.open("agent-1", [str(script)], env=_env(out, "agent-1"), cwd="/")
    assert fresh.created and backend.verify(fresh.identity)


# --- reconciliation, releasing a stuck slot, the version floor ---------------------

@native
def test_marked_shows_an_unfinished_launch_that_list_owned_hides(server, agent):
    """A restarted station must see the placeholder it left, not relaunch beside it."""
    script, out = agent
    backend = _backend(server)
    done = backend.open("agent-1", [str(script)], env=_env(out, "agent-1"), cwd="/").identity
    pane, _window = backend._placeholder("agent-2")
    marks = {m.slot: m for m in backend.marked()}
    assert marks["agent-1"].state == "running" and marks["agent-1"].stamp == done.stamp
    assert marks["agent-2"].state == "pending" and marks["agent-2"].pane == pane
    assert [i.slot for i in backend.list_owned()] == ["agent-1"]
    assert all(m.session == SESSION for m in backend.marked())


@native
def test_releasing_a_healthy_slot_is_refused_and_changes_nothing(server, agent):
    """release_slot must never be a way to disown a live agent."""
    script, out = agent
    backend = _backend(server)
    identity = backend.open("agent-1", [str(script)], env=_env(out, "agent-1"), cwd="/").identity
    outcome = backend.release_slot("agent-1")
    assert not outcome and "still verifies" in outcome.reason
    assert backend.verify(identity) and backend.list_owned() == [identity]


@native
def test_a_stuck_slot_is_released_without_killing_anything_and_opens_again(server, agent):
    """A replaced pane blocks its slot; releasing unmarks it, leaves it running, frees the slot."""
    script, out = agent
    backend = _backend(server)
    identity = backend.open("agent-1", [str(script)], env=_env(out, "agent-1"), cwd="/").identity
    server.tmux("respawn-pane", "-k", "-t", identity.pane, "--", "/bin/sh", "-c", "sleep 600")
    with pytest.raises(tb.BackendError, match="cannot be verified"):
        backend.open("agent-1", [str(script)], env=_env(out, "agent-1"), cwd="/")
    released = backend.release_slot("agent-1")
    assert released and "nothing was killed" in released.reason
    assert identity.pane in server.panes()                     # still running, merely unmarked
    assert backend.marked() == []
    fresh = backend.open("agent-1", [str(script)], env=_env(out, "agent-1b"), cwd="/")
    assert fresh.created and fresh.identity.pane != identity.pane


@native
def test_close_owned_closes_every_owned_window_and_nothing_else(server, agent):
    """The session-stop sweep is close on each verified identity, never a pattern."""
    script, out = agent
    backend = _backend(server)
    for slot in ("agent-1", "agent-2"):
        backend.open(slot, [str(script)], env=_env(out, slot), cwd="/")
    user = server.tmux("new-window", "-d", "-P", "-F", "#{pane_id}", "-t", "main:",
                       "--", "/bin/sh", "-c", "sleep 600").strip()
    outcomes = backend.close_owned()
    assert len(outcomes) == 2 and all(outcomes)
    assert backend.list_owned() == [] and user in server.panes()


@native
def test_is_same_is_false_for_a_replaced_pane(server, agent):
    """The station's yes/no question gives the same answer as verify."""
    script, out = agent
    backend = _backend(server)
    identity = backend.open("agent-1", [str(script)], env=_env(out, "agent-1"), cwd="/").identity
    assert backend.is_same(identity)
    server.tmux("respawn-pane", "-k", "-t", identity.pane, "--", "/bin/sh", "-c", "sleep 600")
    assert not backend.is_same(identity)


def _old_tmux(tmp_path, version):
    log = tmp_path / "calls"
    fake = tmp_path / "tmux"
    fake.write_text(f'#!/bin/sh\n[ "$1" = -V ] && {{ echo "{version}"; exit 0; }}\n'
                    f'echo "$*" >> "{log}"\nexit 0\n')
    fake.chmod(0o755)
    return fake, log


@pytest.mark.parametrize("version", ["tmux 2.9a", "tmux 1.8", "something else"])
def test_a_tmux_too_old_for_pane_options_ends_in_place_with_the_reason(tmp_path, version):
    """A too-old tmux would open the window and refuse the marks: an untrackable agent.

    So the backend refuses before sending any command, and backend_for turns
    it into «in place, because …».
    """
    fake, log = _old_tmux(tmp_path, version)
    context = TerminalContext("tmux", "tmux", "ok", automation=True, socket="/tmp/s", pane="%0")
    chosen = tb.backend_for(context, session=SESSION, executable=str(fake))
    assert isinstance(chosen, tb.InPlaceBackend)
    assert chosen.reason.startswith("in place, because") and "3.0" in chosen.reason
    direct = TmuxBackend("/tmp/s", session=SESSION, anchor_pane="%0", executable=str(fake))
    with pytest.raises(tb.BackendError, match="in place, because"):
        direct.open("agent-1", ["/bin/true"], env={}, cwd="/")
    assert not direct.verify(tb.WindowIdentity("tmux", "agent-1", SESSION, "/tmp/s"))
    assert not log.exists(), "no tmux command may run below the minimum version"


@pytest.mark.parametrize("version", ["tmux 3.0", "tmux 3.0a", "tmux next-3.6", "tmux master", "tmux 10.1"])
def test_a_recent_or_development_tmux_is_accepted_and_asked_only_once(tmp_path, version):
    """Version strings tmux really prints must not be misread as too old."""
    fake, _log = _old_tmux(tmp_path, version)
    counter = tmp_path / "asked"
    fake.write_text(fake.read_text().replace('-V ] && {', f'-V ] && {{ echo x >> "{counter}";'))
    backend = TmuxBackend("/tmp/s", session=SESSION, executable=str(fake))
    assert backend.unsupported() == "" and backend.unsupported() == ""
    backend.list_owned()
    assert counter.read_text().count("x") == 1
