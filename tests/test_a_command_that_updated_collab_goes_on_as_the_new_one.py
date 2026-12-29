"""`collab host` and `collab join` update collab at their start. What they do then is the new version's, all of it.

THE OLD ONE WENT ON, with what it had in memory, and loaded the rest from the new files. The first `collab host` after an update from
2.5.0 to 2.5.1 ended in «cannot import name 'is_sound'»; from 2.4.4 in another, with a hub left running behind it. Within 3.x it starts
again as the new version; what 2.x does that takes 3.0 is that it ends, and says so. The released code is from its tags; the installer
alone is a stand-in, that puts the new files in the old ones' place as pip does.
"""
from __future__ import annotations

import json
import os
import pty
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from collab import __version__, cli, half_updated, own_python, update
from collab.server.session import ENDING_WAIT

ROOT = Path(__file__).resolve().parents[1]
#: Within the major of this tree: a release of 2.x that takes it goes across.
NEXT = f"{__version__.partition('.')[0]}.99.0"
AGAIN = f"[warn] collab was updated from {{}} to {NEXT}: the command starts again as {NEXT}"
ENDS = f"[warn] collab was updated from {{}} to {NEXT}: nothing was started, and nothing was sent – run the same command again"

#: As the `collab` script starts it. A second start runs this too, and has nothing left to install.
COMMAND = """
import os, sys
from types import SimpleNamespace
import collab.cli as cli
from collab import update
site = os.environ["SITE"]
def install(*a, **k):
    os.rename(site + "/src/collab", site + "/was"); os.rename(site + "/next", site + "/src/collab")
    print("INSTALLED", flush=True)
    return True, ""
update.check = lambda *a, **k: update.UpdateInfo(available=cli.__version__ != os.environ["NEXT"], latest=os.environ["NEXT"], current=cli.__version__)
if hasattr(update, "replaced_by"):                       # this release's own: all of its updater but the installer
    update.apply_update, update.refresh_installed = install, lambda: []
    update.installed_as = lambda *a, **k: SimpleNamespace(kind="pip", where=None)
else:
    update.prompt_and_maybe_update = install
start = os.execve
def started_again(program, argv, env):
    # what the old command has made by then
    print("MADE", sorted(os.path.relpath(os.path.join(at, f), os.environ["HOME"]) for top in ("state", "s", "work") for at, _, files in os.walk(os.path.join(os.environ["HOME"], top)) for f in files), flush=True)
    start(program, argv, env)
os.execve = started_again
sys.exit(cli.main())
"""


class Machine:
    """A home of its own, and an installation that is replaced under the first command."""

    def __init__(self, where: Path, tag: str):
        self.where, self.site = where, where / "site"
        (where / "work").mkdir(parents=True)
        self.site.mkdir()
        self.script = where / "bin" / "collab"                  # a file, as the installed one is
        self.script.parent.mkdir()
        self.script.write_text(COMMAND)
        if tag == "this one":
            shutil.copytree(ROOT / "src", self.site / "src", ignore=shutil.ignore_patterns("__pycache__"))
            self.was = __version__
        else:
            packed = subprocess.run(["git", "-C", str(ROOT), "archive", tag, "src"], capture_output=True)
            if packed.returncode:
                pytest.skip(f"this checkout has no tag {tag}")
            subprocess.run(["tar", "-x", "-C", str(self.site)], input=packed.stdout, check=True)
            self.was = tag[1:]
        shutil.copytree(ROOT / "src" / "collab", self.site / "next", ignore=shutil.ignore_patterns("__pycache__"))
        init = self.site / "next" / "__init__.py"
        init.write_text(re.sub(r'__version__ = "[^"]+"', f'__version__ = "{NEXT}"', init.read_text()))
        self.env = {"PATH": "/usr/bin:/bin", "HOME": str(where), "LANG": "C.UTF-8", "TERM": "xterm", "NO_COLOR": "1", "SITE": str(self.site), "NEXT": NEXT,
                    "PYTHONPATH": str(self.site / "src"), "COLLAB_NO_TUNNEL": "1", "COLLAB_NO_WORKER": "1", "COLLAB_CONFIG": str(where / "c" / "config.json"),
                    "COLLAB_HOME": str(where / "state"), "COLLAB_STATE_DIR": str(where / "s"), "COLLAB_PEERS_DIR": str(where / "peers"), "COLLAB_NGROK_API_PORTS": ""}

    def types(self, *words: str) -> tuple[int, str, str]:
        """INTO FILES: a hub that the command starts keeps a pipe open."""
        with (self.where / "out").open("w+") as out, (self.where / "err").open("w+") as err:
            done = subprocess.run([sys.executable, str(self.script), *words], cwd=self.where / "work", env=self.env, stdin=subprocess.DEVNULL, stdout=out, stderr=err, timeout=90)
            out.seek(0), err.seek(0)
            return done.returncode, out.read(), err.read()

    def hubs(self) -> list[dict]:
        """The environment of each hub that runs from this home."""
        found = []
        for one in Path("/proc").glob("[0-9]*"):
            try:
                env = dict(x.split("=", 1) for x in (one / "environ").read_bytes().decode(errors="replace").split("\0") if "=" in x)
                if env.get("HOME") == str(self.where) and b"collab.hub_main" in (one / "cmdline").read_bytes():
                    found.append(env)
            except OSError:
                pass
        return found

    def sessions(self) -> list[str]:
        return sorted({p.name for top in ("state", "s", "work") for p in (self.where / top).rglob("sessions/s_*")})

    def over(self) -> None:
        # BY THE SCRIPT: `-m` would run what lies in that folder, and a hub outlived the test that puts a `collab` there.
        subprocess.run([sys.executable, str(self.script), "kill"], cwd=self.where / "work", env=self.env, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)


