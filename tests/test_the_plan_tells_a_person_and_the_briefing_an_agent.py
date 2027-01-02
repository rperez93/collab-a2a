"""Enter on the plan of a bare `collab` tells a person what has started, and an agent still gets its whole briefing.

Some three hundred lines written for an agent – arm your monitor, how to behave, say this to the room – went past the
person before the dashboard opened, with the one line to share above them, and each agent was named twice as «reserved»
beside an op id. The other half is the danger in mending it: an agent that is not told how to listen does not listen.
"""
from __future__ import annotations

import argparse
import contextlib
import io
from types import SimpleNamespace

import pytest

from collab import cli, launch_cli
from collab.client import station_ipc
from test_rules import isolated  # noqa: F401 – fixture
from test_the_bare_command_shows_before_it_starts import arriving, hosting  # noqa: F401 – fixtures

FOR_AN_AGENT = ("Arm your monitor", "Listen to the conversation", cli.RULES_HEADING, "The repository's own rules", "collab check")


def _joined(live_server, name, **more):
    out = io.StringIO()
    args = argparse.Namespace(url=f"{live_server['base']}#{live_server['invite']}", local=False, name=name, focus="", agent=None,
                              home=None, no_daemon=True, no_update_check=True, update=False, session=None, **more)
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        assert cli.cmd_join(args) == 0, out.getvalue()
    return out.getvalue()


def test_an_agent_that_joins_reads_the_briefing_it_always_read(live_server, isolated, monkeypatch, capsys):  # noqa: F811
    """Each part, whole and in its order, at the end of what `join` prints: what the station runs for an agent it starts,
    and what an agent types. Only a call that says it came from the plan leaves it out."""
    monkeypatch.setenv("COLLAB_HOME", str(isolated / "agent-home"))
    said = _joined(live_server, "bob")
    profile = cli.SessionProfile.current()
    capsys.readouterr()
    cli._monitor_hint(profile, {})
    cli._skill_list_notice()
    cli._thread_sharing_notice(profile, {"participants": []})
    print(cli._rules_briefing())
    if pointer := cli._learnings_pointer():
        print(pointer)
    print()
    briefing = capsys.readouterr().out
    assert len(briefing.splitlines()) > 200 and said.endswith(briefing)
    monkeypatch.setenv("COLLAB_HOME", str(isolated / "person-home"))
    told = _joined(live_server, "ann", at_the_plan=True)
    assert not [part for part in FOR_AN_AGENT if part in told] and len(told.splitlines()) < 15, told
    # What is shared of theirs is theirs to know: both lines about that are a person's too.
    assert "sharing your installed skill names" in told and "words of a conversation (share_threads)" in told, told


@pytest.mark.parametrize("words", [["join", "http://h/#x", "--name", "claude-1", "--keep", "--no-update-check"],
                                   ["host", "--no-update-check"], ["host"], ["join", "s_1", "--local"]])
def test_no_command_line_says_that_a_person_is_at_the_plan(words):
    """The station's own enrolment, `collab start`'s host, and both commands as they are typed."""
    assert cli._a_person_at_the_plan(cli.build_parser().parse_args(words)) is False


def test_only_enter_on_the_plan_says_it(hosting, monkeypatch):  # noqa: F811
    from collab.client import workspace
    hosting.press("")
    assert [cli._a_person_at_the_plan(args) for args in hosting.hosted] == [True]
    monkeypatch.setattr(workspace, "find", lambda cwd: [
        {"session_id": "s_9", "role": "host", "name": "codex", "home": "/nowhere/agent", "daemon": "live"}])
    came = []
    monkeypatch.setattr(cli, "cmd_join", lambda args: came.append(cli._a_person_at_the_plan(args)) or 0)
    for as_launcher in (True, False):               # a person's `collab`, an agent's `collab start`
        launch_cli.enter_existing(lambda line: None, as_launcher=as_launcher)
    assert came == [True, False]


def test_what_the_plan_said_of_public_access_is_no_warning_afterwards(monkeypatch, tmp_path):
    """«Public access: none», Enter, «[warn] no public tunnel»: as if something had gone wrong."""
    from types import SimpleNamespace

    from collab.server import tunnel
    cfg = SimpleNamespace(port=9000, dir=tmp_path, tunnel_error="", tunnel="none", public_url="", bind="127.0.0.1")
    monkeypatch.setattr(tunnel, "ngrok_path", lambda: None)
    person, script = cli.build_parser().parse_args(["host"]), cli.build_parser().parse_args(["host"])
    person.at_the_plan = True
    [said] = cli._said_of_no_tunnel(person, cfg)
    assert "Public access: none, as the plan said" in said and "ngrok.com/download" in said and "[warn]" not in said
    assert "no public tunnel" in cli._said_of_no_tunnel(script, cfg)[0], "whoever saw no plan is told as ever"
    typed = cli.build_parser().parse_args(["host"])
    typed.at_the_plan = "typed"                             # `collab start`, by a person: it shows none
    [said] = cli._said_of_no_tunnel(typed, cfg)
    assert "Public access: none – this machine has no ngrok" in said and "plan" not in said
    monkeypatch.setattr(tunnel, "ngrok_path", lambda: "/usr/bin/ngrok")
    assert "no public tunnel" in cli._said_of_no_tunnel(person, cfg)[0], "and with an ngrok it is one that failed"


