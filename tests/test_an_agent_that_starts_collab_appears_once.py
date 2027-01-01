"""M1 acceptance, by execution: a real hub, station and daemons in a private tmux.

Plan rows L1.7 and L1.11 and section 5.1, «First-PR acceptance». Everything
is real except the agent CLIs: `collab` here is THIS worktree's code (a
wrapper on `sys.executable` with an absolute PYTHONPATH), the hub runs local
only (`COLLAB_NO_TUNNEL=1`), and every state directory, the tmux server, the
station's runtime directory and the settings file live under the test's own
temporary directory. The tmux server starts from `env -i` plus a named list,
so nothing of the agent running this test (CLAUDECODE, CODEX_THREAD_ID, TMUX)
leaks in – with one there, a bare `collab` would rightly print the overview.

The agent CLIs are stubs, chosen through `team` and `launch_profiles` alone.
A stub is a small Python program named like the CLI it stands for (`codex`,
`claude`), because collab recognises an agent by its process name. It logs
every line its pane receives; on the waker's pointer line it runs `collab
recv` and answers a «question:» with `collab send`; on a `!run <command>` line
it runs that command with its kind's agent marker set, which is how a test
makes «an agent» type `collab start`.

Everything waits by POLLING bounded conditions, never by fixed sleeps, so the
cases hold before and after the station's `execute` turns asynchronous.

Nothing is killed by pattern. Teardown goes through the front doors – the
station's `stop`, `collab kill --all` per state home, tmux's kill-server on
its private socket – and the one deliberate kill (case 5) is the station's
pid read from its own record and checked against its stamp.
"""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import time

import pytest
from whole_lines import written

pytestmark = pytest.mark.skipif(not shutil.which("tmux") or not shutil.which("git"),
                                reason="needs tmux and git")

SRC = Path(__file__).resolve().parents[1] / "src"

STUB = r'''#!{python}
"""A stub agent CLI for the M1 acceptance test."""
import json, os, subprocess, sys
from pathlib import Path
KIND = {kind!r}
HANG = {hang!r}
MARKERS = {{"codex": {{"CODEX_THREAD_ID": "stub-thread"}}, "claude-code": {{"CLAUDECODE": "1"}}}}
log = Path(os.environ.get("STUB_LOG_DIR", {logdir!r})) / f"{{os.getpid()}}.log"
def note(text):
    with open(log, "a") as fh:
        fh.write(text.rstrip("\n") + "\n")
note(f"START kind={{KIND}} home={{os.environ.get('COLLAB_HOME', '')}}")
if HANG:
    import time
    while True:
        time.sleep(3600)
env = dict(os.environ, **MARKERS.get(KIND, {{}}))
if sys.stdin.isatty():
    # AS AN AGENT'S PROMPT DOES: a terminal that takes whole lines is a run without one, and is not typed into.
    import termios
    mode = termios.tcgetattr(0)
    mode[3] &= ~termios.ICANON
    termios.tcsetattr(0, termios.TCSANOW, mode)
for line in sys.stdin:
    line = line.rstrip("\n")
    note(f"IN {{line}}")
    if line == "!quit":
        break
    if line.startswith("!run "):
        done = subprocess.run(line[5:], shell=True, env=env, capture_output=True, text=True, timeout=180)
        note(f"RAN rc={{done.returncode}} out={{done.stdout!r}} err={{done.stderr[-3000:]!r}}")
    elif line.startswith("collab:") and Path({deaf!r}).exists():
        note("DEAF")      # a case made this agent ignore its wakes (`<stubs>/deaf`)
    elif line.startswith("collab:"):
        # WHAT THE AGENT IS POINTED AT, read as an agent reads it: a pointer
        # line names a file («read <path> at the next safe task boundary»),
        # and the words it carries – a reminder, a request, a goal – are in
        # that file, overwritten by the next wake. Logged whole, on one line.
        import re as _re
        pointed = _re.search(r"read (/\S+) at the next", line)
        if pointed:
            try:
                note("FILE " + json.dumps(Path(pointed.group(1)).read_text()))
            except OSError as exc:
                note(f"FILE unreadable {{exc!r}}")
        got = subprocess.run(["collab", "recv", "--json"], env=env, capture_output=True, text=True, timeout=60)
        # WHOLE: a case that looks for words in here waited in vain for some that had come and were cut off. One `recv` was
        # 11,578 characters, and its last 4,000 were kept.
        note(f"RECV rc={{got.returncode}} out={{got.stdout!r}} err={{got.stderr[-1000:]!r}}")
        for raw in got.stdout.splitlines():
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            sender, text = msg.get("from") or msg.get("sender"), msg.get("text") or ""
            if sender and text.startswith("question:"):
                sent = subprocess.run(["collab", "send", "--to", sender, "answer:" + text[9:]],
                                      env=env, capture_output=True, text=True, timeout=60)
                note(f"SENT rc={{sent.returncode}} err={{sent.stderr[-1000:]!r}}")
'''


def agent_programs() -> frozenset[str]:
    """Every program name collab may start as an agent or as a worker's reasoner.

    READ FROM COLLAB, never listed here: the team's agent programs
    (`team_settings.DEFAULT_PROGRAMS`) and the first word of every argv the
    conversation worker builds for each provider it supports
    (`worker_runtime._prepare` over `worker_runtime.SUPPORTED_AGENTS`). A
    program added to either is guarded the day it is added.
    """
    import tempfile
    from collab import team_settings, worker_runtime
    names = set(team_settings.DEFAULT_PROGRAMS.values())
    with tempfile.TemporaryDirectory() as scratch:
        for agent in worker_runtime.SUPPORTED_AGENTS:
            try:
                argv, _ = worker_runtime._prepare(agent, "stub-model", Path(scratch), {})
            except Exception:                              # noqa: BLE001
                continue
            names.add(Path(argv[0]).name)
    return frozenset(names)


#: A reasoner that fails every turn, for a world whose case is ABOUT the worker.
FAILING_REASONER = r"""#!{python}
import sys
sys.stdin.read()
sys.stderr.write("stub reasoner: always fails\n")
sys.exit(3)
"""