#: With a bare `collab` that asks, and a `start`; what `host` and `join` of every release do is in `test_a_command_that_updated_itself_is_typed_again.py`.
#: 2.5.1 is the first that never takes another major there.
RELEASES = ["v2.5.0", "this one"]
proc = pytest.mark.skipif(sys.platform != "linux", reason="what runs is read from /proc here")


@pytest.fixture
def machine(tmp_path):
    made, umask = [], os.umask(0o022)
    os.umask(umask)

    def make(tag: str, name: str = "m") -> Machine:
        if tag == "v2.5.0":
            # IT DOES NOT FIND ITS OWN SESSION UNDER UBUNTU'S 0002: its folders were open to the group, and it trusts none that are. 2.5.1 mended that, and it is
            # not what these tests ask.
            os.umask(umask | 0o022)
        made.append(Machine(tmp_path / name, tag))
        return made[-1]
    yield make
    for one in made:
        one.over()
    os.umask(umask)


def _until(what, seconds: float = ENDING_WAIT) -> None:
    end = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end, "it never came"
        time.sleep(0.1)


def _port() -> str:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return str(s.getsockname()[1])


def _is_live(one: Machine, tag: str) -> None:
    """THE LISTENER SAYS SO, some seconds after the command. «resumed» and an exit of 0 were said over a session whose own host it did not know."""
    def state() -> str:
        said = one.types("status", "--json")[1]
        return str((json.loads(said[said.index("{"):]).get("state")) if "{" in said else said)
    _until(lambda: state() == "live", 40)


