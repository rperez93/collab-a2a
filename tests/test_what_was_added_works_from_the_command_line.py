"""What was added this cycle, run the way a person runs it: from the command line.

Everything pushed for private rooms, report-then-verify, task dependencies,
the session mode, feedback marks and traces is held by unit tests and by
fakes at the command line. None of it had been run end to end. This file does:
a real hub, station and daemons in a private tmux, stub agent CLIs, and the
`collab` commands a person types – through the M1 World harness
(`test_an_agent_that_starts_collab_appears_once.World`), imported, not copied.

One module-scoped team: the person types a bare `collab` (one autostarted
codex stub, one on-demand slot for case 6), and two more people – ann and
bob – join it from their own state homes with `collab join --local`. Each case
names the fault it would catch. Where the PRODUCT is wrong the case is a
strict xfail with the reason, never a bent assertion.

Nothing is killed by pattern: the joined homes are stopped through
`collab kill --all` and `collab daemon stop`, then the World's own teardown.
"""
from __future__ import annotations

import json
import re
import secrets
import subprocess
import time
from pathlib import Path

import pytest

from collab.wake import RETRY_PAUSE
from test_an_agent_that_starts_collab_appears_once import _add_slots, _home_of, _world, agent_programs  # noqa: E402  (the M1 harness)

pytestmark = pytest.mark.skipif(
    not __import__("shutil").which("tmux") or not __import__("shutil").which("git"),
    reason="needs tmux and git")

TEAM = [{"slot": "builder", "agent": "codex"},
        {"slot": "helper", "agent": "codex", "launch": "on_demand"}]

