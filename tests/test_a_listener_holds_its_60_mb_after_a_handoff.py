"""A listener holds at most 60 MB AFTER ITS SESSION HAS MOVED as well.

From the second host on, every connection has its host prove itself by a signature (`succession.signed_by`). Up to 2.5.0 the check loaded `cryptography`:
a listener that did nothing else held 47.4 MiB whole before a planned handoff, 55.6 as it followed, 58.5 ten minutes later, and the bound is 57.2 (60,000,000
bytes). It is asked of the OpenSSL that Python holds now (`ed25519_check`)."""
from __future__ import annotations

import compileall
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

import collab
from collab import ed25519_check, routes
from collab.client import host_term
from test_a_planned_handoff_loses_nothing import _until, no_real_prompt, world  # noqa: F401 – two are fixtures
from whole_lines import written

#: What following its session to another host may cost a listener. The library made it 8.2 MiB; without it it was 0.6 and 0.7.
STEP = 3.0
MOST = 60_000_000 / 1024 / 1024


@pytest.mark.skipif(not Path("/proc/self/smaps").exists(), reason="how much a process holds is read from /proc")
@pytest.mark.parametrize("asked", ["Python's own", "the library, where that cannot be asked"])
def test_a_listener_that_followed_its_session_holds_the_60_mb_and_loads_no_library_for_it(world, tmp_path, asked):  # noqa: F811
    """A real listener through a planned handoff.

    AND THE SAME WITH PYTHON'S OPENSSL OUT OF REACH, which is what uv's own Pythons are: it follows its host all the same, by the library, says so in
    its log and its status file, and is larger. That is a known limit, and it is the control: it shows that this test sees the library.

    IT LOOKS FIVE SECONDS AFTER: some 3 MiB more come in the first ten minutes at any host, with or without a handoff (docs/performance.md), and a slow growth is not
    seen here at all. That is for `benchmarks/growth.py --handoff-at`.

    COMPILED FIRST: a first start kept what it compiled, and stood at 58.3 MiB before any handoff."""
    try:
        ed25519_check._find()
    except LookupError as exc:
        if asked == "Python's own":
            pytest.skip(f"the known limit, here: {exc}")
    compileall.compile_dir(Path(collab.__file__).parent, quiet=2)
    world.standby()
    cal, own = world.cal, tmp_path / "listener"
    own.mkdir()
    log = own / "log"
    env = {"PATH": "/usr/bin:/bin", "HOME": str(own), "LANG": "C.UTF-8", "PYTHONPATH": str(Path(collab.__file__).resolve().parents[1]),
           "PYTHONPROFILEIMPORTTIME": "1", "COLLAB_HOME": cal.home, "COLLAB_CONFIG": str(own / "config.json"), "COLLAB_NO_WORKER": "1",
           "COLLAB_STATE_DIR": str(own / "state"), "COLLAB_PEERS_DIR": str(own / "peers")}

    def imported() -> set[str]:
        """The packages Python has imported there, by its own account in the log."""
        return {line.rsplit("|", 1)[1].strip().split(".")[0] for line in written(log).splitlines()
                if line.startswith("import time:")}

    def whole() -> float:
        return next(int(line.split()[1]) / 1024 for line in Path(f"/proc/{listener.pid}/status").read_text().splitlines()
                    if line.startswith("VmRSS:"))
    with log.open("w") as out:
        # `python -m` and not a script of ours, but for the one line that puts its OpenSSL out of reach. WHERE IT IS OUT OF REACH ALREADY the line does
        # nothing: with `del` the listener ended there before collab had begun, and the test waited 30 s for one that had never lived.
        run = ["-m", "collab.daemon_main"] if asked == "Python's own" else ["-c", "import _hashlib, runpy; vars(_hashlib).pop('__file__', None); "
                                                                            "runpy.run_module('collab.daemon_main', run_name='__main__', alter_sys=True)"]
        listener = subprocess.Popen([sys.executable, *run, cal.session_id], env=env, cwd=own, stdout=out, stderr=out,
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
        by = _until(lambda: json.loads((cal.dir / "status.json").read_text()).get("host_check"), 30)
        time.sleep(5)                                        # its housekeeping at the new host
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
    if asked == "Python's own":
        assert by == {"by": "openssl", "why": ""} and not loaded, said
        assert after - before < STEP and after <= MOST, said
    else:
        assert by["by"] == "cryptography" and "built in" in by["why"] and loaded and after - before > 5, said
        assert (cal.dir / "daemon.log").read_text(errors="replace").count("about 7 MiB more for this process") == 1
    print(f"\n{asked}: {said}")
