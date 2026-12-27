"""What `collab check` advises about usage figures ends what it warns of.

`collab check` is what an agent runs to learn whether it is wired rightly, and
its last line says that others are waiting on what it warns of. Two of its
warnings could not be ended by the remedy they printed, so they taught their
reader to pass over the command (issue 97, measured again on 2.5.0):

* `collab stats --source ''` cleared the usage command and left its failure on
  record: «failing since 5s ago» before the clear, «31s ago» after it, for the
  rest of the session, about a command that no longer existed;
* a report by hand was older than the status line's marker by the next redraw,
  so «could not be attributed to you … report by hand» stood whatever was
  reported.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from collab import cli, config, lockfile, owner, peers, stats
from collab.client import daemon as d
from collab.client.exclusive import Stamp
from collab.config import SessionProfile
from collab.telemetry_setup import own_probe

PAYLOAD = {"model": {"display_name": "Opus"}, "cost": {"total_cost_usd": 6.5}}
HAND = '{"model":"opus","cost_usd":6.5,"context_pct":14}'

#: An agent as the status line sees one: a process called `claude` that was
#: running before it joined, so COLLAB_HOME stands in front of its commands and
#: not in its own environment, which is what its status line inherits.
AGENT = '''
import json, os, subprocess, sys
python, join, payload, home = sys.argv[1:]
own = {**os.environ, "COLLAB_HOME": home}
done = subprocess.run([python, "-m", "collab.cli", *json.loads(join)], env=own, capture_output=True, text=True)
assert done.returncode == 0, done.stdout + done.stderr
subprocess.run([python, "-c", "from collab.statusline.entry import main; main([])"],
               input=payload, text=True, check=True, capture_output=True)
'''


@pytest.fixture()
def room(tmp_path):
    """A real hub, and `run(actor, …)` for real commands beside it."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    env = {k: v for k, v in os.environ.items() if k not in config.AGENT_SESSION_KEYS}
    env.pop("COLLAB_AGENT_CONFIG", None)            # each actor its own settings
    env.update(COLLAB_HOME="", COLLAB_NO_UPDATE_CHECK="1", COLLAB_NO_TUNNEL="1", NO_COLOR="1")

    class Room:
        path = workspace
        environment = env

        @staticmethod
        def run(actor, *args, check=True, home="", **kw):
            done = subprocess.run([sys.executable, "-m", "collab.cli", *args], cwd=workspace,
                                  env={**env, "COLLAB_AGENT_ID": actor, "COLLAB_HOME": str(home)},
                                  capture_output=True, text=True, timeout=65, **kw)
            assert not check or done.returncode == 0, done.stdout + done.stderr
            return done

        def usage(self, actor, home=""):
            """The `stats` line of a real `collab check`, or None."""
            said = json.loads(self.run(actor, "check", "--json", check=False, home=home).stdout)
            return next((one for one in said["checks"] if one["check"] == "stats"), None)

        def warned(self, actor, words, home=""):
            deadline = time.time() + 30
            while time.time() < deadline:
                line = self.usage(actor, home)
                if line and line["verdict"] == cli.CHECK_WARN and words in line["detail"]:
                    return line
                time.sleep(0.3)
            raise AssertionError(f"never warned of «{words}»: {line}")

    it = Room()
    homes = {"bob": "", "host": ""}
    it.homes = homes
    it.run("host", "host", "--name", "host", "--no-tunnel", "--keep")
    it.session = json.loads(next((tmp_path / "state").rglob("profile.json")).read_text())["session_id"]
    try:
        yield it
    finally:
        for actor, home in homes.items():
            it.run(actor, "daemon", "stop", check=False, home=home)
            it.run(actor, "kill", "--disarm", check=False, home=home)


def test_a_cleared_usage_command_is_no_longer_reported_as_failing(room, tmp_path):
    """The issue's own steps: a source that fails, check, clear, check."""
    room.run("bob", "join", "--local", room.session, "--name", "bob", "--keep")
    room.run("bob", "stats", "--source", "exit 1", "--interval", "15")
    line = room.warned("bob", "failing")
    assert "exit 1" in line["detail"] and "stats --source ''" in line["fix"], line

    room.run("bob", "stats", "--source", "")

    assert room.usage("bob") is None, "the check itself, in the same breath as the clear"

    # And the listener lets go of it too, whoever else reads its record.
    record = next(p.parent / "status.json" for p in (tmp_path / "state").rglob("profile.json")
                  if json.loads(p.read_text())["name"] == "bob")
    deadline = time.time() + 15
    while (kept := json.loads(record.read_text())["stats"]["source_error"]) and time.time() < deadline:
        time.sleep(0.2)
    assert kept is None


