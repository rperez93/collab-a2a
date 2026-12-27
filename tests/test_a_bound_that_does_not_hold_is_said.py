"""R3.10: a bound on an agent's own sub-agents that somebody stated and that holds for nobody.

`children_per_agent` in the session's policy was shown by `collab mode` and handed to the Claude Code agents that collab
launches. For codex, the Antigravity CLI and every other agent it was nothing at all, and nobody was told.
"""
from __future__ import annotations

import json

import pytest

from collab import mode_cli
from collab.client import capabilities, own_agents as O
from collab.orchestration_schema import AGENT_KINDS, CAPABILITIES
from test_a_goal_says_what_it_waits_for import Goals
from test_a_goal_may_ask_for_sub_agents_and_nobody_else_does import settled
from test_an_agents_own_sub_agents_are_bounded_and_counted import launched_with
from test_the_station_launches_once import station  # noqa: F401 – fixture
from test_a_promise_says_when_a_goal_is_overdue import team  # noqa: F401 – fixture

LIMITS = {"children_per_agent": 2, "delegation_depth": 1}


@pytest.mark.parametrize("cli", [*AGENT_KINDS, "nested"])
def test_every_cli_answers_for_a_bound_and_none_is_silent(tmp_path, cli):
    """By the contract's own list: a kind that is added there is `unsupported` until somebody has found the way."""
    assert O.state(cli, tmp_path, {}) == "" == O.state(cli, tmp_path, {"children_per_agent": 0}), "where nobody stated one"
    assert O.state(cli, tmp_path, LIMITS) == (O.NOT_APPLIED if cli == "claude-code" else O.UNSUPPORTED)


@pytest.mark.parametrize("launched, persons, state", [
    (LIMITS, {}, O.APPLIED), ({"children_per_agent": 2}, {}, O.NOT_APPLIED), ({}, {}, O.NOT_APPLIED),
    ({"children_per_agent": 1, "delegation_depth": 1}, {}, O.APPLIED),
    (LIMITS, {O.CLAUDE["children_per_agent"]: "9"}, O.NOT_APPLIED), (LIMITS, {O.CLAUDE["children_per_agent"]: "1"}, O.APPLIED)])
def test_of_an_agent_that_was_launched_it_goes_by_what_it_was_launched_with(tmp_path, launched, persons, state):
    """Set before the bound was, or with a wider figure of its person's own, it is not held to it, and that is said."""
    O.note_bounds(tmp_path, O.bounds("claude-code", launched, persons))
    assert O.state("claude-code", tmp_path, LIMITS, True) == state
    for gone in (False, None):
        assert O.state("claude-code", tmp_path, LIMITS, gone) == O.NOT_APPLIED, "vouched for by the launch of another"
    for junk in ("", "[]", '{"children_per_agent": "2"}', '{"children_per_agent": true, "delegation_depth": 1}'):
        (tmp_path / O.BOUND).write_text(junk)
        assert O.state("claude-code", tmp_path, LIMITS, True) == O.NOT_APPLIED, "not known is not applied"


@pytest.mark.parametrize("cli, bound, native", [("codex", "unsupported", True), ("gemini", "unsupported", False), ("claude-code", "not_applied", True)])
def test_it_is_published_while_a_bound_is_stated(profile, monkeypatch, cli, bound, native):
    monkeypatch.setattr(capabilities, "_cli", lambda p: cli)
    monkeypatch.setattr(capabilities, "_bounds", lambda p: LIMITS)
    doc = CAPABILITIES({**capabilities.build(profile, skills_count=0, wake_armed=False), "rev": 1}, "c")
    assert doc["delegation"] == {"native": native, "bound": bound}
    monkeypatch.setattr(capabilities, "_bounds", lambda p: {})
    assert capabilities.build(profile, skills_count=0, wake_armed=False)["delegation"] == {"native": native}
    monkeypatch.setattr(capabilities, "_cli", lambda p: "unknown")
    assert "delegation" not in capabilities.build(profile, skills_count=0, wake_armed=False), "nothing is claimed of one that is not known"


