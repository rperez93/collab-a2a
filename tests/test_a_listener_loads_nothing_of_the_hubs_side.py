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
    """In a process of its own, since this one has long loaded everything.

    A HOST'S OWN FIGURES NAME ITS HUB, so its listener reads the hub's record, and that brings the session and the store. A guest has
    no hub: its listener loaded both all the same, 0.6 MiB for as long as it ran."""
    code = f"""
import sys
import collab.client.daemon
from collab.config import SessionProfile
from collab import resources
me = SessionProfile(session_id="s_t", url="http://127.0.0.1:1", name="a", host_name="a", token="t", home={str(tmp_path / 'a')!r},
                    participant_id="p_a", is_host={host})
me.save(make_current=False)
assert "collab.server.session" not in sys.modules, "loaded before anybody asked"
if {host}:
    (me.dir / "hub.json").write_text('{{"session_id": "s_t", "host_name": "a", "port": 1, "bind": "", "invite": "",'
                                        '"host_token": "", "pid": 4242}}')
found = resources.own_roots(me)
assert [hub.pid for hub in found["hub"]] == ([4242] if {host} else []), found
for name in ("collab.server.session", "collab.server.store"):
    assert (name in sys.modules) is {host}, name
print(sorted(m for m in sys.modules if m.split(".")[0] in {HUBS!r}))
"""
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                          env={"PYTHONPATH": str(Path(collab.__file__).parent.parent), "HOME": str(tmp_path), "PATH": "/usr/bin:/bin",
                               "COLLAB_CONFIG": str(tmp_path / "c.json"), "COLLAB_STATE_DIR": str(tmp_path / "s"), "COLLAB_PEERS_DIR": str(tmp_path / "p")})
    assert (done.returncode, done.stdout.strip()) == (0, "[]"), done.stdout + done.stderr[-600:]
