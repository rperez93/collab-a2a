"""`collab host` and `collab join` update collab at their start. What they do then is the new version's, all of it.

THE OLD ONE WENT ON, with what it had in memory, and loaded the rest from the new files. The first `collab host` after an update from
2.5.0 to 2.5.1 ended in «cannot import name 'is_sound'»; from 2.4.4 in another, with a hub left running behind it. Played here with
the released code, from its tags; the installer alone is a stand-in, that puts the new files in the old ones' place as pip does.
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

from collab import __version__, cli, half_updated, update

ROOT = Path(__file__).resolve().parents[1]
NEXT = "2.99.0"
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
update.check = lambda *a, **k: SimpleNamespace(available=True, latest=os.environ["NEXT"], current=cli.__version__, error="", within="")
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
sys.argv = ["collab", *sys.argv[1:]]
sys.exit(cli.main())
"""


class Machine:
    """A home of its own, and an installation that is replaced under the first command."""

    def __init__(self, where: Path, tag: str):
        self.where, self.site = where, where / "site"
        (where / "work").mkdir(parents=True)
        self.site.mkdir()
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
            done = subprocess.run([sys.executable, "-c", COMMAND, *words], cwd=self.where / "work", env=self.env, stdin=subprocess.DEVNULL, stdout=out, stderr=err, timeout=90)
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
        subprocess.run([sys.executable, "-m", "collab.cli", "kill"], cwd=self.where / "work", env=self.env, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)


RELEASES = ["v2.4.4", "v2.5.0", "v2.5.1", "this one"]
proc = pytest.mark.skipif(sys.platform != "linux", reason="what runs is read from /proc here")


@pytest.fixture
def machine(tmp_path):
    made = []

    def make(tag: str, name: str = "m") -> Machine:
        made.append(Machine(tmp_path / name, tag))
        return made[-1]
    yield make
    for one in made:
        one.over()


def _until(what, seconds: float = 20.0) -> None:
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
@pytest.mark.parametrize("tag", RELEASES)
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


def _presses_enter(one: Machine) -> tuple[int, str]:
    """`collab` alone at a terminal, with a team that starts nothing, and Enter at what it shows."""
    (one.where / "c").mkdir(exist_ok=True)
    (one.where / "c" / "config.json").write_text(json.dumps({"team": [{"slot": "one", "agent": "claude-code", "launch": "on_demand"}]}))
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(one.where / "work")
        os.execve(sys.executable, [sys.executable, "-c", COMMAND, "--terminal", "none"], one.env)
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
@pytest.mark.parametrize("tag", RELEASES[1:])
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
    ("collab.cli", ["host"], "host"), (None, ["--terminal", "none", "join", "x"], "join"), ("collab.__main__", [], ""), (None, ["--terminal", "none"], ""),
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
    monkeypatch.setattr(half_updated, "began_as", "")
    monkeypatch.setattr(sys, "orig_argv", ["python", "/x/bin/collab", "host", "--name", "ann"])

    def execve(program, argv, env):
        began.append((program, argv, env))
        raise SystemExit(0)
    monkeypatch.setattr(os, "execve", execve)
    return began


def test_the_second_start_is_the_same_command_and_the_last_one(typed_host, monkeypatch):
    with pytest.raises(SystemExit):
        half_updated.look()
    [(program, argv, env)] = typed_host
    assert (program, argv, env[half_updated.MARK]) == (sys.executable, [sys.executable, "/x/bin/collab", "host", "--name", "ann"], __version__)
    monkeypatch.setattr(half_updated, "began_as", __version__)
    monkeypatch.setattr(update, "check", lambda *a, **k: pytest.fail("it looked for an update again"))
    cli._preflight_update(SimpleNamespace(no_update_check=False, update=False))
    with pytest.raises(SystemExit) as ended:
        half_updated.look()
    assert ended.value.code == half_updated.RUN_IT_AGAIN and len(typed_host) == 1, "nobody starts a third"


@pytest.mark.parametrize("why", ["it cannot be started", "nobody can read which version is there"])
def test_where_it_cannot_start_again_it_says_so_and_ends(typed_host, monkeypatch, capsys, why):
    def refused(*a):
        raise OSError("no such file")
    monkeypatch.setattr(os, "execve", refused)
    with pytest.raises(SystemExit) as ended:
        half_updated.go_on("2.5.1", NEXT, known=not why.startswith("nobody"))
    out = capsys.readouterr()
    assert ended.value.code == 75 and ENDS.format("2.5.1") in out.err and out.out == ""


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


@proc
@pytest.mark.parametrize("ran", [False, True], ids=["as it was left", "brought back once by 2.5.1"])
def test_a_session_that_an_update_left_half_made_is_finished_as_it_is_brought_back(machine, ran):
    """FOR WHOEVER WENT FROM 2.5.0 TO 2.5.1, and has it. Nobody is in it, its own host neither."""
    one = machine("v2.5.1")
    begins = ("import sys; from collab.server import session\nsession.Store.add_participant = lambda *a, **k: sys.exit(9)\n"
              "session.create_session('ann', 1)")
    assert subprocess.run([sys.executable, "-c", begins], cwd=one.where / "work", env=one.env, timeout=60).returncode == 9
    hosts = ("host", "--no-tunnel", "--port", _port(), "--name", "ann")
    if ran:
        code, out, err = one.types(*hosts, "--no-update-check")
        assert "invalid or revoked token" in out + err
        one.over()
        _until(lambda: one.hubs() == [])
    before = one.sessions()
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