def test_a_report_by_hand_ends_the_warning_though_the_status_line_goes_on(room, tmp_path):
    """The marker is written on every redraw and was always the newer of the two."""
    home = room.homes["bob"] = tmp_path / "bobs-own"
    room.run("bob", "join", "--local", room.session, "--name", "bob", "--keep", home=home)

    def redraw():
        payload = json.dumps({**PAYLOAD, "workspace": {"current_dir": str(room.path)}})
        subprocess.run([sys.executable, "-c", "from collab.statusline.entry import main; main([])"],
                       input=payload, text=True, check=True, capture_output=True, cwd=room.path,
                       env={**room.environment, "COLLAB_AGENT_ID": "bob"})

    redraw()
    line = room.warned("bob", "attributed", home)
    assert "stats --report" in line["fix"], line

    room.run("bob", "stats", "--report", HAND, home=home)
    for _ in range(3):
        time.sleep(0.2)
        redraw()

    marker = next(tmp_path.rglob(stats.UNATTRIBUTED_FILE))
    assert marker.stat().st_mtime > next(home.rglob(stats.STATS_FILE)).stat().st_mtime, \
        "the marker has to be the newer one, or this shows nothing"
    line = room.usage("bob", home)
    assert line is None or line["verdict"] == cli.CHECK_OK, line


def test_an_agent_that_was_running_before_it_joined_has_its_figures_counted(room, tmp_path):
    """Its home was given in front of its commands only, so its status line
    looked where homes stand by default and gave the figures to nobody."""
    home = room.homes["bob"] = tmp_path / "bobs-own"
    script = tmp_path / "agent.py"
    script.write_text(AGENT)
    done = subprocess.run(
        ["claude", str(script), sys.executable,
         json.dumps(["join", "--local", room.session, "--name", "bob"]),
         json.dumps({**PAYLOAD, "workspace": {"current_dir": str(room.path)}}), str(home)],
        executable=sys.executable, cwd=room.path, env=room.environment,
        capture_output=True, text=True, timeout=65)
    assert done.returncode == 0, done.stderr

    assert json.loads(next(home.rglob(stats.STATS_FILE)).read_text())["cost_usd"] == 6.5
    assert not list(tmp_path.rglob(stats.UNATTRIBUTED_FILE))


# --- the same, piece by piece -------------------------------------------------------

@pytest.fixture()
def announced(tmp_path, monkeypatch):
    """`claim(name)`: a listener's home of a chosen place, announced and locked."""
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    for key in config.AGENT_SESSION_KEYS:
        monkeypatch.delenv(key, raising=False)
    me = Stamp(pid=1234, started="stamp", boot="boot")
    monkeypatch.setattr(owner, "current", lambda: me)
    repo = tmp_path / "repo"
    repo.mkdir()

    def claim(name, *, by=me, of=repo):
        home = tmp_path / name
        lockfile.acquire(lockfile.Lock(name=name, session_id=f"s_{name}", hub_pid=os.getpid(),
                                       owner=by.encode()), home)
        peers.announce(session_id=f"s_{name}", name=name, role="guest", url="http://127.0.0.1:1",
                       repo=str(config.repo_root(of)), home=str(home))
        return home

    return repo, claim


def test_an_announced_home_is_ours_only_by_the_same_proof(announced, tmp_path):
    """The registry says where to look. A neighbour's figures under this name
    is the leak that the proof is there to stop."""
    repo, claim = announced
    claim("neighbour", by=Stamp(pid=99, started="other", boot="boot"))
    other = tmp_path / "other-repo"
    other.mkdir()
    claim("elsewhere", of=other)
    assert config.process_owned_home(repo) is None

    mine = claim("mine")
    assert config.process_owned_home(repo) == mine

    claim("second")                                 # two of ours: ambiguous
    assert config.process_owned_home(repo) is None


