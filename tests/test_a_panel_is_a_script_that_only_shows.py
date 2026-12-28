"""Panels that are scripts of the person's own, on the dashboard (the owner's word of 2026-12-24; D4.4 and D4.5 by way of it).

The faults looked for: a script that runs because it lies there, or because somebody else could write it; one that
floods, hangs, spins or never reads, and takes the screen, the memory or a core with it; a child left running; output
that reaches the terminal unchecked, or anywhere but the screen; a message in its data that this viewer may not see; and
a failure that shows nothing.
"""
from __future__ import annotations

import json
import os
import resource
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from collab import panel_cli
from collab.client import dashboard as D
from collab.client import dashboard_json, layout, layout_commands, script_panels as P
from collab.client.inbox import Inbox
from collab.protocol import Envelope

PROFILE = SimpleNamespace(session_id="s_x", home="/nowhere/.collab", dir="/nowhere", name="ann", participant_id="p_a")


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "machine" / "config.json"))
    where = tmp_path / "machine" / "panels"
    where.mkdir(parents=True, mode=0o700)
    os.chmod(where.parent, 0o700)
    return where


def write(folder, name, body, mode=0o700):
    path = folder / name
    path.write_text(body)
    path.chmod(mode)
    return path


def drawn(name, data=b"{}", width=40, height=10, **kw):
    drawing, why, took = P.draw(name, PROFILE, data, width, height, **kw)
    return ["".join(t for t, _ in line) for line in drawing.lines(width, height)] if drawing else None, why, took


# -- whose file it is ---------------------------------------------------------------------------------

def test_a_file_in_the_folder_does_not_run_until_its_panel_is_placed(folder, tmp_path):
    ran = tmp_path / "ran"
    write(folder, "burn.py", f"open({str(ran)!r}, 'a').write('x')\nprint('here')\n")
    runner = P.Runner(PROFILE, lambda: b"{}")
    try:
        runner.show({})
        time.sleep(0.3)
        assert P.names() == ["burn"] and not ran.exists() and runner._thread is None
        runner.show({"my:burn": (20, 3)})
        _until(lambda: ran.exists())
    finally:
        runner.stop()


def _until(ready, seconds=10.0):
    end = time.monotonic() + seconds
    while not ready():
        assert time.monotonic() < end, "it never came"
        time.sleep(0.01)


