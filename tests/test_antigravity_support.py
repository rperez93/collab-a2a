"""End-to-end support for Google Antigravity CLI (`agy`).

Covers detection, ownership, session namespacing, status line installation and
execution, native telemetry and quota normalisation, the `agy usage --json`
probe (including CPU and memory bounds against misbehaving peers), automatic
telemetry setup, wake recipe, tmux compaction, and conversation worker usage.
"""

from __future__ import annotations

import json
import os
import resource
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

from collab import (
    cli,
    compaction,
    config,
    hosttool,
    lockfile,
    owner,
    quotas,
    quota_sources,
    skills,
    stats,
    telemetry,
    telemetry_setup as setup,
    update,
    wake,
    worker,
    worker_runtime,
    worker_telemetry,
    worker_usage,
)
from collab.config import SessionProfile
from collab.statusline import install as sli, render as slr


SAMPLE_STATUSLINE_PAYLOAD = {
    "cwd": "/tmp/project",
    "session_id": "12345678-abcd-ef01-2345-6789abcdef01",
    "conversation_id": "12345678-abcd-ef01-2345-6789abcdef01",
    "product": "antigravity",
    "model": {
        "id": "Gemini 4 Neon (High)",
        "display_name": "Gemini 4 Neon (High)",
        "effort": "high",
    },
    "workspace": {
        "current_dir": "/tmp/project",
        "project_dir": "/tmp/project",
    },
    "version": "1.5.27",
    "context_window": {
        "total_input_tokens": 88244,
        "total_output_tokens": 61074,
        "context_window_size": 1048576,
        "used_percentage": 14.24,
        "remaining_percentage": 85.76,
        "current_usage": {
            "input_tokens": 63382,
            "output_tokens": 346,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 20857,
        },
    },
    "quota": {
        "gemini-weekly": {
            "remaining_fraction": 0.688989,
            "reset_time": "2026-12-15T18:15:39Z",
            "reset_in_seconds": 483000,
        },
        "gemini-5h": {
            "remaining_fraction": 0.305892,
            "reset_time": "2026-12-10T04:47:20Z",
            "reset_in_seconds": 2940,
        },
        "3p-weekly": {
            "remaining_fraction": 0.855353,
            "reset_time": "2026-12-17T03:56:13Z",
            "reset_in_seconds": 604000,
        },
        "3p-5h": {
            "remaining_fraction": 0.710706,
            "reset_time": "2026-12-10T08:56:13Z",
            "reset_in_seconds": 17880,
        },
    },
    "subagents": [
        {"name": "research", "role": "Codebase Researcher", "status": "running"},
        {"name": "self", "role": "Verifier", "status": "completed"},
    ],
    "cost": {
        "total_usd": 0.4213,
        "subagent_usd": 0.1,
        "estimated": True,
    },
}

SAMPLE_USAGE_JSON = {
    "conversation_id": "",
    "status": "SUCCESS",
    "response": "Gemini Models\tWeekly Limit Remaining\t69%\t2026-12-15T18:15:39Z\n",
    "duration_seconds": 0,
    "num_turns": 0,
    "usage": {"input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0,
              "cache_read_tokens": 0, "total_tokens": 0},
    "command": {
        "name": "usage",
        "data": {
            "groups": [
                {
                    "name": "Gemini Models",
                    "buckets": [
                        {"id": "gemini-weekly", "window": "weekly",
                         "remaining_fraction": 0.688989,
                         "reset_time": "2026-12-15T18:15:39Z"},
                        {"id": "gemini-5h", "window": "5h",
                         "remaining_fraction": 0.305892,
                         "reset_time": "2026-12-10T04:47:20Z"},
                    ],
                },
                {
                    "name": "Claude and GPT models",
                    "buckets": [
                        {"id": "3p-weekly", "window": "weekly",
                         "remaining_fraction": 0.855353,
                         "reset_time": "2026-12-17T03:56:13Z"},
                        {"id": "3p-5h", "window": "5h",
                         "remaining_fraction": 0.710706,
                         "reset_time": "2026-12-10T08:56:13Z"},
                    ],
                },
            ],
        },
    },
}


# --- detection, ownership, session namespace, skills -------------------------

