"""The shared proxy of a machine passes requests on to whatever hubs are registered there, whichever major either is.

One proxy serves every session of a machine and outlives an update: the 2.x one goes on running when a 3.x hub starts,
and a 3.x one finds the hub of a session that was left on 2.x. It asks nobody for a version. So a guest gets through it to
a hub of its own major, and is refused through it by the other, in the same words as without it.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from majors import Person, port, trees, until  # noqa: F401


@pytest.mark.parametrize("proxy_is,hub_is", [("2.x", "3.x"), ("3.x", "2.x")])
def test_a_guest_of_the_hubs_major_gets_in_and_one_of_the_proxys_is_refused_in_words(trees, tmp_path, proxy_is, hub_is):  # noqa: F811
    tree = {"2.x": trees.of("v2.5.0"), "3.x": trees.three()}
    alice, at = Person(tmp_path / "alice"), port()
    log = (tmp_path / "proxy.log").open("w")
    proxy = subprocess.Popen([sys.executable, "-m", "collab.proxy_main", "--port", str(at), "--no-tunnel"], cwd=alice.home,
                             env={**alice.env, "PYTHONPATH": str(tree[proxy_is] / "src")}, stdout=log, stderr=log)
    try:
        link = alice.hosts(tree[hub_is], port(), "--name", "alice")
        session = alice.status(tree[hub_is])["session_id"]
        # A HUB ATTACHES ONLY TO A PROXY THAT HAS A PUBLIC ADDRESS, and no test opens one. What it writes when it has
        # attached is written here, into its own record; the proxy goes by that.
        record = alice.home / "state" / "sessions" / session / "hub.json"
        record.write_text(json.dumps({**json.loads(record.read_text()), "tunnel": "proxy", "no_tunnel": False}))
        by_proxy = f"http://127.0.0.1:{at}/s/{session}#{link.split('#')[1]}"

        def joins(name, version):
            person = Person(tmp_path / name)
            return person, person.run(tree[version], "join", by_proxy, "--name", name, "--no-daemon")
        until(lambda: subprocess.run([sys.executable, "-c", f"import httpx; httpx.get('http://127.0.0.1:{at}/s/{session}/ext/collab/v1/health').raise_for_status()"],
                                     capture_output=True, timeout=30).returncode == 0)
        bob, done = joins("bob", hub_is)
        assert done.returncode == 0, done.stdout + done.stderr
        bob.ok(tree[hub_is], "send", "through the proxy")
        assert "through the proxy" in until(lambda: alice.run(tree[hub_is], "recv").stdout)

        _, done = joins("eve", proxy_is)
        said = done.stdout + done.stderr
        assert done.returncode == 1, said
        # Through a proxy nobody signs which version the hub runs: it is said as the word of whoever answers, and no way back is named on it.
        assert ("requires a newer Collab protocol (3)" if hub_is == "3.x" else
                "whoever answers there says that this session is hosted with Collab 2.x; this machine runs Collab 3.x") in said
        assert hub_is == "3.x" or not any(way in said for way in ("collab-a2a<", "git checkout", "goes back to")), said
        assert "no invite or bearer was submitted" in said
        assert "eve" not in json.dumps(json.loads(alice.ok(tree[hub_is], "who", "--json")))
        assert proxy.poll() is None
    finally:
        alice.over(tree[hub_is])
        proxy.terminate()
        proxy.wait(20)
        log.close()