def _ended(pid):
    """Asked in ONE look. «Is it there, and is it a zombie» was two, and one that ended between them raised: of 1,500 looks at
    processes that were just killed, 1,395 did (2026-12-24)."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] in "ZX"
    except (FileNotFoundError, ProcessLookupError):
        return True


@pytest.mark.parametrize("spoil, words", [
    (lambda f, p: p.chmod(0o722), "others may write to burn.py: chmod go-w"),
    (lambda f, p: f.chmod(0o770), "others may write to its folder"),
    (lambda f, p: write(f, "burn.sh", "#!/bin/sh\n"), "two files have its name: burn.py, burn.sh"),
    (lambda f, p: p.unlink(), "no file for it in"),
    (lambda f, p: (p.unlink(), p.mkdir(0o700)), "no regular file"),
], ids=["written by others", "an open folder", "twice", "gone", "a folder"])
def test_a_panel_that_somebody_else_could_have_written_or_that_is_not_there_says_so_and_does_not_run(folder, spoil, words):
    path = write(folder, "burn.py", "print('ran')\n")
    assert drawn("burn")[0] == ["ran"]
    spoil(folder, path)
    lines, why, _ = drawn("burn")
    assert lines is None and words in why, why


def test_a_link_that_leads_out_of_the_folder_is_not_followed(folder, tmp_path):
    outside = write(tmp_path, "elsewhere.py", "print('ran')\n")
    (folder / "burn.py").symlink_to(outside)
    assert "leads out of" in drawn("burn")[1]


@pytest.mark.parametrize("name, first", [("burn.py", ""), ("burn", f"#!{sys.executable}\n"), ("burn", f"#!/usr/bin/env -S {sys.executable} -u\n")])
def test_a_file_beside_a_script_is_not_what_it_imports(folder, tmp_path, name, first):
    """`json.py` ran for every panel that imports json: placed by nobody, and here writable by all."""
    ran = tmp_path / "ran"
    write(folder, "json.py", f"open({str(ran)!r}, 'w')\n", 0o666)
    write(folder, "collab.py", f"open({str(ran)!r}, 'w')\n", 0o666)
    write(folder, name, first + "import json, sys\nfrom collab.panels import size\nprint(json.dumps(sys.argv[1:]), __name__, size()[0])\n")
    assert drawn("burn") [0] == ["[] __main__ 40"] and not ran.exists()


@pytest.mark.parametrize("path", ["{absent}:", ":{absent}", ".:{absent}", "{here}"])
@pytest.mark.parametrize("name, first", [("burn.py", ""), ("burn", f"#!{sys.executable}\n"), ("burn.sh", f"#!/bin/sh\nexec {sys.executable} -c 'print(1)'\n")])
def test_no_entry_of_pythonpath_is_the_panels_folder(folder, tmp_path, monkeypatch, path, name, first):
    """`export PYTHONPATH=$PYTHONPATH:/x` leaves an empty entry, which is the folder one stands in: a `sitecustomize.py` there ran
    with every Python, before anything of ours."""
    ran = tmp_path / "ran"
    write(folder, "sitecustomize.py", f"open({str(ran)!r}, 'w')\n")
    write(folder, name, first if name.endswith(".sh") else first + "print(1)\n")
    kept = str(Path(P.__file__).parents[2])
    monkeypatch.setenv("PYTHONPATH", path.format(absent="/nonexistent", here=folder) + ":" + kept)
    assert drawn("burn")[0] == ["1"] and not ran.exists()
    assert P.environment(PROFILE, "burn", 1, 1)["PYTHONPATH"].split(":")[-1] == kept
    monkeypatch.setenv("PYTHONPATH", ":")
    assert "PYTHONPATH" not in P.environment(PROFILE, "burn", 1, 1)


@pytest.mark.parametrize("name, first", [("burn.sh", "#!/bin/sh\nexec {python} {tool}\n"),
                                         ("burn.py", "import subprocess\nsubprocess.run(['{python}', '{tool}'], check=True)\n")])
def test_a_program_that_a_panel_starts_finds_what_lies_beside_it(folder, tmp_path, name, first):
    """As it does by hand. What keeps the panels' folder out of a panel's imports went on to every Python that it started."""
    tools = tmp_path / "tools"
    tools.mkdir()
    write(tools, "helpers.py", "said = 'found'\n")
    write(folder, name, first.format(python=sys.executable, tool=write(tools, "report.py", "import helpers\nprint(helpers.said)\n")))
    assert drawn("burn")[:2] == (["found"], "")


@pytest.mark.parametrize("first, python", [
    ("/usr/bin/python3", ["/usr/bin/python3"]), ("/usr/bin/env python3.12", ["/usr/bin/env", "python3.12"]),
    ("/usr/bin/env -S python3 -u", ["/usr/bin/env", "python3", "-u"]), ("/usr/bin/env", None), ("/bin/sh", None), ("", None),
    ("/usr/bin/env node", None), ("/opt/python/bin/ruby", None)])
def test_which_first_lines_name_a_python(first, python):
    assert P._python(first) == python


def test_a_folder_that_hangs_on_where_one_stands_is_refused(monkeypatch):
    monkeypatch.setenv("COLLAB_CONFIG", "machine/config.json")
    assert "relative path" in drawn("burn")[1]


def test_any_language_runs_by_its_first_line_if_it_may(folder):
    path = write(folder, "load.sh", '#!/bin/sh\necho "$COLLAB_PANEL $COLLAB_PANEL_WIDTH"\n', 0o600)
    assert "cannot be executed: chmod u+x" in drawn("load")[1]
    path.chmod(0o700)
    assert drawn("load")[0] == ["load 40"]


# -- the bounds ----------------------------------------------------------------------------------------

def _cost(run):
    before, began = resource.getrusage(resource.RUSAGE_SELF), time.monotonic()
    out = run()
    after = resource.getrusage(resource.RUSAGE_SELF)
    return out, time.monotonic() - began, after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime


FLOOD = "import sys\nwhile True:\n    sys.{pipe}.write('x' * 65536)\n"


@pytest.mark.parametrize("pipe", ["stdout", "stderr"])
def test_a_flooding_panel_is_ended_at_its_limit(folder, pipe):
    """Megabytes with no line end. The figures are the reader's own, in this process."""
    write(folder, "burn.py", FLOOD.format(pipe=pipe))
    (lines, why, _), wall, cpu = _cost(lambda: drawn("burn"))
    print(f"\nflood on {pipe}: {wall:.2f} s, {cpu * 1000:.0f} ms of CPU here")
    assert lines is None and why == "cut at 64 KiB of output" and wall < 3 and cpu < 0.2


@pytest.mark.parametrize("body", ["import time; time.sleep(60)", "while True: pass",
                                  "import os, time; [os.close(n) for n in (0, 1, 2)]; time.sleep(60)"],
                         ids=["hangs", "spins", "closes everything"])
def test_a_panel_that_does_not_end_is_cut_and_costs_the_viewer_next_to_nothing(folder, body):
    write(folder, "burn.py", body)
    (lines, why, _), wall, cpu = _cost(lambda: drawn("burn", seconds=1.0))
    print(f"\n{why}: {wall:.2f} s, {cpu * 1000:.0f} ms of CPU here")
    assert lines is None and why == "cut at 1 s" and wall < 1.6 and cpu < 0.15


