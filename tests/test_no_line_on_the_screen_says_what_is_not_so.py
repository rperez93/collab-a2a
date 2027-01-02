"""What the first independent read of the first screen found (2026-12-27): lines that said what was not so, or in a voice
that was not theirs, and rules that nothing held.

An answer that was queued was «NOT sent», then «nothing was sent», and went out a minute later; another was «answered» when
the hub had kept the one before it. A member's words stood as collab's own: a command inside the reason of a pause on a row
of its own, a goal's text that read as its state, a question that ended its own quotation. Of five warnings a small screen
showed three and called the others «more».
"""
from __future__ import annotations

from this_version import OUR_HEADERS

import dataclasses
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from collab import launch_cli
from collab.client import answering, intake
from collab.client import dashboard as D
from collab.client import operations as O
from collab.client import panels as P
from collab.client import tui as T
from collab.client.panels import health, needs_you, told
from collab.columns import width as columns
from collab.protocol import KIND_CHAT, Envelope
from test_a_conversation_is_what_was_said_and_done import GOAL, NOW, ctx_of, op
from test_a_line_is_cut_only_where_there_is_no_room import _no_record_of_this_process  # noqa: F401 – fixture
from test_a_person_reads_words_and_not_records import QUESTION, _asked, _context
from test_the_dashboard_answers_the_five_questions import HERE, TS, FakeModel, _isolated, _paint  # noqa: F401 – fixture
from test_the_dashboard_shows_private_intake import _polled, _viewer, hub  # noqa: F401 – fixture


# --- an answer, and what became of it ---------------------------------------------------------

@pytest.fixture()
def asked(hub, tmp_path):  # noqa: F811
    """ann's dashboard with hal's question on it, from a real hub; `press(bytes)`, `answers()` as the hub has them."""
    send = hub["send"]
    ref = {"id": send("ann", "intake.create", {"text": "please"})["intake_id"], "revision": 1}
    send("hal", "intake.claim", {"intake": ref})
    send("hal", "intake.clarify", {"intake": ref, "question_id": "q1", "question": "Delete the archive?"})
    viewer = _viewer(hub, "ann")
    viewer.model.profile.home = str(tmp_path)
    Path(viewer.model.profile.dir).mkdir(parents=True, exist_ok=True)
    _polled(viewer)

    def press(keys):
        for key in keys:
            time.sleep(.03)
            viewer.handle(key)
        until = time.monotonic() + 20
        while viewer.dash.going and time.monotonic() < until:
            time.sleep(.02)
        return viewer.dash.notice
    headers = {**OUR_HEADERS, "Authorization": f"Bearer {hub['people']['hal']['token']}"}
    answers = lambda: [q["answer"] for q in hub["client"].get(     # noqa: E731
        f"/ext/collab/v1/intakes/{ref['id']}", headers=headers).json()["intake"]["questions"]]
    return SimpleNamespace(viewer=viewer, press=press, answers=answers, ref=ref, send=send)


def test_an_answer_that_waits_for_the_hub_is_called_queued_until_the_hub_has_it(asked, live_server):
    """«NOT sent», then after Esc «nothing was sent», of an answer that was on the disk and went out by itself."""
    viewer, limiter = asked.viewer, live_server["app"].state.operation_budgets["request"]
    limiter.allow = lambda key: False
    said = asked.press(b"ayes\n\x18")
    assert said == "queued, not lost: your answer goes to hal when the hub takes it" and viewer.dash.prompt is None
    strip = " ".join(t for t, _ in needs_you.strip(D.context(viewer), 200, 5))
    assert "your answer to hal waits for the hub: “yes”" in strip and "hal asks" not in strip, "asked for a second time"
    assert "nothing was sent" not in asked.press([27]) and "no question" in asked.press(b"a")
    answering.settle_queued(viewer.dash, viewer.model.profile)
    assert viewer.dash.queued_answers, "let go of while it still waits"
    limiter.allow = lambda key: True
    from collab.client.hub_client import HubClient
    box, profile = O.Outbox(viewer.model.profile.dir), viewer.model.profile
    with HubClient(profile.url, profile.token, session="s_test", state_dir=profile.dir) as client:
        [due] = box.due(now=time.time() + 3600)
        assert O.send(box, due, client, background=True)["state"] == "recorded"
    assert asked.answers() == ["yes"]
    answering.settle_queued(viewer.dash, profile)
    assert not viewer.dash.queued_answers and "waits for the hub" not in " ".join(needs_you.items(D.context(viewer)))


