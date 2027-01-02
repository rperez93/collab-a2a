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

import argparse
import asyncio
import contextlib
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
from collab.statusline import render as r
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
    (tmp_path / "person").mkdir()
    env = {k: v for k, v in os.environ.items() if k not in config.AGENT_SESSION_KEYS}
    env.pop("COLLAB_AGENT_CONFIG", None)            # each actor its own settings
    env.update(HOME=str(tmp_path / "person"), COLLAB_HOME="", COLLAB_NO_UPDATE_CHECK="1", COLLAB_NO_TUNNEL="1", NO_COLOR="1")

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


def test_a_command_that_fails_is_warned_of_in_a_shell_that_does_not_know_it(room):
    """Set for one KIND of agent, it is known to the listener, which has the kind, and not to a person's terminal, which
    has none: there `collab check` said nothing at all of a command that was failing at that moment."""
    room.environment["COLLAB_AGENT_KIND"] = "claude-code"
    room.run("bob", "join", "--local", room.session, "--name", "bob", "--keep")
    room.run("bob", "config", "stats_command", "exit 1", "--kind", "claude-code")
    assert "exit 1" in room.warned("bob", "failing")["fix"]
    room.environment["COLLAB_AGENT_KIND"] = ""
    line = room.usage("bob")
    assert line and "failing" in line["detail"] and "fix `exit 1` so" in line["fix"], line
    # AND A KIND WITH A COMMAND OF ITS OWN is no better placed to say that the listener's is over.
    room.environment["COLLAB_AGENT_KIND"] = "gemini"
    room.run("bob", "config", "stats_command", "exit 2", "--kind", "gemini")
    assert "fix `exit 1` so" in room.usage("bob")["fix"]
    # The remedy printed there ends it there, too.
    room.environment["COLLAB_AGENT_KIND"] = ""
    room.run("bob", "stats", "--source", "")
    assert room.usage("bob") is None


# --- the same, piece by piece -------------------------------------------------------

@pytest.fixture()
def announced(tmp_path, monkeypatch):
    """`claim(name)`: a listener's home of a chosen place, announced and locked."""
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    for key in config.AGENT_SESSION_KEYS:
        monkeypatch.delenv(key, raising=False)
    me = Stamp(pid=1234, started="stamp", boot="boot")
    monkeypatch.setattr(owner, "current", lambda **_: me)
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


@pytest.mark.filterwarnings("error::pytest.PytestUnhandledThreadExceptionWarning")     # a traceback into somebody's prompt
def test_a_broken_record_in_the_registry_costs_the_status_line_nothing(announced, tmp_path):
    """Any collab on the machine writes there, of any version, and names a folder that anything may be in. EACH ALONE,
    since one took the figures from every agent in the repository that is found this way: the first four of the last
    six ended the line in a traceback, or left nothing to say why."""
    repo, claim = announced
    mine = claim("mine")
    record = tmp_path / "peers" / "a-junk.json"

    def names(folder, lock=None):
        if lock is not None:
            (tmp_path / folder).mkdir(exist_ok=True)
            (tmp_path / folder / "agent.lock").write_text(lock)
        return json.dumps({"repo": str(repo), "home": str(tmp_path / folder)})
    whole = json.loads((mine / "agent.lock").read_text())
    for junk in ("", "[]", "7", '{"repo": 3}', names("a").replace(str(tmp_path / "a"), "a\\u0000x"), names("b", "[]"),
                 names("c", json.dumps({**whole, "owner": 7, "listener": 7, "hub": 7})), "[" * 200_000,
                 json.dumps({"repo": str(repo), "home": 5}), names("nowhere")):
        record.write_text(junk)
        assert config.process_owned_home(repo) == mine, junk[:80]
        r.stash_agent_stats(json.dumps(PAYLOAD), repo)         # raises nothing


@pytest.mark.parametrize("payload", [PAYLOAD, {**PAYLOAD, "product": "antigravity", "conversation_id": "c_1"}], ids=["claude", "antigravity"])
def test_a_process_that_does_not_answer_costs_the_line_and_no_traceback(announced, monkeypatch, capsys, payload):
    """Who runs a command is asked of the processes above it, each for a second at the most, and one that is silent is «not known». A
    command stops there with words; the status line ended in a traceback, before the guard that swallows everything else began."""
    from collab.process_reads import Unread
    repo, claim = announced
    mine = claim("mine")

    def silent(*, or_raise=False):
        if or_raise:
            raise Unread(4242)
        return None
    monkeypatch.setattr(owner, "current", silent)
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "")
    monkeypatch.setattr(r, "_read_stdin_if_ready", lambda: json.dumps({**payload, "workspace": {"current_dir": str(repo)}}))
    assert r.main([]) == 0
    assert "Traceback" not in "".join(capsys.readouterr()) and not [*mine.rglob(stats.STATS_FILE), *mine.rglob(stats.UNATTRIBUTED_FILE)], "and nobody was given the figures"