def test_one_that_never_reads_is_not_waited_for(folder):
    """The object is larger than a pipe holds: the writer stood still in the first write."""
    data = json.dumps({"x": "y" * (P.MAX_INPUT - 100)}).encode()
    write(folder, "burn.py", "print('did not look')\n")
    lines, why, took = drawn("burn", data)
    assert lines == ["did not look"] and why == "" and took < 3
    write(folder, "burn.py", "import sys\nprint(len(sys.stdin.read()))\n")
    assert drawn("burn", data)[0] == [str(len(data))], "and one that reads has it all"


def test_a_child_that_a_panel_leaves_does_not_outlive_its_run(folder, tmp_path):
    left = tmp_path / "left"
    write(folder, "burn.py", "import subprocess, sys\n"
          f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\nopen({str(left)!r}, 'w').write(str(p.pid))\nprint('done')\n")
    lines, why, took = drawn("burn")
    assert lines == ["done"] and why == "" and took < 3, "its child held the pipes"
    pid = int(left.read_text())
    _until(lambda: _ended(pid))


GROWS = "import time\nheld = []\nfor _ in range(400):\n    held.append(bytearray(b'x' * 2 ** 20))\n    time.sleep(0.005)\ntime.sleep(60)\n"


@pytest.mark.parametrize("body", [
    GROWS, f"import subprocess, sys\nsubprocess.run([sys.executable, '-c', {GROWS!r}])\n",
    # The one between ends at once: what grows is nobody's child any more, and holds none of the pipes.
    f"import subprocess, sys, time\nsubprocess.run([sys.executable, '-c', 'import subprocess, sys; subprocess.Popen([sys.executable, \"-c\", sys.argv[1]], "
    f"stdout=-3, stderr=-3, stdin=-3); __import__(\"time\").sleep(0.3)', {GROWS!r}])\ntime.sleep(60)\n",
    # And here before anybody could look: a fork whose parent is gone at once.
    f"import os, time\nif os.fork() == 0:\n    if os.fork() == 0:\n        exec({GROWS!r})\n    os._exit(0)\nos.wait()\ntime.sleep(60)\n"],
    ids=["itself", "its child", "a child whose parent has ended", "one whose parent ended between two looks"])
def test_a_panel_that_grows_is_ended_by_what_it_holds_with_all_it_started(folder, monkeypatch, body):
    """Its address space says nothing: node reserves 16 GiB for one `fetch`, and touches little of it."""
    monkeypatch.setattr(P, "MAX_MEMORY", 100 * 1024 ** 2)
    write(folder, "burn.py", body)
    (lines, why, _), wall, cpu = _cost(lambda: drawn("burn"))
    print(f"\n{why}: {wall:.2f} s, {cpu * 1000:.0f} ms of CPU here")
    assert lines is None and why == "cut at 100 MiB of memory" and wall < 4.5


def test_one_that_reserves_much_and_touches_little_is_let_be_and_watching_it_costs_little(folder, monkeypatch):
    monkeypatch.setattr(P, "MAX_MEMORY", 100 * 1024 ** 2)
    write(folder, "burn.py", "import mmap, time\nheld = mmap.mmap(-1, 4 * 1024 ** 3)\ntime.sleep(1)\nprint('fine')\n")
    (lines, why, _), wall, cpu = _cost(lambda: drawn("burn"))
    print(f"\nwatched for {wall:.2f} s: {cpu * 1000:.1f} ms of CPU here")
    assert (lines, why) == (["fine"], "") and cpu < 0.05 * wall


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="by descent only where there is /proc")
def test_what_a_child_with_a_session_of_its_own_holds_is_counted_too():
    """It is in no group of the script's, and is found as its child alone. It is not ended with it: the page says so."""
    child = "held = bytearray(b'x' * 60 * 2 ** 20)\nimport os, time\nprint(os.getpid(), flush=True)\ntime.sleep(60)"
    script = subprocess.Popen([sys.executable, "-c", f"import subprocess, sys\nsubprocess.run([sys.executable, '-c', {child!r}], start_new_session=True)"],
                              stdout=subprocess.PIPE, start_new_session=True)
    started = int(script.stdout.readline())
    try:
        assert os.getsid(started) == started and P.Memory(script.pid).held() > 60 * 2 ** 20
    finally:
        os.kill(started, 9)
        script.wait(5)
        script.stdout.close()


@pytest.mark.skipif(not hasattr(os, "pidfd_open") or not Path("/proc/self/stat").exists(), reason="needs a handle on a process")
def test_a_child_that_left_and_is_what_grew_is_ended_with_the_run(folder, tmp_path, monkeypatch):
    """The heading said «cut at 512 MiB of memory», and what held it lived on; every run started one more."""
    monkeypatch.setattr(P, "MAX_MEMORY", 100 * 1024 ** 2)
    pid = tmp_path / "pid"
    grows = f"import os\nopen({str(pid)!r}, 'w').write(str(os.getpid()))\n" + GROWS
    write(folder, "burn.py", f"import subprocess, sys, time\nsubprocess.Popen([sys.executable, '-c', {grows!r}], start_new_session=True)\ntime.sleep(60)\n")
    lines, why, _ = drawn("burn")
    assert lines is None and why == "cut at 100 MiB of memory"
    _until(lambda: _ended(int(pid.read_text())))


