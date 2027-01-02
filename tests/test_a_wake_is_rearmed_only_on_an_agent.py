"""F1: `collab start` re-arms a replaced agent's wake only on an agent CLI.

The first version re-armed on whatever the pane showed in front, provided the
caller ran somewhere inside the pane's process. A `collab start` typed at a
bare shell therefore armed the wake on the SHELL (backgrounded: the shell is
in front) or on collab's own python (foreground) – the next notice is run by
the shell as a command, or typed into nobody. Now the walk from the caller up
to the pane's process must meet a named agent CLI, and that agent must be what
the pane shows in front.

Run on a REAL private tmux server: a shell in the pane, `collab start`'s
re-arm run from it in the foreground and in the background, and from a stand-in
agent named `claude` (a link to this python, so /proc and tmux both call it
claude). Nothing about the pane or the process tree is injected.
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from collab import wake
from collab.client import thread_binding
from collab.client.daemon_files import DaemonPaths
from collab.config import SessionProfile

pytestmark = pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")

SRC = str(Path(thread_binding.__file__).resolve().parents[2])

#: What the pane runs to re-arm: `rearm_if_replaced` exactly as `collab start`
#: calls it, with the profile rebuilt from a file and its answer written out.
CALLER = """
import json, sys
from collab.config import SessionProfile
from collab.client import thread_binding
fields, out = json.load(open(sys.argv[1])), sys.argv[2]
said = thread_binding.rearm_if_replaced(SessionProfile(**fields))
open(out + ".tmp", "w").write(json.dumps({"said": said}))
import os; os.replace(out + ".tmp", out)
"""

#: The stand-in agent: runs the caller as its own child, as an agent runs
#: `collab start` from its tool shell, then stays in front of the pane.
AGENT = """
import subprocess, sys, time
subprocess.run([sys.argv[1], *sys.argv[2:]])
time.sleep(30)
"""


def _tmux(socket: str, env: dict, *args: str) -> str:
    """With tmux's OWN WORDS where it fails: «returned non-zero exit status 1» said nothing of a socket's path that was too long."""
    done = subprocess.run(["tmux", "-L", socket, *args], capture_output=True, text=True, timeout=15, env=env)
    assert done.returncode == 0, f"tmux {' '.join(args)}: {done.stderr.strip()}"
    return done.stdout


class Pane:
    def __init__(self, base: Path):
        self.socket = f"collab-f1-{os.getpid()}-{secrets.token_hex(4)}"
        self.base = base
        self.env = {**os.environ, "PYTHONPATH": SRC}
        self.tmux("-f", "/dev/null", "new-session", "-d", "-s", "t", "-x", "200", "-y", "50", "sh")
        self.id = self.tmux("display-message", "-p", "-t", "t", "#{pane_id}").strip()
        self.pid = int(self.tmux("display-message", "-p", "-t", "t", "#{pane_pid}"))

    def tmux(self, *args: str) -> str:
        return _tmux(self.socket, self.env, *args)

    def runner(self, argv, **kw):
        """`wake`'s own tmux calls, pointed at this private server."""
        return subprocess.run([argv[0], "-L", self.socket, *argv[1:]], **kw)

    def type(self, line: str) -> None:
        self.tmux("send-keys", "-t", self.id, "-l", line)
        self.tmux("send-keys", "-t", self.id, "Enter")

    def kill(self) -> None:
        subprocess.run(["tmux", "-L", self.socket, "kill-server"], capture_output=True, timeout=15)


@pytest.fixture
def pane(tmp_path):
    p = Pane(tmp_path)
    try:
        yield p
    finally:
        p.kill()


@pytest.fixture
def profile(tmp_path):
    fields = dict(session_id="s_f1", url="http://127.0.0.1:1", name="ann", host_name="h",
                  token="t", home=str(tmp_path / "ann"), participant_id="p_ann")
    p = SessionProfile(**fields)
    p.save(make_current=False)
    (tmp_path / "profile.json").write_text(json.dumps(fields))
    (tmp_path / "caller.py").write_text(CALLER)
    (tmp_path / "agent.py").write_text(AGENT)
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "claude").symlink_to(sys.executable)
    return p


def _dead_pid() -> int:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


