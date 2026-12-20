"""A moved thread binding reaches the hub within one beat, not one round.

The capability document was re-sent on the 15 s round only. A re-armed wake
(`collab start` from an agent replaced in its pane – another process) moved
the binding to a new generation, and for up to 15 s the hub still held the
old one: a goal addressed in that window named it, and was refused at
delivery as `stale_target` though the agent was there to take it. The beat
(every `STATUS_HEARTBEAT`, 3 s) now publishes as soon as the binding moved.
"""
from __future__ import annotations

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
