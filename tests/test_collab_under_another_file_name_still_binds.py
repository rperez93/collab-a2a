"""R6-18: a collab whose executable has another name still binds its agent's thread.

`collab wake set` stores its executable resolved. `ours` knew it by its name,
so an install whose file is `collab-2.3`, `.collab-wrapped` or `collab.pyz`
bound nothing, and its agent was given no goals. A file with another name is
now read for what it starts – and a stranger's command stays a stranger's.
"""
from __future__ import annotations

import os
import resource
import subprocess
import sys
import time
import zipfile
from types import SimpleNamespace

import pytest

from collab import wake
from collab.client import thread_binding
from collab.client.daemon_files import DaemonPaths

PIP = ("#!/venv/bin/python\nimport sys\nfrom collab.cli import main\nif __name__ == '__main__':\n"
       "    sys.argv[0] = sys.argv[0].removesuffix('.exe')\n    sys.exit(main())\n")
NIX = ("#!/nix/store/x-python3/bin/python3.13\n# -*- coding: utf-8 -*-\nimport sys;import site;"
       "import functools;sys.argv[0] = '/nix/store/y-collab/bin/collab'\nimport re\nimport sys\n"
       "from collab.cli import main\nif __name__ == \"__main__\":\n    sys.exit(main())\n")


def _command(exe, pid=1):
    return [str(exe), "wake", "deliver", "--to", "tmux", "--target", "%7",
            "--expect-pid", str(pid), "--expect-command", "claude"]


def _zip(path, members, stub=b""):
    with open(path, "wb") as f:
        f.write(stub)
    with zipfile.ZipFile(path, "a", zipfile.ZIP_DEFLATED) as z:
        for name, text in members.items():
            z.writestr(name, text)
    return path


def _file(path, text):
    path.write_text(text)
    return path


INSTALLS = {
    "a versioned script": lambda d: _file(d / "collab-2.3", PIP),
    "a Nix wrapper's target": lambda d: _file(d / ".collab-wrapped", NIX),
    "a zipapp": lambda d: _zip(d / "collab.pyz", {"__main__.py": "import collab.cli\ncollab.cli.main()\n"},
                              b"#!/usr/bin/env python3\n"),
    "a zipapp from shiv": lambda d: _zip(d / "collab.pyz", {
        "__main__.py": "from _bootstrap import bootstrap\nbootstrap()\n",
        "environment.json": '{"entry_point": "collab.cli:main", "script": null}',
        "site-packages/collab/cli.py": ""}),
    "one from pex": lambda d: _zip(d / "collab.pex", {
        "__main__.py": "import __pex__\n", "PEX-INFO": '{"entry_point": "collab.cli:main"}'}),
    "a script that names it otherwise": lambda d: _file(
        d / "collab-dev", "try:\n    from collab import cli as c\nexcept ImportError:\n    raise\n"
                          "raise SystemExit(c.main())\n"),
    "a versioned Windows launcher": lambda d: _zip(d / "collab-2.3.exe", {"__main__.py": PIP},
                                                   b"MZ" + b"\0" * 100_000),
}


@pytest.mark.parametrize("install", INSTALLS)
def test_an_install_under_another_name_binds(tmp_path, install):
    exe = INSTALLS[install](tmp_path)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        profile = SimpleNamespace(dir=tmp_path / "profile")
        wake.write_config(DaemonPaths(profile.dir).root,
                          wake.WakeConfig(command=_command(exe, child.pid)))
        bound = thread_binding.bind_from_wake(profile)
        assert bound["generation"] == 1 and bound["target"]["pid"] == child.pid
    finally:
        child.kill()
        child.wait()


