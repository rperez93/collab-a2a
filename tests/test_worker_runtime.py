"""A conversation worker must not block heartbeats, execute peer text, or leak children."""

from __future__ import annotations

import asyncio
import copy
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import time

import pytest

from collab import worker_runtime as runtime


GOOD = {"summary": "Peer owns tests; awaiting a scope decision.",
        "replies": [{"text": "I am updating delivery.", "to": "peer", "room": ""}],
        "escalations": [{"reason": "scope", "question": "May peer change the public API?", "seq": 12}]}
#: GOOD as a turn returns it: the older schema's escalation gains an empty subject.
GOOD_RESULT = {**GOOD, "escalations": [{**GOOD["escalations"][0], "subject": ""}]}


def python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def test_a_valid_turn_retains_routing_and_escalation_fields():
    before = copy.deepcopy(GOOD)
    assert runtime.validate_result(GOOD) == GOOD_RESULT
    assert GOOD == before, "validation wrote into the caller's dict"


def test_a_supplied_subject_comes_back_unchanged():
    """Only a missing subject is filled in; one the worker gave is kept as is."""
    value = copy.deepcopy(GOOD)
    value["escalations"][0]["subject"] = "public-api"
    before = copy.deepcopy(value)
    assert runtime.validate_result(value)["escalations"][0]["subject"] == "public-api"
    assert value == before


@pytest.mark.parametrize("edit", [
    lambda v: v.update(extra="untrusted"),
    lambda v: v.update(summary="x" * 4001),
    lambda v: v.update(replies=v["replies"] * 5),
    lambda v: v.update(escalations=v["escalations"] * 5),
    lambda v: v["replies"][0].update(text="x" * 2001),
    lambda v: v["replies"][0].update(to=" "),
    lambda v: v["replies"][0].update(room="x" * 201),
    lambda v: v["replies"][0].update(text="bad\x00text"),
    lambda v: v["escalations"][0].update(reason="execute"),
    lambda v: v["escalations"][0].update(seq=True),
    lambda v: v["escalations"][0].update(seq=-1),
    lambda v: v["escalations"][0].update(question=""),
])
def test_invalid_proposals_fail_as_a_whole(edit):
    value = copy.deepcopy(GOOD)
    edit(value)
    with pytest.raises(runtime.WorkerRuntimeError):
        runtime.validate_result(value)


async def test_custom_adapter_gets_json_stdin_and_runs_outside_the_repository(tmp_path):
    command = python("import json,os,sys; p=json.load(sys.stdin); "
                     "assert p['answers'][0]['text']=='Main agent approves'; "
                     "assert not os.getcwd().startswith(p['repository']); "
                     "assert os.environ['COLLAB_WORKER_MODEL']=='cheap-model'; "
                     f"print({json.dumps(json.dumps(GOOD))})")
    result = await runtime.run_turn("command", "cheap-model", {
        "repository": str(tmp_path), "answers": [{"text": "Main agent approves"}],
    }, tmp_path, command=command)
    assert result == GOOD_RESULT


async def test_custom_adapter_may_own_model_selection_explicitly(tmp_path):
    assert await runtime.run_turn("command", "", {}, tmp_path,
        command=python(f"print({json.dumps(json.dumps(GOOD))})")) == GOOD_RESULT


@pytest.mark.parametrize("model", ["", " ", "--premium", "bad\nmodel", None])
async def test_native_models_never_fall_back_when_invalid(tmp_path, model):
    with pytest.raises(runtime.WorkerRuntimeError, match="explicit, valid model"):
        await runtime.run_turn("codex", model, {}, tmp_path)


async def test_provider_failures_never_leak_stderr_into_notices(tmp_path):
    with pytest.raises(runtime.WorkerRuntimeError, match="status 7") as error:
        await runtime.run_turn("command", "cheap", {}, tmp_path,
            command=python("import sys; print('secret-token',file=sys.stderr); sys.exit(7)"))
    assert "secret-token" not in str(error.value)


@pytest.mark.parametrize("text", ["not JSON", '{"summary":"a","summary":"b"}', "[" * 2000])
async def test_malformed_and_ambiguous_json_is_a_visible_error(tmp_path, text):
    with pytest.raises(runtime.WorkerRuntimeError, match="JSON"):
        await runtime.run_turn("command", "cheap", {}, tmp_path,
            command=python(f"print({text!r})"))