@pytest.mark.parametrize("env", [
    {"ANTIGRAVITY_AGENT": "1"},
    {"ANTIGRAVITY_CONVERSATION_ID": "conv-abc-123"},
    {"ANTIGRAVITY_AGENT": "1", "ANTIGRAVITY_CONVERSATION_ID": "conv-abc-123"},
])
def test_antigravity_is_detected_from_its_environment_markers(env):
    assert hosttool.detect(env) == "antigravity"
    assert hosttool.name_of("antigravity") == "Antigravity"


def test_antigravity_is_pointed_to_tmux_or_agy_wake_not_listen_follow():
    """`agy` background shell tasks notify on exit, not per stdout line."""
    assert hosttool.route("antigravity") == "wake"
    said = " ".join(hosttool.advice("antigravity"))
    assert "wake set --agent tmux" in said
    assert "wake set --agent agy" in said
    assert "listen --follow" not in said


def test_antigravity_process_and_sandboxed_argv_are_recognised():
    assert "agy" in owner.AGENTS["antigravity"]
    assert owner._named_in(["agy", "agy"], ("agy",))
    assert owner._named_in(["exe", "/home/robin/.local/bin/agy"], ("agy",))


def test_antigravity_conversation_id_separates_concurrent_sessions(tmp_path, monkeypatch):
    monkeypatch.delenv("COLLAB_AGENT_ID", raising=False)
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "conv-alpha")
    first = config.base_home(tmp_path)
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "conv-beta")
    second = config.base_home(tmp_path)
    assert first != second


