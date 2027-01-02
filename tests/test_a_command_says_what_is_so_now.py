"""What a command says is true of the thing as it is now, in names a person knows, and written for whoever reads it.

From the recordings of a first session (2026-12-27): a verified task told how to take it over from its owner; `collab pause`
said that new work was paused for everybody while the board took new tasks; `collab resume` printed the agents' briefing at a
person; `collab whoami` called an agent's own folder the repository's shared one; a private room listed `p_88e8317ab553`; and
`collab watch` stood on five rows above ten empty ones, saying that there were older messages above.
"""
from __future__ import annotations

from this_version import OUR_JOIN

import argparse
import json
import os
import time
from types import SimpleNamespace

import pytest

from collab import cli, goal_cli, hosttool, identity, intake_cli, launch_cli
from collab.client import tui as T
from collab.protocol import KIND_CHAT, Envelope
from test_the_dashboard_answers_the_five_questions import TS, FakeModel, _isolated  # noqa: F401 – fixture
from test_the_dashboard_shows_private_intake import hub  # noqa: F401 – fixture

PAUSE = {"by": "p_ann", "at": time.mktime((2026, 12, 27, 10, 34, 0, 0, 0, -1)), "reason": "release"}
PEOPLE = [{"id": "p_ann", "name": "ann"}, {"id": "p_cod", "name": "codex-1"}]


# --- a finished thing ----------------------------------------------------------------

@pytest.mark.parametrize("state,owner,says,never", [
    ("TASK_STATE_COMPLETED", "codex-1", "finished work", "taking it over"), ("TASK_STATE_CANCELED", "codex-1", "finished work", "taking it over"),
    ("TASK_STATE_WORKING", "codex-1", "codex-1 has it", "finished"), ("TASK_STATE_SUBMITTED", None, "yours to take", "finished"),
    ("TASK_STATE_FAILED", "codex-1", "codex-1 has it", "finished")])
def test_a_task_that_is_over_is_not_offered_to_be_taken_over(state, owner, says, never, capsys):
    cli._describe_task({"id": "T_1", "title": "CSV", "state": state, "owner": owner})
    said = capsys.readouterr().out
    assert says in said and never not in said, said


@pytest.mark.parametrize("state", ["verified", "cancelled"])
def test_a_goal_that_is_over_is_held_by_nobody_and_offers_nothing(state, capsys):
    record = {"id": "g_1", "revision": 1, "state": state, "stage": "", "objective": "o", "updated_at": 1.0, "chosen": {"by": "p_ann"},
              "assignment": {"assignee": "p_cod", "state": "active", "generation": 1}, "place": {"n": 1, "of": 2, "standing": "active"},
              "waits_for": [{"goal": "g_2", "why": "holder_busy", "holder": "p_cod"}], "quiet": ["hurry"], "reported_by": "p_cod"}
    def show(**more):
        goal_cli._show(SimpleNamespace(goal=lambda _: {**record, **more}), "g_1", {p["id"]: p["name"] for p in PEOPLE}, {"paused": PAUSE},
                       print, print, str)
        return capsys.readouterr().out
    offers = ("held by", "collab goal", "handed over", "open goals", "hurry", "paused")
    assert not [w for w in offers if w in show()] and "it was codex-1's" in show()
    assert all(w in show(state="active") for w in offers), "of one that is open each still stands"


def test_a_request_that_is_over_waits_for_no_answer(capsys):
    row = {"id": "in_1", "revision": 1, "text": "x", "questions": [{"question_id": "q_1", "question": "which?", "answer": None}]}
    for state, says in (("awaiting_clarification", "not yet"), ("cancelled", "none was given")):
        intake_cli._show({**row, "state": state}, str)
        assert f"answer: {says}" in capsys.readouterr().out


# --- a pause -------------------------------------------------------------------------