def test_the_policy_and_the_machines_own_number_are_both_a_bound(profile, monkeypatch):
    from collab import runtime_settings
    from collab.client import station_forward
    real = runtime_settings.get
    for policy, own, there in (({"revision": 1, "doc": {"limits": LIMITS}}, 0, LIMITS), ({"legacy": True}, 3, {"children_per_agent": 3}),
                               ({"unreadable": "no answer"}, 3, {})):
        monkeypatch.setattr(station_forward, "session_policy", lambda p, policy=policy: policy)
        monkeypatch.setattr(runtime_settings, "get", lambda key, own=own: own if key == "delegation_max_children" else real(key))
        found = O.stated(capabilities._bounds(profile))
        assert found == there, (policy, own)


@pytest.mark.parametrize("doc, here, state", [({"limits": LIMITS}, 0, O.APPLIED), ({"limits": {"children_per_agent": 5}}, 0, O.NOT_APPLIED), ({}, 1, O.NOT_APPLIED)])
def test_an_agent_that_the_station_launches_is_vouched_for_by_that_launch(station, monkeypatch, doc, here, state):  # noqa: F811
    """Through a whole launch, with what the policy said at that moment; the session says 2 and 1 afterwards."""
    launched_with(station, monkeypatch, doc, here=here)
    assert O.state("claude-code", station.slots.get("writer")["home"], LIMITS, True) == state


def test_what_it_was_launched_with_says_nothing_of_the_next_agent_in_that_home(profile, monkeypatch):
    """collab launched one with the bound and it ended; its person then starts Claude Code there by hand, which has neither variable. By the
    document that is published, and by the station's record of the launched one's process."""
    from pathlib import Path
    monkeypatch.setattr(capabilities, "_cli", lambda p: "claude-code")
    monkeypatch.setattr(capabilities, "_bounds", lambda p: LIMITS)
    home = Path(profile.home)
    home.mkdir(parents=True, exist_ok=True)
    O.note_bounds(home, O.bounds("claude-code", LIMITS, {}))
    for lives, bound in ((True, O.APPLIED), (False, O.NOT_APPLIED), (None, O.NOT_APPLIED)):
        monkeypatch.setattr(O, "alive", lambda p, lives=lives: lives)
        assert capabilities.build(profile, skills_count=0, wake_armed=False)["delegation"]["bound"] == bound
    O.forget(home)
    assert O.state("claude-code", home, LIMITS, True) == O.NOT_APPLIED, "a new launch that notes nothing has the last one's"


class Hub:
    def __init__(self, people):
        self.people = people

    def capabilities(self, **kw):
        if self.people is None:
            raise OSError("no answer")
        return {"participants": self.people}


def _one(name, cli, bound=None, state="shared"):
    return {"id": f"p_{name}", "name": name, "state": state, "capabilities": {"cli": cli, "delegation": {"native": True, **({"bound": bound} if bound else {})}}}


def test_whoever_reads_the_policy_reads_of_whom_it_does_not_hold(capsys):
    """Whoever set it reads the same command. ONE THAT SAYS «applied» IS NAMED, as its own word; of a CLI that collab hands no bound to it
    is not taken."""
    current = {"mode": "shared", "revision": 4, "policy": {"limits": LIMITS}}
    hub = Hub([_one("ann", "claude-code", "applied"), _one("bob", "codex", "unsupported"), _one("your user", "agy", "unsupported"),
               _one("cal", "claude-code", "not_applied"), _one("dan", "claude-code"), _one("eve", "codex", "applied"), _one("gone", "codex", "unsupported", "withdrawn")])
    assert mode_cli._show(current, hub, print, str) == 0
    said = capsys.readouterr().out
    assert "at most 2 at once, at most 1 deep" in said
    assert 'does NOT hold for: bob (codex), "your user" (agy)' in said and "not applied, started by their person" in said and "for: cal (claude-code)" in said
    assert "not known whether it holds for: dan (claude-code), eve (codex)" in said and "by their own machine's word: ann (claude-code)" in said and "gone" not in said
    mode_cli._show(current, Hub(None), print, str)
    assert "could not be asked" in capsys.readouterr().out
    mode_cli._show({**current, "policy": {}}, hub, print, str)
    assert "hold" not in capsys.readouterr().out, "no bound, no word about it"