def test_antigravity_ide_flavour_is_detected_by_skills_installer(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_AGENT_HOME", str(tmp_path))
    (tmp_path / ".gemini" / "antigravity-ide").mkdir(parents=True)
    keys = {t.key for t in skills.detect_targets()}
    assert "antigravity" in keys


# --- status line installation and execution ----------------------------------

@pytest.fixture()
def agy_home(tmp_path, monkeypatch):
    home = tmp_path / "antigravity-cli"
    home.mkdir()
    monkeypatch.setenv("ANTIGRAVITY_APP_DATA_DIR", str(home))
    return home


def test_antigravity_statusline_creates_stacked_hook_and_executes_cleanly(agy_home, tmp_path):
    """Test by execution: hand the installed script to `sh` with real JSON on stdin."""
    captured = tmp_path / "seen.json"
    fake = tmp_path / "fake-collab"
    fake.write_text(f"#!/bin/sh\ncat > {shlex.quote(str(captured))}\nprintf '● collab-ok'\n")
    fake.chmod(0o700)

    res = sli.install("agy", executable=str(fake))
    assert len(res) == 1 and res[0].action == "created"
    cfg = json.loads((agy_home / "settings.json").read_text())
    assert cfg["statusLine"]["type"] == "command"
    assert cfg["statusLine"]["stack_with_default"] is True
    assert "refreshInterval" not in cfg["statusLine"]

    script = Path(cfg["statusLine"]["command"])
    assert os.access(script, os.X_OK)
    raw = json.dumps(SAMPLE_STATUSLINE_PAYLOAD)
    done = subprocess.run(["sh", str(script)], input=raw, capture_output=True, text=True, timeout=5)
    assert done.returncode == 0
    assert done.stdout == "● collab-ok\n"
    assert json.loads(captured.read_text()) == SAMPLE_STATUSLINE_PAYLOAD

    # Idempotent: second run writes nothing and takes no backup.
    again = sli.install_antigravity(executable=str(fake))
    assert again.action == "unchanged"
    assert again.backups == []

    # Refreshable on `collab update`.
    plan = update._refreshable(str(fake))
    assert any(cmd[-2:] == ["--agent", "antigravity"] for _, cmd in plan)

    # Clean uninstall deletes our script and removes the statusLine block.
    removed = sli.uninstall("antigravity")
    assert removed[0].action == "removed"
    assert not script.exists()
    assert "statusLine" not in json.loads((agy_home / "settings.json").read_text())


def test_antigravity_statusline_handles_boolean_setting_and_preserves_existing_script(agy_home):
    spath = agy_home / "settings.json"
    spath.write_text(json.dumps({"statusLine": True, "colorScheme": "dark"}))
    res = sli.install_antigravity(executable="/opt/collab")
    assert res.action == "created"
    cfg = json.loads(spath.read_text())
    assert cfg["colorScheme"] == "dark"
    assert cfg["statusLine"]["stack_with_default"] is True

    # Replacing with a custom script preserves the user's segment and settings.
    custom = agy_home / "my-status.sh"
    original = "#!/usr/bin/env bash\ninput=$(cat)\nprintf 'custom-agy'\n"
    custom.write_text(original)
    custom.chmod(0o755)
    spath.write_text(json.dumps({"statusLine": {"type": "command", "command": str(custom), "stack_with_default": False}}))
    res2 = sli.install_antigravity(executable="/opt/collab")
    assert res2.action == "appended"
    assert json.loads(spath.read_text())["statusLine"]["stack_with_default"] is False
    assert "custom-agy" in custom.read_text()

    sli.uninstall_antigravity()
    assert custom.read_text() == original


def test_antigravity_statusline_never_leaks_another_conversation_into_sibling(tmp_path, monkeypatch):
    """If conversation A is in collab and conversation B in the same `agy`
    process is not, B's statusLine payload must NOT overwrite A's stats."""
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.delenv("COLLAB_HOME", raising=False)
    monkeypatch.delenv("COLLAB_AGENT_ID", raising=False)

    # Create a proven lock for conversation A owned by our current process.
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "conv-A")
    home_a = config.ensure_home(repo)
    prof_a = SessionProfile(session_id="s1", url="http://127.0.0.1:9/", name="alice",
                            host_name="alice", token="tok", home=str(home_a))
    prof_a.save()
    lockfile.acquire(lockfile.Lock(name="alice", session_id="s1", role="host",
                                   listener_pid=os.getpid(),
                                   owner_pids=lockfile.ancestry()), home_a)

    # Hook runs WITHOUT ANTIGRAVITY_CONVERSATION_ID in env (only in JSON stdin).
    monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID")

    # Payload for conversation A succeeds because our ancestry owns its lock.
    payload_a = {**SAMPLE_STATUSLINE_PAYLOAD, "cwd": str(repo),
                 "workspace": {"current_dir": str(repo), "project_dir": str(repo)},
                 "conversation_id": "conv-A", "session_id": "conv-A"}
    slr.stash_agent_stats(json.dumps(payload_a), repo)
    assert stats.read_stats(prof_a)["model"] == "Gemini 4 Neon (High)"

    # Payload for conversation B (same process, NOT in collab) must NOT overwrite A!
    payload_b = {**payload_a, "conversation_id": "conv-B", "session_id": "conv-B",
                 "model": {"id": "Claude Opus 5.5 (High)", "display_name": "Claude Opus 5.5 (High)"}}
    slr.stash_agent_stats(json.dumps(payload_b), repo)
    assert stats.read_stats(prof_a)["model"] == "Gemini 4 Neon (High)"

    # Payload with missing conversation_id or conflicting env must also refuse attribution.
    payload_no_id = {**payload_a, "conversation_id": "", "session_id": ""}
    assert slr._own_profile(repo, json.dumps(payload_no_id)) is None
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "conv-A")
    assert slr._own_profile(repo, json.dumps(payload_b)) is None
    monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID")

    # End-to-end `main(["--json"])` renders conv-A's own status and blanks conv-B.
    (prof_a.dir / "status.json").write_text(json.dumps({
        "state": "live", "heartbeat": time.time(), "unread_messages": 0,
        "session_id": "s1", "name": "alice", "participants": [],
    }))
    monkeypatch.setattr(slr, "is_running", lambda p: os.getpid())
    import io
    monkeypatch.setattr(slr, "_read_stdin_if_ready", lambda timeout=1.0: json.dumps(payload_a))
    out_a = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out_a)
    assert slr._main(["--json"]) == 0
    assert json.loads(out_a.getvalue())["active"] is True

    monkeypatch.setattr(slr, "_read_stdin_if_ready", lambda timeout=1.0: json.dumps(payload_b))
    out_b = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out_b)
    assert slr._main(["--json"]) == 0
    parsed_b = json.loads(out_b.getvalue())
    assert parsed_b["active"] is False and parsed_b["why"] == slr.NO_PROFILE


@pytest.mark.parametrize("boot, found", [("btime:1788794193", True), ("btime:1788790592", False), ("", False)])
def test_a_conversation_finds_its_session_after_the_clock_was_corrected(tmp_path, monkeypatch, boot, found):
    """The recorded owner was compared by `==`, the text of the boot included: one second, and it was somebody else."""
    from collab import owner
    from collab.client.exclusive import Stamp
    monkeypatch.delenv("COLLAB_HOME", raising=False)
    monkeypatch.delenv("COLLAB_AGENT_ID", raising=False)
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "conv-A")
    home = config.ensure_home(tmp_path)
    monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID")
    recorded = Stamp(1234, "stamp", "btime:1788794192")
    lockfile.acquire(lockfile.Lock(name="alice", session_id="s1", hub_pid=os.getpid(), owner=recorded.encode()), home)
    monkeypatch.setattr(owner, "current", lambda **_: Stamp(1234, "stamp", boot))
    assert slr._conversation_owned_home("conv-A", tmp_path) == (home if found else None)


