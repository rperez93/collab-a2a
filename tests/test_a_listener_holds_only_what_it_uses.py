"""A listener passed its 60 MB, and a part of what it held it never used: modules that one line of an import had brought.

What a process has imported it keeps for as long as it runs, and there are as many listeners on a machine as agents. Each case
runs in a process of its own, since this one has long loaded everything."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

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
found = daemon_figures.pending_for_you(me, N(all_events=lambda limit: [env]))
assert [(r["id"], r["state"], r["expires_at"] - r["asked_at"]) for r in found] == [("sr_0123456789ab", "pending", 86400)], found
""", tmp_path)
    assert "collab.skill_requests" in held
    assert not held & {"collab.cli", "argparse"}


def test_the_commands_and_the_listener_ask_the_same_function():
    """Two copies would drift, and the dashboard would show a request that `collab skills requests` does not list."""
    from collab import cli, skill_requests
    for name in ("_skill_requests", "_throttle", "SKILL_STATES", "REQUEST_ID_RE", "SKILL_REQUEST_TTL", "MAX_OPEN_PER_PEER"):
        assert getattr(cli, name) is getattr(skill_requests, name)
