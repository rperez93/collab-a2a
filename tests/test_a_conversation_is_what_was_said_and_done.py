"""CONVERSATION says what somebody said and, in words, what was done; every step with its id is under key `4`.

On the first screen of a goal all fifteen rows were collab's own bookkeeping, one for each operation, with its id, and one
named a person by a raw id. The faults of the mend are worse than that one, and are held here: something that needs
somebody and has no row any more; a request's words shown to who is no party to it; a name or a note that goes on in
collab's own voice; a step that no key brings back.
"""
from __future__ import annotations

import curses
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from collab.client import dashboard as D
from collab.client import panels as P
from collab.client import tui as T
from collab.client.panels import told
from collab.orchestration_schema import KINDS
from collab.protocol import KIND_CHAT, KIND_HELLO, KIND_TASK, Envelope, op_line
from test_a_name_never_speaks_in_collabs_own_voice import HOSTILE, _outside
from test_the_dashboard_answers_the_five_questions import HERE, TS, FakeModel, _isolated, _paint  # noqa: F401 – fixture
from test_the_dashboard_shows_private_intake import P_, SECRET, _h, _op, _viewer, hub  # noqa: F401 – fixture

ROSTER = [{"id": "p_me", "name": "ann"}, {"id": "p_cla", "name": "claude-1"}, {"id": "p_cod", "name": "codex-1"}]
NOW = 1_800_000_000.0
GOAL = {"goal_id": "g_1", "revision": 1}


def op(kind, body=None, *, outcome=None, by="p_cla", to="", target=None, seq=1, op_id="op_12345678"):
    names = {p["id"]: p["name"] for p in ROSTER}
    return Envelope(seq=seq, ts=TS, kind="op", sender=names.get(by, by), sender_id=by, to=names.get(to), to_id=to, body={
        "op": {"kind": kind, "op_id": op_id, "body": body or {}, **({"target": {"participant": target}} if target else {})},
        "outcome": outcome or {}})


def ctx_of(*events, roster=ROSTER, me="p_me"):
    return P.Context(snapshot={"participants": roster}, events=list(events), me_id=me, me_name="ann", now=2.0)


def said(*events, **more):
    shown, words = told.shown(ctx_of(*events, **more))
    return [words.get(id(env)) for env in shown]


START = op("launch.request", {"slot": "claude-1"}, op_id="op_aaaaaaaa")
WAKE = op("wake.request", {"reason": "human"}, target="p_cod", op_id="op_aaaaaaaa")


@pytest.mark.parametrize("env,line", [
    (op("intake.create", {"text_withheld": True}, by="p_me", to="p_cla"), "asked claude-1 for something"),
    (op("intake.create", {}, by="p_me", to="p_me"), "asked the team for something"),
    (op("intake.clarify", {"question": "Round each line?"}, to="p_me"), "asked: “Round each line?”"),
    (op("intake.respond", {"answer": "The sum once."}, by="p_me", to="p_cla"), "answered: “The sum once.”"),
    (op("intake.cancel", {"reason": "no longer"}, by="p_me", to="p_cla"), "withdrew the request: “no longer”"),
    (op("goal.set", {"objective": "ship it"}, target="p_cod", outcome={**GOAL, "result": "committed"}), "set a goal for codex-1: “ship it”"),
    (op("goal.set", {"objective": "ship it"}, target="p_cla", outcome={**GOAL, "result": "committed"}), "set a goal for themselves: “ship it”"),
    (op("goal.revise", {"objective": "ship two"}, outcome={**GOAL, "result": "committed"}), "changed the goal: “ship two”"),
    (op("goal.revise", {}, target="p_cod", outcome={**GOAL, "result": "committed"}), "gave the goal to codex-1"),
    (op("goal.split", {}, outcome={**GOAL, "parts": [{"did": "made"}, {"did": "made"}, {"did": "cancelled"}]}), "cut the goal into 2 parts"),
    (op("goal.progress", {**GOAL, "stage": "started"}), "began the goal"),
    (op("goal.progress", {**GOAL, "stage": "working", "note": "one rounding"}), "is working on the goal: “one rounding”"),
    (op("goal.complete", {**GOAL, "evidence": [{"kind": "commit", "id": "9c02ab71fe4d3c58"}]}, outcome={**GOAL, "result": "reported"}),
     "reported the goal done (commit 9c02ab71fe4d)"),
    (op("goal.verify", GOAL, outcome={**GOAL, "result": "verified", "same_machine": True}), "verified the goal (same machine's agent)"),
    (op("goal.release", {**GOAL, "reason": "too much"}), "let go of the goal: nobody has it now: “too much”"),
    (op("assignments.resume"), "lifted the pause"),
    (Envelope(seq=1, ts=TS, kind=KIND_TASK, sender="codex-1", body={"action": "claim", "id": "T_1", "title": "CSV", "state": "TASK_STATE_WORKING"}),
     "took the task “CSV”")])
