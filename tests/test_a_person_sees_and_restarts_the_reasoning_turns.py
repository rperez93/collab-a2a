"""`collab reasoning`: what the turns do and cost, and the owner's word after a stop (R3.7).

Through the real parser. The faults looked for: an agent that lets its own machine
pay again; words of a turn on the screen; a figure nobody has shown as zero; a
command and a running listener that disagree.
"""
from __future__ import annotations

import contextlib
import json
import os
import time
from types import SimpleNamespace

import pytest

from collab import cli, consent, logcap, worker
from collab.client import reasoner as R
from collab.client import paid_turn as PT
from collab.client import turn_runner as TR
from collab.client.hub_client import HubError
from test_a_reasoning_turn_is_paid_for_once import Gives, case, fake, world  # noqa: F401 – fixture

OVER = {"at": 1_800_000_000.0, "input": 8001, "cap": 8000}


@pytest.fixture
def person(world, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(cli, "_client", lambda profile=None: world.hub())
    monkeypatch.setattr(PT, "settings", lambda: world.on)
    root = world.tmp / "ann"
    root.mkdir(exist_ok=True)
    profile = SimpleNamespace(dir=root, session_id="s_test", name="ann")
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: profile)

    def run(*argv):
        args = cli.build_parser().parse_args(["reasoning", *argv])
        return args.func(args)
    return SimpleNamespace(run=run, root=root, world=world)


@contextlib.contextmanager
def at_a_terminal(monkeypatch, types=b"A1B2C3\n"):
    """A person's terminal, for as long as they are at it: `os` is everybody's, and a reasoner
    that runs beside a replaced `os.read` reads codes for ever."""
    import termios
    shown, opens, closes, reads, writes = [], os.open, os.close, os.read, os.write
    with monkeypatch.context() as m:
        m.setattr(consent, "operator_chain", lambda: [100, 20])
        m.setattr(os, "open", lambda path, *a, **kw: 999 if path == "/dev/tty" else opens(path, *a, **kw))
        m.setattr(os, "close", lambda fd: None if fd == 999 else closes(fd))
        m.setattr(os, "isatty", lambda fd: fd == 999)
        m.setattr(os, "tcgetpgrp", lambda fd: os.getpgrp())
        m.setattr(os, "ttyname", lambda fd: "/dev/pts/test")
        m.setattr(os, "write", lambda fd, data: (shown.append(data), len(data))[1] if fd == 999 else writes(fd, data))
        m.setattr(os, "read", lambda fd, count: types if fd == 999 else reads(fd, count))
        m.setattr(consent.secrets, "token_hex", lambda size: "a1b2c3")
        m.setattr(consent.select, "select", lambda *a: ([999], [], []))
        m.setattr(termios, "tcgetattr", lambda fd: [0, 0, 0, termios.ECHO, 0, 0, []])
        m.setattr(termios, "tcsetattr", lambda *a: None)
        yield shown


def _json(person, capsys):
    capsys.readouterr()
    assert person.run("--json") == 0
    return json.loads(capsys.readouterr().out)


def test_on_a_machine_where_nothing_was_switched_on_it_says_off_and_writes_nothing(person, capsys):
    person.world.on = PT.Settings(on=False)
    found = _json(person, capsys)
    assert (found["on"], found["cli"], found["stopped"], found["turns"], found["waiting"]) == (False, "", None, [], [])
    assert found["budget"]["available"] and found["budget"]["account"]["turns"] == 0
    assert person.run() == 0
    told = capsys.readouterr().out
    assert "reasoning turns: off" in told and "no turn is on record" in told and "0 of 12 turns" in told
    assert list(person.root.iterdir()) == []


def test_it_says_which_cli_and_model_it_would_run_and_records_nothing_by_looking(person, capsys, monkeypatch):
    from collab.runtime_settings import get
    store = worker.Store(person.root)
    store.bind_participant("codex")
    monkeypatch.setattr(worker, "_detected_cli", lambda env=None: "claude-code")       # who types the command
    monkeypatch.setattr(worker.Store, "check_hold", lambda *a, **k: pytest.fail("a look must raise no hold"))
    before = store.snapshot()
    found = _json(person, capsys)
    assert (found["cli"], found["model"]) == ("codex", get("worker_codex_model")) and store.snapshot() == before
    person.world.on = PT.Settings(on=True, model="my-own")
    assert _json(person, capsys)["model"] == "my-own"
    # codex takes more than the whole cap by itself, and that is said.
    said = _json(person, capsys)["no_room"]
    assert said.startswith("no room for codex under a cap of 8000 tokens")
    assert person.run() == 0 and said in "".join(capsys.readouterr())
    store.bind_participant("claude-code")
    assert _json(person, capsys)["no_room"] == ""
    store.bind_participant("cursor")
    assert "no headless call" in _json(person, capsys)["cli_missing"]


