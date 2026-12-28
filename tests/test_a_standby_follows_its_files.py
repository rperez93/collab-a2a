"""Collab's files are replaced while a standby waits, and it can still take the session over.

IT WAITS FOR WEEKS, AND LOADS WHAT A TAKEOVER NEEDS WHEN ONE COMES. After an update that came from the next version, asked the modules in
memory for names they did not have, and the takeover failed at the one moment that a standby is there for.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from collab import own_python, standby_main, succession
from collab.client import own_files, takeover
from collab.client.exclusive import decode
from collab.compatibility import PROTOCOL_MAJOR
from majors import trees  # noqa: F401 – a fixture
from test_a_listener_follows_its_files import Site
from test_a_planned_handoff_loses_nothing import _freeze, _port, _try, _until, no_real_prompt, world  # noqa: F401 – two are fixtures

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="a process's own start is read from /proc here")

#: One new name in a module that a waiting standby has loaded, asked for by one that only a takeover loads.
HITS_A_TAKEOVER = (("succession.py", "from __future__ import annotations\n", "from __future__ import annotations\nA_NEW_NAME = 1\n"),
                   ("server/host_role.py", "from __future__ import annotations\n", "from __future__ import annotations\nfrom ..succession import A_NEW_NAME\n"))


@pytest.fixture()
def waiting(world, trees, tmp_path, monkeypatch, request):  # noqa: F811
    """bob's standby as a process of its own, from files that can be replaced. The rest of the world is this tree's."""
    site = Site(tmp_path, trees.three())
    if every := getattr(request, "param", None):
        site.write("standby_main.py", "    EVERY = 0.5\n", f"    EVERY = {every}\n")
    monkeypatch.setattr(own_python, "_tree", lambda: str(site.root / "src"))
    monkeypatch.setenv("PYTHONPATH", str(site.root / "src"))
    world.standby()
    world.site, world.wakes = site, standby_main.ask
    world.key = json.loads((world.here / "key.json").read_text())
    world.log = lambda: (world.here / "serve.log").read_text()
    world.process = lambda: decode(standby_main.running(world.here).get("stamp") or "")
    _until(lambda: standby_main.running(world.here).get("state") == "published")
    yield world
    standby_main.stop(world.here)


def _is_woken(world) -> None:  # noqa: F811
    """As the host does once it holds still. Whoever answers, it is only told to look."""
    with_wake = world.wakes(world.new, "s_test", "", wake=True)
    assert with_wake in ("another machine or another session answers there", "it cannot be reached"), with_wake


def _hosts(world):  # noqa: F811
    return _try(lambda: world.ask("bob", "GET", "/health", base=world.new).json().get("authority")) == "active"


def test_after_a_replacement_it_is_the_new_version_under_the_same_number_and_takes_over(waiting, monkeypatch):
    before, now = waiting.process(), waiting.site.replaced(*HITS_A_TAKEOVER)
    _until(lambda: f"collab is {now} now; this standby starts again as that" in waiting.log(), 40)
    _until(lambda: standby_main.running(waiting.here).get("state") == "published", 40)
    after = waiting.process()
    assert after == before, "one process, and the moment it began"
    _freeze(waiting, monkeypatch)
    _is_woken(waiting)
    _until(lambda: _hosts(waiting), 40)
    assert "no session was taken over" not in waiting.log() and "Traceback" not in waiting.log()


#: Longer than the 2 s that the waiting process leaves between two tries: so the try comes first.
BEFORE_IT_LOOKS = pytest.mark.parametrize("waiting", [4.0], indirect=True, ids=["looks later"])


@BEFORE_IT_LOOKS
def test_a_takeover_that_falls_into_the_seconds_before_it_has_noticed_is_said_and_made_all_the_same(waiting, monkeypatch):
    """The host holds still, or has let go already: there is nobody else to hold the session."""
    _freeze(waiting, monkeypatch)
    now = waiting.site.replaced(*HITS_A_TAKEOVER)
    _is_woken(waiting)
    _until(lambda: "no session was taken over: cannot import name 'A_NEW_NAME'" in waiting.log(), 10)
    _until(lambda: _hosts(waiting), 60)
    log = waiting.log()
    assert log.index("cannot import name") < log.index(f"collab is {now} now"), "it failed first, and came again as the new one"
    assert log.count("starts again as that") == 1 and "Traceback" not in log


def test_with_one_folder_less_the_session_is_taken_over_as_ever(waiting, monkeypatch):
    """The look raised at the folder that was gone, for good. The takeover failed, and 100 s later nobody hosted the session."""
    shutil.rmtree(waiting.site.package / "skills" / "collab-learn")
    now = waiting.site.replaced(*HITS_A_TAKEOVER)
    _until(lambda: f"collab is {now} now" in waiting.log(), 40)
    _until(lambda: standby_main.running(waiting.here).get("state") == "published", 40)
    _freeze(waiting, monkeypatch)
    _is_woken(waiting)
    _until(lambda: _hosts(waiting), 40)


def test_a_takeover_that_fails_by_files_under_the_same_version_is_the_next_ones_to_make(waiting, monkeypatch):
    """No look tells of them. The failure does, and the host waits: there is nobody else to hold the session."""
    for change in HITS_A_TAKEOVER:
        waiting.site.write(*change, in_place=True)
    time.sleep(2)
    assert "starts again as that" not in waiting.log()
    _freeze(waiting, monkeypatch)
    _is_woken(waiting)
    _until(lambda: "no session was taken over: cannot import name 'A_NEW_NAME'" in waiting.log(), 20)
    _until(lambda: _hosts(waiting), 60)


def test_it_goes_nowhere_in_the_middle_of_a_takeover(monkeypatch):
    """The grant is on its way here, or here already: a program that ended then would leave the session with nobody for a while."""
    monkeypatch.setattr(own_files, "there_now", lambda: ("9.9.9", PROTOCOL_MAJOR))
    publisher, closed = SimpleNamespace(taking=threading.Lock(), took=False, stopping=False, failed=threading.Event()), []
    follower = standby_main.Follower(publisher, lambda: closed.append(1))
    follower.EVERY, follower.files = 0.0, SimpleNamespace(look=lambda: "new")
    with publisher.taking:
        follower.start()
        time.sleep(0.5)
        assert follower.follow == "" and not closed and not publisher.stopping
        publisher.took = True
    follower.join(5)
    assert follower.follow == "" and not closed, "and one that took the session has a hub to start"


def test_told_to_stop_while_it_changes_over_it_stops(waiting):
    process = waiting.process()
    waiting.site.replaced(*HITS_A_TAKEOVER)
    until = time.monotonic() + 12
    while time.monotonic() < until and "starts again as that" not in waiting.log():
        time.sleep(0.01)
    os.kill(process.pid, signal.SIGTERM)
    _until(lambda: not process.alive(), 20)
    time.sleep(1)
    assert standby_main.running(waiting.here) == {}


def test_a_stop_after_it_has_decided_is_the_last_word(monkeypatch):
    """Between the word in its log and the next program lie milliseconds, and no clock of a test meets them."""
    monkeypatch.setattr(own_files, "there_now", lambda: ("9.9.9", PROTOCOL_MAJOR))
    publisher = SimpleNamespace(taking=threading.Lock(), took=False, stopping=False, failed=threading.Event())
    decided = []
    follower = standby_main.Follower(publisher, lambda: (decided.append(follower.follow), follower.stop()))
    follower.EVERY, follower.files = 0.0, SimpleNamespace(look=lambda: "new")
    follower.run()
    assert decided == ["again"] and follower.follow == "" and publisher.stopping, "and it takes nothing over any more"


@pytest.mark.parametrize("breaks", ["the tunnel", "the door"])
@pytest.mark.parametrize("comes", ["the next version", "the hub of the session it took over", "nobody"])
def test_a_fault_on_its_way_out_holds_the_next_one_not_back(world, monkeypatch, caplog, comes, breaks):  # noqa: F811
    """THE TUNNEL IS ENDED ON THE WAY, and what that loads late comes from the new files. The standby was gone then, and the host counted on it.
    AND WHERE IT HAD TAKEN THE SESSION OVER no hub was started: the host has let go, and nobody held the session. Where nobody is to
    come, a fault is one as ever."""
    from collab.server import tunnel
    world.standby(serve=False)

    class Tunnel:
        last_error = ""

        def __init__(self, *a, **k): ...

        def start(self):
            return "https://team.example.app"

        def ensure(self):
            return self.start(), False

        def stop(self):
            if breaks == "the tunnel":
                raise ImportError("cannot import name 'x'")

    class Decided(threading.Thread):
        def __init__(self, publisher, close):
            super().__init__(daemon=True)
            self.publisher, self.close, self.follow, self.why = publisher, close, "", ""

        def run(self):
            open_.wait(20)
            self.follow = "again" if comes == "the next version" else ""
            self.publisher.took = comes.startswith("the hub")
            self.close()

        def stop(self): ...
    came, run, open_ = [], standby_main.Door.run, threading.Event()

    def door(self, listener):
        open_.set()                                             # it is closed only once it is run
        run(self, listener)
        if breaks == "the door":
            raise ImportError("cannot import name 'x'")
    monkeypatch.setattr(standby_main.Door, "run", door)
    monkeypatch.setattr(takeover, "start", lambda profile: came.append("a hub"))
    monkeypatch.setattr(tunnel, "TunnelSupervisor", Tunnel)
    monkeypatch.setattr(standby_main, "Follower", Decided)
    monkeypatch.setattr(standby_main.Publisher, "run", lambda self: None)
    monkeypatch.setattr(own_files, "again", lambda *a, **k: came.append(a[1]))
    monkeypatch.setenv("COLLAB_HOME", world.bob.home)
    monkeypatch.setattr(sys, "argv", ["standby_main", "s_test"])
    monkeypatch.setattr("collab.logcap.watch", lambda *paths: None)
    monkeypatch.setattr("collab.client.daemon_files.setup_logging", lambda: None)
    monkeypatch.setattr("collab.client.daemon_files.capture_logging_into", lambda path: None)
    succession.write_private(world.here / standby_main.CHOSEN, {"domain": "team.example.app", "url": "", "bind": "127.0.0.1", "port": _port()})
    kept = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        if comes != "nobody":
            assert standby_main.main() == 0
        else:
            with pytest.raises(ImportError):
                standby_main.main()
    finally:
        for sig, handler in kept.items():
            signal.signal(sig, handler)
        (world.here / standby_main.RUNNING).unlink(missing_ok=True)     # it names this process, which the fixture would end
    assert came == {"the next version": ["collab.standby_main"], "nobody": []}.get(comes, ["a hub"])
    assert [r.message for r in caplog.records if "holds nobody back" in r.message] == (
        ["a fault on the way out holds nobody back (ImportError: cannot import name 'x')"] if comes != "nobody" else [])


def test_into_another_protocol_it_does_not_go_and_says_so(waiting):
    process, now = waiting.process(), waiting.site.replaced(("compatibility.py", "PROTOCOL_MAJOR = 3", "PROTOCOL_MAJOR = 4"))
    _until(lambda: not process.alive(), 40)
    said = json.loads((waiting.here / standby_main.RUNNING).read_text())
    assert said["state"] == "failed" and f"collab was changed to {now} under this standby" in said["why"]