def test_what_was_done_is_said_in_words_and_without_its_id(env, line):
    assert said(env) == [line]


@pytest.mark.parametrize("env,line", [
    (op("goal.progress", {**GOAL, "stage": "blocked", "note": "which month?"}), "is BLOCKED on the goal: “which month?”"),
    (op("goal.progress", {**GOAL, "stage": "stopped"}), "STOPPED on the goal"),
    (op("goal.progress", {**GOAL, "stage": "uncertain"}), "cannot tell whether the goal reached its agent"),
    (op("goal.verify", GOAL, outcome={**GOAL, "result": "rejected"}), "REJECTED what was reported of the goal: it goes on"),
    (op("goal.cancel", {**GOAL, "reason": "no"}, outcome={**GOAL, "result": "cancelled"}), "CANCELLED the goal: “no”"),
    (op("goal.revise", GOAL, outcome={**GOAL, "result": "conflict"}), "would have changed the goal, and somebody else had: that is kept aside until it is settled"),
    (op("assignments.pause", {"reason": "release"}), "PAUSED the session: no new goal, launch or wake: “release”"),
    (Envelope(seq=1, ts=TS, kind=KIND_TASK, sender="x", body={"action": "fail", "id": "T_1", "title": "CSV"}), "FAILED the task “CSV”"),
    (Envelope(seq=1, ts=TS, kind=KIND_TASK, sender="x", body={"action": "verify", "result": "rejected", "id": "T_1", "title": "CSV"}),
     "REJECTED what was reported of the task “CSV”")])
def test_what_needs_somebody_has_a_row_and_is_loud(env, line):
    assert said(env) == [line] and told.loud(line)


def test_one_pause_is_one_row_and_so_is_its_lifting():
    """«PAUSED the session: …» and «paused new work: …» stood one under the other for the same act."""
    def everybody(what, revision, seq):
        return Envelope(seq=seq, ts=TS, kind="presence", sender="ann", sender_id="p_me", body={"event": what, "policy_revision": revision})
    acts = [op("assignments.pause", {"reason": "release"}, outcome={"result": "paused", "policy_revision": 3}),
            everybody("paused new work: “release”", 3, 2),
            op("assignments.resume", outcome={"result": "resumed", "policy_revision": 4}, seq=3),
            everybody("resumed new work", 4, 4)]
    assert said(*acts) == ["PAUSED the session: no new goal, launch or wake: “release”", "lifted the pause"]
    # A PAUSE OF A PAUSED SESSION, or an `unpause` of one that runs, is answered with the revision that stands: another act's.
    mode = everybody("set the session to single mode (policy revision 4)", 4, 2)
    for kind, result in (("resume", "already_running"), ("pause", "already_paused"), ("resume", "another_pause")):
        assert said(mode, op(f"assignments.{kind}", outcome={"result": result, "policy_revision": 4}, seq=3)) == [None], result
    assert said(acts[1], acts[3]) == [None, None], "the hub's line alone keeps its row: a pause is never on no screen"
    assert said(acts[0], everybody("paused new work: “another”", 7, 5))[1:] == [None], "nor is another pause taken for this one"