@proc
@pytest.mark.parametrize("kept, home", [(False, "named"), (True, "its own")], ids=["a new session", "a kept one, by a folder nobody named"])
@pytest.mark.parametrize("tag", ["this one"])
def test_a_host_and_then_a_join_that_updated_collab_go_on_as_the_new_one(machine, tag, kept, home):
    """ONE HUB, OF THE NEW VERSION, and one session, which works: both are live. The old command had made nothing by then, and
    the second start says nothing of itself to what it starts. WITH THE STATE FOLDER NAMED AND NOT: collab looks for it by other ways then."""
    ann, bob = machine(tag, "ann"), machine(tag, "bob")
    if home == "its own":
        for one in (ann, bob):
            one.env.pop("COLLAB_HOME")
            one.env["COLLAB_AGENT_ID"] = f"{one.where.name}-in-a-test"
    hosts = ("host", "--no-tunnel", "--port", _port(), "--name", "ann")
    if kept:
        code, out, err = ann.types(*hosts, "--no-update-check")
        assert code == 0, out[-800:] + err
        ann.over()
        _until(lambda: ann.hubs() == [])
    code, out, err = ann.types(*hosts)
    assert code == 0 and AGAIN.format(ann.was) in err and "Traceback" not in err, out[-800:] + err
    assert out.count("INSTALLED") == 1 and ("resumed s_" if kept else "starting as ann") in out
    assert kept or "MADE []" in out, re.search("MADE.*", out)
    [hub], [session] = ann.hubs(), ann.sessions()
    assert half_updated.MARK not in hub
    _is_live(ann, tag)
    invite = next(w for w in out.split() if w.startswith("http") and "#" in w)
    code, out, err = bob.types("join", invite, "--name", "bob")
    assert code == 0 and AGAIN.format(bob.was) in err and "Traceback" not in err, out[-800:] + err
    assert f"joined {session} as bob" in out and out.count("INSTALLED") == 1 and "MADE []" in out
    _is_live(bob, tag)
    # AND AT THE HOST: admitted by a command that then failed, somebody was there for good, offline, with a name that nobody could have again.
    assert _there(ann) == {"ann": [True], "bob": [True]}


def _there(one: Machine) -> dict[str, list[bool]]:
    """Whom the host lists: each name, and is it connected, once for each time it is there."""
    said, found = one.types("who", "--json")[1], {}
    listed = json.loads(said[min(i for i in (said.find("["), said.find("{")) if i >= 0):])
    for row in listed if isinstance(listed, list) else listed["participants"]:
        found.setdefault(row["name"], []).append(bool(row["connected"]))
    return found


@proc
@pytest.mark.parametrize("tag", RELEASES)
def test_start_and_collab_alone_that_join_a_running_session_do_it_as_the_new_one(machine, tag):
    """THEY JOIN IN THEIR OWN PROCESS, where somebody hosts in this repository already. `start` is what an agent types, and went past
    the guard: it said that it was updated, and joined as half of each."""
    one = machine(tag)
    one.env.pop("COLLAB_HOME")
    one.env["COLLAB_AGENT_ID"] = "ann-in-a-test"
    code, out, err = one.types("host", "--no-tunnel", "--port", _port(), "--name", "ann", "--no-update-check")
    assert code == 0, out[-800:] + err
    try:
        one.env["COLLAB_AGENT_ID"] = "bob-in-a-test"
        code, said = _presses_enter(one)
        assert code == half_updated.RUN_IT_AGAIN and ENDS.format(one.was) in said and "Traceback" not in said, said[-1500:]
        _again(one)
        code, out, err = one.types("start")
        if tag != "this one":                                   # across the major: it is told, and types it again
            assert code == half_updated.RUN_IT_AGAIN and ENDS.format(one.was) in err and "MADE" not in out and "joined s_" not in out, out[-800:] + err
            code, said, late = one.types("start")
            out, err = out + said, err + late
            # ITS HOST IS OF 2.x, and the two do not work together: refused in words, and not half in.
            assert code != 0 and "the two do not work together" in said + late and "Traceback" not in said + late, said[-800:] + late
            assert len(one.hubs()) == 1 and len(one.sessions()) == 1
            return
        assert code == 0 and AGAIN.format(one.was) in err and "Traceback" not in err, out[-800:] + err
        assert out.count("INSTALLED") == 1 and out.count("joined s_") == 1
        _is_live(one, tag)
        one.env["COLLAB_AGENT_ID"] = "ann-in-a-test"
        # BOTH LISTENERS, and by a deadline: `_is_live` waits for the one who joined, by its own word. Asked once, the host did not have everybody
        # connected yet, one time in a run of a thousand tests (2026-12-29).
        there, until = _there(one), time.monotonic() + 40
        while not all(all(on) for on in there.values()) and time.monotonic() < until:
            time.sleep(0.1)
            there = _there(one)
        assert list(there.values()) == [[True], [True]], there
    finally:
        one.env["COLLAB_AGENT_ID"] = "bob-in-a-test"
        one.over()
        one.env["COLLAB_AGENT_ID"] = "ann-in-a-test"


