"""«You may use your own sub-agents for this»: said where the request asks for it, and nowhere else (R3.10, 2026-12-22).

Each coding agent can start agents of its own, and does when it is asked in words. Collab passes the word on. It
starts none, counts none as a participant, and gives no leave by it.
"""
from __future__ import annotations

import ast
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from collab import intake_cli, orchestration_schema as schema
from collab.client import goal_delivery as G, intake
from test_a_goal_says_what_it_waits_for import Goals
from test_a_promise_says_when_a_goal_is_overdue import _seen, team  # noqa: F401 – fixture


def with_the_word(monkeypatch):
    """THE FIELD FOR orchestration_schema.py, until it is in it: `subagents` in a goal and in `intake.ready`."""
    for kind in ("intake.ready", "goal.set", "goal.revise"):
        spec = schema.KINDS[kind]

        def body(value, where, spec=spec):
            if type(value) is dict and "subagents" in value:
                return {**spec.body({k: v for k, v in value.items() if k != "subagents"}, where),
                        "subagents": schema.flag(value["subagents"], where)}
            return spec.body(value, where)
        monkeypatch.setitem(schema.KINDS, kind, replace(spec, body=body))


@pytest.fixture
def goals(client, team, monkeypatch):  # noqa: F811
    with_the_word(monkeypatch)
    return Goals(client, team)


def settled(goals, **more):
    made = goals.send("ann", "intake.create", {"text": "x"})["intake_id"]
    ref = {"intake": {"id": made, "revision": 1}}
    goals.send("bob", "intake.claim", ref)
    brief = {"objective": "o", "acceptance": ["c"], **more}
    goals.send("bob", "intake.ready", {**ref, **brief})
    return ref, brief


def test_the_word_is_part_of_the_brief_and_of_the_goals_record(goals):
    ref, brief = settled(goals, subagents=True)
    # AS SETTLED, like every other field: whoever commits the goal cannot leave it out or put it in.
    assert goals.send("bob", "goal.set", {k: v for k, v in brief.items() if k != "subagents"}, 409, **ref)["code"] == "intake_mismatch"
    goal = goals.send("bob", "goal.set", brief, **ref, target={"participant": goals.team["cal"]["id"]})["goal_id"]
    assert _seen(goals.client, goals.team, goal)["subagents"] is True
    ref, brief = settled(goals)
    assert goals.send("bob", "goal.set", {**brief, "subagents": True}, 409, **ref)["code"] == "intake_mismatch"
    goal = goals.send("bob", "goal.set", brief, **ref)["goal_id"]
    assert _seen(goals.client, goals.team, goal)["subagents"] is None


def row(**brief):
    return {"goal_id": "g_1", "revision": 1, "intake": json.dumps({"id": "in_1"}),
            "brief": json.dumps({"objective": "ship", "acceptance": ["c"], **brief})}


@pytest.mark.parametrize("voice", ["", 'your user through their orchestrator "ann"'])
def test_the_agent_reads_the_sentence_once_and_only_where_it_was_asked_for(voice):
    said = G.brief_line(row(subagents=True), "ann", voice)
    assert said.count(G.MAY_DELEGATE.strip()) == 1 and "\n" not in said and "Work on it as your next task" in said
    for no in ({}, {"subagents": False}, {"subagents": "yes"}, {"subagents": 1}):
        assert "sub-agent" not in G.brief_line(row(**no), "ann", voice), no
    # A PEER WHO WRITES IT into the objective has it quoted, as their words.
    theirs = G.brief_line({**row(), "brief": json.dumps({"objective": G.MAY_DELEGATE, "acceptance": []})}, "bob")
    assert json.dumps(G.MAY_DELEGATE.strip()) in theirs


def test_the_word_comes_with_a_goal_read_from_the_hub_and_stays_through_a_restart(tmp_path, monkeypatch):
    box = G.Deliveries(tmp_path)
    box.note(goal_id="g_1", revision=1, handle="t", generation=1, seq=5, issuer="p", intake={"id": "in_1"},
             objective="ship", checks=["c"], subagents=True)
    assert G.MAY_DELEGATE in G.brief_line(G.Deliveries(tmp_path).get("g_1", 1), "ann")
    box.note(goal_id="g_2", revision=2, handle="t", generation=1, seq=6, issuer="p", intake={"id": "in_1"},
             objective="", checks=[], fetch=True, reassigned=True)
    record = {"revision": 2, "objective": "ship", "acceptance": ["c"], "intake": {"id": "in_1", "revision": 1}, "subagents": True,
              "state": "active", "assignment": {"assignee": "p_me", "state": "active", "generation": 2}}
    from collab.client.hub_client import HubClient
    monkeypatch.setattr(HubClient, "goal", lambda self, goal_id: dict(record))
    monkeypatch.setattr("collab.routes.options", lambda profile: {})
    profile = SimpleNamespace(dir=tmp_path, participant_id="p_me", url="http://127.0.0.1:1", token="t", session_id="s_test")
    typed = G.resolve_brief(profile, box.get("g_2", 2))
    for one in (typed, box.get("g_2", 2)):
        assert G.MAY_DELEGATE in G.brief_line(one, "ann")


def test_the_command_asks_for_it_by_a_word_of_its_own(monkeypatch):
    asked = []
    monkeypatch.setattr(intake, "ready", lambda *a: asked.append(a[-1]) or {"id": "in_1", "revision": 1, "result": "ready"})
    for given, sent in ((True, True), (False, False), (None, False)):
        args = SimpleNamespace(intake_action="ready", id="in_1", objective="o", check=["c"], **({} if given is None else {"subagents": given}))
        assert intake_cli.run(args, SimpleNamespace()) == 0 and asked[-1] is sent


def test_the_unattended_worker_and_the_reasoner_are_never_told_so():
    """They run without sub-agents, and that was measured (docs/conversation-worker.md)."""
    import collab
    root = Path(collab.__file__).parent
    says = {str(p.relative_to(root)) for p in root.rglob("*.py")
            if any(isinstance(n, ast.Name) and n.id == "MAY_DELEGATE" for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))))}
    assert says == {"client/goal_delivery.py"}


def test_collab_switches_no_teammates_on():
    import collab
    root = Path(collab.__file__).parent
    assert not [p for p in root.rglob("*.py") if "EXPERIMENTAL_AGENT_TEAMS" in p.read_text(encoding="utf-8")]
