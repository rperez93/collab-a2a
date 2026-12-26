"""The team panel and `collab task verify` say when a check stayed within the host's own machine (S2.6)."""
from __future__ import annotations

from types import SimpleNamespace as S

import pytest

from collab import cli
from collab.client.panels import Context, team
from collab.parties import LABEL


@pytest.mark.parametrize("reviewer, labelled", [("p_b", True), ("p_h", True), ("p_x", False)])
def test_the_panel_says_whose_agent_reviews(reviewer, labelled):
    mark = {"on": "p_h", "by": "p_h", "host": True}
    people = [{"id": "p_h", "name": "ann", "connected": True}, {"id": "p_x", "name": "bob", "connected": True},
              {"id": "p_a", "name": "a", "launched": mark}, {"id": "p_b", "name": "b", "connected": True, "launched": mark}]
    ctx = Context(snapshot={"participants": people}, events=[], me_id="p_h", me_name="ann", now=0.0,
                  reviews={"assigned": {"p_a": {"reviewer": reviewer, "coverage": "local", "counts": True}}})
    said = team.reviewed(people[2], ctx)
    assert said.startswith("reviewed by ") and (LABEL in said) is labelled


@pytest.mark.parametrize("label", [True, False])
def test_the_command_says_what_the_check_was(monkeypatch, capsys, label):
    task = {"id": "T-1", "title": "t", "state": "TASK_STATE_COMPLETED",
            "review": {"state": "awaiting_verification", "on_revision": 1.0}}
    hub = S(tasks=lambda *a, **kw: [task], task=lambda *a, **kw: task,
            task_request=lambda body: {"task": task, **({"same_machine": True} if label else {})})
    args = S(id="T-1", result="verified", note=None, json=False)
    assert cli._verify_task(hub, args) == 0
    assert (LABEL in capsys.readouterr().out) is label