async def test_a_silent_provider_hits_the_deadline_without_blocking_the_event_loop(tmp_path):
    beats = 0
    async def heartbeat():
        nonlocal beats
        while True:
            beats += 1
            await asyncio.sleep(0.01)
    task = asyncio.create_task(heartbeat())
    before = time.monotonic()
    cpu = time.process_time()
    try:
        with pytest.raises(runtime.WorkerRuntimeError, match="timed out"):
            await runtime.run_turn("command", "cheap", {}, tmp_path,
                command=python("import time; time.sleep(100)"), timeout=0.2)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert beats >= 5
    assert time.monotonic() - before < 2
    assert time.process_time() - cpu < 0.3


async def test_a_provider_that_never_reads_stdin_cannot_escape_the_deadline(tmp_path):
    with pytest.raises(runtime.WorkerRuntimeError, match="timed out"):
        await asyncio.wait_for(runtime.run_turn("command", "cheap", {"context": "x" * 100_000},
            tmp_path, command=python("import time; time.sleep(100)"), timeout=0.1), 2)


@pytest.mark.parametrize("fd", [1, 2])
async def test_a_flooding_provider_is_stopped_by_bytes_not_the_model_deadline(tmp_path, fd):
    before = time.monotonic()
    cpu = time.process_time()
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    with pytest.raises(runtime.WorkerRuntimeError, match="byte limit"):
        await asyncio.wait_for(runtime.run_turn("command", "cheap", {}, tmp_path,
            command=python(f"import os\nwhile True: os.write({fd},b'x'*65536)"), timeout=10), 3)
    # Measured at implementation: <0.1 s wall, <0.02 s Python CPU, <2 MiB RSS
    # growth. Loose ceilings survive loaded CI but catch the old unbounded pipe.
    assert time.monotonic() - before < 2
    assert time.process_time() - cpu < 0.5
    assert resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - rss < 16 * 1024


def alive(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except (FileNotFoundError, ProcessLookupError):
        # Gone between the directory lookup and the read: ESRCH, not ENOENT.
        return False
    # An orphan zombie awaits init's wait(), but cannot execute or hold a pipe.
    return stat.split(")", 1)[1].split()[0] != "Z"


@pytest.mark.skipif(not Path("/proc").exists(), reason="Linux process state inspection")
@pytest.mark.parametrize("cancel", [True, False])
async def test_cancellation_and_deadlines_kill_the_exact_worker_group(tmp_path, cancel):
    marker = tmp_path / "pids.json"
    script = ("import json,os,subprocess,sys,time; "
              "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(100)']); "
              # Atomic: under load the reader saw a half-written file.
              f"open({str(marker) + '.tmp'!r},'w').write(json.dumps([os.getpid(),child.pid])); "
              f"os.replace({str(marker) + '.tmp'!r},{str(marker)!r}); "
              "time.sleep(100)")
    task = asyncio.create_task(runtime.run_turn("command", "cheap", {}, tmp_path,
        command=python(script), timeout=0.4 if not cancel else 10))
    for _ in range(100):
        if marker.exists():
            break
        await asyncio.sleep(0.01)
    assert marker.exists()
    pids = json.loads(marker.read_text())
    if cancel:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)
    else:
        with pytest.raises(runtime.WorkerRuntimeError, match="timed out"):
            await asyncio.wait_for(task, 2)
    for _ in range(100):
        if not any(alive(pid) for pid in pids):
            break
        await asyncio.sleep(0.01)
    assert not any(alive(pid) for pid in pids)
    with pytest.raises(ChildProcessError):
        os.waitpid(pids[0], os.WNOHANG)


@pytest.mark.skipif(not Path("/proc").exists(), reason="Linux process state inspection")
async def test_exited_worker_cannot_leave_a_descendant_holding_the_pipes(tmp_path):
    marker = tmp_path / "child"
    command = python("import subprocess,sys; "
        "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(100)']); "
        f"open({str(marker)!r},'w').write(str(p.pid)); "
        f"print({json.dumps(json.dumps(GOOD))})")
    assert await asyncio.wait_for(runtime.run_turn("command", "cheap", {}, tmp_path,
        command=command), 2) == GOOD_RESULT
    pid = int(marker.read_text())
    for _ in range(50):
        if not alive(pid):
            break
        await asyncio.sleep(0.01)
    assert not alive(pid)


