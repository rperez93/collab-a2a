"""Collab's files are replaced while a hub runs – an update, a `git pull` – and it goes on as the version it was started with, whole.

WHAT IT LOADED FOR THE FIRST TIME AFTER THAT came from the new version, asked one in memory for a name it did not have, and that
part of the hub answered «500 Internal Server Error» until somebody started it again: on 2026-12-27 `collab task list`, for everybody
in the session, and the reason stood only in the hub's log.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import collab
from collab.server import whole
from majors import Person, port, trees  # noqa: F401 – a fixture

SRC = Path(collab.__file__).resolve().parents[1]

#: What a hub calls outside its own folder.
CALLED = {f"collab.{name}" for name in ("hub_main", "protocol", "telemetry", "succession", "diagnostics", "remote_requests", "stats", "quotas", "resources")}

#: Asked for by functions of those that no hub calls, each with whose it is.
NO_HUBS = {"collab.log_export": "a command's, `collab logs`", "collab.quota_sources": "a member's, whose own quota is read"}


def _file(module: str) -> Path:
    path = SRC / Path(*module.split("."))
    return path / "__init__.py" if path.is_dir() else path.with_suffix(".py")


def _asked_for(module: str) -> set[str]:
    """Each module of ours that a function of this one imports."""
    path, found = _file(module), set()
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(function):
            if isinstance(node, ast.Import):
                found |= {a.name for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    base = ".".join([*package.split(".")[:len(package.split(".")) - node.level + 1], *([base] if base else [])])
                found |= {base, *(f"{base}.{a.name}" for a in node.names)}
    return {m for m in found if m.startswith("collab") and _file(m).exists()}


RUNS = """
import json, sys, time, collab.hub_main
from collab.server import whole
from collab.server.app import create_app
from collab.server.store import Store
store = Store(sys.argv[1]); store.add_participant("alice", "t", is_host=True, meta={})
create_app(store=store, session_id="s_test", host_name="alice", public_url="http://testserver")
def rss(): return int(next(l for l in open("/proc/self/status") if l.startswith("VmRSS")).split()[1])
before, began = rss(), time.process_time()
whole.load()
print(json.dumps([sorted(m for m in sys.modules if m.startswith("collab")), rss() - before, time.process_time() - began]))
"""


@pytest.fixture(scope="module")
def loaded(tmp_path_factory):
    """(modules of ours, KiB, seconds of processor) of a hub that is made and has loaded the rest."""
    tmp_path = tmp_path_factory.mktemp("hub")
    done = subprocess.run([sys.executable, "-W", "ignore", "-c", RUNS, str(tmp_path / "hub.db")], env={**os.environ, "PYTHONPATH": str(SRC)}, cwd=tmp_path,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.splitlines()[-1])


def test_nothing_that_the_server_asks_for_is_left_to_be_loaded_later(loaded):
    """OF THE SERVER'S OWN MODULES AND OF THOSE IT CALLS INTO. The first were walked alone, and `collab.resources` came late: by way of
    `protocol.public_stats`, when somebody posted figures for the first time, and was a 503."""
    held = set(loaded[0])
    server = {m for m in held if m.startswith("collab.server") or m in CALLED}
    late = {asked: module for module in server for asked in _asked_for(module) if asked not in held and asked not in NO_HUBS}
    assert not late, f"{sorted(late)} put it into `whole.PARTS`"


def test_it_costs_a_hub_little(loaded):
    """MEASURED on 2026-12-27, three times: 0.7 MiB and 4 ms of processor, once, for eleven modules on 91. The limits are for a machine that has
    nothing compiled yet, where it is some 30 ms."""
    assert loaded[1] < 6 * 1024 and loaded[2] < 0.5


@pytest.mark.parametrize("missing, others, status", [("collab.instant", True, 503), ("another_package", True, 500), ("collab.instant", False, 500)],
                         ids=["another version's", "not ours", "a name written wrong in a release"])
def test_a_part_that_could_not_be_loaded_is_said_and_not_an_error_without_a_reason(session, host_headers, monkeypatch, missing, others, status):
    app = session["app"]
    monkeypatch.setattr(whole, "files", SimpleNamespace(others=lambda: others))

    @app.get("/late")
    def late():
        raise ImportError(f"cannot import name 'x' from {missing!r}", name=missing)
    from fastapi.testclient import TestClient
    with TestClient(app, raise_server_exceptions=False) as client:
        answer = client.get("/late", headers=host_headers)
    assert answer.status_code == status
    assert ("`collab kill`, then `collab resume ID`" in answer.text) is (status == 503)


def test_the_task_list_of_a_hub_whose_files_were_replaced_is_there_as_before(trees, tmp_path):  # noqa: F811
    """The one that failed, by a real hub: EVERY module of the new version asks for one new name, so that whatever is loaded late fails."""
    tree, alice, bob = trees.three(), Person(tmp_path / "alice"), Person(tmp_path / "bob")
    site, new = tmp_path / "site" / "src" / "collab", tmp_path / "new"
    for where in (site, new):
        shutil.copytree(tree / "src" / "collab", where, ignore=shutil.ignore_patterns("__pycache__"))
    link = alice.hosts(site.parents[1], port(), "--name", "alice")
    try:
        bob.ok(tree, "join", link, "--name", "bob", "--no-daemon")
        for path in sorted(new.rglob("*.py")):
            text, old = path.read_text(), site / path.relative_to(new)
            if path.name == "instant.py":
                text += "\nA_NEW_NAME = 1\n"
            elif path.name != "__init__.py":
                text = re.sub(r"^(from __future__ import .*\n)", r"\1from collab.instant import A_NEW_NAME as _new\n", text, count=1, flags=re.M)
            old.unlink()
            old.write_text(text)
        bob.ok(tree, "task", "propose", "still there")
        assert "still there" in bob.ok(tree, "task", "list")
        log = next((alice.home / "state").rglob("hub.log")).read_text()
        assert "A_NEW_NAME" not in log, log[-1500:]
    finally:
        alice.over(tree)
