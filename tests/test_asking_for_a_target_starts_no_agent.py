"""S2.7, A6: the question for a target starts nobody, on a slot whose agent has gone and that its owner marked `auto_start`."""
from __future__ import annotations

import asyncio
import json
import shutil

from collab import wake
from collab.client import daemon as d, hub_client, remote_launch
from collab.client.daemon_files import DaemonPaths
from collab.remote_delivery import working_directory
from collab.remote_requests import Inbox
from test_an_agent_is_started_for_a_goal_only_where_its_owner_said_so import station, world  # noqa: F401  (fixtures)


def test_the_listener_answers_for_an_agent_that_has_gone_and_starts_it_for_a_goal_only(world, monkeypatch):  # noqa: F811
    command = wake.recipe("tmux").command(target="%1", pid="4194297", running="codex", collab=shutil.which("collab"))
    wake.write_config(DaemonPaths(world.profile.dir).root, wake.WakeConfig(command=command))
    Inbox(world.profile.dir).bind("%1", command, working_directory(world.profile))
    monkeypatch.setattr(remote_launch, "setting", lambda session: {"mode": "allow"})
    monkeypatch.setattr(remote_launch, "proof", lambda session: {"mode": "allow"})
    before, posted = len(world.st.fake.opened), []

    class Hub:
        def __init__(self, *a, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return None
        def _bounded_request(self, method, path, *, body, **kw): posted.append(body)

    async def asked():
        daemon = d.Daemon.__new__(d.Daemon)
        daemon.profile = world.profile
        daemon._answer_the_hub(json.dumps({"what": "remote-targets", "id": "tq_" + "0" * 24, "by": "p_hal"}))
        await asyncio.gather(*daemon._answering)
    with monkeypatch.context() as patched:
        patched.setattr(hub_client, "HubClient", Hub)
        asyncio.run(asked())
    # ANSWERED, and no word on its agent being away.
    assert posted == [{"targets": ["%1"]}]
    assert world.look() == "" and world.asked == [] and not world.runs() and len(world.st.fake.opened) == before
    # The same slot does start for a goal: it was marked, and could have been started.
    world.goal()
    assert "is being started" in world.look() and world.runs()