def _arm(profile, pane, pid, command):
    wake.write_config(DaemonPaths(profile.dir).root, wake.WakeConfig(command=[
        "/usr/bin/collab", "wake", "deliver", "--to", "tmux", "--target", pane.id,
        "--expect-pid", str(pid), "--expect-command", command]))


def _armed(profile) -> dict:
    return thread_binding.decode(list(wake.read_config(DaemonPaths(profile.dir).root).command))


def _run(pane, tmp_path, how: str, name: str) -> str:
    out = tmp_path / f"{name}.json"
    caller = f"{sys.executable} {tmp_path / 'caller.py'} {tmp_path / 'profile.json'} {out}"
    line = {"foreground": caller,
            "background": f"{caller} &",
            "agent": f"{tmp_path / 'bin' / 'claude'} {tmp_path / 'agent.py'} {caller}"}[how]
    pane.type(line)
    deadline = time.monotonic() + 20
    while not out.exists():
        assert time.monotonic() < deadline, f"the caller never answered ({how})"
        time.sleep(0.05)
    return json.loads(out.read_text())["said"]


@pytest.mark.parametrize("how", ["foreground", "background"])
def test_a_start_typed_at_a_bare_shell_arms_nothing_and_says_why(pane, profile, tmp_path, how):
    """The reviewer's case: the agent exited, the pane is back at its shell,
    and `collab start` is typed there. It used to arm the wake on `sh` (in the
    background) or on python (in front); now it arms nothing and says why."""
    _arm(profile, pane, _dead_pid(), "claude")
    before = _armed(profile)
    said = _run(pane, tmp_path, how, "first")
    assert "NOT re-armed" in said and "agent CLI" in said and "sh" in said, said
    assert _armed(profile) == before, "the wake moved onto something that is not an agent"
    # Said again at the next start (r4 B3). It was said once a profile, and an
    # agent that started there later was told nothing, and got no goals.
    assert _run(pane, tmp_path, how, "second") == said


def test_an_agent_in_the_pane_rearms_on_itself(pane, profile, tmp_path):
    """Review A still holds: an agent that replaced a dead one in the same
    pane re-arms the wake on itself, on the pane's process and the agent's
    name – exactly what delivery's own check then finds in that pane."""
    _arm(profile, pane, _dead_pid(), "claude")
    from collab import attention
    from collab.client.daemon_files import DaemonPaths
    root = DaemonPaths(profile.dir).root
    attention.delivered(root, 5, [5])
    said = _run(pane, tmp_path, "agent", "agent")
    assert "the wake now reaches claude" in said and "generation" in said, said
    assert not attention.pending(root), "the notice that the agent before got is waited for in nobody's name"
    armed = _armed(profile)
    assert armed["pid"] == pane.pid and armed["command"] == "claude"
    holds, what = wake.pane_holds_an_agent(pane.id, pane.runner, expect_pid=str(armed["pid"]),
                                           expect_command=armed["command"])
    assert holds, what


def test_a_wake_left_on_a_shell_is_recovered_by_the_agent(pane, profile, tmp_path):
    """The damage the first version did – a wake armed on the pane's live
    shell – is repaired when an agent in that pane next starts, though the
    armed process never exited."""
    _arm(profile, pane, pane.pid, "sh")
    said = _run(pane, tmp_path, "agent", "recover")
    assert "is armed on sh, which is not an agent" in said and "now reaches claude" in said, said
    assert _armed(profile)["command"] == "claude"


def test_a_wake_on_a_live_agent_is_left_alone(pane, profile, tmp_path):
    _arm(profile, pane, pane.pid, "claude")
    before = _armed(profile)
    assert _run(pane, tmp_path, "foreground", "alone") == ""
    assert _armed(profile) == before


def _wrapper(tmp_path, name: str, runs: str) -> Path:
    """A shell script called `name` that runs the real agent as `runs`."""
    real = tmp_path / "real"
    real.mkdir(exist_ok=True)
    binary = real / runs
    if not binary.exists():
        binary.symlink_to(sys.executable)
    script = tmp_path / "wrap" / name
    script.parent.mkdir(exist_ok=True)
    script.write_text(f'#!/bin/sh\n{binary} "$@"\n')
    script.chmod(0o755)
    return script


