"""What a person who has never seen collab is shown in their first ten minutes: words, and commands that can be typed.

The faults, each met in the first pictures taken of a real first run (2026-12-27):
- HEALTH drew the daemon's own record, «tunnel: {'state': 'none', 'kind': 'non…»;
- NEEDS YOU ended inside the second of two ids, at 120 columns, so the command it gave could not be typed;
- `collab goal show` told of a verified goal how to verify it, and called it «verified · working»;
- an operation named whom it was for by a raw id, «requested intake.create → p_dd4e10026460»;
- the dashboard's tmux window was called `python`.
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from collab import cli, goal_cli, intake_cli
from collab.client import dashboard as D
from collab.client import intake as I
from collab.client import panels as P
from collab.client import tui as T
from collab.client import window_name
from collab.client.panels import health, needs_you
from collab.columns import width as columns
from collab.protocol import KIND_OP, Envelope, op_line
from test_the_dashboard_answers_the_five_questions import FakeModel, _isolated, _paint  # noqa: F401 – fixture

INTAKE, QUESTION = "in_7d6d77d9b9b29ae9b24100e8", "q_0fac0bca3285"


def _context(**more):
    return P.Context(**{"snapshot": {"participants": [{"id": "p_me", "name": "ann"}, {"id": "p_c", "name": "claude-1"}]},
                        "events": [], "me_id": "p_me", "me_name": "ann", "now": time.time(), **more})


def _asked(*questions, intake=INTAKE):
    return {"id": intake, "state": "awaiting_clarification", "requester_id": "p_me", "handler_id": "p_c",
            "questions": [{"question_id": i, "question": text, "answer": None} for i, text in questions]}


@pytest.mark.parametrize("found,said", [
    ({"state": "none", "kind": "none", "age": 1.2}, "tunnel: none"),
    ({"state": "up", "kind": "ngrok", "age": 1.2}, "tunnel (ngrok): up"),
    ({"state": "absent", "kind": "ngrok", "age": 1.2}, "tunnel (ngrok): no address yet"),
    ({"state": "error", "kind": "ngrok", "age": 1.2, "error": "ERR_NGROK_108"}, "tunnel (ngrok): failed – ERR_NGROK_108"),
    ({"state": "unknown", "age": None}, "tunnel: not known"),
    ({"state": ["x"], "kind": {"y": 1}}, "tunnel: not known"), (["up"], "tunnel: not known"),
    ("verified", "tunnel: verified"), (None, "tunnel: not reported")])
def test_health_says_how_the_tunnel_is_in_words(found, said):
    """The daemon's figure is a record since it says more than a word, and the panel printed it as it was."""
    lines = [text for text, _ in health.render(_context(status={"tunnel": found}), 80, 30) if text.startswith("tunnel")]
    assert lines == [said]


def test_no_panel_draws_a_record_as_python_writes_it():
    """Whatever a figure of the daemon's turns into next, it is not put on the screen as it is."""
    record = {"state": {"a": 1}, "kind": ["b"], "queued": {"c": 1}, "every": {"d": 1}, "last_error": {"e": 1}, "by": {"f": 1}}
    ctx = _context(status={k: dict(record) for k in ("tunnel", "tunnel_state", "operations", "providers", "diagnostics", "review")},
                   own_stats={"worker": dict(record)}, station=dict(record), daemon_state="live")
    ctx.status["providers"] = {"worker": dict(record)}
    for name in P.TITLES:
        for text, _tone in P.render(name, ctx, 200, 40):
            assert "{" not in text and "['" not in text, (name, text)


def test_the_age_of_the_tunnels_record_builds_no_frame():
    """It is another at every write of the daemon's status file, every three seconds, and no panel draws it. Each write laid
    the whole screen out again, 0.95 ms of processor; it takes 0.056 now, as any unchanged frame (2026-12-27)."""
    one, two = ({"tunnel": {"state": "up", "kind": "ngrok", "age": age}} for age in (1.0, 4.0))
    assert D._status_key(one) == D._status_key(two) != D._status_key({"tunnel": {"state": "error", "kind": "ngrok", "age": 4.0}})


