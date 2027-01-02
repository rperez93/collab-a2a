"""A monitor that an older collab started and that runs on through the update is named, with what to do (`client.old_monitor`).

It kept an answer, a change, a cancellation and, with its files replaced, a new request from its agent, and nobody said so. TWO FAULTS TO LOOK FOR: a monitor of this
collab that is named as old, which tells an agent to end what is well; and a reminder of somebody else's that is lost under ours.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import collab
from collab import cli, wake
from collab.client import daemon as d, daemon_files, exclusive, old_monitor
from collab.config import SessionProfile
from majors import ROOT, Person, Trees
from whole_daemon import World
from test_reminder_on_the_monitor import _drop, _listen, _wait, a_daemon, arm, isolated  # noqa: F401 – the last is a fixture

ENV = {**os.environ, "PYTHONPATH": str(Path(collab.__file__).resolve().parents[1])}

#: What a real `collab listen --follow` of 2.5.1 printed on 2 January 2027, its files replaced under it by these, one second after the listener's file was written. THE
#: HEADING IS ITS OWN, and is not true of this: the text has to bear it.
AS_PRINTED = """\
[reminder] asked for once, as the guest — nobody sent this, it is your own config on this machine. `collab config remind_every 0` stops it
  collab 3.0.0 runs here now. This monitor (`collab listen --follow`) was started by an older collab, and still runs that older version.
  It does not tell you of every request, answer or change any more. They are kept, and nothing is lost.
  This is not one of your reminders, and `remind_every` does not affect it.
  The cure: stop this monitor, then arm it again with the new collab: `/opt/new/collab listen --follow`.
  `/opt/new/collab check`, as 3.0.0, says the same and names the process."""


@pytest.fixture(autouse=True)
def quiet(isolated):  # noqa: F811
    isolated.write_text(json.dumps({"remind_every": 0}))


def _registers(profile, pid, content=None):
    """As 2.5.1 writes it: the moment its process began, and nothing beside it."""
    where = d.watchers_dir(profile)
    where.mkdir(parents=True, exist_ok=True)
    (where / str(pid)).write_text(exclusive.started_at(pid) if content is None else content)
    return pid


@pytest.fixture
def old(profile):
    """Starts a process that is registered as a monitor of 2.5.1 is; its pid."""
    begun = []

    def starts():
        begun.append(subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"]))
        return _registers(profile, begun[-1].pid)
    starts.ends = lambda: [(one.kill(), one.wait()) for one in begun]
    yield starts
    starts.ends()


def _names(profile):
    return sorted(one.name for one in d.watchers_dir(profile).iterdir())


# --- which one is old -------------------------------------------------------------------------------

def test_one_without_a_version_is_old_and_one_of_ours_is_not(profile, old):
    with d.watching(profile):
        assert d.old_watchers(profile) == [] and d.watchers(profile) == [os.getpid()]
        pid = old()
        assert d.old_watchers(profile) == [pid] and d.watchers(profile) == sorted([pid, os.getpid()])
    assert _names(profile) == [str(pid)], "ours took both of its files away"
    old.ends()
    assert d.old_watchers(profile) == []


#: Arms and ends, in one process or in one for each.
ARMS = """
import os, sys
from pathlib import Path
from types import SimpleNamespace
from collab.client.daemon_files import watching
profile, times = SimpleNamespace(dir=Path(sys.argv[1])), int(sys.argv[2])
for _ in range(times):
    pid = os.fork() if sys.argv[3] == "processes" else 0
    if not pid:
        with watching(profile):
            pass
        if sys.argv[3] == "processes":
            os._exit(0)
    else:
        os.waitpid(pid, 0)
