"""A listener that opens its feed just as the session is handed over is sent on like the others.

The old host ends every feed once it has let go. One that opened a moment later was ended by nobody (2.5.0): its listener said «live» at a host where nothing is written
any more and heard nothing of the session, until that hub ended. In 300 handoffs of twelve listeners each it came once, and its log had nothing to say: to the listener
all was well.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx

import collab
from collab import routes
from collab.client import host_term
from collab.compatibility import PROTOCOL_MAJOR
from test_a_planned_handoff_loses_nothing import V1, _until, no_real_prompt, world  # noqa: F401 – two are fixtures


def _headers(world, who):  # noqa: F811
    return {"Collab-Protocol-Major": str(PROTOCOL_MAJOR), "Collab-Version": collab.__version__, "Authorization": f"Bearer {world.tokens[who]}"}


def test_a_feed_that_opens_after_the_session_went_is_ended_at_once_with_the_word_to_look_again(world):  # noqa: F811
    """`retry`, as those that were open get it: with `closed` a listener takes itself for removed. And whoever opens one while the session is still here keeps it."""
    world.standby()
    hub = world.app.state.hub
    early = asyncio.run(hub.subscribe(world.ids["cal"]))
    assert not early.close_reason and early.queue.empty()
    assert world.run("alice", "handoff", "bob") == 0
    assert early.close_reason == "handed-over"
    asyncio.run(hub.unsubscribe(early))
    began = time.monotonic()
    with httpx.stream("GET", f"{world.old}{V1}/events", headers=_headers(world, "cal"), timeout=10) as feed:
        said = feed.read().decode()
    assert time.monotonic() - began < 5 and "event: retry" in said and "event: closed" not in said
    assert world.ids["cal"] not in hub.connected(), "it is told as one who is here"


def test_a_session_that_is_only_frozen_keeps_its_feeds(world):  # noqa: F811
    """A handoff may still be given up, and everybody is told of it there."""
    world.standby()
    world.store.move_authority("freeze", "a handoff")
    sub = asyncio.run(world.app.state.hub.subscribe(world.ids["cal"]))
    assert not sub.close_reason and sub.queue.empty()


#: A whole listener whose first feed is opened only once the file named by its argument is there: the moment in between, made as long as it takes.
LATE = """
import asyncio, os, sys
from collab.client import daemon
opens, sent, go = daemon.aconnect_sse, [], sys.argv[1]
def late(client, method, url, **more):
    real = opens(client, method, url, **more)
    if sent:
        return real
    sent.append(1)
    class Wait:
        async def __aenter__(self):
            open(go + ".here", "w").close()
            while not os.path.exists(go):
                await asyncio.sleep(0.02)
            return await real.__aenter__()
        async def __aexit__(self, *how):
            return await real.__aexit__(*how)
    return Wait()
daemon.aconnect_sse = late
sys.argv = ["collab.daemon_main", "s_test"]
from collab import daemon_main
raise SystemExit(daemon_main.main())
"""


def test_a_listener_that_opened_its_feed_in_that_moment_follows(world, tmp_path):  # noqa: F811
    """Real, and at an old hub that does not end, as one that cannot reach its successor. In 2.5.0 it stays there."""
    world.standby()
    world.member_knows_the_way()
    cal, own, go = world.cal, tmp_path / "own", tmp_path / "go"
    own.mkdir()
    (own / "config.json").write_text(json.dumps({"worker_auto_start": False, "proxy": "off"}))
    env = {"PATH": "/usr/bin:/bin", "HOME": str(own), "LANG": "C.UTF-8", "PYTHONPATH": str(Path(collab.__file__).resolve().parents[1]), "COLLAB_HOME": cal.home,
           "COLLAB_CONFIG": str(own / "config.json"), "COLLAB_STATE_DIR": str(own / "state"), "COLLAB_PEERS_DIR": str(own / "peers"), "COLLAB_NO_WORKER": "1",
           "COLLAB_NO_TUNNEL": "1"}
    with (own / "log").open("w") as log:
        listener = subprocess.Popen([sys.executable, "-c", LATE, str(go)], env=env, cwd=own, stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        _until(lambda: Path(f"{go}.here").exists(), 60)
        assert world.run("alice", "handoff", "bob") == 0
        go.touch()
        _until(lambda: host_term.known(cal.dir) == 2, 40)
        assert world.say("bob", "from the new host", base=world.new)
        _until(lambda: "from the new host" in (cal.dir / "inbox.jsonl").read_text(), 20)
        assert routes.load(cal)
    finally:
        go.touch()
        listener.terminate()
        listener.wait(20)