@proc
@pytest.mark.parametrize("command", ["host", "start"])
def test_the_last_of_2x_stays_what_it_is_and_says_so(machine, command):
    """2.5.1 GOES ACROSS ONLY WHEN IT IS ASKED TO, by `collab update --major`: whoever hosts or joins means the session they have."""
    one = machine("v2.5.1")
    if command == "host":
        code, out, err = one.types("host", "--no-tunnel", "--port", _port(), "--name", "ann")
        assert code == 0 and f"collab {NEXT} is available and was not installed" in out, out + err
        _is_live(one, "v2.5.1")
    if command == "start":
        out = one.types("start", "--no-tunnel")[1]
    assert "INSTALLED" not in out, out


def _again(one: Machine) -> None:
    """The old files back in their place, and the new ones to be installed once more."""
    os.rename(one.site / "src" / "collab", one.site / "next")
    os.rename(one.site / "was", one.site / "src" / "collab")


def test_there_is_no_other_way_to_the_update():
    """WHOEVER CALLS ONE OF THESE IN ITS OWN PROCESS updates collab in the middle of its own work: `start` did. A new caller says
    `--no-update-check`, or is named in `STARTS_AGAIN` once it has nothing made and nothing sent by then."""
    import ast
    found = set()
    for path in sorted((ROOT / "src" / "collab").rglob("*.py")):
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(function, ast.FunctionDef):
                found |= {(path.name, function.name, name) for call in ast.walk(function) if isinstance(call, ast.Call)
                          if (name := getattr(call.func, "attr", getattr(call.func, "id", ""))) in ("_preflight_update", "cmd_host", "cmd_join", "_cmd_host", "enter_existing")}
    assert found == {("cli.py", "_cmd_host", "_preflight_update"), ("cli.py", "cmd_join", "_preflight_update"), ("cli.py", "cmd_host", "_cmd_host"),
                     ("cli.py", "cmd_resume", "cmd_host"),                                                     # with --no-update-check
                     ("launch_cli.py", "enter_existing", "cmd_join"), ("launch_cli.py", "run_bare", "enter_existing"), ("launch_cli.py", "run_bare", "cmd_host"),
                     ("launch_cli.py", "cmd_start", "enter_existing"), ("launch_cli.py", "cmd_start", "cmd_host")}      # the last with --no-update-check


def _presses_enter(one: Machine) -> tuple[int, str]:
    """`collab` alone at a terminal, with a team that starts nothing, and Enter at what it shows."""
    (one.where / "c").mkdir(exist_ok=True)
    (one.where / "c" / "config.json").write_text(json.dumps({"team": [{"slot": "one", "agent": "claude-code", "launch": "on_demand"}]}))
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(one.where / "work")
        os.execve(sys.executable, [sys.executable, str(one.script), "--terminal", "none"], one.env)
    said, end, pressed = b"", time.monotonic() + 60, False
    try:
        while time.monotonic() < end:
            if select.select([fd], [], [], 0.5)[0]:
                try:
                    said += os.read(fd, 65536)
                except OSError:
                    break
            if not pressed and b"nothing has started" in said:
                os.write(fd, b"\r")
                pressed = True
        else:
            os.kill(pid, signal.SIGTERM)
    finally:
        code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
        os.close(fd)
    return code, said.decode(errors="replace").replace("\r", "")


@proc
@pytest.mark.parametrize("kept", [False, True], ids=["a new session", "a kept one"])
@pytest.mark.parametrize("tag", RELEASES)
def test_collab_alone_ends_with_the_sentence_and_has_started_nothing(machine, tag, kept):
    """ITS PERSON HAS ANSWERED what was on the screen, for a public address perhaps; that is not asked twice behind their back.
    A kept session is brought back by another way, which met the new files elsewhere."""
    one, hosts = machine(tag), ("host", "--no-tunnel", "--port", _port(), "--name", "ann", "--no-update-check")
    if kept:
        assert one.types(*hosts)[0] == 0
        one.over()
        _until(lambda: one.hubs() == [])
    before = one.sessions()
    code, said = _presses_enter(one)
    assert code == half_updated.RUN_IT_AGAIN and "Traceback" not in said, said[-1500:]
    assert ENDS.format(one.was).replace(*(("nothing was started", "no session runs yet") if tag != "this one" and not kept else ("", ""))) in said
    assert one.hubs() == [] and (tag != "this one" or one.sessions() == before)
    code, out, err = one.types(*hosts)
    assert code == 0 and "Traceback" not in err and len(one.hubs()) == 1 and len(one.sessions()) == 1, out[-800:] + err
    _is_live(one, tag)


