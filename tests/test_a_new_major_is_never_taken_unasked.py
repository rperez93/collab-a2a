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
import subprocess
import sys
import sysconfig
import threading
import time
import venv
import zipfile
from pathlib import Path

import pytest

from collab import __version__, update

SRC = Path(update.__file__).resolve().parent
NEXT = int(__version__.split('.')[0]) + 1
ACROSS = f"{NEXT}.0.0"
WITHIN = f"{NEXT - 1}.99.0"
DRIVER = ("import sys; from collab import update; update.RELEASES_API = sys.argv.pop(1); "
          "from collab.cli import main; sys.exit(main(sys.argv[1:]))")


@pytest.fixture()
def releases():
    """GitHub's «latest release», as this test says it is."""
    class Answer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):                                                       # noqa: N802
            body = json.dumps({"tag_name": f"v{server.latest}"}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answer)
    server.latest = ACROSS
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
        files["collab/__init__.py"] = f'__version__ = "{version}"\n'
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
        kept = {k: v for k, v in os.environ.items() if not k.startswith(("COLLAB_", "PIP_", "CLAUDE", "ANTIGRAVITY"))}
        self.env = {**kept, "HOME": str(home), "PYTHONPATH": path, "COLLAB_CONFIG": str(root / "c/config.json"),
                    "COLLAB_STATE_DIR": str(root / "state"), "COLLAB_PEERS_DIR": str(root / "peers"),
                    "COLLAB_HOME": str(root / "c/home"), "COLLAB_NO_TUNNEL": "1", "COLLAB_NO_WORKER": "1",
                    "NO_COLOR": "1", **env}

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


@pytest.mark.parametrize("argv", [("update",), ("update", "--yes")])
def test_a_script_or_an_agent_that_updates_stays_in_its_major_and_is_told_why(package, argv):
    """`--yes` too: it stands in scripts from when every update was one more 2.x."""
    code, out = package.run(*argv)
    assert (code, package.installed()) == (1, __version__), out
    assert f"collab {ACROSS} is available (you have {__version__})" in out
    assert f"{NEXT}.x does not work with {NEXT - 1}.x" in out
    assert "The host and every guest of a session have to move together" in out
    assert "Nothing was installed" in out and "collab update --major" in out


def test_joining_a_session_never_takes_the_next_major_not_even_with_update(package):
    """2.5.0 installed it here, before the join it was asked for."""
    for argv in (("join",), ("join", "--update")):
        code, out = package.run(*argv, "http://127.0.0.1:9#nothing", "--name", "ann")
        assert code != 0 and package.installed() == __version__, out
        assert f"collab {ACROSS} is available and was not installed" in out


def test_only_looking_says_what_the_step_means(package):
    code, out = package.run("update", "--check")
    assert (code, package.installed()) == (0, __version__)
    assert f"{NEXT}.x does not work with {NEXT - 1}.x" in out and "To come back" in out


def test_told_to_it_goes_and_the_way_back_it_named_works(package):
    """The way back is run as it was printed, by a shell. It leads to the newest of the old major:
    2.5.0 and older would take the next major again at the next `collab join`."""
    code, out = package.run("update", "--major")
    assert (code, package.installed()) == (0, ACROSS), out
    back = re.search(r"To come back to \d+\.x afterwards: (.+)", out)[1]
    done = subprocess.run(["sh", "-c", back], env=package.env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert package.installed() == WITHIN


@pytest.mark.parametrize("answer,argv,goes", [("n", ("update",), False), ("", ("update", "--yes"), False),
                                              ("", ("update", "--major"), False), ("y", ("update",), True)])
def test_at_a_terminal_it_asks_and_no_answer_is_no(package, answer, argv, goes):
    code, out = package.type(answer, *argv)
    assert f"go to {ACROSS} now? [y/N]" in out
    assert out.index("does not work with") < out.index("[y/N]"), "it asked before it said what it means"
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
    assert "does not work with" not in out


def test_the_sessions_open_on_this_machine_are_named_before_the_question(package):
    peers = Path(package.env["COLLAB_PEERS_DIR"])
    said = subprocess.run(
        [package.python, "-c", "import os; from collab import peers; peers.announce(session_id='s_open', name='ann', "
         f"role='guest', url='http://127.0.0.1:9', repo='/r', home='/h', pid={os.getpid()})"],
        env=package.env, capture_output=True, text=True, timeout=60)
    assert said.returncode == 0 and list(peers.glob("*.json")), said.stderr
    _, out = package.run("update")
    assert "Running on this machine now: s_open (guest, as ann)" in out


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


def test_a_checkout_is_taken_to_the_next_major_only_by_the_flag(checkout):
    checkout.branch_goes_to(ACROSS)
    before = checkout.head()
    code, out = checkout.run("update", "--yes")
    assert (code, checkout.head()) == (1, before) and "does not work with" in out, out
    code, out = checkout.run("update", "--major", "--yes")
    assert (code, checkout.head(), checkout.ran()) == (0, checkout.there(), True), out


# --- pipx and uv, which are not on every machine ---------------------------------

def _how(monkeypatch, kind, command):
    seen = []
    monkeypatch.setattr(update, "installed_as", lambda: update.Install(kind, Path("/env"), command))

    def run(argv, **how):
        held = how["env"].get("PIP_CONSTRAINT", "")
        seen.append((argv, Path(held).read_text() if held else "", how["env"].get("UV_CONSTRAINT", "")))
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(update.subprocess, "run", run)
    return seen


def test_pipx_and_uv_are_given_the_bound_in_the_form_each_honours(monkeypatch):
    """Run by hand on 2026-12-27 with uv 0.14.0 and pipx 1.22.0 (over uv and over pip) against wheels of
    2.5.1, 2.5.2 and 3.0.0: `uv tool upgrade` went to 3.0.0 past UV_CONSTRAINT and stopped at 2.5.2 with
    the specifier; `pipx upgrade` stopped at 2.5.2 with the constraint file."""
    monkeypatch.delenv("PIP_CONSTRAINT", raising=False)
    monkeypatch.delenv("UV_CONSTRAINT", raising=False)
    bound = f"collab-a2a<{NEXT}"
    seen = _how(monkeypatch, "uv", ["uv", "tool", "upgrade", "collab-a2a"])
    assert update.apply_update()[0] and update.apply_update(across=True)[0]
    assert [argv for argv, *_ in seen] == [["uv", "tool", "upgrade", bound],
                                           ["uv", "tool", "install", "--upgrade", "collab-a2a"]]
    seen = _how(monkeypatch, "pipx", ["pipx", "upgrade", "collab-a2a"])
    assert update.apply_update()[0] and update.apply_update(across=True)[0]
    assert seen[0][1].strip() == bound and seen[0][2], "pipx runs pip or uv; each has its own variable"
    assert seen[1] == (["pipx", "upgrade", "collab-a2a"], "", "")