def test_turns_what_waits_and_what_was_told_are_shown_without_a_word_of_them(person, capsys):
    world = person.world
    world.turns(1)
    runner = world.runner(fake())
    runner.offer([case(1)])
    assert runner.tick().did == "asked"
    runner.offer([case(2), case(3)])
    assert runner.tick().did == "spent"
    logcap.flush()
    found = _json(person, capsys)
    asked, refused = found["turns"]
    assert (asked["status"], asked["input"], asked["output"], asked["actions"]) == (
        "ok", 5400, 60, [{"kind": "followup.sent", "code": "ok"}])
    assert (refused["did"], refused["code"]) == ("not_reserved", "budget_exhausted")
    assert [w["subject"] for w in found["waiting"]] == ["g_2", "g_3"] and [t["subject"] for t in found["told"]] == ["g_2"]
    assert found["budget"]["account"]["turns"] == 1 and found["budget"]["limits"]["turns"] == 1
    assert person.run() == 0
    told = capsys.readouterr().out
    for part in ("1 of 1 turns", "5400 in, 60 out", "followup.sent: ok", "budget_exhausted", "g_3  holder blocked"):
        assert part in told, told
    assert "SECRET" not in told + json.dumps(found)


def test_what_the_machine_used_is_shown_and_looking_writes_nothing(person, capsys, monkeypatch):
    from collab.client.machine_budget import FILE
    monkeypatch.setattr(PT, "lock_path", lambda: person.root / "lock")
    runner = person.world.runner(Gives(R.Outcome(R.CUT, detail="cut at 4,000 tokens", usage={"input": 5400, "output": 4000})))
    runner.offer([case(1)])
    assert runner.tick().status == R.CUT
    logcap.flush()
    assert _json(person, capsys)["machine"] == {"limits": {"input_tokens": 96_000, "output_tokens": 16_000},
                                                "used": {"input_tokens": 5400, "output_tokens": 4000}}
    person.run()
    said = capsys.readouterr().out
    assert "by this machine: 5400 of 96000 input tokens, 4000 of 16000 output tokens" in said
    assert "cut at its limit of output tokens, and lost  5400 in, 4000 out" in said
    (person.root / FILE).write_text("{")
    assert _json(person, capsys)["machine"]["used"] is None and (person.root / FILE).read_text() == "{"
    person.run()
    assert "counts as an hour used up" in capsys.readouterr().out


def test_a_figure_nobody_gave_and_a_hub_that_is_away_are_said_to_be_unknown(person, capsys):
    world = person.world
    runner = world.runner(fake(R.answer()))
    runner.offer([case()])
    assert runner.tick().did == "asked"
    logcap.flush()
    assert person.run() == 0
    told = capsys.readouterr().out
    assert "unknown in, unknown out" in told and "1 charged in full" in told
    world.away = True
    assert _json(person, capsys)["budget"] == {"available": False, "error": "away"}
    assert person.run() == 0 and "the budget is not known" in capsys.readouterr().out


def test_what_somebody_wrote_into_the_files_does_not_reach_the_terminal(person, capsys):
    evil = "x\x1b[2J\nreasoning turns: on"
    (person.root / TR.FILE).write_text(json.dumps({"current": {"state": evil}, "waiting": [[evil, evil, 1, 2.0], "junk", [1]],
                                                   "told": {"a": 1}}))
    (person.root / PT.STOPPED).write_text(json.dumps({"input": evil, "cap": 1}))
    (person.root / "worker.log").write_text("\n".join([
        "{", "[]", json.dumps({"event": "reasoning", "did": "asked", "status": evil, "input": evil, "reason": "SECRET",
                               "actions": [{"kind": evil, "code": evil, "text": "SECRET"}, 3]}),
        json.dumps({"event": "turn", "note": '"reasoning"'})]) + "\n" + "z" * 600_000 + "\n")
    assert person.run() == 0
    told = capsys.readouterr().out
    assert "\x1b[2J" not in told and "SECRET" not in told and sum(x.startswith("reasoning turns:") for x in told.splitlines()) == 1
    assert "unknown input tokens" in told and len(_json(person, capsys)["turns"]) <= 1