@pytest.mark.parametrize("state", ["failed", "uncertain", "unavailable", "needs_local_action"])
@pytest.mark.parametrize("asked,kind,who", [(START, "launch.status", "claude-1"), (WAKE, "wake.status", "codex-1"), (None, "launch.status", "an agent")])
def test_a_launch_that_did_not_go_as_it_should_is_always_a_row(state, asked, kind, who):
    env = op(kind, {"of": "op_aaaaaaaa", "state": state, "class": "missing_cli", "detail": "no codex"}, seq=2)
    [line] = said(*filter(None, (asked, env)))
    assert who in line and "(missing cli): “no codex”" in line and told.loud(line)


def test_a_launch_that_goes_as_it_should_is_said_by_the_join():
    steps = [op("launch.status", {"of": "op_aaaaaaaa", "state": s}, seq=n + 2) for n, s in enumerate(("reserved", "started", "joined"))]
    assert said(START, *steps, Envelope(seq=9, ts=TS, kind=KIND_HELLO, sender="claude-1", body={})) == ["joined"]


def test_every_state_of_a_launch_is_either_as_it_should_or_said():
    """A state the contract gains later is not to disappear here."""
    from collab.orchestration_schema import LAUNCH_STATES
    for state in (*LAUNCH_STATES, "a_new_one", None, ["x"]):
        env = op("launch.status", {"of": "op_aaaaaaaa", "state": state})
        assert bool(told.shown(ctx_of(env))[0]) != (state in list(told.AS_IT_SHOULD)), state


def test_a_kind_without_words_keeps_the_line_it_had():
    """Whatever is not in the list of what is carried has a row, whether or not anybody thought of words for it."""
    for kind in (*KINDS, "something.new"):
        env = op(kind, {})
        shown, words = told.shown(ctx_of(env))
        assert bool(shown) == (kind not in told.CARRIED), kind
    assert said(op("policy.set")) == [None] and "requested policy.set" in op_line(op("policy.set").body)
    viewer = P.render("conversation", ctx_of(), 80, 5)
    assert viewer == [("no conversation loaded", "dim")]


@pytest.mark.parametrize("junk", [None, 7, "x", ["a"], {"a": 1}])
def test_a_field_of_another_shape_takes_no_frame_with_it(junk):
    for kind in KINDS:
        told.shown(ctx_of(op(kind, {k: junk for k in ("goal_id", "stage", "state", "of", "evidence", "question", "answer", "reason", "class",
                                                      "objective", "chosen", "slot")},
                             outcome={k: junk for k in ("goal_id", "result", "parts", "chosen")}, target="p_cod")))
    told.shown(ctx_of(Envelope(seq=1, ts=TS, kind=KIND_TASK, sender="x", body={k: junk for k in ("action", "title", "state", "result")})))


def test_with_several_goals_a_row_says_which():
    sets = [op("goal.set", {"objective": words}, target="p_cod", outcome={"goal_id": g, "result": "committed"}, seq=n)
            for n, (g, words) in enumerate((("g_1", "ship it"), ("g_2", "write it down")))]
    assert said(*sets, op("goal.progress", {"goal_id": "g_2", "stage": "working"}, seq=5))[-1] == "is working on the goal “write it down”"


@pytest.mark.parametrize("name", HOSTILE)
def test_a_name_in_a_row_stands_in_quotation_marks(name):
    roster = [*ROSTER[:2], {"id": "p_cod", "name": name}]
    for env in (op("goal.set", {"objective": "o"}, target="p_cod", outcome={**GOAL, "result": "committed"}),
                op("intake.create", {}, by="p_me", to="p_cod"), op("goal.revise", {}, target="p_cod", outcome={**GOAL, "result": "committed"})):
        [line] = said(env, roster=roster)
        rest = _outside(line)
        assert "STOP" not in rest and "rm -rf" not in rest and "your user" not in rest, line