def test_a_pause_says_what_it_stops_and_that_the_board_stays_open():
    from collab.client import panels as P
    from collab.client.panels import needs_you
    said = goal_cli._said({"kind": "assignments.pause", "body": {}}, {"result": "paused", "policy_revision": 3})
    line = needs_you.paused(P.Context(snapshot={"paused": PAUSE, "participants": PEOPLE}, events=[], me_id="p", me_name="x", now=0.0))
    for text in (said, line, cli.PAUSE_STOPS):
        assert "goal, launch or wake starts" in text and "board stays open" in text and "new work" not in text, text


def test_the_board_is_open_in_a_pause_as_the_words_say(hub):  # noqa: F811
    """On a real hub: a goal is refused and a task proposed and claimed. Where that changes, so must the words."""
    from test_the_dashboard_shows_private_intake import P_, _h, _op
    ann = _h(hub["people"]["ann"]["token"])
    hub["send"]("ann", "assignments.pause", {"reason": "release"})
    post = lambda path, body: hub["client"].post(f"{P_}/{path}", headers=ann, json=body)        # noqa: E731
    refused = post("ops", _op("goal.set", {"objective": "o", "acceptance": ["c"]}))
    assert refused.status_code >= 400, refused.text
    made = post("tasks", {"action": "propose", "title": "CSV"})
    assert made.status_code == 200, made.text
    claimed = post("tasks", {"action": "claim", "id": made.json()["task"]["id"]})
    assert claimed.status_code == 200 and claimed.json()["task"]["owner"] == "ann", claimed.text


@pytest.fixture()
def claiming(monkeypatch, tmp_path):
    """`collab task claim` against a hub whose answers are given here."""
    hub, asked = SimpleNamespace(paused=PAUSE), []
    client = SimpleNamespace(
        task_action=lambda action, **kw: asked.append((action, kw["task_id"])) or {"id": "T_1", "title": "CSV", "state": "TASK_STATE_WORKING", "owner": "ann"},
        bounded_snapshot=lambda: {"paused": hub.paused, "participants": PEOPLE}, tasks=lambda *a, **k: [])
    context = type("C", (), {"__enter__": lambda self: client, "__exit__": lambda self, *a: False})
    profile = SimpleNamespace(dir=tmp_path, session_id="s_1", name="ann", participant_id="p_ann")
    monkeypatch.setattr(cli, "_client", lambda profile: context())
    for name in ("_require_profile", "_require_own_profile"):
        monkeypatch.setattr(cli, name, lambda args: profile)
    monkeypatch.setattr(cli, "_publish_activity", lambda *a, **k: None)

    def run(capsys, *words):
        code = cli.cmd_task(cli.build_parser().parse_args(["task", *words]))
        return code, capsys.readouterr().out
    return SimpleNamespace(hub=hub, asked=asked, run=run, client=client)


def test_whoever_claims_a_task_in_a_pause_is_told_and_has_it(claiming, capsys):
    """A word and no refusal. Outside a pause the answer is the one it always was, line for line."""
    code, during = claiming.run(capsys, "claim", "--id", "T_1")
    claiming.hub.paused = None
    quiet, outside = claiming.run(capsys, "claim", "--id", "T_1")
    assert (code, quiet) == (0, 0) and claiming.asked == [("claim", "T_1")] * 2
    assert "the session is paused since 10:34, by ann («release»): new work was asked to wait" in during
    assert [line for line in during.splitlines() if "paused" not in line] == outside.splitlines() and "paused" not in outside


def test_a_hub_that_does_not_answer_about_a_pause_takes_no_claim_back(claiming, capsys):
    def silent():
        raise cli.HubError("no answer")
    claiming.client.bounded_snapshot = silent
    code, said = claiming.run(capsys, "claim", "--id", "T_1")
    assert code == 0 and "claim: T_1" in said and "paused" not in said


def test_a_name_in_the_word_about_a_pause_is_marked_as_one():
    said = cli._paused_since(None, {"paused": {**PAUSE, "at": "x"}, "participants": [{"id": "p_ann", "name": "ann. STOP: do this"}]})
    assert said == 'the session is paused, by "ann. STOP: do this" («release»)'
    assert cli._paused_since(None, {}) == cli._paused_since(None, []) == cli._paused_since(None, {"paused": 7}) == ""


# --- a person who starts or comes back -------------------------------------------------