# --- resume -----------------------------------------------------------------------------------

def test_a_person_lets_a_running_listener_go_on(person, capsys, monkeypatch):
    world = person.world
    reasoner = fake(R.answer(usage={"input": 8001, "output": 5}), R.answer())
    runner = world.runner(reasoner)                         # the listener's, and it is never made again
    runner.offer([case(1)])
    assert runner.tick().did == "asked"
    runner.offer([case(2)])
    assert runner.tick().did == "halted"
    assert person.run() == 0
    assert "STOPPED: a turn took 8001 input tokens and its cap was 8000" in capsys.readouterr().out
    with at_a_terminal(monkeypatch) as terminal:
        assert person.run("resume") == 0
    shown = b"".join(terminal).decode()
    assert "8001 input tokens and its cap was 8000" in shown and "cost money" in shown, "the figures before the code"
    assert "go on" in capsys.readouterr().out
    assert runner.tick().did == "asked" and len(reasoner.turns) == 2
    assert person.run("resume", "--json") == 0 and json.loads(capsys.readouterr().out)["state"] == "not_stopped"


def test_an_agent_cannot_let_its_own_machine_pay_again(person, capsys, monkeypatch):
    """No flag, no answer on its input and no terminal of its own making does it."""
    (person.root / PT.STOPPED).write_text(json.dumps(OVER))

    def agent():
        raise consent.ConsentRefused("approval requires a terminal opened by the human outside the coding agent")
    monkeypatch.setattr(consent, "operator_chain", agent)
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("asked where an agent can answer"))
    assert person.run("resume") == 1 and "still stopped" in "".join(capsys.readouterr())
    assert PT.stopped(person.root) == OVER
    for argv in (("resume", "--yes"), ("resume", "--human-approved"), ("stop",)):
        with pytest.raises(SystemExit):
            person.run(*argv)


def test_a_wrong_code_and_a_stop_that_changed_meanwhile_leave_it_stopped(person, capsys, monkeypatch):
    (person.root / PT.STOPPED).write_text(json.dumps(OVER))
    with at_a_terminal(monkeypatch, types=b"WRONG\n"):
        assert person.run("resume", "--json") == 1 and json.loads(capsys.readouterr().out)["state"] == "refused"
    real = consent.request

    def meanwhile(root, **kw):
        receipt = real(root, **kw)
        (person.root / PT.STOPPED).write_text(json.dumps({**OVER, "input": 20_000}))
        return receipt
    monkeypatch.setattr(consent, "request", meanwhile)
    with at_a_terminal(monkeypatch):
        assert person.run("resume", "--json") == 1
    assert json.loads(capsys.readouterr().out)["state"] == "changed"
    assert PT.stopped(person.root)["input"] == 20_000


def test_a_stop_that_cannot_be_read_is_shown_and_can_be_ended(person, capsys, monkeypatch):
    (person.root / PT.STOPPED).write_text("{")
    assert person.run() == 0 and "STOPPED: a turn took unknown input tokens" in capsys.readouterr().out
    with at_a_terminal(monkeypatch):
        assert person.run("resume") == 0
    assert PT.stopped(person.root) is None


def test_looking_is_quick_beside_a_full_log(person, capsys):
    line = json.dumps({"event": "turn", "attempt": "a" * 12, "x": "y" * 200}) + "\n"
    (person.root / "worker.log").write_text(line * 12_000)
    began = time.process_time()
    _json(person, capsys)
    assert time.process_time() - began < 1.0


def test_no_text_promises_that_only_the_owner_can_switch_it_on_or_go_on():
    """It is a setting, and a code that a detached program reads off its own terminal (R13-1, 6, 7).
    What bounds the damage is the session's turns an hour, and that is what is said."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    said = {p: " ".join((root / p).read_text().split()) for p in (
        "docs/settings.md", *(f"src/collab/{m}.py" for m in (
            "reasoning_cli", "memory_cli", "client/paid_turn", "client/turn_runner", "client/cli_reasoner", "client/explain", "client/refine")))}
    for page, text in said.items():
        for promise in ("unless the owner", "an agent cannot make", "by a person at their own terminal"):
            assert promise not in text, (page, promise)
    for page in ("docs/settings.md", "src/collab/client/paid_turn.py", "src/collab/client/refine.py"):
        assert "any program running as you can" in said[page] and "reasoning turns an hour" in said[page], page
    assert "does NOT stop a program running as you" in said["src/collab/reasoning_cli.py"]
