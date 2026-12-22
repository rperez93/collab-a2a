"""S2.6, whole: two people, each with a machine of their own; the one who does not host brings an agent in.

Separate state, peers registry and tmux for each, one real hub and two real stations, agent programs that are
stand-ins, and every step typed as `collab` commands. BOTH RUN ON ONE COMPUTER, on loopback, with one clock: that
the two are different machines is simulated. The approval is the real one but for the key, which is the tests'
software one: no window of the person who runs this suite is ever opened.
"""
from __future__ import annotations

import contextlib
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from test_an_agent_that_starts_collab_appears_once import World, pytestmark  # noqa: F401

TEAM = [{"slot": slot, "agent": "codex", "launch": "on_demand"} for slot in ("helper", "second")]

#: `collab mode agents deny` as the host's human gives it, in one process with their key. The key is enrolled by
#: the real route; only its ten minutes of cooling-off are skipped, in this test's own hub.
APPROVE = """
import sqlite3, sys
tests, database, *words = sys.argv[1:]
sys.path.insert(0, tests)
from collab import cli, consent_hello
from collab.client import approval as strong
from test_strong_approval_client import FakeHello
def refuse(*a, **kw):
    raise AssertionError("a test reached the real Windows Hello / PowerShell")
consent_hello._run = refuse
hello = FakeHello()
strong._hello = lambda: hello
args = cli.build_parser().parse_args(words)
profile = cli._require_own_profile(args)
with cli._client(profile) as hub:
    api = strong.ApprovalClient(hub)
    begun = api.enrol_begin("hello")
    api.enrol_finish(begun["challenge_id"], hello.enrol(
        strong.hello_key_name(profile.session_id, profile.participant_id), begun["challenge"]))
with sqlite3.connect(database, timeout=10) as db:
    assert db.execute("UPDATE approval_keys SET created_at=created_at-700, usable_at=usable_at-700").rowcount == 1
code = args.func(args)
assert len(hello.windows) == 1, hello.windows
raise SystemExit(code)
"""


def _databases_with(root, table):
    """READ-ONLY AND CLOSED, and only what is a database: a connection left open on the world's own `collab`
    made the next command fail as «text file busy»."""
    for path in (p for p in root.rglob("*") if p.is_file() and p.stat().st_size > 16):
        with path.open("rb") as file:
            if file.read(16) != b"SQLite format 3\0":
                continue
        with contextlib.closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                yield path


@pytest.fixture
def two(tmp_path):
    host, guest = World(tmp_path / "host"), World(tmp_path / "guest")
    host.home, guest.home = host.root / "homes" / "ann", guest.root / "homes" / "gus"
    try:
        for world in (host, guest):
            world.configure(TEAM, {"codex": {"argv": [str(world.stubs / "codex")], "unattended_start": True}})
            world.guard_programs()
            world.start_server()
        assert host.collab("host", "--name", "ann", home=host.home).returncode == 0
        link = next(x for x in host.collab("url", home=host.home).stdout.split() if x.startswith("http"))
        joined = guest.collab("join", link, "--name", "gus", home=guest.home)
        assert joined.returncode == 0, joined.stderr
        yield host, guest
    finally:
        # Homes outside the state directory are not the world's own to find.
        for world, stop in ((guest, ("daemon", "stop")), (host, ("kill", "--all"))):
            world.collab(*stop, home=world.home)
        left = [guest.teardown(), host.teardown()]
        assert left == [[], []], left


def _until_seen(world, command, seconds=45):
    """Its listener's copy of the policy is up to 10 s old, and a request decided under it is refused `stale_policy`."""
    end = time.monotonic() + seconds
    while "stale_policy" in (done := world.shell(*command, home=world.home)).stdout and time.monotonic() < end:
        time.sleep(1)
    return done


def test_a_guest_brings_its_own_agent_in_and_wakes_it_unless_the_hosts_human_denies_it(two):
    host, guest = two
    bring = ("bring", "--slot", "helper", "brief: check T1")
    done = _until_seen(guest, bring)
    assert done.returncode == 0, done.stdout
    who = lambda: host.collab("who", home=host.home).stdout
    guest.wait(lambda: "helper" in who() and "helper" in guest.marked(), "the agent to arrive", 60)
    assert "brought in from gus's machine" in who()

    # IT STOPS, AND IS WOKEN from the machine that brought it in: a member again, with no second invite.
    guest.tmux("kill-pane", "-t", guest.marked()["helper"]["pane"])
    guest.wait(lambda: "helper" not in guest.marked(), "the helper's window to close", 15)
    done = _until_seen(guest, ("bring", "--wake", "helper"))
    assert done.returncode == 0, done.stdout
    guest.wait(lambda: "helper" in guest.marked(), "the woken agent's window", 60)
    assert who().count("helper") == 1 and "helper-2" not in who()
    hub = list(_databases_with(host.root, "approval_keys"))
    assert len(hub) == 1, hub
    with contextlib.closing(sqlite3.connect(hub[0], timeout=10)) as db:
        assert db.execute("SELECT asks, used FROM launch_invites").fetchall() == [(1, 1)]

    # THE HOST'S HUMAN SAYS NO, with their key: what is in stays, and no other enters.
    env = {**host.env, "COLLAB_HOME": str(host.home), "PYTHONPATH": os.environ["PYTHONPATH"]}
    said = subprocess.run([sys.executable, "-c", APPROVE, str(Path(__file__).parent), str(hub[0]), "mode", "agents", "deny"],
                          env=env, cwd=host.repo, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    assert said.returncode == 0 and "no more agents may enter" in said.stdout, said.stdout + said.stderr
    done = _until_seen(guest, ("bring", "--slot", "second", "brief: check T2"))
    assert done.returncode != 0 and "needs_local_action" in done.stdout, done.stdout
    assert "denied in this session" in done.stdout and "collab mode agents allow" in done.stdout
    assert "helper" in who() and "second" not in who() and "second" not in guest.marked()