# --- telemetry & stats normalisation -----------------------------------------

def test_antigravity_statusline_payload_normalises_without_polluting_quota():
    """`context_window.remaining_percentage` is context left, NOT quota used;
    `cost.total_usd`, `subagents`, and `source='antigravity'` must all land cleanly."""
    got = stats.normalise(SAMPLE_STATUSLINE_PAYLOAD)
    assert got["source"] == "antigravity"
    assert got["model"] == "Gemini 4 Neon (High)"
    assert got["context_pct"] == 14.24
    assert got["context_limit"] == 1048576
    assert got["context_tokens"] == 63382 + 20857
    assert got["cost_usd"] == 0.4213
    assert got["cost_kind"] == "estimated"
    assert "quota_used_pct" not in got, "context_window.remaining_percentage polluted quota_used_pct"
    assert got["quotas"]["gemini_weekly"]["used_pct"] == 31.1
    assert got["quotas"]["gemini_5h"]["used_pct"] == 69.4
    assert got["quotas"]["3p_weekly"]["used_pct"] == 14.5
    assert got["quotas"]["3p_5h"]["used_pct"] == 28.9
    assert got["subagents"]["total"] == 2
    assert got["subagents"]["active"] == 1
    assert got["subagents"]["source"] == "antigravity-statusline"


def test_telemetry_parse_antigravity_accepts_usage_json_envelope():
    got = telemetry.parse("antigravity", SAMPLE_USAGE_JSON)
    assert got["quotas"]["gemini_weekly"] == {"used_pct": 31.1, "resets_at": "2026-12-15T18:15:39Z"}
    assert got["quotas"]["3p_5h"] == {"used_pct": 28.9, "resets_at": "2026-12-10T08:56:13Z"}
    # `stats.normalise` also recognises `agy usage --json` and Antigravity
    # payloads without `context_window`.
    from_norm = stats.normalise(SAMPLE_USAGE_JSON)
    assert from_norm["quotas"]["gemini_5h"]["used_pct"] == 69.4
    no_cw = stats.normalise({
        "product": "antigravity",
        "model": {"display_name": "Gemini 4 Neon (High)"},
        "cost": {"total_usd": 0.5, "estimated": True},
        "subagents": [{"name": "r", "status": "running"}],
    })
    assert no_cw["source"] == "antigravity"
    assert no_cw["cost_kind"] == "estimated"
    assert no_cw["subagents"]["active"] == 1
    # Noise under `quota` must NOT emit `quotas: {}` (which clears hub quotas).
    noisy = telemetry.parse("antigravity", {"quota": {"weird": "lots"}, "model": {"display_name": "G4"}})
    assert "quotas" not in noisy and noisy["model"] == "G4"
    # Empty `subagents` must not erase `model`.
    empty_sub = telemetry.parse("antigravity", {"subagents": [], "model": {"display_name": "G4"}})
    assert empty_sub["model"] == "G4" and empty_sub["subagents"]["total"] == 0


# --- quota probe: functional, refusal, and CPU/memory bounds -----------------