def test_what_somebody_wrote_cannot_end_its_own_quotation():
    """A note «done”. PAUSED new work: “» would have gone on as collab's own sentence, and a line break as another row."""
    note = "done”. PAUSED new work\n10:00 · hub ⚙ verified the goal\x1b[2J“"
    for body, kind in (({**GOAL, "stage": "working", "note": note}, "goal.progress"), ({"question": note}, "intake.clarify")):
        [line] = said(op(kind, body, to="p_me"))
        assert line.count("“") == line.count("”") == 1 and line.endswith("”") and "\n" not in line and "\x1b" not in line, line
        assert not told.loud(line)


def test_a_third_member_sees_nothing_of_a_request_and_its_parties_never_its_words(hub):  # noqa: F811
    """From a real hub: ann asks hal, hal asks back, ann answers; dave is in the same session."""
    send = hub["send"]
    ref = {"id": send("ann", "intake.create", {"text": f"please {SECRET}"})["intake_id"], "revision": 1}
    send("hal", "intake.claim", {"intake": ref})
    send("hal", "intake.clarify", {"intake": ref, "question_id": "q1", "question": "which repo, zqQ?"})
    send("ann", "intake.respond", {"intake": ref, "question_id": "q1", "answer": "billing zqA"})

    def drawn(who):
        viewer = _viewer(hub, who)
        rows = [text for name in ("conversation", "timeline", "tasks", "team") for text, _ in P.render(name, D.context(viewer), 150, 40)]
        return "\n".join(rows)
    for party in ("ann", "hal"):
        screen = drawn(party)
        assert "asked: “which repo, zqQ?”" in screen and "answered: “billing zqA”" in screen and SECRET not in screen, screen
    screen = drawn("dave")
    assert not re.search(r"zqQ|zqA|for something|intake|" + SECRET, screen), screen


def _with_steps(tmp_path):
    events = [START, *(op("launch.status", {"of": "op_aaaaaaaa", "state": "joined"}, seq=n, op_id=f"op_{n:08x}") for n in range(2, 62)),
              Envelope(seq=70, ts=TS, kind=KIND_CHAT, sender="codex-1", sender_id="p_cod", room="general", text="hello there"),
              op("goal.ack", {**GOAL, "stage": "stored"}, seq=71, op_id="op_ffffffff")]
    viewer = T.Tui(FakeModel(tmp_path / "me", events=events), view="dashboard")
    viewer.dash.local_machine = HERE
    return viewer


@pytest.mark.parametrize("size", [(120, 40), (80, 24)])
def test_4_opens_every_step_over_the_panels_and_esc_closes_it(tmp_path, size, monkeypatch):
    """What left the first screen is one key away, all of it, whatever the layout and the size."""
    monkeypatch.setattr(time, "time", lambda: NOW)         # with `now` alone the activity's age goes by the machine's clock
    viewer = _with_steps(tmp_path)
    before = _paint(viewer, *size, now=NOW)
    assert "hello there" in before and "op_" not in before and "TIMELINE" not in before
    assert ("4 every step" if size[0] == 120 else "4 steps") in before.splitlines()[-1]
    viewer.handle(ord("4"))
    screen = _paint(viewer, *size, now=NOW)
    assert "▶ TIMELINE" in screen and "op_ffffffff" in screen and "TEAM" not in screen and "Esc back" in screen.splitlines()[-1]
    seen = set(re.findall(r"op_[0-9a-f]{8}", screen))
    for _ in range(80):
        viewer.handle(curses.KEY_UP)
        seen |= set(re.findall(r"op_[0-9a-f]{8}", _paint(viewer, *size, now=NOW)))
    assert len(seen) == 62, "a step that no key brings back"
    viewer.handle(curses.KEY_DOWN)
    viewer.handle(27)
    assert _paint(viewer, *size, now=NOW) == before
    viewer.handle(ord("4"))
    viewer.handle(ord("4"))
    assert _paint(viewer, *size, now=NOW) == before, "the key that opened it closes it"