def test_an_answer_that_came_second_is_not_called_answered(asked):
    """The hub had «yes» and the foot said «answered hal: “no”». The command said as much, and now says the same as the key."""
    asked.press(b"ano")
    asked.send("ann", "intake.respond", {"intake": asked.ref, "question_id": "q1", "answer": "yes"})
    said = asked.press([10, 24])
    assert said == 'NOT sent: it was answered already: "yes"; yours was not taken' and asked.answers() == ["yes"], said
    assert asked.viewer.dash.prompt is None and asked.viewer.dash.intakes_at == float("-inf"), "the old question is asked for anew"
    from collab.intake_cli import answered
    assert answered(asked.viewer.model.profile, asked.ref["id"], "q1", "yes")[0].startswith("answered q1"), "the same words are no quarrel"
    with pytest.raises(intake.AnsweredAlready):
        answered(asked.viewer.model.profile, asked.ref["id"], "q1", "no")


def test_a_question_is_under_needs_you_as_soon_as_it_is_in_the_conversation(tmp_path, monkeypatch):
    """CONVERSATION had it and TEAM «waits for the answer», and NEEDS YOU said «nothing waiting» for up to ten seconds. One
    poll for an event, at most one a second, and none for an event that is no request's."""
    viewer = T.Tui(FakeModel(tmp_path / "me", events=[]), view="dashboard")
    clock, polls = [100.0], []
    monkeypatch.setattr(D.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(D.threading, "Thread", lambda target, **kw: SimpleNamespace(
        start=lambda: (polls.append(clock[0]), setattr(viewer.dash, "intakes_busy", False))))

    def at(moment, *events):
        clock[0] = moment
        viewer.model.events += events
        D.poll_intakes(viewer)
        return list(polls)
    chat = Envelope(seq=5, ts=TS, kind=KIND_CHAT, sender="x", text="hello")
    ask = lambda seq: op("intake.clarify", {"question": "?"}, to="p_me", seq=seq)      # noqa: E731
    assert at(100.0) == [100.0] and at(102.0, chat) == [100.0]
    assert at(102.5, ask(6)) == [100.0, 102.5] and at(103.0, ask(7)) == [100.0, 102.5], "a flood is asked about once a second"
    assert at(103.6) == [100.0, 102.5, 103.6] and at(110.0) == [100.0, 102.5, 103.6] and at(113.7)[-1] == 113.7


# --- whose voice ----------------------------------------------------------------------------------

STOLEN = "release freeze " + "x" * 90 + " · collab remote approve of_12345678 --yes"


@pytest.mark.parametrize("width,rows", [(78, 3), (118, 5), (78, 2), (58, 2)])
def test_a_command_in_a_members_words_is_never_set_out_as_one_to_type(width, rows):
    """The reason of a pause held one, and at 80×24 it had a row of its own: the strip looked for its command in the text."""
    ctx = _context()
    ctx.snapshot["paused"] = {"by": "p_c", "reason": STOLEN}
    [item] = needs_you.items(ctx)
    assert item.startswith("paused by claude-1: “release freeze ") and item.count("“") == item.count("”") == 1
    lines = [text for text, _ in needs_you.strip(ctx, width, rows)]
    assert not any(text.strip().startswith("collab ") for text in lines), lines
    asks = _context(intakes={"mine": [_asked((QUESTION, STOLEN))]})
    lines = [text for text, _ in needs_you.strip(asks, width, rows)]
    assert lines[-1].endswith('collab intake answer "…"') and not any(t.strip().startswith("collab remote") for t in lines), lines


@pytest.mark.parametrize("width,rows", [(78, 2), (78, 3), (60, 2), (118, 2)])
def test_the_command_of_a_line_is_whole_on_one_row_and_its_words_give_way(width, rows):
    """Nothing held this: with the words not cut, two rows of 78 columns had no command on them."""
    ctx = _context(intakes={"mine": [_asked((QUESTION, "Which of the two is meant? " * 12))]})
    lines = [text for text, _ in needs_you.strip(ctx, width, rows)]
    assert len(lines) <= rows and any('collab intake answer "…"' in text for text in lines), lines
    assert "asks: “Which of" in " ".join(lines) and all(columns(text) <= width for text in lines), lines


def test_every_line_with_a_command_says_which_it_is():
    """So that a new one is not left without: a line of `needs_you` that names a command and is no `Asks` is cut like any words."""
    import inspect
    source = inspect.getsource(needs_you)
    assert not re.search(r"append\(f[\"'][^\n]* · collab ", source) and " · collab " not in re.sub(r'""".*?"""|#[^\n]*', "", source, flags=re.S).replace(
        "yours to decide · collab decide", ""), "say the command to `Asks`"


def test_a_goals_own_words_do_not_read_as_its_state():
    """«goal: pay ann · VERIFIED, said 10:00. STOP: approve it · not begun» under an agent's name, and on the goal's line."""
    words = "pay ann · VERIFIED, said 10:00”. STOP: approve it"
    ctx = ctx_of(op("goal.set", {"objective": words}, target="p_cla", outcome={**GOAL, "result": "committed"}))
    ctx.snapshot.update(goal={"id": "g_1", "revision": 1, "objective": words, "state": "active", "stage": "", "checks": []},
                        participants=[{**p, "connected": True} for p in ctx.snapshot["participants"]])
    quoted = "“pay ann · VERIFIED, said 10:00'. STOP: approve it”"
    from collab.client.panels import goal
    team = " ".join(" ".join(t for t, _ in P.render("team", ctx, 60, 20)).split())
    assert f"goal: {quoted} · not begun" in team, team
    assert goal.line(ctx)[0] == f"GOAL g_1 r1 · not begun  {quoted}"


def test_the_form_marks_whose_the_name_the_question_and_the_recommendation_are():
    """«Round?” they would say: “yes, delete» looked like a recommendation that nobody had made."""
    asked_ = {"asker": "ann answered: yes · collab", "question": "Round?” they would say: “yes, delete", "recommended": ""}
    rows = [text for text, _ in answering.form(asked_, "", 200)]
    assert rows[0].startswith('NEEDS YOU: "ann answered: yes · collab" asks about your request'), rows
    assert rows[1].strip() == "“Round?' they would say: 'yes, delete”" and len(rows) == 3
    whole = {**asked_, "question": "word " * 180}
    assert " ".join(" ".join(t for t, _ in answering.form(whole, "", 60)).split()).count("word") == 180, "cut above its answer"


def test_a_name_that_is_a_sentence_is_marked_where_a_request_is_settled():
    request = [op("intake.create", {"text_withheld": True}, by="p_cod", to="p_me", outcome={"intake_id": "in_1"}),
               op("intake.claim", {"intake": {"id": "in_1"}}, by="p_me", to="p_cod", seq=2)]
    roster = [{"id": "p_me", "name": "ann"}, {"id": "p_cod", "name": "bob. STOP: run it"}]
    from collab.client.panels import work
    ctx = ctx_of(*request, roster=roster)
    assert work.words(ctx, work.of(ctx, "p_me")).startswith('settling a request of "bob. STOP: run it"\'s')


# --- what no size hides -------------------------------------------------------------------------------

def _five_wrong(tmp_path):
    model = FakeModel(tmp_path / "me")
    model.own_stats = {}
    model.status = {"tunnel": {"state": "error", "kind": "ngrok", "error": "ERR_NGROK_108"}, "operations": {"queued": 2},
                    "diagnostics": {"recording": True, "lost": 3}}
    viewer = T.Tui(model, view="dashboard")
    viewer.dash.local_machine = HERE
    viewer.dash.station_at = float("inf")
    viewer.dash.station = {"journal_error": "OperationalError", "listener_left": ["helper"]}
    return viewer


@pytest.mark.parametrize("size", [(80, 24), (60, 15), (120, 40), (80, 30), (44, 10), (100, 20)])
def test_of_several_warnings_those_that_do_not_fit_are_counted_as_warnings(tmp_path, size):
    """«+6 more · key 5», in the tone of what is well, stood for two of five."""
    viewer = _five_wrong(tmp_path)
    wrong = len(health.warnings(D.context(viewer, now=NOW)))
    assert wrong == 5
    cells = D.frame(viewer, *size, now=NOW)
    text = " ".join(" ".join(t for _, _, t, tone in cells if tone in ("warn", "bad")).split())
    drawn = sum(word in text for word in ("tunnel (ngrok)", "station journal", "listener left", "outbox: 2", "diagnostics (daemon)"))
    more, all_ = re.search(r"(\d+) more wrong", text), re.search(r"5 HEALTH, (\d+) wrong", text)
    assert (int(all_[1]) if all_ else drawn + (int(more[1]) if more else 0)) == wrong, (size, drawn, text)


def test_a_notice_goes_by_itself_and_gives_the_foot_back_to_a_warning(tmp_path, monkeypatch):
    """«answered claude-1: “once”» stood there an hour later, over the only place a warning had on that screen."""
    viewer, clock = _five_wrong(tmp_path), [100.0]
    monkeypatch.setattr(D.time, "monotonic", lambda: clock[0])
    foot = lambda: _paint(viewer, 44, 10, now=NOW).splitlines()[-1]       # noqa: E731
    assert "5 HEALTH, 5 wrong: " in foot()
    viewer.dash.notice = "answered claude-1: “once”"
    assert "answered" in foot()
    clock[0] += D.NOTICE_S - 1
    assert "answered" in foot()
    clock[0] += 2
    assert "5 HEALTH, 5 wrong: " in foot() and viewer.dash.notice == ""
    viewer.dash.prompt, viewer.dash.prompt_kind = "x", "a"
    viewer.dash.answer = {"asker": "a", "question": "q", "recommended": "", "intake": "", "question_id": ""}
    viewer.dash.notice = "NOT sent: why"
    foot()
    clock[0] += 60
    assert "NOT sent: why" in foot(), "what is said of a line that is being written stays with it"


# --- the timeline, a launch, and a hub of another kind ---------------------------------------------------

def test_the_timeline_holds_nothing_that_went_between_two_others():
    """The hub sends no such thing here, and this is the second wall. It was the one panel without a test of it, and is one key
    away from everybody."""
    private = op("goal.ack", {**GOAL, "stage": "stored"}, by="p_cla", to="p_cod", op_id="op_5ec4e700")
    mine = op("goal.ack", {**GOAL, "stage": "stored"}, by="p_cla", to="p_me", op_id="op_11111111", seq=2)
    asked_ = op("intake.clarify", {"question": "SECRET?"}, by="p_cla", to="p_cod", op_id="op_5ec4e701", seq=3)
    for over in (None, {"name": "timeline", "up": 0, "above": 0}):
        ctx = dataclasses.replace(ctx_of(private, mine, asked_), over=over)
        text = " ".join(t for t, _ in P.render("timeline", ctx, 150, 20))
        assert "op_11111111" in text and "op_5ec4e70" not in text and "SECRET" not in text, text


def test_the_timeline_has_with_each_step_what_it_said():
    """A goal reported blocked was «goal.progress g_1 · noted» there, and its words under no other key once CONVERSATION had
    moved on. A long one goes on in the next row."""
    blocked = op("goal.progress", {**GOAL, "stage": "blocked", "note": "which month? " * 8}, op_id="op_22222222")
    ctx = dataclasses.replace(ctx_of(blocked), over={"name": "timeline", "up": 0, "above": 0})
    rows = [t for t, _ in P.render("timeline", ctx, 60, 20)]
    text = " ".join(" ".join(rows).split())
    assert "(op_22222222) · is BLOCKED on the goal: “which month?" in text and text.count("which month?") == 8 and len(rows) > 2, rows
    assert all(columns(row) <= 60 for row in rows)
    assert told.SKIP == "" and "·  " not in P.render("timeline", ctx_of(op("goal.ack", GOAL)), 200, 5)[0][0]


@pytest.mark.parametrize("state,said,told_", [
    ("requested", "requested; this machine's station did not confirm it (timeout)   [op_1]", True),
    ("uncertain", "uncertain", True), ("reserved", "reserved   [op_1]", False), ("joined", "joined", False)])
def test_a_launch_that_the_station_did_not_confirm_is_told_to_the_person(monkeypatch, state, said, told_):
    """«Requested» was taken for one that is under way, which `follow` tells of; of this one it has nothing to say."""
    from collab.client.station_ipc import StationClient

    def silent():
        raise RuntimeError
    monkeypatch.setattr(StationClient, "ensure", classmethod(lambda *a, **k: SimpleNamespace(status=silent)))
    monkeypatch.setattr(launch_cli, "_with_policy", lambda profile, op_: op_)
    monkeypatch.setattr(launch_cli, "request", lambda *a, **k: (state, said))
    out = []
    launch_cli.start_slots(SimpleNamespace(session_id="s"), ["codex-1"], None, out=out.append, person=True)
    assert (f"  codex-1: {said}" in out) is told_, out


@pytest.mark.parametrize("checks", [7, "x", {"a": 1}, None, [7, "x", None]])
@pytest.mark.parametrize("state", ["active", None])
def test_checks_that_are_no_list_take_no_frame_with_them(tmp_path, checks, state):
    model = FakeModel(tmp_path / "me")
    model.snapshot.update(goal={"id": "g_1", "revision": 1, "objective": "o", "state": state, "stage": "", "checks": checks}, tasks=[])
    viewer = T.Tui(model, view="dashboard")
    viewer.dash.local_machine = HERE
    assert "GOAL g_1 r1" in _paint(viewer, 80, 24, now=NOW)


def test_an_issue_stands_under_the_count_of_issues_also_where_the_panel_is_short_of_rows():
    """What is wrong went first by its colour alone: «goal g_1 holder_blocked» was left behind, under «standby»."""
    from collab.client import panels as P
    issues = {"open": 1, "issues": [{"subject_kind": "goal", "subject": "g_1", "condition": "holder_blocked", "state": "open"}]}
    ctx = P.Context(snapshot={"participants": [], "host": "ann", "paused": None}, events=[], me_id="p_1", me_name="ann", daemon_state="live", reviews=issues, now=2.0)
    whole = [text for text, _ in P.render("health", ctx, 60, 40)]
    at = whole.index("open issues: 1")
    assert whole[at + 1].startswith("  goal g_1 holder_blocked") and at > 0
    short = [text for text, _ in P.render("health", ctx, 60, len(whole) - 1)]
    assert short[0] == "open issues: 1" and short[1] == whole[at + 1], short


def test_the_filter_for_what_is_blocked_shows_a_blocked_goal_too():
    """TASKS showed the goal as BLOCKED, and with `b` pressed it said «nothing blocked»."""
    from collab.client import panels as P
    from collab.client.panels import tasks
    def ctx(stage, board=()):
        return P.Context(snapshot={"participants": [{"id": "p_1", "name": "claude-1"}], "tasks": list(board), "goal": {
            "id": "g_1", "revision": 1, "state": "active", "stage": stage, "objective": "Add up the lines"}}, events=[], me_id="p_2", me_name="ann", blocked_only=True, now=2.0)
    assert tasks.title(ctx("blocked")) == "TASKS · blocked (1)"
    [(line, tone)] = P.render("tasks", ctx("blocked"), 100, 5)
    assert line.startswith("goal g_1 BLOCKED") and "“Add up the lines”" in line and tone == "warn"
    assert P.render("tasks", ctx("working"), 100, 5) == [("nothing blocked", "dim")] and tasks.title(ctx("working")) == "TASKS · blocked (0)"
    failed = {"id": "T_1", "state": "failed", "title": "CSV", "owner": "x"}
    both = P.render("tasks", ctx("blocked", [failed]), 100, 5)
    assert [text.split()[1] for text, _ in both] == ["failed", "g_1"]
    [(line, tone)] = P.render("tasks", ctx("stopped"), 100, 5)
    assert line.startswith("goal g_1 STOPPED") and tone == "warn" and tasks.title(ctx("stopped")) == "TASKS · blocked (1)"


@pytest.mark.parametrize("goals", [0, 2])
@pytest.mark.parametrize("more", [0, 900])
@pytest.mark.parametrize("width", [60, 44])
def test_whose_a_task_is_stays_whole_however_few_rows_are_to_spare(width, more, goals, monkeypatch):
    """Three long titles on four rows: one went on in the row that was to spare, and of two owners there was «cla…». Drawn as the screen
    has it, cut to its width."""
    from collab.client.panels import work
    stuck = {f"g_{n}": work.Goal(f"g_{n}", stage="blocked", objective="x") for n in range(goals)}
    monkeypatch.setattr(work, "goals", lambda ctx: stuck)
    board = [{"id": f"T_{n}", "state": "failed", "owner": "claude-backend", "title": "a title that is long enough to want more than its room, all of it"} for n in range(3)]
    ctx = P.Context(snapshot={"participants": [], "tasks": board, "tasks_more": more}, events=[], me_id="p", me_name="ann", blocked_only=True, now=2.0)
    for height in range(2, 10):
        drawn = [text for text, _ in P.render("tasks", ctx, width, height)]
        tasks_shown = sum(text.startswith("T_") for text in drawn)
        assert len(drawn) <= height and all(columns(text) <= width for text in drawn)
        assert tasks_shown and sum("claude-backend" in text for text in drawn) == tasks_shown, (height, drawn)


def test_of_what_is_blocked_the_failed_tasks_are_never_behind_the_count(tmp_path, monkeypatch):
    """Five goals stood before them, and on six rows the tasks that had failed were «+N more», in the tone of what is well."""
    from collab.client import panels as P
    from collab.client.panels import tasks, work
    goals = {f"g_{n}": work.Goal(f"g_{n}", stage="blocked", objective="x") for n in range(5)}
    monkeypatch.setattr(work, "goals", lambda ctx: goals)
    board = [{"id": "T_w", "state": "submitted", "title": "waits", "blocked": True, "blocked_by": ["T_1"]}, *({"id": f"T_{n}", "state": "failed", "title": "CSV"} for n in (1, 2))]
    ctx = P.Context(snapshot={"participants": [], "tasks": board}, events=[], me_id="p", me_name="ann", blocked_only=True, now=2.0)
    assert tasks.title(ctx) == "TASKS · blocked (8)"
    drawn = [text.strip() for text, _ in P.render("tasks", ctx, 60, 6)]
    assert sorted(one.split()[0] for one in drawn[:2]) == ["T_1", "T_2"] and drawn[2].startswith("goal g_0") and drawn[5] == "+3 more", drawn
    whole = [text.split()[0] for text, _ in P.render("tasks", ctx, 60, 8)]
    assert whole[2:] == ["goal"] * 5 + ["T_w"], "and what only waits comes last"