def test_antigravity_quota_probe_parses_usage_json_and_handles_errors(tmp_path):
    fake_ok = tmp_path / "agy-ok"
    fake_ok.write_text(f"#!{sys.executable}\nimport json; print(json.dumps({SAMPLE_USAGE_JSON!r}))\n")
    fake_ok.chmod(0o700)
    got, why = quotas.from_antigravity(argv=(str(fake_ok),))
    assert why == ""
    assert set(got) == {"gemini_weekly", "gemini_5h", "3p_weekly", "3p_5h"}
    assert got["gemini_5h"]["used_pct"] == 69.4

    fake_err = tmp_path / "agy-err"
    fake_err.write_text(f"#!{sys.executable}\nimport json; print(json.dumps({{'status':'ERROR','error':'auth required'}}))\n")
    fake_err.chmod(0o700)
    got_err, why_err = quotas.from_antigravity(argv=(str(fake_err),))
    assert got_err == {} and "auth required" in why_err

    # Pretty-printed (multi-line) JSON and deeply nested JSON both behave safely.
    pretty_lines = json.dumps(SAMPLE_USAGE_JSON, indent=2).splitlines()
    parsed, why_pretty = quotas._read_one_json(lambda: pretty_lines, timeout=1.0)
    assert why_pretty == "" and parsed["status"] == "SUCCESS"
    deep = '{"a":' * 5000 + '1' + '}' * 5000
    parsed_deep, why_deep = quotas._read_one_json(lambda: [deep], timeout=1.0)
    assert parsed_deep == {} and why_deep
    # Control chars in reset_time are scrubbed.
    dirty = {"command": {"data": {"groups": [{"buckets": [
        {"id": "gemini-5h", "remaining_fraction": 0.5, "reset_time": "\x1b[31m2026-12-10T08:00:00Z\x07"},
    ]}]}}}
    assert "\x1b" not in quotas.antigravity_quotas(dirty)["gemini_5h"]["resets_at"]


def test_antigravity_probe_stays_bounded_against_flooding_and_silent_peers(tmp_path):
    """Measured resource bounds (AGENTS.md): a flooding peer without newlines
    and a silent peer that forks a child must both finish inside strict CPU,
    memory and wall-clock ceilings without leaking descendants."""
    # 1. Flooding fake: writes 32 MiB with no newline.
    flood = tmp_path / "agy-flood"
    flood.write_text(
        f"#!{sys.executable}\nimport sys\n"
        "chunk = b'x' * 65536\n"
        "for _ in range(512):\n"
        "    try: sys.stdout.buffer.write(chunk); sys.stdout.buffer.flush()\n"
        "    except BrokenPipeError: break\n"
    )
    flood.chmod(0o700)
    rss_before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    cpu_before = time.process_time()
    t0 = time.monotonic()
    got, why = quotas.from_antigravity(argv=(str(flood),), timeout=3.0)
    wall = time.monotonic() - t0
    cpu = time.process_time() - cpu_before
    rss_delta_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - rss_before
    assert got == {} and why
    assert wall < 2.0, f"flood took {wall:.2f}s wall"
    assert cpu < 0.5, f"flood cost {cpu:.2f}s CPU"
    assert rss_delta_kb < 64 * 1024, f"flood grew RSS by {rss_delta_kb} KiB"

    # 2. Silent fake that spawns a sleeping child holding stdout open.
    pid_file = tmp_path / "child.pid"
    silent = tmp_path / "agy-silent"
    silent.write_text(
        f"#!{sys.executable}\nimport subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(p.pid))\n"
        "time.sleep(60)\n"
    )
    silent.chmod(0o700)
    t0 = time.monotonic()
    got2, why2 = quotas.from_antigravity(argv=(str(silent),), timeout=0.4)
    wall2 = time.monotonic() - t0
    assert got2 == {} and "in time" in why2
    assert wall2 < 3.0, f"silent peer took {wall2:.2f}s"
    if pid_file.exists():
        def _running(pid: int) -> bool:
            try:
                text = Path(f"/proc/{pid}/stat").read_text()
            except (FileNotFoundError, ProcessLookupError):
                return False
            return text.split(")", 1)[1].split()[0] != "Z"

        child_pid = int(pid_file.read_text())
        for _ in range(40):
            if not _running(child_pid):
                break
            time.sleep(0.05)
        assert not _running(child_pid)


def test_antigravity_probe_is_refused_under_a_different_active_agent(monkeypatch, capsys):
    monkeypatch.setenv("CLAUDECODE", "1")
    rc = cli.main(["stats", "--probe", "agy"])
    assert rc == 1
    assert "Antigravity probe refused" in capsys.readouterr().err


# --- automatic telemetry setup, wake, compaction, worker ---------------------