def test_a_wrapper_script_named_like_an_agent_does_not_get_the_shell_armed(pane, profile, tmp_path):
    """Found when the first fix was re-read. Real installs wrap their agent in
    a shell script: `claude` is a script (comm «claude», argv[0] the shell)
    that runs the real binary under a versioned name. The walk recognised the
    script as the agent by its comm and then armed by argv[0] – the shell's
    name – against a pane showing that same shell: the pane's own interactive
    shell was armed, and once the wrapper exited delivery passed straight into
    its prompt. Nothing may be armed, why is said, and the pane's shell is not
    a place delivery will accept."""
    script = _wrapper(tmp_path, "claude", "claude-9.9.9-linux")
    _arm(profile, pane, _dead_pid(), "claude")
    before = _armed(profile)
    out = tmp_path / "wrapped.json"
    caller = f"{sys.executable} {tmp_path / 'caller.py'} {tmp_path / 'profile.json'} {out}"
    pane.type(f"{script} {tmp_path / 'agent.py'} {caller}")
    deadline = time.monotonic() + 20
    while not out.exists():
        assert time.monotonic() < deadline, "the caller never answered"
        time.sleep(0.05)
    said = json.loads(out.read_text())["said"]
    armed = _armed(profile)
    assert armed == before, f"the wake moved: {armed} ({said})"
    assert armed["command"] not in ("sh", "bash", "dash", "zsh")
    assert "NOT re-armed" in said, said
    holds, what = wake.pane_holds_an_agent(pane.id, pane.runner, expect_pid=str(pane.pid),
                                           expect_command="sh")
    # whatever tmux says of the pane, the wake on disk does not name its shell
    assert (str(armed["pid"]), armed["command"]) != (str(pane.pid), "sh"), (holds, what)


def test_a_runtime_in_front_is_not_armed_by_name_and_a_wake_set_on_one_is_left_alone(
        pane, profile, tmp_path):
    """A node-hosted agent shows as `node`. Re-arming on that name would also
    reach a REPL or a server started in the pane afterwards; but a wake a
    person armed on `node` with `collab wake set` is theirs and is not touched."""
    _arm(profile, pane, pane.pid, "node")
    before = _armed(profile)
    assert _run(pane, tmp_path, "agent", "left") == ""
    assert _armed(profile) == before


def test_an_agent_that_is_the_panes_own_process_is_rearmed_though_it_shows_as_its_interpreter(
        profile, tmp_path):
    """Most agent CLIs are interpreter scripts: `codex` is `#!…/python3` or
    `#!…/node`, so its comm is «codex» and tmux shows the interpreter. Started
    as the pane's own process (`tmux respawn-pane … codex`) it must be re-armed
    – the first form of the wrapper fix refused it for not showing an agent's
    name, and the whole-loop acceptance case timed out waiting. It is safe
    because the armed pid IS the agent: nothing started there later can match."""
    script = tmp_path / "stubs" / "codex"
    script.parent.mkdir()
    out = tmp_path / "direct.json"
    script.write_text(f"#!{sys.executable}\nimport subprocess, sys, time\n"
                      f"subprocess.run([sys.executable, {str(tmp_path / 'caller.py')!r}, "
                      f"{str(tmp_path / 'profile.json')!r}, {str(out)!r}])\ntime.sleep(30)\n")
    script.chmod(0o755)
    socket = f"collab-f1d-{os.getpid()}-{secrets.token_hex(4)}"
    env = {**os.environ, "PYTHONPATH": SRC}

    def tmux(*args):
        return _tmux(socket, env, *args)

    try:
        tmux("-f", "/dev/null", "new-session", "-d", "-s", "t", "-x", "200", "-y", "50", "sh")
        pane_id = tmux("display-message", "-p", "-t", "t", "#{pane_id}").strip()
        wake.write_config(DaemonPaths(profile.dir).root, wake.WakeConfig(command=[
            "/usr/bin/collab", "wake", "deliver", "--to", "tmux", "--target", pane_id,
            "--expect-pid", str(_dead_pid()), "--expect-command", "codex"]))
        tmux("respawn-pane", "-k", "-t", pane_id, "-e", f"PYTHONPATH={SRC}", str(script))
        deadline = time.monotonic() + 20
        while not out.exists():
            assert time.monotonic() < deadline, "the caller never answered"
            time.sleep(0.05)
        said = json.loads(out.read_text())["said"]
        pane_pid = int(tmux("display-message", "-p", "-t", pane_id, "#{pane_pid}"))
        armed = _armed(profile)
        assert "the wake now reaches" in said, said
        assert armed["pid"] == pane_pid, "armed on the agent's own pid, which dies with it"
    finally:
        subprocess.run(["tmux", "-L", socket, "kill-server"], capture_output=True, timeout=15)


