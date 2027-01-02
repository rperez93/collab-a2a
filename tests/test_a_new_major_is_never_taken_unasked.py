"""`collab update`, and the start of a session, when the newest release is another major.

Shown by running it. The list of releases is a server of the test's own, the index a folder of
wheels, the repository a clone of one made here; the pip and the git are the real ones. Nothing
goes to the network, and nothing outside the test's folder is installed.

FOR A PACKAGE, 2.5.0 took it without a word, and at `collab join`: the person who typed the join was
on 3.x afterwards, and the session they were joining refused them.
"""

from __future__ import annotations

import http.server
import json
import os
import pty
import re
import select
import shutil
import socket
import subprocess
import sys
import sysconfig
import threading
import time
import venv
import zipfile
from pathlib import Path
from urllib.request import url2pathname

import pytest

from collab import __version__, update

SRC = Path(update.__file__).resolve().parent
NEXT = int(__version__.split('.')[0]) + 1
ACROSS = f"{NEXT}.0.0"
WITHIN = f"{NEXT - 1}.99.0"
DRIVER = ("import sys; from collab import update; update.RELEASES_API = sys.argv.pop(1); "
          "update.TAGS_API = update.RELEASES_API + '/tags/{major}'; "
          "from collab.cli import main; sys.exit(main(sys.argv[1:]))")


@pytest.fixture()
def releases():
    """GitHub's «latest release», as this test says it is."""
    class Answer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):                                                       # noqa: N802
            if "/tags/" in self.path:
                body = json.dumps([{"ref": f"refs/tags/v{t}"} for t in server.tags]).encode()
            else:
                body = json.dumps({"tag_name": f"v{server.latest}"}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answer)
    server.latest, server.tags = ACROSS, [__version__]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join(10)