#: A reasoner whose behaviour a case switches mid-world, by writing `fail` or
#: `answer` into `<stubs>/reasoner/mode`. Failing, it is FAILING_REASONER.
#: Answering, it speaks the codex adapter's contract – the structured result
#: written to the path after `--output-last-message` – or, run as `claude`,
#: that adapter's: one result record on stdout. It replies to
#: each peer event it was handed with «worker-answer:<the event's text>», so a
#: case can tell which messages a recovered worker answered.
SWITCHED_REASONER = r"""#!{python}
import json, sys
from pathlib import Path
mode = (Path(__file__).parent / "mode").read_text().strip() if (Path(__file__).parent / "mode").exists() else "fail"
data = sys.stdin.read()
CLAUDE = Path(sys.argv[0]).name == "claude"
if mode != "answer" or ("--output-last-message" not in sys.argv and not CLAUDE):
    sys.stderr.write("stub reasoner: failing as told\\n")
    sys.exit(3)
try:
    # The adapter hands the reasoner a PROMPT with the payload JSON inside it:
    # the first object that decodes with an `events` list is the payload.
    payload, decoder, at = {{}}, json.JSONDecoder(), data.find("{{")
    while at >= 0:
        try:
            found, _ = decoder.raw_decode(data, at)
        except ValueError:
            found = None
        if isinstance(found, dict) and isinstance(found.get("events"), list):
            payload = found
            break
        at = data.find("{{", at + 1)
    replies = []
    for event in payload.get("events") or []:
        sender = event.get("sender") or event.get("from") or ""
        text = str(event.get("text") or "")
        if sender and text:
            replies.append({{"to": sender, "text": "worker-answer:" + text[:60], "room": ""}})
    result = {{"summary": "answered", "replies": replies[:8], "escalations": []}}
    if CLAUDE:
        # The claude adapter's contract: one result record on stdout.
        print(json.dumps({{"type": "result", "is_error": False, "structured_output": result}}))
    else:
        out = Path(sys.argv[sys.argv.index("--output-last-message") + 1])
        out.write_text(json.dumps(result))
except Exception:
    import traceback
    with open(Path(__file__).parent / "errors.log", "a") as log:
        log.write(traceback.format_exc() + "\\n---\\n" + data[:2000] + "\\n")
    sys.exit(4)
"""


