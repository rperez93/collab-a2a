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
        "site-packages/collab/cli.py": ""}),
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
