"""What stands under the link of a session with no public address.

It was this computer's own address, whatever the hub listened on. A hub that hears this machine alone, which is the
default, was given out at an address nobody could join by; and one bound to an address, on a network with no way out,
at `http://127.0.0.1:PORT` (seen between two hosts, on 2.5.0).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from collab import cli, config


@pytest.mark.parametrize("bind, mine, said, never", [
    ("127.0.0.1", "192.168.1.5", "this machine alone", "192.168.1.5"),
    ("172.30.0.2", "127.0.0.1", "http://172.30.0.2:9000", "127.0.0.1"),
    # What this machine's own name stands for on a Debian or an Ubuntu, and the rest of 127.0.0.0/8: nobody else joins there.
    ("127.0.1.1", "192.168.1.5", "this machine alone", "127.0.1.1"),
    ("127.0.0.2", "192.168.1.5", "this machine alone", "127.0.0.2"),
    ("localhost", "192.168.1.5", "this machine alone", "192.168.1.5"),
    ("[::1]", "192.168.1.5", "this machine alone", "[::1]"),
    ("0.0.0.0", "192.168.1.5", "http://192.168.1.5:9000", "0.0.0.0"),
    ("0.0.0.0", "127.0.0.1", "could not be found out", "127.0.0.1"),
])
def test_the_host_names_an_address_only_where_it_can_be_joined_by(bind, mine, said, never):
    """Each row is one kind of listening and one answer of the machine about its own address."""
    host = bind if bind != "0.0.0.0" else "127.0.0.1"
    line = cli._who_reaches(SimpleNamespace(bind=bind, port=9000, local_url=f"http://{host}:9000"), lambda: mine)
    assert said in line and never not in line


def test_hosting_from_inside_another_program_leaves_its_folder_where_it_was(tmp_path, monkeypatch):
    """The words above were first put between `@_preserve_cwd()` and `cmd_host`: the helper had the decorator, and
    whoever hosted by calling collab – `collab resume` does – stood in another folder afterwards, with another COLLAB_HOME."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COLLAB_HOME", "as it was")

    def host(*args, **how):
        os.chdir("/")
        os.environ["COLLAB_HOME"] = "another"
        return 0
    monkeypatch.setattr(cli, "_cmd_host", host)
    assert cli.cmd_host(cli.build_parser().parse_args(["host", "--no-tunnel"])) == 0
    assert (os.getcwd(), os.environ["COLLAB_HOME"]) == (str(tmp_path), "as it was")


def test_a_real_host_says_it_under_the_link(tmp_path):
    """Read off the command itself: everything above calls the function that makes the words."""
    settings = Path(os.environ["COLLAB_CONFIG"])
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps({"worker_auto_start": False}))
    env = {k: v for k, v in os.environ.items() if k not in config.AGENT_SESSION_KEYS}
    env.update(COLLAB_HOME="", COLLAB_NO_UPDATE_CHECK="1", COLLAB_NO_TUNNEL="1", NO_COLOR="1", COLLAB_AGENT_ID="host",
               HOME=str(tmp_path), COLLAB_STATE_DIR=str(tmp_path / "state"), COLLAB_PEERS_DIR=str(tmp_path / "peers"))
    (tmp_path / "work").mkdir()

    def run(*words):
        return subprocess.run([sys.executable, "-m", "collab.cli", *words], cwd=tmp_path / "work", env=env, capture_output=True, text=True, timeout=65)
    try:
        done = run("host", "--name", "host", "--no-tunnel", "--keep")
        assert done.returncode == 0, done.stdout + done.stderr
        assert "(local only: this hub listens on this machine alone; `--bind 0.0.0.0` opens it to your network)" in done.stdout
    finally:
        run("daemon", "stop")
        run("kill", "--disarm")