@pytest.mark.skipif(not hasattr(os, "pidfd_open") or not Path("/proc/self/stat").exists(), reason="needs a handle on a process")
def test_a_number_that_came_round_again_is_nobody_we_end():
    stranger = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        memory = P.Memory(os.getpid())
        memory._known[stranger.pid] = "1"                   # what had the number before was started at another time
        memory.end_those_that_left()
        time.sleep(0.1)
        assert stranger.poll() is None
        memory._known[stranger.pid] = memory._proc.process(stranger.pid).started
        memory.end_those_that_left()                        # the control
        assert stranger.wait(5) == -9
    finally:
        stranger.kill()
        stranger.wait()


def test_where_there_is_no_proc_the_group_is_asked_of_ps(folder, monkeypatch):
    """As on macOS. Here `ps` is asked the same."""
    child = subprocess.Popen([sys.executable, "-c", "held = bytearray(b'x' * 60 * 2 ** 20)\nprint('up', flush=True)\nimport time; time.sleep(60)"],
                             stdout=subprocess.PIPE, start_new_session=True)
    try:
        assert child.stdout.readline() == b"up\n"
        memory = P.Memory(child.pid)
        monkeypatch.setattr(memory, "_proc", None)
        by_ps = memory.held()
        by_proc = P.Memory(child.pid).held()
        print(f"\nby ps {by_ps / 2 ** 20:.0f} MiB, by /proc {by_proc / 2 ** 20:.0f} MiB")
        assert by_ps > 60 * 2 ** 20 and abs(by_ps - by_proc) < 5 * 2 ** 20
    finally:
        child.kill()
        child.wait()
        child.stdout.close()


def test_it_has_no_controlling_terminal(folder):
    """With one it could write on the screen past every check, or read the keys."""
    write(folder, "burn.py", "import os\ntry:\n    os.open('/dev/tty', os.O_RDWR)\n    print('has one')\nexcept OSError:\n"
          "    print(os.getsid(0) == os.getpid())\n")
    assert drawn("burn")[0] == ["True"]


def test_it_is_told_no_token_and_no_agents_name(folder, monkeypatch):
    """Not even one that nobody has thought of: what goes is on a list, and not what stays."""
    for name in ("COLLAB_TOKEN", "CLAUDECODE", "CLAUDE_CODE_MESSAGING_TOKEN", "ANTHROPIC_API_KEY", "GH_TOKEN", "AWS_SECRET_ACCESS_KEY",
                 "TMUX", "TMUX_PANE", "COLLAB_AGENT_ID", "SOMETHING_NEW"):
        monkeypatch.setenv(name, "zqSECRET")
    monkeypatch.setenv("LC_TIME", "C")
    write(folder, "burn.py", "import os\nprint('zqSECRET' in str(dict(os.environ)), os.environ['COLLAB_SESSION'], os.environ['LC_TIME'])\n")
    assert drawn("burn")[0] == ["False s_x C"]


# -- the runner ------------------------------------------------------------------------------------------

@pytest.fixture
def running(folder):
    made = []

    def start(**kw):
        made.append(P.Runner(PROFILE, lambda: b"{}", **kw))
        return made[-1]
    yield start
    for runner in made:
        runner.stop()


def text(runner, name):
    return " / ".join("".join(t for t, _ in line) for line in runner.lines(name, 60, 5))


def test_a_run_that_fails_says_so_and_leaves_the_last_good_output(folder, running):
    path = write(folder, "burn.py", "print('forty percent')\n")
    runner = running()
    runner.show({"my:burn": (40, 5)})
    _until(lambda: "forty" in text(runner, "my:burn"))
    before = runner.revision
    path.write_text("import sys\nprint('half a thing')\nsys.exit('no such column')\n")
    assert runner.again("my:burn")
    _until(lambda: runner.revision > before)
    assert text(runner, "my:burn") == "forty percent"
    assert runner.heading("my:burn").startswith("my:burn · old, from ") and "exit 1: no such column" in runner.heading("my:burn")


def test_a_failure_stands_before_the_title_and_the_time_is_that_of_what_is_shown(running):
    """Behind a long title it was cut off, and output from nine o'clock was called a minute old."""
    runner = running()
    runner._panels["my:burn"] = P.Shown((20, 3), P.Drawing("T" * 90), "exit 1", good_at=time.mktime((2026, 12, 24, 9, 0, 0, 0, 0, -1)))
    runner._one("my:burn")                                  # there is no such file: one failure more
    assert runner.heading("my:burn")[:37] == "my:burn · old, from 2026-12-24 09:00 "


def test_a_panel_cannot_pass_for_one_of_collabs_own(folder, running):
    write(folder, "burn.py", "print('[title]NEEDS YOU')\nprint('[warn]approve in_1')\n")
    runner = running()
    runner.show({"my:burn": (40, 5)})
    _until(lambda: "approve" in text(runner, "my:burn"))
    assert runner.heading("my:burn") == "my:burn · NEEDS YOU"