"""


@pytest.mark.skipif(not hasattr(os, "fork"), reason="a process for each")
@pytest.mark.parametrize("how, times", [("processes", 300), ("one process", 20_000)])
def test_a_monitor_of_this_collab_is_never_named_as_old_however_it_arms_and_ends(profile, how, times):
    """ASKED WITHOUT A PAUSE BESIDE IT. By processes alone it stayed green with the second look left out, three times of three: a loop in one process is what sees that, and a
    registration that is filled behind its making."""
    asked, named = 0, []
    child = subprocess.Popen([sys.executable, "-c", ARMS, str(profile.dir), str(times), how], env=ENV)
    while child.poll() is None:
        asked, named = asked + 1, named + d.old_watchers(profile)
    assert child.returncode == 0 and named == [] and asked > 1_000, asked
    assert _names(profile) == []


@pytest.mark.parametrize("arms", ["before the second look", "before the living are asked"])
def test_one_that_ends_and_arms_again_between_two_steps_of_the_look_is_not_named(profile, monkeypatch, arms):
    """THE MOMENT IS HELD HERE: by chance it did not come in 20,000 armings, and the test above stayed green with the second look left out. The registration has been seen, its
    version is gone with its monitor, and another stands there with the same words."""
    registered, living, looks, one = daemon_files._registered, daemon_files.watchers, [], [d.watching(profile)]
    one[0].__enter__()

    def again():
        one.append(d.watching(profile))
        one[-1].__enter__()

    def looked(directory, pid):
        if looks and arms == "before the second look":
            again()
        found = registered(directory, pid)
        if not looks:
            one[0].__exit__(None, None, None)
        looks.append(found)
        return found

    def asked(profile):
        if len(one) == 1:
            again()
        return living(profile)
    monkeypatch.setattr(daemon_files, "_registered", looked)
    monkeypatch.setattr(daemon_files, "watchers", asked)
    try:
        assert d.old_watchers(profile) == []
        assert len(looks) == 2 and looks[0] is not None, "both looks were made"
    finally:
        for left in one[1:]:
            left.__exit__(None, None, None)


def _left_by_a_dead_one(profile, pid):
    """A monitor of this number was killed: its registration stands, with the moment another process began."""
    where = d.watchers_dir(profile)
    (where / ".left").write_text("1")
    os.replace(where / ".left", where / str(pid))


def test_one_that_gets_the_number_of_a_dead_one_and_arms_under_a_look_is_not_named(profile, monkeypatch):
    """THE MOMENT IS HELD HERE. Both looks fell on what the dead one left, which has no version and is the same at each; then this one armed, and its number lives."""
    living, mine = daemon_files.watchers, d.watching(profile)
    d.watchers_dir(profile).mkdir(parents=True)
    _left_by_a_dead_one(profile, os.getpid())

    def asked(profile):
        mine.__enter__()
        return living(profile)
    monkeypatch.setattr(daemon_files, "watchers", asked)
    assert d.old_watchers(profile) == []
    monkeypatch.undo()
    assert d.watchers(profile) == [os.getpid()] and d.old_watchers(profile) == []
    mine.__exit__(None, None, None)


ARMS_OVER_A_DEAD_ONE = """
import os, sys
from pathlib import Path
from types import SimpleNamespace
from collab.client.daemon_files import watchers_dir, watching
profile = SimpleNamespace(dir=Path(sys.argv[1]))
where = watchers_dir(profile)
where.mkdir(parents=True, exist_ok=True)
for _ in range(int(sys.argv[2])):
    (where / ".left").write_text("1")
    os.replace(where / ".left", where / str(os.getpid()))
    with watching(profile):
        pass
"""


def test_nor_by_chance_in_ten_thousand_armings(profile):
    """270 and 346 times, and 397 and 415 on another day, before the registration was asked for once more behind the question who lives."""
    asked, named = 0, []
    child = subprocess.Popen([sys.executable, "-c", ARMS_OVER_A_DEAD_ONE, str(profile.dir), "10000"], env=ENV)
    while child.poll() is None:
        asked, named = asked + 1, named + d.old_watchers(profile)
    assert child.returncode == 0 and named == [] and asked > 1_000, (asked, len(named))


def test_an_old_one_is_named_at_every_look_whatever_arms_beside_it(profile, old):
    """What asking for the same registration once more could lose is an old one that goes unnamed."""
    pid = old()
    child = subprocess.Popen([sys.executable, "-c", ARMS_OVER_A_DEAD_ONE, str(profile.dir), "2000"], env=ENV)
    looks = 0
    while child.poll() is None:
        looks += 1
        assert d.old_watchers(profile) == [pid]
    assert child.returncode == 0 and looks > 200, looks


def test_a_number_that_came_round_again_is_judged_by_its_own_process(profile, old):
    """A monitor of this collab was killed, and one of 2.5.1 has its number: the version that was left is another's. And what was said of that one was not said of this."""
    pid = old()
    where = d.watchers_dir(profile)
    for what in ("version", "told"):
        (where / f"{pid}.{what}").write_text(json.dumps({"began": "1", "version": "3.0.0", "bell": True, "monitor": "seen"}))
    assert d.old_watchers(profile) == [pid] and old_monitor.told(profile, pid) == {}


def test_what_a_dead_one_left_is_swept_and_nothing_of_one_that_lives(profile, old):
    """One that arms has its version there, and its registration not yet."""
    where = d.watchers_dir(profile)
    where.mkdir(parents=True)
    living = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    try:
        for name in (f"{living.pid}.version", f"{2 ** 22 - 1}.version", f"{2 ** 22 - 1}.told", "notes.txt"):
            (where / name).write_text("{}")
        assert d.watchers(profile) == [] and _names(profile) == sorted([f"{living.pid}.version", "notes.txt"])
    finally:
        living.kill()
        living.wait()
    d.watchers(profile)
    assert _names(profile) == ["notes.txt"]