@pytest.mark.parametrize("main, argv, is_", [
    ("collab.cli", ["host"], "host"), (None, ["--terminal", "none", "join", "x"], "join"), ("collab.cli", [], ""), (None, ["start", "--bring", "x"], "start"), (None, ["--terminal", "none"], ""),
    (None, ["send", "host"], "send"), ("collab.hub_main", ["host"], None), ("collab.daemon_main", ["join"], None), ("pytest.__main__", ["host"], None)])
def test_only_a_command_that_was_typed_is_one(monkeypatch, main, argv, is_):
    """A hub and a listener load our files late too, and an update would end the session with them. And «host» in a message is no command."""
    monkeypatch.setitem(sys.modules, "__main__", SimpleNamespace(__spec__=main and SimpleNamespace(name=main)))
    monkeypatch.setattr(sys, "argv", ["collab", *argv])
    assert half_updated.typed() == is_


@pytest.fixture
def typed_host(monkeypatch):
    """This process as `collab host`, whose files are another version's; what it would have started."""
    began = []
    monkeypatch.setattr(half_updated, "typed", lambda: "host")
    monkeypatch.setattr(half_updated, "there", lambda: NEXT)
    monkeypatch.setattr(half_updated, "second_start_of", "")
    monkeypatch.setattr(sys, "argv", ["/x/bin/collab", "host", "--name", "ann"])

    def execve(program, argv, env):
        began.append((program, argv, env))
        raise SystemExit(0)
    monkeypatch.setattr(os, "execve", execve)
    return began


def test_the_second_start_is_the_same_command_and_the_last_one(typed_host, monkeypatch):
    with pytest.raises(SystemExit):
        half_updated.look()
    [(program, argv, env)] = typed_host
    assert (program, argv, env[half_updated.MARK]) == (sys.executable, own_python.argv("-m", "collab.cli", "host", "--name", "ann"), __version__)
    monkeypatch.setattr(half_updated, "second_start_of", __version__)
    monkeypatch.setattr(update, "check", lambda *a, **k: pytest.fail("it looked for an update again"))
    cli._preflight_update(SimpleNamespace(no_update_check=False, update=False))
    with pytest.raises(SystemExit) as ended:
        half_updated.look()
    assert ended.value.code == half_updated.RUN_IT_AGAIN and len(typed_host) == 1, "nobody starts a third"


@pytest.mark.parametrize("knows_p", [True, False])
@pytest.mark.parametrize("given", [[], ["-I"], ["-W", "ignore"]])
def test_a_script_is_started_again_by_its_path_and_with_the_options_it_had(typed_host, monkeypatch, tmp_path, given, knows_p):
    """collab names itself to its reader by that path. And `-I` in a script's first line says that `PYTHONPATH` is not to be looked at."""
    (script := tmp_path / "collab").write_text("")
    monkeypatch.setattr(own_python, "KNOWS_P", knows_p)
    monkeypatch.setattr(sys, "argv", [str(script), "host", "a b", "-m"])
    monkeypatch.setattr(sys, "orig_argv", ["python", *given, str(script), "host", "a b", "-m"])
    monkeypatch.setitem(sys.modules, "__main__", SimpleNamespace(__spec__=None))
    with pytest.raises(SystemExit):
        half_updated.look()
    [(_, argv, _env)] = typed_host
    ours = own_python.argv(str(script), "host", "a b", "-m")
    assert argv == [ours[0], *given, *ours[1:]]