def test_nothing_that_a_script_does_ends_the_screen_or_the_thread_of_the_others(folder, running):
    """Each of these did: a table of nothing, a NUL on standard error, a number of four hundred digits."""
    from collab.columns import width
    write(folder, "table.py", "from collab.panels import show, table\ntable(['', ''], [])\nshow()\n")
    write(folder, "error.py", "import sys\nsys.stderr.write('a\\0b\\x9b31m\\u202e')\nsys.exit(1)\n")
    write(folder, "number.py", """print('{"collab_panel": 1, "body": [{"gauge": {"value": 1' + '0' * 400 + '}}]}')""")
    write(folder, "works.py", "print('fine')")
    runner = running()
    runner.show({f"my:{n}": (30, 3) for n in ("table", "error", "number", "works")})
    _until(lambda: text(runner, "my:works") == "fine")
    assert text(runner, "my:table") == "nothing to show" and "needs a number" in text(runner, "my:number")
    assert "exit 1: a" in text(runner, "my:error") and text(runner, "my:error").isprintable()
    for n in range(1, 30):
        assert all(sum(width(t) for t, _ in line) <= n for name in ("table", "error", "gone") for line in runner.lines(f"my:{name}", n, 3))


def test_a_fault_of_our_own_is_said_in_the_panel_and_the_rest_go_on(running, monkeypatch):
    runner = running()
    runner._panels["my:burn"] = P.Shown((20, 3))
    monkeypatch.setattr(P, "draw", lambda *a, **kw: 1 / 0)
    runner._one("my:burn")
    assert "ZeroDivisionError" in text(runner, "my:burn")
    runner._panels["my:burn"].drawing = P.Drawing(items=(("gauge",),))
    assert "cannot be drawn" in text(runner, "my:burn")


def test_a_hanging_panel_holds_up_neither_the_screen_nor_the_others_for_long(folder, running):
    write(folder, "hangs.py", "import time; time.sleep(60)")
    write(folder, "works.py", "print('fine')")
    runner = running(seconds=0.5)
    began = time.monotonic()
    runner.show({"my:hangs": (20, 3), "my:works": (20, 3)})
    assert time.monotonic() - began < 0.1, "the viewer waited"
    _until(lambda: text(runner, "my:works") == "fine", 5)
    assert "cut at 0.5 s" in text(runner, "my:hangs")


def test_a_slow_panel_rests_ten_times_what_it_took_and_one_that_keeps_failing_longer_and_longer(running, monkeypatch):
    runner, now = running(clock=lambda: 1000.0), []
    answers = iter([(P.Drawing(every=5.0), "", 0.1), (P.Drawing(every=5.0), "", 4.0), *[(None, "exit 1", 0.1)] * 7])
    monkeypatch.setattr(P, "draw", lambda *a, **kw: next(answers))
    runner._panels["my:burn"] = kept = P.Shown((20, 3))
    for _ in range(9):
        runner._one("my:burn")
        now.append(kept.due - 1000.0)
    assert now == [5.0, 40.0, 5.0, 5.0, 10.0, 20.0, 40.0, 80.0, 160.0]


def test_only_what_is_on_screen_runs_and_at_most_six(folder, running, tmp_path):
    names = [f"p{n}" for n in range(8)]
    for name in names:
        write(folder, f"{name}.py", f"open({str(tmp_path / name)!r}, 'a').write('x')\nprint('ok')\n")
    runner = running()
    runner.show({f"my:{n}": (20, 3) for n in names})
    _until(lambda: all((tmp_path / n).exists() for n in names[:6]))
    time.sleep(0.3)
    assert not any((tmp_path / n).exists() for n in names[6:]) and "at most 6" in text(runner, "my:p7")
    runner.show({"my:p7": (20, 3)})
    _until(lambda: (tmp_path / "p7").exists())


def test_closing_the_dashboard_ends_the_run_in_hand(folder, tmp_path):
    pid = tmp_path / "pid"
    write(folder, "burn.py", f"import os, time\nopen({str(pid)!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)\n")
    runner = P.Runner(PROFILE, lambda: b"{}")
    runner.show({"my:burn": (20, 3)})
    _until(lambda: pid.exists() and pid.read_text())
    began = time.monotonic()
    runner.stop()
    assert time.monotonic() - began < 1.0
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)
    assert not any(t.name == "collab-panels" and t.is_alive() for t in threading.enumerate())