STRANGERS = {
    "another program": lambda d: _file(d / "mytool", "#!/bin/sh\nexit 78\n"),
    "one that says collab": lambda d: _file(d / "mytool", "#!/bin/sh\n# from collab.cli import main\n"
                                            "echo 'collab wake deliver'; exit 78\n"),
    "one whose name begins like ours": lambda d: _file(d / "collab-notes", "#!/bin/sh\nexit 78\n"),
    "one that imports collab and exits as it likes": lambda d: _file(
        d / "mytool", "#!/usr/bin/env python3\nimport collab.cli\nimport sys\nsys.exit(78)\n"),
    "one that imports main and never calls it": lambda d: _file(
        d / "mytool", "from collab.cli import main\nraise SystemExit(78)\n"),
    "one that calls it only in a function": lambda d: _file(
        d / "mytool", "from collab.cli import main\ndef f():\n    main()\nraise SystemExit(78)\n"),
    "one with the lines in its docstring": lambda d: _file(
        d / "mytool", '#!/usr/bin/env python3\n"""\nfrom collab.cli import main\nmain()\n"""\nprint(1)\n'),
    "one with a main of its own": lambda d: _file(
        d / "mytool", "import collab.cli\ndef main(): return 78\nraise SystemExit(main())\n"),
    "a long program that calls it": lambda d: _file(d / "mytool", PIP + "# x\n" * 10_000),
    "source nested past the parser": lambda d: _file(d / "mytool", "collab" + "(" * 15_000),
    "an archive that ships collab": lambda d: _zip(d / "bundle.pyz", {
        "__main__.py": "import other\n", "vendor/collab/cli.py": "", "collab/cli.py": "",
        "environment.json": '{"entry_point": "other:main"}'}),
    "an archive with a hostile note": lambda d: _zip(d / "bundle.pyz", {
        "__main__.py": "import other\n", "PEX-INFO": "[" * 15_000}),
    "another archive": lambda d: _zip(d / "tool.pyz", {"__main__.py": "print('hi')\n"}),
    "a broken archive": lambda d: _file(d / "collab.pyz", "PK\x03\x04 not really"),
    "a directory": lambda d: d,
    "nothing at all": lambda d: d / "collab-9.9",
}


@pytest.mark.parametrize("stranger", STRANGERS)
def test_a_strangers_command_stays_a_strangers(tmp_path, stranger):
    """Its 75 and 78 prove nothing, and nothing is bound through it (F15)."""
    command = _command(STRANGERS[stranger](tmp_path))
    assert not thread_binding.ours(command)
    with pytest.raises(thread_binding.Unsupported):
        thread_binding.decode(command)


def test_reading_a_file_that_is_not_ours_is_bounded(tmp_path):
    """A wake command names any file the person likes. A fifo nobody writes to
    must not hold the beat, and a huge file is not read. Measured, both
    asked 200 times, the file 4 GB and sparse: 0.007 s of CPU, and no rise in
    this process's peak memory."""
    os.mkfifo(tmp_path / "pipe")
    huge = tmp_path / "huge"
    with open(huge, "wb") as f:
        f.truncate(4 * 1024**3)
    before = resource.getrusage(resource.RUSAGE_SELF)
    began = time.monotonic()
    for _ in range(200):
        assert not thread_binding.ours(_command(tmp_path / "pipe"))
        assert not thread_binding.ours(_command(huge))
    after = resource.getrusage(resource.RUSAGE_SELF)
    cpu = after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime
    print(f"wall {time.monotonic() - began:.3f} s, cpu {cpu:.3f} s, "
          f"resident +{after.ru_maxrss - before.ru_maxrss} KiB")
    assert time.monotonic() - began < 2 and cpu < 0.5
    assert after.ru_maxrss - before.ru_maxrss < 32 * 1024


def test_an_archive_of_very_many_members_is_not_opened(tmp_path):
    """R7C-14: 400,000 empty members, a file of 34 MiB under the size bound, took
    1.3 s and 438 MiB, once for every change of the file. Measured in a process
    of its own: 0.1 ms and 0.1 MiB now. The most that is still opened, 20,000 members:
    48 ms and 10 MiB."""
    if not os.path.exists("/proc/self/status"):
        pytest.skip("the peak is read from /proc")
    # VmHWM, not ru_maxrss: that one begins at the peak of whoever forked us.
    asks = ("import sys, time\nfrom collab.client import thread_binding as tb\n"
            "peak = lambda: int(open('/proc/self/status').read().split('VmHWM:')[1].split()[0]) / 1024\n"
            "base, began = peak(), time.process_time()\n"
            "assert not tb.ours([sys.argv[1], 'wake', 'deliver', '--to', 'tmux'])\n"
            "print(time.process_time() - began, peak() - base)\n")
    for members, cpu_most, mib_most in ((400_000, 0.1, 16), (20_000, 1.0, 64)):
        big = tmp_path / f"{members}.zip"
        with zipfile.ZipFile(big, "w") as z:
            for n in range(members):
                z.writestr(zipfile.ZipInfo(f"d/{n}"), "")
        out = subprocess.run([sys.executable, "-c", asks, str(big)], capture_output=True, text=True,
                             check=True, timeout=60).stdout.split()
        cpu, mib = float(out[0]), float(out[1])
        print(f"{members} members, {big.stat().st_size >> 20} MiB: {cpu * 1000:.1f} ms, +{mib:.1f} MiB")
        assert cpu < cpu_most and mib < mib_most


