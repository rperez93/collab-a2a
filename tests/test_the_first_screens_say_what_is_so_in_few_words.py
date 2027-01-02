"""The words a newcomer meets around the panels: the title, the plan, the counts, and what `collab status` tells a person.

Each was true and of no use, or true of somebody else (a walk through a first session, 2026-12-27): «skill approvals not shown
here yet» for ever, a session's id where its project was meant, «nothing new» twice under SINCE YOU LEFT while a question
waited, a person counted among the agents, a public route «not checked yet» where there is none, how the terminal was proven,
«nothing has started» under a list of running agents, and an order to «arm your monitor» to somebody at a dashboard.
"""
from __future__ import annotations

import dataclasses
import json
import os
from types import SimpleNamespace

import pytest

from collab import cli, hosttool, launch_cli
from collab.client import dashboard as D
from collab.client import panels as P
from collab.client import tui as T
from collab.client.panels import health, needs_you, since
from collab.protocol import KIND_CHAT, KIND_HELLO, Envelope
from test_a_conversation_is_what_was_said_and_done import ctx_of, op, said
from test_the_bare_command_shows_before_it_starts import plan
from test_the_dashboard_answers_the_five_questions import HERE, TS, FakeModel, _isolated, _paint  # noqa: F401 – fixture

NOW = 1_800_000_000.0


def _viewer(tmp_path, *, title="s_57bad2ea", repo="billing-api", events=()):
    model = FakeModel(tmp_path / "me", events=list(events), snapshot={
        "session_id": "s_57bad2ea", "title": title, "participants": [{"id": "p_me", "name": "claude-1", "repo": repo, "connected": True}]})
    model.own_stats = {}
    viewer = T.Tui(model, view="dashboard")
    viewer.dash.local_machine = HERE
    return viewer


@pytest.mark.parametrize("title,repo,bar", [
    ("s_57bad2ea", "billing-api", " billing-api · s_57bad2ea · you are "), ("The ledger", "billing-api", " The ledger · you are "),
    ("s_57bad2ea", "", " s_57bad2ea · you are "), ("s_57bad2ea", ["x"], " s_57bad2ea · you are ")])
def test_the_title_names_the_project_where_the_session_has_none_of_its_own(tmp_path, title, repo, bar):
    screen = _paint(_viewer(tmp_path, title=title, repo=repo), 80, 24, now=NOW)
    assert screen.startswith(bar), screen.splitlines()[0]


def test_nothing_waiting_is_all_that_is_said_of_nothing(tmp_path):
    assert _paint(_viewer(tmp_path), 120, 40, now=NOW).splitlines()[2].strip() == "NEEDS YOU: nothing waiting"
    assert needs_you.render(ctx_of(), 80, 5) == [("nothing waiting for you", "dim")]


@pytest.mark.parametrize("tunnel,route,drawn", [
    ({"state": "none"}, "unchecked", False), ({"state": "up", "kind": "ngrok"}, "unchecked", True), (None, "unchecked", True),
    ({"state": "none"}, "unreachable", True)])
def test_a_public_route_is_not_waited_for_where_there_is_no_tunnel(tunnel, route, drawn):
    """One that WAS checked is said all the same: an address of the person's own is checked with no tunnel of collab's."""
    ctx = dataclasses.replace(ctx_of(), snapshot={"route_check": {"state": route}}, status={"tunnel": tunnel})
    assert any("public route" in text for text, _ in health.said(ctx)) is drawn


def test_health_counts_who_is_online_and_says_once_that_no_review_has_been():
    review = {"every": 60.0, "began_at": None, "complete": None}
    ctx = dataclasses.replace(ctx_of(), snapshot={"participants": [{"id": "a", "connected": True}, {"id": "b"}]}, daemon_state="live",
                              status={"review": review}, reviews={"none": True})
    lines = [text for text, _ in health.said(ctx)]
    assert "online: 1 of 2" in lines and [t for t in lines if "review" in t] == ["reviews: none yet, the first look within 60 s"], lines
    looked = dataclasses.replace(ctx, status={"review": {**review, "began_at": NOW, "complete": True}})
    assert "reviews: nobody is assigned any" in [text for text, _ in health.said(looked)], "said of a session that is looked at"


@pytest.mark.parametrize("record,failed,wanted", [
    ({}, False, ["since", "nothing new"]), (None, False, ["since", "nothing new"]),
    ({"goals verified": 1}, False, ["since", "on the session's record:", "1 goal verified"]),
    (None, True, ["since", "nothing new", "on the session's record: not read (hub did not answer)"])])
def test_nothing_new_is_said_once(record, failed, wanted):
    recap = since.Recap(4, NOW, {"messages": 0}, record=record, record_from=4, record_to=9, record_failed=failed)
    lines = [text for text, _ in since.render(dataclasses.replace(ctx_of(), recap=recap), 80, 20)]
    assert [lines[0][:5], *lines[1:]] == wanted, lines


