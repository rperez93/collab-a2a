"""`collab mode`: shown to anyone, changed only through the approval window.

What `mode_cli.run` must never do is the thing that would make it easy: ask
«are you sure? [y/N]» in the terminal, or take a flag. Where there is nothing a
human could approve with, it prints the hub's sentence and exits 1. Where there
is, it opens the SAME approval window the other strong requests use — here a
software Windows Hello (`FakeHello`, from the approval client's own tests) —
and the change lands only after that window approved it.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from collab import cli, mode_cli
from collab.client import approval as strong
from collab.client.hub_client import HubClient
from test_strong_approval_client import FakeHello, no_real_prompt  # noqa: F401  (fixture)


@pytest.fixture()
def world(live_server, monkeypatch):
    store = live_server["store"]
    bob = store.add_participant("bob", "bob-token", meta={"orchestration": 1})
    store.set_policy("shared", set_by="test")
    offset = [-601]
    live_server["app"].state.approvals.clock = lambda: int(time.time() + offset[0])
    hello = FakeHello()
    monkeypatch.setattr(strong, "_hello", lambda: hello)
    hub = HubClient(live_server["base"], "bob-token")
    monkeypatch.setattr(cli, "_client", lambda profile: HubClient(live_server["base"], "bob-token"))
    profile = SimpleNamespace(name="bob", participant_id=bob.id, session_id="s_test")
    yield SimpleNamespace(store=store, bob=bob, hello=hello, hub=hub, profile=profile,
                          offset=offset)
    hub.close()


def _enrol(w):
    api = strong.ApprovalClient(w.hub)
    name = strong.hello_key_name("s_test", w.bob.id)
    begun = api.enrol_begin("hello")
    api.enrol_finish(begun["challenge_id"], w.hello.enrol(name, begun["challenge"]))
    w.offset[0] = 0


def _set(mode, orchestrator=None):
    return SimpleNamespace(mode_action="set", mode=mode, orchestrator=orchestrator)


def test_without_a_key_it_prints_the_hubs_sentence_and_exits_1(world, capsys):
    assert mode_cli.run(_set("single"), world.profile) == 1
    said = capsys.readouterr()
    assert "collab consent enrol" in said.out + said.err
    assert world.hello.windows == [], "no window, no prompt"
    assert world.store.policy().mode == "shared"


def test_an_approved_change_lands_and_names_its_revision(world, capsys):
    _enrol(world)
    assert mode_cli.run(_set("single", "bob"), world.profile) == 0
    out = capsys.readouterr().out
    assert "the approval window is open" in out
    assert "single mode · policy revision 2" in out
    assert len(world.hello.windows) == 1
    policy = world.store.policy()
    assert (policy.mode, policy.orchestrator_id, policy.set_by) == ("single", world.bob.id, world.bob.id)


def _agents(admit):
    return SimpleNamespace(mode_action="agents", admit=admit)


def _switch(w):
    from collab.server.policy import narrowest, session_layer
    return narrowest(session_layer(w.store))["agents_from_other_machines"]


def test_any_members_human_denies_it_and_only_the_hosts_allows_it_again(world, capsys):
    """In shared mode any member's human may change the policy; the member whose machine was denied could have
    undone it."""
    _enrol(world)
    assert _switch(world), "nobody has to allow it first"
    assert mode_cli.run(_agents("deny"), world.profile) == 0 and not _switch(world)
    assert mode_cli.run(_agents("allow"), world.profile) == 1
    said = capsys.readouterr()
    assert "only the host's human" in said.out + said.err and len(world.hello.windows) == 1 and not _switch(world)


@pytest.mark.parametrize("mode", ["shared", "single, set by another"])
def test_the_hosts_human_denies_agents_and_allows_them_again(world, capsys, monkeypatch, mode):
    from collab.server.policy import DEFAULT_SESSION_POLICY
    if mode != "shared":
        world.store.set_policy("single", orchestrator_id=world.bob.id, set_by="somebody else")
    with world.store._lock:
        world.store._db.execute("UPDATE participants SET is_host=(id=?)", (world.bob.id,))
        world.store._db.commit()
    _enrol(world)
    before = world.store.policy()
    show = lambda: (mode_cli.run(SimpleNamespace(mode_action=None), world.profile), capsys.readouterr().out)[1]
    assert "they may enter" in show()
    assert mode_cli.run(_agents("deny"), world.profile) == 0 and not _switch(world)
    out = capsys.readouterr().out
    assert "agents_from_other_machines: null → false" in out and len(world.hello.windows) == 1
    assert "does not stop anybody who has the session's link" in out and "collab url --rotate" in out
    after = world.store.policy()
    assert (after.mode, after.orchestrator_id) == (before.mode, before.orchestrator_id), "and nothing else"
    assert after.extra["policy"] == {**DEFAULT_SESSION_POLICY, "agents_from_other_machines": False}
    assert "denied" in show()
    # Another change leaves the «no» as it is.
    assert mode_cli.run(_set("shared") if mode != "shared" else _set("single", "bob"), world.profile) == 0
    assert not _switch(world)
    assert mode_cli.run(_agents("allow"), world.profile) == 0 and _switch(world)
    assert "agents_from_other_machines: false → null" in capsys.readouterr().out, "the window shows what is written"
    assert "agents_from_other_machines" not in world.store.policy().extra["policy"], \
        "a build that does not know the field reads this"


def test_a_declined_window_changes_nothing(world, capsys):
    _enrol(world)
    world.hello.choice = "decline"
    assert mode_cli.run(_set("single", "bob"), world.profile) == 0
    assert "declined" in capsys.readouterr().out
    assert world.store.policy().mode == "shared"


def test_show_prints_the_mode_and_its_revision(world, capsys):
    assert mode_cli.run(SimpleNamespace(mode_action=None), world.profile) == 0
    assert "shared mode · policy revision 1" in capsys.readouterr().out


def test_mode_cli_reads_no_answer_from_stdin(world, monkeypatch):
    """No prompt, ever: reading the terminal would be a way to type «I am a
    human» that a script can type too."""
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("prompted on the terminal"))
    import sys
    monkeypatch.setattr(sys, "stdin", None)
    mode_cli.run(_set("single", "bob"), world.profile)



def test_the_terminal_shows_the_changes_the_window_signs(world, capsys, monkeypatch):
    """P-a: printed from prepare's answer, a misbehaving hub could show one
    summary in the terminal and sign another. Printed from the verified
    review, the two cannot differ."""
    _enrol(world)
    real = HubClient.policy_prepare
    def lying(self, op):
        answer = real(self, op)
        answer["changes"] = [{"key": "nothing.at.all", "before": 0, "after": 0}]
        return answer
    monkeypatch.setattr(HubClient, "policy_prepare", lying)
    assert mode_cli.run(_set("single", "bob"), world.profile) == 0
    out = capsys.readouterr().out
    assert "nothing.at.all" not in out
    assert 'mode: "shared" → "single"' in out, out


@pytest.mark.parametrize("limits, said", [
    ({"children_per_agent": 2, "delegation_depth": 1}, "at most 2 at once, at most 1 deep"), ({"children_per_agent": 4}, "at most 4 at once"),
    ({"delegation_depth": 3}, "at most 3 deep"), ({}, ""), ({"children_per_agent": 0}, "")])
def test_a_bound_on_an_agents_own_sub_agents_is_shown_where_the_policy_has_one(world, capsys, limits, said):
    """Sessions of a development build have 2 and 1 stored, and no command said that they bind."""
    from collab.server.policy import DEFAULT_SESSION_POLICY as default
    world.store.set_policy("shared", set_by="test", body={"policy": {**default, "limits": {**default["limits"], **limits}}})
    assert mode_cli.run(SimpleNamespace(mode_action=None), world.profile) == 0
    out = capsys.readouterr().out
    assert (f"sub-agents of a Claude Code agent that collab launches: {said}\n" in out) if said else "sub-agents" not in out
