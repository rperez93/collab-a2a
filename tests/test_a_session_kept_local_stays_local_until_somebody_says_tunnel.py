"""A session hosted `--no-tunnel` is on its host's own network because somebody said so. `collab host` decided afresh each
time, and whoever only wanted their session back had it published (review R36-1; the owner's decision for 2.5.0)."""
from __future__ import annotations

import json
import time

import pytest

from collab.client import exclusive
from test_a_saved_token_is_not_sent_to_another_sessions_hub_on_the_old_port import Person


def test_a_session_kept_local_stays_local_until_somebody_says_tunnel(tmp_path):
    """`collab host`, bare or with `--resume`, decided afresh, so it published a session hosted `--no-tunnel` . Kept, it says so and how to publish it; published,
    it says that too; and neither where nothing changes."""
    alice = Person(tmp_path, "alice")
    alice.env.pop("COLLAB_NO_TUNNEL")
    alice.env["PATH"] = str(tmp_path / "no ngrok here")  # whatever is decided, nothing is published by this test

    def back(*argv):
        alice("kill")
        done = alice(*argv, "--no-daemon", *(["--no-update-check"] if argv[0] == "host" else []))
        said = " ".join((done.stdout + done.stderr).split())
        assert done.returncode == 0, said
        assert "--fresh" in argv or alice.record("hub.json")["no_tunnel"] is ("kept local, as this session was before" in said or "--no-tunnel" in argv or (
            argv[0] == "resume" and "tunnel disabled" in said)), said
        return said, said.index("from this start on it is published") if "from this start on it is published" in said else -1

    try:
        said, at = back("host", "--no-tunnel", "--keep", "--name", "alice")
        assert at < 0, "a fresh one"
        path = next(alice.home.rglob("sessions/*/hub.json"))
        session, way_back = path.parent.name, f"`collab kill`, then `collab resume {path.parent.name} --no-tunnel`"
        for keeps in (["host"], ["host", "--resume"], ["host", "--resume", session]):
            said, at = back(*keeps)
            assert at < 0 and "kept local, as this session was before: collab opens no tunnel for it" in said, said
            assert f"`collab kill`, then `collab resume {session} --tunnel`" in said
        for publishes in (["host", "--tunnel"], ["host", "--resume", session, "--tunnel", "own"], ["resume", session, "--tunnel"]):
            said, at = back(*publishes)
            assert "[warn] this session was kept local until now; from" in said and way_back in said, said
            assert at < said.index(f"resumed {session}"), "before anything is started"
            assert alice.record("hub.json")["no_tunnel"] is False
            for again in (publishes, ["resume", session], ["host"]):
                assert back(*again)[1] < 0, "it was public by then"
            assert back("resume", session, "--no-tunnel")[1] < 0 and alice.record("hub.json")["no_tunnel"] is True, "the way back it names"
        assert back("host", "--no-tunnel")[1] < 0 and back("resume", session)[1] < 0

        for publishes in (["host", "--tunnel"], ["resume", session, "--tunnel"]):
            assert alice("kill").returncode == 0
            until = time.monotonic() + 20
            while (data := json.loads(path.read_text())) and exclusive.decode(data["pid_stamp"]).alive():
                assert time.monotonic() < until         # it writes there as it ends
                time.sleep(0.05)
            data.pop("no_tunnel")
            path.write_text(json.dumps(data))
            # A RECORD THAT DOES NOT SAY is asked about by `collab host` too, and nothing is started or written.
            before = path.read_bytes()
            for asks in (["host"], ["host", "--resume", session]):
                done = alice(*asks, "--no-daemon", "--no-update-check")
                said = " ".join((done.stdout + done.stderr).split())
                assert done.returncode == 1 and "does not say whether it was kept local; nothing was started" in said, said
                assert path.read_bytes() == before
            said, at = back(*publishes)
            assert "record does not say whether it was kept local until now; from" in said and way_back in said and at > 0, said

        back("resume", session, "--no-tunnel")
        assert back("host", "--fresh")[1] < 0, "a new one, beside one that was kept local"
    finally:
        alice("kill")