@pytest.mark.parametrize("comm, argv, name", [
    ("claude", ["claude"], "claude"),
    ("node", ["node", "/usr/lib/node_modules/@openai/codex/bin/codex.js"], "codex"),
    ("node", ["node", "/opt/node_modules/@anthropic-ai/claude-code/cli.js"], "claude"),
    ("bash", ["bash"], ""), ("sh", ["-sh"], ""),
    ("python3", ["python3", "-m", "collab", "start"], ""),
    ("collab", ["/usr/bin/collab", "start"], ""),
    ("node", ["node", "server.js"], ""),
    ("vi", ["vi", "notes.txt"], ""),
])
def test_only_a_named_agent_cli_counts(comm, argv, name):
    assert thread_binding._agent_name(comm, argv) == name


# -- a /proc that does not show everything (r4 B3) --------------------------------

SHELL, AGENT_PID, TOOL, ME = 100, 200, 300, 400
TREE = {ME: (TOOL, "python3", ["python3"]), TOOL: (AGENT_PID, "sh", ["sh"]),
        AGENT_PID: (SHELL, "claude", ["claude"]), SHELL: (50, "bash", ["bash"]),
        50: (1, "tmux: server", ["tmux"])}


@pytest.mark.parametrize("hidden, exists, verdict", [
    ([], True, "agent"),
    ([TOOL], True, "unseen"),              # another user's process on the way
    ([TOOL], False, "not_inside"),         # it has gone: we belong to nobody in the pane
    ([AGENT_PID], True, "unseen"),
    ([SHELL], True, "unseen"),             # the pane's own process, past an agent
    (list(TREE), True, "unseen"),          # no /proc at all
], ids=["all shown", "one hidden", "one gone", "the agent hidden", "the pane hidden", "none shown"])
def test_a_process_that_is_hidden_is_not_called_a_stranger(monkeypatch, hidden, exists, verdict):
    monkeypatch.setattr(thread_binding, "_process", lambda pid: None if pid in hidden else TREE.get(pid))
    monkeypatch.setattr(thread_binding, "_running", lambda pid: exists)
    assert thread_binding._agent_above(SHELL, ME)[0] == verdict


@pytest.mark.parametrize("pane, shown, verdict", [
    (999, True, "not_inside"),             # a pane we can see, and are not in
    (999, False, "unseen"),                # a sandbox of its own: the pane is not in its /proc
    (TOOL, True, "no_agent"),              # the agent is ABOVE the pane, so not in it
])
def test_not_inside_is_said_only_of_a_pane_that_can_be_seen(monkeypatch, pane, shown, verdict):
    tree = {**TREE, **({999: (1, "bash", ["bash"])} if shown else {})}
    monkeypatch.setattr(thread_binding, "_process", tree.get)
    assert thread_binding._agent_above(pane, ME)[0] == verdict


def test_what_could_not_be_read_is_said_as_that_and_arms_nothing(pane, profile, monkeypatch):
    """«Not running inside that pane» was said by an agent that was, and «has
    exited» of a process that may only be hidden."""
    _arm(profile, pane, _dead_pid(), "claude")
    before = _armed(profile)
    monkeypatch.setattr(thread_binding, "_process", lambda pid: None)
    said = thread_binding.rearm_if_replaced(profile, pane=pane.id, runner=pane.runner)
    assert "cannot be read" in said and "NOT re-armed" in said and "collab wake set" in said, said
    assert "not running inside" not in said and "has exited" not in said, said
    assert _armed(profile) == before
