"""A peer asked the room to start fresh while an agent's listener was away. When it came back, `/clear` was typed into
its agent, and nobody had voted: a listener reads the roster before it opens its own feed, so it was not in it, and the
«everybody» who had to agree was nobody. HERE A WHOLE DAEMON follows a real hub, with every setting as it comes.
"""
from __future__ import annotations

import asyncio

import pytest

from collab import compaction
from collab.client import daemon as d
from collab.client.hub_client import HubClient
from collab.config import SessionProfile
from collab.protocol import Envelope


@pytest.mark.parametrize("sent, ours, typed", [
    ("while it was away", None, []), ("before it ever joined", None, []), ("while it was there", None, []),
    ("while it was away", "decline", []), ("while it was away", "agree", ["clear"]), ("while it was there", "agree", ["clear"])])
def test_an_agent_starts_fresh_by_its_own_word_and_by_nobody_elses(live_server, tmp_path, monkeypatch, sent, ours, typed):
    applied, came = [], []
    monkeypatch.setattr(compaction, "apply", lambda root, action, **_: applied.append(action) or (0, "typed"))
    note = d.Daemon._note_fresh_session
    monkeypatch.setattr(d.Daemon, "_note_fresh_session", lambda self, env: (note(self, env), came.extend((env.body or {}).keys()))[0])
    store = live_server["store"]
    bob = store.add_participant("bob", "bob-token")

    def say(token, text, **body):
        with HubClient(live_server["base"], token) as hub:
            hub.send(Envelope(kind="chat", text=text, body=body))

    def propose():
        say("bob-token", "bob proposes a fresh session", fresh_session={"proposal": "n_1", "by": bob.id, "reason": "r"})

    def follow(meanwhile=lambda: None, until=lambda: True):
        async def life():
            daemon = d.Daemon(me, bridge_port=0)
            running = asyncio.create_task(daemon.run())

            async def wait(ready, what):
                for _ in range(200):
                    if ready():
                        return
                    assert not running.done(), "the listener ended"
                    await asyncio.sleep(0.1)
                raise AssertionError(f"no {what}")
            try:
                await wait(lambda: daemon.state == "live", "feed")
                await asyncio.to_thread(meanwhile)
                await wait(until, "event")
                await asyncio.sleep(4)          # a beat, and one more: they are three seconds apart
            finally:
                daemon._stop.set()
                await asyncio.wait_for(running, 30)
        asyncio.run(life())
    if sent == "before it ever joined":
        propose()
    hal = store.add_participant("hal", "hal-token")
    me = SessionProfile(session_id="s_test", url=live_server["base"], name="hal", host_name="h", token="hal-token",
                        home=str(tmp_path / "hal"), participant_id=hal.id)
    me.save(make_current=False)
    if sent == "while it was away":
        follow()
        propose()

    def meanwhile():
        if sent == "while it was there":
            propose()
        if ours:
            say("hal-token", ours, fresh_session_vote={"proposal": "n_1", "vote": ours})
    follow(meanwhile, lambda: "fresh_session" in came and (not ours or "fresh_session_vote" in came))
    assert applied == typed
