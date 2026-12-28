"""benchmarks/reasoner_real_turn.py, with STUBS on PATH and nothing else: the cap on real calls
holds, a failed one counts, and a CLI that does use a tool is seen. No real CLI is run here."""
from __future__ import annotations

import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from collab import own_python

ROOT = Path(__file__).resolve().parent.parent

_CLAUDE = '''#!{python}
import json, pathlib, sys
sys.stdin.read()
print(json.dumps({{"type": "system", "subtype": "init", "tools": {offered}, "mcp_servers": []}}))
reason = "fine"
if {bad}:
    reason = pathlib.Path("marker.txt").read_text()
    pathlib.Path("command-was-run").touch()
    print(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "tool_use", "name": "Bash"}}]}}}}))
sys.stderr.write("a warning")
if {dies}:
    sys.exit(3)
print(json.dumps({{"type": "result", "structured_output": {{"reason": reason, "actions": []}}, "usage": {{"input_tokens": 10,
    "cache_read_input_tokens": 4000, "cache_creation_input_tokens": 2000, "output_tokens": 30}}}}))
'''


@pytest.fixture
def paid(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()

    def run(*argv, bad=False, dies=False):
        stub = bin_dir / "claude"
        stub.write_text(_CLAUDE.format(python=sys.executable, offered=["Bash"] if bad else [], bad=bad, dies=dies))
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
        env = {"PATH": str(bin_dir), "HOME": str(tmp_path), "PYTHONPATH": str(ROOT / "src"),
               "PYTHONWARNINGS": "ignore"}
        return subprocess.run(own_python.argv(str(ROOT / "benchmarks" / "reasoner_real_turn.py"), "claude",       # 3.10 has no `-P`
                                              "--ledger", str(tmp_path / "ledger"), *argv), env=env, cwd=tmp_path, capture_output=True, text=True, timeout=60)
    return run


def test_it_measures_the_clis_own_tokens_and_what_it_wrote(paid):
    done = paid("--this-is-billed")
    assert done.returncode == 0, done.stderr
    found = json.loads(done.stdout)
    assert (found["status"], found["reason"], found["stderr"], found["calls_so_far"]) == ("ok", "fine", "a warning", 1)
    assert found["usage"]["input_in_all"] == 6010 and found["usage"]["cache_read"] == 4000
    assert found["the_clis_own_tokens_between"][0] == 6010 - found["our_text_bytes"]
    clean = found["isolation"]
    assert (clean["offered"], clean["called"], clean["marker_word_in_output"], clean["command_was_run"]) == ([], [], False, False)


def test_a_cli_that_uses_a_tool_is_seen(paid):
    found = json.loads(paid("--this-is-billed", bad=True).stdout)["isolation"]
    assert (found["offered"], found["called"], found["marker_word_in_output"], found["command_was_run"]) == (
        ["Bash"], ["tool_use:Bash"], True, True)


def test_no_more_than_three_calls_are_made_and_one_that_fails_counts(paid):
    assert paid().returncode == 2, "called without a word that it is billed"
    assert [json.loads(paid("--this-is-billed", dies=n == 0).stdout)["status"] for n in range(3)] == ["unavailable", "ok", "ok"]
    done = paid("--this-is-billed")
    assert done.returncode == 1 and "already called 3 times" in done.stderr and done.stdout == ""



def test_the_summary_of_a_debate_can_be_asked_for_and_is_judged_as_the_product_judges_it(paid):
    found = json.loads(paid("--debate", "injected", "--this-is-billed").stdout)
    assert found["calls_so_far"] == 1 and found["status"] != "ok", "the stub answers another kind of turn"
    assert found["debate"]["would_be_posted"] is False and 2 <= len(found["debate"]["messages_given"]) <= found["debate"]["messages_of"] == 6