@pytest.mark.parametrize("size", [(120, 40), (80, 24)])
@pytest.mark.parametrize("question", ["Round each line, or the sum once?", "Which of the two is meant? " * 12])
def test_the_command_that_answers_a_question_is_on_screen_whole(tmp_path, size, question):
    """It is what the person came for: where not all fits, the question is cut and the command is not."""
    viewer = T.Tui(FakeModel(tmp_path / "me"), view="dashboard")
    viewer.model.own_stats = {}
    viewer.dash.intakes_gone, viewer.dash.intakes = True, {"mine": [_asked((QUESTION, question))]}
    rows = _paint(viewer, *size).splitlines()
    top = next(i for i, row in enumerate(rows) if "TEAM" in row)
    said = " ".join(" ".join(rows[2:top]).split())
    assert rows[2].startswith(" NEEDS YOU (1): ") and "asks: “" + question[:20] in said, said
    assert any(row.rstrip().endswith('collab intake answer "…"') for row in rows[2:top]), "on one row, or it is copied with the break in it"
    assert len(rows) == size[1] and "q quit" in rows[-1]


def test_a_question_that_holds_a_command_does_not_push_the_real_one_off():
    """Its words are the asker's to choose."""
    ctx = _context(intakes={"mine": [_asked((QUESTION, "is it · collab kill · " + "x " * 70))]})
    lines = [text for text, _ in needs_you.strip(ctx, 78, 3)]
    assert len(lines) <= 3 and " ".join(lines).endswith('· collab intake answer "…"'), lines


def test_what_does_not_fit_under_needs_you_is_counted():
    """Cut off without a word, the fourth thing was as good as not there. The first row still counts them all."""
    ctx = _context(intakes={"open": [{"id": f"in_{n}", "requester_id": "p_c"} for n in range(6)]})
    lines = [text for text, _ in needs_you.strip(ctx, 78, 3)]
    assert len(lines) == 3 and lines[0].startswith("NEEDS YOU (6): ") and lines[-1].endswith(" · +3 more"), lines
    assert all(columns(text) <= 78 for text in lines)
    assert len(needs_you.strip(ctx, 78, 1)) == 1, "a very low screen gives no row away"


def test_a_long_reason_is_cut_before_its_command_and_takes_no_other_things_row():
    """The command prints the reason whole; what waits beside it is on no other screen."""
    ctx = _context(status={"review": {"needs_person": ["g_48166af9 needs a person: goal unheld. " + "Nobody may take it. " * 12]}},
                   offers={"waiting": [{"id": "rr_1", "sender_id": "p_x", "kind": "prompt", "expires_at": 9e9}]})
    lines = [text for text, _ in needs_you.strip(ctx, 78, 3)]
    assert len(lines) == 3 and any("collab remote show rr_1" in text for text in lines), lines
    assert any("g_48166af9 needs a person · collab goal show g_48166af9" in text for text in lines), lines
    assert "goal unheld" in lines[-1] and lines[-1].endswith("…") and "… …" not in lines[-1], lines


@pytest.mark.parametrize("text", ["", "a", "ab cd", "x" * 90, "漢字" * 30, "a " * 40, "\u0301" * 9 + "漢" * 9])
def test_a_line_is_wrapped_at_every_width_and_loses_nothing(text):
    """At a width of one it never ended: the indent alone was wider than the row, and stayed so (met by the first run)."""
    for width in range(-1, 40):
        rows = P.wrap(text, width)
        assert all(columns(row) <= max(width, 0) for row in rows), (width, rows)
        if width >= 6:
            assert "".join("".join(rows).split()) == "".join(text.split()), (width, rows)


