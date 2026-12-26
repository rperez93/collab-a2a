"""The native goal: Claude Code's own `/goal`, for a goal of the user's and nothing else (the owner's decision, 2026-12-22).

What the CLI does is measured (docs/orchestration-protocol.md); the program in the pane here does the same: a short line
and its own Enter are a command, `/goal` sets, replaces and clears, and a record is written with the shapes that Claude
Code 2.1.355 wrote. `test_no_other_pane…` is the guard: Codex takes `/goal` for its model picker.
"""
from __future__ import annotations

import json
import os
import resource
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from collab import goal_evidence, orchestration_schema, wake
from collab.client import native_goal, thread_binding
from collab.client.exclusive import stamp_for
from collab.client.goal_delivery import Deliveries
from collab.config import SessionProfile

VOICE = 'your user through their orchestrator "ann"'
ROW = {"goal_id": "g_1", "revision": 1, "brief": json.dumps({"objective": "ship it", "acceptance": ["c"]})}


SHOWS = wake.shows


def goal(text, met=False, **extra):
    return {"type": "attachment", "attachment": {"type": "goal_status", "met": met, "condition": text, **extra}}


def user(text, **extra):
    return {"type": "user", "message": {"role": "user", "content": text}, **extra}


ASSISTANT, END = {"type": "assistant", "message": {"role": "assistant"}}, {"type": "system", "subtype": "turn_duration"}
QUEUED, TAKEN = {"type": "queue-operation", "operation": "enqueue"}, {"type": "queue-operation", "operation": "dequeue"}
CUT = user([{"type": "text", "text": "[Request interrupted by user]"}])


@pytest.fixture
def me(tmp_path):
    made = SessionProfile(session_id="s_test", url="http://127.0.0.1:1", name="helper", host_name="h", token="t",
                          home=str(tmp_path / "me"), participant_id="p_me")
    made.save(make_current=False)
    return made


def _bound(me, command="claude", pid=None, pane="%0"):
    pid = pid or os.getpid()
    thread_binding._save(me, {"handle": "th_1", "generation": 1, "target": {
        "adapter": "tmux-pane", "pane": pane, "pid": pid, "command": command, "stamp": stamp_for(pid).encode()}})


@pytest.fixture
def record(me, tmp_path, monkeypatch):
    """The bound pane is Claude Code's and its status line has just spoken; what the record holds is the case's."""
    path = tmp_path / "aaaa.jsonl"
    _bound(me)
    monkeypatch.setattr(wake, "shows", lambda target, runner=None: shown[0])
    shown = [wake.EMPTY]
    native_goal._write(me.dir / native_goal.SESSION, {"session": "aaaa", "path": str(path), "above": [os.getpid()], "at": time.time(), "new": True})

    def write(*rows):
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return path
    write.path, write.shown = path, shown
    return write


# -- where the record is ------------------------------------------------------------------------------

def _told(path, **extra):
    return json.dumps({"session_id": "aaaa", "transcript_path": str(path), "model": {}, **extra})


def test_the_status_line_keeps_the_path_privately_and_writes_it_every_few_seconds(me, tmp_path):
    file = me.dir / native_goal.SESSION
    native_goal.remember(me, _told(tmp_path / "aaaa.jsonl"), now=1000.0)
    kept = json.loads(file.read_text())
    assert kept["path"] == str(tmp_path / "aaaa.jsonl") and os.getppid() in kept["above"] and file.stat().st_mode & 0o077 == 0
    for later, at in ((1002.0, 1000.0), (1006.0, 1006.0), (1007.0, 1006.0)):
        native_goal.remember(me, _told(tmp_path / "aaaa.jsonl"), now=later)
        assert json.loads(file.read_text())["at"] == at
    native_goal.remember(me, _told(tmp_path / "bbbb.jsonl", session_id="bbbb"), now=1008.0)
    assert json.loads(file.read_text())["session"] == "bbbb", "after /clear or /resume it is another, at once"


@pytest.mark.parametrize("raw", ["", "[]", "{}", "{" * 5000, '{"session_id": "a"}', '{"session_id": "a", "transcript_path": 3}',
                                 '{"session_id": "a", "transcript_path": "rel/a.jsonl"}', '{"session_id": "a", "transcript_path": "/x/b.jsonl"}',
                                 '{"product": "antigravity", "session_id": "a", "transcript_path": "/x/a.jsonl"}'])
def test_what_is_not_claude_codes_is_not_kept(me, raw):
    native_goal.remember(me, raw)
    assert not (me.dir / native_goal.SESSION).exists()


