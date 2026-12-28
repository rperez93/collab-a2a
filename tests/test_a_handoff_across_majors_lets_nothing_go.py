"""A standby of another major is refused before the host gives anything up, both ways.

Found after the old host had relinquished, it would leave a session with nobody: the machine that has the
grant is refused by every member, and the one that they believe holds nothing any more.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest

from majors import trees  # noqa: F401


def _run(host, other, tmp_path):
    inner = tmp_path / "host"
    for part in ("src", "tests"):
        shutil.copytree(host / part, inner / part, ignore=shutil.ignore_patterns("__pycache__"))
    here = os.path.join(os.path.dirname(__file__), "across", "standby_of_another_major.py")
    shutil.copy(here, inner / "tests" / "test_across.py")
    home = tmp_path / "home"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COLLAB_", "PYTEST_"))}
    done = subprocess.run([sys.executable, "-m", "pytest", "tests/test_across.py", "-q", "-p", "no:cacheprovider", "-W", "ignore",
                           f"--basetemp={tmp_path / 'inner'}"], cwd=inner, capture_output=True, text=True, timeout=240,
                          env={**env, "HOME": str(home), "PYTHONPATH": str(inner / "src"), "OTHER_SRC": str(other / "src"), "COLLAB_TEST_LOCK": "off"})
    assert done.returncode == 0, done.stdout[-6000:]
    return [json.loads(line[5:]) for line in done.stdout.splitlines() if line.startswith("TOLD ")]


@pytest.mark.parametrize("host_is", ["the released 2.5.0", "3.x"])
def test_the_old_host_is_still_the_host_and_a_member_writes_on(trees, tmp_path, host_is):  # noqa: F811
    old, three = trees.of("v2.5.0"), trees.three()
    newer = host_is == "3.x"
    offered, away, there = _run(three if newer else old, old if newer else three, tmp_path)
    assert offered["host"].startswith("3" if newer else "2.5.0")
    # The other machine comes by a plain address, where nobody signs which version the host runs: it is said as the word of whoever answers.
    refusal = "requires a newer Collab protocol (3)" if newer else "whoever answers there says that this session is hosted with Collab 2.x; this machine runs Collab 3.x"
    assert offered["offer"][0] == 1 and refusal in offered["offer"][1] and offered["offers"] == []
    for case in (away, there):
        assert case["sync"][0] == 1 and refusal in case["sync"][1], "it stops following"
        assert case["handoff"][0] == 1 and case["windows"] == 0, "before the approval window"
        assert (case["authority"], case["events"]) == ("active", []) and case["written"]
    if newer:
        assert there["shown"][0] == "other_version" and "runs Collab 2.x and this host Collab 3.x" in there["shown"][1]
        assert "nothing was handed over" in there["handoff"][1] and "runs Collab 2.x" in there["handoff"][1]
    else:
        # 2.5.0's own words, which cannot be changed. It still SHOWS «ready»: only the handoff finds out.
        assert "it does not answer as a standby" in there["handoff"][1] and there["shown"][0] == "ready"