@pytest.mark.parametrize("how", ["HUP", "TERM"])
def test_a_closed_terminal_ends_the_run_in_hand_too(folder, tmp_path, how):
    """Neither signal runs a `finally`, and the script, in a session of its own, gets none."""
    import signal
    pid = tmp_path / "pid"
    write(folder, "burn.py", f"import os\nopen({str(pid)!r}, 'w').write(str(os.getpid()))\nwhile True: pass\n")
    viewer = subprocess.Popen([sys.executable, "-c", "import time\nfrom types import SimpleNamespace\nfrom collab.client import script_panels as P\n"
                               "P.end_with_this_process()\nr = P.Runner(SimpleNamespace(session_id='s_x', home='/nowhere'), lambda: b'{}')\n"
                               "r.show({'my:burn': (20, 3)})\ntime.sleep(60)\n"])
    try:
        _until(lambda: pid.exists() and pid.read_text())
        viewer.send_signal(getattr(signal, f"SIG{how}"))
        assert viewer.wait(5) == -getattr(signal, f"SIG{how}"), "and it still ends as it would have"
        _until(lambda: _ended(int(pid.read_text())))
    finally:
        viewer.kill()
        viewer.wait()


def _killed_viewer(pid):
    """A dashboard that is ended by KILL while `my:burn` runs, once that has written its number."""
    viewer = subprocess.Popen([sys.executable, "-c", "import time\nfrom types import SimpleNamespace\nfrom collab.client import script_panels as P\n"
                               "r = P.Runner(SimpleNamespace(session_id='s_x', home='/nowhere'), lambda: b'{}')\n"
                               "r.show({'my:burn': (20, 3)})\ntime.sleep(60)\n"])
    try:
        _until(lambda: pid.exists() and pid.read_text())
    finally:
        viewer.kill()
        viewer.wait()
    return int(pid.read_text())


@pytest.mark.skipif(not P._leaves(), reason="needs a setpriv that has --pdeathsig")
def test_a_script_that_waits_ends_with_a_dashboard_that_was_killed(folder, tmp_path):
    """KILL runs nothing of ours, and one that waits never uses up its seconds of a core: it stayed for good, and one that grew
    had the machine's memory to itself."""
    pid = tmp_path / "pid"
    write(folder, "burn.py", f"import os, time\nopen({str(pid)!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)\n")
    number = _killed_viewer(pid)
    try:
        _until(lambda: _ended(number))
    finally:
        if not _ended(number):
            os.kill(number, 9)


def test_a_setpriv_that_cannot_is_not_used(folder, tmp_path, monkeypatch):
    """Not every one knows the option: with it in the way no panel would have run."""
    write(tmp_path, "setpriv", "#!/bin/sh\nexit 1\n")
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    P._leaves.cache_clear()
    try:
        assert P._leaves() == ""
        write(folder, "burn.sh", "#!/bin/sh\necho here\n")
        assert drawn("burn")[0] == ["here"]
    finally:
        P._leaves.cache_clear()


def test_the_system_ends_one_that_spins_with_nobody_left_to_end_it(folder, monkeypatch):
    monkeypatch.setattr(P, "CPU_LEFT", 1)
    write(folder, "burn.py", "while True: pass")
    lines, why, took = drawn("burn")
    assert lines is None and why == "ended by signal 9" and took < 4


# -- what it prints --------------------------------------------------------------------------------------

def test_an_escape_sequence_in_a_panel_is_shown_and_not_obeyed(folder):
    evil = "\x1b[2J\x1b]0;owned\x07\x9b31m\u202e"
    said = [json.dumps(evil), json.dumps({"collab_panel": 1, "title": evil, "body": [
        {"text": evil}, {"gauge": {"label": evil, "value": 1}}, {"table": {"columns": [evil], "rows": [[evil]]}}]})]
    for body in (f"print({said[0]})", f"print({said[1]!r})"):
        write(folder, "burn.py", body)
        drawing, why, _ = P.draw("burn", PROFILE, b"{}", 200, 20)
        shown = drawing.title + "".join(t for line in drawing.lines(200, 20) for t, _ in line)
        assert why == "" and "\\u001b" in shown and all(c.isprintable() for c in shown), shown


def test_plain_lines_have_seven_marks_and_every_other_bracket_is_text():
    drawing = P.read("[title]QUOTA[/]\n[good]12%[/] of it [warn]soon[/]\n[x] done [bold]now\n")
    assert drawing.title == "QUOTA"
    assert drawing.lines(60, 5) == [[("12%", "good"), (" of it ", "text"), ("soon", "warn")], [("[x] done ", "text"), ("now", "bold")]]


def test_a_table_and_a_gauge_fit_the_panel_they_are_in():
    drawing = P._structured({"collab_panel": 1, "every": 1, "body": [
        {"table": {"columns": ["name", "what it is about"], "rows": [["codex-1", "w" * 90], ["ann", None, "more than its head"]]}},
        {"gauge": {"label": "left", "value": 150, "max": 100, "tone": "warn"}}, {"rule": True}]})
    from collab.columns import width
    lines = ["".join(t for t, _ in line) for line in drawing.lines(30, 10)]
    assert len(lines) == 5 and all(width(line) <= 30 for line in lines) and lines[1].startswith("codex-1") and "100%" in lines[3]
    assert drawing.every == P.EVERY_MIN