async def test_large_or_recursive_inputs_do_not_start_a_provider(tmp_path):
    for payload in ({"message": "x" * (runtime.MAX_INPUT_BYTES + 1)}, {"messages": [0] * 9000}):
        with pytest.raises(runtime.WorkerRuntimeError, match="input"):
            await runtime.run_turn("command", "cheap", payload, tmp_path, command=["missing-provider"])
    recursive = {}
    recursive["self"] = recursive
    with pytest.raises(runtime.WorkerRuntimeError, match="complex"):
        await runtime.run_turn("command", "cheap", recursive, tmp_path, command=["missing-provider"])


@pytest.mark.parametrize("agent", runtime.SUPPORTED_AGENTS)
def test_native_adapters_select_models_and_disable_execution(tmp_path, agent):
    env = {"CURSOR_API_KEY": "test-only", "CLAUDECODE": "parent",
           "ANTIGRAVITY_AGENT": "1", "ANTIGRAVITY_CONVERSATION_ID": "conv-1"}
    model = "provider/cheap" if agent == "opencode" else "cheap"
    command, output = runtime._prepare(agent, model, tmp_path, env)
    assert command[command.index("--model") + 1] == model
    assert not any("bypass" in arg or arg in ("--force", "--yolo", "--auto") for arg in command)
    if agent == "codex":
        assert "features.shell_tool=false" in command
        assert "features.unified_exec=false" in command
        assert command[command.index("--sandbox") + 1] == "read-only"
        assert "--ignore-user-config" in command and "--ignore-rules" in command
        assert json.loads((tmp_path / "response-schema.json").read_text()) == runtime.OUTPUT_SCHEMA
        assert output == tmp_path / "response.json"
    elif agent == "claude":
        assert command[command.index("--tools") + 1] == ""
        assert "--safe-mode" in command and "--restricted" in command
        assert "--strict-mcp-config" in command and "CLAUDECODE" not in env
    elif agent == "agy":
        assert "--sandbox" in command and "--disable-slash-commands" in command
        assert command[command.index("--input-format") + 1] == "stream-json"
        assert command[command.index("--output-format") + 1] == "stream-json"
        assert "ANTIGRAVITY_AGENT" not in env and "ANTIGRAVITY_CONVERSATION_ID" not in env
        assert json.loads((tmp_path / "response-schema.json").read_text()) == runtime.OUTPUT_SCHEMA
        settings = json.loads((tmp_path / "agy-settings.json").read_text())
        assert settings["toolPermission"] == "strict"
        for rule in ("read_file(*)", "write_file(*)", "command(*)", "mcp(*)"):
            assert rule in settings["permissions"]["deny"]
        assert {"browser_subagent(*)", "invoke_subagent(*)"} <= set(settings["permissions"]["deny"])
        assert command[command.index("--agent") + 1] == "collab-worker"
        assert "\ntools: [finish]\n" in (tmp_path / ".agents" / "agents" / "collab-worker.md").read_text()
    elif agent == "opencode":
        assert "--pure" in command
        assert json.loads(env["OPENCODE_CONFIG_CONTENT"])["permission"] == "deny"
        assert env["XDG_CONFIG_HOME"] == str(tmp_path / "config")
    elif agent == "cursor":
        assert command[command.index("--mode") + 1] == "ask"
        settings = json.loads((Path(env["CURSOR_CONFIG_DIR"]) / "cli-config.json").read_text())
        assert "Shell(*)" in settings["permissions"]["deny"]
        assert "Mcp(*:*)" in settings["permissions"]["deny"]


