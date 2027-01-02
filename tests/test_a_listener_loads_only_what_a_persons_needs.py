"""What a listener has loaded once it is at work, STARTED AS A PERSON'S IS: `python -m collab.daemon_main`, and no script of a test's before it.

A test that weighed one began it by a script of its own, a copy of the entry's first lines. The entry then had `httpx_alone` put before everything else, the
script did not, and what was weighed held 4.9 MiB that nobody's listener holds: on Python 3.12.3 it stood at 57.8 MiB of the 57.2 it may have, and the listener
itself at 53 (2026-12-28). And the other way about it would have been worse: an entry that loads more than its copy is over the bound where nobody looks."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import collab
from collab.config import SessionProfile

SRC = str(Path(collab.__file__).resolve().parents[1])

#: What httpx's command line brings, 4.9 MiB – not the line itself, whose refused import Python tells of like any other; and what is for a hub, a station, a report that waits or words given back, where there are none.
NOBODYS = {"click", "rich", "pygments", "html", "collab.server.store", "collab.client.station", "collab.client.kept_reports",
           "collab.client.given_back"}


def _heaps_of_threads(pid: int) -> list[str]:
    """Those that glibc made for a thread: 64 MiB from a multiple of 64 MiB on, in use at the beginning and closed from there to the end. BY BOTH: a thread's stack begins at such
    a place too, now and then, and in 12 of 330 listeners that had none one was counted by the first alone."""
    maps, whole, found = Path(f"/proc/{pid}/maps").read_text().splitlines(), 64 << 20, []
    for line, after in zip(maps, maps[1:]):
        (low, high), (then, end) = ((int(x, 16) for x in one.split()[0].split("-")) for one in (line, after))
        if low % whole == 0 and high == then and end == low + whole and after.split()[1] == "---p":
            found.append(line)
    return found


def test_a_listener_that_is_at_work_has_loaded_none_of_what_it_never_uses(live_server, tmp_path):
    """BY PYTHON'S OWN ACCOUNT of what it imports (`PYTHONPROFILEIMPORTTIME`), so that nothing of ours is in that process. AFTER ITS FIRST BEATS: its figures, its look
    at what waits and its outbox load what they need by then, and one of them brought the station's module for a file that is not there."""
    own = tmp_path / "own"
    own.mkdir()
    (own / "config.json").write_text(json.dumps({"worker_auto_start": False, "proxy": "off"}))
    me = live_server["store"].add_participant("cal", "cal-token").id
    profile = SessionProfile(session_id="s_test", url=live_server["base"], name="cal", host_name="alice", token="cal-token",
                             home=str(own / "home"), participant_id=me, is_host=False)
    profile.save(make_current=False)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(own), "LANG": "C.UTF-8", "PYTHONPATH": SRC, "COLLAB_HOME": str(own / "home"),
           "COLLAB_CONFIG": str(own / "config.json"), "COLLAB_STATE_DIR": str(own / "state"), "COLLAB_PEERS_DIR": str(tmp_path / "peers"),
           "COLLAB_NO_WORKER": "1", "COLLAB_NO_TUNNEL": "1", "PYTHONPROFILEIMPORTTIME": "1"}
    status, seen, log = Path(profile.dir) / "status.json", set(), own / "log"
    with log.open("w") as out:
        listener = subprocess.Popen([sys.executable, "-m", "collab.daemon_main", "s_test"], env=env, cwd=own, stdout=out, stderr=out,
                                    stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        until = time.monotonic() + 90
        while len(seen) < 4:                                 # four words of a listener that is live: three beats, whatever the first was
            assert time.monotonic() < until and listener.poll() is None, log.read_text(errors="replace")[-2000:]
            time.sleep(0.2)
            try:
                if json.loads(status.read_text())["state"] == "live":
                    seen.add(status.stat().st_mtime_ns)
            except (OSError, ValueError):                    # not there yet, or being written
                pass
        if Path(f"/proc/{listener.pid}/maps").exists():
            # AND ONE HEAP FOR ITS THREADS (`daemon_main.give_large_blocks_back`).
            threads, heaps = len(list(Path(f"/proc/{listener.pid}/task").iterdir())), _heaps_of_threads(listener.pid)
            assert threads > 4 and not heaps, (threads, heaps)
    finally:
        listener.terminate()
        try:
            listener.wait(20)
        except subprocess.TimeoutExpired:
            listener.kill()
            listener.wait()
    loaded = {line.rsplit("|", 1)[1].strip() for line in log.read_text(errors="replace").splitlines() if line.startswith("import time:")}
    assert {"httpx", "collab.client.daemon", "collab.client.daemon_figures", "collab.client.operations"} <= loaded, "this no longer sees what is loaded"
    assert not loaded & NOBODYS, sorted(loaded & NOBODYS)


@pytest.mark.parametrize("host", [False, True])
def test_a_guest_that_lost_its_hub_does_not_load_a_hubs_store_to_look_for_it(tmp_path, host):
    """At the first drop of its feed a listener asks where its hub is now. That is in the hub's record, where it has one, and a guest never has: it loaded the hub's
    session all the same, and with it the store and four modules more, 0.5 MiB for as long as it ran, to hear that there is no such file."""
    code = f"""
import sys
from collab.client.daemon import saved_hub_address
from collab.config import SessionProfile
me = SessionProfile(session_id="s_t", url="http://127.0.0.1:1", name="a", host_name="a", token="t", home={str(tmp_path / 'a')!r}, participant_id="p_a", is_host={host})
me.save(make_current=False)
if {host}:
    (me.dir / "hub.json").write_text('{{"session_id": "s_t", "host_name": "a", "port": 4321, "bind": "127.0.0.1", "invite": "", "host_token": ""}}')
print(saved_hub_address(me, prefer_local=True), *sorted(name for name in sys.modules if name.startswith("collab.server")))
"""
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                          env={"PYTHONPATH": SRC, "HOME": str(tmp_path), "PATH": os.defpath, "COLLAB_CONFIG": str(tmp_path / "c.json"),
                               "COLLAB_STATE_DIR": str(tmp_path / "s"), "COLLAB_PEERS_DIR": str(tmp_path / "p")})
    assert done.returncode == 0, done.stderr[-800:]
    said = done.stdout.split()
    assert ("http://127.0.0.1:4321" in said and "collab.server.store" in said) if host else not said, said


@pytest.mark.parametrize("text", ['{"a": {"slot": "a", "participant_id": "p_1"}, "b": 3}', "[1]", "3", "{", "", None])
def test_the_slots_are_read_as_the_station_reads_them_and_without_it(tmp_path, monkeypatch, text):
    """Two that read one file: what the station would take for no slot is none here either, and nothing raises."""
    from collab.client import auto_start, station, station_ipc
    monkeypatch.setattr(station_ipc, "station_dir", lambda session, create=True: tmp_path)
    if text is not None:
        (tmp_path / "slots.json").write_text(text)
    assert auto_start.slots("s_t") == station.SlotBook(tmp_path / "slots.json").all() == ({"a": {"slot": "a", "participant_id": "p_1"}} if text and "slot" in text else {})