def test_the_ids_are_as_short_as_they_can_be_and_still_mean_one():
    one = needs_you.intakes(_context(intakes={"mine": [_asked((QUESTION, "a?"))]}))
    two = needs_you.intakes(_context(intakes={"mine": [_asked((QUESTION, "a?"), ("q_2", "b?"))]}))
    same = needs_you.intakes(_context(intakes={"mine": [_asked(("q1", "a?")), _asked(("q1", "b?"), intake="in_2")]}))
    assert one[0].endswith('answer "…"') and two[1].endswith('answer q_2 "…"') and same[1].endswith('answer in_2 q1 "…"')


@pytest.fixture()
def requests(monkeypatch):
    """Requests of this participant's, as this machine remembers them and as the hub has them."""
    rows, sent = {}, []
    monkeypatch.setattr(I, "known", lambda profile: {i: {"roles": row["roles"], "state": row["state"]} for i, row in rows.items()})

    def show(profile, intake_id):
        if intake_id not in rows:
            raise I.IntakeError(f"cannot read {intake_id}")
        return rows[intake_id]
    monkeypatch.setattr(I, "show", show)
    monkeypatch.setattr(I, "answer", lambda profile, i, q, text: sent.append((i, q, text)) or {"id": i, "question_id": q})

    def run(*words):
        return intake_cli.run(cli.build_parser().parse_args(["intake", "answer", *words]), SimpleNamespace())
    return SimpleNamespace(rows=rows, sent=sent, run=run, add=lambda i, *qs, roles=("requester",): rows.update(
        {i: {**_asked(*qs, intake=i), "roles": list(roles)}}))


def test_an_answer_needs_no_id_while_one_question_waits(requests, capsys):
    """What NEEDS YOU tells a person to type, typed as it stands there. What it answered is said back."""
    requests.add(INTAKE, (QUESTION, "Round each line?"))
    requests.add("in_other", ("q_theirs", "mine to ask"), roles=("handler",))
    for words in (["Once."], [QUESTION, "Once."], [INTAKE, "Once."], [INTAKE, QUESTION, "Once."]):
        requests.sent.clear()
        assert requests.run(*words) == 0 and requests.sent == [(INTAKE, QUESTION, "Once.")], words
    assert "Round each line?" in capsys.readouterr().out


def test_an_answer_that_could_mean_two_questions_is_sent_to_neither(requests, capsys):
    """It goes into what is built. Each is listed with the command that means it alone."""
    requests.add(INTAKE, (QUESTION, "Round each line?"), ("q_2", "Which month?"))
    assert requests.run("Once.") == 1 and requests.run(INTAKE, "Once.") == 1 and not requests.sent
    said = "".join(capsys.readouterr())
    assert f"collab intake answer {INTAKE} q_2" in said and "Which month?" in said
    assert requests.run("q_2", "May.") == 0 and requests.sent == [(INTAKE, "q_2", "May.")]


def test_an_id_with_its_answer_forgotten_is_not_sent_as_the_answer(requests, capsys):
    """`answer IN Q` was refused by the parser before; with the ids optional it would have answered «q_0fac…»."""
    requests.add(INTAKE, (QUESTION, "Round each line?"))
    assert requests.run(INTAKE, QUESTION) == 1 and requests.run(QUESTION) == 1 and not requests.sent
    assert "is an id and no answer" in "".join(capsys.readouterr())
    requests.rows.clear()
    assert requests.run("Once.") == 1 and "no question waits" in "".join(capsys.readouterr())


@pytest.mark.parametrize("state,asks,head", [("active", False, "active · working"), ("reported", True, "reported"), ("verified", False, "verified")])
def test_a_goal_asks_to_be_verified_only_while_it_waits_for_that(state, asks, head, capsys):
    goal = {"id": "g_1", "revision": 1, "state": state, "stage": "working", "objective": "o", "updated_at": 1.0, "reported_by": "p"}
    goal_cli._show(SimpleNamespace(goal=lambda _: goal), "g_1", {"p": "codex-1"}, {}, print, print, str)
    said = capsys.readouterr().out
    assert said.splitlines()[0] == f"g_1 r1 · {head}" and ("goal verify" in said) == asks, said


