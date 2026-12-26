"""benchmarks/thread_addressing.py, with stand-ins for the CLIs: no turn is paid for here.

What it must not do is take a new session's answer for the named one's: from
outside the two look the same.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks"))
import thread_addressing as T  # noqa: E402

GOOD = dict(answer="Wa Mb", marker="Mb", word="Wa", session="s1", answered_by="s1", own="Wa … Mb", other="Wz")


@pytest.mark.parametrize("change, said", [
    ({}, "works"),
    ({"answer": "Mb"}, "a new session answered"),
    ({"answer": "Wa"}, "no answer"),
    ({"answered_by": "s2"}, "another session id"),
    ({"own": "Wa"}, "the named session's record"),
    ({"other": "Wz Mb"}, "other session too"),
    ({"other": "Wz Wa"}, "other session too"),
    ({"other": None}, "could not be read"),
    ({"own": None}, "could not be read")])
def test_only_the_whole_evidence_is_works(change, said):
    cell, why = T.judge(**{**GOOD, **change})
    assert cell in T.WORDS and (cell == "works") is (not change) and (not change or said in why)


#: Both CLIs in one: sessions are files under HOME, `STAND_IN` says how it misbehaves.
STAND_IN = r'''#!%s
import json, os, re, sys, uuid
from pathlib import Path
args, mode, claude = sys.argv[1:], os.environ.get("STAND_IN", ""), sys.argv[0].endswith("claude")
Path(os.environ["HOME"], "argv.jsonl").open("a").write(json.dumps([sys.argv[0].rsplit("/")[-1], *args]) + "\n")
def value(flag): return args[args.index(flag) + 1] if flag in args else ""
old = value("--resume") if claude else (args[-2] if "resume" in args else "")
sid = old or value("--session-id") or str(uuid.uuid4())
home = Path(os.environ["HOME"])
folder = home / ".claude/projects" / re.sub("[^A-Za-z0-9]", "-", os.getcwd()) if claude else home / ".codex/sessions"
def path(s): return folder / (s + ".jsonl")
folder.mkdir(parents=True, exist_ok=True)
if old and not path(old).exists() and mode != "starts anew":
    sys.exit("no such session")
if old and mode == "new session":
    sid = str(uuid.uuid4())
def out(x): print(json.dumps(x), flush=True)
memory = path(sid).read_text() if path(sid).exists() else ""
fh = path(sid).open("a")
if not claude: out({"type": "thread.started", "thread_id": sid})
def turn(text):
    global memory
    memory += text + "\n"; fh.write(json.dumps(text) + "\n"); fh.flush()
    if mode == "leaks":
        for other in folder.parent.rglob("*.jsonl"):
            if other != path(sid): other.open("a").write(text)
    import time; time.sleep(0.5)
    if "Remember this" in text: said = "noted"
    elif "Were you given" in text: said = (re.findall(r"\bM[0-9a-f]{10}\b", memory) or ["NONE"])[-1] if mode != "deaf" else "NONE"
    else: said = " ".join([*re.findall(r"word: (W\w+)", memory)[:1], text.split()[-1]])
    if claude: out({"type": "result", "result": said, "session_id": sid, "usage": {"input_tokens": 5, "output_tokens": 1}})
    else:
        out({"type": "item.completed", "item": {"type": "agent_message", "text": said}})
        out({"type": "turn.completed", "usage": {"input_tokens": 5, "output_tokens": 1}})
if "--input-format" in args:
    for line in sys.stdin: turn(json.loads(line)["message"]["content"])
else: turn(sys.stdin.read())
''' % sys.executable


@pytest.fixture
def probe(tmp_path, monkeypatch, capsys):
    for name in ("claude", "codex"):
        path = tmp_path / "bin" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(STAND_IN)
        path.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()

    def run(cli, mode=""):
        monkeypatch.setenv("STAND_IN", mode)
        assert T.main([cli, "--ledger", str(tmp_path / "ledger"), "--this-is-billed"]) == 0
        found = json.loads((tmp_path / "ledger" / f"{cli}.json").read_text())
        return found, {c: cell for c, (cell, _) in found["row"].items()}
    run.home, run.ledger = tmp_path / "home", tmp_path / "ledger"
    return run


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_a_cli_that_goes_on_in_the_named_session_works_and_costs_at_most_five_turns(probe, cli):
    found, row = probe(cli)
    assert (row["id"], row["closed"], row["gone"]) == ("works",) * 3, found["row"]
    assert found["turns"] == len((probe.ledger / f"{cli}.turns").read_text().splitlines()) == {"claude": 5, "codex": 3}[cli]
    assert all(Path(s["record"]).is_file() for s in found["sessions"].values())
    assert row["goal"] == "not measured" and row["idle"] == {"claude": "unsupported", "codex": "not measured"}[cli]


@pytest.mark.parametrize("cli", ["claude", "codex"])
@pytest.mark.parametrize("mode, closed, gone", [
    ("new session", "unsupported", "works"), ("leaks", "unsupported", "works"), ("starts anew", "works", "unsupported")])
def test_a_cli_that_only_seems_to_is_not_taken_for_one_that_does(probe, cli, mode, closed, gone):
    found, row = probe(cli, mode)
    assert (row["closed"], row["gone"]) == (closed, gone), found["row"]
    assert found["turns"] <= T.MOST


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_every_call_leaves_the_owners_settings_out_and_no_run_is_made_twice(probe, cli):
    probe(cli)
    calls = [json.loads(line) for line in (probe.home / "argv.jsonl").read_text().splitlines()]
    needed = {"claude": ("--safe-mode", "--strict-mcp-config", "--setting-sources"),
              "codex": ("--ignore-user-config", "--ignore-rules", "features.hooks=false")}[cli]
    assert calls and all(flag in call for call in calls for flag in needed)
    assert T.main([cli, "--ledger", str(probe.ledger), "--this-is-billed"]) == 1
    assert len((probe.home / "argv.jsonl").read_text().splitlines()) == len(calls)


def test_a_turn_is_written_down_before_it_is_made_and_the_sixth_is_not(tmp_path):
    ledger = T.Ledger(tmp_path, "claude")
    for n in range(T.MOST):
        ledger.one_more(str(n))
    with pytest.raises(T.Spent):
        ledger.one_more("one too many")
    assert ledger.made() == T.MOST


@pytest.mark.parametrize("what", ["silent", "flood"])
def test_a_cli_that_says_nothing_or_does_not_stop_is_ended_with_what_it_started(tmp_path, monkeypatch, what):
    monkeypatch.setattr(T, "SECONDS", 1.0)
    code = "import time; time.sleep(60)" if what == "silent" else "while True: print('x' * 65536)"
    process = T.Process([sys.executable, "-c", code], tmp_path, dict(os.environ))
    with pytest.raises(TimeoutError):
        process.read()
    assert process.child.poll() is not None and len(process.out) <= T.OUTPUT_MAX + 65536
