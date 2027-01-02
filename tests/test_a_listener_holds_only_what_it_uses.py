"""A listener passed its 60 MB, and a part of what it held it never used: modules that one line of an import had brought.

What a process has imported it keeps for as long as it runs, and there are as many listeners on a machine as agents. Each case
runs in a process of its own, since this one has long loaded everything."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

import collab

SRC = str(Path(collab.__file__).resolve().parents[1])


def _loaded(code: str, tmp_path: Path) -> set[str]:
    """What is in `sys.modules` once `code` has run, in a world without anybody's sessions or settings."""
    done = subprocess.run([sys.executable, "-c", code + "\nimport json, sys\nprint(json.dumps(sorted(sys.modules)))"],
                          capture_output=True, text=True, timeout=60,
                          env={"PYTHONPATH": SRC, "HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "COLLAB_CONFIG": str(tmp_path / "c.json"),
                               "COLLAB_STATE_DIR": str(tmp_path / "s"), "COLLAB_PEERS_DIR": str(tmp_path / "p")})
    assert done.returncode == 0, done.stderr[-800:]
    return set(json.loads(done.stdout.splitlines()[-1]))


def test_asking_what_waits_for_the_person_does_not_load_every_command(tmp_path):
    """`pending_for_you` is asked on the listener's first beat, and imported all of `cli` for one function: 1.4 MiB for good.
    WITH A REQUEST THAT WAITS, and found: the function swallows whatever fails in it, so an import that is wrong would load
    little too, and nobody would hear of the request."""
    held = _loaded(f"""
import time
from types import SimpleNamespace as N
from collab.client import daemon_figures
env = N(seq=1, ts=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), kind="chat", sender="bob", sender_id="p_b", to="ann",
        to_id="p_a", body={{"skill_request": {{"id": "sr_0123456789ab", "skill": "review", "args": ""}}}})
me = N(name="ann", participant_id="p_a", dir={str(tmp_path)!r})
found = daemon_figures.pending_for_you(me, N(holding=lambda words, limit: [env]))
assert [(r["id"], r["state"], r["expires_at"] - r["asked_at"]) for r in found] == [("sr_0123456789ab", "pending", 86400)], found
""", tmp_path)
    assert "collab.skill_requests" in held
    assert not held & {"collab.cli", "argparse"}


def test_the_commands_and_the_listener_ask_the_same_function():
    """Two copies would drift, and the dashboard would show a request that `collab skills requests` does not list.

    READ IN THE SOURCE AS WELL: `is` tells two functions apart, and says nothing of a small number, which Python has once however
    often it is written down."""
    source = Path(collab.__file__).with_name("cli.py").read_text(encoding="utf-8").splitlines()
    assert not [line for line in source if line.startswith(("SKILL_STATES =", "REQUEST_ID_RE =", "SKILL_REQUEST_TTL =", "MAX_OPEN_PER_PEER ="))]
    from collab import cli, skill_requests
    for name in ("_skill_requests", "_throttle", "SKILL_STATES", "REQUEST_ID_RE", "SKILL_REQUEST_TTL", "MAX_OPEN_PER_PEER"):
        assert getattr(cli, name) is getattr(skill_requests, name)


#: What httpx's command line brings, where it is installed.
COMMAND_LINE = {"rich", "pygments", "click", "httpx._main"}
with_rich = pytest.mark.skipif(not all(importlib.util.find_spec(name) for name in ("rich", "pygments", "click")),
                               reason="httpx's command line cannot be loaded here: rich, pygments or click is not installed")


@with_rich
def test_httpx_by_itself_brings_its_command_line(tmp_path):
    """The fault itself: 4.9 MiB of a listener's own memory, 38.64 with and 33.73 without. If httpx no longer does this,
    `httpx_alone` has nothing left to do."""
    assert COMMAND_LINE <= _loaded("import httpx", tmp_path)


@with_rich
def test_a_listener_has_httpx_without_its_command_line(tmp_path):
    """THROUGH `daemon_main`, for the order decides: one import of httpx before `httpx_alone`, anywhere under it, and the three are
    there for good. And httpx is whole: a client is made, `main` is there, and its command line can still be had by its name."""
    held = _loaded("import collab.daemon_main, httpx\nassert callable(httpx.main)\nhttpx.Client().close()", tmp_path)
    assert "httpx" in held and not held & COMMAND_LINE
    assert COMMAND_LINE <= _loaded("import collab.daemon_main, httpx._main", tmp_path)


@pytest.mark.parametrize("body, loads", [("from ._main import main", True), ("", True), ("raise ImportError('broken')", False)],
                         ids=["lets the failure through", "has no command line", "is broken"])
def test_a_listener_starts_whatever_another_httpx_makes_of_it(tmp_path, body, loads):
    """AN HTTPX OF ANOTHER VERSION, in place of the real one. One that lets the failure through would end the listener at its start,
    for the sake of 4.9 MiB: the import is made again as anybody makes it. One that is broken by itself says so itself."""
    package = tmp_path / "other" / "httpx"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(body + "\n")
    if "_main" in body:
        (package / "_main.py").write_text("main = print\n")
    held = _loaded(f"""
import sys
sys.path.insert(0, {str(package.parent)!r})
import collab.httpx_alone
assert sys.modules.get("httpx._main", ...) is not None, "the mark was left behind"
try:
    import httpx
except ImportError as exc:
    assert str(exc) == "broken", exc
""", tmp_path)
    assert ("httpx" in held) is loads
