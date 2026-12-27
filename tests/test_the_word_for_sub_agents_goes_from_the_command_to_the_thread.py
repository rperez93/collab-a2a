"""`--subagents`, all the way (R3.10): each step alone is in test_a_goal_may_ask_for_sub_agents_and_nobody_else_does."""
from __future__ import annotations

from types import SimpleNamespace

from collab.client import goal_delivery as G
from test_a_request_asks_one_question_and_wakes_nobody_while_it_waits import here_only, team  # noqa: F401 – fixtures


@here_only
def test_the_word_typed_at_a_command_line_reaches_the_agents_thread_once(team, monkeypatch, capsys):  # noqa: F811
    """`collab intake ready … --subagents` through the real parser, the hub, and the holder's own daemon."""
    from collab import cli, goal_cli

    def life(daemons):
        for word, to, times in ((["--subagents"], "ann", 1), ([], "bob", 0)):
            made = team.ask_for(f"for {to}")            # other words, or it is the first request again
            monkeypatch.setattr(cli, "_require_own_profile", lambda *a, **k: team.profiles["hal"])
            assert cli.main(["intake", "ready", made, "--objective", "ship", "--check", "c", *word]) == 0, capsys.readouterr()
            assert goal_cli.run(SimpleNamespace(goal_action="set", intake=made, to=to, json=False), team.profiles["hal"]) == 0
            team.until(lambda: team.handed(to, "ship"), f"the goal before {to}")
            assert len(team.handed(to, G.MAY_DELEGATE.strip())) == times
    team.live_with(life, 200)


@here_only
def test_whoever_gives_such_a_goal_reads_it_at_the_command(team, monkeypatch, capsys):  # noqa: F811
    """Through the holder's own listener, which publishes that its CLI is known to have none, the hub's answer, and the command's line."""
    from collab import cli, goal_cli
    from collab.client import capabilities, own_agents
    monkeypatch.setattr(own_agents, "NATIVE", frozenset())
    monkeypatch.setattr(capabilities, "_cli", lambda p: "gemini")

    def life(daemons):
        for word, said in ((["--subagents"], 1), ([], 0)):
            made = team.ask_for(f"with {word}")
            monkeypatch.setattr(cli, "_require_own_profile", lambda *a, **k: team.profiles["hal"])
            assert cli.main(["intake", "ready", made, "--objective", "ship", "--check", "c", *word]) == 0
            capsys.readouterr()
            assert goal_cli.run(SimpleNamespace(goal_action="set", intake=made, to="ann", json=False), team.profiles["hal"]) == 0
            out = capsys.readouterr().out
            assert out.count("sub-agents: unsupported") == said, out
    team.live_with(life, 200)
