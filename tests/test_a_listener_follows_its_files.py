"""Collab's files are replaced while its listeners run – `pip`, `git pull`, `collab update` – and each listener goes on as the new
version, under its own process number.

UP TO 2.5.1 IT ENDED at its next lost connection: the first module that it needed after that came from the new version, asked one
in memory for a name it did not have, and the ImportError took the listener with it. Its agent heard nothing and was told nothing.

THE NEW FILES HERE ARE THIS TREE'S OWN, but for one new name in a module that every listener has loaded, asked for by one that it
loads when it has lost its connection. Real hubs, real listeners, real commands.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import collab
from collab import update
from collab.client import daemon, exclusive, goal_delivery, kept, own_files
from collab.compatibility import PROTOCOL_MAJOR
from collab.config import SessionProfile
from majors import Person, port, trees, until  # noqa: F401 – a fixture
from test_a_goals_report_outlives_a_cut import cut  # noqa: F401 – a fixture
from whole_lines import written

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="a process's own start is read from /proc here")


class Site:
    """An installation of collab that can be replaced file by file, as pip and git do: each unlinked and made anew."""

    def __init__(self, where: Path, tree: Path):
        self.root, self.where = where / "site", where
        shutil.copytree(tree / "src" / "collab", self.root / "src" / "collab", ignore=shutil.ignore_patterns("__pycache__"))
        self.next, self.package = 0, self.root / "src" / "collab"
        # A BEAT OF HALF A SECOND in place of three: nearly all that these tests take is waiting for one.
        for file, was, is_ in (("client/daemon.py", "STATUS_HEARTBEAT = 3.0\n", "STATUS_HEARTBEAT = 0.5\n"), ("client/daemon.py", "    STILL = 1.0\n", "    STILL = 0.3\n"),
                               ("client/daemon.py", "WAKE_ENDS_WITHIN = 15.0\n", "WAKE_ENDS_WITHIN = 1.0\n"),
                               ("standby_main.py", "    EVERY = 3.0\n", "    EVERY = 0.5\n")):
            text = (self.package / file).read_text()
            assert text.count(was) == 1 or file == "standby_main.py", file
            (self.package / file).write_text(text.replace(was, is_))

    def write(self, file: str, was: str, is_: str, *, in_place: bool = False) -> None:
        """One file by itself, made anew or written over."""
        path = self.package / file
        text = path.read_text()
        assert was in text, file
        if not in_place:
            path.unlink()
        path.write_text(text.replace(was, is_, 1))

    def replaced(self, *changes) -> str:
        """By the next version, whose number this is. `changes`: (file, text, what stands there then)."""
        self.next += 1
        now, new = f"3.{self.next}.0", self.where / f"next-{self.next}"
        shutil.copytree(self.root / "src" / "collab", new, ignore=shutil.ignore_patterns("__pycache__"))
        for file, was, is_ in (("__init__.py", None, now), ("instant.py", "import re\n", f"import re\nNEW_{self.next} = 1\n"),
                               ("client/away.py", "import json\n", f"import json\nfrom ..instant import NEW_{self.next}\n"), *changes):
            text = (new / file).read_text()
            (new / file).write_text(re.sub(r'__version__ = "[^"]+"', f'__version__ = "{is_}"', text) if was is None else text.replace(was, is_, 1))
        for path in sorted(new.rglob("*.py")):
            old = self.root / "src" / "collab" / path.relative_to(new)
            old.unlink()
            shutil.copy(path, old)
        return now


def _comes(two, now: str) -> None:
    """The next version is there. WITH WHAT ITS LISTENER SAID, where it is not: «it never came» on another machine told nothing of why."""
    try:
        until(lambda: two.listener.says().get("version") == now, 40)
    except AssertionError:
        said = two.listener.says()
        raise AssertionError(f"{now} never came: {said.get('state')}, ended {said.get('ended')!r}, process there: {Path('/proc', str(two.listener.pid)).exists()}; its log ends\n"
                             + two.listener.log()[-3000:]) from None


def _mixed(log: str) -> list[str]:
    """The faults of one version that asks another. Not each traceback: a request that is on its way as the connection goes is told of in one, at any cut."""
    return re.findall(r"^(?:ImportError|AttributeError|ModuleNotFoundError|NameError|TypeError)\b.*", log, re.M)


class Listening:
    """bob's listener, by what is on the disk and in /proc."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.pid = int((folder / "daemon.pid").read_text().split()[0])
        self.began = self._began()

    def _began(self):
        try:
            return Path(f"/proc/{self.pid}/stat").read_text().rpartition(")")[2].split()[19]
        except OSError:
            return None

    def says(self) -> dict:
        return json.loads((self.folder / "status.json").read_text())

    def is_the_same(self) -> bool:
        return self._began() == self.began and int((self.folder / "daemon.pid").read_text().split()[0]) == self.pid

    def is_live_as(self, version: str) -> bool:
        said = self.says()
        return said.get("version") == version and said["state"] == "live"

    def log(self) -> str:
        return (self.folder / "daemon.log").read_text()