@pytest.mark.parametrize("said, words", [
    ('{"collab_panel": 1, "body": [', "cannot be read"), ('{"collab_panel": 2}', "only version 1"),
    ('{"collab_panel": 1, "body": [{"run": "rm"}]}', "one of text, table, gauge or rule"),
    ('{"collab_panel": 1, "body": [{"gauge": {"value": NaN}}]}', "a gauge needs a number"),
    ('{"collab_panel": 1, "body": [{"text": "x", "tone": "pink"}]}', "a tone is one of")])
def test_json_that_is_not_a_panel_is_refused_with_the_place(said, words):
    with pytest.raises(P.PanelError, match=words):
        P.read(said)


# -- what it is given ------------------------------------------------------------------------------------

def _event(seq, text="", **kw):
    return Envelope(seq=seq, kind="chat", sender="bob", sender_id="p_b", text=text, **kw)


def test_a_panel_is_given_no_message_that_its_viewer_may_not_see():
    events = [_event(1, "to all", room="general"), _event(2, "zqPRIVATE", to="cal", to_id="p_c"), _event(3, "to me", to="ann", to_id="p_a")]
    found = dashboard_json.work({"tasks": [], "goal": None}, events, "p_a", "ann")
    assert [(m["seq"], m["direct"]) for m in found["messages"]["rows"]] == [(1, False), (3, True)] and "zqPRIVATE" not in str(found)


def test_what_a_script_reads_marks_nothing_as_read(tmp_path):
    from collab.client.daemon_files import DaemonPaths
    inbox = Inbox(tmp_path)
    for n in range(1, 61):
        inbox.record(_event(n, f"m{n}", room="general"))
    inbox.close()
    profile = SimpleNamespace(dir=tmp_path, name="ann", participant_id="p_a", url="", token="")
    DaemonPaths(tmp_path).snapshot.write_text(json.dumps({"tasks": [{"id": "T_1", "title": "x" * 500}], "goal": {"id": "g_1", "objective": "o"}}))
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    found = dashboard_json.extra(profile)
    assert [m["seq"] for m in found["messages"]["rows"]] == list(range(11, 61)) and found["messages"]["more"] is True
    assert found["goal"]["id"] == "g_1" and len(found["tasks"]["rows"][0]["title"]) == 160 and found["version"] == 1
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file() and p.name in before} == before


def _viewer(tmp_path, monkeypatch, *, tasks=1, said="hello"):
    from test_the_dashboard_survives_a_hostile_session import T, World
    viewer = T.Tui(World(tmp_path), view="dashboard")
    viewer.model.snapshot = {**(viewer.model.snapshot or {}), "tasks": [{"id": f"T_{n}", "title": "t" * 160} for n in range(tasks)]}
    viewer.model.events = [_event(n, said, room="general") for n in range(1, 51)]
    return viewer


def test_the_dashboards_object_has_the_shape_of_the_commands(tmp_path, monkeypatch):
    """A script that works by hand works on the dashboard: the same keys, and none of the hub asked."""
    from collab.client import light_http
    with monkeypatch.context() as patched:
        patched.setattr(light_http, "get_json", lambda *a, **kw: pytest.fail("the hub was asked"))
        given = json.loads(dashboard_json.of_viewer(_viewer(tmp_path, monkeypatch), limit=P.MAX_INPUT))
    by_hand = dashboard_json.extra(SimpleNamespace(dir=tmp_path, name="ann", participant_id="p_a", url="", token=""))
    assert set(by_hand) | {"fetched_at", "stale", "skills_fetched_at", "untrusted", "participants", "requests"} == set(given)
    assert given["untrusted"] is True and len(given["messages"]["rows"]) == 50


def test_the_object_is_capped_and_its_oldest_messages_go_first(tmp_path, monkeypatch):
    data = dashboard_json.of_viewer(_viewer(tmp_path, monkeypatch, said="s" * 500), limit=20_000)
    rows = json.loads(data)["messages"]["rows"]
    assert len(data) <= 20_000 and 0 < len(rows) < 50 and rows[-1]["seq"] == 50


# -- the helper and the commands ---------------------------------------------------------------------------

def test_the_example_runs_as_it_was_written(folder, capsys):
    assert panel_cli.run(SimpleNamespace(panel_action="new", name="here"), None) == 0
    data = json.dumps({"participants": [{"name": "codex-1", "connected": True, "quota_summary": "5h 40%"}, {"name": "gone", "connected": False}],
                       "tasks": {"rows": [{"id": "T_1", "owner": ""}]}}).encode()
    capsys.readouterr()
    assert panel_cli.run(SimpleNamespace(panel_action="run", name="here", width=50, height=10), lambda: (PROFILE, data)) == 0
    said = capsys.readouterr().out
    assert "─ HERE" in said and "codex-1  5h 40%" in said and "gone" not in said and "1 tasks that nobody has" in said
    assert panel_cli.run(SimpleNamespace(panel_action="new", name="here"), None) == 1, "never over one that is there"