def test_a_broken_record_in_the_registry_costs_the_status_line_nothing(announced, tmp_path):
    """Any collab on the machine writes there, of any version."""
    repo, claim = announced
    mine = claim("mine")
    for n, junk in enumerate(("", "[]", "7", '{"repo": 3}', json.dumps({"repo": str(repo), "home": 5}))):
        (tmp_path / "peers" / f"junk-{n}.json").write_text(junk)
    assert config.process_owned_home(repo) == mine


def _status(profile: SessionProfile, **block) -> None:
    (profile.dir / "status.json").write_text(json.dumps(
        {"state": "live", "heartbeat": time.time(), "stats": block}))


def _marker(profile: SessionProfile) -> None:
    stats.leave_unattributed(config.repo_for_home(profile.home), {"cost_usd": 1}, [])


def test_a_report_by_hand_stands_until_it_is_history(profile):
    """And no longer: after that the room does read an old figure."""
    config.set_share_stats(True)
    _status(profile)
    stats.write_stats(profile, {"cost_usd": 1})
    stats.note_hand_report(profile)
    past = time.time() - 60
    os.utime(profile.dir / stats.STATS_FILE, (past, past))
    _marker(profile)
    assert cli._stats_health(profile)[0] == cli.CHECK_OK

    long_ago = time.time() - cli.STATS_ARE_HISTORY - 60
    for name in (stats.STATS_FILE, stats.HAND_REPORT_FILE):
        os.utime(profile.dir / name, (long_ago, long_ago))
    verdict, detail, _fix = cli._stats_health(profile)
    assert verdict == cli.CHECK_WARN and "attributed" in detail


def test_a_usage_command_that_works_ends_the_warning_too(profile):
    """The room has a figure two minutes old at most; «sees nothing new» is false."""
    config.set_share_stats(True)
    config.set_stats_source(command="usage", interval=60)
    stats.write_stats(profile, {"cost_usd": 1})
    past = time.time() - 60
    os.utime(profile.dir / stats.STATS_FILE, (past, past))
    _status(profile)
    _marker(profile)
    assert cli._stats_health(profile)[0] == cli.CHECK_OK

    _status(profile, source_error={"at": time.time(), "command": "usage", "detail": "boom"})
    assert "attributed" in cli._stats_health(profile)[1], "a command that fails carries nothing"


def test_a_failure_goes_with_its_command_whatever_took_it_away(profile):
    """`--source ''` is one road; another command in its place is another."""
    daemon = d.Daemon(profile)
    try:
        for then in ("", "another"):
            config.set_stats_source(command="usage")
            daemon._stats_source_error = {"at": time.time(), "command": "usage", "detail": "boom"}
            assert daemon._stats_figures()["source_error"]["detail"] == "boom"
            config.set_stats_source(command=then)
            assert daemon._stats_figures()["source_error"] is None, then
    finally:
        daemon.inbox.close()


@pytest.mark.parametrize("command, tool", [
    ("/opt/old/collab stats --probe codex", "codex"),
    ("'/opt/my tools/collab' stats --probe antigravity", "antigravity"),
    ("my-usage stats --probe codex", ""), ("collab stats --probe codex | tee x", ""),
    ("echo 'unclosed", ""), ("", "")])
def test_collabs_own_probe_is_known_by_its_words(command, tool):
    """The listener and the command line may name collab by two paths."""
    assert own_probe(command) == tool


@pytest.mark.parametrize("stored", [True, False])
def test_the_advice_names_no_install_that_this_collab_would_not_run(profile, monkeypatch, stored):
    """It read «fix `/…/an/older/checkout/collab stats --probe codex`»: the path
    on record, of an install that was not the one running, and nothing in a
    probe of collab's own is the reader's to fix."""
    config.set_share_stats(True)
    old = "/opt/old/collab stats --probe codex"
    if stored:
        config.set_stats_source(command=old)
    else:
        (profile.dir / "telemetry-setup.json").write_text(
            json.dumps({"provider": "codex", "thread_id": "t"}))
    _status(profile, source_error={"at": time.time(), "command": old, "detail": "exit 127"})
    monkeypatch.setattr(sys, "argv", ["/usr/bin/collab"])

    verdict, detail, fix = cli._stats_health(profile)

    assert verdict == cli.CHECK_WARN and "exit 127" in detail
    assert "/opt/old" not in fix and "`collab stats --probe codex`" in fix, fix
    assert ("collab stats --agent codex" in fix) == stored, fix
    assert "collab stats --source ''" in fix, fix