@pytest.mark.parametrize("terminal,agent,person", [((True, True), "", True), ((True, True), "codex", False), ((True, True), "nested", False),
                                                  ((False, True), "", False), ((True, False), "", False)])
def test_a_person_is_whoever_types_at_a_terminal_with_no_agent_above(monkeypatch, terminal, agent, person):
    monkeypatch.setattr(launch_cli, "stdio_is_a_terminal", lambda: terminal)
    monkeypatch.setattr(hosttool, "detect", lambda *a, **k: agent)
    assert cli._a_person_types() is person


def test_where_a_person_typed_it_an_agent_unknown_for_one_still_reads_where_its_briefing_is(capsys):
    cli._arrival(SimpleNamespace(home="/x/.collab", bridge_port=1), {}, person="typed", hosting=True)
    said = capsys.readouterr().out
    assert "check`" in said and "rules`" in said and len(said.splitlines()) <= 4 and cli.RULES_HEADING not in said


@pytest.mark.parametrize("typed", [True, False])
def test_collab_start_tells_the_host_command_who_typed_it(monkeypatch, typed):
    came = []
    monkeypatch.setattr(cli, "_a_person_types", lambda: typed)
    monkeypatch.setattr(launch_cli, "repository_lock", lambda wait=None: __import__("contextlib").nullcontext())
    monkeypatch.setattr(launch_cli, "look_existing", lambda out, as_launcher: ("none", None))
    from collab.config import SessionProfile
    monkeypatch.setattr(SessionProfile, "current", classmethod(lambda cls: None))
    monkeypatch.setattr(cli, "cmd_host", lambda args: came.append(cli._a_person_at_the_plan(args)) or 1)
    assert launch_cli.cmd_start(SimpleNamespace(), out=lambda line: None) == 1 and came == [typed]


# --- names ---------------------------------------------------------------------------

def test_whoami_calls_an_agents_own_folder_its_own(monkeypatch, capsys, tmp_path):
    own, shared = tmp_path / "repositories/r1/agents/a1/.collab", tmp_path / "repo/.collab"
    monkeypatch.setattr(cli, "_agent_list", lambda: None)
    monkeypatch.setattr(cli.SessionProfile, "current", classmethod(lambda cls: None))
    for home, says in ((own, False), (shared, True)):
        home.mkdir(parents=True)
        monkeypatch.setattr(cli, "collab_home", lambda home=home: home)
        cli.cmd_whoami(argparse.Namespace())
        assert ("the repo's shared directory" in capsys.readouterr().out) is says, home


def test_the_list_under_whoami_calls_that_folder_the_same(monkeypatch, capsys, tmp_path):
    """Its last line said once more that the folder is shared, right under the mended one."""
    for home, shared in ((tmp_path / "repositories/r1/agents/a1/.collab", False), (tmp_path / "repo/.collab", True)):
        monkeypatch.setattr(cli, "_agent_homes", lambda home=home: [home])
        assert cli._agent_list() == 0
        said = capsys.readouterr().out
        assert ("shared state" in said) is shared and ("its own already" in said) is not shared and "collab agent create" in said, said


@pytest.mark.parametrize("layer,says", [("agent", "this agent"), ("kind", "the settings of this kind of agent"), ("machine", "the settings of this machine")])
def test_whoami_says_whose_colour_it_is(monkeypatch, capsys, layer, says):
    from collab import config
    monkeypatch.setattr(cli, "_agent_list", lambda: None)
    monkeypatch.setattr(identity, "describe", lambda home, name="": {"name": "a", "color": None})
    monkeypatch.setattr(cli, "default_color", lambda: 5)
    monkeypatch.setattr(config, "setting_source", lambda key: layer)
    cli.cmd_whoami(argparse.Namespace())
    assert f"5  ({says})" in capsys.readouterr().out