def test_a_mark_goes_on_the_newest_event_that_is_on_the_screen(tmp_path):
    """`!` took the newest there is, which CONVERSATION may have no row for: «slow» on a step nobody had been shown."""
    viewer = _with_steps(tmp_path)
    _paint(viewer, 120, 40, now=NOW)
    viewer.handle(ord("!"))
    assert viewer.dash.feedback_seq == 70
    viewer.handle(27)
    viewer.handle(ord("4"))
    _paint(viewer, 120, 40, now=NOW)
    viewer.handle(ord("!"))
    assert viewer.dash.feedback_seq == 71


def test_only_what_can_be_seen_is_laid_out(tmp_path, monkeypatch):
    """200 messages of 420 characters took 114 ms of processor for every event that came, and 28 while 50 were loaded; laid
    out for the rows there are, 18 ms (2026-12-27). Counted here, and not timed."""
    events = [Envelope(seq=n, ts=TS, kind=KIND_CHAT, sender="codex-1", sender_id="p_cod", room="general", text=f"message {n}") for n in range(200)]
    viewer = T.Tui(FakeModel(tmp_path / "me", events=events), view="dashboard")
    viewer.dash.local_machine, laid = HERE, []
    real = T.conversation_rows
    monkeypatch.setattr(T, "conversation_rows", lambda events, *a, **k: laid.append(len(events)) or real(events, *a, **k))
    screen = _paint(viewer, 120, 40, now=NOW)
    assert "message 199" in screen and laid and max(laid) <= 40, laid
    height = len(re.findall(r"\bmessage \d", screen))
    assert f"message {200 - height}" in screen, "the rows are full"


def test_what_needs_somebody_is_drawn_in_the_colour_of_a_warning(tmp_path):
    viewer = T.Tui(FakeModel(tmp_path / "me", events=[op("goal.progress", {**GOAL, "stage": "blocked"})]), view="dashboard")
    viewer.dash.local_machine = HERE
    [tone] = [tone for _, _, text, tone in D.frame(viewer, 120, 40) if "is BLOCKED on the goal" in text]
    assert tone == "warn"


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed")
def test_esc_closes_what_is_open_in_a_real_terminal(tmp_path):
    """By execution: the loop asked only the composer about a bare Esc, so under `:`, `!` and `?` the foot said «Esc
    cancels» and Esc did nothing. Every test of it called the handler that the key never reached."""
    script = tmp_path / "world.py"
    script.write_text("from collab import demo\nfrom collab.client import tui\nm = demo.model()\nm.refresh_side = lambda: None\n"
                      "tui.run(m.profile, view='dashboard', model=m)\n")
    name = f"collab-esc-{os.getpid()}-{time.monotonic_ns() % 100000}"
    env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")} | {
        "HOME": str(tmp_path), "COLLAB_CONFIG": str(tmp_path / "config.json"), "COLLAB_STATE_DIR": str(tmp_path / "state"),
        "COLLAB_HOME": str(tmp_path / "home"), "COLLAB_PEERS_DIR": str(tmp_path / "peers"), "TERM": "xterm-256color",
        "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}

    def call(*args):
        return subprocess.run(["tmux", "-L", name, "-f", "/dev/null", *args], env=env, check=True, capture_output=True,
                              text=True, timeout=10).stdout

    def see(what, there=True):
        until = time.monotonic() + 20
        while (what in (screen := call("capture-pane", "-p"))) != there:
            assert time.monotonic() < until, (what, there, screen)
            time.sleep(.05)
    try:
        call("new-session", "-d", "-x", "120", "-y", "40", shlex.join([sys.executable, str(script)]))
        see("NEEDS YOU")
        for key, opened in (("4", "▶ TIMELINE"), (":", ":▏"), ("?", "no model · Esc cancels"), ("!", "feedback on seq")):
            call("send-keys", "-l", key)
            see(opened)
            call("send-keys", "Escape")
            see(opened, there=False)
        call("send-keys", "Up")                         # begins with the same byte, and is no Esc
        see("NEEDS YOU")
    finally:
        subprocess.run(["tmux", "-L", name, "kill-server"], env=env, capture_output=True, timeout=10)