@proc
@pytest.mark.parametrize("by", ["the script", "an empty entry in PYTHONPATH for the second start alone"])
def test_what_lies_in_the_folder_one_stands_in_does_not_run_as_the_new_collab(machine, by):
    """A `collab` in somebody else's repository. The first start does not see it, by its script's own path; and neither may the second."""
    one = machine("this one")
    marker = one.where / "it ran"
    for name in ("collab/__init__.py", "collab.py", "json.py", "runpy.py"):
        (one.where / "work" / name).parent.mkdir(exist_ok=True)
        (one.where / "work" / name).write_text(f"open({str(marker)!r}, 'a').write({name!r} + '\\n')\nraise SystemExit(9)\n")
    if by != "the script":
        one.script.write_text(COMMAND.replace("start = os.execve\n", "os.environ['PYTHONPATH'] += os.pathsep\nstart = os.execve\n", 1))
    code, out, err = one.types("host", "--no-tunnel", "--port", _port(), "--name", "ann")
    assert code == 0 and AGAIN.format(one.was) in err and not marker.exists(), out[-600:] + err + (marker.read_text() if marker.exists() else "")
    _is_live(one, "this one")
    assert not marker.exists()


def test_the_second_start_gives_its_person_back_their_own_environment(tmp_path):
    """It is started without what `PYTHONPATH` has of the folder, and what it starts then is theirs: their agents, their tools."""
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), own_python.HANDED: "/theirs", half_updated.MARK: "3.0.0"}
    done = subprocess.run([sys.executable, "-c", "import os; from collab import half_updated; print(os.environ['PYTHONPATH'], half_updated.second_start_of, *[k for k in os.environ if k.startswith('COLLAB_PY')])"],
                          env=env, cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert done.stdout.split() == ["/theirs", "3.0.0"], done.stdout + done.stderr


@pytest.mark.parametrize("why", ["it cannot be started", "the old one has not what is asked of it", "nobody can read which version is there", "it is another major"])
def test_where_it_does_not_start_again_it_says_so_and_ends(typed_host, monkeypatch, capsys, why):
    """ACROSS A MAJOR nobody was asked, by 2.5.0 and older: whoever typed it reads that first."""
    was = "2.5.0" if why.endswith("major") else __version__

    def refused(*a):
        raise OSError("no such file")
    if was == __version__:
        monkeypatch.setattr(os, "execve", refused)
    if why.startswith("the old one"):
        monkeypatch.delattr(own_python, "environment")
    with pytest.raises(SystemExit) as ended:
        half_updated.go_on(was, NEXT, known=not why.startswith("nobody"))
    out = capsys.readouterr()
    assert ended.value.code == 75 and ENDS.format(was) in out.err and out.out == "" and typed_host == []
    fault = {"it cannot be started": "OSError", "the old one has not what is asked of it": "AttributeError"}.get(why)
    assert (f"(it could not start again by itself: {fault})" in out.err) if fault else "by itself" not in out.err


def test_the_same_files_and_another_command_go_on(typed_host, monkeypatch):
    monkeypatch.setattr(half_updated, "there", lambda: __version__)
    half_updated.look()
    monkeypatch.setattr(half_updated, "there", lambda: NEXT)
    monkeypatch.setattr(half_updated, "typed", lambda: "status")
    half_updated.look()
    assert typed_host == []


@pytest.mark.parametrize("found, there, is_", [(None, NEXT, None), (__version__, __version__, None), (NEXT, NEXT, NEXT), ("", NEXT, ""), ("", __version__, None)])
def test_an_update_that_changed_nothing_ends_no_command(monkeypatch, found, there, is_):
    """Offline, or not at the index yet: the session that was asked for runs on this version as well as before."""
    monkeypatch.setattr(update, "_found_after", found)
    monkeypatch.setattr(half_updated, "there", lambda: there)
    assert update.replaced_by() == is_


def _takes_3x(one: Machine) -> None:
    """As its person does it, with `collab update --major` or by pip."""
    os.rename(one.site / "src" / "collab", one.site / "was")
    os.rename(one.site / "next", one.site / "src" / "collab")


def _half_made(machine) -> Machine:
    one = machine("v2.5.1")
    begins = ("import sys; from collab.server import session\nsession.Store.add_participant = lambda *a, **k: sys.exit(9)\n"
              "session.create_session('ann', 1)")
    assert subprocess.run([sys.executable, "-c", begins], cwd=one.where / "work", env=one.env, timeout=60).returncode == 9
    return one


@proc
@pytest.mark.parametrize("ran", [False, True], ids=["as it was left", "brought back once by 2.5.1"])
def test_a_session_that_an_update_left_half_made_is_finished_as_it_is_brought_back(machine, ran):
    """FOR WHOEVER WENT FROM 2.5.0 TO 2.5.1, and has it. Nobody is in it, its own host neither."""
    one = _half_made(machine)
    hosts = ("host", "--no-tunnel", "--port", _port(), "--name", "ann")
    if ran:
        code, out, err = one.types(*hosts, "--no-update-check")
        assert "invalid or revoked token" in out + err
        one.over()
        _until(lambda: one.hubs() == [])
    before = one.sessions()
    _takes_3x(one)
    code, out, err = one.types(*hosts)
    assert code == 0 and "resumed s_" in out and "invalid or revoked" not in out + err, out[-800:] + err
    assert one.sessions() == before
    _is_live(one, "v2.5.1")


def test_a_session_that_somebody_was_ever_in_is_not_made_anew(tmp_path, monkeypatch):
    from collab.server import session
    from collab.server.store import Store
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "state"))
    cfg = session.create_session("ann", 1)
    store = Store(cfg.db_path)
    [ann] = store.participants()
    store._db.execute("UPDATE participants SET revoked=1")
    store._db.commit()
    store.close()
    assert session.finish_making(cfg) is False
    store = Store(cfg.db_path)
    assert [p.id for p in store.participants(include_revoked=True)] == [ann.id] and store.policy().revision == 1
    store.close()