def test_an_archive_that_lies_about_its_members_is_still_bounded(tmp_path):
    """The reader goes by the directory's size, not the count beside it."""
    import struct
    lying = tmp_path / "lying.zip"
    with zipfile.ZipFile(lying, "w") as z:
        for n in range(60_000):
            z.writestr(zipfile.ZipInfo(f"d/{n}"), "")
    raw = bytearray(lying.read_bytes())
    at = raw.rfind(b"PK\x05\x06")
    raw[at + 8:at + 12] = struct.pack("<2H", 1, 1)
    lying.write_bytes(raw)
    with open(lying, "rb") as f:
        assert not thread_binding._small_directory(f, len(raw))


def _bad_lzma(path):
    """A member packed with LZMA whose data is not."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_LZMA) as z:
        z.writestr("__main__.py", "import collab.cli\ncollab.cli.main()\n" * 20)
    raw = bytearray(path.read_bytes())
    at = 30 + len("__main__.py")
    raw[at + 4:at + 30] = b"\xff" * 26
    path.write_bytes(raw)
    return path


STRANGE = {
    "names a thousand deep": lambda d: _file(d / "mytool", "import collab.cli\n" + "a." * 1500 + "a()\n"),
    "calls a thousand deep": lambda d: _file(d / "mytool", "import collab.cli\n" + "a()." * 1000 + "a()\n"),
    "a member that will not unpack": lambda d: _bad_lzma(d / "collab.pyz"),
}


@pytest.mark.parametrize("strange", STRANGE)
def test_a_file_its_readers_choke_on_is_a_stranger_and_loses_no_goal(tmp_path, strange):
    """R8C-7: what they raised went through `ours`, and with it the goal that had
    arrived: an event is handed over once."""
    from collab.client import goal_delivery
    command = _command(STRANGE[strange](tmp_path))
    assert thread_binding.ours(command) is False
    profile = SimpleNamespace(dir=tmp_path / "profile", participant_id="p_ann")
    wake.write_config(DaemonPaths(profile.dir).root, wake.WakeConfig(command=command))
    assert goal_delivery._thread_now(profile) == ("never", None)


def test_any_fault_in_reading_the_wake_makes_a_goal_wait(tmp_path, monkeypatch):
    from collab.client import goal_delivery

    def fault(command):
        raise RuntimeError("a reader's own")

    monkeypatch.setattr(thread_binding, "decode", fault)
    monkeypatch.setattr(thread_binding, "_wake_command", lambda profile: _command("/usr/bin/collab"))
    assert goal_delivery._thread_now(SimpleNamespace(dir=tmp_path)) == ("waiting", None)


@pytest.mark.parametrize("comment", [0, 65_535], ids=["no comment", "the longest comment"])
def test_a_64_bit_archive_is_refused_wherever_its_mark_lies(tmp_path, comment):
    """R8C-7: behind a full comment the mark was outside what was read, and
    300,000 members – 197 MiB – were loaded for the one that was declared."""
    import struct
    big = tmp_path / "big.zip"
    with zipfile.ZipFile(big, "w") as z:
        for n in range(70_000):                                 # past 65,535 it is 64-bit
            z.writestr(zipfile.ZipInfo(f"d/{n}"), "")
    raw = bytearray(big.read_bytes())
    at = raw.rfind(b"PK\x05\x06")
    assert raw[at - 20:at - 16] == b"PK\x06\x07"
    raw[at + 8:at + 22] = struct.pack("<2H2LH", 1, 1, 100, 0, comment)
    big.write_bytes(bytes(raw) + b"x" * comment)
    with open(big, "rb") as f:
        assert not thread_binding._small_directory(f, big.stat().st_size)
    # And were it taken for small, no read is longer than a directory may be.
    with thread_binding._Bounded(big) as f, pytest.raises(zipfile.BadZipFile):
        zipfile.ZipFile(f)
    assert not thread_binding.ours(_command(big))