def test_the_helper_loads_nothing_of_collabs_client(folder):
    """It is loaded at every run of every panel."""
    code = ("import sys, time\nbegan = time.perf_counter()\nimport collab.panels\n"
            "print(round((time.perf_counter() - began) * 1000, 1), sorted(m for m in sys.modules if m.startswith('collab')))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30).stdout
    print("\nimport of collab.panels, ms:", out)
    assert out.strip().endswith("['collab', 'collab.panels']") and float(out.split()[0]) < 100


def test_a_panel_is_added_only_if_it_could_run_and_removed_with_its_file_left(folder, capsys):
    add = SimpleNamespace(panel_action="add", name="here", where=["right", "tasks", "30%"])
    assert panel_cli.run(add, None) == 1
    said = capsys.readouterr()
    assert "is not added: no file for it" in said.out + said.err
    panel_cli.run(SimpleNamespace(panel_action="new", name="here"), None)
    assert panel_cli.run(add, None) == 0
    placed = layout.panels_in(layout_commands.Commands(default=D.DEFAULT).current().default)
    assert placed[placed.index("tasks") + 1] == "my:here"
    assert panel_cli.run(SimpleNamespace(panel_action="remove", name="here"), None) == 0
    assert "my:here" not in str(layout_commands.Commands(default=D.DEFAULT).current().to_dict()) and (folder / "here.py").exists()


# -- on the dashboard -----------------------------------------------------------------------------------------

def test_a_placed_panel_is_drawn_and_run_again_by_its_key(folder, tmp_path, monkeypatch):
    count = tmp_path / "count"
    write(folder, "burn.py", f"open({str(count)!r}, 'a').write('x')\nprint('[good]run[/]', len(open({str(count)!r}).read()))\n")
    viewer = _viewer(tmp_path, monkeypatch)
    try:
        D.handle(viewer, ord(":"))
        for key in b"panel add burn":
            D.handle(viewer, key)
        D.handle(viewer, 10)
        assert "saved" in viewer.dash.notice, viewer.dash.notice

        def screen():
            return "\n".join(text for _, _, text, _ in D.frame(viewer, 120, 40))

        def told(count):                                    # its own cell: « 1» alone is in a clock too, and in a date
            return f" {count}" in [text for _, _, text, _ in D.frame(viewer, 120, 40)]
        _until(lambda: "my:burn" in screen() and told(1))
        assert any(text == "run" and tone == "good" for _, _, text, tone in D.frame(viewer, 120, 40))
        viewer.dash.focus = "my:burn"
        D.handle(viewer, ord("r"))
        _until(lambda: count.read_text() == "xx" and told(2))
        (folder / "burn.py").unlink()
        D.handle(viewer, ord("r"))
        _until(lambda: "no file for it" in screen())
        assert "TASKS" in screen(), "a file that is gone costs its panel and not the layout"
    finally:
        viewer.dash.scripts.stop()


def test_a_key_pressed_while_the_panel_runs_is_not_lost(monkeypatch):
    """`r` is «as soon as the one that runs is over». The end of that run wrote the next time over it, and the key did nothing. Seen as a
    test of the one above that failed three times in four, by the hour: it waited for « 2» on the screen, which a clock shows too."""
    running, go_on, ran = threading.Event(), threading.Event(), []

    def draw(name, *_args, **_named):
        ran.append(name)
        running.set()
        assert go_on.wait(5)
        return P.read("words"), "", 0.0
    monkeypatch.setattr(P, "draw", draw)
    runner = P.Runner(None, lambda: b"")
    try:
        runner.show({"my:a": (20, 5)})
        assert running.wait(5)
        assert runner.again("my:a")
        go_on.set()
        _until(lambda: len(ran) == 2)
        time.sleep(0.3)
        assert len(ran) == 2, "one key, one run"
    finally:
        go_on.set()
        runner.stop()


def test_a_panels_output_goes_to_the_screen_and_nowhere_else():
    """The dashboard types into panes since the same night. Nothing that a script printed may ever get there, or become
    an operation: by what this module and its runner import, there is no way from the one to the other."""
    source = Path(P.__file__).read_text()
    assert not any(word in source for word in ("pane_typing", "send_keys", "operations", "hub_client", "composer", "tmux"))
    typing = Path(P.__file__).with_name("pane_typing.py")
    assert not typing.exists() or "script_panels" not in typing.read_text()


def test_the_example_says_of_a_quota_that_it_is_used():
    """Every percentage of a quota in collab is what is USED. «How much quota they have left», over the same figure, had 90% read as plenty."""
    from collab.panel_cli import EXAMPLE
    from collab.stats import quota_summary
    assert "quota_summary" in EXAMPLE and "how much of their quota they have used" in EXAMPLE and " left" not in EXAMPLE
    assert "90%" in quota_summary({"quotas": {"five_hour": {"used_pct": 90}}, "reported_at": 1}), "the figure as it was reported: what is used"