def test_the_roster_says_it_too(profile, capsys, monkeypatch):
    from collab import cli
    (profile.dir / capabilities.CACHE).write_text(json.dumps({"roster_rev": 1, "participants": {
        "p_b": _one("bob", "codex", "unsupported"), "p_a": _one("ann", "claude-code", "applied"), "p_d": _one("dan", "claude-code"),
        "p_e": _one("eve", "codex", "applied")}}))
    people = [{"id": f"p_{name[0]}", "name": name} for name in ("ann", "bob", "dan", "eve")]
    cli._bounds_that_do_not_hold(profile, {"participants": people})
    said = capsys.readouterr().out
    assert "does not hold for bob (unsupported by their CLI)" in said and "given to ann at the launch, by their own machine's word" in said
    assert "is not known to hold for dan, eve" in said
    # And by the command itself, under the names.
    from argparse import Namespace
    from contextlib import nullcontext
    from types import SimpleNamespace
    monkeypatch.setattr(cli, "_require_profile", lambda args: profile)
    monkeypatch.setattr(cli, "_client", lambda profile: nullcontext(SimpleNamespace(participants=lambda: {"participants": people})))
    assert cli.cmd_who(Namespace(json=False)) == 0
    assert "does not hold for bob (unsupported by their CLI)" in capsys.readouterr().out
    # OF ONE THAT PUBLISHED NOTHING, the session's policy says whether there is a bound at all: `collab mode` named it, and this did not.
    from collab.client import station_forward
    for policy, said in (({"revision": 1, "doc": {"limits": LIMITS}}, "is not known to hold for dan"), ({"revision": 1, "doc": {}}, ""),
                         ({"legacy": True}, ""), ({"unreadable": "no answer"}, "")):
        monkeypatch.setattr(station_forward, "session_policy", lambda p, policy=policy: policy)
        cli._bounds_that_do_not_hold(profile, {"participants": [people[2]]})
        out = capsys.readouterr().out
        assert said in out and bool(out) is bool(said), (policy, out)


@pytest.mark.parametrize("native, answer", [(False, "unsupported"), (True, None), (None, None)])
def test_a_goal_that_asks_for_sub_agents_is_answered_where_there_are_none(client, team, native, answer):  # noqa: F811
    """None: a participant that says nothing of it. Nothing is claimed then."""
    goals, cal = Goals(client, team), team["cal"]
    r = client.put("/ext/collab/v1/capabilities", json={"cli": "gemini", "orchestration": 1, "rev": 1, **({} if native is None else {"delegation": {"native": native}})},
                   headers={"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0", "Authorization": f"Bearer {cal['token']}"})
    assert r.status_code == 200, r.text
    ref, brief = settled(goals, subagents=True)
    done = goals.send("bob", "goal.set", brief, **ref, target={"participant": cal["id"]})
    assert done.get("subagents") == answer
    event = next(e for e in reversed(team["store"].history(viewer=None, limit=50)) if e.kind == "op" and e.body["op"]["kind"] == "goal.set")
    assert event.body["outcome"].get("subagents") == answer, "whoever reads the record later reads it too"
    ref, brief = settled(goals)
    assert "subagents" not in goals.send("bob", "goal.set", brief, **ref, target={"participant": cal["id"]}), "one that asks for none"
    parts = goals.send("cal", "goal.split", {"goal_id": done["goal_id"], "parts": [
        {"part": "a", "objective": "a", "acceptance": ["x"], "to": cal["id"], "subagents": True}, {"part": "b", "objective": "b", "acceptance": ["x"], "to": cal["id"]}]},
        expected_revision=1)["parts"]
    assert [p.get("subagents") for p in parts] == [answer, None], "a part is answered for by itself"
    from collab.goal_cli import _without_help
    assert bool(_without_help(done)) == (answer is not None)