@pytest.fixture()
def two(trees, tmp_path):  # noqa: F811
    """alice hosts, from this tree; bob listens, from a `site` of his own. Commands of either are this tree's."""
    tree, alice, bob = trees.three(), Person(tmp_path / "alice"), Person(tmp_path / "bob")
    site = Site(tmp_path, tree)
    link = alice.hosts(tree, port(), "--name", "alice")
    try:
        bob.ok(site.root, "join", link, "--name", "bob")
        folder = next((bob.home / "state").rglob("daemon.pid")).parent
        until(lambda: json.loads((folder / "status.json").read_text())["state"] == "live")
        hub = next((alice.home / "state").rglob("hub.json"))

        def at_the_host(word: str) -> int:
            db = sqlite3.connect(f"file:{hub.parent / 'hub.db'}?mode=ro", uri=True)
            try:
                return sum(word in row[0] for row in db.execute("SELECT payload FROM events"))
            finally:
                db.close()
        yield SimpleNamespace(tree=tree, alice=alice, bob=bob, site=site, listener=Listening(folder), session=folder.name, at_the_host=at_the_host,
                              hub=lambda: json.loads(hub.read_text()), inbox=lambda: [json.loads(r) for r in written(folder / "inbox.jsonl").splitlines()])
    finally:
        bob.run(tree, "daemon", "stop")
        alice.run(tree, "kill")                 # her listener with it


def test_three_new_versions_in_a_row_lose_nothing_and_say_nothing_twice(two):
    stop, sent = threading.Event(), {"in": 0, "out": 0}

    def talks(who, key):
        while not stop.is_set():
            who.ok(two.tree, "send", f"{key}-{sent[key]:03d}.")
            sent[key] += 1
            time.sleep(0.3)
    talk = [threading.Thread(target=talks, args=(who, key)) for who, key in ((two.alice, "in"), (two.bob, "out"))]
    [t.start() for t in talk]
    known = []

    def came_back(now):
        # THE LOCK TOO: given back for a sixth of a second, it had a stop answered «was not running».
        known.append(any((two.bob.home / "peers").glob("*.json")) and exclusive.taken(two.listener.folder) is True)
        return two.listener.is_live_as(now)
    try:
        for _ in range(3):
            now = two.site.replaced()
            until(lambda: came_back(now), 40)
            assert two.listener.is_the_same(), "one process, and the moment it began: what others know it by"
    finally:
        stop.set()
        [t.join() for t in talk]
    assert all(known), "whoever asks whether it runs finds it all the while"
    came = lambda: [r["text"] for r in two.inbox() if str(r.get("text", "")).startswith("in-")]    # noqa: E731
    until(lambda: len(came()) >= sent["in"])
    assert came() == [f"in-{n:03d}." for n in range(sent["in"])], "each once, and in order"
    assert [two.at_the_host(f"out-{n:03d}.") for n in range(sent["out"])] == [1] * sent["out"], "and his own once each at the host"


@pytest.mark.parametrize("seconds", [0, 0.5, 0.9, 1.5])
def test_the_connection_is_lost_at_any_moment_around_the_change(two, seconds):
    """IT LOOKS AT ITS FILES AT EACH BEAT and waits for them to stand still. Cut off before it had, it ended as before: the
    first form of this did."""
    now = two.site.replaced()
    time.sleep(seconds)
    _cut(two)
    _comes(two, now)
    two.alice.ok(two.tree, "resume", two.session)
    until(lambda: two.listener.is_live_as(now), 40)
    assert two.listener.is_the_same() and _mixed(two.listener.log()) == []