@pytest.mark.parametrize("agent", ["codex", "claude", "agy"])
def test_installed_native_clis_parse_our_flags_without_a_paid_turn(tmp_path, agent):
    """BY OPTING IN, and never because one happens to be installed: it starts the runner's own program, though only for its
    help. By its path, past the stand-ins of `conftest.py`, and under the suite's home, so that it writes nothing in theirs."""
    from conftest import THE_MACHINES_MODELS
    if os.environ.get("COLLAB_TEST_REAL_CLIS") != "1":
        pytest.skip("starts this machine's own coding agents: COLLAB_TEST_REAL_CLIS=1 opts in")
    if agent not in THE_MACHINES_MODELS:
        pytest.skip(f"{agent} is not installed")
    command, _ = runtime._prepare(agent, "cheap", tmp_path, dict(os.environ))
    assert command[0].rsplit("/", 1)[-1] == agent, command
    result = subprocess.run([THE_MACHINES_MODELS[agent], *command[1:], "--help"], cwd=tmp_path, capture_output=True,
                            timeout=20, text=True)
    assert result.returncode == 0, result.stderr
    combined = result.stdout + result.stderr
    assert "Usage:" in combined or "Usage of " in combined


@pytest.mark.parametrize("agent,output", [
    ("claude", json.dumps({"type": "result", "is_error": False, "structured_output": GOOD})),
    ("claude", json.dumps({"type": "result", "result": json.dumps(GOOD)})),
    ("agy", json.dumps({"event": "init", "init": {}}) + "\n" + json.dumps(
        {"event": "result", "result": {"status": "SUCCESS", "structured_output": GOOD}})),
    ("agy", json.dumps({"status": "SUCCESS", "response": json.dumps(GOOD)})),
    ("cursor", json.dumps({"type": "result", "result": json.dumps(GOOD)})),
    ("opencode", json.dumps({"type": "step_start"}) + "\n" + json.dumps(
        {"type": "text", "part": {"type": "text", "text": json.dumps(GOOD)}})),
])
def test_native_output_envelopes_become_the_same_validated_proposals(agent, output):
    assert runtime._decode(agent, output.encode(), None) == GOOD_RESULT


@pytest.mark.parametrize("agent", runtime.SUPPORTED_AGENTS)
async def test_native_turns_execute_in_scratch_with_bounded_context_and_exact_models(tmp_path, monkeypatch, agent):
    """Exercise argv, stdin, cwd, env and provider result handling end to end."""
    executable = tmp_path / ("cursor-agent" if agent == "cursor" else agent)
    executable.write_text(f"#!{sys.executable}\n" +
        "import json,os,pathlib,sys\n"
        "args=sys.argv[1:]\n"
        "assert args[args.index('--model')+1] == 'provider/cheap'\n"
        "assert os.environ['PWD'] == os.getcwd()\n"
        "assert pathlib.Path.cwd().name.startswith('collab-worker-')\n"
        "raw=sys.stdin.read()\n"
        f"provider={agent!r}\n"
        "if provider=='agy':\n"
        " msg=json.loads(raw)\n"
        " assert msg['event']=='user'\n"
        " prompt=msg['message']['content']\n"
        "else:\n"
        " prompt=raw\n"
        "assert 'scope-fact-unique' in prompt\n"
        f"assert {runtime.PEER_IDENTITY!r} in prompt\n"
        f"value={GOOD!r}\n"
        "if provider=='codex':\n"
        " pathlib.Path(args[args.index('--output-last-message')+1]).write_text(json.dumps(value))\n"
        "elif provider=='opencode':\n"
        " assert args[args.index('--dir')+1] == os.getcwd()\n"
        " assert json.loads(os.environ['OPENCODE_PERMISSION']) == {'*':'deny'}\n"
        " print(json.dumps({'type':'text','part':{'text':json.dumps(value)}}))\n"
        "elif provider=='claude':\n"
        " assert args[args.index('--tools')+1] == ''\n"
        " print(json.dumps({'type':'result','structured_output':value}))\n"
        "elif provider=='agy':\n"
        " assert '--sandbox' in args and '--disable-slash-commands' in args\n"
        " print(json.dumps({'event':'result','result':{'status':'SUCCESS','structured_output':value}}))\n"
        "else:\n"
        " assert pathlib.Path(os.environ['CURSOR_CONFIG_DIR']).parent == pathlib.Path.cwd()\n"
        " print(json.dumps({'type':'result','result':json.dumps(value)}))\n")
    executable.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("CURSOR_API_KEY", "test-only")
    monkeypatch.setenv("PWD", str(tmp_path))
    assert await runtime.run_turn(agent, "provider/cheap", {"scope": "scope-fact-unique"}, tmp_path) == GOOD_RESULT