def test_the_status_line_program_itself_writes_it(me, tmp_path):
    """Through the entry that Claude Code runs, with the payload of a fresh session: no figures in it yet."""
    env = {**os.environ, "COLLAB_HOME": str(me.home), "HOME": str(tmp_path), "PYTHONPATH": os.path.dirname(os.path.dirname(native_goal.__file__)) + "/.."}
    me.save(make_current=True)
    raw = json.dumps({"session_id": "aaaa", "transcript_path": str(tmp_path / "aaaa.jsonl"), "workspace": {"current_dir": str(tmp_path)}})
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    for damaged in (None, '{"at": "x", "above": 3, "path": "' + str(tmp_path / "aaaa.jsonl") + '"}'):
        if damaged:
            (me.dir / native_goal.SESSION).write_text(damaged)
        done = subprocess.run([sys.executable, "-m", "collab.statusline.entry"], input=raw, env=env, cwd=tmp_path, capture_output=True, text=True, timeout=30)
        assert (done.returncode, done.stderr) == (0, "")
        kept = json.loads((me.dir / native_goal.SESSION).read_text())
        assert kept["session"] == "aaaa" and os.getpid() in kept["above"]
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    print(f"\n{(after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime) * 500:.0f} ms of CPU a run of the program")


def test_it_costs_the_status_line_next_to_nothing(me, tmp_path):
    raw, began = _told(tmp_path / "aaaa.jsonl", filler="x" * 4000), time.process_time()
    for n in range(100):
        native_goal.remember(me, raw, now=1000.0 + n * 2)
    each = (time.process_time() - began) * 10
    print(f"\n{each:.2f} ms of CPU a refresh")
    assert each < 5


# -- what the record says ---------------------------------------------------------------------------------

@pytest.mark.parametrize("rows, idle", [
    ([], True), ([user("x"), ASSISTANT, END], True), ([user("x")], False), ([user("x"), ASSISTANT], False),
    ([user("x"), ASSISTANT, CUT], True), ([user("x"), ASSISTANT, END, QUEUED], False), ([user("x"), ASSISTANT, QUEUED, TAKEN, END], True),
    ([user("x"), ASSISTANT, END, {**ASSISTANT, "isSidechain": True}], True),
    ([user("x"), ASSISTANT, END, user("<command-name>/cost</command-name>"), user("<local-command-stdout>…")], True)])
def test_when_an_agent_is_idle(record, rows, idle):
    assert native_goal.state(record(*rows))["idle"] is idle


PICTURE = user([{"type": "image", "source": {"data": "A" * (native_goal.TAIL + 1000)}}])


def test_what_the_end_of_a_long_record_does_not_show_is_neither_idle_nor_no_goal(me, record):
    """It was: a pasted picture is one line of megabytes, and with nothing else in the part that is read the agent was
    taken for idle with no goal – `/goal` over a turn under way, or over the goal its person had set."""
    assert native_goal.state(record(user("x"), ASSISTANT, END, PICTURE))["idle"] is False
    assert native_goal.way(me, ROW, VOICE) == ("wait", "busy")
    record(goal("the person's own"), user("x"), PICTURE, ASSISTANT, END)
    assert native_goal.state(record.path) == {"idle": True, "goal": "the person's own", "met": False}
    assert native_goal.way(me, ROW, VOICE)[0] == "wait"
    record(user('it says "goal_status" here'), PICTURE, ASSISTANT, END)
    assert native_goal.state(record.path) == {"idle": True, "goal": "", "met": True}