class World:
    """One private machine: state, settings, a tmux server, and the CLIs."""

    def __init__(self, root: Path, reasoner: str | None = None) -> None:
        self.root = root
        self.name = f"collab-test-{secrets.token_hex(4)}"
        self.bin, self.stubs, self.logs = root / "bin", root / "stubs", root / "logs"
        self.home, self.repo = root / "home", root / "repo"
        for directory in (self.bin, self.stubs, self.logs, self.home, self.repo, root / "state", root / "run"):
            directory.mkdir(parents=True, exist_ok=True)
        (root / "run").chmod(0o700)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True, timeout=30)
        (self.bin / "collab").write_text(f"#!{sys.executable}\nimport sys\nfrom collab.cli import main\n"
                                         "sys.exit(main())\n")
        (self.bin / "collab").chmod(0o755)
        for kind, program, hang in (("codex", "codex", False), ("claude-code", "claude", False),
                                    ("claude-code", "hung", True)):
            (self.stubs / program).write_text(STUB.format(python=sys.executable, kind=kind, hang=hang,
                                                          logdir=str(self.logs),
                                                          deaf=str(self.stubs / "deaf")))
            (self.stubs / program).chmod(0o755)
        # A WORKER'S REASONER, only for a world whose case is about the worker:
        # every worker program name, as a stub that fails every turn, in a
        # directory INSIDE the stubs directory and first on PATH. Otherwise no
        # program name resolves to anything at all (see `guard_programs`).
        path = f"{self.bin}:/usr/bin:/bin"
        if reasoner in ("fail", "switch"):
            self.reasoners = self.stubs / "reasoner"
            self.reasoners.mkdir()
            body = FAILING_REASONER if reasoner == "fail" else SWITCHED_REASONER
            for program in agent_programs():
                (self.reasoners / program).write_text(body.format(python=sys.executable))
                (self.reasoners / program).chmod(0o755)
            path = f"{self.reasoners}:{path}"
        self.env = {
            "PATH": path, "HOME": str(self.home),
            "USER": os.environ.get("USER", "tester"), "LOGNAME": os.environ.get("USER", "tester"),
            "LANG": "C.UTF-8", "TERM": "xterm-256color", "PYTHONPATH": str(SRC),
            "COLLAB_CONFIG": str(root / "config.json"), "COLLAB_STATE_DIR": str(root / "state"),
            "COLLAB_PEERS_DIR": str(root / "peers"), "XDG_RUNTIME_DIR": str(root / "run"),
            "COLLAB_NO_TUNNEL": "1", "STUB_LOG_DIR": str(self.logs),
        }
        self.socket = ""

    # -- settings, tmux, commands -------------------------------------------------

    def configure(self, team: list[dict], profiles: dict | None = None, *, worker: bool = False) -> None:
        profiles = profiles if profiles is not None else {
            "codex": {"argv": [str(self.stubs / "codex")]},
            "claude-code": {"argv": [str(self.stubs / "claude")]}}
        # NO CONVERSATION WORKER unless the case is about it. One auto-starts
        # for every agent and runs that agent's OWN CLI as its reasoner – the
        # real `codex` or `claude`, on a real account. What kept it from doing
        # so in these worlds was only that ~/.local/bin is not on the World's
        # PATH. Machine scope (the settings file's top level), so it binds
        # every agent's daemon; a world that does want a worker gets the
        # failing stub reasoner (`World(reasoner="fail")`), never a real one.
        (self.root / "config.json").write_text(json.dumps(
            {"team": team, "launch_profiles": profiles, "worker_auto_start": worker}))

    def guard_programs(self) -> None:
        """FAIL, before anything starts, if an agent or reasoner program name
        resolves on this world's PATH to anything outside its own stubs."""
        stubs = self.stubs.resolve()
        found = {}
        for program in sorted(agent_programs()):
            where = shutil.which(program, path=self.env["PATH"])
            if where and not Path(where).resolve().is_relative_to(stubs):
                found[program] = where
        if found:
            pytest.fail(f"a real agent CLI is reachable from this test world's PATH: {found}")

    def real_programs(self) -> dict[int, str]:
        """Live processes of this world running an agent program from OUTSIDE its
        stubs – by the first two argv words (a script is `node …/codex` or
        `python …/codex`). Read from /proc, never signalled."""
        stubs, names, found = str(self.stubs.resolve()), agent_programs(), {}
        for pid, _ in self.processes().items():
            try:
                argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[:2]
            except OSError:
                continue
            for word in (a.decode(errors="replace") for a in argv if a):
                if Path(word).name in names and not os.path.realpath(word).startswith(stubs):
                    found[pid] = " ".join(a.decode(errors="replace") for a in argv)
        return found

    def tmux(self, *args: str, check: bool = True) -> str:
        return subprocess.run(["tmux", "-L", self.name, "-f", "/dev/null", *args], env=self.env,
                              check=check, capture_output=True, text=True, timeout=10).stdout

    def start_server(self) -> None:
        subprocess.run(["env", "-i", *(f"{k}={v}" for k, v in self.env.items()),
                        "tmux", "-L", self.name, "-f", "/dev/null", "new-session", "-d", "-s", "main",
                        "-x", "160", "-y", "45", "-c", str(self.repo), "--", "/bin/sh"],
                       check=True, timeout=10)
        self.socket = self.tmux("display-message", "-p", "-t", "main:", "#{socket_path}").strip()

    def window(self, name: str, *argv: str) -> str:
        """A window of the person's own, in the repository; returns its pane id."""
        return self.tmux("new-window", "-d", "-P", "-F", "#{pane_id}", "-t", "main:", "-n", name,
                         "-c", str(self.repo), "--", *argv).strip()

    def type(self, pane: str, text: str) -> None:
        self.tmux("send-keys", "-t", pane, "-l", text)
        self.tmux("send-keys", "-t", pane, "Enter")

    def screen(self, pane: str = "main:0") -> str:
        return self.tmux("capture-pane", "-p", "-t", pane)

    def collab(self, *args: str, home: Path | None = None, timeout: float = 120) -> subprocess.CompletedProcess:
        env = dict(self.env, **({"COLLAB_HOME": str(home)} if home else {}))
        return subprocess.run([str(self.bin / "collab"), *args], env=env, cwd=self.repo, capture_output=True,
                              text=True, timeout=timeout, stdin=subprocess.DEVNULL)

    def shell(self, *args: str, home: Path | None = None, wait: bool = True,
              seconds: float = 120) -> subprocess.CompletedProcess | tuple[Path, Path]:
        """Run `collab ARGS` as the PERSON does: typed into a shell window of their own.

        A command run from the test process has no terminal; one typed into a
        pane runs inside the verified tmux pane, which is what a person's
        `collab bring` does. Output and exit status go to files.
        """
        if not getattr(self, "_cmd", ""):
            self._cmd = self.window("cmd", "/bin/sh")
        self._count = getattr(self, "_count", 0) + 1
        out, rc = self.root / f"cmd{self._count}.out", self.root / f"cmd{self._count}.rc"
        prefix = f"COLLAB_HOME={shlex.quote(str(home))} " if home else ""
        self.type(self._cmd, prefix + shlex.join(["collab", *args])
                  + f" > {shlex.quote(str(out))} 2>&1 < /dev/null; echo $? > {shlex.quote(str(rc))}")
        if not wait:
            return out, rc
        return self.finished(out, rc, seconds)

    def finished(self, out: Path, rc: Path, seconds: float = 120) -> subprocess.CompletedProcess:
        self.wait(lambda: rc.exists() and rc.read_text().strip(), f"{out.name} to finish", seconds)
        return subprocess.CompletedProcess([], int(rc.read_text()), out.read_text(), "")

    # -- what is there ----------------------------------------------------------------

    def panes(self) -> dict[str, dict[str, str]]:
        """pane id -> its pid, command, window and Collab marks, from tmux itself."""
        out = self.tmux("list-panes", "-a", "-F", "\t".join((
            "#{pane_id}", "#{pane_pid}", "#{window_id}", "#{@collab_slot}", "#{@collab_state}",
            "#{@collab_stamp}", "#{@collab_session}")))
        rows = {}
        for line in out.splitlines():
            pane, pid, window, slot, state, stamp, session = (line.split("\t") + [""] * 7)[:7]
            rows[pane] = {"pid": pid, "window": window, "slot": slot, "state": state, "stamp": stamp,
                          "session": session}
        return rows

    def marked(self) -> dict[str, dict[str, str]]:
        """slot -> pane row, for panes Collab marked as running."""
        return {row["slot"]: {**row, "pane": pane} for pane, row in self.panes().items()
                if row["slot"] and row["state"] == "running"}

    def homes(self) -> list[Path]:
        return sorted((self.root / "state").glob("repositories/*/agents/*/.collab"))

    def person(self) -> Path:
        """The state home of whoever typed `collab` – the one the station did not create."""
        found = [h for h in self.homes() if not h.parent.name.startswith("station-")]
        assert len(found) == 1, found
        return found[0]

    def roster(self, home: Path) -> list[dict]:
        done = self.collab("who", "--json", home=home)
        assert done.returncode == 0, done.stderr
        data = json.loads(done.stdout)
        return data.get("participants", data) if isinstance(data, dict) else data

    def station(self, session: str) -> dict:
        code = ("import json; from collab.client.station_ipc import StationClient as S; "
                f"print(json.dumps(S.connect({session!r}).status()))")
        done = subprocess.run([sys.executable, "-c", code], env=self.env, capture_output=True, text=True,
                              timeout=30)
        return json.loads(done.stdout) if done.returncode == 0 else {}

    def sessions(self) -> list[str]:
        return sorted(p.name for p in (self.root / "stations").glob("s_*")) \
            if (self.root / "stations").exists() else []

    def processes(self) -> dict[int, str]:
        """Live processes whose environment or command line names this world – read, never signalled."""
        mark = str(self.root).encode()
        mine, pid = set(), os.getpid()
        while pid > 1:
            mine.add(pid)
            try:
                pid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                break
        found = {}
        for entry in os.listdir("/proc"):
            if not entry.isdigit() or int(entry) in mine:
                continue
            try:
                env = Path(f"/proc/{entry}/environ").read_bytes()
                cmd = Path(f"/proc/{entry}/cmdline").read_bytes().replace(b"\0", b" ")
            except OSError:
                continue
            if mark in env or mark in cmd:
                found[int(entry)] = cmd.decode(errors="replace")[:1000]     # on Python 3.10 a line of ours stands before the name
        return found

    def running(self, module: str) -> list[int]:
        return [pid for pid, cmd in self.processes().items() if f"-m collab.{module}" in cmd]

    def stub_logs(self) -> dict[int, str]:
        return {int(p.stem): written(p) for p in self.logs.glob("*.log")}       # each stand-in writes on

    def listeners_said(self, what: str, lines: int = 30) -> str:
        """The end of the `daemon.log` of whoever `what` names, and of the builder; of the one that wrote last where it is neither. Listeners are processes
        of their own, and pytest captures nothing of them: «timed out» was all that a run on another machine left.

        FOR THE SCRATCH SESSIONS OF TESTS, whose agents are stand-ins. Not to be pointed at a real agent's listener: «wake failed» logs the last 200
        characters of what the wake's command printed, and this goes into a public log."""
        found = {}
        with contextlib.suppress(OSError):
            for profile in self.root.rglob("sessions/s_*/profile.json"):
                with contextlib.suppress(OSError, ValueError):
                    log = profile.parent / "daemon.log"
                    found[str(json.loads(profile.read_text()).get("name"))] = (log.stat().st_mtime, log)
        named = [name for name in sorted(found) if name == "builder" or re.search(rf"\b{re.escape(name)}\b", what)]
        out = ""
        for name in named or sorted(found, key=lambda one: found[one][0])[-1:]:
            with contextlib.suppress(OSError):
                out += f"\n--- the listener of {name}, its last lines\n" + "\n".join(
                    line[:300] for line in found[name][1].read_text(errors="replace").splitlines()[-lines:])
        return out

    def wait(self, check, what: str, seconds: float = 60):
        until, last = time.monotonic() + seconds, None
        while time.monotonic() < until:
            last = check()
            if last:
                return last
            time.sleep(0.1)
        raise AssertionError(f"timed out after {seconds:g} s waiting for {what}; last={last!r}{self.listeners_said(what)}")

    def teardown(self) -> list[str]:
        """Stop the world through its own doors; REPORT, never pattern-kill, what remains.

        A real agent program this world ran is reported whether or not it is
        still running when the rest has stopped: seen at the start of
        teardown, named in the result."""
        real = [f"{pid}: REAL AGENT PROGRAM {cmd}" for pid, cmd in self.real_programs().items()]
        for session in self.sessions():
            # AGAIN WHILE IT IS BUSY, as its refusal asks: it does not stop in the middle of a launch, which is over a second
            # after its window opened. A test that ended in that second left its station running.
            code = f"""import time
from collab.client.station_ipc import StationClient as S, StationRefused
end = time.monotonic() + 15
while True:
    try:
        S.connect({session!r}).stop()
        break
    except StationRefused as refused:
        if refused.kind != "busy" or time.monotonic() > end:
            raise
        time.sleep(0.2)
"""
            subprocess.run([sys.executable, "-c", code], env=self.env, capture_output=True, timeout=30)
        for home in self.homes():
            env = dict(self.env, COLLAB_HOME=str(home))
            subprocess.run([str(self.bin / "collab"), "kill", "--all"], env=env,
                           cwd=self.repo, capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
            # A participant whose enrolment was cut short has a daemon and no
            # profile, which `kill` does not see; its own pid file does.
            for session in sorted((home / "sessions").glob("s_*")):
                if (session / "daemon.pid").exists():
                    subprocess.run([str(self.bin / "collab"), "daemon", "stop", "--session", session.name],
                                   env=env, cwd=self.repo, capture_output=True, timeout=60,
                                   stdin=subprocess.DEVNULL)
        self.tmux("kill-server", check=False)
        until = time.monotonic() + 15
        while self.processes() and time.monotonic() < until:
            time.sleep(0.2)
        (Path(f"/tmp/tmux-{os.getuid()}") / self.name).unlink(missing_ok=True)
        real += [f"{pid}: REAL AGENT PROGRAM {cmd}" for pid, cmd in self.real_programs().items()
                 if f"{pid}: REAL" not in " ".join(real)]
        return real + [f"{pid}: {cmd}" for pid, cmd in self.processes().items()]


def _world(tmp_path_factory, name: str, team: list[dict], profiles: dict | None = None,
           *, reasoner: str | None = None) -> World:
    world = World(tmp_path_factory.mktemp(name), reasoner=reasoner)
    world.configure(team, profiles, worker=reasoner is not None)
    world.guard_programs()
    world.start_server()
    # A WORLD THAT FAILS ITS OWN CHECK IS STOPPED HERE: nobody else holds it yet,
    # so no fixture's `finally` would end the tmux server just started.
    try:
        version = world.collab("--version")
        from collab import __version__
        assert __version__ in version.stdout + version.stderr, "the wrapper must run THIS worktree's collab"
    except BaseException:
        world.teardown()
        raise
    return world


# =========================================================================================
# Cases 1, 2, 3, 5 and 7 share one team: a person types a bare `collab`.
# =========================================================================================

TEAM = [{"slot": "builder", "agent": "codex"}, {"slot": "reviewer", "agent": "claude-code"},
        {"slot": "helper", "agent": "codex", "launch": "on_demand"},
        {"slot": "spare", "agent": "codex", "launch": "on_demand"}]


@pytest.fixture(scope="module")
def team(tmp_path_factory):
    world = _world(tmp_path_factory, "m1-team", TEAM)
    world.facts = {}
    try:
        # Case 7's baseline: a window of the person's own, made BEFORE collab runs.
        world.facts["own_pane"] = world.window("mine", "/bin/sh", "-c", "sleep 3600")
        world.facts["own_row"] = world.panes()[world.facts["own_pane"]]
        # The person's shell for typed commands (World.shell), opened now so no
        # case's before/after pane count sees it appear.
        world._cmd = world.window("cmd", "/bin/sh")
        yield world
    finally:
        left = world.teardown()
        assert not left, f"processes outlived the test: {left}"


def test_1_a_bare_collab_previews_then_starts_the_team_once(team):
    """Preview with nothing started; Enter → hosted, two marked agent windows, three roster rows, dashboard."""
    team.type("main:0", "collab")
    preview = team.wait(lambda: "nothing has started" in team.screen() and team.screen(), "the preview", 30)
    assert "builder" in preview and "reviewer" in preview and "launch" in preview
    assert "none – this session stays on this machine" in preview
    assert not team.running("hub_main") and not team.running("station_main") and not team.running("daemon_main")
    assert not team.marked() and not team.stub_logs()

    team.tmux("send-keys", "-t", "main:0", "Enter")
    team.wait(lambda: "SINCE YOU LEFT" in team.screen(), "the dashboard", 150)
    marked = team.wait(lambda: len(team.marked()) == 2 and team.marked(), "two agent windows", 30)
    assert set(marked) == {"builder", "reviewer"}
    assert len({row["stamp"] for row in marked.values()}) == 2 and all(r["stamp"] for r in marked.values())
    assert len({row["window"] for row in marked.values()}) == 2
    names = sorted(p["name"] for p in team.roster(team.person()))
    assert len(names) == 3 and "builder" in names and "reviewer" in names, names
    team.facts["stamps"] = {slot: row["stamp"] for slot, row in marked.items()}
    team.facts["session"] = team.sessions()[0]


def test_2_a_question_reaches_one_agent_and_its_answer_comes_back(team):
    """Through the real tmux wake recipe into the builder's pane only; the reviewer's pane hears nothing."""
    builder_pid = int(team.marked()["builder"]["pid"])
    reviewer_pid = int(team.marked()["reviewer"]["pid"])
    sent = team.collab("send", "--to", "builder", "question: which test fails?", home=team.person())
    assert sent.returncode == 0, sent.stderr

    def answered():
        got = team.collab("recv", "--peek", "--json", home=team.person())
        return [line for line in got.stdout.splitlines() if "answer: which test fails?" in line]
    team.wait(answered, "the builder's answer", 60)
    # THE ANSWER CAN BE READ BEFORE THE STUB HAS WRITTEN THAT IT SENT IT. The
    # stub logs «SENT rc=0» when its `collab send` returns; the hub has the
    # message – and the person's `recv` shows it – a moment before that. Read
    # at once, the log lacked the line in one run at a load average of 12.
    # Waited for, bounded: the property is that the builder was woken and
    # answered, not that its log is flushed within the same instant.
    team.wait(lambda: "SENT rc=0" in team.stub_logs().get(builder_pid, ""),
              "the builder's stub to record its send", 20)
    logs = team.stub_logs()
    assert "IN collab:" in logs[builder_pid] and "SENT rc=0" in logs[builder_pid]
    assert "IN " not in logs[reviewer_pid], logs[reviewer_pid]


def test_3_quitting_the_dashboard_leaves_the_team_and_collab_again_starts_nothing(team):
    """Detach and reattach: same processes, same stamps, and Enter launches nothing."""
    before = {"hub": team.running("hub_main"), "station": team.running("station_main"),
              "daemons": sorted(team.running("daemon_main")), "stamps": team.facts["stamps"],
              "panes": sorted(team.panes())}
    team.tmux("send-keys", "-t", "main:0", "q")
    team.wait(lambda: "SINCE YOU LEFT" not in team.screen(), "the dashboard to close", 15)
    assert team.running("hub_main") == before["hub"] and team.running("station_main") == before["station"]
    assert sorted(team.running("daemon_main")) == before["daemons"]
    team.type("main:0", "clear; collab")
    # BY WHAT ONLY THE SECOND ONE SAYS: the first plan is still on the screen since Enter prints a few lines and not three hundred.
    preview = team.wait(lambda: "[Enter] open the dashboard" in team.screen() and team.screen(), "the second preview", 30)
    team.facts["second_preview"] = preview
    team.tmux("send-keys", "-t", "main:0", "Enter")
    team.wait(lambda: "SINCE YOU LEFT" in team.screen(), "the dashboard again", 60)
    assert {slot: row["stamp"] for slot, row in team.marked().items()} == before["stamps"]
    assert sorted(team.panes()) == before["panes"]
    assert sorted(team.running("daemon_main")) == before["daemons"]


def test_3b_the_second_preview_says_the_agents_are_running_and_offers_only_the_dashboard(team):
    """Attaching twice must not even PROPOSE a launch: the plan names who is already there."""
    preview = team.facts["second_preview"]
    assert "running as builder" in preview and "running as reviewer" in preview, preview
    assert "[Enter] open the dashboard" in preview


def test_5_a_brought_teammate_appears_once_and_a_repeated_request_starts_nothing(team):
    """`collab bring --slot helper` → one new participant; the same --request again → nothing new."""
    person = team.person()
    op = "op_" + secrets.token_hex(16)
    first = team.shell("bring", "--slot", "helper", "--request", op, "brief: check T1", home=person)
    assert first.returncode == 0, first.stdout + first.stderr
    # WITH ITS STAMP, not merely marked. A window is marked for its slot the
    # moment it opens and stamped once the agent's process is known; captured
    # in between, the «before» stamp was "" and the comparison below failed on
    # a launch that had gone exactly right (seen with the machine under load).
    helper = team.wait(lambda: (mark := team.marked().get("helper")) and mark.get("stamp") and mark,
                       "the helper's window, stamped", 120)
    roster = team.wait(lambda: (r := team.roster(person)) and len(r) == 4 and r, "four participants", 30)
    panes, daemons = sorted(team.panes()), sorted(team.running("daemon_main"))
    again = team.shell("bring", "--slot", "helper", "--request", op, "brief: check T1", home=person)
    assert sorted(team.panes()) == panes and sorted(team.running("daemon_main")) == daemons
    assert len(team.roster(person)) == 4 and team.marked()["helper"]["stamp"] == helper["stamp"]
    assert "refused" in again.stdout or "joined" in again.stdout or "already" in again.stdout, again.stdout
    team.facts["roster4"] = roster


def test_5b_the_brought_teammates_brief_is_delivered_once(team):
    """The brief given to `collab bring` reaches the new agent exactly once.

    Counted as MESSAGES: the request's own op event also carries the brief in
    its body and is visible to every participant that reads operations, so the
    text appears there too — that is the request, not a delivery."""
    helper_pid = int(team.marked()["helper"]["pid"])
    delivered = '"text": "brief: check T1"'
    # AT THE WAKER'S PACE, read from the helper's own wake configuration: a
    # `settle` before the first notice, then at most one per `min_gap`. The
    # earlier 15 s held only because the conversation worker, auto-started
    # and failing at once for want of a reasoner, sent its own notice first;
    # with the worker off in every world (`World.configure`) the agent's
    # ordinary wake is what delivers, and it takes its settle.
    home, session = _home_of(team, "helper")
    wake = home / "sessions" / session / "wake"
    # WAITED FOR: the wake is armed once the agent has stood in its pane for a second, and a script host is waited out first.
    team.wait((wake / "config.json").exists, "the helper's wake", 15)
    pace = json.loads((wake / "config.json").read_text())
    try:
        last = json.loads((wake / "state.json").read_text()).get("delivered_at") or 0.0
    except FileNotFoundError:
        last = 0.0
    bound = max(pace["settle"], last + pace["min_gap"] + pace["settle"] - time.time()) + 20
    team.wait(lambda: delivered in team.stub_logs().get(helper_pid, ""), "the brief in the helper's pane", bound)
    assert team.stub_logs()[helper_pid].count(delivered) == 1


def test_5c_a_station_killed_mid_launch_leaves_an_uncertain_operation_that_is_never_replayed(team):
    """SIGKILL the station (its own recorded pid, stamp-checked) while it enrols `spare`; retry the same id."""
    from collab.client.exclusive import decode
    person, session = team.person(), team.facts["session"]
    op = "op_" + secrets.token_hex(16)
    known = set(team.homes())
    out, rc = team.shell("bring", "--slot", "spare", "--request", op, "go", home=person, wait=False)
    if True:
        # Mid-launch: the station is enrolling the new participant – its
        # listener has started – and no window is open yet.
        spare = team.wait(lambda: next((h for h in team.homes() if h not in known
                                        and list((h / "sessions").glob("s_*/daemon.pid"))), None),
                          "the spare slot's enrolment to start its listener", 60)
        team.facts["spare_home"] = spare
        record = json.loads((team.root / "stations" / session / "station.json").read_text())
        stamp = decode(record["stamp"])
        assert stamp.pid == record["pid"] and stamp.alive(), "the recorded station is not the live one"
        os.kill(stamp.pid, signal.SIGKILL)
        team.finished(out, rc, 60)
    assert "spare" not in team.marked()
    retry = team.shell("bring", "--slot", "spare", "--request", op, "go", home=person)
    status = team.wait(lambda: team.station(session), "a restarted station", 30)
    said = retry.stdout + retry.stderr
    assert "uncertain" in said or "failed" in said, said
    assert "spare" not in team.marked()
    assert op in status.get("uncertain", []) or "failed" in said
    again = team.shell("bring", "--slot", "spare", "--request", op, "go", home=person)
    assert "spare" not in team.marked() and ("uncertain" in again.stdout or "failed" in again.stdout)


def test_5d_a_launch_cut_short_by_a_crash_leaves_no_orphan_daemon(team):
    """Whatever the crash interrupted, no listener is left running for a launch that never completed."""
    spare = str(team.facts["spare_home"]).encode()

    def orphans():
        found = []
        for pid in team.running("daemon_main"):
            try:
                environ = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
            except OSError:
                continue                    # gone between the listing and the read: not an orphan
            if b"COLLAB_HOME=" + spare in environ:
                found.append(pid)
        return found

    # WAITED FOR, NOT SAMPLED. A restarted station settles what the crash left
    # on a thread of its own, off the request path, so the command that
    # restarted it returns first. Asked the instant that command returned, this
    # failed in one run of two on a loaded machine while the listener was
    # still being stopped; the property is that none REMAINS. Thirty seconds
    # is the bound, not the expectation.
    deadline = time.monotonic() + 30
    while orphans() and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not orphans(), f"listener(s) {orphans()} still run for the interrupted spare launch"


def test_6a_a_non_interactive_bare_collab_prints_the_overview(team):
    """A script, a pipe, an agent: the overview, exit 0, nothing started."""
    before = sorted(team.panes())
    done = team.collab()
    assert done.returncode == 0 and "collab" in done.stdout and "nothing has started" not in done.stdout
    assert sorted(team.panes()) == before


def test_7_no_unrelated_pane_or_window_was_touched(team):
    """The window the person opened before anything ran is exactly as it was."""
    own = team.facts["own_pane"]
    row = team.panes()[own]
    assert row == team.facts["own_row"]
    assert not row["slot"]


# -- 5.1's remaining acceptance checks: a denied launch, an offline daemon, a disk error --

def _add_slots(world, *slots):
    cfg = json.loads((world.root / "config.json").read_text())
    names = {s["slot"] for s in cfg["team"]}
    cfg["team"] += [s for s in slots if s["slot"] not in names]
    (world.root / "config.json").write_text(json.dumps(cfg))


def _settled(world, session, slot, seconds=60):
    """The station's final word on a slot: a state past `reserved`, with its class and detail."""
    def look():
        entry = next((e for e in world.station(session).get("slots", []) if e.get("slot") == slot), None)
        return entry if entry and entry.get("state") not in ("reserved", "requested", "started") else None
    return world.wait(look, f"the station to settle {slot}", seconds)


def _home_of(world, name):
    for home in world.homes():
        for profile in home.glob("sessions/s_*/profile.json"):
            if json.loads(profile.read_text()).get("name") == name:
                return home, profile.parent.name
    raise AssertionError(f"no state home for {name}")


def test_8a_a_disabled_slot_is_denied_with_its_class_and_nothing_starts(team):
    """`launch: disabled` means collab leaves that agent alone: a request is refused, said, and inert."""
    _add_slots(team, {"slot": "off", "agent": "codex", "launch": "disabled"})
    before = (sorted(team.panes()), sorted(team.running("daemon_main")), len(team.roster(team.person())))
    op = "op_" + secrets.token_hex(16)
    done = team.shell("bring", "--slot", "off", "--request", op, "brief: anything", home=team.person())
    said = done.stdout + done.stderr
    # Refused at once, or reserved and settled later: asking again with the
    # SAME id reads the station's journal, which says how it ended.
    if "denied" not in said:
        def outcome():
            again = team.shell("bring", "--slot", "off", "--request", op, "brief: anything", home=team.person())
            return again.stdout if "reserved" not in again.stdout else None
        said += team.wait(outcome, "the station's verdict on the disabled slot", 30)
    assert "denied" in said, said
    assert (sorted(team.panes()), sorted(team.running("daemon_main")), len(team.roster(team.person()))) == before


def test_8b_waking_a_stopped_agent_whose_profile_forbids_an_unattended_start_starts_nothing(team):
    """The helper's CLI has exited; its profile lacks `unattended_start`; a wake must ask a person, not launch."""
    helper = team.marked()["helper"]
    team.tmux("kill-pane", "-t", helper["pane"])            # the person closes the agent's window
    team.wait(lambda: "helper" not in team.marked(), "the helper's window to close", 15)
    before = (sorted(team.panes()), sorted(team.running("daemon_main")))
    done = team.shell("bring", "--wake", "helper", home=team.person())
    said = done.stdout + done.stderr
    if "needs_local_action" not in said:
        said += json.dumps(_settled(team, team.facts["session"], "helper"))
    assert "needs_local_action" in said and "unattended" in said, said
    assert sorted(team.panes()) == before[0] and "helper" not in team.marked()


def test_8c_an_offline_daemon_is_reported_unavailable_with_the_retry_it_offers(team):
    """The reviewer's listener is stopped: a wake for it is not «delivered» – it says unavailable and how to retry."""
    home, session = _home_of(team, "reviewer")
    env = dict(team.env, COLLAB_HOME=str(home))
    stop = subprocess.run([str(team.bin / "collab"), "daemon", "stop", "--session", session], env=env,
                          cwd=team.repo, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    assert stop.returncode == 0, stop.stdout + stop.stderr
    try:
        done = team.shell("bring", "--wake", "reviewer", "brief: are you there?", home=team.person())
        said = done.stdout + done.stderr
        assert "unavailable" in said and "--request" in said, said
    finally:
        subprocess.run([str(team.bin / "collab"), "daemon", "start", "--session", session], env=env,
                       cwd=team.repo, capture_output=True, timeout=60, stdin=subprocess.DEVNULL)


def test_8d_a_read_only_journal_refuses_or_holds_and_the_session_keeps_working(team):
    """A disk error under the station's journal: never acknowledged as queued; chat still flows."""
    _add_slots(team, {"slot": "extra", "agent": "codex", "launch": "on_demand"})
    journal = team.root / "stations" / team.facts["session"] / "journal"
    files = [p for p in journal.iterdir() if p.is_file()]
    before = (sorted(team.panes()), len(team.roster(team.person())))
    try:
        for path in files:
            path.chmod(0o400)
        journal.chmod(0o500)
        done = team.shell("bring", "--slot", "extra", "brief: x", home=team.person())
        said = done.stdout + done.stderr
        # Refused, or HELD: recorded at the hub, «not confirmed» here – never
        # reported as reserved, started or joined.
        assert not any(word in said for word in ("reserved", "joined", "acknowledged")), said
        assert "refused" in said or "did not confirm" in said or "failed" in said, said
        chat = team.collab("send", "still talking during the disk error", home=team.person())
        assert chat.returncode == 0, chat.stdout + chat.stderr
        code = ("from collab.client.station_ipc import StationClient as S; "
                f"print(S.connect({team.facts['session']!r}).ping()['state'])")
        ping = subprocess.run([sys.executable, "-c", code], env=team.env, capture_output=True, text=True, timeout=30)
        assert ping.stdout.strip() == "live", ping.stdout + ping.stderr
        assert (sorted(team.panes()), len(team.roster(team.person()))) == before
        team.facts["journal_status"] = team.station(team.facts["session"])
    finally:
        journal.chmod(0o700)
        for path in files:
            path.chmod(0o600)


def test_8e_a_command_with_no_terminal_does_not_take_the_stations_terminal_away(team):
    """A script's `collab bring` must not leave the station unable to open windows for everyone else."""
    session = team.facts["session"]
    assert team.station(session).get("terminal", {}).get("backend") == "tmux"
    team.collab("bring", "--wake", "builder", "brief: from a script", home=team.person())
    assert team.station(session).get("terminal", {}).get("backend") == "tmux"


# =========================================================================================
# Case 4: an agent already running types `collab start`.
# =========================================================================================

def test_4_an_agent_that_starts_collab_takes_its_slot_and_appears_once(tmp_path_factory):
    """Its slot is adopted, only the other slot is launched; a second start says `already running`."""
    world = _world(tmp_path_factory, "m1-start", [{"slot": "builder", "agent": "codex"},
                                                 {"slot": "reviewer", "agent": "claude-code"}])
    try:
        pane = world.window("agent", str(world.stubs / "codex"))
        agent_pid = int(world.panes()[pane]["pid"])
        world.wait(lambda: agent_pid in world.stub_logs(), "the stub agent to start", 15)
        world.type(pane, "!run collab start")
        log = world.wait(lambda: "RAN rc=" in world.stub_logs()[agent_pid] and world.stub_logs()[agent_pid],
                         "collab start to return", 150)
        assert "RAN rc=0" in log, log
        assert "in slot builder" in log, log
        marked = world.wait(lambda: "reviewer" in world.marked() and world.marked(), "the reviewer", 60)
        assert set(marked) == {"reviewer"}, marked            # builder is the caller, not a new process
        session = world.sessions()[0]
        slots = {s["slot"]: s for s in world.station(session)["slots"]}
        assert slots["builder"]["started_by"] == "attached"
        home = next(h for h in world.homes() if not h.parent.name.startswith("station-"))
        roster = world.roster(home)
        assert sum(1 for p in roster if p["name"] == "builder" or p.get("id") == slots["builder"]["participant_id"]) == 1
        counts = (sorted(world.panes()), len(world.roster(home)), sorted(world.running("daemon_main")))
        world.type(pane, "!run collab start")
        log = world.wait(lambda: world.stub_logs()[agent_pid].count("RAN rc=") == 2 and world.stub_logs()[agent_pid],
                         "the second collab start", 120)
        assert "already running" in log.rsplit("RAN rc=", 1)[1], log
        assert (sorted(world.panes()), len(world.roster(home)), sorted(world.running("daemon_main"))) == counts
    finally:
        left = world.teardown()
        assert not left, f"processes outlived the test: {left}"


def test_4b_an_agent_with_no_slot_of_its_kind_still_gets_one_membership(tmp_path_factory):
    """A team without a codex slot: the codex agent that ran `collab start` is one participant."""
    world = _world(tmp_path_factory, "m1-noslot", [{"slot": "reviewer", "agent": "claude-code",
                                                    "launch": "on_demand"}])
    try:
        pane = world.window("agent", str(world.stubs / "codex"))
        agent_pid = int(world.panes()[pane]["pid"])
        world.wait(lambda: agent_pid in world.stub_logs(), "the stub agent to start", 15)
        world.type(pane, "!run collab start")
        log = world.wait(lambda: "RAN rc=" in world.stub_logs()[agent_pid] and world.stub_logs()[agent_pid],
                         "collab start to return", 150)
        assert "RAN rc=0" in log, log
        home = world.homes()[0]
        assert len(world.homes()) == 1 and len(world.roster(home)) == 1
        assert not world.marked()
    finally:
        left = world.teardown()
        assert not left, f"processes outlived the test: {left}"


def test_4c_a_person_arriving_at_a_session_an_agent_hosted_joins_only_on_enter_and_hosts_nothing(tmp_path_factory):
    """An agent hosted the session. The person's bare `collab`: the plan shows the team, `q` joins nobody, Enter joins once.

    Two faults lived here. The plan was drawn AFTER the person had been enrolled,
    so `q` left a new participant and a listener behind under «nothing has
    started»; and after joining, the command asked whether its OWN new listener
    was up yet, could be told «not yet», and hosted a second session beside the
    one it had just joined.
    """
    world = _world(tmp_path_factory, "m1-arrive", [{"slot": "builder", "agent": "codex"},
                                                  {"slot": "reviewer", "agent": "claude-code"}])
    try:
        pane = world.window("agent", str(world.stubs / "codex"))
        agent_pid = int(world.panes()[pane]["pid"])
        world.wait(lambda: agent_pid in world.stub_logs(), "the stub agent to start", 15)
        world.type(pane, "!run collab start")
        log = world.wait(lambda: "RAN rc=" in world.stub_logs()[agent_pid] and world.stub_logs()[agent_pid],
                         "collab start to return", 150)
        assert "RAN rc=0" in log, log
        world.wait(lambda: "reviewer" in world.marked(), "the reviewer", 60)
        home = next(h for h in world.homes() if not h.parent.name.startswith("station-"))
        world.wait(lambda: len(world.roster(home)) == 2, "the agent and the reviewer in the roster", 60)

        def state():
            return (len(world.roster(home)), sorted(world.running("daemon_main")),
                    sorted(world.running("hub_main")), sorted(world.running("station_main")), world.sessions())
        before = state()

        world.type("main:0", "collab")
        preview = world.wait(lambda: "nothing has started" in world.screen() and world.screen(), "the preview", 30)
        assert "Enter joins it from this terminal" in preview, preview
        assert "join the session" in preview and "start 1 agent" not in preview and "start 2 agents" not in preview, preview
        assert state() == before, "drawing the plan changed the session"
        world.type("main:0", "q")
        world.wait(lambda: "nothing was started" in world.screen(), "the command to decline", 30)
        assert state() == before, "declining the plan left something behind"

        world.type("main:0", "clear")
        world.wait(lambda: "nothing has started" not in world.screen(), "a clear screen", 15)
        world.type("main:0", "collab")
        world.wait(lambda: "nothing has started" in world.screen(), "the preview again", 30)
        world.tmux("send-keys", "-t", "main:0", "Enter")
        world.wait(lambda: "SINCE YOU LEFT" in world.screen(), "the dashboard", 150)
        world.wait(lambda: len(world.roster(home)) == 3, "the person in the roster, once", 30)
        after = state()
        assert after[2] == before[2] and after[3] == before[3] and after[4] == before[4], (before, after)
        assert len(after[1]) == len(before[1]) + 1, "exactly one new listener: the person's"
        assert sorted(world.marked()) == ["reviewer"], "no agent was started a second time"
    finally:
        left = world.teardown()
        assert not left, f"processes outlived the test: {left}"


# =========================================================================================
# Case 6: two bare `collab` at once, a missing program, a hung CLI.
# =========================================================================================

RACE_TEAM = [{"slot": "good", "agent": "codex"}, {"slot": "absent", "agent": "codex", "profile": "absent"},
             {"slot": "stuck", "agent": "claude-code", "profile": "stuck"}]


def _race_world(tmp_path_factory, name):
    world = _world(tmp_path_factory, name, RACE_TEAM)
    world.configure(RACE_TEAM, {"codex": {"argv": [str(world.stubs / "codex")]},
                                "absent": {"argv": [str(world.root / "no-such-cli")]},
                                "stuck": {"argv": [str(world.stubs / "hung")]}})
    return world


def test_6c_a_missing_cli_is_reported_on_its_slot_and_a_hung_one_blocks_nobody(tmp_path_factory):
    """`absent` is named missing in the preview and not started; `stuck` never reads its input; `good` runs."""
    world = _race_world(tmp_path_factory, "m1-missing")
    try:
        world.type("main:0", "collab")
        screen = world.wait(lambda: "nothing has started" in world.screen() and world.screen(), "the preview", 30)
        assert "missing:" in screen and "absent" in screen, screen
        world.tmux("send-keys", "-t", "main:0", "Enter")
        marked = world.wait(lambda: {"good", "stuck"} <= set(world.marked()) and world.marked(),
                            "the good and the stuck agents", 150)
        assert "absent" not in marked
        world.wait(lambda: "SINCE YOU LEFT" in world.screen(), "the dashboard", 60)
        assert sorted(world.marked()) == ["good", "stuck"]
        assert len(world.running("station_main")) == 1 and len(world.running("hub_main")) == 1
    finally:
        left = world.teardown()
        assert not left, f"processes outlived the test: {left}"


def test_6b_two_bare_collabs_at_once_make_one_session_and_one_station(tmp_path_factory):
    """Two terminals, one repository, Enter in both within a moment: one session, one station."""
    world = _race_world(tmp_path_factory, "m1-race")
    try:
        second = world.window("second", "/bin/sh")
        for pane in ("main:0", second):
            world.type(pane, "collab")
        for pane in ("main:0", second):
            world.wait(lambda: "nothing has started" in world.screen(pane), f"the preview in {pane}", 30)
        world.tmux("send-keys", "-t", "main:0", "Enter")
        world.tmux("send-keys", "-t", second, "Enter")
        world.wait(lambda: world.sessions(), "a session", 60)
        world.wait(lambda: all("SINCE YOU LEFT" in world.screen(p) or "fail" in world.screen(p)
                               for p in ("main:0", second)), "both commands to finish", 150)
        assert len(world.sessions()) == 1, world.sessions()
        assert len(world.running("station_main")) == 1 and len(world.running("hub_main")) == 1
        assert sorted(world.marked()) == ["good", "stuck"]
    finally:
        left = world.teardown()
        assert not left, f"processes outlived the test: {left}"