def test_a_home_with_two_records_is_one_home(announced, tmp_path):
    """A listener that was started again leaves the record of the one before it. Counted twice the home was «ambiguous»,
    and its figures went to nobody."""
    repo, claim = announced
    mine = claim("mine")
    [record] = (tmp_path / "peers").glob("s_mine-*.json")
    record.with_name("s_mine-1.json").write_text(record.read_text())
    (tmp_path / "by-another-name").symlink_to(mine)
    record.with_name("s_mine-2.json").write_text(record.read_text().replace(str(mine), str(tmp_path / "by-another-name")))
    assert config.process_owned_home(repo) == mine


def test_an_agent_with_a_home_of_its_own_and_one_by_hand_is_still_the_first(announced):
    """Asked together the two were ambiguous, where the first alone had been found before the registry was asked."""
    repo, claim = announced
    first = config.workspace_home(repo) / "agents" / "k" / ".collab"
    lockfile.acquire(lockfile.Lock(name="first", session_id="s_1", hub_pid=os.getpid(), owner=owner.current().encode()), first)
    claim("second")
    assert config.process_owned_home(repo) == first


def test_a_home_that_never_answers_costs_a_redraw_a_moment_and_not_its_line(announced, tmp_path):
    """A FIFO, for the home on a mount that died: it held each redraw until the watchdog ended it at 5 s, nothing drawn.
    MEASURED at a load of 35 on 14 processors: 0.16 s for one such home, 0.31 for two, 0.51 for ten (and then ours was not
    reached: the marker says so); 0.01 s with none. A whole redraw with one: 0.40 s, and 0.25 without. The bounds below are
    wide, for a machine that is busy."""
    repo, claim = announced
    mine = claim("mine")
    held = []

    def stuck(n):
        (tmp_path / f"dead-{n}").mkdir()
        os.mkfifo(tmp_path / f"dead-{n}" / "agent.lock")
        held.append(tmp_path / f"dead-{n}" / "agent.lock")
        (tmp_path / "peers" / f"a-dead-{n}.json").write_text(json.dumps({"repo": str(repo), "home": str(tmp_path / f"dead-{n}")}))

    def asked():
        began = time.monotonic()
        found = config.process_owned_home(repo)
        return found, time.monotonic() - began
    try:
        stuck(0)
        found, took = asked()
        assert found == mine, "asked after the one that does not answer, and found all the same"
        assert config.HOME_ANSWERS_IN <= took < 1.5, took
        os.mkfifo(tmp_path / "peers" / "a-record.json")
        held.append(tmp_path / "peers" / "a-record.json")
        assert asked()[0] == mine
        for n in range(1, 10):
            stuck(n)
        _found, took = asked()
        assert took < 2.5, took                 # two rounds, of the records and of the homes, each with its end
    finally:
        for fifo in held:                       # let whoever waits there go
            with contextlib.suppress(OSError):
                while True:
                    os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
                    time.sleep(0.02)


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

    # A MARK FROM THE FUTURE, left by a clock that was set back, does not hold until that time comes round again.
    ahead = time.time() + 86400
    os.utime(profile.dir / stats.HAND_REPORT_FILE, (ahead, ahead))
    assert cli._stats_health(profile)[0] == cli.CHECK_WARN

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

    _status(profile)                            # nor one that has not run for longer than two of its turns
    long_ago = time.time() - 2 * 60 - 60
    os.utime(profile.dir / stats.STATS_FILE, (long_ago, long_ago))
    assert "attributed" in cli._stats_health(profile)[1]


@pytest.mark.parametrize("said, stored, counts", [
    ('{"subagents":{"active":1,"total":2}}', True, False), ('{"model":null}', True, False),
    ('{"cost_usd":1}', True, True), ('{"quotas":{"five_hour":{"used_pct":7}}}', True, True), ('{"cost_usd":1}', False, False)])
def test_only_a_report_of_its_usage_that_was_stored_stands_for_it(profile, monkeypatch, said, stored, counts):
    """An agent that reported its children every half hour never saw the warning, and the room no cost, context or quota."""
    config.set_share_stats(False)               # nothing is sent, and nobody has to be there
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: profile)
    if not stored:
        monkeypatch.setattr(stats, "write_stats", lambda *a: False)
    cli.cmd_stats(argparse.Namespace(report=said, source=None, interval=None, share=None, json=False, session=None))
    assert (stats.hand_report_age(profile) is not None) == counts


def test_a_command_is_failing_since_the_first_of_its_failures(profile):
    """The time was taken anew at each: a command that had been broken for hours read «failing since 40s ago»."""
    config.set_share_stats(True)
    daemon = d.Daemon(profile)

    def ran(command):
        config.set_stats_source(command=command)
        daemon._stats_ran_at = 0.0
        asyncio.run(daemon._refresh_stats_from_command())
        return daemon._stats_source_error
    try:
        ran("exit 1")["at"] -= 7200
        first = daemon._stats_source_error["at"]
        assert ran("exit 1")["at"] == first
        daemon.write_status()
        assert "failing since 2h" in cli._stats_health(profile)[1]
        assert ran("exit 2")["at"] > first, "another command, and its own first time"
        assert ran("""echo '{"cost_usd":1}'""") is None
        assert ran("exit 2")["at"] > first + 7000, "it had worked in between"
    finally:
        daemon.inbox.close()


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
