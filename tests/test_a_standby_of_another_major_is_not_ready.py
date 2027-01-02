"""A host shows a standby of another major as what it is, and hands it nothing.

2.5.0 shows «ready» for one whose machine went to 3.x with a whole copy: such a collab asks the host for its version,
reads that the two do not fit and says nothing more, so the host never hears of it. And it answers a 3.x host as its
standby, whose every later request it would refuse.
"""

from __future__ import annotations

import http.server
import json
import threading

import httpx
import pytest

from collab import standby_main
from collab.compatibility import PROTOCOL_HEADER, PROTOCOL_MAJOR, spoken_by
from collab.server import replica_routes
from test_a_planned_handoff_loses_nothing import no_real_prompt, world  # noqa: F401


@pytest.fixture()
def moved_on(world, monkeypatch):  # noqa: F811
    """Its machine is at the next major now, at the address that members were told of."""
    monkeypatch.setattr(replica_routes, "VERSION_KEPT", 0.0)
    world.standby()
    assert world.ask("alice", "GET", "/replica").json()["standby"]["state"] == "ready"
    standby_main.stop(world.here)

    class Next(http.server.BaseHTTPRequestHandler):
        def do_GET(self):                                                       # noqa: N802
            fits = self.path.split("?")[0].endswith("/compatibility")
            body = json.dumps({"protocol_major": PROTOCOL_MAJOR + 1, "version": f"{PROTOCOL_MAJOR + 1}.0.0"} if fits else {}).encode()
            self.send_response(200 if fits else 503)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", int(world.new.rsplit(":", 1)[1])), Next)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield world
    server.shutdown()
    server.server_close()
    thread.join(10)


def test_it_is_not_ready_and_the_handoff_ends_before_the_approval_window(moved_on, capsys):
    shown = moved_on.ask("alice", "GET", "/replica").json()["standby"]
    assert shown["state"] == "other_version" and f"it runs {spoken_by(PROTOCOL_MAJOR + 1)} and this host {spoken_by(PROTOCOL_MAJOR)}" in shown["why"]
    windows = len(moved_on.hello.windows)
    assert moved_on.run("alice", "handoff", "bob") == 1
    assert "nothing was handed over" in capsys.readouterr().err and len(moved_on.hello.windows) == windows
    assert moved_on.store.authority()["state"] == "active" and moved_on.say("cal", "still here")


@pytest.mark.parametrize("major,told", [(str(PROTOCOL_MAJOR), True), (None, True), (str(PROTOCOL_MAJOR + 1), False), ("nonsense", True)])
def test_the_waiting_process_says_that_it_is_the_standby_to_no_host_of_another_major(world, major, told):  # noqa: F811
    """One that does not say its major, or nothing readable, is answered as before: it is not known to be another."""
    world.standby()
    answer = httpx.get(f"{world.new}{standby_main.path('')}", params={"nonce": "ab" * 16}, timeout=20,
                       headers={} if major is None else {PROTOCOL_HEADER: major})
    assert (answer.status_code == 200 and answer.json().get("standby") is True) is told, answer.text
    assert told or answer.status_code == 503