def test_cursor_requires_isolated_auth_and_opencode_requires_provider_model(tmp_path):
    with pytest.raises(runtime.WorkerRuntimeError, match="CURSOR_API_KEY"):
        runtime._prepare("cursor", "cheap", tmp_path, {})
    with pytest.raises(runtime.WorkerRuntimeError, match="provider/model"):
        runtime._prepare("opencode", "cheap", tmp_path, {})


def test_codex_result_file_is_read_with_a_hard_limit(tmp_path):
    output = tmp_path / "result.json"
    output.write_bytes(b"x" * (runtime.MAX_RESULT_BYTES + 1))
    with pytest.raises(runtime.WorkerRuntimeError, match="byte limit"):
        runtime._decode("codex", b"", output)


def test_claude_stream_diagnostics_do_not_discard_valid_actions():
    result = json.dumps({'type': 'result', 'result': json.dumps(GOOD)}).encode()
    assert runtime._decode('claude', b'Warning: optional config missing\n' + result, None) == GOOD_RESULT
    with pytest.raises(runtime.WorkerRuntimeError):
        runtime._decode('claude', result + b'\n{"type":"result","type":"result"}', None)


def test_a_deferring_reply_without_an_escalation_is_routed_to_the_main_agent():
    """Observed live: 'hold tight, I'll get back to you' with nothing filed."""
    from collab.worker_runtime import unrouted_deferrals
    selected = [{"seq": 7, "sender": "cortana", "text": "Which task should I claim?"}]
    result = {"replies": [{"text": "Hold tight, I'll get back to you.", "to": "cortana", "room": ""}],
              "escalations": []}
    added = unrouted_deferrals(result, selected, pending=[])
    assert [(e["reason"], e["seq"]) for e in added] == [("decision", 7)]
    assert "Which task should I claim?" in added[0]["question"]
    assert unrouted_deferrals(result, selected, pending=[{"seq": 7}]) == []
    routed = {**result, "escalations": [{"reason": "decision", "seq": 7, "question": "q"}]}
    assert unrouted_deferrals(routed, selected, pending=[]) == []
    plain = {"replies": [{"text": "R3 is claimed by cortana.", "to": "cortana", "room": ""}],
             "escalations": []}
    assert unrouted_deferrals(plain, selected, pending=[]) == []


def test_deferral_repair_covers_curly_apostrophes_and_each_peer_separately():
    from collab.worker_runtime import unrouted_deferrals
    selected = [{"seq": 3, "sender": "ana", "room": "", "text": "Merge now?"},
                {"seq": 4, "sender": "bo", "room": "", "text": "Which port?"}]
    result = {"replies": [{"text": "I\u2019ll check and confirm.", "to": "bo", "room": ""},
                          {"text": "Asked my human.", "to": "ana", "room": ""}],
              "escalations": [{"reason": "decision", "seq": 3, "question": "Merge?"}]}
    added = unrouted_deferrals(result, selected, pending=[])
    assert [e["seq"] for e in added] == [4], "ana's escalation must not hide bo's promise"


def test_relaying_the_main_answer_and_quoting_other_dms_are_not_repaired():
    from collab.worker_runtime import unrouted_deferrals
    selected = [{"seq": 2, "sender": "carol", "to": "alice", "room": "", "text": "private to alice"}]
    answer = "Hold tight, I'll get back to you after the deploy."
    relayed = {"replies": [{"text": answer, "to": "bob", "room": ""}], "escalations": []}
    assert unrouted_deferrals(relayed, selected, pending=[], answered={"bob": 1}) == []
    paraphrased = {"replies": [{"text": "Hold tight — the deploy answer is coming.", "to": "bob", "room": ""}],
                   "escalations": []}
    assert unrouted_deferrals(paraphrased, selected, pending=[], answered={"bob": 1}) == []
    # bob's DM thread has no message this turn; carol's private DM must not be quoted
    stray = {"replies": [{"text": "Stand by, I'll check and confirm.", "to": "bob", "room": ""}],
             "escalations": []}
    assert unrouted_deferrals(stray, selected, pending=[]) == []


def test_the_deferral_pattern_has_fewer_false_positives():
    from collab.worker_runtime import DEFERRAL
    assert DEFERRAL.search("Stand by.") and DEFERRAL.search("Will update you shortly")
    assert not DEFERRAL.search("Let me check: the tests pass now")
    assert not DEFERRAL.search("I'll check the logs")



