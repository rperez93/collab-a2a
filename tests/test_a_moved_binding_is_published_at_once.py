"""A moved thread binding reaches the hub within one beat, not one round.

The capability document was re-sent on the 15 s round only. A re-armed wake
(`collab start` from an agent replaced in its pane – another process) moved
the binding to a new generation, and for up to 15 s the hub still held the
old one: a goal addressed in that window named it, and was refused at
delivery as `stale_target` though the agent was there to take it. The beat
(every `STATUS_HEARTBEAT`, 3 s) now publishes as soon as the binding moved.
"""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from collab import wake
from collab.client import daemon as d
from collab.client import thread_binding
from collab.client.daemon_files import DaemonPaths
from collab.client.hub_client import HubClient
from collab.config import SessionProfile


@pytest.fixture
def agents():
    started = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
               for _ in range(2)]
    yield started
    for child in started:
        child.kill()
        child.wait()


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    profile = SessionProfile(session_id="s_pub", url="http://127.0.0.1:1", name="ann", host_name="h",
                             token="t", home=str(tmp_path / "ann"), participant_id="p_ann")
    profile.save(make_current=False)
    dm = d.Daemon.__new__(d.Daemon)
    dm.profile = profile
    dm.sent = []
    monkeypatch.setattr(HubClient, "put_capabilities", lambda self, doc: dm.sent.append(doc) or {})
    monkeypatch.setattr("collab.routes.options", lambda p: {})
    return dm


def _arm(dm, pid):
    wake.write_config(DaemonPaths(dm.profile.dir).root, wake.WakeConfig(command=[
        "/usr/bin/collab", "wake", "deliver", "--to", "tmux", "--target", "%3",
        "--expect-pid", str(pid), "--expect-command", "claude"]))


async def test_the_first_bind_and_every_new_generation_are_published_in_the_same_beat(daemon, agents):
    _arm(daemon, agents[0].pid)
    await daemon._publish_binding_if_moved()
    first = thread_binding.load(daemon.profile)
    assert [doc["binding"] for doc in daemon.sent] == [
        {"handle": first["handle"], "generation": first["generation"]}], "the first bind waited"
    _arm(daemon, agents[1].pid)                  # re-armed by another process
    await daemon._publish_binding_if_moved()
    assert daemon.sent[-1]["binding"] == {"handle": first["handle"],
                                          "generation": first["generation"] + 1}
    before = len(daemon.sent)
    await daemon._publish_binding_if_moved()
    assert len(daemon.sent) == before, "published again with nothing moved"


async def test_a_failed_publish_is_tried_again_the_next_beat(daemon, agents, monkeypatch):
    from collab.client.hub_client import HubError
    _arm(daemon, agents[0].pid)

    def unreachable(self, doc):
        raise HubError("connection refused")

    monkeypatch.setattr(HubClient, "put_capabilities", unreachable)
    await daemon._publish_binding_if_moved()
    monkeypatch.setattr(HubClient, "put_capabilities",
                        lambda self, doc: daemon.sent.append(doc) or {})
    await daemon._publish_binding_if_moved()
    assert len(daemon.sent) == 1 and "binding" in daemon.sent[0]


async def test_a_hub_that_knows_no_capabilities_is_told_once_a_connection(daemon, agents, monkeypatch):
    """Beside a hub of 2.0.3 the document went out at every beat and was refused each time: some 24 new connections in
    40 seconds, where a listener of 2.4.4 opened 3."""
    from collab.client.hub_client import HubError
    asked = []

    def unknown_route(self, doc):
        asked.append(doc)
        error = HubError("capabilities failed (404): Not Found")
        error.status = 404
        raise error

    monkeypatch.setattr(HubClient, "put_capabilities", unknown_route)
    _arm(daemon, agents[0].pid)
    for _ in range(5):                              # five beats, and five rounds
        await daemon._publish_binding_if_moved()
        await daemon._publish_capabilities()
    assert len(asked) == 1
    await daemon._publish_capabilities(force=True)  # another connection asks again: the hub may be a newer one by now
    assert len(asked) == 2
    await daemon._publish_binding_if_moved()
    assert len(asked) == 2
    monkeypatch.setattr(HubClient, "put_capabilities", lambda self, doc: daemon.sent.append(doc) or {})
    await daemon._publish_capabilities(force=True)
    assert len(daemon.sent) == 1


async def test_two_first_bindings_at_one_moment_leave_the_handle_that_the_hub_was_told(daemon, agents):
    """`collab start` and the listener are two PROCESSES. The other one here has read that nothing is bound and writes a
    moment later; meanwhile this one binds and tells the hub. Each made a handle, the other's was kept, and every goal
    sent to the one the hub knew would have been refused as another thread's."""
    _arm(daemon, agents[0].pid)
    command = wake.read_config(DaemonPaths(daemon.profile.dir).root).command
    other = subprocess.Popen([sys.executable, "-c", """
import json, sys, time
from pathlib import Path
from types import SimpleNamespace
from collab import atomic
from collab.client import thread_binding
scratch = atomic.scratch
def slowly(path):
    print("read", flush=True)
    time.sleep(1.5)
    return scratch(path)
atomic.scratch = slowly
print(thread_binding.bind(SimpleNamespace(dir=Path(sys.argv[1])), json.loads(sys.argv[2]))["handle"], flush=True)
""", str(daemon.profile.dir), json.dumps(command)], stdout=subprocess.PIPE, text=True)
    assert other.stdout.readline() == "read\n"
    await daemon._publish_binding_if_moved()
    theirs = other.stdout.readline().strip()
    assert other.wait(20) == 0
    kept = thread_binding.load(daemon.profile)
    [told] = [doc["binding"] for doc in daemon.sent]
    assert told == {"handle": kept["handle"], "generation": kept["generation"]} and theirs == kept["handle"]
    assert kept["generation"] == 1, "bound twice, one after the other"