def _watchers_of_2_5_1(directory):
    """`watchers` of the tag v2.5.1, its comments left out. A listener of it may run beside a monitor of ours."""
    live = []
    for entry in list(directory.iterdir()):
        try:
            pid = int(entry.name)
        except ValueError:
            continue
        stamp = entry.read_text().strip()
        if not daemon_files._alive(pid):
            entry.unlink()
            continue
        began = exclusive.started_at(pid) if stamp else ""
        if not began or stamp == began:
            live.append(pid)
        else:
            entry.unlink()
    return sorted(live)


def test_a_listener_of_2_5_1_counts_a_monitor_of_ours_and_leaves_its_files(profile):
    """WHY THE VERSION HAS A FILE OF ITS OWN: in the registration it cost the monitor its place."""
    where = d.watchers_dir(profile)
    with d.watching(profile):
        before = _names(profile)
        assert _watchers_of_2_5_1(where) == [os.getpid()] and _names(profile) == before and len(before) == 2
        (where / str(os.getpid())).write_text(exclusive.started_at(os.getpid()) + "\n3.0.0")
        assert _watchers_of_2_5_1(where) == [] and str(os.getpid()) not in _names(profile)


def test_the_look_costs_little_where_there_are_many(profile):
    """0.1 ms at one, 1 at ten and 12 at a hundred as it was written, in processor time. Asked at every beat, and at every command."""
    where, running = d.watchers_dir(profile), []
    where.mkdir(parents=True)
    try:
        for count, most in ((1, 3), (10, 15), (60, 90)):
            while len(running) < count:
                running.append(subprocess.Popen(["sleep", "600"]))
                _registers(profile, running[-1].pid)
            began = time.process_time()
            for _ in range(20):
                assert len(d.old_watchers(profile)) == count
            assert (time.process_time() - began) / 20 * 1_000 < most
    finally:
        for one in running:
            one.kill()
            one.wait()


# --- what the commands say --------------------------------------------------------------------------

@pytest.fixture
def typed(profile, monkeypatch, capsys):
    """Types a collab command as this participant's agent: (status, output, error output)."""
    monkeypatch.setattr(cli.SessionProfile, "current", classmethod(lambda c: profile))
    monkeypatch.setattr(old_monitor, "program", lambda short=False: "/opt/new/collab")
    monkeypatch.setattr(cli, "is_running", lambda p: 4242)
    monkeypatch.setenv("COLLAB_FIRST_RUN", "0")
    monkeypatch.delenv("COLLAB_BANNER", raising=False)
    (profile.dir / "status.json").write_text(json.dumps({"state": "live", "heartbeat": time.time(), "unread": 0}))

    def types(*words):
        capsys.readouterr()
        code = cli.main(list(words))
        said = capsys.readouterr()
        return code, re.sub("\x1b\\[[0-9;]*m", "", said.out), re.sub("\x1b\\[[0-9;]*m", "", said.err)
    return types


CURE = "top it, then arm it again with this collab: `/opt/new/collab listen --follow`"


def test_check_and_status_name_it_with_the_cure(profile, old, typed):
    pid = old()
    code, out, err = typed("check")
    assert code == 0 and f"! monitor    1 monitor of an older collab still follows this session (pid {pid}): it does not tell you of every request" in out
    assert f"s{CURE}. Ending process {pid} stops it too" in out and "older collab" not in err, "and once"
    code, out, err = typed("status")
    assert f"old monitor      pid {pid}, of an older collab: s{CURE}" in out and "older collab" not in err
    assert json.loads(typed("status", "--json")[1])["old_monitors"] == [pid]
    (row,) = [one for one in json.loads(typed("check", "--json")[1])["checks"] if one["check"] == "monitor"]
    assert row["verdict"] == cli.CHECK_WARN
    old.ends()
    assert "older collab" not in typed("check")[1] + typed("status")[1] and "old_monitors" not in typed("status", "--json")[1]


def test_four_are_three_numbers_and_one_more(profile, old):
    pids = sorted(old() for _ in range(4))
    assert d.old_watchers(profile) == pids
    said = old_monitor.for_a_command(pids, "collab")
    assert said.startswith(f"collab: 4 monitors of an older collab still follow this session (pids {pids[0]}, {pids[1]}, {pids[2]} and 1 more) and do not tell")


@pytest.mark.parametrize("words", [("whoami",), ("daemon", "status"), ("rooms",)])
def test_every_command_says_it_on_the_error_output_while_it_is_so(profile, old, typed, words):
    old()
    for _ in range(2):
        code, out, err = typed(*words)
        assert err.count(f"S{CURE}") == 1 and "older collab" not in out
    old.ends()
    assert "older collab" not in "".join(map(str, typed(*words)))