def test_a_long_record_costs_little_and_one_past_the_bound_is_the_typed_line(me, record):
    """Bounds: 4 MiB held at once, 256 MiB looked through. Measured when written: 0.2 s for the longest."""
    line = (json.dumps({**ASSISTANT, "filler": "y" * 4000}) + "\n").encode()
    with record.path.open("wb") as file:
        for _ in range(native_goal.LOOKED_THROUGH // len(line) - 1):
            file.write(line)
        file.write((json.dumps(END) + "\n").encode())
    before, began = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, time.process_time()
    assert native_goal.state(record.path)["idle"]
    spent, grown = time.process_time() - began, (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before) // 1024
    print(f"\n{record.path.stat().st_size >> 20} MiB: {spent:.2f} s of CPU, {grown} MiB more")
    assert spent < 3 and grown < 64
    with record.path.open("ab") as file:
        file.write(line * 2)
    assert native_goal.way(me, ROW, VOICE)[0] == "typed"


def test_the_last_goal_is_the_one_and_a_long_record_is_read_from_its_end(record, monkeypatch):
    path = record(goal("a"), goal("a", met=True), goal("b", sentinel=True))
    assert native_goal.state(path) == {"idle": True, "goal": "b", "met": False}
    with path.open("a") as file:
        file.write("not json\n[1]\n" + json.dumps({"type": "user", "message": {"content": "x" * 200}}) + "\n")
        for _ in range(3000):
            file.write(json.dumps({**ASSISTANT, "filler": "y" * 4000}) + "\n")
        file.write(json.dumps(goal("b", met=True, sentinel=True)) + "\n" + json.dumps(END) + "\n")
    began = time.monotonic()
    assert path.stat().st_size > 2 * native_goal.TAIL and native_goal.state(path) == {"idle": True, "goal": "b", "met": True}
    assert time.monotonic() - began < 1


# -- which way it goes --------------------------------------------------------------------------------------

def test_a_goal_of_the_users_for_an_idle_claude_code_is_native(me, record):
    record(goal("done before", met=True), END)
    how, text = native_goal.way(me, ROW, VOICE)
    assert how == "native" and text.startswith(f'Collab goal g_1 (revision 1), from {VOICE}: "ship it". ')


@pytest.mark.parametrize("case", ["a peer's", "switched off", "codex", "agy", "an unknown program", "no pane", "no status line",
                                  "an old path", "another pane"])
def test_every_doubt_is_the_typed_line_and_says_why(me, record, monkeypatch, case):
    record()
    voice = "" if case == "a peer's" else VOICE
    file = me.dir / native_goal.SESSION
    if case == "switched off":
        monkeypatch.setattr(native_goal, "switched_off", lambda: True)
    elif case in ("codex", "agy", "an unknown program"):
        _bound(me, {"an unknown program": "node"}.get(case, case))
    elif case == "no pane":
        (me.dir / "binding.json").unlink()
    elif case == "no status line":
        file.unlink()
    elif case in ("an old path", "another pane"):
        kept = json.loads(file.read_text())
        kept.update({"at": time.time() - native_goal.FRESH_SECONDS - 1} if case == "an old path" else {"above": [1]})
        file.write_text(json.dumps(kept))
    how, why = native_goal.way(me, ROW, voice)
    assert how == "typed" and goal_evidence.given(why).startswith("typed as a line: ")
    # A PEER LEARNS NOTHING ELSE of this machine: not its settings, nor what its agent is at.
    assert native_goal.way(me, ROW, "") == ("typed", "peer")


def test_it_waits_for_a_question_and_for_what_a_person_has_begun_to_write(me, record):
    record()
    for shows, waits, told in ((wake.ASKING, "asking", "question"), (wake.DRAFT, "draft", "draft")):
        record.shown[0] = shows
        assert native_goal.way(me, ROW, VOICE) == ("wait", waits) and wake.in_the_way(me.dir)[0]["what"] == told
    record.shown[0] = wake.EMPTY
    assert native_goal.way(me, ROW, VOICE)[0] == "native" and wake.in_the_way(me.dir) == []


def test_it_waits_for_work_under_way_and_for_a_goal_the_person_set(me, record):
    record(user("x"), ASSISTANT)
    assert native_goal.way(me, ROW, VOICE)[0] == "wait"
    record(goal("the person's own"), END)
    assert native_goal.way(me, ROW, VOICE) == ("wait", "own_goal")


@pytest.mark.parametrize("asked", ["by \"bob\"", "by somebody this machine has no record of"])
def test_what_began_as_somebody_elses_request_never_sets_the_agent_going_by_itself(me, record, asked):
    """Passed on by the user's orchestrator it speaks with the user's voice, and holds a peer's words."""
    record()
    assert native_goal.way(me, ROW, VOICE, asked) == ("typed", "passed_on")


def _noted(me, revision=1):
    Deliveries(me.dir).note(goal_id="g_1", revision=revision, handle="th_1", generation=1, seq=revision, issuer="p_ann",
                            intake={"id": "in_1", "revision": 1}, objective="ship it", checks=["c"], op_id=f"op_{revision}")


def test_a_goal_of_ours_is_cleared_only_when_it_is_over(me, record):
    _noted(me)
    text = native_goal.text(ROW, VOICE)
    native_goal.note(me, "g_1", 1, "native", said=text)
    record(goal(text), END)
    assert native_goal.over(me) == "" and native_goal.way(me, {**ROW, "goal_id": "g_2"}, VOICE)[0] == "queue"
    Deliveries(me.dir).cancel("g_1")
    assert native_goal.over(me) == text and native_goal.way(me, {**ROW, "goal_id": "g_2"}, VOICE) == ("clear", text)
    record(goal(text), ASSISTANT)
    assert native_goal.over(me) == text, "it is not worked on to its end first"
    record(goal("the person's own"), END)
    assert native_goal.over(me) == ""


@pytest.mark.parametrize("objective", ["short", "ü" * 3000, "\U0001f600" * 900, '"\\' * 1500, "a; b;" * 300, "x\x1b[2J\ny" * 200])
def test_the_text_is_a_command_and_not_a_paste_whatever_the_objective(objective):
    said = native_goal.text({**ROW, "brief": json.dumps({"objective": objective})}, VOICE)
    assert len(("/goal " + said).encode("utf-16-le")) // 2 <= native_goal.TEXT_MAX and said.isprintable() and said.endswith("is released.")
    assert "collab goal complete g_1" in said and "collab goal show g_1" in said


def test_a_goal_whose_brief_lets_its_holder_delegate_says_so_natively_too(me):
    row = {**ROW, "brief": json.dumps({"objective": "x" * 900, "subagents": True})}
    from collab.client.goal_delivery import MAY_DELEGATE
    said = native_goal.text(row, VOICE)
    assert said.endswith(MAY_DELEGATE.strip()) and len("/goal " + said) <= native_goal.TEXT_MAX and MAY_DELEGATE.strip() not in native_goal.text(ROW, VOICE)


def test_a_voice_too_long_for_a_command_is_the_typed_line(me, record):
    record()
    assert native_goal.way(me, ROW, "x" * 900) == ("typed", "too_long")


# -- in the pane -----------------------------------------------------------------------------------------------

CLAUDE = r'''#!%s
import json, os, sys, time, tty
tty.setraw(0)
record, mode = sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else ""
def write(**row):
    with open(record, "a") as f: f.write(json.dumps(row) + "\n")
def draw(text):
    # Its prompt as 2.1.355 draws it, or a question, or a prompt that nobody here knows.
    wide = os.get_terminal_size()[0]
    rows = [text[n:n + wide - 3] for n in range(0, max(1, len(text)), wide - 3)]
    if mode == "asks": out = " Do you want to proceed?\r\n   1. Yes\r\n \u276f 2. Yes, and always\r\n ready \u00b7 esc to cancel\x1b[2;2H"
    elif mode == "unknown": out = "> " + text + "\r\nready\x1b[1;%%dH" %% (3 + len(text))
    else: out = "\u2500" * wide + "\r\n\u276f\xa0" + "\r\n  ".join(rows) + "\r\n" + "\u2500" * wide + "\r\n  ready\x1b[%%d;%%dH" %% (1 + len(rows), 3 + len(rows[-1]))
    os.write(1, ("\x1b[H\x1b[2J" + out).encode())
held = ""
draw(held)
while True:
    got = os.read(0, 65536).decode()
    if mode in ("asks", "unknown"):
        write(type="typed into", got=got)
        continue
    if got != "\r":
        held += got if len(got) < 800 else "[Pasted text]"
        draw(held)
        continue
    line, held = held, ""
    draw(held)
    if mode == "deaf": continue
    if line == "/goal clear": write(type="attachment", attachment={"type": "goal_status", "met": True, "sentinel": True, "condition": now})
    elif line.startswith("/goal "):
        now = line[6:]
        write(type="attachment", attachment={"type": "goal_status", "met": False, "sentinel": True, "condition": now})
        write(type="system", subtype="turn_duration")
    else: write(type="user", message={"content": line})
''' % sys.executable


@pytest.fixture
def pane(me, record, tmp_path, monkeypatch):
    if not shutil.which("tmux"):
        pytest.skip("needs tmux")
    socket = f"collab-native-{os.getpid()}-{tmp_path.name[-8:]}"

    def tmux(args, runner=None):
        done = subprocess.run(["tmux", "-L", socket, "-f", "/dev/null", *args], capture_output=True, text=True, timeout=20)
        return done.returncode, (done.stdout or done.stderr).strip()

    def start(name="claude", mode=""):
        # What tmux shows as the pane's command is the program's own name.
        program = tmp_path / name
        shutil.copy(os.path.realpath(sys.executable), program)
        (tmp_path / "cli.py").write_text(CLAUDE)
        code, _ = tmux(["new-session", "-d", "-s", "a", "-x", "200", "-y", "20",
                        f"exec env PYTHONHOME={sys.base_prefix} {program} {tmp_path / 'cli.py'} {record.path} {mode}"])
        assert code == 0
        until = time.monotonic() + 10
        while "ready" not in tmux(["capture-pane", "-p", "-t", "a"])[1] and time.monotonic() < until:
            time.sleep(0.05)
        pid = int(tmux(["display-message", "-p", "-t", "a", "#{pane_pid}"])[1])
        assert tmux(["display-message", "-p", "-t", "a", "#{pane_current_command}"])[1] == name
        _bound(me, name, pid, pane="a")
        kept = json.loads((me.dir / native_goal.SESSION).read_text())
        (me.dir / native_goal.SESSION).write_text(json.dumps({**kept, "above": [pid], "at": time.time()}))
    monkeypatch.setattr(wake, "_tmux", tmux)
    monkeypatch.setattr(wake, "shows", SHOWS)
    yield start
    tmux(["kill-server"])


def test_it_is_set_seen_in_the_record_and_cleared(me, record, pane):
    pane()
    how, text = native_goal.way(me, ROW, VOICE)
    native_goal.note(me, "g_1", 1, how, said=text)
    assert how == "native" and native_goal.give(me, text) == "arrived"
    assert native_goal.state(record.path) == {"idle": True, "goal": text, "met": False}
    assert native_goal.went(me, "g_1", 1) == "native"
    assert not native_goal.clear(me, "the person's own"), "only ours"
    assert native_goal.clear(me, text) and native_goal.state(record.path)["met"]


def test_what_happened_since_it_was_looked_at_is_seen_before_a_key_is_typed(me, record, pane):
    pane()
    for rows in ((user("x"), ASSISTANT), (goal("the person's own"), END)):
        before = record(*rows).read_text()
        assert native_goal.give(me, "ours") == "not_now" and record.path.read_text() == before
    before = record(goal("ours"), user("x"), ASSISTANT).read_text()
    assert native_goal.give(me, "ours") == "arrived" and record.path.read_text() == before, "it stands: not typed twice"


@pytest.mark.parametrize("mode, way", [("asks", ("wait", "asking")), ("unknown", ("typed", "unknown_prompt"))])
def test_into_anything_but_the_ready_prompt_not_one_key_is_typed(me, record, pane, mode, way):
    """With «Yes, and always allow» marked, the Enter of a line of ours by itself allowed a command for good; and a
    prompt nobody here knows gets a wake's line in one call with its Enter, which `/goal` must not be."""
    pane(mode=mode)
    assert native_goal.way(me, ROW, VOICE) == way
    assert native_goal.give(me, "x") == "not_now" and native_goal._type(me, "/goal x")[0] is False
    time.sleep(0.3)
    assert not record.path.exists()
    assert bool(wake.in_the_way(me.dir)) is (mode == "asks"), "its person is told of a question"


def test_typed_and_not_seen_is_not_arrived(me, record, pane):
    pane(mode="deaf")
    assert native_goal.give(me, "Collab goal g_1", within=1) == "unseen"


@pytest.mark.parametrize("name", ["codex", "agy", "node", "claude-old"])
def test_no_other_pane_is_ever_typed_a_line_that_begins_with_a_slash(me, record, pane, name):
    """Codex opened its model picker for `/goal`, and the next Enter changed the agent's model."""
    pane(name)
    assert native_goal.way(me, ROW, VOICE)[0] == "typed"
    assert native_goal.give(me, "x") == "not_now" and not native_goal.clear(me, "x")
    assert native_goal._type(me, "/goal x") == (False, "not Claude Code's pane")
    assert not record.path.exists()


def test_a_pane_that_became_another_programs_is_typed_nothing(me, record, pane):
    pane("node")
    pid = thread_binding.load(me)["target"]["pid"]
    _bound(me, "claude", pid, pane="a")
    assert native_goal.give(me, "x") == "not_now" and not record.path.exists()


def test_a_bare_goal_is_never_typed(me, record, pane):
    """It opens a dialog that swallows whatever is typed next."""
    pane()
    assert native_goal._type(me, "/goal")[0] is False and native_goal._type(me, "/compact")[0] is False


# -- by the daemon ------------------------------------------------------------------------------------------------

@pytest.fixture
def daemon(me, record, monkeypatch):
    """The delivery as the daemon makes it; the pane and what the person's orchestrator sent are the case's to say."""
    from collab.client import goal_delivery
    from collab.client.daemon import Daemon
    from collab.client.daemon_files import DaemonPaths
    from collab.server.policy import Verdict
    record()
    made = Daemon.__new__(Daemon)
    made.profile, made.paths, made.snapshot, made._waking = me, DaemonPaths(me.dir), {"participants": []}, None
    wake.write_config(made.paths.root, wake.WakeConfig(command=["true"], delivery="full", settle=0, min_gap=0))
    made.waker = wake.Waker(made.paths.root, "s_test", attended=lambda: False)
    made.lines, made.acked, made.voice, made.asked = [], [], VOICE, ""

    async def typed(batch, line):
        made.lines.append(line)
        made.waker.succeeded(batch)
    made._wake = typed
    monkeypatch.setattr(Daemon, "_goal_policy", lambda self, row: Verdict(True))
    monkeypatch.setattr(goal_delivery, "spoken", lambda *a: (made.voice, made.asked))
    monkeypatch.setattr(goal_delivery, "acknowledge", lambda profile, row, stage="submitted": made.acked.append(row["goal_id"]))
    monkeypatch.setattr(thread_binding, "revalidate", lambda *a: ("ok", ""))
    _noted(me)

    async def beat(looks=True):
        made.waker._set(attempted_at=0.0, failed_at=0.0)
        made._native_look = 0.0
        made._native_waits = {key: (since, 0.0) for key, (since, _) in (made._native_waits or {}).items()} if looks else made._native_waits
        began = await made._maybe_deliver_goal()
        if began:
            await made._waking
        return began
    made.beat = beat
    return made


def _state(me):
    return Deliveries(me.dir).get("g_1", 1)["state"]


async def test_the_daemon_gives_it_once_and_acknowledges_what_the_record_shows(daemon, me, record, pane):
    pane()
    assert await daemon.beat() and _state(me) == "delivered" and daemon.acked == ["g_1"] and not daemon.lines
    assert native_goal.state(record.path)["goal"] == native_goal.text(ROW, VOICE)
    assert daemon.waker.last_attempt, "the next thing typed keeps its distance from it"
    assert not await daemon.beat()
    Deliveries(me.dir).cancel("g_1")
    assert not await daemon.beat()
    assert native_goal.state(record.path)["met"], "cancelled: it is not worked on any more"
    assert not await daemon.beat() and not native_goal._ours(me), "nothing is left to look for"


@pytest.mark.parametrize("verified", [False, True])
async def test_a_goal_that_is_reported_makes_room_for_the_next_though_the_cli_never_called_it_met(daemon, me, record, pane, verified):
    """Paused after nine checks, reported by its agent, even verified: it stood there, and the user's next goals waited
    behind it without an end. Only a cancel or a release let them through."""
    pane()
    assert await daemon.beat()
    box = Deliveries(me.dir)
    box.note(goal_id="g_2", revision=1, handle="th_1", generation=1, seq=2, issuer="p_ann", intake={"id": "in_2", "revision": 1},
             objective="next", checks=["c"], op_id="op_2")
    assert not await daemon.beat() and "goes first" in daemon._wake_note
    for _ in range(1 + verified):
        box.finished("g_1", 1, "reported")
    record_before = record.path.read_text()
    record.path.write_text(record_before + json.dumps(ASSISTANT) + "\n")
    assert not await daemon.beat() and not native_goal.state(record.path)["met"], "not in the middle of the turn that reports it"
    record.path.write_text(record_before)
    for _ in range(3):
        await daemon.beat()
    assert box.get("g_2", 1)["state"] == "delivered" and '"next"' in native_goal.state(record.path)["goal"]


async def test_a_report_that_was_sent_back_is_not_the_end_of_a_goal(me, record):
    _noted(me)
    text = native_goal.text(ROW, VOICE)
    native_goal.note(me, "g_1", 1, "native", said=text)
    record(goal(text), END)
    box = Deliveries(me.dir)
    box.begin_typing("g_1", 1)
    box.move("g_1", 1, frm="typing", to="delivered")
    box.finished("g_1", 1, "reported")
    box.sent_back("g_1", 1)
    assert native_goal.over(me) == "" and box.get("g_1", 1)["state"] == "delivered"


async def test_the_users_change_of_a_goal_reaches_the_agent_that_works_on_it(daemon, me, record, pane):
    """The revision waited for the agent to be idle, which a native goal keeps it from: the user's correction came
    after the work it was to correct, and nobody was told (review R26-2)."""
    pane()
    assert await daemon.beat()
    with record.path.open("a") as file:
        file.write(json.dumps(ASSISTANT) + "\n")
    Deliveries(me.dir).note(goal_id="g_1", revision=2, handle="th_1", generation=1, seq=2, issuer="p_ann",
                            intake={"id": "in_1", "revision": 2}, objective="stop that, do B", checks=["c"], op_id="op_2")
    assert await daemon.beat()
    now = native_goal.state(record.path)
    assert "do B" in now["goal"] and not now["met"] and Deliveries(me.dir).get("g_1", 2)["state"] == "delivered"


@pytest.mark.parametrize("standing", ["the person's own", "another of ours"])
async def test_a_change_is_set_over_the_goal_it_changes_and_over_nothing_else(daemon, me, record, standing):
    other = standing if standing == "the person's own" else native_goal.text({**ROW, "goal_id": "g_0"}, VOICE)
    if standing != "the person's own":
        native_goal.note(me, "g_0", 1, "native", said=other)
    record(goal(other), ASSISTANT)
    Deliveries(me.dir).note(goal_id="g_1", revision=2, handle="th_1", generation=1, seq=2, issuer="p_ann",
                            intake={"id": "in_1", "revision": 2}, objective="do B", checks=["c"], op_id="op_2")
    assert not await daemon.beat() and native_goal.state(record.path)["goal"] == other
    native_goal.note(me, "g_1", 2, "native", said="x")
    assert native_goal.give(me, "x") == "not_now"


@pytest.mark.parametrize("standing", ["", "the person's own", "another of ours"])
async def test_a_change_that_cannot_be_set_goes_as_a_line_at_once(daemon, me, record, standing):
    """The agent has the old words already, given as a line or met since: 15 minutes at work, or a place behind another
    goal, is time spent on what the user took back."""
    box = Deliveries(me.dir)
    box.begin_typing("g_1", 1)
    box.move("g_1", 1, frm="typing", to="delivered")
    other = native_goal.text({**ROW, "goal_id": "g_0"}, VOICE) if standing == "another of ours" else standing
    if standing == "another of ours":
        native_goal.note(me, "g_0", 1, "native", said=other)
    record(*([goal(other)] if other else []), ASSISTANT)
    box.note(goal_id="g_1", revision=2, handle="th_1", generation=1, seq=2, issuer="p_ann",
             intake={"id": "in_1", "revision": 2}, objective="do B", checks=["c"], op_id="op_2")
    assert await daemon.beat() and "do B" in daemon.lines[-1]
    assert box.get("g_1", 2)["state"] == "delivered" and native_goal.went(me, "g_1", 2) == "changed"


async def test_a_goal_taken_back_is_cleared_in_the_middle_of_the_work(daemon, me, record, pane):
    pane()
    assert await daemon.beat()
    with record.path.open("a") as file:
        file.write(json.dumps(ASSISTANT) + "\n")
    Deliveries(me.dir).cancel("g_1")
    assert not await daemon.beat() and native_goal.state(record.path)["met"]


@pytest.mark.parametrize("into", [0, 1, 40, "all but one"])
def test_a_goal_that_lies_across_the_mark_is_seen(record, monkeypatch, into):
    """The part before the mark was read up to it, and the first line after it left out: the entry was in neither, and
    a person's own goal in it would have been replaced (review R26-4)."""
    entry = json.dumps(goal("the person's own")) + "\n"
    into = len(entry) - 1 if into == "all but one" else into
    after = (json.dumps(END) + "\n") * 40
    record.path.write_text((json.dumps(ASSISTANT) + "\n") * 30 + entry + after)
    monkeypatch.setattr(native_goal, "TAIL", len(after) + len(entry) - into)
    assert native_goal.state(record.path) == {"idle": True, "goal": "the person's own", "met": False}


def _native_there(me, goal_id="g_9"):
    native_goal.note(me, goal_id, 1, "native", said="another")


@pytest.mark.parametrize("sign", ["asked of a model", "a folder that cannot be written", "a goal of ours before it", "not said"])
def test_no_record_is_an_idle_agent_only_where_the_session_is_known_to_be_new(me, record, sign):
    """Where Claude Code cannot write its record it names the path all the same, and works on: goal after goal was typed
    over the one before, and a person's own would have been (review R26-3)."""
    assert native_goal.way(me, ROW, VOICE)[0] == "native", "a new session, before its first prompt"
    file, folder = me.dir / native_goal.SESSION, record.path.parent
    kept = json.loads(file.read_text())
    if sign == "a goal of ours before it":
        _native_there(me)
    elif sign == "a folder that cannot be written":
        if os.geteuid() == 0:
            pytest.skip("root writes anywhere")
        folder = folder / "projects"
        folder.mkdir(mode=0o500)
        native_goal._write(file, {**kept, "path": str(folder / "aaaa.jsonl")})
    else:
        native_goal._write(file, {**{k: v for k, v in kept.items() if k != "new"}, **({"new": False} if sign != "not said" else {})})
    assert native_goal.way(me, ROW, VOICE) == ("typed", "record") and native_goal.give(me, "x") == "not_now"


def test_a_goal_that_could_not_be_typed_yet_into_a_new_session_is_no_sign_against_itself(me, record):
    native_goal.note(me, "g_1", 1, "native", said=native_goal.text(ROW, VOICE))
    assert native_goal.way(me, ROW, VOICE)[0] == "native"


@pytest.mark.parametrize("cost, tokens, new", [(0, 0, True), (12029, 1, False), (0, 1, False), (None, None, False)])
def test_the_status_line_says_whether_anything_was_asked_of_a_model(me, tmp_path, cost, tokens, new):
    path = tmp_path / "aaaa.jsonl"
    native_goal.remember(me, _told(path, cost={"total_api_duration_ms": 0}, context_window={"total_input_tokens": 0}))
    native_goal.remember(me, _told(path, cost={"total_api_duration_ms": cost}, context_window={"total_input_tokens": tokens}))
    assert json.loads((me.dir / native_goal.SESSION).read_text())["new"] is new, "written at once, not some seconds later"


def test_a_goal_cancelled_while_its_agent_was_in_another_session_is_cleared_when_it_comes_back(me, record, tmp_path):
    """`/clear`, the cancel, `/resume`: looked for in the new session it was forgotten, and stood in the old one as if
    the person had set it (review R26-9)."""
    _noted(me)
    text = native_goal.text(ROW, VOICE)
    native_goal.note(me, "g_1", 1, "native", said=text)
    record(goal(text), END)
    file, other = me.dir / native_goal.SESSION, tmp_path / "bbbb.jsonl"
    other.write_text(json.dumps(END) + "\n")
    old = json.loads(file.read_text())
    native_goal._write(file, {**old, "session": "bbbb", "path": str(other)})
    Deliveries(me.dir).cancel("g_1")
    assert native_goal.over(me) == ""
    native_goal._write(file, old)
    assert native_goal.over(me) == text


async def test_typed_and_not_seen_is_held_as_uncertain_and_never_typed_again(daemon, me, pane, monkeypatch):
    pane(mode="deaf")
    monkeypatch.setattr(native_goal.give, "__kwdefaults__", {"runner": None, "within": 0.5})
    assert await daemon.beat() and _state(me) == "uncertain" and not daemon.acked
    assert not await daemon.beat() and not daemon.lines


async def test_a_peers_goal_is_typed_as_a_line_and_says_so(daemon, me, record):
    daemon.voice = ""
    assert await daemon.beat() and len(daemon.lines) == 1 and daemon.lines[0].startswith("Collab goal g_1")
    assert native_goal.went(me, "g_1", 1) == "peer" and not record.path.read_text()


async def test_it_waits_for_the_agent_and_after_a_quarter_of_an_hour_goes_as_a_line(daemon, me, record, monkeypatch):
    record(user("x"), ASSISTANT)
    assert not await daemon.beat() and _state(me) == "pending" and "at work" in daemon._wake_note
    record(goal("the person's own"), END)
    assert not await daemon.beat() and not daemon.lines and "goal of its own" in daemon._wake_note
    monkeypatch.setattr(native_goal, "WAITS", 0.0)
    assert await daemon.beat() and len(daemon.lines) == 1 and _state(me) == "delivered"
    assert native_goal.went(me, "g_1", 1) == "own_goal"
    assert native_goal.state(record.path)["goal"] == "the person's own"


async def test_behind_a_goal_of_the_users_the_next_waits_its_turn_and_a_peers_line_does_not(daemon, me, record, pane, monkeypatch):
    pane()
    assert await daemon.beat() and _state(me) == "delivered"
    monkeypatch.setattr(native_goal, "WAITS", 0.0)
    box = Deliveries(me.dir)
    for n in (2, 3, 4):
        box.note(goal_id=f"g_{n}", revision=1, handle="th_1", generation=1, seq=n, issuer="p_ann", intake={"id": f"in_{n}", "revision": 1},
                 objective=f"goal {n}", checks=["c"], op_id=f"op_{n}")
    assert not await daemon.beat() and "goes first" in daemon._wake_note
    monkeypatch.setattr(native_goal, "way", lambda p, row, *a, real=native_goal.way, **k: real(p, row, VOICE, "by bob" if row["goal_id"] == "g_3" else ""))
    assert await daemon.beat(looks=False) and len(daemon.lines) == 1 and "g_3" in daemon.lines[0], "the peer's line is not held up"
    assert not await daemon.beat(looks=False), "g_4 waits as well"
    # The first is over; g_4 is looked at first, and it is still g_2's turn.
    native_goal.clear(me, native_goal.text(ROW, VOICE))
    daemon._native_waits = {("g_2", 1): daemon._native_waits[("g_2", 1)], ("g_4", 1): (0.0, 0.0)}
    assert not await daemon.beat(looks=False) and "goes first" in daemon._wake_note
    assert await daemon.beat() and [box.get(f"g_{n}", 1)["state"] for n in (2, 4)] == ["delivered", "pending"]


async def test_a_goal_that_the_hub_holds_is_not_given_natively_either_and_is_ahead_of_none(daemon, me, record, pane):
    """The hub says which of an agent's goals may begin (`Waits`); this says how one that may is given. So a held
    goal is not looked at here, and the user's next one does not queue behind it."""
    pane()
    held = ["goal g_1 waits until g_0 is verified"]
    daemon._goal_waits = SimpleNamespace(why=lambda row, **_: held[0] if row["goal_id"] == "g_1" else "", look_again=lambda: None)
    box = Deliveries(me.dir)
    brief = {**json.loads(box.get("g_1", 1)["brief"]), "waits": [{"goal": "g_0", "why": "dependency"}]}
    with box._db() as db:
        db.execute("UPDATE goals SET brief=? WHERE goal_id='g_1'", (json.dumps(brief),))
    assert not await daemon.beat() and daemon._wake_note == held[0] and not record.path.read_text()
    box.note(goal_id="g_2", revision=1, handle="th_1", generation=1, seq=2, issuer="p_ann", intake={"id": "in_2", "revision": 1},
             objective="next", checks=["c"], op_id="op_2")
    assert await daemon.beat() and box.get("g_2", 1)["state"] == "delivered" and '"next"' in native_goal.state(record.path)["goal"]
    held[0] = ""
    assert not await daemon.beat() and _state(me) == "pending" and "goes first" in daemon._wake_note, "it may begin now, behind that one"


async def test_a_fault_in_the_native_way_is_the_typed_line(daemon, me, monkeypatch):
    monkeypatch.setattr(native_goal, "record", lambda *a, **k: 1 / 0)
    assert await daemon.beat() and len(daemon.lines) == 1 and _state(me) == "delivered"


# -- and who is told ---------------------------------------------------------------------------------------------------

def test_how_it_was_given_is_one_fixed_word_to_whoever_set_it(me, monkeypatch):
    from collab.client import goal_delivery, operations
    sent = []
    monkeypatch.setattr(operations, "submit", lambda profile, op: sent.append(op))
    for word in goal_evidence.GIVEN:
        native_goal.note(me, "g_1", 1, "native" if word == "native" else "typed", word)
        goal_delivery.acknowledge(me, ROW)
        orchestration_schema.validate(sent[-1], enabled_only=True)
        events = [{"kind": "op", "seq": 1, "body": {"op": sent[-1], "outcome": {"result": "noted"}}}]
        said = goal_evidence.lines(goal_evidence.facts(events, "g_1", 1))
        assert goal_evidence.given(word) in said and len(said) == 7
    native_goal.note(me, "g_1", 1, "typed", "words of somebody's own")
    goal_delivery.acknowledge(me, ROW)
    goal_delivery.acknowledge(me, ROW, stage="stored")
    assert all("given" not in op["body"] for op in sent[-2:])


async def test_a_goal_of_ours_that_stands_still_is_said_to_its_person(daemon, me, record, pane):
    """Claude Code pauses one after nine checks, and the next of the user's goals waits behind it in silence."""
    from collab.client.goal_delivery import figures
    pane()
    assert await daemon.beat()
    text = native_goal.text(ROW, VOICE)

    async def look():
        daemon._native_look = daemon._native_still_look = 0.0
        await daemon._clear_native_goal()
        return figures(me)["still"]
    record(goal(text), ASSISTANT)
    assert [await look() for _ in range(2)] == [[], []], "at work"
    record(goal(text, reason="not yet"), END)
    assert [await look() for _ in range(2)] == [[], [{"goal_id": "g_1", "revision": 1}]], "seen twice, a minute apart"
    record(goal(text), user("go on"), ASSISTANT)
    assert await look() == []
    record(goal(text, met=True), END)
    assert await look() == []
