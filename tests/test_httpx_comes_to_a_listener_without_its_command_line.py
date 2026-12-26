"""That `httpx_alone` does what it is there for, does it to a listener alone, and leaves httpx whole.

What it saves is asked in `test_a_listener_holds_only_what_it_uses.py`, where rich, pygments and click are installed. Here nothing
is skipped for want of them: whether Python LOOKED for `httpx._main` is the same question on every machine."""
from __future__ import annotations

import http.server
import threading

import pytest

from test_a_listener_holds_only_what_it_uses import _loaded
from test_an_agent_that_starts_collab_appears_once import World
from test_an_agent_that_starts_collab_appears_once import pytestmark as needs_tmux_and_git

#: Notes every name that Python looks for, and finds nothing itself. A name marked None in `sys.modules` never comes this far.
WATCH = """
import sys
asked = []
class Watch:
    @staticmethod
    def find_spec(name, path=None, target=None):
        asked.append(name)
sys.meta_path.insert(0, Watch)
"""


def test_a_listener_never_looks_for_the_command_line(tmp_path):
    """The test that asks for rich is skipped where rich is not installed, and there nobody noticed `httpx_alone` taken out of
    `daemon_main`, or an import of httpx before it. Both make Python look."""
    _loaded(WATCH + """
import collab.daemon_main
assert "httpx" in asked, "this no longer asks what it is here to ask"
assert "httpx._main" not in asked
""", tmp_path)


@pytest.mark.parametrize("entry", ["collab.cli", "collab.hub_main", "collab.station_main, collab.client.station",
                                   "collab.proxy_main", "collab.standby_main", "collab.client.tui"])
def test_nobody_but_a_listener_has_httpx_changed(tmp_path, entry):
    """The mark is for the one process it was measured in. In every other, httpx is imported as anybody imports it, and looks for
    its command line: a mark that had spread would be one of ours in programs that nobody had tried it in."""
    held = _loaded(WATCH + f"""
import {entry}
import httpx
assert "httpx._main" in asked, "httpx no longer looks for it: `httpx_alone` has nothing left to do"
""", tmp_path)
    assert not held & {"collab.httpx_alone", "collab.daemon_main"}


@pytest.fixture
def server():
    """Answers a GET with a word, and `/feed` with two events, as a hub's feed comes."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            feed = self.path == "/feed"
            body = b"data: one\n\ndata: two\n\n" if feed else b"here"
            self.send_response(200)
            self.send_header("content-type", "text/event-stream" if feed else "text/plain")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    serving = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=serving.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{serving.server_port}"
    serving.shutdown()
    serving.server_close()


def test_httpx_still_asks_and_is_answered(tmp_path, server):
    """THAT A NAME IS THERE SAYS LITTLE: a listener lives by these three, a request, one from its event loop, and the feed."""
    _loaded(f"""
import asyncio
import collab.daemon_main
import httpx
from httpx_sse import aconnect_sse
with httpx.Client() as client:
    assert client.get({server!r}).text == "here"

async def listen():
    async with httpx.AsyncClient() as client:
        assert (await client.get({server!r})).text == "here"
        async with aconnect_sse(client, "GET", {server + "/feed"!r}) as feed:
            return [event.data async for event in feed.aiter_sse()]
assert asyncio.run(listen()) == ["one", "two"]
""", tmp_path)


@needs_tmux_and_git
def test_a_started_listener_has_none_of_it(tmp_path):
    """AS IT RUNS: a hub, its host's listener and a guest's, started by `collab host` and `collab join`. What an import of
    `daemon_main` holds is not all that a listener loads: a good many more come with its first beats.

    ASKED OF PYTHON ITSELF. All three are plain Python, so no file of theirs is in /proc/PID/maps. PYTHONPROFILEIMPORTTIME has the
    interpreter write each module it imports to stderr, which is the listener's own log; nothing of ours is changed for it.
    `httpx._main` stands there too, since an import that fails is written as well: what it brings is asked for, click first.
    Asked once `collab.resources` is there, which comes with the first figures, three seconds after the start."""
    world = World(tmp_path / "w")
    world.env["PYTHONPROFILEIMPORTTIME"] = "1"
    homes = {name: world.root / "homes" / name for name in ("ann", "bob")}

    def imported(home) -> set[str]:
        log = next((home / "sessions").glob("s_*")) / "daemon.log"
        return {line.rsplit("|", 1)[1].strip() for line in log.read_text(errors="replace").splitlines()
                if line.startswith("import time:") and line.count("|") == 2}
    try:
        world.configure([])
        world.guard_programs()
        done = world.collab("host", "--name", "ann", home=homes["ann"])
        assert done.returncode == 0, done.stderr[-800:]
        link = next(word for word in world.collab("url", home=homes["ann"]).stdout.split() if word.startswith("http"))
        done = world.collab("join", link, "--name", "bob", home=homes["bob"])
        assert done.returncode == 0, done.stderr[-800:]
        for name, home in homes.items():
            world.wait(lambda: "collab.resources" in imported(home), f"the first figures of {name}'s listener", 30)
            held = imported(home)
            assert {"httpx", "collab.httpx_alone"} <= held, name
            assert not held & {"rich", "pygments", "click"}, name
    finally:
        # BY NAME, THE GUEST FIRST: `teardown` ends what stands in the homes that a station makes, and these are not among them.
        for home in reversed(homes.values()):
            for session in (home / "sessions").glob("s_*"):
                world.collab("daemon", "stop", "--session", session.name, home=home)
            world.collab("kill", "--all", home=home)
        left = world.teardown()
    assert left == []
