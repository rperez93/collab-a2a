"""L1.5: only the station starts an agent CLI for a team slot.

STRUCTURALLY: no module in the package other than `client/station.py` both
resolves a launch profile (the setting that says which program a slot runs)
and starts a process. A second path would be a second set of checks to keep
in step — and the first one to drift is a peer's request reaching a CLI
without the journal, the locality check or the profile's own rules.

BEHAVIOURALLY, on a private tmux server with a fake agent CLI: the station
opens exactly one marked pane for a slot, the pane runs the command from this
machine's settings under the environment the station built (and nothing
inherited), the participant's daemon is armed with the existing tmux wake
recipe aimed at exactly that pane and process, a second launch of a running
slot creates nothing, and stopping the station closes only what it opened.
"""
from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from collab import orchestration_schema as schema
from collab import runtime_settings
from collab.client import station as station_mod
from collab.config import SessionProfile

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "collab"
SPAWNS = ("subprocess", "Popen", "os.exec", "os.spawn", "os.posix_spawn", "respawn-pane",
          "new-window", "create_subprocess_exec", "create_subprocess_shell")
#: `DEFAULT_PROGRAMS[...]` READ is resolution (a kind to a program); its keys
#: used as argparse choices (cli.py) are only the list of kinds.
PROFILE_NAMES = ("profile_for", "launch_profiles", "DEFAULT_PROGRAMS[]")


def _settled(station, reply):
    """Follow an asynchronous launch through `status` until it leaves flight."""
    deadline = time.monotonic() + 20
    while reply["state"] in ("reserved", "started") and time.monotonic() < deadline:
        time.sleep(0.05)
        reply = station.handle({"op": "status", "op_id": reply["op_id"]})
    return reply


def _names_used(source: str) -> set[str]:
    """Identifiers and attribute names actually referenced — not docstrings."""
    tree = ast.parse(source)
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
            if isinstance(node.value, ast.Name):
                found.add(f"{node.value.id}.{node.attr}")
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            found.update(alias.name.split(".")[0] for alias in node.names)
            if isinstance(node, ast.ImportFrom) and node.module:
                found.add(node.module.split(".")[-1])
        elif isinstance(node, ast.Subscript):
            target = node.value
            named = target.id if isinstance(target, ast.Name) else getattr(target, "attr", "")
            if named == "DEFAULT_PROGRAMS":
                found.add("DEFAULT_PROGRAMS[]")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and len(node.value) < 40:
            found.add(node.value)
    return found


def test_no_module_but_the_station_resolves_a_launch_profile_and_starts_a_process():
    """`team_settings` defines the profiles and starts nothing; the launcher's
    preview reads them and starts nothing; the station alone does both."""
    offenders = []
    for path in sorted(PACKAGE.rglob("*.py")):
        relative = path.relative_to(PACKAGE).as_posix()
        if relative in ("client/station.py", "team_settings.py", "runtime_settings.py"):
            continue
        used = _names_used(path.read_text(encoding="utf-8"))
        if any(name in used for name in PROFILE_NAMES) and any(
                spawn in used or spawn.split(".")[-1] in used for spawn in SPAWNS):
            offenders.append(relative)
    assert offenders == [], f"modules that resolve a launch profile and start processes: {offenders}"


def test_the_station_module_is_where_the_launch_lives():
    """The guard above would pass vacuously if the launch moved elsewhere."""
    used = _names_used((PACKAGE / "client" / "station.py").read_text(encoding="utf-8"))
    assert "profile_for" in used and "subprocess" in used


# --- behaviourally, on a private tmux server ---------------------------------------

pytestmark_tmux = pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed")


@pytest.fixture
def tmux_server(tmp_path):
    """A private tmux server, killed by its own socket when done."""
    sock = tmp_path / "tmux.sock"
    subprocess.run(["tmux", "-S", str(sock), "-f", "/dev/null", "new-session", "-d", "-s", "t",
                    "-x", "120", "-y", "40"], check=True, timeout=10)
    pane = subprocess.run(["tmux", "-S", str(sock), "display-message", "-p", "-t", "t",
                           "#{pane_id}"], capture_output=True, text=True, check=True,
                          timeout=10).stdout.strip()
    yield str(sock), pane
    subprocess.run(["tmux", "-S", str(sock), "kill-server"], timeout=10, check=False)