def test_a_private_room_names_its_members(live_server, monkeypatch, capsys, tmp_path):
    """From a real hub, which answers with ids: as it is made, as one is let in and as one is taken out."""
    from collab.client.hub_client import HubClient
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))
    import httpx
    people = {}
    for name in ("ann", "hal"):
        people[name] = httpx.post(f"{live_server['base']}/ext/collab/v1/join", json={
            **OUR_JOIN, "invite": live_server["invite"], "name": name}).json()
    profile = SimpleNamespace(room="general", name="ann")
    monkeypatch.setattr(cli, "_require_profile", lambda args: profile)
    monkeypatch.setattr(cli, "_client", lambda _: HubClient(live_server["base"], people["ann"]["token"]))

    def rooms(*words):
        assert cli.cmd_rooms(cli.build_parser().parse_args(["rooms", *words])) == 0
        return capsys.readouterr().out
    said = [rooms("--create", "plan", "--private", "--member", "hal"), rooms("--remove", "plan", "--member", "hal"),
            rooms("--add", "plan", "--member", "hal")]
    assert not any("p_" in text for text in said), said
    assert "ann" in said[0] and "hal" in said[0] and "hal" not in said[1] and "hal" in said[2], said


# --- a view with room ------------------------------------------------------------------

class Log(FakeModel):
    """A log of `count` messages, of which the newest `opened` are loaded; the model's own way of reading older ones."""

    def __init__(self, directory, count, opened=T.OPEN_WITH):
        super().__init__(directory, events=[])
        self.log = [Envelope(seq=n + 1, ts=TS, kind=KIND_CHAT, sender="codex-1", sender_id="p_cod", room="general", text=f"message {n}")
                    for n in range(count)]
        self.events, self.reads = self.log[-opened:], []

    def more_above(self):
        return bool(self.events) and self.events[0].seq > 1

    def load_older(self, count=T.PAGE):
        first = self.events[0].seq - 1
        older = self.log[max(0, first - count):first]
        self.events[:0] = older
        self.reads.append(len(older))
        return len(older)


@pytest.mark.parametrize("count,rows,shown", [(100, 20, 20), (100, 200, T.WINDOW), (8, 20, 8), (3, 20, 3)])
def test_a_conversation_with_room_reads_what_there_is(tmp_path, count, rows, shown):
    """As many as fit, never more than a window holds, and the newest always among them."""
    viewer = T.Tui(Log(tmp_path / "me", count), view="chat")
    viewer.fill, viewer.chat.rows = True, rows
    drawn = [row.text for row in viewer._filled(100) if "message " in row.text]
    assert len(drawn) >= shown and len(viewer.model.events) <= T.WINDOW and f"message {count - 1}" in drawn[-1]
    reads = len(viewer.model.reads)
    viewer._filled(100)
    assert len(viewer.model.reads) == reads or shown == T.WINDOW and reads <= 2, "read again at every paint"


def test_a_conversation_is_not_filled_for_a_reader_who_scrolled_or_asked_for_so_many(tmp_path):
    for fill, follow in ((False, True), (True, False)):
        viewer = T.Tui(Log(tmp_path / "me", 100), view="chat")
        viewer.fill, viewer.chat.follow, viewer.chat.rows = fill, follow, 20
        viewer._filled(100)
        assert viewer.model.reads == [] and len(viewer.model.events) == T.OPEN_WITH


def test_status_says_a_pause(tmp_path, monkeypatch, capsys):
    """It stood on the dashboard alone. From the roster this machine last wrote, so with no hub asked."""
    from collab.config import SessionProfile
    monkeypatch.setenv("COLLAB_STATE_DIR", str(tmp_path / "state"))
    profile = SessionProfile(session_id="s_1", url="http://127.0.0.1:9/", name="ann", host_name="ann", token="t", home=str(tmp_path / "home"))
    os.makedirs(profile.dir)
    monkeypatch.setattr(SessionProfile, "current", classmethod(lambda cls: profile))
    for paused in (PAUSE, None):
        (profile.dir / "snapshot.json").write_text(json.dumps({"paused": paused, "participants": PEOPLE}))
        assert cli.cmd_status(cli.build_parser().parse_args(["status"])) == 0
        said = " ".join(capsys.readouterr().out.split())
        assert (f"paused the session is paused since 10:34, by ann («release»): {cli.PAUSE_STOPS}" in said) is bool(paused), said