def test_the_first_command_of_a_guest_after_the_update_says_it(profile, old, typed, monkeypatch):
    """The page on the update has it type `collab daemon start`."""
    monkeypatch.setattr(cli, "cmd_daemon", lambda args: 0)
    old()
    assert f"S{CURE}" in typed("daemon", "start")[2]


def test_recv_says_it_on_the_page_behind_the_messages_and_with_json_beside_it(profile, old, typed):
    """MANY A HOST SHOWS THE ERROR OUTPUT TO NOBODY. With `--json` each line of the output stays one event."""
    from collab.client.inbox import Inbox
    from collab.protocol import Envelope
    box = Inbox(profile.dir)
    for seq in (1, 2):
        box.record(Envelope(kind="chat", sender="ann", sender_id="p_ann", text=f"word {seq}", room="general", seq=seq))
    box.close()
    old()
    _, out, err = typed("recv", "--peek")
    assert 0 < out.index("word 1") < out.index("word 2") < out.index(f"S{CURE}") and "older collab" not in err
    _, out, err = typed("recv", "--json", "--peek")
    assert [json.loads(line)["text"] for line in out.splitlines()] == ["word 1", "word 2"] and f"S{CURE}" in err


def test_an_empty_page_of_recv_stays_empty_and_the_line_stands_beside_it(profile, old, typed):
    """What is asked for with «until it prints nothing more» has to come to nothing. A repair's report is no message either."""
    old()
    for words in (("recv",), ("recv", "--notice"), ("recv", "--json")):
        _, out, err = typed(*words)
        assert out == "" and f"S{CURE}" in err, words


#: As the worker's page has it: «run a plain `collab recv`, and again until it prints nothing more».
UNTIL_NOTHING = """
pages=0
while said=$("$PYTHON" -m collab.cli recv 2>>"$BESIDE"); [ -n "$said" ]; do
    printf '%s\\n' "$said"
    pages=$((pages + 1))
    [ "$pages" -lt 20 ] || exit 9
done
"""


