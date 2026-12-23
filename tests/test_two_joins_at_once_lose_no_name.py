"""Two `collab join` in one home at the same moment, whole: each spent the token that the other had been given. In 2.4.3 one
pair of ten ended with both «ok», a token on disk that the hub refused, and the name lost (review R30-3)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from collab.client.daemon_files import effective_state
from test_a_saved_token_is_not_sent_to_another_sessions_hub_on_the_old_port import Person

PAIRS = 3                                               # a hub lets ten joins a minute in


@pytest.mark.parametrize("first_time", [False, True], ids=["a member that comes back", "a new home"])
def test_of_two_joins_at_once_the_member_is_in_and_hears(tmp_path, first_time):
    alice, bobs = Person(tmp_path, "alice"), []
    try:
        assert alice("host", "--no-daemon", "--no-update-check", "--no-tunnel", "--keep", "--name", "alice").returncode == 0
        record = alice.record("hub.json")
        base = f"http://127.0.0.1:{record['port']}"
        for n in range(PAIRS):
            name = f"bob{n}"
            bobs.append(bob := Person(tmp_path, name))
            args = "join", f"{base}/#{record['invite']}", "--name", name, "--no-update-check"
            if not first_time:
                done = bob(*args, "--no-daemon")
                assert done.returncode == 0, done.stdout + done.stderr
            with ThreadPoolExecutor(2) as pool:
                done = list(pool.map(lambda _: bob(*args), range(2)))
            said = "\n".join(d.stdout + d.stderr for d in done)
            assert 0 in {d.returncode for d in done} and "Traceback" not in said, said[-1500:]
            who = httpx.get(base + "/ext/collab/v1/participants", headers=_as(bob.record("profile.json")["token"]), timeout=10)
            assert who.status_code != 401, said[-1500:]
            assert effective_state(bob.record("status.json"), running=True) == "live", said[-1500:]
            roster = httpx.get(base + "/ext/collab/v1/participants", headers=_as(record["host_token"]), timeout=10).json()["participants"]
            assert [p["connected"] for p in roster if p["name"] == name] == [True], said[-1500:]
    finally:
        for bob in bobs:
            bob("daemon", "stop")
        alice("kill")


def _as(token):
    from collab.compatibility import request_headers
    return request_headers(token)