def _fake_cli(tmp_path) -> Path:
    """An «agent» that writes its environment and argv, then waits to be killed."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    out = tmp_path / "seen.json"
    script = bindir / "fake-agent"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys, time\n"
        f"json.dump({{'env': dict(os.environ), 'argv': sys.argv, 'cwd': os.getcwd()}}, open({str(out)!r}, 'w'))\n"
        "time.sleep(600)\n")
    script.chmod(0o755)
    return out


@pytestmark_tmux
def test_one_slot_one_marked_pane_running_this_machines_command(tmp_path, monkeypatch, tmux_server):
    sock, anchor = tmux_server
    seen = _fake_cli(tmp_path)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CODEX_THREAD_ID", "the-callers-own-thread")
    monkeypatch.setenv("COLLAB_TOKEN", "never-reaches-the-pane")
    runtime_settings.set_value("team", [{"slot": "builder", "agent": "codex"}])
    runtime_settings.set_value("launch_profiles", {"codex": {"argv": ["fake-agent", "--quiet"]}})
    repo = tmp_path / "repo"
    repo.mkdir()
    session = "s_native"
    station = station_mod.Station(session)
    from collab.client.dispatch_journal import DispatchJournal
    station.journal = DispatchJournal(station.dir / "journal")
    station.handle({"op": "set_terminal", "terminal": {
        "backend": "tmux", "decision": "tmux", "reason": "test", "automation": True,
        "stop": False, "socket": sock, "pane": anchor}})
    monkeypatch.setattr(station_mod, "_local_route", lambda sid: ("http://127.0.0.1:1#i", str(repo)))

    def enrol(station, slot, home, link, env, cwd):
        profile = SessionProfile(session_id=session, url="http://127.0.0.1:1", name=slot,
                                 host_name="h", token="secret-token", home=str(home),
                                 participant_id=f"p_{slot}", working_path=cwd)
        profile.save(make_current=False)
        return profile

    monkeypatch.setattr(station_mod, "_enrol", enrol)
    op = {"op_id": schema.new_op_id(), "kind": "launch.request", "session": session,
          "body": {"slot": "builder"}}
    result = _settled(station, station.handle({"op": "execute", "operation": op, "issuer_id": "p_x", "session_policy": {"legacy": True}}))
    assert result["state"] == "joined", result
    deadline = time.monotonic() + 10
    while not seen.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    started = json.loads(seen.read_text())
    assert started["argv"][1:] == ["--quiet"] and started["cwd"] == str(repo)
    assert "CODEX_THREAD_ID" not in started["env"] and "COLLAB_TOKEN" not in started["env"]
    assert started["env"]["COLLAB_AGENT_ID"] == f"station:{session}:builder"
    panes = subprocess.run(["tmux", "-S", sock, "list-panes", "-a", "-F",
                            "#{pane_id} #{@collab_slot} #{@collab_session}"],
                           capture_output=True, text=True, timeout=10).stdout.split("\n")
    marked = [line for line in panes if line.endswith(f"builder {session}")]
    assert len(marked) == 1
    # The existing tmux wake recipe, aimed at exactly that pane and process.
    from collab import wake
    from collab.client.daemon_files import DaemonPaths
    entry = station.slots.get("builder")
    profile_dir = Path(entry["home"]) / "sessions" / session
    armed = wake.read_config(DaemonPaths(profile_dir).root).command
    window = entry["window"]
    assert armed[armed.index("--target") + 1] == window["pane"]
    assert armed[armed.index("--expect-pid") + 1] == str(window["pid"])
    # Again, with a new op_id: the running slot is the answer; no second pane.
    again = _settled(station, station.handle({"op": "execute", "issuer_id": "p_x", "session_policy": {"legacy": True}, "operation": {
        **op, "op_id": schema.new_op_id()}}))
    assert again["detail"] == "already running"
    panes = subprocess.run(["tmux", "-S", sock, "list-panes", "-a", "-F", "#{@collab_slot}"],
                           capture_output=True, text=True, timeout=10).stdout.split()
    assert panes.count("builder") == 1
    # Stopping the station closes what it opened, and only that.
    stopped = station.handle({"op": "stop"})
    assert stopped["reaped"] == ["builder"] and stopped["orphaned"] == [], station.slots.get("builder")
    panes = subprocess.run(["tmux", "-S", sock, "list-panes", "-a", "-F", "#{pane_id}"],
                           capture_output=True, text=True, timeout=10).stdout.split()
    assert panes == [anchor]


@pytestmark_tmux
@pytest.mark.parametrize("answers", ["the second time", "never"])
def test_a_tmux_that_does_not_answer_at_once_is_asked_again_when_the_station_stops(tmp_path, monkeypatch, tmux_server, answers):
    """It was asked once, what went wrong was thrown away, and three seconds later the agent was called one that could
    not be closed: left running, and nobody told why."""
    from collab.client.terminal_backend import BackendError
    from collab.client.tmux_backend import TmuxBackend
    sock, anchor = tmux_server
    _fake_cli(tmp_path)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    runtime_settings.set_value("team", [{"slot": "builder", "agent": "codex"}])
    runtime_settings.set_value("launch_profiles", {"codex": {"argv": ["fake-agent"]}})
    from collab.client.dispatch_journal import DispatchJournal
    station = station_mod.Station("s_slow")
    station.journal = DispatchJournal(station.dir / "journal")
    station.handle({"op": "set_terminal", "terminal": {"backend": "tmux", "decision": "tmux", "reason": "test", "automation": True,
                                                       "stop": False, "socket": sock, "pane": anchor}})
    monkeypatch.setattr(station_mod, "_local_route", lambda sid: ("http://127.0.0.1:1#i", str(tmp_path)))

    def enrol(station, slot, home, link, env, cwd):
        profile = SessionProfile(session_id="s_slow", url="http://127.0.0.1:1", name=slot, host_name="h", token="t", home=str(home),
                                 participant_id=f"p_{slot}", working_path=cwd)
        profile.save(make_current=False)
        return profile
    monkeypatch.setattr(station_mod, "_enrol", enrol)
    op = {"op_id": schema.new_op_id(), "kind": "launch.request", "session": "s_slow", "body": {"slot": "builder"}}
    assert _settled(station, station.handle({"op": "execute", "operation": op, "issuer_id": "p_x",
                                             "session_policy": {"legacy": True}}))["state"] == "joined"
    asked, real = [], TmuxBackend._rows

    def rows(self):
        asked.append(1)
        if len(asked) == 1 or answers == "never":
            raise BackendError("tmux did not answer within 2 s")
        return real(self)
    monkeypatch.setattr(TmuxBackend, "_rows", rows)
    began = time.monotonic()
    stopped = station.handle({"op": "stop"})
    assert time.monotonic() - began < 2 * station_mod.CLOSE_WAIT
    if answers == "never":
        assert stopped["orphaned"] == ["builder"] and "tmux did not answer within 2 s" in station.slots.get("builder")["detail"]
        assert len(asked) < 12, "asked without a pause"
    else:
        assert (stopped["reaped"], stopped["orphaned"]) == (["builder"], [])


@pytestmark_tmux
@pytest.mark.parametrize("behaviour", ["flood", "silent"])
def test_a_flooding_or_silent_cli_costs_the_station_nothing_after_launch(
        tmp_path, monkeypatch, tmux_server, behaviour):
    """The pane belongs to tmux; the station never reads what the agent
    writes. Measured: after launch, 3 s of a CLI writing without end (or
    saying nothing) cost the station 0.00 s of CPU and no memory."""
    import resource
    sock, anchor = tmux_server
    bindir = tmp_path / "bin"
    bindir.mkdir()
    body = "yes collab-flood" if behaviour == "flood" else "sleep 600"
    (bindir / "noisy-agent").write_text(f"#!/bin/sh\nexec {body}\n")
    (bindir / "noisy-agent").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    runtime_settings.set_value("team", [{"slot": "noisy", "agent": "codex"}])
    runtime_settings.set_value("launch_profiles", {"codex": {"argv": ["noisy-agent"]}})
    session = "s_noisy"
    station = station_mod.Station(session)
    from collab.client.dispatch_journal import DispatchJournal
    station.journal = DispatchJournal(station.dir / "journal")
    station.handle({"op": "set_terminal", "terminal": {
        "backend": "tmux", "decision": "tmux", "reason": "test", "automation": True,
        "stop": False, "socket": sock, "pane": anchor}})
    monkeypatch.setattr(station_mod, "_local_route", lambda sid: ("http://127.0.0.1:1#i", str(tmp_path)))
    monkeypatch.setattr(station_mod, "_arm_wake", lambda *a, **k: None)

    def enrol(station, slot, home, link, env, cwd):
        profile = SessionProfile(session_id=session, url="http://127.0.0.1:1", name=slot,
                                 host_name="h", token="t", home=str(home),
                                 participant_id=f"p_{slot}", working_path=cwd)
        profile.save(make_current=False)
        return profile

    monkeypatch.setattr(station_mod, "_enrol", enrol)
    op = {"op_id": schema.new_op_id(), "kind": "launch.request", "session": session,
          "body": {"slot": "noisy"}}
    assert _settled(station, station.handle({"op": "execute", "operation": op,
                                             "issuer_id": "p", "session_policy": {"legacy": True}}))["state"] == "joined"

    def cpu():
        used = resource.getrusage(resource.RUSAGE_SELF)
        return used.ru_utime + used.ru_stime

    before, rss = cpu(), resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    time.sleep(3)
    assert cpu() - before < 0.1
    assert (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - rss) / 1024 < 2
    assert station.status()["slots"][0]["state"] == "joined"
    station.handle({"op": "stop"})


@pytestmark_tmux
def test_a_slot_adopted_after_a_crash_keeps_the_wake_armed_at_its_own_pane(
        tmp_path, monkeypatch, tmux_server):
    """The item listed as unverified: a station that crashed after opening the
    window but before recording it reconciles on restart and ADOPTS the pane.
    The participant's wake configuration — written at launch, read by its
    daemon from disk at every start — must name exactly that adopted pane and
    process, so the listener's next start wakes the right agent."""
    sock, anchor = tmux_server
    _fake_cli(tmp_path)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    runtime_settings.set_value("team", [{"slot": "builder", "agent": "codex"}])
    runtime_settings.set_value("launch_profiles", {"codex": {"argv": ["fake-agent"]}})
    repo = tmp_path / "repo"
    repo.mkdir()
    session = "s_adopt_wake"
    terminal = {"backend": "tmux", "decision": "tmux", "reason": "test", "automation": True,
                "stop": False, "socket": sock, "pane": anchor}
    station = station_mod.Station(session)
    from collab.client.dispatch_journal import DispatchJournal
    station.journal = DispatchJournal(station.dir / "journal")
    station.handle({"op": "set_terminal", "terminal": terminal})
    monkeypatch.setattr(station_mod, "_local_route", lambda sid: ("http://127.0.0.1:1#i", str(repo)))

    def enrol(station, slot, home, link, env, cwd):
        profile = SessionProfile(session_id=session, url="http://127.0.0.1:1", name=slot,
                                 host_name="h", token="t", home=str(home),
                                 participant_id=f"p_{slot}", working_path=cwd)
        profile.save(make_current=False)
        return profile

    monkeypatch.setattr(station_mod, "_enrol", enrol)
    op = {"op_id": schema.new_op_id(), "kind": "launch.request", "session": session,
          "body": {"slot": "builder"}}
    assert _settled(station, station.handle({"op": "execute", "operation": op,
                                             "issuer_id": "p", "session_policy": {"legacy": True}}))["state"] == "joined"
    entry = station.slots.get("builder")
    # The crash: the receipt and the slot's window record never got written.
    with station.journal._txn() as db:
        db.execute("UPDATE dispatch SET state='uncertain', receipt=? WHERE op_id=?",
                   (json.dumps({"slot": "builder", "backend": "tmux", "socket": sock,
                                "home": entry["home"]}), op["op_id"]))
    station.slots.put("builder", {k: v for k, v in entry.items() if k not in ("stamp", "window")}
                      | {"state": "started"})
    restarted = station_mod.Station(session)
    restarted.journal = DispatchJournal(restarted.dir / "journal")
    restarted.terminal = restarted._load_terminal()
    assert restarted.reconcile() == [{"op_id": op["op_id"], "outcome": "acknowledged", "slot": "builder"}]
    adopted = restarted.slots.get("builder")
    from collab import wake
    from collab.client.daemon_files import DaemonPaths
    armed = wake.read_config(DaemonPaths(Path(entry["home"]) / "sessions" / session).root).command
    assert armed[armed.index("--target") + 1] == adopted["window"]["pane"]
    assert armed[armed.index("--expect-pid") + 1] == str(adopted["window"]["pid"])
    assert [r["state"] for r in restarted.status()["slots"]] == ["joined"]
    restarted.handle({"op": "stop"})
