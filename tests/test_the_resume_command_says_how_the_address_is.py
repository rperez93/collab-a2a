"""M5.5 as typed: `collab resume` and `collab status` over a real hub. Its public address is one of ours on
loopback, written into the hub's record; no tunnel runs, so the hub itself has not asked it."""
from __future__ import annotations

import json
import time

import pytest

from test_an_agent_that_starts_collab_appears_once import World, pytestmark  # noqa: F401


@pytest.fixture
def host(tmp_path):
    world = World(tmp_path / "w")
    home = world.root / "homes" / "ann"
    try:
        world.configure([])
        world.guard_programs()
        world.start_server()
        assert world.collab("host", "--name", "ann", home=home).returncode == 0
        yield world, home, next((home / "sessions").glob("s_*"))
    finally:
        world.collab("kill", "--all", home=home)
        assert world.teardown() == []


def test_a_resume_ends_with_how_the_public_address_is_and_status_says_it_again(host):
    world, home, session = host
    done = world.collab("resume", session.name, "--home", str(home), home=home)
    assert done.returncode == 0 and "no public address (local only)" in done.stdout, done.stdout + done.stderr

    record = session / "hub.json"
    record.write_text(json.dumps({**json.loads(record.read_text()), "public_url": "http://127.0.0.1:9", "no_tunnel": False}))
    began = time.monotonic()
    done = world.collab("resume", session.name, "--home", str(home), home=home)
    assert done.returncode == 0 and 14 < time.monotonic() - began < 40, done.stdout + done.stderr
    lines = [line.strip() for line in done.stdout.splitlines()]
    at = [n for n, line in enumerate(lines) if line.startswith("public address: waiting for the hub")]
    assert at and at[0] > next(n for n, line in enumerate(lines) if "resumed s_" in line), "the resume is said first"
    assert any(line.startswith("still waiting: ") for line in lines)
    assert lines[-1].startswith("Session resumed locally – remote access unavailable: the hub has not asked yet"), lines

    said = world.collab("status", home=home).stdout
    assert "public route" in said and "not checked yet" in said, said