@proc
def test_a_real_session_whose_store_was_emptied_is_not_taken_for_a_half_made_one(machine):
    """THE LOSS IS SAID. It came back as `live`, with no message and nobody, and whoever had been in it was never let in again."""
    one = machine("this one")
    hosts = ("host", "--no-tunnel", "--port", _port(), "--name", "ann", "--no-update-check")
    assert one.types(*hosts)[0] == 0
    _is_live(one, "this one")
    one.over()
    _until(lambda: one.hubs() == [])
    [store] = (one.where / "state" / "sessions").glob("*/hub.db")
    for beside in store.parent.glob("hub.db-*"):
        beside.unlink()
    store.write_bytes(b"")
    code, out, err = one.types(*hosts)
    assert code == 1 and "was in use, and" in out + err and "holds nobody and nothing any more; nothing was started" in out + err, out + err
    assert "resumed" not in out and one.hubs() == [] and "collab host --fresh" in out + err


@pytest.mark.parametrize("beside, in_use", [
    ({}, False), ({"profile.json": '{"participant_id": ""}', "inbox.jsonl": ""}, False), ({"profile.json": '{"participant_id": "p_1"}'}, True),
    ({"inbox.jsonl": '{"seq": 1}'}, True), ({"profile.json": "{"}, True), ({"profile.json": '{"participant_id": ""}', "inbox.jsonl": '{"seq": 1}'}, True)])
def test_either_sign_that_a_host_was_ever_let_in_is_enough(tmp_path, monkeypatch, beside, in_use):
    from collab.server import session
    from collab.server.store import Store
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "state"))
    cfg = session.create_session("ann", 1)
    for part in cfg.dir.glob("hub.db*"):
        part.unlink()
    for name, text in beside.items():
        (cfg.dir / name).write_text(text)
    if in_use:
        with pytest.raises(session.StoreLost):
            session.finish_making(cfg)
    else:
        assert session.finish_making(cfg) is True and session.finish_making(cfg) is False
    store = Store(cfg.db_path)
    assert [p.name for p in store.participants(include_revoked=True)] == ([] if in_use else ["ann"])
    store.close()


@proc
def test_a_host_that_its_session_does_not_know_is_told_what_helps(machine):
    """Half made, and a guest has come in by its link since: it is somebody's, so it stays as it is. The words were there and nothing printed them."""
    one = _half_made(machine)
    from collab.server.store import Store
    [db] = (one.where / "state" / "sessions").glob("*/hub.db")
    store = Store(db)
    store.add_participant("bob", "a-token")
    store.close()
    _takes_3x(one)
    code, out, err = one.types("host", "--no-tunnel", "--port", _port(), "--name", "ann")
    assert "invalid or revoked token" in out + err
    assert "this session does not know its own host, so nothing works in it: `collab kill`, then `collab host --fresh` begins a new one" in out + err