@pytest.mark.parametrize("n,name,words", [
    (1, "questions to you", "1 question to you"), (2, "questions to you", "2 questions to you"), (1, "messages", "1 message"),
    (1, "goals verified or rejected", "1 goal verified or rejected"), (1, "launches or wakes failed", "1 launch or wake failed"),
    (3, "tasks handed off", "3 tasks handed off"), (1, "new tasks", "1 new task"), (1, "done", "1 done"), (1, "decisions reopened", "1 decision reopened"), (1, "edits kept aside", "1 edit kept aside")])
def test_one_of_a_thing_is_said_as_one(n, name, words):
    assert since.counted(n, name) == words


def test_a_question_asked_of_this_person_is_news_to_them(tmp_path):
    """«Nothing new» stood there while one waited. A question to somebody else is not theirs to count."""
    from pathlib import Path
    Path(tmp_path / "s").mkdir()
    since.write_cursor(tmp_path / "s", 0, now=NOW)
    events = [op("intake.clarify", {"question": "which?"}, to="p_me", seq=1), op("intake.clarify", {"question": "which?"}, to="p_cod", seq=2)]
    recap = since.recap(tmp_path / "s", SimpleNamespace(after=lambda seq, limit: events), ctx_of())
    assert recap.counts["questions to you"] == 1 and "1 question to you" in since.summary(recap)


def test_the_conversation_gives_a_name_the_room_it_needs(tmp_path):
    """Fourteen columns for each at 80, where the words had half of the panel."""
    events = [Envelope(seq=n, ts=TS, kind=KIND_CHAT, sender="hal", sender_id="p_hal", room="general", text="x" * 26) for n in range(3)]
    viewer = _viewer(tmp_path, events=events)
    rows = [text for text, _ in D.context(viewer, now=NOW).conversation(60, 10)]
    assert all("·  hal " in row or "· hal " in row for row in rows) and all("x" * 26 in row for row in rows), rows
    other = [row.text for row in T.conversation_rows(events, 60, "me")]
    assert "           hal" in other[0], "`collab watch` keeps its column"


def test_who_joins_from_the_same_project_just_joins():
    roster = [{"id": "p_me", "name": "ann", "repo": "billing-api"}]
    join = lambda body: Envelope(seq=1, ts=TS, kind=KIND_HELLO, sender="claude-1", body=body)      # noqa: E731
    assert said(join({"repo": "billing-api", "branch": "main"}), roster=roster) == ["joined"]
    assert said(join({"repo": "site", "focus": "the menu”. PAUSED"}), roster=roster) == ["joined from site: “the menu'. PAUSED”"]


@pytest.mark.parametrize("live,starting,says", [(True, False, False), (True, True, True), (False, True, True), (False, False, True)])
def test_the_plan_says_that_nothing_has_started_while_that_is_so(live, starting, says):
    slots = (launch_cli.SlotPlan("claude-1", "claude-code", "launch" if starting else "running as claude-1", starts=starting),)
    drawn = launch_cli.render_preview(dataclasses.replace(plan(live=live, session="s_9"), slots=slots))
    assert ("nothing has started" in drawn) is says, drawn


def test_the_plan_says_where_windows_open_and_not_how_that_was_proven(monkeypatch):
    from collab.client import terminal_context
    found = SimpleNamespace(stop=False, backend="tmux", automation=True, reason="tmux pane %0 on /tmp/tmux-1977/demo verified (tty)")
    monkeypatch.setattr(terminal_context, "decide", lambda setting: found)
    assert launch_cli.terminal_line("auto") == ("Agent windows open in tmux", True, found)
    found.automation = False
    assert "verified" in launch_cli.terminal_line("auto")[0], "where none will open, why is what a person needs"


@pytest.mark.parametrize("agent,words,as_json", [("", "no agent listens here", False), ("codex", "arm your monitor", False), ("", "arm your monitor", True)])
def test_status_gives_an_order_to_an_agent_and_a_fact_to_a_person(tmp_path, monkeypatch, capsys, agent, words, as_json):
    """By whom the command knows to be asking; `--json` is for programs and is as it was."""
    from collab.config import SessionProfile
    monkeypatch.setenv("COLLAB_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(hosttool, "detect", lambda *a, **k: agent)
    profile = SessionProfile(session_id="s_1", url="http://127.0.0.1:9/", name="ann", host_name="ann", token="t", home=str(tmp_path / "home"))
    os.makedirs(profile.dir)
    monkeypatch.setattr(cli, "is_running", lambda profile: 4242)        # its listener runs, and no agent reads
    monkeypatch.setattr(SessionProfile, "current", classmethod(lambda cls: profile))
    assert cli.cmd_status(cli.build_parser().parse_args(["status", *(["--json"] if as_json else [])])) == 0
    out = capsys.readouterr().out
    hint = json.loads(out)["hint"] if as_json else " ".join(out.split())
    assert words in hint and ("NOTHING IS READING" in hint) is (words != "no agent listens here"), hint