#: Text that must never leave the person's own files: the brief (case 6) and
#: the free-text note (case 5).
BRIEF = "brief-text-" + secrets.token_hex(6)
NOTE = "my-own-words-" + secrets.token_hex(6)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    w = _world(tmp_path_factory, "added", TEAM)
    w.people = {}
    w.facts = {}
    # THE TRY STARTS HERE, before the first thing that can fail (see the loop
    # file's fixture: a failed setup left the World running).
    try:
        w._cmd = w.window("cmd", "/bin/sh")
        # TRACES ON BEFORE ANYTHING STARTS (case 6): a writer reads the setting
        # when it starts, so turning it on afterwards would test nothing.
        for key in ("diagnostics", "diagnostics_trace"):
            done = w.collab("config", key, "on")
            assert done.returncode == 0, done.stdout + done.stderr
        # No conversation worker here: `World.configure` turns it off for every
        # world whose case is not about it (case 10 is, with a failing stub reasoner).
        w.type("main:0", "collab")
        w.wait(lambda: "nothing has started" in w.screen(), "the preview", 30)
        w.tmux("send-keys", "-t", "main:0", "Enter")
        w.wait(lambda: "SINCE YOU LEFT" in w.screen(), "the dashboard", 150)
        w.wait(lambda: "builder" in w.marked(), "the builder's window", 60)
        w.session = w.sessions()[0]
        w.me = w.person()
        for name in ("ann", "bob"):
            home = w.root / "people" / name / ".collab"
            home.mkdir(parents=True)
            w.people[name] = home          # BEFORE the join: a join that fails half way may leave a daemon
            joined = w.collab("join", "--local", w.session, "--name", name, "--home", str(home),
                              "--no-update-check", home=home)
            assert joined.returncode == 0, joined.stdout + joined.stderr
        w.wait(lambda: {"ann", "bob"} <= {p["name"] for p in w.roster(w.me)}, "ann and bob on the roster", 30)
        yield w
    finally:
        for home in w.people.values():
            subprocess.run([str(w.bin / "collab"), "kill", "--all"], env=dict(w.env, COLLAB_HOME=str(home)),
                           cwd=w.repo, capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
            for session in sorted((home / "sessions").glob("s_*")):
                if (session / "daemon.pid").exists():
                    subprocess.run([str(w.bin / "collab"), "daemon", "stop", "--session", session.name],
                                   env=dict(w.env, COLLAB_HOME=str(home)), cwd=w.repo,
                                   capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
        left = w.teardown()
        assert not left, f"processes outlived the test: {left}"


def run(world, *args, who=None, ok=True):
    """`collab ARGS` as `who` (None: the person who typed `collab`)."""
    home = world.me if who is None else world.people[who]
    done = world.collab(*args, home=home)
    if ok:
        assert done.returncode == 0, f"collab {' '.join(args)} → {done.returncode}\n{done.stdout}{done.stderr}"
    return done


def task_id(output: str) -> str:
    found = re.findall(r"\bT_[0-9a-f]{6,}\b", output)
    assert found, output
    return found[0]


def tasks(world, who=None) -> dict[str, dict]:
    data = json.loads(run(world, "task", "list", "--json", who=who).stdout)
    rows = data.get("tasks", data) if isinstance(data, dict) else data
    return {t["id"]: t for t in rows}


def inbox(world, who=None) -> str:
    return run(world, "recv", "--peek", "--json", who=who).stdout


# ---- 1. private room ----------------------------------------------------------------------

def test_1_a_private_room_is_read_by_its_members_and_by_nobody_else(world):
    """Catches a private room whose lines, tasks or very name reach a non-member through the
    commands a person reads with, and a `--private` that silently made an OPEN room (R1)."""
    made = run(world, "rooms", "--create", "design", "--private", "--member", "ann")
    assert "design" in made.stdout and "NOT private" not in made.stdout, made.stdout
    secret = "design-secret-" + secrets.token_hex(4)
    run(world, "send", "--room", "design", secret)
    title = "design-task-" + secrets.token_hex(4)
    run(world, "task", "propose", title, "--room", "design")
    world.wait(lambda: secret in inbox(world, "ann"), "the line in ann's inbox", 30)
    # bob is in the session and hears the open room: a marker sent AFTER the
    # private line, so «bob has caught up» is known before «bob did not get it».
    marker = "open-marker-" + secrets.token_hex(4)
    run(world, "send", "--room", "general", marker)
    world.wait(lambda: marker in inbox(world, "bob"), "the open marker in bob's inbox", 30)
    assert secret not in inbox(world, "bob")
    repaired = run(world, "recv", "--repair", "--peek", "--json", who="bob")
    assert secret not in repaired.stdout, "the hub's history handed bob a private line"
    assert title in json.dumps(tasks(world, "ann")) and title not in json.dumps(tasks(world, "bob"))
    # A ROOM THAT IS NOT THERE: the hub stores a line for a room nobody made,
    # so a typo used to answer «sent to #desing» and reach no one. Refused at
    # the prompt, and nothing of it arrives anywhere. To bob a private room he
    # is not in is the same as no room: its name is not his to learn.
    lost = "to-nobody-" + secrets.token_hex(4)
    typo = run(world, "send", "--room", "desing", lost, ok=False)
    assert typo.returncode == 1 and "no room called 'desing'" in typo.stdout + typo.stderr
    hidden = run(world, "send", "--room", "design", lost, who="bob", ok=False)
    assert hidden.returncode == 1 and "no room called 'design'" in hidden.stdout + hidden.stderr
    after = "after-" + secrets.token_hex(4)
    run(world, "send", "--room", "general", after)
    world.wait(lambda: after in inbox(world, "ann"), "the later line in ann's inbox", 30)
    assert lost not in inbox(world, "ann") and lost not in inbox(world, "bob")
    assert title not in run(world, "task", "list", who="bob").stdout
    assert "design" in run(world, "rooms").stdout and "design" in run(world, "rooms", who="ann").stdout
    assert "design" not in run(world, "rooms", who="bob").stdout
    taken = run(world, "rooms", "--create", "general", "--private", "--member", "ann", ok=False)
    assert taken.returncode == 1, taken.stdout + taken.stderr
    assert "is NOT private" in taken.stdout + taken.stderr


# ---- 2. report then verify ----------------------------------------------------------------

def test_2_completing_reports_and_only_someone_else_can_verify(world):
    """Catches `complete` closing a task on its owner's word alone, an owner verifying their
    own report, and a verification by someone else that does not close it."""
    tid = task_id(run(world, "task", "propose", "verify-me-" + secrets.token_hex(3), who="ann").stdout)
    run(world, "task", "claim", "--id", tid, who="ann")
    done = run(world, "task", "complete", "--id", tid, who="ann")
    assert "reported" in done.stdout, done.stdout
    assert tid in run(world, "task", "list", who="ann").stdout
    assert tasks(world, "ann")[tid]["state"] != "TASK_STATE_COMPLETED"
    own = run(world, "task", "verify", "--id", tid, "--result", "verified", who="ann", ok=False)
    assert own.returncode != 0, own.stdout
    assert tasks(world, "ann")[tid]["state"] != "TASK_STATE_COMPLETED"
    run(world, "task", "verify", "--id", tid, "--result", "verified", who="bob")
    world.wait(lambda: tasks(world, "ann")[tid]["state"] == "TASK_STATE_COMPLETED", "the task to close", 15)


# ---- 3. dependencies ----------------------------------------------------------------------

def _line_of(world, tid):
    return next((ln for ln in run(world, "task", "list", who="ann").stdout.splitlines() if tid in ln), "")


def test_3_a_dependent_task_says_what_it_waits_for_until_that_is_verified(world):
    """Catches a dependency the board does not show, and one it goes on showing after the
    task it named is verified."""
    first = task_id(run(world, "task", "propose", "first-" + secrets.token_hex(3), who="ann").stdout)
    proposed = run(world, "task", "propose", "second-" + secrets.token_hex(3), "--depends-on", first, who="ann")
    second = task_id(proposed.stdout.replace(first, ""))
    world.facts["dependency_proposal"] = proposed.stdout
    assert "waits for" in _line_of(world, second), _line_of(world, second)
    run(world, "task", "claim", "--id", first, who="ann")
    run(world, "task", "complete", "--id", first, who="ann")
    run(world, "task", "verify", "--id", first, "--result", "verified", who="bob")
    world.wait(lambda: "waits for" not in _line_of(world, second), "the board to stop saying «waits for»", 15)


def test_3b_proposing_a_dependent_task_says_at_once_what_it_waits_for(world):
    """Catches a proposer told nothing about the dependency they just declared."""
    assert "waits for" in world.facts["dependency_proposal"], world.facts["dependency_proposal"]


# ---- 4. mode --------------------------------------------------------------------------------

def test_4_the_mode_is_shown_and_cannot_be_changed_without_an_approval_surface(world):
    """Catches a mode change that goes through without a human gesture, and a refusal that
    still moves the policy revision."""
    shown = run(world, "mode")
    found = re.search(r"shared mode · policy revision (\d+)", shown.stdout)
    assert found, shown.stdout
    refused = run(world, "mode", "set", "single", ok=False)
    assert refused.returncode == 1, refused.stdout + refused.stderr
    assert "no strong-approval key is enrolled" in refused.stdout + refused.stderr
    assert f"shared mode · policy revision {found.group(1)}" in run(world, "mode").stdout


# ---- 5. feedback ----------------------------------------------------------------------------

def test_5_a_feedback_mark_is_listed_drafted_as_the_persons_and_kept_out_of_traces(world):
    """Catches a mark that is not listed, a draft without the person's note marked as theirs,
    and a note copied into a trace file."""
    world.wait(lambda: inbox(world).strip(), "an event in the person's inbox", 30)
    run(world, "feedback", "slow", "--last", "--note", NOTE)
    assert "slow" in run(world, "feedback", "list").stdout.lower()
    draft = run(world, "feedback", "draft").stdout
    assert "SLOW" in draft and f"Note (yours, free text): «{NOTE}»" in draft, draft
    traces = [p for p in world.root.rglob("*.jsonl") if "diagnostics" in p.parts]
    assert traces, "no trace files to check"
    leaked = [str(p) for p in traces if NOTE in p.read_text(errors="replace")]
    assert not leaked, f"the person's note was written into trace files: {leaked}"


def test_5b_the_issue_draft_carries_the_feedback_section(world):
    """Catches an issue draft that fails, or that leaves out the person's marks."""
    issue = run(world, "issue", "draft")
    text = issue.stdout
    written = re.findall(r"(/\S+\.md)", text)
    if written and Path(written[-1]).exists():
        text += Path(written[-1]).read_text()
    assert "Feedback: SLOW" in text, text[-2000:]


# ---- 6. traces ------------------------------------------------------------------------------

def test_6_a_launch_is_reported_successful_and_the_export_carries_no_brief(world):
    """Catches a launch whose operation has no successful outcome in the report, and a
    brief copied into the report or the export."""
    op = world.facts["op"] = "op_" + secrets.token_hex(16)
    brought = world.shell("bring", "--slot", "helper", "--request", op, BRIEF, home=world.me)
    assert brought.returncode == 0, brought.stdout
    world.wait(lambda: (m := world.marked().get("helper")) and m.get("stamp"), "the helper's window", 120)
    report = run(world, "logs", "report")
    found = re.search(r"Operations (\d+) \(success (\d+), failed (\d+)", report.stdout)
    assert found and int(found.group(2)) >= 1, report.stdout
    out = world.root / "export.jsonl"
    run(world, "logs", "export", "-o", str(out))
    exported = out.read_text()
    assert BRIEF not in exported and BRIEF not in report.stdout
    traced = [str(p) for p in world.root.rglob("*.jsonl")
              if "diagnostics" in p.parts and BRIEF in p.read_text(errors="replace")]
    assert not traced, f"the brief was written into trace files: {traced}"
    world.facts["export"] = exported


def test_6b_the_default_export_holds_the_command_the_hub_and_the_station_in_causal_order(world):
    """Catches a default report that hears only one writer of a launch – it read the
    session's inbox.jsonl instead of its diagnostics/ (fixed in log_export._files) – and
    records whose links contradict each other: a record naming a hub seq the hub never
    recorded, or one placed before the hub record it says it read.

    The command a person types records as proc `dashboard` (the closed PROCS
    vocabulary has no `cli`); the hub as `hub`; the station as `station`."""
    from collab.log_report import causal_order
    records = []
    for line in world.facts["export"].splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("op") == world.facts["op"]:
            records.append(record)
    procs = {r.get("proc") for r in records}
    assert {"dashboard", "hub", "station"} <= procs, sorted(map(str, procs))
    hub_seqs = {r["seq"] for r in records if r.get("proc") == "hub" and isinstance(r.get("seq"), int)}
    linked = [r for r in records if r.get("proc") != "hub" and isinstance(r.get("hub_seq"), int)]
    assert hub_seqs and linked, records
    assert {r["hub_seq"] for r in linked} <= hub_seqs, "a record names a hub seq the hub never recorded"
    ordered = causal_order(records)
    position = {id(r): i for i, r in enumerate(ordered)}
    for record in linked:
        hub = next(r for r in records if r.get("proc") == "hub" and r.get("seq") == record["hub_seq"])
        assert position[id(hub)] < position[id(record)], (hub, record)
    for instance in {(r.get("mach"), r.get("inst")) for r in records}:
        own = [r["lseq"] for r in ordered if (r.get("mach"), r.get("inst")) == instance]
        assert own == sorted(own), f"{instance}'s own records out of their lseq order: {own}"


# ---- 7. bring --wake, through the real station ------------------------------------

def test_7_a_wake_for_an_agent_whose_listener_is_stopped_says_unavailable(world):
    """Catches a wake reported as delivered to an agent nobody is listening for."""
    home, session = _home_of(world, "helper")
    env = dict(world.env, COLLAB_HOME=str(home))
    stop = subprocess.run([str(world.bin / "collab"), "daemon", "stop", "--session", session], env=env,
                          cwd=world.repo, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    assert stop.returncode == 0, stop.stdout + stop.stderr
    try:
        done = world.shell("bring", "--wake", "helper", "wake-brief-" + secrets.token_hex(4), home=world.me)
        said = done.stdout + done.stderr
        assert "unavailable" in said, said
    finally:
        subprocess.run([str(world.bin / "collab"), "daemon", "start", "--session", session], env=env,
                       cwd=world.repo, capture_output=True, timeout=60, stdin=subprocess.DEVNULL)


# ---- 8. collab start by an agent, traced -----------------------------------------------------

def test_8_an_agent_that_runs_collab_start_with_a_brief_leaves_no_brief_in_the_trace(world):
    """Catches a brief written into a trace file on the path an agent takes: `collab start
    --bring` typed by the builder, with diagnostics_trace on since before the session began."""
    _add_slots(world, {"slot": "extra", "agent": "codex", "launch": "on_demand"})
    brief = "start-brief-" + secrets.token_hex(6)
    builder = world.marked()["builder"]
    pid = int(builder["pid"])
    ran = world.stub_logs()[pid].count("RAN rc=")
    world.type(builder["pane"], f"!run collab start --slot extra --bring {brief}")
    log = world.wait(lambda: world.stub_logs()[pid].count("RAN rc=") > ran and world.stub_logs()[pid],
                     "the builder's collab start to return", 150)
    last = log.rsplit("RAN rc=", 1)[1]
    assert last.startswith("0"), last[:3000]
    world.wait(lambda: (m := world.marked().get("extra")) and m.get("stamp"), "the extra agent", 120)
    traces = [p for p in world.root.rglob("*.jsonl") if "diagnostics" in p.parts]
    assert any('"v": 2' in p.read_text(errors="replace") for p in traces), "tracing recorded nothing"
    leaked = [str(p) for p in traces if brief in p.read_text(errors="replace")]
    assert not leaked, f"the brief was written into trace files: {leaked}"


# ---- 9. bring --to, last: the waker paces notices ------------------------------------------

def test_9_a_brief_given_with_bring_to_reaches_that_agent_once(world):
    """Catches `collab bring --to` delivering nothing, delivering twice, or delivering to the
    wrong agent: the builder's pane hears the brief once, the helper's not at all."""
    brief = "to-brief-" + secrets.token_hex(6)
    builder, helper = int(world.marked()["builder"]["pid"]), int(world.marked()["helper"]["pid"])
    done = world.shell("bring", "--to", "builder", brief, home=world.me)
    assert done.returncode == 0, done.stdout
    delivered = f'"text": "{brief}'
    # THE WAKER'S OWN PACE, read rather than guessed: one notice per `min_gap`
    # (90 s by default) after a `settle`, counted from the agent's last wake –
    # which was its arrival. Last in the file so most of that has passed.
    home, session = _home_of(world, "builder")
    wake = home / "sessions" / session / "wake"
    config = json.loads((wake / "config.json").read_text())
    try:            # absent until the waker has delivered once: then nothing paces it yet
        last = json.loads((wake / "state.json").read_text()).get("delivered_at") or time.time()
    except FileNotFoundError:
        last = time.time()
    # AND ONE TRY THAT COMES TO NOTHING: a prompt that is not free, or a pane that does not answer in time beside other
    # programs, is tried again after `RETRY_PAUSE`, 120 s. Without it one such try was past the bound of 129 s, whatever
    # came after. OPEN: this failed once, on 2026-12-27 in a run of 46 minutes, «timed out after 128.979 s», and WHY is not
    # known: that run left nothing to read. LIKELIER than such a try: the stub kept the last 4,000 characters of what its
    # agent read, one such reading was 11,578, and a brief that stood before those was there and could not be found. It is
    # kept whole now, and what the stub and the waker say is in the message if it fails again. No limit of the hub's was met.
    bound = max(0.0, last + config["min_gap"] + config["settle"] - time.time()) + RETRY_PAUSE + 30
    try:
        world.wait(lambda: delivered in world.stub_logs().get(builder, ""), "the brief in the builder's pane", bound)
    except AssertionError as late:
        said = {f.name: f.read_text(errors="replace")[-600:] for f in (wake / "state.json", wake / "in-the-way.json", wake.parent / "daemon.log") if f.exists()}
        said["the stub"] = world.stub_logs().get(builder, "")[-6000:]
        raise AssertionError(f"{late}\n{json.dumps(said, indent=1)}") from None
    assert world.stub_logs()[builder].count(delivered) == 1, world.stub_logs()[builder][-3000:]
    assert brief not in world.stub_logs().get(helper, "")


# ---- 10. a brief to an agent whose worker fails every turn ------------------------------------

def test_10_a_brief_to_an_agent_whose_worker_fails_reaches_it_or_says_it_is_held(tmp_path_factory):
    """Catches «brief delivered» said of a brief the agent will never see.

    Its own world, because it is ABOUT the worker: worker_auto_start on, and
    every reasoner program a stub that fails every turn (`World(reasoner=
    "fail")`) – never a missing program, never a real one. Either the brief
    reaches the builder's pane (an ordinary wake as the fallback) or the
    command says plainly that a worker needing recovery holds it."""
    world = _world(tmp_path_factory, "w1", [{"slot": "builder", "agent": "codex"}], reasoner="fail")
    try:
        world.window("cmd", "/bin/sh")
        world.type("main:0", "collab")
        world.wait(lambda: "nothing has started" in world.screen(), "the preview", 30)
        world.tmux("send-keys", "-t", "main:0", "Enter")
        world.wait(lambda: "SINCE YOU LEFT" in world.screen(), "the dashboard", 150)
        builder = world.wait(lambda: (m := world.marked().get("builder")) and m.get("stamp") and m,
                             "the builder's window", 60)
        home, session = _home_of(world, "builder")
        state = home / "sessions" / session
        # THE WAKER'S PACE, shortened through its own front door (`collab wake
        # set`, the same command it is armed with): ninety seconds between
        # notices would make this case wait out a gap, not test a delivery.
        armed = json.loads((state / "wake" / "config.json").read_text())
        reset = world.collab("wake", "set", "--yes", "--settle", "1", "--min-gap", "5", "--",
                             *armed["command"], home=home)
        assert reset.returncode == 0, reset.stdout + reset.stderr
        # THE PREMISE, established first and checked: the worker takes a turn
        # when a chat arrives; that turn – the stub reasoner – fails, and the
        # agent is told once that its worker needs recovery. Only THEN the
        # brief: a brief that arrived with the first failure rode in on that
        # one notice, which is not the case a person meets an hour later.
        pid = int(builder["pid"])
        sent = world.collab("send", "--to", "builder", "hello-" + secrets.token_hex(3), home=world.person())
        assert sent.returncode == 0, sent.stdout + sent.stderr
        world.wait(lambda: (state / "worker.log").exists() and '"outcome": "failed"' in
                   (state / "worker.log").read_text(), "the builder's worker to fail its turn", 60)
        world.wait(lambda: "worker needs" in world.stub_logs().get(pid, "").split("START", 1)[-1]
                   and "RECV" in world.stub_logs().get(pid, ""), "the one recovery notice, read", 60)
        brief = "held-brief-" + secrets.token_hex(6)
        said = world.shell("bring", "--to", "builder", brief, home=world.person())
        text = said.stdout + said.stderr
        if "recovery" in text or "held" in text:
            assert "brief delivered" not in text, text
            return
        world.wait(lambda: f'"text": "{brief}' in world.stub_logs().get(pid, ""),
                   f"the brief in the builder's pane (the command said: {text.strip()!r})", 60)
    finally:
        left = world.teardown()
        assert not left, f"processes outlived the test: {left}"


def test_11_no_agent_program_outside_the_stubs_is_reachable_from_a_test_world(tmp_path_factory):
    """Catches a test world from which the REAL `codex` or `claude` could be started: every
    agent and reasoner program name resolves on its PATH to the world's stubs or to nothing,
    and the guard fails a world that does not – checked by planting one."""
    import shutil
    from test_an_agent_that_starts_collab_appears_once import World
    names = agent_programs()
    assert {"codex", "claude"} <= names, sorted(names)
    world = World(tmp_path_factory.mktemp("guard"))
    for program in names:
        where = shutil.which(program, path=world.env["PATH"])
        assert where is None or Path(where).resolve().is_relative_to(world.stubs.resolve()), (program, where)
    elsewhere = world.root / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "codex").write_text("#!/bin/sh\nexit 0\n")
    (elsewhere / "codex").chmod(0o755)
    world.env["PATH"] = f"{elsewhere}:{world.env['PATH']}"
    with pytest.raises(pytest.fail.Exception, match="real agent CLI"):
        world.guard_programs()


# ---- 12. a launch requested by a participant on the hub's SECURE local route -----------------

def test_12_a_participant_on_the_secure_local_route_can_bring_a_teammate(tmp_path_factory):
    """Catches D1: a participant whose route is the hub's secure local URL – https on
    loopback with the hub's own certificate – having every launch it requests refused,
    because the session-policy read went out without the route's TLS options.

    The STATION cannot be put on that route: it accepts only the host's record
    in the private peers registry (`station._local_route`), and the same record
    makes every slot it joins prefer plain http (`routes.trusted_local`). A
    PARTICIPANT can: ann joins by the link from a registry that holds the same
    machine id and no host record, so `routes.after_join` takes the secure URL.
    Her `collab bring` then reads the session policy over TLS (launch_cli →
    station_forward.session_policy) before handing the request to the station
    the host's side already runs."""
    import shutil
    world = _world(tmp_path_factory, "tls", [{"slot": "builder", "agent": "codex"},
                                             {"slot": "solo", "agent": "codex", "launch": "on_demand"}])
    try:
        world._cmd = world.window("cmd", "/bin/sh")
        world.type("main:0", "collab")
        world.wait(lambda: "nothing has started" in world.screen(), "the preview", 30)
        world.tmux("send-keys", "-t", "main:0", "Enter")
        world.wait(lambda: "SINCE YOU LEFT" in world.screen(), "the dashboard", 150)
        world.wait(lambda: "builder" in world.marked(), "the builder", 60)
        link = world.collab("url", home=world.person())
        assert link.returncode == 0, link.stdout + link.stderr
        found = re.search(r"https?://\S+#\S+", link.stdout)
        assert found, link.stdout
        other = world.root / "peers-without-the-host"
        other.mkdir(mode=0o700)
        shutil.copy2(world.root / "peers" / "machine-id", other / "machine-id")
        ann = world.root / "people" / "ann" / ".collab"
        ann.mkdir(parents=True)
        env = dict(world.env, COLLAB_PEERS_DIR=str(other), COLLAB_HOME=str(ann))
        joined = subprocess.run([str(world.bin / "collab"), "join", found.group(0), "--name", "ann",
                                 "--home", str(ann), "--no-update-check"], env=env, cwd=world.repo,
                                capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
        assert joined.returncode == 0, joined.stdout + joined.stderr
        profile = next(ann.glob("sessions/s_*/profile.json"))
        url = json.loads(profile.read_text()).get("url", "")
        assert url.startswith("https://127.0.0.1:"), f"ann is not on the secure route: {url}"
        out, rc = world.root / "bring.out", world.root / "bring.rc"
        world.type(world._cmd, f"COLLAB_PEERS_DIR={other} COLLAB_HOME={ann} collab bring --slot solo"
                               f" 'brief: over tls' > {out} 2>&1 < /dev/null; echo $? > {rc}")
        brought = world.finished(out, rc, 150)
        assert "unreadable" not in brought.stdout and "could not be read" not in brought.stdout, brought.stdout
        assert brought.returncode == 0, brought.stdout
        world.wait(lambda: (m := world.marked().get("solo")) and m.get("stamp"), "the solo agent", 120)
    finally:
        for session in sorted((world.root / "people" / "ann" / ".collab" / "sessions").glob("s_*")):
            env = dict(world.env, COLLAB_HOME=str(world.root / "people" / "ann" / ".collab"))
            subprocess.run([str(world.bin / "collab"), "kill", "--all"], env=env, cwd=world.repo,
                           capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
            if (session / "daemon.pid").exists():
                subprocess.run([str(world.bin / "collab"), "daemon", "stop", "--session", session.name],
                               env=env, cwd=world.repo, capture_output=True, timeout=60,
                               stdin=subprocess.DEVNULL)
        left = world.teardown()
        assert not left, f"processes outlived the test: {left}"


# ---- 13. the outbox: a request made while the hub is down is sent once it is back ------------

def _recorded(world, name: str):
    """The stamp a process of this session's own record names – never found by pattern."""
    from collab.client.exclusive import decode, parse_stamp
    root = world.me / "sessions" / world.session
    if name == "hub":
        record = json.loads((root / "hub.json").read_text())
        stamp = decode(record.get("pid_stamp") or "")
        assert stamp is not None and stamp.pid == record.get("pid"), record.get("pid")
    else:
        stamp = parse_stamp((root / "daemon.pid").read_text())
    assert stamp.alive(), (name, stamp)
    return stamp


def _held_with_nothing_locked(world, stamp, home):
    """Stop the process, but not in the middle of a write. SIGSTOP comes at any moment; one that came inside a
    transaction on `operations.db` kept the lock for as long as the process was held, and `collab bring` ended with
    «database is locked» (seen once, on 2026-12-22)."""
    import os
    import signal
    import sqlite3
    import time

    def free(path):
        db = sqlite3.connect(path, timeout=0, isolation_level=None)
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("ROLLBACK")
            return True
        except sqlite3.OperationalError:
            return False
        finally:
            db.close()

    def held():
        os.kill(stamp.pid, signal.SIGSTOP)
        time.sleep(0.05)
        if all(free(path) for path in home.glob("*.db")):
            return True
        os.kill(stamp.pid, signal.SIGCONT)
        return False
    world.wait(held, "a moment at which the daemon writes nothing", 20)


def test_13_a_request_made_while_the_hub_is_down_waits_and_runs_once_when_it_is_back(world):
    """Catches a request lost because the hub was down when it was made, one started twice
    once the hub is back, or one that comes back under another id (S2.10's outbox).

    THE HOST'S DAEMON IS HELD (SIGSTOP, by its recorded stamp) for the outage.
    On the host's own machine it revives a hub that died within a reconnect
    cycle (`Daemon._revive_hub_if_host`) – the product working – so a hub
    merely stopped came back between `bring` and the resume in one run of two.
    Held, the hub stays down as it does for every guest whose host is
    elsewhere; the outbox is then read through its own API, since the held
    daemon writes no status. It is continued before anything else, always."""
    import os
    import signal
    from collab.client.operations import Outbox
    _add_slots(world, {"slot": "late", "agent": "codex", "launch": "on_demand"})
    daemon, hub = _recorded(world, "daemon"), _recorded(world, "hub")
    _held_with_nothing_locked(world, daemon, world.me / "sessions" / world.session)
    held = True
    try:
        os.kill(hub.pid, signal.SIGTERM)
        world.wait(lambda: not hub.alive(), "the hub to exit", 20)
        said = world.shell("bring", "--slot", "late", "brief: made while the hub was down", home=world.me)
        text = world.facts["outbox_said"] = said.stdout
        assert said.returncode != 0, text
        assert "no answer from the hub" in text, text
        op = re.search(r"(op_[0-9a-f]{32})", text)
        assert op, text
        op = op.group(1)
        box = Outbox(world.me / "sessions" / world.session)
        assert box.figures()["queued"] >= 1, box.figures()
        # AND WHERE A PERSON LOOKS: `collab status`, read straight from the
        # outbox file, so it answers with the daemon held and the hub down.
        shown = world.collab("status", "--json", home=world.me, timeout=60)
        assert shown.returncode == 0, shown.stdout + shown.stderr
        waiting = json.loads(shown.stdout).get("operations") or {}
        assert waiting.get("queued", 0) >= 1, shown.stdout
        line = world.collab("status", home=world.me, timeout=60).stdout
        assert "waiting to reach the hub" in line, line
        assert "late" not in world.marked()
        back = world.collab("host", "--resume", world.session, "--no-tunnel", "--no-update-check",
                            home=world.me, timeout=120)
        assert back.returncode == 0, back.stdout + back.stderr
    finally:
        if held:
            os.kill(daemon.pid, signal.SIGCONT)
    world.wait(lambda: (m := world.marked().get("late")) and m.get("stamp"), "the late agent", 120)
    world.wait(lambda: not box.figures()["queued"], "the outbox to drain", 30)
    slots = [s for s in world.station(world.session).get("slots", []) if s.get("slot") == "late"]
    assert len(slots) == 1 and slots[0].get("op_id") == op, slots
    assert len([row for row in world.panes().values() if row["slot"] == "late"]) == 1


def test_13b_the_answer_with_the_hub_down_says_the_request_stays_queued(world):
    """Catches a person told to repeat a request their daemon will send anyway."""
    said = world.facts.get("outbox_said", "")
    assert "stays queued" in said, said


# ---- 14. a recovered worker does not answer what the agent already read (R1) -----------------

def test_14_a_recovered_worker_does_not_answer_a_message_the_agent_already_read(tmp_path_factory):
    """Catches R1: a participant that reads by `collab recv` – the route of an agent
    following with `collab listen`, no wake armed – whose worker failed until it let
    go of the inbox. The agent reads a peer's message itself; then the worker
    recovers. Before the fix only the WAKE path moved the worker's cursor, so the
    recovered worker answered the same message again, in the participant's name.

    Its own world: the worker is the subject, with a reasoner switched mid-world
    (`World(reasoner="switch")`) – failing, then answering every event it is handed
    – and `worker_retry_delay` 1 s so the three failures that release the inbox
    take seconds, not the default minute and a half. The peer's second message
    proves the worker did recover and answer; the first must not be answered."""
    import subprocess as sp
    from collab import worker as worker_store
    world = _world(tmp_path_factory, "r1", [], reasoner="switch")
    homes = {}
    try:          # before the first step that can fail: a failed setup left the World running
        settings = json.loads((world.root / "config.json").read_text())
        settings.update(worker_retry_delay=1, worker_turn_gap=1)
        (world.root / "config.json").write_text(json.dumps(settings))
        (world.reasoners / "mode").write_text("fail")

        def as_(name, *args, extra=None, timeout=120):
            env = dict(world.env, COLLAB_HOME=str(homes[name]), **(extra or {}))
            return sp.run([str(world.bin / "collab"), *args], env=env, cwd=world.repo, capture_output=True,
                          text=True, timeout=timeout, stdin=sp.DEVNULL)
        homes["host"] = world.root / "people" / "host" / ".collab"
        homes["host"].mkdir(parents=True)
        hosted = as_("host", "host", "--no-tunnel", "--no-update-check", "--name", "host", "--home",
                     str(homes["host"]))
        assert hosted.returncode == 0, hosted.stdout + hosted.stderr
        session = next(homes["host"].glob("sessions/s_*")).name
        # ann's daemon is started from a codex-shaped environment: her worker
        # runs on that CLI, which here is the switched stub reasoner.
        for name, extra in (("ann", {"CODEX_THREAD_ID": "stub-thread"}), ("bob", {})):
            homes[name] = world.root / "people" / name / ".collab"
            homes[name].mkdir(parents=True)
            joined = as_(name, "join", "--local", session, "--name", name, "--home", str(homes[name]),
                         "--no-update-check", extra=extra)
            assert joined.returncode == 0, joined.stdout + joined.stderr
        ann_dir = homes["ann"] / "sessions" / session
        world.wait(lambda: (ann_dir / "worker.db").exists()
                   and (worker_store.Store(ann_dir).configuration() or {}).get("enabled"),
                   "ann's conversation worker", 60)
        first = "first-" + secrets.token_hex(4)
        assert as_("bob", "send", "--to", "ann", first).returncode == 0
        world.wait(lambda: worker_store.Store(ann_dir).released(), "ann's failing worker to let go", 90)
        read = as_("ann", "recv", "--json", extra={"CODEX_THREAD_ID": "stub-thread"})
        assert first in read.stdout, read.stdout + read.stderr
        (world.reasoners / "mode").write_text("answer")
        second = "second-" + secrets.token_hex(4)
        assert as_("bob", "send", "--to", "ann", second).returncode == 0
        bob = lambda: as_("bob", "recv", "--peek", "--json").stdout          # noqa: E731
        world.wait(lambda: f"worker-answer:{second}" in bob(), "the recovered worker's answer", 90)
        assert f"worker-answer:{first}" not in bob(), "the recovered worker answered what ann had read"
    finally:
        for name, home in homes.items():
            env = dict(world.env, COLLAB_HOME=str(home))
            sp.run([str(world.bin / "collab"), "kill", "--all"], env=env, cwd=world.repo,
                   capture_output=True, timeout=60, stdin=sp.DEVNULL)
            for sess in sorted((home / "sessions").glob("s_*")):
                if (sess / "daemon.pid").exists():
                    sp.run([str(world.bin / "collab"), "daemon", "stop", "--session", sess.name], env=env,
                           cwd=world.repo, capture_output=True, timeout=60, stdin=sp.DEVNULL)
        left = world.teardown()
        assert not left, f"processes outlived the test: {left}"


# ---- 15. the same, in the Claude Code shape: the agent follows by `collab listen` ------------

def test_15_a_listening_agent_hears_a_released_workers_message_and_the_worker_does_not_answer_it_again(
        tmp_path_factory):
    """Catches R1 on the route a Claude Code agent takes: it follows with `collab listen`
    (no wake), is told by the monitor's NOTICE that a message waits while its worker is
    released, reads it with `collab recv`, and the worker – recovered – must not answer
    it again, and must answer the next one.

    ann's environment carries CLAUDECODE, so her worker runs on the `claude` adapter –
    the switched stub reasoner answering with one result record on stdout. The
    attention settle and gap are a second each, so the notice comes in seconds. The
    `listen` process is this test's own child, stopped by its handle."""
    import subprocess as sp
    import threading
    from collab import worker as worker_store
    world = _world(tmp_path_factory, "r1-listen", [], reasoner="switch")
    homes, monitor, heard = {}, None, []
    try:          # before the first step that can fail: a failed setup left the World running
        settings = json.loads((world.root / "config.json").read_text())
        settings.update(worker_retry_delay=1, worker_turn_gap=1, attention_settle=1, attention_gap=1)
        (world.root / "config.json").write_text(json.dumps(settings))
        (world.reasoners / "mode").write_text("fail")
        claude = {"CLAUDECODE": "1"}

        def env_of(name, extra=None):
            return dict(world.env, COLLAB_HOME=str(homes[name]), **(extra or {}))

        def as_(name, *args, extra=None):
            return sp.run([str(world.bin / "collab"), *args], env=env_of(name, extra), cwd=world.repo,
                          capture_output=True, text=True, timeout=120, stdin=sp.DEVNULL)
        homes["host"] = world.root / "people" / "host" / ".collab"
        homes["host"].mkdir(parents=True)
        hosted = as_("host", "host", "--no-tunnel", "--no-update-check", "--name", "host",
                     "--home", str(homes["host"]))
        assert hosted.returncode == 0, hosted.stdout + hosted.stderr
        session = next(homes["host"].glob("sessions/s_*")).name
        for name, extra in (("ann", claude), ("bob", {})):
            homes[name] = world.root / "people" / name / ".collab"
            homes[name].mkdir(parents=True)
            joined = as_(name, "join", "--local", session, "--name", name, "--home", str(homes[name]),
                         "--no-update-check", extra=extra)
            assert joined.returncode == 0, joined.stdout + joined.stderr
        ann_dir = homes["ann"] / "sessions" / session
        world.wait(lambda: (ann_dir / "worker.db").exists()
                   and (worker_store.Store(ann_dir).configuration() or {}).get("enabled"),
                   "ann's conversation worker", 60)
        monitor = sp.Popen([str(world.bin / "collab"), "listen", "--follow"], env=env_of("ann", claude),
                           cwd=world.repo, stdout=sp.PIPE, stderr=sp.STDOUT, text=True, stdin=sp.DEVNULL)
        threading.Thread(target=lambda: [heard.append(line) for line in monitor.stdout],
                         daemon=True).start()
        first = "first-" + secrets.token_hex(4)
        assert as_("bob", "send", "--to", "ann", first).returncode == 0
        world.wait(lambda: worker_store.Store(ann_dir).released(), "ann's failing worker to let go", 90)
        # THE MONITOR'S NOTICE – «Collab: 1 new event(s) … run `collab recv
        # --notice`» – which is what tells a listening agent to read at all;
        # with a worker that OWNS the inbox the monitor says nothing of it.
        world.wait(lambda: any(line.startswith("Collab: ") and "collab recv --notice" in line
                               for line in list(heard)),
                   "the monitor's notice of the waiting message", 60)
        read = as_("ann", "recv", "--notice", "--json", extra=claude)
        assert first in read.stdout, read.stdout + read.stderr
        (world.reasoners / "mode").write_text("answer")
        second = "second-" + secrets.token_hex(4)
        assert as_("bob", "send", "--to", "ann", second).returncode == 0
        bob = lambda: as_("bob", "recv", "--peek", "--json").stdout          # noqa: E731
        world.wait(lambda: f"worker-answer:{second}" in bob(), "the recovered worker's answer", 90)
        assert f"worker-answer:{first}" not in bob(), "the recovered worker answered what ann had read"
    finally:
        if monitor is not None and monitor.poll() is None:
            monitor.terminate()
            try:
                monitor.wait(10)
            except sp.TimeoutExpired:
                monitor.kill()
        for name, home in homes.items():
            env = dict(world.env, COLLAB_HOME=str(home))
            sp.run([str(world.bin / "collab"), "kill", "--all"], env=env, cwd=world.repo,
                   capture_output=True, timeout=60, stdin=sp.DEVNULL)
            for sess in sorted((home / "sessions").glob("s_*")):
                if (sess / "daemon.pid").exists():
                    sp.run([str(world.bin / "collab"), "daemon", "stop", "--session", sess.name], env=env,
                           cwd=world.repo, capture_output=True, timeout=60, stdin=sp.DEVNULL)
        left = world.teardown()
        assert not left, f"processes outlived the test: {left}"


# ---- 16. a message whose wake fails is delivered by the recovered worker, once (R2) ----------

def test_16_a_message_whose_wake_failed_is_answered_once_by_the_recovered_worker(tmp_path_factory):
    """Catches R2: while a failing worker has let go of the inbox, the waker takes a peer's
    message for the agent's pane – and the pane is GONE, so the wake fails. Before the fix
    the worker's cursor moved when the batch was taken, not when it arrived: the recovered
    worker never saw the message and the pane never got it – delivered by neither. Now it
    must be delivered exactly once: here by the worker, the pane being gone.

    Own world: a station-launched builder whose worker runs on the switched stub
    reasoner; `follow_agent` off, so its listener outlives the pane this case closes
    (on its private tmux socket, by pane id); the builder's wake paced to a second
    through `collab wake set`, its own front door."""
    import subprocess as sp
    from collab import worker as worker_store
    world = _world(tmp_path_factory, "r2", [{"slot": "builder", "agent": "codex"}], reasoner="switch")
    try:          # before the first step that can fail: a failed setup left the World running
        settings = json.loads((world.root / "config.json").read_text())
        settings.update(worker_retry_delay=1, worker_turn_gap=1, follow_agent=False)
        (world.root / "config.json").write_text(json.dumps(settings))
        (world.reasoners / "mode").write_text("fail")
        world.window("cmd", "/bin/sh")
        world.type("main:0", "collab")
        world.wait(lambda: "nothing has started" in world.screen(), "the preview", 30)
        world.tmux("send-keys", "-t", "main:0", "Enter")
        world.wait(lambda: "SINCE YOU LEFT" in world.screen(), "the dashboard", 150)
        builder = world.wait(lambda: (m := world.marked().get("builder")) and m.get("stamp") and m,
                             "the builder's window", 60)
        home, session = _home_of(world, "builder")
        state = home / "sessions" / session
        world.wait(lambda: (state / "worker.db").exists()
                   and (worker_store.Store(state).configuration() or {}).get("enabled"),
                   "the builder's conversation worker", 60)
        armed = json.loads((state / "wake" / "config.json").read_text())
        reset = world.collab("wake", "set", "--yes", "--settle", "1", "--min-gap", "1", "--",
                             *armed["command"], home=home)
        assert reset.returncode == 0, reset.stdout + reset.stderr
        # RELEASED FIRST, WITH THE PANE STILL THERE, and the agent DEAF to its
        # wakes (`<stubs>/deaf`): the one recovery notice is typed into its pane
        # and delivered, while nothing it is told is read – so the worker keeps
        # failing on the unread message until it lets go. A pane gone before
        # that would fail the NOTICE's wake, which holds every batch behind it,
        # and the message batch the fault is about would never be cut (this
        # case's first version, which passed with the fix reverted).
        (world.stubs / "deaf").write_text("")
        prime = "prime-" + secrets.token_hex(4)
        # ROOM LINES, not direct messages: since 5ef5b3f3 a message addressed to
        # the agent after a failed worker turn goes to the agent anyway, which
        # is a different road from the release this case is about.
        assert world.collab("send", prime, home=world.person()).returncode == 0
        world.wait(lambda: worker_store.Store(state).released(), "the failing worker to let go", 90)
        pid = int(builder["pid"])
        world.wait(lambda: "DEAF" in world.stub_logs().get(pid, ""), "the recovery notice, delivered", 60)
        # What it was told, read – as the agent would at its next boundary – so
        # nothing is outstanding and the next message gets a wake of its own.
        read = world.collab("recv", "--json", home=home)
        assert prime in read.stdout, read.stdout + read.stderr
        world.tmux("kill-pane", "-t", builder["pane"])
        world.wait(lambda: "builder" not in world.marked(), "the builder's pane to be gone", 15)
        failed_before = (state / "daemon.log").read_text(errors="replace").count("wake failed")
        lost = "lost-" + secrets.token_hex(4)
        assert world.collab("send", lost, home=world.person()).returncode == 0
        world.wait(lambda: (state / "daemon.log").read_text(errors="replace").count("wake failed")
                   > failed_before, "the wake carrying it into the gone pane to fail", 60)
        (world.reasoners / "mode").write_text("answer")
        mine = lambda: world.collab("recv", "--peek", "--json", home=world.person()).stdout  # noqa: E731
        world.wait(lambda: f"worker-answer:{lost}" in mine(), "the recovered worker's answer", 90)
        time.sleep(5)                       # a second answer would come within the retry delay
        assert mine().count(f"worker-answer:{lost}") == 1, "answered more than once"
    finally:
        left = world.teardown()
        assert not left, f"processes outlived the test: {left}"
