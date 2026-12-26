"""TODAY'S KNOWN LIMIT, kept where it cannot be forgotten: a listener holds at most 60 MB only while its session has never moved.

From the second host on, every connection has its host prove itself by a signature (`succession.signed_by`), and the check loads
`cryptography`. Measured on one machine, a listener that did nothing else: 47.35 MiB whole before a planned handoff, 55.44 as it
followed, 58.00 five minutes later; a second one ended at 57.29; the bound is 57.22. Of the step of 8.1 MiB, 5.8 are the library's
own file, which the machine holds once and every listener is charged for."""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

import collab
from collab import routes
from collab.client import host_term
from test_a_planned_handoff_loses_nothing import _until, no_real_prompt, world  # noqa: F401 – two are fixtures

#: What a handoff may cost a listener once the check is made elsewhere, or with less. It is 8 MiB today.
STEP = 1.0


@pytest.mark.skipif(not Path("/proc/self/smaps").exists(), reason="how much a process holds is read from /proc")
def test_a_listener_that_followed_its_session_holds_a_library_that_one_at_the_first_host_does_not(world, tmp_path):  # noqa: F811
    """A real listener through a planned handoff. ALL BUT THE LAST LINES IS PLAIN: at the first host nothing of the library is there.
    MARKED AS EXPECTED TO FAIL ONLY AT THE END, by hand and not by a mark on the test, which would have covered a broken handoff
    as well. The day the step is gone this test is red, and says what to do with it.

    THE STEP AND NOT THE WHOLE: in a tree that nobody has run yet the listener compiles what it imports and stood at 58.3 MiB before the
    handoff, against 46.3 the next time. The step was 7.1 and 8.2."""
    world.standby()
    cal, own = world.cal, tmp_path / "listener"
    own.mkdir()
    log = own / "log"
    env = {"PATH": "/usr/bin:/bin", "HOME": str(own), "LANG": "C.UTF-8", "PYTHONPATH": str(Path(collab.__file__).resolve().parents[1]),
           "PYTHONPROFILEIMPORTTIME": "1", "COLLAB_HOME": cal.home, "COLLAB_CONFIG": str(own / "config.json"), "COLLAB_NO_WORKER": "1",
           "COLLAB_STATE_DIR": str(own / "state"), "COLLAB_PEERS_DIR": str(own / "peers")}

    def imported() -> set[str]:
        """The packages Python has imported there, by its own account in the log."""
        return {line.rsplit("|", 1)[1].strip().split(".")[0] for line in log.read_text(errors="replace").splitlines()
                if line.startswith("import time:")}

    def whole() -> float:
        return next(int(line.split()[1]) / 1024 for line in Path(f"/proc/{listener.pid}/status").read_text().splitlines()
                    if line.startswith("VmRSS:"))
    with log.open("w") as out:
        listener = subprocess.Popen([sys.executable, "-m", "collab.daemon_main", cal.session_id], env=env, cwd=own, stdout=out, stderr=out,
                                    stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        _until(lambda: routes.load(cal).get("standby_url") == world.new)
        _until(lambda: world.ids["cal"] in world.app.state.can_check_a_host)
        _until(lambda: "collab.resources" in log.read_text(errors="replace"))      # its first figures: the start is behind it
        time.sleep(2)
        before = whole()
        assert host_term.known(cal.dir) == 1 and "cryptography" not in imported()
        assert world.run("alice", "handoff", "bob") == 0
        _until(lambda: host_term.known(cal.dir) == 2, 60)
        time.sleep(1)
        after = whole()
        assert listener.poll() is None
        loaded = "cryptography" in imported()
    finally:
        listener.terminate()
        try:
            listener.wait(20)
        except subprocess.TimeoutExpired:
            listener.kill()
            listener.wait()
    said = f"{before:.1f} MiB before the handoff, {after:.1f} after it"
    assert after - before > STEP, (f"MENDED: {said}. Make this a plain test – at most {STEP:g} MiB more, and no `cryptography` – and take "
                                   "the limit out of what is said of a listener's 60 MB.")
    assert loaded, f"{said}, and not by the library: something else came with the new host"
    pytest.xfail(f"a listener in a session that was handed over loads `cryptography` (succession.signed_by): {said}")