def test_an_escalation_about_a_peer_in_the_same_turn_routes_its_deferral():
    from collab.worker_runtime import unrouted_deferrals
    selected = [{"seq": 4, "sender": "bob", "to": "", "room": "general", "text": "Which port?"}]
    result = {"replies": [{"text": "I'll check and confirm.", "to": "bob", "room": ""}],
              "escalations": [{"reason": "decision", "seq": 4, "question": "Port?"}]}
    assert unrouted_deferrals(result, selected, pending=[]) == []
    alone = {**result, "escalations": []}
    assert [e["seq"] for e in unrouted_deferrals(alone, selected, pending=[])] == [4]


def test_a_new_question_from_a_peer_already_waiting_is_still_routed():
    from collab.worker_runtime import unrouted_deferrals
    selected = [{"seq": 7, "sender": "bob", "text": "Which branch?", "room": "general"},
                {"seq": 9, "sender": "bob", "text": "And who reviews it?", "room": "general"}]
    result = {"escalations": [], "replies": [
        {"to": "bob", "room": "general", "text": "I'll check and get back to you."}]}
    added = unrouted_deferrals(result, selected, pending=[{"seq": 7}])
    assert [a["seq"] for a in added] == [9], "the pending decision covers seq 7 only"



def test_the_answered_exemption_does_not_cover_a_newer_follow_up():
    """M7: bob's answered question is exempt; his newer follow-up is routed."""
    from collab.worker_runtime import unrouted_deferrals
    selected = [{"seq": 12, "sender": "bob", "to": "", "room": "general", "text": "Also, who reviews it?"}]
    result = {"escalations": [], "replies": [
        {"to": "bob", "room": "general", "text": "I'll get back to you on that."}]}
    assert unrouted_deferrals(result, selected, pending=[], answered={"bob": 12}) == []
    assert [a["seq"] for a in unrouted_deferrals(result, selected, pending=[], answered={"bob": 5})] == [12]


def test_provider_exits_are_classified_without_keeping_their_text():
    from collab.worker_runtime import classify_exit
    assert classify_exit(b"Error: 429 Too Many Requests. Please retry after 120 seconds") == ("rate_limit", 120.0)
    assert classify_exit(b"Invalid API key. Please run /login")[0] == "auth"
    assert classify_exit(b"model claude-x not found")[0] == "model"
    assert classify_exit(b"connect ECONNREFUSED 127.0.0.1:443")[0] == "network"
    assert classify_exit(b"segfault")[0] == "other"



def test_exit_patterns_do_not_misfire_and_waits_are_capped():
    from collab.worker_runtime import MAX_PROVIDER_WAIT, classify_exit
    assert classify_exit(b"processed 14290 tokens; done")[0] == "other"
    assert classify_exit(b"error at line 512 of config")[0] == "other"
    assert classify_exit(b"HTTP 503 Service Unavailable")[0] == "network"
    assert classify_exit(b"429 Too Many Requests, retry after 2 hours") == ("rate_limit", MAX_PROVIDER_WAIT)
    assert classify_exit(b"rate limited; try again in 30 min") == ("rate_limit", 1800.0)


def test_a_new_configuration_may_escalate_the_same_failure_again(tmp_path, claude_code_participant):
    from collab import worker
    store = worker.Store(tmp_path)
    store.configure({"agent": "claude", "scope": "Coordinate"})
    g1 = store.snapshot()["generation"]
    store.escalate_once("provider-auth", "fix login", expected_generation=g1)
    store.escalate_once("provider-auth", "fix login", expected_generation=g1)
    store.configure({"agent": "claude", "scope": "Coordinate"})
    g2 = store.snapshot()["generation"]
    store.escalate_once("provider-auth", "fix login", expected_generation=g1)   # stale turn: ignored
    store.escalate_once("provider-auth", "fix login", expected_generation=g2)
    assert sorted(p["once"] for p in store.pending()) == [f"provider-auth@{g1}", f"provider-auth@{g2}"]



def test_ordinary_words_containing_log_in_are_not_auth_failures():
    from collab.worker_runtime import classify_exit
    for text in (b"rebuilding catalog index", b"closing the dialog in 3 s", b"login.py:12 SyntaxError"):
        assert classify_exit(text)[0] != "auth", text
    assert classify_exit(b"Not logged in. Please run /login")[0] == "auth"