@pytest.mark.parametrize("at, says", [(True, "as the plan said"), ("typed", "Public access: none – this"), (False, "no public tunnel")])
def test_a_real_host_says_so_as_it_starts(tmp_path, at, says):
    """The function above was right, and nothing held that `collab host` asked it."""
    import os
    import subprocess
    import sys
    code = ("import sys\nfrom collab import cli\nfrom collab.server import tunnel\ntunnel.ngrok_path = lambda: None\n"
            "args = cli.build_parser().parse_args(['host', '--name', 'ann', '--no-daemon', '--no-update-check', '--keep'])\n"
            f"args.at_the_plan = {at!r}\nsys.exit(cli.cmd_host(args))")
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("COLLAB_")}, "HOME": str(tmp_path), "COLLAB_HOME": str(tmp_path / ".collab"),
           "COLLAB_CONFIG": str(tmp_path / "c.json"), "COLLAB_PEERS_DIR": str(tmp_path / "peers"), "COLLAB_NO_TUNNEL": "1", "COLLAB_NO_WORKER": "1", "NO_COLOR": "1"}

    def run(*argv):
        return subprocess.run([sys.executable, *argv], cwd=tmp_path / "repo", env=env, capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL)
    try:
        done = run("-c", code)
        assert done.returncode == 0, done.stdout + done.stderr
        assert says in done.stdout and ("no public tunnel" in done.stdout) is (at is False), done.stdout
    finally:
        run("-m", "collab.cli", "kill", "--yes")


def test_the_host_is_told_the_same_as_ever_where_it_is_no_person_at_the_plan(monkeypatch, capsys):
    profile = SimpleNamespace(home="/x/.collab", bridge_port=1)
    cli._arrival(profile, {}, person=False, hosting=True)
    said = capsys.readouterr().out
    assert all(part in said for part in FOR_AN_AGENT) and "Say this to the room first" in said
    cli._arrival(profile, {}, person=True, hosting=True)
    said = capsys.readouterr().out
    assert len(said.splitlines()) <= 3, said


@pytest.mark.parametrize("person,wanted", [
    (True, ["  claude-1: starting", "  codex-1: starting", "  claude-1: its window is open", "  codex-1: failed – no such program",
            "  claude-1: joined"]),
    (False, None)])
def test_each_agent_is_said_as_it_starts_and_as_it_joins(monkeypatch, person, wanted):
    """In words for the person at the plan, and each once; a launch that failed says why. `collab start` prints as before."""
    states = iter([("reserved", "reserved"), ("started", "failed"), ("joined", "failed")])
    ids = []

    def status():
        one, two = next(states)
        return {"slots": [{"op_id": ids[0], "state": one}, {"op_id": ids[1], "state": two,
                                                           **({"detail": "no such program"} if two == "failed" else {})}]}
    monkeypatch.setattr(station_ipc.StationClient, "ensure", classmethod(lambda cls, sid, terminal=None: SimpleNamespace(status=status)))
    monkeypatch.setattr(launch_cli, "_with_policy", lambda profile, op: ids.append(op["op_id"]) or op)
    monkeypatch.setattr(launch_cli, "request", lambda profile, op, station=None: ("reserved", f"reserved   [{op['op_id']}]"))
    monkeypatch.setattr("time.sleep", lambda s: None)
    said = []
    failed = launch_cli.start_slots(SimpleNamespace(session_id="s_1"), ["claude-1", "codex-1"], None, out=said.append, person=person)
    assert failed == 1
    if person:
        assert said == wanted, said
        assert not any("op_" in line for line in said)
    else:
        assert said[0] == f"  claude-1: reserved   [{ids[0]}]" and "  claude-1: reserved" in said[2:], said


def test_a_request_that_was_refused_is_said_to_the_person_too(monkeypatch):
    monkeypatch.setattr(station_ipc.StationClient, "ensure", classmethod(lambda cls, sid, terminal=None: None))
    monkeypatch.setattr(launch_cli, "_with_policy", lambda profile, op: op)
    monkeypatch.setattr(launch_cli, "request", lambda profile, op, station=None: ("refused", "refused: the session is paused"))
    said = []
    assert launch_cli.start_slots(SimpleNamespace(session_id="s_1"), ["claude-1"], None, out=said.append, person=True) == 1
    assert said == ["  claude-1: refused: the session is paused"]