def test_a_loop_until_it_prints_nothing_ends_while_an_old_monitor_runs(tmp_path):
    """RUN AS A SHELL RUNS IT, by the command itself. With the line on an empty page too it never ended."""
    hal = Person(tmp_path / "hal")
    env = {**hal.env, "PYTHONPATH": str(ROOT / "src"), "PYTHON": sys.executable, "BESIDE": str(tmp_path / "beside")}
    made = ("from collab.config import SessionProfile as P; from collab.client.inbox import Inbox; from collab.protocol import Envelope as E\n"
            "p = P(session_id='s_abcd1234', url='http://127.0.0.1:9', name='hal', host_name='ann', token='t', home=%r, participant_id='p_hal'); p.save(); box = Inbox(p.dir)\n"
            "[box.record(E(kind='chat', sender='ann', sender_id='p_ann', text=f'word {n}', room='general', seq=n)) for n in range(1, 151)]; print(p.dir)" % hal.env["COLLAB_HOME"])
    where = Path(subprocess.run([sys.executable, "-c", made], env=env, capture_output=True, text=True, check=True).stdout.strip())
    monitor = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    try:
        _registers(SessionProfile.load_from(where), monitor.pid)
        done = subprocess.run(["sh", "-c", UNTIL_NOTHING], env=env, cwd=hal.home / "work", stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    finally:
        monitor.kill()
        monitor.wait()
    assert done.returncode == 0, "twenty pages, and none of them empty"
    assert [f"word {n}" in done.stdout for n in (1, 100, 101, 150)] == [True] * 4
    # Two pages with messages have it behind them, and the empty one beside it: nobody has lost the word.
    assert done.stdout.count("of an older collab") == 2 and (tmp_path / "beside").read_text().count("of an older collab") == 1


@pytest.mark.parametrize("args", [{"command": "wake", "action": "deliver"}, {"command": "stats", "probe": "codex"}, {"command": "statusline"}, {"command": "listen"}])
def test_what_machinery_runs_stays_silent(profile, old, monkeypatch, capsys, args):
    """The listener runs `collab stats --probe codex` for its figures, and `wake deliver` for each bell."""
    monkeypatch.setattr(cli.SessionProfile, "current", classmethod(lambda c: profile))
    old()
    for behind in (False, True):
        assert not cli._old_monitor_banner(argparse.Namespace(**args), behind=behind)
    assert cli._old_monitor_banner(argparse.Namespace(command="wake", action="show"))
    monkeypatch.setenv("COLLAB_WORKER", "1")
    assert not cli._old_monitor_banner(argparse.Namespace(command="whoami"))


# --- once by the bell -------------------------------------------------------------------------------

class Now:
    def __getitem__(self, _):
        return time.time()


@pytest.fixture
def listener(profile, tmp_path):
    """The listener's own functions with a clock of the test's, and a wake that writes down what it is given."""
    daemon = a_daemon(profile, clock=Now())
    arm(daemon, tmp_path / "typed")
    daemon.beats = lambda times=1: asyncio.run(_beats(daemon, times))
    daemon.typed = lambda: (tmp_path / "typed").read_text().count("Collab monitor: ") if (tmp_path / "typed").exists() else 0
    return daemon


async def _beats(daemon, times):
    for _ in range(times):
        daemon.waker._state.update(attempted_at=0.0, failed_at=0.0)      # the pauses between two bells are over
        daemon._tell_an_old_monitor()
        if await daemon._maybe_old_monitor_notice():
            await daemon._waking


def test_the_bell_says_it_once_for_each_of_them(listener, old, tmp_path):
    with d.watching(listener.profile):
        listener.beats(3)
        assert listener.typed() == 0, "one of ours"
        pid = old()
        listener.beats(5)
        assert listener.typed() == 1
        said = (tmp_path / "typed").read_text()
        assert said.startswith(f"Collab monitor: 1 monitor of an older collab still follows this session (pid {pid}). ") and "listen --follow`." in said
        again = a_daemon(listener.profile, clock=Now())         # the listener is started again
        asyncio.run(_beats(again, 3))
        assert listener.typed() == 1
        old()
        listener.beats(3)
        assert listener.typed() == 2


def test_a_bell_that_did_not_arrive_rings_again_and_then_no_more(listener, old, tmp_path):
    old()
    works = wake.read_config(listener.paths.root)
    wake.write_config(listener.paths.root, wake.WakeConfig(command=[sys.executable, "-c", "raise SystemExit(3)"], settle=0, min_gap=0))
    listener.beats(2)
    assert listener.typed() == 0
    wake.write_config(listener.paths.root, works)
    listener.beats(3)
    assert listener.typed() == 1


def test_where_it_cannot_be_kept_that_it_rang_it_does_not_ring(listener, old, monkeypatch):
    """Or it would ring at every beat."""
    old()
    monkeypatch.setattr(old_monitor, "private_text_whole", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    listener.beats(3)
    assert listener.typed() == 0 and wake.reminder_waiting(listener.paths.root) is None


@pytest.mark.parametrize("agent", ["claude", "claude-exec"])
def test_a_wake_that_tells_nobody_or_somebody_else_leaves_it_to_the_monitor(listener, old, agent):
    """`wake set --agent claude` answered this line with status 0 and printed it nowhere, and it counted as told. A new agent would arm one that ends with its turn."""
    pid = old()
    command = wake.recipe(agent).argv
    wake.write_config(listener.paths.root, wake.WakeConfig(command=command, settle=0, min_gap=0))
    assert wake.recipe_of(command) == agent

    async def asks():
        return await listener._maybe_old_monitor_notice()
    assert asyncio.run(asks()) is False and not old_monitor.told(listener.profile, pid).get("bell")
    listener._tell_an_old_monitor()
    assert wake.reminder_waiting(listener.paths.root)["old_monitor"]


def test_the_cure_names_this_collab_and_never_another(tmp_path, monkeypatch):
    """A 2.5.1 is still installed beside it: a bare `collab listen --follow` armed another old monitor. And a path with a blank in it is typed as it stands."""
    def put(*at):
        path = tmp_path.joinpath(*at)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n")
        path.chmod(0o755)
        return path
    other, ours = put("old", "collab"), put("new one", "collab")
    monkeypatch.setenv("PATH", str(other.parent))
    monkeypatch.setattr(sys, "argv", [str(ours), "check"])
    assert old_monitor.program() == old_monitor.program(short=True) == f"'{ours}'"
    assert f"`'{ours}' listen --follow`" in old_monitor.through_it(old_monitor.program()) and f"`'{ours}' listen --follow`" in old_monitor.for_check([1], old_monitor.program())[1]
    monkeypatch.setenv("PATH", f"{ours.parent}:{other.parent}")
    assert old_monitor.program(short=True) == "collab" and old_monitor.program() == f"'{ours}'"
    # NO COMMAND OF ITS OWN: run as a module, or as the listener, by a Python that has none beside it. What the PATH has is the old one.
    monkeypatch.setenv("PATH", str(other.parent))
    monkeypatch.setattr(sys, "argv", ["/x/collab/daemon_main.py"])
    monkeypatch.setattr(sys, "executable", str(tmp_path / "bin" / "python3"))
    assert old_monitor.program() == old_monitor.program(short=True) == f"{tmp_path}/bin/python3 -m collab.cli"


def test_the_line_that_is_typed_says_what_it_is_about():
    line = old_monitor.for_the_bell([1], "collab")
    assert wake.notice_kind(line) == "monitor" and cli.WAKE_ABOUT["monitor"] == "your monitor is of an older collab"


# --- through the old monitor itself -----------------------------------------------------------------

def _text(profile):
    return (wake.reminder_waiting(profile.dir) or {}).get("text", "")


class Place:
    """The one place for a reminder, and what an old monitor prints of it: it looks once a second, and prints what is stamped later than the last it printed."""

    def __init__(self, profile, old):
        self.profile, self.at, self.now, self.printed = profile, 0.0, 100.0, []
        self.through, self.old, self.clock = old_monitor.Through(), old, [time.time()]
        self.waker = wake.Waker(profile.dir, "s", attended=lambda: False, now=lambda: self.clock[0])

    def goes_on(self, seconds, step=0.5, beat=3.0):
        for _ in range(int(seconds / step)):
            self.now, self.clock[0] = self.now + step, self.clock[0] + step
            if self.now % beat == 0:
                self.through.step(self.profile, self.waker, self.old, self.now, "collab")
            if self.now % 1 == 0 and (lies := wake.reminder_waiting(self.profile.dir)) and lies["at"] > self.at:
                self.at = lies["at"]
                self.printed.append("ours" if lies.get("old_monitor") else lies["text"])


def test_it_is_printed_once(profile, old):
    place = Place(profile, [old()])
    place.goes_on(1_200)
    assert place.printed == ["ours"] and old_monitor.told(profile, place.old[0])["monitor"] == "seen"


@pytest.mark.parametrize("before", [0, 0.5, 1, 2.5, 3, 4.5])
def test_anothers_reminder_that_lies_there_is_printed_first(profile, old, before):
    """OF TWO WRITTEN WITHIN A MOMENT THE FIRST WAS NEVER PRINTED, by a real 2.5.1 monitor."""
    place = Place(profile, [old()])
    place.old, mine = [], place.old
    place.goes_on(3 - before if before <= 3 else 6 - before)
    place.waker.offer_reminder("somebody's own")
    place.old = mine
    place.goes_on(60)
    assert place.printed == ["somebody's own", "ours"]


@pytest.mark.parametrize("behind, times", [(0, 2), (0.5, 2), (2, 2), (4.5, 2), (12, 1)])
def test_another_that_comes_behind_ours_is_printed_and_ours_twice_at_the_most(profile, old, behind, times):
    place = Place(profile, [old()])
    while not _text(profile):
        place.goes_on(0.5)
    place.goes_on(behind)
    place.clock[0] += 0.01
    place.waker.offer_reminder("somebody's own")
    place.goes_on(60)
    assert place.printed.count("somebody's own") == 1 and place.printed.count("ours") == times


OFFERS = """
import sys, time
from pathlib import Path
from collab import wake
waker = wake.Waker(Path(sys.argv[1]), "s", attended=lambda: False)
for n in range(int(sys.argv[2])):
    assert waker.offer_reminder(f"own {n}", waits=True)           # as `collab remind now` does
    with open(sys.argv[3], "a") as out:
        out.write(f"{n}\\n")
"""


def test_a_reminder_that_another_process_leaves_is_never_written_over(profile, tmp_path):
    """`collab remind now` beside the listener, which writes once in three seconds at the most, and here every few milliseconds: between the look at what lies there and the write another stood, and was lost."""
    waker = wake.Waker(profile.dir, "s", attended=lambda: False)
    waker.ensure()
    lost, ours, seen = 0, 0, None
    other = subprocess.Popen([sys.executable, "-c", OFFERS, str(profile.dir), "400", str(tmp_path / "left")], env=ENV)
    real = wake.Waker._leave_a_reminder

    def leaves(self, text, **more):
        nonlocal lost
        time.sleep(0.0005)                                  # the moment between the look and the write
        lies = wake.reminder_waiting(profile.dir)
        lost += more.get("old_monitor", False) and (lies["at"] if lies else None) != seen
        return real(self, text, **more)
    wake.Waker._leave_a_reminder = leaves
    try:
        while other.poll() is None:
            lies = wake.reminder_waiting(profile.dir)
            seen = lies["at"] if lies else None
            ours += waker.tell_an_old_monitor("ours", over=seen)
            time.sleep(0.002)                               # 13,000 in a row let the other wait its half second in vain, once in some 2,000: then it writes all the same
    finally:
        wake.Waker._leave_a_reminder = real
    assert other.returncode == 0 and lost == 0 and ours > 10, (lost, ours)


#: Somebody who holds the lock for good: a `collab remind now` that was stopped in the middle.
HOLDS = """
import fcntl, sys, time
guard = open(sys.argv[1], "a")
fcntl.flock(guard, fcntl.LOCK_EX)
print("held", flush=True)
time.sleep(600)
"""


@pytest.fixture
def held():
    """Holds `wake/reminder.lock` of a profile from another process, until `.kill()`."""
    begun = []

    def holds(root):
        (root / "wake").mkdir(parents=True, exist_ok=True)
        begun.append(subprocess.Popen([sys.executable, "-c", HOLDS, str(root / "wake" / "reminder.lock")], stdout=subprocess.PIPE, text=True))
        assert begun[-1].stdout.readline() == "held\n"
        return begun[-1]
    yield holds
    for one in begun:
        one.kill()
        one.wait()
        one.stdout.close()


@pytest.mark.skipif(wake.fcntl is None, reason="no lock to hold")
def test_a_lock_that_somebody_holds_for_good_stops_no_beat_of_the_listener(live_server, tmp_path, old, held):
    """A WHOLE LISTENER, its loop asked all the while how long it takes to answer: the feed, the bells and the local port stand behind it. It stood 545 ms at each beat, ten times in
    thirty seconds, where the longest with the lock free was 28 ms. Asked for once: 14 to 24 ms with the lock held, and the block 1.2 to 1.5 s after its end."""
    world = World(live_server, tmp_path / "cal")
    root, longest = d.DaemonPaths(world.profile.dir).root, []
    other = held(root)
    running = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    _registers(world.profile, running.pid)

    async def answers():
        return None

    def asked(seconds):
        ends = time.monotonic() + seconds
        while time.monotonic() < ends:
            began = time.monotonic()
            world.start(SimpleNamespace(run=answers)).result(30)
            longest.append(time.monotonic() - began)
            time.sleep(0.01)

    def meanwhile(daemons):
        asked(13)                                           # four beats
        assert not (root / "wake" / wake.REMINDER_DROP).exists()
        other.kill()
        began = time.monotonic()
        _wait(lambda: _text(world.profile), timeout=30, what="the block")
        assert time.monotonic() - began < 8
    try:
        world.run_all([world.profile], meanwhile, 120)
    finally:
        running.kill()
        running.wait()
    # NOT ONE LIMIT FOR A SINGLE ANSWER: a busy machine holds one up by itself. Half a second AT EACH BEAT is what stood here.
    stood = [round(one, 3) for one in longest if one > 0.4]
    assert len(stood) < 3 and len(longest) > 200, (stood, max(longest))


@pytest.mark.skipif(wake.fcntl is None, reason="no lock to hold")
def test_the_listener_asks_for_the_lock_once_and_the_standing_reminder_is_left_all_the_same(profile, held):
    """Whoever holds it leaves a reminder as this does: the newest is the one to read, as it always was. A command of a person's waits for the listener to be through."""
    other, waker = held(profile.dir), wake.Waker(profile.dir, "s", attended=lambda: False)
    took = []
    for does in (lambda: waker.tell_an_old_monitor("ours", over=None), lambda: waker.take_from_an_old_monitor(1.0), lambda: waker.offer_reminder("the standing one")):
        began = time.monotonic()
        does()
        took.append(time.monotonic() - began)
        assert _text(profile) == ("the standing one" if len(took) == 3 else "")
    assert sorted(took)[1] < 0.2, took
    threading.Timer(0.2, other.kill).start()
    began = time.monotonic()
    assert waker.offer_reminder("a person's", waits=True) and time.monotonic() - began > 0.15
    assert _text(profile) == "a person's"


def test_it_is_gone_once_there_is_no_old_monitor_and_somebodys_own_stays(profile, old):
    place = Place(profile, [old()])
    place.goes_on(6)
    assert _text(profile)
    place.old = []
    place.goes_on(6)
    assert not place.waker.reminder_drop.exists()
    place.waker.offer_reminder("somebody's own")
    place.goes_on(30)
    assert _text(profile) == "somebody's own"


def test_the_word_on_a_fresh_session_that_is_taken_back_does_not_take_ours(profile, listener, old):
    old()
    listener._left_for_a_monitor = "start afresh"
    listener._tell_an_old_monitor()
    listener._take_back_what_was_left()
    assert wake.reminder_waiting(profile.dir)["old_monitor"]


def test_with_a_monitor_of_this_collab_alone_it_is_never_written(profile, listener):
    with d.watching(profile):
        for _ in range(50):
            listener._tell_an_old_monitor()
    assert not listener.waker.reminder_drop.exists() and listener._through_an_old_monitor is None


def test_a_monitor_of_this_collab_prints_none_of_it(profile, monkeypatch):
    """THE TWO CHANGE PLACES between the listener's look and its write. A healthy monitor printed it, and so told its agent to end it."""
    printed, alive, thread = _listen(monkeypatch, profile)
    try:
        time.sleep(0.6)
        waker = wake.Waker(profile.dir, "s", attended=lambda: False)
        assert waker.tell_an_old_monitor(old_monitor.through_it("collab"), over=None)
        time.sleep(2.5)
        assert printed == []
        _drop(profile, at=time.time(), text="mind the board")
        _wait(lambda: [line for line in printed if "mind the board" in line], what="the next one")
        assert not [line for line in printed if "older version" in line]
    finally:
        alive.clear()
        thread.join(10)


def test_a_clock_that_was_set_back_keeps_it_quiet_only_where_the_last_one_is_gone(profile, old):
    """An old monitor prints what is stamped later than the last that it printed."""
    place = Place(profile, [])
    place.waker.offer_reminder("somebody's own")
    place.goes_on(12)
    place.clock[0] -= 3_600
    place.old = [old()]
    place.goes_on(30)
    assert place.printed == ["somebody's own", "ours"]


@pytest.mark.parametrize("stood, times", [("left", 1), ("seen", 1)])
def test_a_listener_that_is_started_again_goes_on_from_what_was_kept(profile, old, stood, times):
    place = Place(profile, [old()])
    while not _text(profile) or old_monitor.told(profile, place.old[0]).get("monitor") != stood:
        place.goes_on(0.5)
    place.through = old_monitor.Through()
    place.goes_on(60)
    assert place.printed.count("ours") == times


def test_the_block_reads_as_a_real_one_printed_it(monkeypatch):
    """2.5.1 puts its heading before what we write, and two blanks before each line."""
    monkeypatch.setattr(old_monitor, "__version__", "3.0.0")
    heading, _, rest = AS_PRINTED.partition("\n")
    assert rest == "\n".join(f"  {line}" for line in old_monitor.through_it("/opt/new/collab").splitlines())
    assert heading == wake.reminder_line({"every": 0, "role": "guest", "text": "x"}).splitlines()[0]


@pytest.mark.parametrize("files", ["its own", "replaced"])
@pytest.mark.parametrize("tag", ["v2.4.4", "v2.5.1"])
def test_a_real_one_is_named_and_prints_the_block_and_its_next_one_does_not(tmp_path, tag, files):
    """`collab listen --follow` of that release, which lives on while its files are replaced by these, as an update does. No hub and no listener: it asks neither for this."""
    trees, hal = Trees(tmp_path), Person(tmp_path / "hal")
    site = trees.of(tag)
    made = ("from collab.config import SessionProfile as P; p = P(session_id='s_abcd1234', url='http://127.0.0.1:9', name='hal', host_name='ann', token='t', "
            "home=%r, participant_id='p_hal'); p.save(); print(p.dir)" % hal.env["COLLAB_HOME"])
    env = {**hal.env, "PYTHONPATH": str(site / "src")}
    where = Path(subprocess.run([sys.executable, "-c", made], env=env, capture_output=True, text=True, check=True).stdout.strip())
    printed = hal.home / "printed"
    with printed.open("w") as out:
        monitor = subprocess.Popen([sys.executable, "-m", "collab.cli", "listen", "--follow"], env=env, cwd=hal.home / "work", stdin=subprocess.DEVNULL, stdout=out, stderr=out)
    try:
        profile = SessionProfile.load_from(where)
        _wait(lambda: d.old_watchers(profile) == [monitor.pid], timeout=40, what="its registration")
        time.sleep(2)                                       # through its first look
        if files == "replaced":
            for ours in sorted((ROOT / "src").rglob("*.py")):
                theirs = site / ours.relative_to(ROOT)
                theirs.parent.mkdir(parents=True, exist_ok=True)
                theirs.write_bytes(ours.read_bytes())
        waker, through = wake.Waker(where, "s_abcd1234", attended=lambda: False), old_monitor.Through()
        for beat in range(8):
            through.step(profile, waker, d.old_watchers(profile), time.monotonic(), "/opt/new/collab")
            time.sleep(1.5)
        said = printed.read_text()
        block = AS_PRINTED.replace("3.0.0", old_monitor.__version__)
        if tag == "v2.4.4":                                 # what `every: 0` was in its words
            block = block.replace("asked for once", "every 0m")
        assert said.count(block) == 1 and said.count("[reminder]") == 1, said
        assert monitor.poll() is None and d.old_watchers(profile) == [monitor.pid]
        status = subprocess.run([sys.executable, "-m", "collab.cli", "status"], env={**hal.env, "PYTHONPATH": str(ROOT / "src")}, cwd=hal.home / "work", capture_output=True, text=True)
        assert f"pid {monitor.pid}, of an older collab: stop it" in status.stdout
    finally:
        monitor.terminate()
        monitor.wait(20)
    with d.watching(profile):                               # armed anew, as one of these
        assert d.old_watchers(profile) == []


def test_it_is_asked_for_once_whatever_the_setting(profile, isolated):  # noqa: F811
    """With the listener's own figure the heading would say that it comes every ten minutes."""
    isolated.write_text(json.dumps({"remind_every": 10}))
    wake.Waker(profile.dir, "s", attended=lambda: False).tell_an_old_monitor("x", over=None)
    lies = wake.reminder_waiting(profile.dir)
    assert lies["every"] == 0 and "asked for once" in wake.reminder_line(lies)