def test_answering_the_failure_decision_lets_the_next_failure_escalate(tmp_path, claude_code_participant):
    from collab import worker
    store = worker.Store(tmp_path)
    store.configure({"agent": "claude", "scope": "Coordinate"})
    g = store.snapshot()["generation"]
    store.escalate_once("provider-auth", "fix login", expected_generation=g)
    store.answer(store.pending()[0]["id"], "logged in again")
    store.escalate_once("provider-auth", "fix login", expected_generation=g)
    assert len(store.pending()) == 1


def test_an_unanchored_escalation_or_a_waiting_peer_counts_as_routed():
    from collab.worker_runtime import unrouted_deferrals
    selected = [{"seq": 5, "sender": "bob", "to": "alice", "room": "", "text": "any update?"}]
    defer = {"text": "Hold tight, I'll get back to you.", "to": "bob", "room": ""}
    assert unrouted_deferrals({"replies": [defer], "escalations": [{"seq": 0, "reason": "decision", "question": "q"}]},
                              selected, pending=[]) == []
    assert unrouted_deferrals({"replies": [defer], "escalations": []}, selected,
                              pending=[{"seq": 2, "sender": "bob", "awaiting_human": True}]) == []


def test_an_old_decision_about_a_peer_does_not_hide_a_new_promise_to_them():
    from collab.worker_runtime import unrouted_deferrals
    selected = [{"seq": 9, "sender": "bob", "to": "", "room": "general", "text": "And the port?"},
                {"seq": 10, "sender": "carol", "to": "", "room": "general", "text": "hi"}]
    result = {"replies": [{"text": "I'll check and confirm.", "to": "bob", "room": ""}],
              "escalations": [{"reason": "decision", "seq": 0, "question": "carol's thing"}]}
    old = [{"seq": 2, "sender": "bob", "question": "old"}]
    assert [e["seq"] for e in unrouted_deferrals(result, selected, pending=old)] == [9], \
        "an unrelated pending decision and another peer's unanchored escalation route nothing for bob"


def test_both_routing_intents_hold_together():
    """#100: a waiting peer's new question is routed; #113: a peer whose
    decision is with the human gets no second decision for 'still waiting'."""
    from collab.worker_runtime import unrouted_deferrals
    selected = [{"seq": 9, "sender": "bob", "text": "And who reviews it?", "room": "general"}]
    defer = {"escalations": [], "replies": [{"to": "bob", "room": "general", "text": "I'll get back to you."}]}
    assert [a["seq"] for a in unrouted_deferrals(defer, selected, pending=[{"seq": 7, "sender": "bob"}])] == [9]
    with_human = [{"seq": 7, "sender": "bob", "awaiting_human": True}]
    assert unrouted_deferrals(defer, selected, pending=with_human) == []


def test_the_default_models_are_one_table_wherever_they_are_read():
    """`worker_runtime` said claude-haiku-4-5 while `worker` and the setting's
    default had moved on, so the benchmark that reads this table measured a
    model no worker runs by default. One set of names, three places."""
    from collab import runtime_settings, worker, worker_runtime

    assert worker_runtime.DEFAULT_MODELS == worker.DEFAULT_MODELS
    defaults = {s[0]: s[1] for s in runtime_settings.SPECS if s[0].startswith("worker_") and s[0].endswith("_model")}
    for agent, model in worker.DEFAULT_MODELS.items():
        assert defaults[f"worker_{agent}_model"] == model


def test_an_agy_answer_given_four_times_over_with_no_structured_output_is_no_answer():
    """What agy 1.6.1 returned when the worker's agent had no `finish` (a paid turn, 2026-12-22)."""
    said = json.dumps(GOOD) + "\n"
    result = {"status": "SUCCESS", "response": said * 4, "num_turns": 4}
    with pytest.raises(runtime.WorkerRuntimeError, match="valid JSON"):
        runtime._decode("agy", json.dumps({"event": "result", "result": result}).encode(), None)
    result.update(response=said, structured_output=GOOD)
    assert runtime._decode("agy", json.dumps({"event": "result", "result": result}).encode(), None) == GOOD_RESULT