def test_the_lock_is_held_from_the_one_program_to_the_next(tmp_path):
    """GIVEN BACK FOR A SIXTH OF A SECOND, it was free for whoever asked then. Here the next program takes its time before it looks for its lock."""
    second = ("import pathlib, sys, time; from collab.client.exclusive import DaemonLock\nprint('SECOND', flush=True); sys.stdin.readline()\n"
              "print(DaemonLock(pathlib.Path(sys.argv[1])).acquire(), flush=True); sys.stdin.readline()")
    first = ("import pathlib, sys; from collab import own_python; from collab.client import exclusive, own_files\n"
             f"own_python.detached = lambda *a, env: ([sys.executable, '-c', {second!r}, sys.argv[1]], env)\n"
             "lock = exclusive.DaemonLock(pathlib.Path(sys.argv[1])); assert lock.acquire()\nown_files.again('s_1', lock=lock)")
    one = subprocess.Popen([sys.executable, "-c", first, str(tmp_path)], env={**os.environ, "HOME": str(tmp_path)}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert one.stdout.readline() == "SECOND\n" and exclusive.taken(tmp_path) is True, "nobody else can have it in between"
        one.stdin.write("\n"), one.stdin.flush()
        assert one.stdout.readline() == "True\n" and exclusive.taken(tmp_path) is True
    finally:
        one.communicate("\n", timeout=30)
    assert exclusive.taken(tmp_path) is False, "and it goes with the last of them"


def test_new_files_that_do_not_load_leave_it_as_it_is(two):
    was = two.listener.says()["version"]
    two.site.replaced(("client/daemon.py", "import asyncio\n", "import asyncio\nthis is no python\n"))
    until(lambda: "do not load" in two.listener.log(), 40)
    time.sleep(2)
    assert two.listener.is_the_same() and two.listener.is_live_as(was), "some beats later it is still there"
    assert two.listener.log().count("do not load") == 1, "and it does not say so at each"
    two.alice.ok(two.tree, "send", "still heard?")
    until(lambda: any(r.get("text") == "still heard?" for r in two.inbox()))
    now = two.site.replaced(("client/daemon.py", "this is no python\n", ""))
    until(lambda: two.listener.is_live_as(now), 40)


def test_where_the_protocol_is_another_it_ends_with_a_sentence_that_its_agent_reads(two):
    was = two.listener.says()["version"]
    now = two.site.replaced(("compatibility.py", "PROTOCOL_MAJOR = 3", "PROTOCOL_MAJOR = 4"))
    until(lambda: two.listener._began() != two.listener.began, 40)
    until(lambda: two.listener.says()["state"] == "stopped")
    said = f"collab was changed from {was} to {now} under this listener, and the two do not work together: it has ended"
    done = two.bob.run(two.tree, "check")
    assert done.returncode == 1 and said in done.stdout and "daemon start" in done.stdout
    from collab.client.statusbar import daemon_note
    assert daemon_note(two.listener.says()) == "the listener ended at an update — collab check"
    assert _mixed(two.listener.log()) == []
    # STARTED AGAIN it is no word of the next one's.
    two.bob.ok(two.tree, "daemon", "start")
    until(lambda: two.listener.says()["state"] == "live")
    assert "ended" not in two.listener.says() and daemon_note(two.listener.says()) == ""


def _listeners(home: Path) -> list[int]:
    """Those of this person: the host of the session has one of its own."""
    found = []
    for entry in filter(str.isdigit, os.listdir("/proc")):
        try:
            words, env = Path(f"/proc/{entry}/cmdline").read_bytes().split(b"\0"), Path(f"/proc/{entry}/environ").read_bytes()
        except OSError:
            continue
        if b"collab.daemon_main" in words and str(home).encode() in env:
            found.append(int(entry))
    return found


def _nobody_listens(two) -> bool:
    """BY THE LOCK, which goes from the one program to the next without a gap, and by the processes only besides. While a program takes the place of another, the
    same process has no words and no environment that could be read: looked at in that moment it was nobody, `collab check` was asked, and said «reconnecting» of a listener
    that was there and had not failed yet (GitHub, Python 3.11, 2026-12-28; without a pause between the looks, 12 of 36)."""
    return exclusive.taken(two.listener.folder) is False and _listeners(two.bob.home) == []


def _ends(two) -> None:
    try:
        until(lambda: _nobody_listens(two), 40)
    except AssertionError:
        raise AssertionError(f"it never ended: {two.listener.says().get('state')}, there: {_listeners(two.bob.home)}; its log ends\n{two.listener.log()[-3000:]}") from None


def test_a_command_that_starts_a_listener_in_between_leaves_exactly_one(two):
    """The lock goes through with the process, and is nobody else's to take."""
    now, tried = two.site.replaced(), 0
    end = time.monotonic() + 6
    while time.monotonic() < end:
        subprocess.Popen([sys.executable, "-m", "collab.daemon_main", two.session], cwd=two.bob.home / "work", stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, env={**two.bob.env, "PYTHONPATH": str(two.site.root / "src")}, start_new_session=True)
        tried += 1
        time.sleep(0.1)
    until(lambda: len(_listeners(two.bob.home)) == 1, 40)
    assert tried > 25 and two.listener.is_the_same(), "none of them could take its place"
    until(lambda: two.listener.is_live_as(now), 40)
    assert _listeners(two.bob.home) == [int((two.listener.folder / "daemon.pid").read_text().split()[0])], "and it is the one that is written down"
    two.alice.ok(two.tree, "send", "to one of them")
    until(lambda: any(r.get("text") == "to one of them" for r in two.inbox()))
    time.sleep(1)
    assert sum(r.get("text") == "to one of them" for r in two.inbox()) == 1


def _by_itself(cut, site, tmp_path, run):  # noqa: F811
    """cal's listener as a process, from `site`, while `run` is at work."""
    env = {**os.environ, "PYTHONPATH": str(site.root / "src"), "COLLAB_HOME": cut.profile.home}
    with (tmp_path / "log").open("w") as log:
        one = subprocess.Popen([sys.executable, "-m", "collab.daemon_main", cut.profile.session_id], env=env, cwd=tmp_path, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    try:
        run(Listening(until(lambda: next(Path(cut.profile.dir).glob("daemon.pid"), None)).parent))
        assert one.poll() is None
    finally:
        one.terminate()
        one.wait(20)


def test_a_message_under_way_as_the_files_change_is_in_the_session_once(cut, trees, tmp_path, monkeypatch):  # noqa: F811
    """THE CLAIM ON IT IS HELD by a program that is not there any more. The hub has the message, and its answer never came."""
    store, went, answer = cut.world.store, threading.Event(), threading.Event()
    real = store.append_once

    def slowly(*a, **k):
        done = real(*a, **k)
        went.set()
        answer.wait(25)
        return done
    monkeypatch.setattr(store, "append_once", slowly)
    op = kept.message("only once.", room="general")
    kept.keep(cut.profile, op)
    site = Site(tmp_path, trees.three())

    def there() -> int:
        return sum(e.text == "only once." for e in store.history(viewer=None, limit=300))

    def run(listener):
        assert went.wait(40) and there() == 1, "the hub has it, and its answer is kept back"
        now = site.replaced()
        until(lambda: listener.says().get("version") == now, 60)
        answer.set()
        until(lambda: cut.box.get(op["op_id"])["state"] == "recorded", 90)
        assert listener.is_the_same() and there() == 1
        assert cut.box.get(op["op_id"])["attempts"] > 1, "it asked again, under the same id"
    try:
        _by_itself(cut, site, tmp_path, run)
    finally:
        answer.set()


def test_a_goal_that_is_worked_on_goes_on_as_the_same_goal(cut, trees, tmp_path):  # noqa: F811
    """Noted here, begun, and reported after the change: once each, and never given to the agent anew."""
    site = Site(tmp_path, trees.three())
    assert cut.run("progress") == 0
    before, events = goal_delivery.Deliveries(cut.profile.dir).pending(), len(cut.events("goal.progress"))

    def run(listener):
        until(lambda: listener.says()["state"] == "live")
        now = site.replaced()
        until(lambda: listener.is_live_as(now), 40)
        assert listener.is_the_same()
        assert goal_delivery.Deliveries(cut.profile.dir).pending() == before and len(cut.events("goal.progress")) == events
        assert cut.goal()["stage"] == "working" and cut.run("complete") == 0
        assert len(cut.events("goal.complete")) == 1 and cut.goal()["state"] != "active"
    _by_itself(cut, site, tmp_path, run)


@pytest.mark.parametrize("seconds", [0.0, 0.8, 1.1, 1.4])
def test_told_to_stop_while_it_changes_over_it_stops(two, seconds):
    """`collab daemon stop` is the last word, whatever it was about to do."""
    two.site.replaced()
    time.sleep(seconds)
    assert "stopped" in two.bob.ok(two.tree, "daemon", "stop")
    time.sleep(1)
    assert _nobody_listens(two) and _mixed(two.listener.log()) == []
    assert "ended" not in two.listener.says(), "it was told to: that is no version that did not come up"


def test_the_sentence_is_taken_back_though_the_lock_is_held_a_moment_longer(tmp_path, monkeypatch):
    """The process that was stopped counted as gone, its lock was yet to be, and `collab check` went on saying that the new version had not come up."""
    profile = SessionProfile(session_id="s_1", url="http://127.0.0.1:9", name="bob", host_name="alice", token="t", home=str(tmp_path))
    status = Path(profile.dir) / "status.json"
    status.parent.mkdir(parents=True)
    status.write_text(json.dumps({"ended": "it did not come up", "name": "bob"}))
    held = [4711, 4711, 4711]
    monkeypatch.setattr(daemon, "is_running", lambda profile: held.pop() if held else None)
    daemon._forget_why(profile)
    assert json.loads(status.read_text()) == {"name": "bob", "state": "stopped"}


@pytest.mark.parametrize("when", ["while it asks what is there", "after it has decided"])
def test_a_stop_in_the_middle_of_it_is_the_last_word(tmp_path, monkeypatch, when):
    """No clock of a test meets these moments: the one is half a second long, and the other a few milliseconds."""
    profile = SessionProfile(session_id="s_1", url="http://127.0.0.1:9", name="bob", host_name="alice", token="t", home=str(tmp_path))
    one = daemon.Daemon(profile)

    def there():
        if when.startswith("while"):
            one._stop_as_told()
        return "9.9.9", PROTOCOL_MAJOR
    monkeypatch.setattr(own_files, "there_now", there)
    asyncio.run(one._follow_the_files())
    if when.startswith("after"):
        assert one.follow == "again" and one._stop.is_set()
        one._stop_as_told()
    assert one.follow == "" and one.ended == "" and one._stop.is_set()


@pytest.mark.parametrize("cut", ["before the decision", "after it"])
def test_the_feed_that_falls_over_the_new_files_as_it_is_left_holds_nobody_back(two, cut):
    """CUT IN THE MOMENT THAT IT HAD DECIDED TO GO ON. The feed was on its way to say how the connection was lost, asked the new files for a
    module that it had not yet, and its ImportError took the place of the next program: the listener was gone, with a sentence that the
    new one had not come up. That moment is some milliseconds long; here the feed waits for it. Cut after the decision it asks nothing any more."""
    two.bob.ok(two.tree, "daemon", "stop")
    waits, there = "                await self._stop.wait()\n", "                from .away import answered\n"
    if cut == "after it":
        there = "            except Exception as exc:  # any drop is a reconnect, not a crash\n"
    two.site.write("client/daemon.py", there, waits + there if cut.startswith("before") else there + waits)
    two.bob.ok(two.site.root, "daemon", "start")
    until(lambda: two.listener.says()["state"] == "live")
    two.listener = Listening(two.listener.folder)
    now = two.site.replaced()
    os.kill(two.hub()["pid"], signal.SIGKILL)
    _comes(two, now)
    assert ("a fault on the way out holds nobody back (ImportError: " in two.listener.log()) is cut.startswith("before"), "it was that moment"
    assert "feed dropped" not in two.listener.log()
    two.alice.ok(two.tree, "resume", two.session)
    until(lambda: two.listener.is_live_as(now), 40)
    assert two.listener.is_the_same() and "ended" not in two.listener.says()


@pytest.mark.parametrize("decided, fault, passed", [
    ("nothing", RuntimeError, False), ("again", RuntimeError, True), ("another protocol", RuntimeError, False), ("a stop came after it", RuntimeError, False),
    ("again", SystemExit, False), ("again", KeyboardInterrupt, False), ("again", asyncio.CancelledError, False)])
def test_a_fault_is_passed_over_only_where_the_next_one_is_to_come(tmp_path, monkeypatch, caplog, decided, fault, passed):
    """ANY OTHER ends the listener with its traceback and its record, as ever: that is how one that died is told from one that was ended. Where the two
    versions do not work together nobody comes, and «holds nobody back» was said there too, over a fault that was written down nowhere."""
    profile = SessionProfile(session_id="s_1", url="http://127.0.0.1:9", name="bob", host_name="alice", token="t", home=str(tmp_path))
    came, records = [], []
    monkeypatch.setattr(own_files, "again", lambda *a, **k: came.append(a))
    monkeypatch.setattr(daemon, "_log_crash", lambda where, exc: records.append(type(exc)))

    async def run(self):
        if decided != "nothing":
            self._go_on_as("9.9.9", PROTOCOL_MAJOR + (decided == "another protocol"))
        if decided.startswith("a stop"):
            self._stop_as_told()
        raise fault("cannot import name 'x'")
    monkeypatch.setattr(daemon.Daemon, "run", run)

    async def whole():
        try:
            return await daemon.run_daemon(profile)
        except BaseException as exc:                    # noqa: BLE001 – a loop does not hand each of them on
            return exc
    after = asyncio.run(whole())
    lines = [r for r in caplog.records if "holds nobody back" in r.message]
    assert records == ([] if fault is asyncio.CancelledError else [fault])
    if not passed:
        assert type(after) is fault and lines == []
        return
    after()
    assert len(came) == 1 and len(lines) == 1
    assert "RuntimeError: cannot import name 'x'" in lines[0].message and lines[0].exc_info is None, "one line, and no traceback"


def test_a_stop_that_comes_while_the_loop_waits_for_its_threads_is_heard(tmp_path, monkeypatch):
    """Whether to go on was read before that wait, and a SIGTERM in it was lost: the next version came up."""
    profile = SessionProfile(session_id="s_1", url="http://127.0.0.1:9", name="bob", host_name="alice", token="t", home=str(tmp_path))
    came, made = [], []
    monkeypatch.setattr(own_files, "again", lambda *a, **k: came.append(a))

    async def run(self):
        made.append(self)
        self._go_on_as("9.9.9", PROTOCOL_MAJOR)
    monkeypatch.setattr(daemon.Daemon, "run", run)
    after = asyncio.run(daemon.run_daemon(profile))
    status = Path(profile.dir) / "status.json"
    assert "did not come up" in json.loads(status.read_text())["ended"], "on the disk before the way out, which may break"
    made[0]._stop_as_told()
    after()
    said = json.loads(status.read_text())
    assert came == [] and said["state"] == "stopped" and "ended" not in said


# --- the net: files that no look at a version tells of --------------------------------------------------------------

def _breaks_at_the_next_cut(site, **how):
    """What ends a listener: a module that it loads when it has lost its connection asks for a name that it has not in memory."""
    site.write("instant.py", "import re\n", "import re\nNEW_9 = 1\n", **how)
    site.write("client/away.py", "import json\n", "import json\nfrom ..instant import NEW_9\n", **how)


def _cut(two):
    """And it is gone: a resume that finds the old one still ending is refused, which once looked like a fault of the listener's."""
    pid = two.hub()["pid"]
    os.kill(pid, signal.SIGTERM)
    until(lambda: not Path(f"/proc/{pid}").exists())


def _is_back(two):
    two.alice.ok(two.tree, "resume", two.session)
    until(lambda: two.listener.says()["state"] == "live", 40)
    assert two.listener.is_the_same()


@pytest.mark.parametrize("in_place", [False, True], ids=["made anew", "written over in place"])
def test_files_that_are_others_under_the_same_version_are_left_alone_until_a_fault(two, in_place):
    """A SAVE IN A CHECKOUT that somebody works in is no event in every other agent's listener. Its next lost connection may be: that
    one ended it 0.6 s later where the files had been written over in place, and by the folders' times nothing had changed."""
    _breaks_at_the_next_cut(two.site, in_place=in_place)
    if not in_place:
        until(lambda: "others under the same version" in two.listener.log())
    time.sleep(1.5)
    assert "starts again as that" not in two.listener.log() and two.listener.says()["state"] == "live"
    _cut(two)
    until(lambda: "starts again as that" in two.listener.log(), 40)
    _is_back(two)
    assert two.listener.log().count("others under the same version") == (0 if in_place else 1)


def test_a_fault_with_files_that_do_not_load_is_waited_out_and_said(two):
    """After «do not load; this listener goes on» the next lost connection ended it, and `collab check` had no reason to give."""
    two.site.replaced(("client/daemon.py", "import asyncio\n", "import asyncio\nthis is no python\n"))
    until(lambda: "do not load" in two.listener.log(), 40)
    _cut(two)
    until(lambda: two.listener.says().get("waits"), 40)
    done = two.bob.run(two.tree, "check")
    assert done.returncode == 1 and "do not load: it hears nothing until they do" in done.stdout and "mend or reinstall" in done.stdout
    from collab.client.statusbar import daemon_note
    assert daemon_note(two.listener.says()) == "collab's files do not load — collab check"
    now = two.site.replaced(("client/daemon.py", "this is no python\n", ""))
    until(lambda: two.listener.says().get("version") == now, 40)
    _is_back(two)
    assert "waits" not in two.listener.says()


def test_a_stop_is_heard_while_the_net_waits(two):
    """It had given the lock and the pid file up and then waited: «was not running», and four seconds later it was back."""
    two.site.replaced(("client/daemon.py", "import asyncio\n", "import asyncio\nthis is no python\n"))
    _cut(two)
    until(lambda: two.listener.says().get("waits"), 40)
    began = time.monotonic()
    assert "stopped" in two.bob.ok(two.tree, "daemon", "stop") and time.monotonic() - began < 8
    assert two.listener.says()["state"] == "stopped" and not two.listener.says().get("waits"), "by itself, and not killed for being deaf"
    two.site.replaced(("client/daemon.py", "this is no python\n", ""))
    time.sleep(2)
    assert _nobody_listens(two) and not two.listener.says().get("ended")


def test_the_net_too_ends_with_its_sentence_where_the_protocol_is_another(two):
    now = two.site.replaced(("compatibility.py", "PROTOCOL_MAJOR = 3", "PROTOCOL_MAJOR = 4"))
    _cut(two)
    _ends(two)
    assert f"to {now} under this listener, and the two do not work together" in two.listener.says()["ended"]
    assert "the feed ended (" in two.listener.log(), "by the net, and not by the look"


# --- what must not be lost by it -------------------------------------------------------------------------------------

def test_a_version_with_one_folder_less_is_another_version_like_any(two):
    """A skill was taken out. The look raised at that folder each time, and the listener left its beats out for as long as it lived."""
    shutil.rmtree(two.site.package / "skills" / "collab-learn")
    now = two.site.replaced()
    until(lambda: two.listener.is_live_as(now), 40)
    assert two.listener.is_the_same()


def test_a_new_one_that_does_not_come_up_leaves_a_sentence_and_not_nothing(two):
    """It loads when it is asked, and ends at its start: nobody was left, `status.json` said «starting», and `collab check` had no reason."""
    was = two.listener.says()["version"]
    now = two.site.replaced(("daemon_main.py", "def main() -> int:\n", "def main() -> int:\n    raise RuntimeError('not today')\n"))
    _ends(two)
    done = two.bob.run(two.tree, "check")
    assert done.returncode == 1 and f"collab was changed from {was} to {now} under this listener, and the new one did not come up" in done.stdout
    assert "not today" in two.listener.log() and exclusive.taken(two.listener.folder) is False
    two.site.replaced(("daemon_main.py", "    raise RuntimeError('not today')\n", ""))
    two.bob.ok(two.site.root, "daemon", "start")
    until(lambda: two.listener.says()["state"] == "live")
    assert "ended" not in two.listener.says()


def test_it_goes_on_where_its_folder_is_gone(two, request):
    """An agent's worktree that is done with is removed under its listener."""
    work = two.bob.home / "work"
    request.addfinalizer(lambda: work.mkdir(exist_ok=True))
    work.rename(two.bob.home / "was")
    shutil.rmtree(two.bob.home / "was")
    since = time.time()
    until(lambda: two.listener.says()["heartbeat"] > since, 10)      # it had written no status any more, whatever its version
    now = two.site.replaced()
    until(lambda: two.listener.is_live_as(now), 40)
    assert two.listener.is_the_same()


def test_a_wake_that_is_under_way_is_waited_for_and_done_once(two):
    """A run of the agent of 25 s was given to a second one 2 min 18 s later: each start of a listener gives again what had not ended."""
    ran, agent = two.bob.home / "ran", two.bob.home / "agent.sh"
    agent.write_text(f"#!/bin/sh\ncat > /dev/null\necho start >> {ran}\nsleep 5\necho end >> {ran}\n")
    agent.chmod(0o755)
    two.bob.ok(two.site.root, "wake", "set", str(agent), "--yes", "--delivery", "full", "--settle", "1", "--min-gap", "1")
    two.alice.ok(two.tree, "send", "do this once")
    until(ran.exists, 40)
    now = two.site.replaced()
    until(lambda: two.listener.is_live_as(now), 40)
    assert ran.read_text().split() == ["start", "end"], "it had ended before the listener went"
    assert "its batch is kept" not in two.listener.log()
    time.sleep(6)
    assert ran.read_text().split() == ["start", "end"]


# --- the look itself ------------------------------------------------------------------------------------------------

@pytest.fixture()
def package(tmp_path, monkeypatch):
    where = tmp_path / "collab"
    (where / "client").mkdir(parents=True)
    for name in ("a.py", "client/b.py"):
        (where / name).write_text("x = 1\n")
    (where / "__init__.py").write_text(f'__version__ = "{collab.__version__}"\n')
    monkeypatch.setattr(own_files, "HERE", str(where))
    return where


def _anew(path, text="x = 2\n"):
    path.unlink(missing_ok=True)
    path.write_text(text)


def _other_version(package, version="99.0.0"):
    _anew(package / "__init__.py", f'__version__ = "{version}"\n')


def test_files_that_are_still_being_replaced_are_waited_for(package):
    files = own_files.Files()
    assert files.look() == ""
    _other_version(package)
    assert files.look() == "moving"
    _anew(package / "client" / "b.py")
    assert [files.look(), files.look()] == ["moving", "new"], "still for one look, and not before"
    shutil.rmtree(package / "client")
    assert [files.look(), files.look()] == ["moving", "new"], "a folder less is a change like another"
    shutil.rmtree(package)
    assert files.look() == files.look() == "moving", "pip takes the old one away first"


def test_what_came_while_the_files_were_being_tried_is_a_change_of_its_own(package):
    """The mend of files that did not load may come in that second."""
    files = own_files.Files()
    _other_version(package)
    _anew(package / "a.py", "this is no python\n")
    assert [files.look(), files.look()] == ["moving", "new"]
    _anew(package / "a.py", "x = 3\n")
    files.leave()
    assert [files.look(), files.look()] == ["moving", "new"]
    files.leave()
    assert files.look() == ""


def test_what_is_no_file_of_ours_changes_nothing(package):
    """A folder has a new time for its `__pycache__` and for what an editor leaves in it."""
    files = own_files.Files()
    (package / "__pycache__").mkdir()
    (package / ".a.py.swp").write_text("")
    assert files.look() == "" and files.look() == ""


def test_others_under_the_same_version_are_said_once_and_kept_in_mind(package):
    files = own_files.Files()
    assert not files.others()
    _anew(package / "a.py")
    assert [files.look(), files.look(), files.look()] == ["moving", "same", ""]
    assert files.others(), "for the net, they are not those of the start"
    (package / "client" / "b.py").write_text("x = 5\n")
    assert files.look() == "" and files.others(), "written over in place: no folder tells"


def test_files_that_never_stand_still_do_not_keep_a_listener_from_its_work(package, monkeypatch):
    """Its beats were left out for as long as they moved, its record among them, which goes stale."""
    clock = [1000.0]
    monkeypatch.setattr(own_files.time, "monotonic", lambda: clock[0])
    files, said = own_files.Files(), []
    for n in range(14):
        _anew(package / "a.py", f"x = {n + 10}\n")
        said.append(files.look())
        clock[0] += 5
    assert said == ["moving"] * 12 + ["unsettled", "moving"]


def test_the_look_costs_a_listener_at_rest_next_to_nothing():
    """At each beat, every three seconds, for as long as it lives. MEASURED on 2026-12-27: 36 µs of processor time, 24 folders; and 1.3 ms
    once at its start. The files themselves, 297 of them, would be 2.5 ms a beat. The limits are ten times that."""
    began = time.process_time()
    files = own_files.Files()
    assert time.process_time() - began < 0.05
    began = time.process_time()
    for _ in range(2000):
        assert files.look() == ""
    assert (time.process_time() - began) / 2000 < 360e-6


# --- nobody is taken into another major while somebody listens ------------------------------------------------------

@pytest.mark.parametrize("package, stops", [(own_files.HERE, True), (None, True), ("/another/install/collab", False)], ids=["ours", "2.x says nothing of it", "another's"])
def test_the_updater_takes_nobody_into_a_new_major_while_a_listener_of_the_installation_runs(monkeypatch, tmp_path, capsys, package, stops):
    major, home = int(collab.__version__.split(".")[0]), tmp_path / "home"
    for session in ("s_guest", "s_host", "s_gone"):
        (folder := home / "sessions" / session).mkdir(parents=True)
        (folder / "status.json").write_text(json.dumps({"state": "live", **({"package": package} if package else {})}))
    monkeypatch.setattr("collab.peers.live_records", lambda: [SimpleNamespace(session_id=s, name=n, role=r, home=str(home), repo=f"/work/{n}")
                                                              for s, n, r in (("s_guest", "ann", "guest"), ("s_host", "bob", "host"), ("s_gone", "cal", "guest"))])
    monkeypatch.setattr(exclusive, "taken", lambda folder: Path(folder).name != "s_gone")
    took = []
    monkeypatch.setattr(update, "_install", lambda info, **how: took.append(info.latest) or True)
    done = update._go_across(update.UpdateInfo(current=collab.__version__, latest=f"{major + 1}.0.0", available=True), assume_yes=True, asked_for=True)
    said = capsys.readouterr().out
    assert done is not stops and bool(took) is not stops
    assert ("Nothing was installed. 2 listeners run from this installation" in said) is stops
    for line in (f"s_guest, as ann: `COLLAB_HOME={home} collab daemon stop`", f"s_host, hosted by bob: `COLLAB_HOME={home} collab kill`"):
        assert (line in said) is stops
    assert "cal" not in said


def test_what_the_updater_prints_is_typed_in_a_terminal_of_the_persons_own_and_works(two):
    """«collab daemon stop» in the agent's folder found no session there, exit 1: the state is the agent's, and no agent stood above that
    shell. And the updater refused again. DETACHED here as well: under an agent that runs these tests the plain words would have worked."""
    code = "from collab import update; print(*update._listening(), sep=chr(10))"

    def lines():
        done = subprocess.run([sys.executable, "-c", code], cwd=two.bob.home, env={**two.bob.env, "PYTHONPATH": str(two.site.root / "src")}, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
        return [line for line in done.stdout.split("\n") if line]
    assert two.listener.says()["package"] == str(two.site.package), "by the listener's own word"
    (line,) = lines()
    typed = line.split("`")[1]
    (bin_ := two.bob.home / "bin").mkdir()
    (bin_ / "collab").write_text(f"#!/bin/sh\nPYTHONPATH={two.site.root / 'src'} exec {sys.executable} -m collab.cli \"$@\"\n")
    (bin_ / "collab").chmod(0o755)
    plain = {k: v for k, v in two.bob.env.items() if k != "COLLAB_HOME"}
    out = two.bob.home / "typed"
    subprocess.run(["sh", "-c", f"( setsid sh -c '{typed}' > {out} 2>&1 < /dev/null & )"], cwd=two.bob.home / "work", env={**plain, "PATH": f"{bin_}:/usr/bin:/bin"}, timeout=30)
    _ends(two)
    until(lambda: "stopped" in out.read_text(), 20)            # the command says so once the listener is gone
    assert lines() == []


def test_an_installation_that_is_reached_by_a_link_is_the_same(monkeypatch, tmp_path):
    (tmp_path / "link").symlink_to(own_files.HERE)
    (folder := tmp_path / "home" / "sessions" / "s_1").mkdir(parents=True)
    (folder / "status.json").write_text(json.dumps({"package": str(tmp_path / "link")}))
    monkeypatch.setattr("collab.peers.live_records", lambda: [SimpleNamespace(session_id="s_1", name="ann", role="guest", home=str(tmp_path / "home"), repo="/w")])
    for held, counted in ((True, 1), (None, 1), (False, 0)):
        monkeypatch.setattr(exclusive, "taken", lambda folder: held)
        assert len(update._listening()) == counted, "None: a folder that cannot be locked"


def test_what_was_said_last_is_in_the_log_before_the_next_program_comes(tmp_path):
    """WHY IT GOES is the last thing that a program says, on a queue whose thread writes it a moment later; and there is no ordinary end, where that is
    waited for. The log then had a new program and not a word on what had happened."""
    log = tmp_path / "daemon.log"
    code = ("import logging, os, pathlib, sys, time\nfrom collab.client import daemon_files, own_files\n"
            f"daemon_files.setup_logging(); daemon_files.capture_logging_into(pathlib.Path({str(log)!r}))\n"
            "handler, = daemon_files._listener.handlers\nemit = handler.emit\nhandler.emit = lambda record: (time.sleep(0.4), emit(record))\n"
            "os.execve = lambda *a: os._exit(7)\nlogging.getLogger('collab').warning('it starts again as that')\nown_files.again('s_1')\n")
    done = subprocess.run([sys.executable, "-c", code], stderr=log.open("a"), env={**os.environ, "HOME": str(tmp_path)}, cwd=tmp_path, timeout=30)
    assert done.returncode == 7 and "it starts again as that" in log.read_text()