def _wheel(folder: Path, version: str, package: Path | None = None) -> Path:
    info, made = f"collab_a2a-{version}.dist-info", folder / f"collab_a2a-{version}-py3-none-any.whl"
    files = {f"{info}/METADATA": f"Metadata-Version: 2.1\nName: collab-a2a\nVersion: {version}\n",
             f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n"}
    if package is None:
        # NOTHING OF COLLAB'S IN IT, but that it says how it was started: one module of the old one's, loaded after the update, and there is a traceback.
        files |= {"collab/__init__.py": f'__version__ = "{version}"\n', "collab/update.py": "", "collab/cli.py":
                  f"import os, sys\ndef main(argv): print('STARTED', '{version}', os.environ.pop('COLLAB_WAS_UPDATED_FROM', ''), *argv)\n"
                  "if __name__ == '__main__': main(sys.argv[1:])\n"}
    else:
        files |= {f"collab/{p.relative_to(package)}": p.read_bytes() for p in package.rglob("*")
                  if p.is_file() and "__pycache__" not in p.parts}
    files[f"{info}/RECORD"] = "".join(f"{name},,\n" for name in [*files, f"{info}/RECORD"])
    with zipfile.ZipFile(made, "w") as z:
        for name, body in files.items():
            z.writestr(name, body)
    return made


@pytest.fixture(scope="module")
def index(tmp_path_factory):
    """What PyPI has: the next of this major, and the next major."""
    folder = tmp_path_factory.mktemp("index")
    for version in (WITHIN, ACROSS):
        _wheel(folder, version)
    return folder


@pytest.fixture(scope="module")
def others(tmp_path_factory):
    """Everything this Python has installed except collab, so that a scratch environment can run it."""
    folder = tmp_path_factory.mktemp("others")
    for entry in Path(sysconfig.get_paths()["purelib"]).iterdir():
        if "collab" not in entry.name.lower() and entry.suffix != ".pth":
            (folder / entry.name).symlink_to(entry)
    return folder


class Machine:
    def __init__(self, root: Path, url: str, python: str, path: str, **env: str):
        self.root, self.url, self.python = root, url, python
        home = root / "home"
        home.mkdir()
        # THE REPOSITORY IT STANDS IN IS ITS OWN. A process of collab's gets no PYTHONPATH out of the repository around it
        # (`own_python.environment`), and that is the first `.git` upwards: one that somebody had in /tmp for a moment made
        # everything here part of it, with `others`, where the pip is: «update failed, carrying on: … No module named pip».
        (root / ".git").mkdir()
        kept = {k: v for k, v in os.environ.items() if not k.startswith(("COLLAB_", "PIP_", "CLAUDE", "ANTIGRAVITY"))}
        self.env = {**kept, "HOME": str(home), "PYTHONPATH": path, "COLLAB_CONFIG": str(root / "c/config.json"),
                    "COLLAB_STATE_DIR": str(root / "state"), "COLLAB_PEERS_DIR": str(root / "peers"),
                    "COLLAB_HOME": str(root / "c/home"), "COLLAB_NO_TUNNEL": "1", "COLLAB_NO_WORKER": "1",
                    "COLLAB_NO_UPDATE_CHECK": "0", "NO_COLOR": "1", **env}         # it looks for a newer one, and `releases` answers

    def _start(self, argv, **how):
        return subprocess.Popen([self.python, "-c", DRIVER, self.url, *argv], cwd=self.root, env=self.env, **how)

    def run(self, *argv: str) -> tuple[int, str]:
        """As a script or an agent runs it: nobody at a terminal."""
        p = self._start(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            out, _ = p.communicate(timeout=120)
        finally:
            p.kill()
        return p.returncode, out

    def type(self, answer: str, *argv: str) -> tuple[int, str]:
        """At a terminal, with `answer` typed when it asks. Never typed before: a question that is
        not asked leaves it untyped, and the output says so."""
        ours, theirs = pty.openpty()
        p = self._start(argv, stdin=theirs, stdout=theirs, stderr=theirs, start_new_session=True)
        os.close(theirs)
        out, typed, until = b"", False, time.monotonic() + 120
        try:
            while time.monotonic() < until:
                if select.select([ours], [], [], 0.2)[0]:
                    try:
                        chunk = os.read(ours, 65536)
                    except OSError:                       # the other end is closed: it has ended
                        break
                    if not chunk:
                        break
                    out += chunk
                    if not typed and b"[y/N]" in out:
                        os.write(ours, answer.encode() + b"\n")
                        typed = True
                elif p.poll() is not None:
                    break
            code = p.wait(30)
        finally:
            p.kill()
            p.wait(30)
            os.close(ours)
        return code, out.decode(errors="replace").replace("\r\n", "\n")


@pytest.fixture()
def package(tmp_path, releases, index, others):
    """A machine with this collab installed from a wheel, by pip, in an environment of its own."""
    where = tmp_path / "env"
    venv.create(where, with_pip=False)
    python = str(where / "bin" / "python")
    machine = Machine(tmp_path, f"http://127.0.0.1:{releases.server_port}/latest", python, str(others),
                      PIP_NO_INDEX="1", PIP_FIND_LINKS=str(index), PIP_DISABLE_PIP_VERSION_CHECK="1")
    first = tmp_path / "first"
    first.mkdir()
    done = subprocess.run([python, "-m", "pip", "install", "--no-deps", "-q", str(_wheel(first, __version__, SRC))],
                          env=machine.env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr

    def installed():
        found = [m[1] for p in where.rglob("collab_a2a-*.dist-info")
                 if (m := re.fullmatch(r"collab_a2a-(.+)\.dist-info", p.name))]
        assert len(found) == 1, found
        return found[0]
    machine.installed = installed
    assert installed() == __version__
    return machine


@pytest.mark.parametrize("argv,lacks", [(("update",), "--major and --yes"), (("update", "--yes"), "--major"), (("update", "--major"), "--yes")])
def test_a_script_or_an_agent_stays_in_its_major_until_it_says_both_words(package, argv, lacks):
    """`--yes` stands in scripts from when every update was one more 2.x; `--major` is what an agent reads in a
    refusal and types. Neither is somebody's word that the session moves."""
    code, out = package.run(*argv)
    assert (code, package.installed()) == (1, __version__), out
    assert f"collab {ACROSS} is available (you have {__version__})" in out
    assert f"{NEXT}.x may not work with {NEXT - 1}.x" in out
    assert "The host and every guest of a session have to move together" in out
    assert f"Nothing was installed: {lacks} missing" in out and "`collab update --major --yes`" in out


def test_joining_a_session_never_takes_the_next_major_not_even_with_update(package):
    """2.5.0 installed it here, before the join it was asked for."""
    for argv in (("join",), ("join", "--update")):
        code, out = package.run(*argv, "http://127.0.0.1:9#nothing", "--name", "ann")
        assert code != 0 and package.installed() == __version__, out
        assert f"collab {ACROSS} is available and was not installed" in out


def test_only_looking_says_what_the_step_means(package):
    code, out = package.run("update", "--check")
    assert (code, package.installed()) == (0, __version__)
    assert f"{NEXT}.x may not work with {NEXT - 1}.x" in out and "To come back" in out


def test_told_to_it_goes_and_the_way_back_it_named_works(package):
    """The way back is run as it was printed, by a shell. It leads to the newest of the old major:
    2.5.0 and older would take the next major again at the next `collab join`."""
    code, out = package.run("update", "--major", "--yes")
    assert (code, package.installed()) == (0, ACROSS), out
    assert f"updated to {ACROSS}" in out
    back = re.search(r"To come back to \d+\.x afterwards: (.+)", out)[1]
    done = subprocess.run(["sh", "-c", back], env=package.env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert package.installed() == WITHIN


@pytest.mark.parametrize("answer,argv,goes", [("n", ("update",), False), ("", ("update", "--yes"), False),
                                              ("", ("update", "--major"), False), ("y", ("update",), True)])
def test_at_a_terminal_it_asks_and_no_answer_is_no(package, answer, argv, goes):
    code, out = package.type(answer, *argv)
    assert f"go to {ACROSS} now? [y/N]" in out
    assert out.index("may not work with") < out.index("[y/N]"), "it asked before it said what it means"
    assert (code, package.installed()) == ((0, ACROSS) if goes else (1, __version__)), out


def test_the_flag_and_yes_ask_nobody(package):
    code, out = package.type("n", "update", "--major", "--yes")
    assert "[y/N]" not in out and (code, package.installed()) == (0, ACROSS), out


def test_an_update_inside_the_major_goes_by_itself_and_stops_before_the_next(package, releases):
    """The list of releases says 2.99 and the index has 3.0 too, as it does for whoever asks with an
    answer of six hours ago: plain `pip install --upgrade` takes the 3.0."""
    releases.latest = WITHIN
    code, out = package.run("update")
    assert (code, package.installed()) == (0, WITHIN), out
    assert "may not work with" not in out


def test_the_sessions_open_on_this_machine_are_named_before_the_question(package):
    peers = Path(package.env["COLLAB_PEERS_DIR"])
    said = subprocess.run(
        [package.python, "-c", "import os; from collab import peers; peers.announce(session_id='s_open', name='ann', "
         f"role='guest', url='http://127.0.0.1:9', repo='/r', home='/h', pid={os.getpid()})"],
        env=package.env, capture_output=True, text=True, timeout=60)
    assert said.returncode == 0 and list(peers.glob("*.json")), said.stderr
    _, out = package.run("update")
    assert "Running on this machine now: s_open (guest, as ann)" in out


def _in_sessions(machine, *who):
    """Records as a hub and a listener leave them, of a process that lives; and what a listener says of itself, which from 3.0 on has its package in it."""
    for (session, name, role, package), pid in zip(who, (os.getpid(), os.getppid(), os.getpid(), os.getppid())):   # a record is one process's
        home = machine.root / "agents" / name
        (folder := home / "sessions" / session).mkdir(parents=True)
        (folder / "status.json").write_text(json.dumps({"state": "live", **({"package": package} if package else {})}))
        done = subprocess.run(
            [machine.python, "-c", "import os; from collab import peers; peers.announce("
             f"session_id={session!r}, name={name!r}, role={role!r}, url='http://127.0.0.1:9', repo='/work/{name}', home={str(home)!r}, pid={pid})"],
            env=machine.env, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr


FOLLOW = "The listeners of this installation go on as the new version by themselves, within some ten seconds"
STILL_OLD = "These run the version from before until they are started again"
ENDS = "ends at its next lost connection"


def _here(machine):
    done = subprocess.run([machine.python, "-c", "from collab.client import own_files; print(own_files.HERE)"], env=machine.env, capture_output=True, text=True, timeout=60)
    return done.stdout.strip()


def test_after_an_update_a_hub_and_an_old_listener_are_named_with_their_commands_and_nobody_who_goes_on_alone(package, releases):
    """Each agent was told to start its listener again, which had gone on by then. A hub does not go on, and neither does a listener of 2.x, which ends
    with a word to nobody. Two agents in one session on one computer are two. Whoever is on another installation is not concerned."""
    releases.latest = WITHIN
    here = _here(package)
    _in_sessions(package, ("s_guest", "ann", "guest", here), ("s_guest", "cal", "guest", None), ("s_host", "bob", "host", here), ("s_other", "dee", "host", "/another/collab"))
    code, out = package.run("update")
    assert (code, package.installed()) == (0, WITHIN), out
    said = out[out.index(FOLLOW):]
    assert out.index("updated to") < out.index(FOLLOW) < out.index(STILL_OLD) and ENDS in said
    assert sorted(said.strip().splitlines()[2:]) == [
        "    s_guest, as cal, in /work/cal: `collab daemon stop`, then `collab daemon start`",
        "    s_host, hosted by bob, in /work/bob: `collab kill`, then `collab resume s_host`"], "and it is the last that is said"


def test_where_every_listener_goes_on_by_itself_nobody_is_told_to_start_anything(package, releases):
    releases.latest = WITHIN
    _in_sessions(package, ("s_guest", "ann", "guest", _here(package)))
    code, out = package.run("update")
    assert code == 0 and out.strip().splitlines()[-1].strip().startswith(FOLLOW) and STILL_OLD not in out and ENDS not in out, out


def test_a_host_alone_is_told_nothing_of_a_listener_that_ends(package, releases):
    releases.latest = WITHIN
    _in_sessions(package, ("s_host", "bob", "host", _here(package)))
    code, out = package.run("update")
    assert code == 0 and STILL_OLD in out and ENDS not in out and "`collab kill`, then `collab resume s_host`" in out, out


def test_before_the_step_to_the_next_major_it_is_said_that_listeners_are_stopped_first(package):
    _in_sessions(package, ("s_guest", "ann", "guest", None))
    code, out = package.run("update", "--major", "--yes")
    assert f"Listeners have to be stopped before that step, and started again they meet only {NEXT}.x" in out


def test_where_nobody_is_in_a_session_an_update_says_nothing_of_one(package, releases):
    releases.latest = WITHIN
    code, out = package.run("update")
    assert code == 0 and "updated to" in out and "session" not in out, out


@pytest.mark.parametrize("why", ["the index has it not", "the installer fails"])
def test_after_an_update_that_did_not_come_nobody_is_told_to_start_anything_again(package, releases, tmp_path, why):
    releases.latest = WITHIN
    _in_sessions(package, ("s_guest", "ann", "guest", None))
    if why == "the index has it not":
        (empty := tmp_path / "empty").mkdir()
        package.env["PIP_FIND_LINKS"] = str(empty)
    else:
        package.env["PIP_CONSTRAINT"] = str(tmp_path / "no such file")
    code, out = package.run("update")
    assert code == 1 and package.installed() == __version__ and ("failed" in out or "was not installed" in out), out
    assert STILL_OLD not in out and FOLLOW not in out and "daemon stop" not in out, out


def test_when_the_next_major_is_the_newest_release_the_newest_of_this_one_is_still_reached(package, releases):
    """«latest» names 3.0.0 from its day on. 2.5.2 was then neither taken nor mentioned by any `collab update`."""
    releases.tags = [__version__, WITHIN, f"{WITHIN}rc1", ACROSS, "nonsense"]
    _, out = package.run("update", "--check")
    assert f"The newest {NEXT - 1}.x is {WITHIN}" in out and package.installed() == __version__
    code, out = package.run("update")
    assert (code, package.installed()) == (0, WITHIN), out
    assert f"collab {ACROSS} is available" in out and f"{NEXT}.x may not work with {NEXT - 1}.x" in out


def test_a_join_takes_the_newest_of_this_major_and_names_the_next(package, releases):
    releases.tags = [__version__, WITHIN]
    _, out = package.run("join", "http://127.0.0.1:9#nothing", "--name", "ann")
    assert package.installed() == WITHIN and f"collab {ACROSS} is available and was not installed" in out


@pytest.mark.parametrize("latest,argv", [(f"{NEXT}.5.0", ("--major", "--yes")), (f"{NEXT - 1}.99.5", ())])
def test_what_the_index_does_not_have_yet_is_not_said_to_be_installed(package, releases, latest, argv):
    """GitHub names a release before PyPI has it. «updated to 3.0.0» over an unchanged 2.5.1 sends somebody to move their
    session. Here the index has an older one than was named."""
    releases.latest = latest
    code, out = package.run("update", *argv)
    assert code == 1 and f"{latest} was not installed: this is {package.installed()}" in out, out
    assert "updated to" not in out


AGAIN = "nothing was started, and nothing was sent – run the same command again"


def _nothing_done(machine, out):
    assert "Traceback" not in out and not list(machine.root.rglob("hub.json")) and not list(machine.root.rglob("profile.json")), out


@pytest.mark.parametrize("command", ["host", "join"])
def test_a_command_that_updated_collab_starts_again_as_the_new_one(package, releases, command):
    """It said «re-run your command» and went on, half old and half new. Now all of it is the new one, with the same words, and the old
    one had done nothing."""
    releases.latest = WITHIN
    with socket.create_server(("127.0.0.1", 0)) as host:
        host.settimeout(0.5)
        argv = {"host": ("host", "--no-tunnel", "--name", "ann"), "join": ("join", f"http://127.0.0.1:{host.getsockname()[1]}#invite", "--name", "ann")}
        code, out = package.run(*argv[command])
        with pytest.raises(TimeoutError):
            host.accept()                                           # and nobody was asked
    assert (code, package.installed()) == (0, WITHIN), out
    assert f"collab was updated from {__version__} to {WITHIN}: the command starts again as {WITHIN}" in out
    assert out.count("STARTED") == 1 and f"STARTED {WITHIN} {__version__} {' '.join(argv[command])}" in out, out
    _nothing_done(package, out)


def test_it_goes_by_what_is_on_the_disk_and_not_by_what_was_announced(package, releases):
    """The index had an older one than GitHub named. «Not installed», said the update, and the join went on over other files."""
    releases.latest = f"{NEXT - 1}.99.5"
    code, out = package.run("join", "http://127.0.0.1:9#nothing", "--name", "ann")
    assert code == 0 and f"STARTED {WITHIN} {__version__} join" in out, out


def test_an_update_that_changed_nothing_holds_no_command_up(package, releases, tmp_path):
    """No network, no such release: the command is of one version still, and goes on as ever."""
    releases.latest = WITHIN
    (empty := tmp_path / "empty").mkdir()
    package.env["PIP_FIND_LINKS"] = str(empty)
    code, out = package.run("join", "http://127.0.0.1:9#nothing", "--name", "ann")
    assert f"{WITHIN} was not installed" in out and "cannot reach" in out and AGAIN not in out and code == 1 and package.installed() == __version__, out


def test_what_the_update_asks_afterwards_is_loaded_before_the_files_are_replaced(tmp_path):
    """Which skills and status lines are installed is asked after it, by the process that is still the old one. The new files
    under it would answer, or fail, and that is swallowed there: the skills stayed the old text without a word."""
    code = ("import sys; from collab import update\n"
            "def replaced(**_): print(*sorted(m for m in ('collab.skills', 'collab.statusline.install') if m in sys.modules)); return False, ''\n"
            "update.apply_update = replaced; update._version_now = lambda: ''\n"
            "print(*(m for m in ('collab.skills', 'collab.statusline.install') if m in sys.modules), 'at first')\n"
            "update._install(update.UpdateInfo(current='1', latest='2', available=True), across=False, said=True)")
    done = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(SRC.parent)}, capture_output=True, text=True, timeout=60)
    assert done.stdout.splitlines()[:2] == ["at first", "collab.skills collab.statusline.install"], done.stdout + done.stderr


# --- a checkout ----------------------------------------------------------------

@pytest.fixture()
def checkout(tmp_path, releases):
    """A clone that follows a branch which can move on, with an `install.sh` that only says it ran."""
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}

    def git(where, *argv):
        done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(where), *argv],
                              env=env, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()
    origin, clone = tmp_path / "origin", tmp_path / "clone"
    shutil.copytree(SRC, origin / "src" / "collab", ignore=shutil.ignore_patterns("__pycache__"))
    (origin / "install.sh").write_text("#!/bin/sh\necho ran >> installed.log\n")
    (origin / "install.sh").chmod(0o755)
    (origin / ".gitignore").write_text("__pycache__/\ninstalled.log\n")
    git(origin, "init", "-q", "-b", "main")
    git(origin, "add", "-A")
    git(origin, "commit", "-q", "-m", "now")
    git(tmp_path, "clone", "-q", str(origin), str(clone))
    machine = Machine(tmp_path, f"http://127.0.0.1:{releases.server_port}/latest", sys.executable, str(clone / "src"),
                      GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")

    def branch_goes_to(version):
        init = origin / "src" / "collab" / "__init__.py"
        init.write_text(init.read_text().replace(f'"{__version__}"', f'"{version}"'))
        git(origin, "commit", "-q", "-a", "-m", version)
    machine.branch_goes_to = branch_goes_to
    machine.git, machine.origin, machine.clone = git, origin, clone
    git(origin, "tag", f"v{__version__}")
    git(clone, "fetch", "-q", "--tags")
    machine.head = lambda: git(clone, "rev-parse", "HEAD")
    machine.there = lambda: git(origin, "rev-parse", "HEAD")
    machine.ran = lambda: (clone / "installed.log").exists()
    return machine


def test_a_checkout_is_not_pulled_across_by_a_branch_ahead_of_the_release(checkout, releases):
    """`main` is at the next major from the day it is merged; the newest release still is of this one."""
    releases.latest = WITHIN
    checkout.branch_goes_to(ACROSS)
    before = checkout.head()
    code, out = checkout.run("update", "--yes")
    assert (code, checkout.head(), checkout.ran()) == (1, before, False), out
    assert f"is at {ACROSS}" in out and "nothing was pulled" in out


def test_a_checkout_goes_across_when_told_to_and_inside_its_major_as_ever(checkout, releases):
    checkout.branch_goes_to(WITHIN)
    releases.latest = WITHIN
    code, out = checkout.run("update", "--yes")
    assert (code, checkout.head(), checkout.ran()) == (0, checkout.there(), True), out


@pytest.mark.parametrize("installer", ["runs", "fails"])
def test_a_host_that_pulled_its_checkout_is_of_one_version_also_where_the_installer_failed(checkout, releases, installer):
    """The files are pulled before the installer runs: «update failed» was said, and the session was hosted half by each. Where it failed
    the command ends, so that this is read and not lost above a session."""
    if installer == "fails":
        (checkout.origin / "install.sh").write_text("#!/bin/sh\nexit 1\n")
    checkout.branch_goes_to(WITHIN)
    releases.latest = WITHIN
    argv = ("host", "--no-tunnel", "--name", "ann", "--update", "--no-daemon")
    try:                                    # from the first command on: its hub outlived the test
        code, out = checkout.run(*argv)
        assert checkout.head() == checkout.there(), out
        if installer == "fails":
            assert code == 75 and f"to {WITHIN}: {AGAIN}" in out, out
            _nothing_done(checkout, out)
            code, out = checkout.run(*argv)
            assert AGAIN not in out, out
        else:
            assert f"the command starts again as {WITHIN}" in out, out
        assert code == 0 and "starting as" in out and "Traceback" not in out, out
    finally:
        checkout.run("kill")


def test_a_checkout_is_taken_to_the_next_major_only_by_both_words(checkout):
    checkout.branch_goes_to(ACROSS)
    before = checkout.head()
    code, out = checkout.run("update", "--yes")
    assert (code, checkout.head()) == (1, before) and "may not work with" in out, out
    code, out = checkout.run("update", "--major")
    assert (code, checkout.head()) == (1, before) and "--yes missing" in out, out
    code, out = checkout.run("update", "--major", "--yes")
    assert (code, checkout.head(), checkout.ran()) == (0, checkout.there(), True), out


def test_the_line_an_agent_is_given_for_a_checkout_has_the_guard_in_it(checkout, releases):
    """M1 of the read: with 3.0 merged and 2.5.2 the newest release, `cd … && git pull && ./install.sh` was printed. Run as it
    stood, it gave 3.0.0 without a word."""
    releases.latest = WITHIN
    checkout.branch_goes_to(ACROSS)
    before = checkout.head()
    for argv in (("update",), ("join", "http://127.0.0.1:9#nothing", "--name", "ann")):
        _, out = checkout.run(*argv)
        line = out.split("update with: ")[1].splitlines()[0]
        assert "git" not in line and line.split()[0] == "collab"
        code, said = checkout.run(*line.split()[1:])
        assert (code, checkout.head()) == (1, before) and f"is at {ACROSS}" in said


def test_the_major_of_the_branch_is_what_is_told_and_what_is_reported(checkout, releases):
    """M2: the release list says 2.99 and the branch is at 3.0. `--major` took 3.0.0 and said «updated to 2.99.0»."""
    releases.latest = WITHIN
    checkout.branch_goes_to(ACROSS)
    before = checkout.head()
    code, out = checkout.type("n", "update", "--major")
    assert f"go to {ACROSS} now?" in out and f"{NEXT}.x may not work with {NEXT - 1}.x" in out, out
    assert (code, checkout.head()) == (1, before)
    code, out = checkout.run("update", "--major", "--yes")
    assert (code, checkout.head()) == (0, checkout.there()) and f"updated to {ACROSS}" in out, out
    assert f"updated to {WITHIN}" not in out


def test_a_branch_that_does_not_say_its_version_is_not_pulled(checkout, releases):
    releases.latest = WITHIN
    init = checkout.origin / "src" / "collab" / "__init__.py"
    init.write_text("from ._made import version as __version__\n")
    checkout.git(checkout.origin, "commit", "-q", "-a", "-m", "elsewhere")
    before = checkout.head()
    code, out = checkout.run("update", "--yes")
    assert (code, checkout.head()) == (1, before) and "does not say which version it is" in out, out


def test_a_checkout_that_came_back_goes_on_inside_its_major(checkout, releases):
    """The way back as it is printed, run by a shell. It leaves the checkout at a tag and on no branch, and its next
    update said «HEAD does not point to a branch». The branch is at 3.0 for good, so it goes from tag to tag."""
    git, origin = checkout.git, checkout.origin
    git(origin, "checkout", "-q", "-b", "line")
    checkout.branch_goes_to(WITHIN)
    git(origin, "tag", f"v{WITHIN}")
    newer = git(origin, "rev-parse", "HEAD")
    git(origin, "checkout", "-q", "main")
    checkout.branch_goes_to(ACROSS)
    at_first = checkout.head()
    code, out = checkout.run("update", "--major", "--yes")
    assert (code, checkout.head()) == (0, checkout.there()), out
    back = re.search(r"To come back to \d+\.x afterwards: (.+)", out)[1]
    done = subprocess.run(["sh", "-c", back], env=checkout.env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and checkout.head() == at_first, done.stderr
    releases.tags = [__version__, WITHIN]
    code, out = checkout.run("update", "--yes")
    assert (code, checkout.head()) == (0, newer) and f"updated to {WITHIN}" in out, out


def test_a_checkout_on_no_branch_with_work_of_its_own_is_left_alone(checkout, releases):
    releases.latest = WITHIN
    checkout.git(checkout.origin, "tag", f"v{WITHIN}")
    checkout.git(checkout.clone, "checkout", "-q", "--detach")
    checkout.git(checkout.clone, "commit", "-q", "--allow-empty", "-m", "mine")
    mine = checkout.head()
    code, out = checkout.run("update", "--yes")
    assert (code, checkout.head()) == (1, mine) and "commits that" in out, out


# --- pipx and uv, which are not on every machine ---------------------------------

def _how(monkeypatch, kind, command):
    seen = []
    monkeypatch.setattr(update, "installed_as", lambda: update.Install(kind, Path("/env"), command))

    def run(argv, **how):
        held = how["env"].get("PIP_CONSTRAINT", "")
        assert " " not in held, "a list, split at spaces"
        seen.append((argv, Path(url2pathname(held.removeprefix("file://"))).read_text() if held else "", how["env"].get("UV_CONSTRAINT", "")))
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(update.subprocess, "run", run)
    return seen


def test_pipx_and_uv_are_given_the_bound_in_the_form_each_honours(monkeypatch, tmp_path):
    """Run by hand on 2026-12-27 with uv 0.14.0 and pipx 1.22.0 (over uv and over pip) against wheels of
    2.5.1, 2.5.2 and 3.0.0: `uv tool upgrade` went to 3.0.0 past UV_CONSTRAINT and stopped at 2.5.2 with
    the specifier; `pipx upgrade` stopped at 2.5.2 with the constraint file."""
    monkeypatch.delenv("PIP_CONSTRAINT", raising=False)
    monkeypatch.delenv("UV_CONSTRAINT", raising=False)
    # A FOLDER WITH A SPACE: as a path, both tools read it as two files, and no 2.x update went through.
    # As this address both took it (pipx over pip and over uv, by hand on the same day).
    (spaced := tmp_path / "a b").mkdir()
    monkeypatch.setattr(update.tempfile, "tempdir", str(spaced))
    bound = f"collab-a2a<{NEXT}"
    seen = _how(monkeypatch, "uv", ["uv", "tool", "upgrade", "collab-a2a"])
    assert update.apply_update()[0] and update.apply_update(across=True)[0]
    assert [argv for argv, *_ in seen] == [["uv", "tool", "upgrade", bound],
                                           ["uv", "tool", "install", "--upgrade", "collab-a2a"]]
    seen = _how(monkeypatch, "pipx", ["pipx", "upgrade", "collab-a2a"])
    assert update.apply_update()[0] and update.apply_update(across=True)[0]
    assert seen[0][1].strip() == bound and seen[0][2], "pipx runs pip or uv; each has its own variable"
    assert seen[1] == (["pipx", "upgrade", "collab-a2a"], "", "")