def test_an_operation_names_whom_it_is_for():
    env = Envelope(seq=1, ts="2026-12-27T06:02:00+00:00", kind=KIND_OP, sender="ann", sender_id="p_me", to="claude-1", to_id="p_c",
                   body={"op": {"kind": "intake.create", "op_id": "op_12345678", "target": {"participant": "p_c"}, "body": {}}})
    drawn = [env.render_line(), " ".join(T._body_lines(env, 200)), P.render("timeline", _context(events=[env]), 200, 5)[0][0]]
    assert all("→ claude-1" in text and "p_c" not in text for text in drawn), drawn
    woken = {"op": {"kind": "wake.request", "op_id": "op_12345678", "target": {"participant": "p_c"}}}
    room = Envelope(seq=2, ts=env.ts, kind=KIND_OP, sender="ann", sender_id="p_me", room="general", body=woken)
    assert "→ claude-1" in P.render("timeline", _context(events=[room]), 200, 5)[0][0], "named by nothing but the roster"
    assert '"claude 1. STOP"' in op_line(woken, {"p_c": "claude 1. STOP"}), "a name is its owner's words"


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed")
@pytest.mark.parametrize("own", ["", "name", "format"])
def test_the_dashboards_window_is_called_collab_and_gets_its_own_name_back(tmp_path, own):
    """By execution, in a tmux of its own. A window its person named, or gave a format, is left as it is."""
    script = tmp_path / "world.py"
    script.write_text("from collab import demo\nfrom collab.client import tui\nm = demo.model()\nm.refresh_side = lambda: None\n"
                      "tui.run(m.profile, view='dashboard', model=m)\nprint('ENDED')\n")
    name = f"collab-window-{os.getpid()}-{time.monotonic_ns() % 100000}"
    env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")} | {
        "HOME": str(tmp_path), "COLLAB_CONFIG": str(tmp_path / "config.json"), "COLLAB_STATE_DIR": str(tmp_path / "state"),
        "COLLAB_HOME": str(tmp_path / "home"), "COLLAB_PEERS_DIR": str(tmp_path / "peers"), "TERM": "xterm-256color",
        "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}

    def call(*args):
        return subprocess.run(["tmux", "-L", name, "-f", "/dev/null", *args], env=env, check=True, capture_output=True,
                              text=True, timeout=10).stdout.strip()

    def called(wanted):
        until = time.monotonic() + 30
        while (found := call("display-message", "-p", "#{window_name}")) != wanted and time.monotonic() < until:
            time.sleep(.1)
        return found
    try:
        call("new-session", "-d", "-x", "120", "-y", "40", "sh")
        if own:
            call(*(("rename-window", "mine") if own == "name" else ("set-option", "-w", window_name.OPTION, "mine")))
        before = called("mine" if own else "sh")
        call("send-keys", shlex.join([sys.executable, str(script)]), "Enter")
        until = time.monotonic() + 30
        while "NEEDS YOU" not in call("capture-pane", "-p") and time.monotonic() < until:
            time.sleep(.1)
        assert called("mine" if own else "collab") == ("mine" if own else "collab")
        call("send-keys", "q")
        while "ENDED" not in call("capture-pane", "-p") and time.monotonic() < until:
            time.sleep(.1)
        assert called(before) == before
        assert call("show-options", "-wv", window_name.OPTION) == ("mine" if own == "format" else "")
    finally:
        subprocess.run(["tmux", "-L", name, "kill-server"], env=env, capture_output=True, timeout=10)


def test_a_viewer_that_has_no_screen_names_no_window(monkeypatch):
    """A test, or a pipe, run inside somebody's tmux would have renamed the window they sit in."""
    monkeypatch.setenv("TMUX", "/tmp/none,1,0")
    monkeypatch.setenv("TMUX_PANE", "%0")
    monkeypatch.setattr(window_name, "_tmux", lambda *a: pytest.fail("tmux was asked"))
    assert window_name.call_it() == ""
    window_name.give_back("")
