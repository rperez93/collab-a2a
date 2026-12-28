"""A test run that is cut off takes its dashboard with it.

On 2026-12-25 `timeout` ended a pytest and left the dashboard that its fixture had opened: no hangup reached it, since the terminal was not
its controlling one, and it used a full core for 52 minutes beside everything else on the machine."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from test_a_dashboard_without_keys_costs_no_core import born, end
from test_watch_pane_survives import _session

pytestmark = pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="reads /proc")

HERE = Path(__file__).resolve().parent
#: What pytest is to the fixture: the process that holds the terminal's other end.
HOLDER = """
import sys, time
from pathlib import Path
from types import SimpleNamespace
from test_the_plans_budgets_hold_together import Viewer
import os
v = Viewer(SimpleNamespace(repo=Path(sys.argv[1]), env=dict(os.environ)), Path(sys.argv[1]) / "collab", "s_test")
assert v.wait(b"NEEDS YOU", 0, 30), v.seen[-2:]
print(v.proc.pid, flush=True)
time.sleep(60)
"""


def _there(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] not in "ZX"
    except OSError:
        return False


def test_a_dashboard_goes_when_the_test_run_above_it_is_ended(tmp_path):
    """Ended as `timeout` does it, by SIGTERM: no `finally` of the run is reached. THE TERMINAL IS ASKED FOR TOO, since the dashboard may have
    ways of its own to notice, and the fixture is to hold without them."""
    home = tmp_path / "collab"
    home.mkdir()
    _session(home)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "LANG": "C.UTF-8", "TERM": "xterm-256color", "COLLAB_HOME": str(home),
           "COLLAB_CONFIG": str(tmp_path / "config.json"), "COLLAB_STATE_DIR": str(tmp_path / "state"), "COLLAB_PEERS_DIR": str(tmp_path / "peers"),
           "PYTHONPATH": f"{HERE.parent / 'src'}:{HERE}"}
    holder = subprocess.Popen([sys.executable, "-c", HOLDER, str(tmp_path)], env=env, cwd=tmp_path, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True)
    pid = 0
    try:
        said = holder.stdout.readline()
        assert said, holder.stderr.read()
        pid = int(said)
        began = born(pid)
        session, terminal = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[3:5]
        assert int(session) == pid and int(terminal) != 0, "it leads a session that has no terminal: nothing would tell it"
        holder.send_signal(signal.SIGTERM)
        assert holder.wait(10) == -signal.SIGTERM
        until = time.monotonic() + 5
        while _there(pid) and time.monotonic() < until:
            time.sleep(0.05)
        assert not _there(pid), "the dashboard outlived the run that opened it"
    finally:
        holder.kill()
        holder.communicate()
        if pid:
            end(pid, began)