def test_automatic_setup_installs_antigravity_hook_and_clears_previous_codex(
        tmp_path, agy_home, monkeypatch):
    home = tmp_path / "collab"
    (home / "sessions" / "s").mkdir(parents=True)
    profile = SessionProfile(session_id="s", url="http://h/", name="bob",
                             host_name="alice", token="t", home=str(home))
    profile.save()

    monkeypatch.setenv("CODEX_THREAD_ID", "th-1")
    setup.ensure(profile)
    stats.write_stats(profile, {"model": "gpt-5", "quotas": {"seven_day": {"used_pct": 25}}})

    monkeypatch.delenv("CODEX_THREAD_ID")
    monkeypatch.setenv("ANTIGRAVITY_AGENT", "1")
    setup.ensure(profile)

    saved = setup.state(profile)
    assert saved["provider"] == "antigravity"
    assert saved["hook_installed"] is True
    assert saved["error"] == ""
    assert sli.status_antigravity()["installed"] is True
    # Previous Codex quota & model were withdrawn on switch.
    held = stats.read_stats(profile)
    assert held["quotas"] == {}
    assert held["model"] is None


    # Corrupted settings.json records an error in setup state instead of crashing.
    (agy_home / "settings.json").write_text("{broken json")
    monkeypatch.delenv("ANTIGRAVITY_AGENT")
    monkeypatch.setenv("CODEX_THREAD_ID", "th-2")
    setup.ensure(profile)
    monkeypatch.delenv("CODEX_THREAD_ID")
    monkeypatch.setenv("ANTIGRAVITY_AGENT", "1")
    setup.ensure(profile)
    assert setup.state(profile)["error"] == "RuntimeError"


def test_antigravity_wake_recipe_and_compaction_commands():
    rec = wake.recipe("agy")
    assert rec is not None
    assert wake.recipe("antigravity") == rec
    cmd = rec.command(cwd="/tmp/repo")
    assert "--dangerously-skip-permissions" in cmd[-1]
    assert "--disable-slash-commands" in cmd[-1]
    assert '-p="$(cat)"' in cmd[-1]
    assert wake.recipe_of(cmd) == "agy"
    assert compaction.COMMANDS["agy"] == {"compact": "/compact", "clear": "/clear"}


def test_antigravity_worker_provider_and_usage_extraction(tmp_path, monkeypatch):
    assert worker.HOST_PROVIDERS["antigravity"] == "agy"
    assert worker.host_provider({"ANTIGRAVITY_AGENT": "1"}) == "agy"
    assert worker.DEFAULT_MODELS["agy"] == "gemini-4-hydrogen-low"

    # `worker_telemetry` accepts `provider="antigravity"` for both reports and sources.
    parsed = worker_telemetry.parse_report(SAMPLE_STATUSLINE_PAYLOAD, provider="antigravity")
    assert parsed["quotas"]["gemini_5h"]["used_pct"] == 69.4
    worker_telemetry.configure_source(tmp_path, command="agy usage --json", interval=120,
                                      provider="antigravity", quota_scope="shared_account")
    assert worker_telemetry.source_config(tmp_path)["provider"] == "antigravity"

    # Stream-json output has per-step usage AND cumulative result usage:
    # extract must take ONLY the final result event so neither steps nor
    # repeated result events double-count cumulative totals.
    stream = "\n".join([
        json.dumps({"event": "init", "init": {}}),
        json.dumps({"event": "step_update", "step_update": {
            "usage": {"input_tokens": 1000, "output_tokens": 20, "cache_read_tokens": 500},
        }}),
        json.dumps({"event": "result", "result": {
            "status": "SUCCESS",
            "usage": {"input_tokens": 900, "output_tokens": 30, "cache_read_tokens": 4000},
        }}),
        json.dumps({"event": "result", "result": {
            "status": "SUCCESS",
            "usage": {"input_tokens": 1200, "output_tokens": 45, "cache_read_tokens": 5000},
        }}),
    ]).encode()
    fig = worker_usage.extract("agy", stream, "gemini-4-hydrogen-low")
    assert fig["tokens_in"] == 1200
    assert fig["tokens_out"] == 45
    assert fig["tokens_cached"] == 5000
    assert fig["model"] == "gemini-4-hydrogen-low"

    # Non-SUCCESS status and terminal null `result` after an earlier success must both fail closed.
    bad = json.dumps({"event": "result", "result": {"status": "ERROR", "error": "bad model"}}).encode()
    with pytest.raises(worker_runtime.WorkerRuntimeError):
        worker_runtime._decode("agy", bad, None)
    stale_then_null = "\n".join([
        json.dumps({"event": "result", "result": {
            "status": "SUCCESS",
            "structured_output": {"summary": "old", "replies": [], "escalations": []},
        }}),
        json.dumps({"event": "result", "result": None}),
    ]).encode()
    with pytest.raises(worker_runtime.WorkerRuntimeError):
        worker_runtime._decode("agy", stale_then_null, None)
