"""A hub whose process is ended comes back by itself, where its host's listener runs.

The listener's own function was tried with stand-ins only, and a hub ended by SIGKILL was brought back by a person's
`collab resume`: nothing here ended one under a real listener with a guest there. Measured on a still machine, five
times: live again for both within four seconds, on the same port, with all of 20 acknowledged messages.
"""
from __future__ import annotations

import json
import os
import signal
import sqlite3
import time
from pathlib import Path

import pytest

from test_a_saved_token_is_not_sent_to_another_sessions_hub_on_the_old_port import Person

#: Seconds, for a loaded machine; four were enough on a still one.
SOON = 60


def _until(found, what, seconds=SOON):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if said := found():
                return said
        except (OSError, ValueError, StopIteration, KeyError, sqlite3.Error):
            pass                                            # being written, or not there yet
        time.sleep(0.05)
    raise AssertionError(f"not within {seconds} s: {what}")


def _hub_of(person):
    """Its hub, if the process on record is that hub: what is signalled here is never a stranger."""
    hub = person.record("hub.json")
    said = Path(f"/proc/{hub['pid']}/cmdline").read_bytes()
    return hub if b"hub_main" in said and hub["session_id"].encode() in said else None


def _live(person):
    return person.record("status.json")["state"] == "live"


@pytest.mark.skipif(not Path("/proc/self/cmdline").exists(), reason="a process is known by /proc here")
def test_a_hub_that_was_killed_is_back_with_its_session_and_loses_nothing_it_acknowledged(tmp_path):
    ann, bob = Person(tmp_path, "ann"), Person(tmp_path, "bob")
    try:
        done = ann("host", "--name", "ann", "--no-tunnel", "--keep", "--no-update-check")
        assert done.returncode == 0, done.stdout + done.stderr
        first = _until(lambda: _hub_of(ann), "the hub")
        done = bob("join", f"http://127.0.0.1:{first['port']}/#{first['invite']}", "--name", "bob", "--no-update-check")
        assert done.returncode == 0, done.stdout + done.stderr
        _until(lambda: _live(ann) and _live(bob), "both live")
        said = [f"kept-{n}" for n in range(5)]
        for text in said:
            assert bob("send", text).returncode == 0

        os.kill(first["pid"], signal.SIGKILL)               # with no word to anybody
        again = _until(lambda: (now := _hub_of(ann)) and now["pid"] != first["pid"] and now, "another hub")
        # HEARD AFTERWARDS, and not only called live: the record can still say so of the hub before.
        _until(lambda: bob("send", "after").returncode == 0, "the guest sends again")
        _until(lambda: "after" in _texts(ann), "the hub has it")
        _until(lambda: _live(ann) and _live(bob), "both live again")

        assert (again["session_id"], again["invite"], again["port"], again["no_tunnel"]) == \
            (first["session_id"], first["invite"], first["port"], True), "nobody has to join again"
        assert [t for t in _texts(ann) if t.startswith("kept-")] == said, "each once, and in order"
    finally:
        for person in (bob, ann):
            person("daemon", "stop")                        # FIRST: a listener brings back the hub that is ended
        ann("kill", "--yes")
        for person in (bob, ann):
            person("daemon", "stop")


def _texts(host):
    db = sqlite3.connect(f"file:{next(host.home.rglob('sessions/*/hub.db'))}?mode=ro", uri=True)
    try:
        return [json.loads(row[0]).get("text") for row in db.execute("SELECT payload FROM events WHERE kind='chat' ORDER BY seq")]
    finally:
        db.close()
