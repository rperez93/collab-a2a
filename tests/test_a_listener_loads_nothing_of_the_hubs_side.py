"""A listener stood at its limit of 60 MB: for one function that makes a secret it loaded the hub's middleware, and with
that starlette and all of protobuf (5.4 MB; `server/tokens.py`). There are as many listeners on a machine as agents."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

import collab

HUBS = ("starlette", "fastapi", "uvicorn", "a2a", "google", "multipart", "python_multipart")


@pytest.mark.parametrize("host", [False, True])
def test_what_a_listener_loads_at_its_start_and_for_its_own_figures(tmp_path, host):
    """In a process of its own, since this one has long loaded everything."""
    code = f"""
import sys
import collab.client.daemon
from collab.config import SessionProfile
from collab import resources
me = SessionProfile(session_id="s_t", url="http://127.0.0.1:1", name="a", host_name="a", token="t", home={str(tmp_path / 'a')!r},
                    participant_id="p_a", is_host={host})
me.save(make_current=False)
resources.own_roots(me)
assert "collab.server.session" in sys.modules, "this no longer asks what it is here to ask"
print(sorted(m for m in sys.modules if m.split(".")[0] in {HUBS!r}))
"""
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                          env={"PYTHONPATH": str(Path(collab.__file__).parent.parent), "HOME": str(tmp_path), "PATH": "/usr/bin:/bin",
                               "COLLAB_CONFIG": str(tmp_path / "c.json"), "COLLAB_STATE_DIR": str(tmp_path / "s"), "COLLAB_PEERS_DIR": str(tmp_path / "p")})
    assert (done.returncode, done.stdout.strip()) == (0, "[]"), done.stdout + done.stderr[-600:]
