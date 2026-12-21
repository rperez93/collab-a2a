"""Two resumes create no duplicate agent, goal or message (plan M5.4, its done-when).

End to end in a World (the M1 harness through the loop file's own team: a
person's bare `collab`, a station-launched builder, ann and bob): a goal is
settled, committed and typed into the builder; the person closes the dashboard;
then `collab resume <id>` twice. After each, everything a resume could duplicate
is counted where it is kept – the station's slots, the panes, the roster, the
hub's goals and events, the builder's goal deliveries – and must not move. The
second resume's report must name what is still running, reattached rather than
started again. And with two saved sessions that fit a few words equally and no
terminal, `collab resume <words>` refuses with the list and starts nothing;
with one that fits alone it resumes that one.

The counts read the TEST world's own records (its hub.db, read-only), never
anybody's live collab state.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from test_a_request_becomes_a_goal_from_the_command_line import (  # noqa: F401  (fixture: world)
    _home_of, builder_runs, commit, deliveries, published, ready_request, run, told, world)

pytestmark = pytest.mark.skipif(
    not __import__("shutil").which("tmux") or not __import__("shutil").which("git"),
    reason="needs tmux and git")


def _ro(path: Path, sql: str) -> int:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        return int(db.execute(sql).fetchone()[0])
    finally:
        db.close()


def in_the_persons_shell(world, *args: str):
    """`collab ARGS` typed into the person's OWN shell (`main:0`, where they ran the bare
    `collab`): the session's lock names that shell as its owner, so a resume typed anywhere
    else is – rightly – refused as another agent's identity. Output and status to files."""
    import shlex
    world._resumes = getattr(world, "_resumes", 0) + 1
    out, rc = world.root / f"resume{world._resumes}.out", world.root / f"resume{world._resumes}.rc"
    world.type("main:0", shlex.join(["collab", *args])
               + f" > {shlex.quote(str(out))} 2>&1 < /dev/null; echo $? > {shlex.quote(str(rc))}")
    return world.finished(out, rc, 120)


def counts(world) -> dict[str, object]:
    session = world.me / "sessions" / world.session
    home, sid = _home_of(world, "builder")
    deliveries = home / "sessions" / sid / "goal-deliveries.db"
    return {
        "slots": sorted(s["slot"] for s in world.station(world.session).get("slots", [])),
        "panes": sorted((row["slot"], row["pid"]) for row in world.panes().values() if row["slot"]),
        "participants": sorted(p["name"] for p in world.roster(world.me)),
        "goals": _ro(session / "hub.db", "SELECT COUNT(*) FROM goals"),
        "events": _ro(session / "hub.db", "SELECT COUNT(*) FROM events WHERE kind IN ('chat','op','task')"),
        "deliveries": _ro(deliveries, "SELECT COUNT(*) FROM goals"),
    }


def test_resuming_twice_creates_no_duplicate_agent_goal_or_message(world):
    """Catches a resume that starts an agent again, re-sends a goal or a message, or
    retypes a delivered goal – and a second resume whose report does not say the agent
    is still running."""
    intake = ready_request(world, "a request before the resumes", "resume me")
    # COMMITTED WITHOUT WAITING for the builder's thread to be bound: a goal that
    # comes first is held and typed once it is. This case used to wait here,
    # because such a goal was called undeliverable for good (seen in its first
    # run: arrived 22:32:03, bound 22:32:14).
    done, goal = commit(world, intake)
    assert done.returncode == 0 and goal, done.stdout
    world.wait(lambda: told(world, f"Collab goal {goal}"), "the goal typed into the builder", 150)
    world.tmux("send-keys", "-t", "main:0", "q")
    world.wait(lambda: "SINCE YOU LEFT" not in world.screen("main:0"), "the dashboard to close", 15)
    before = counts(world)
    reports = []
    for attempt in (1, 2):
        resumed = in_the_persons_shell(world, "resume", world.session)
        reports.append(resumed.stdout + resumed.stderr)
        assert resumed.returncode == 0, (attempt, reports[-1])
        assert counts(world) == before, (attempt, before, counts(world), reports[-1])
    second = " ".join(reports[1].split())
    assert "resumed: builder (still running)" in second, second
    assert "to start: builder" not in second
    assert len(told(world, f"Collab goal {goal}")) == 1, "the goal was typed again"
    world.facts["resume_reports"] = reports


def test_words_that_fit_two_sessions_equally_resume_nothing_without_a_terminal(world):
    """Catches a resume that guesses between equals when nobody can be asked."""
    from collab.config import SessionProfile
    other = world.root / "other-work" / "repo"
    other.mkdir(parents=True)
    twin = SessionProfile(session_id="s_twin0001", url="http://127.0.0.1:9", name="me", host_name="host",
                          token="t", home=str(world.me), participant_id="p_twin", working_path=str(other))
    twin.dir.mkdir(parents=True, exist_ok=True)
    twin.save(make_current=False)
    before = counts(world)
    refused = in_the_persons_shell(world, "resume", "repo")
    said = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode != 0, said
    assert "more than one saved session fits" in said and "give its id" in said, said
    assert world.session in said and "s_twin0001" in said, said
    assert counts(world) == before, "a refused resume changed something"
    world.facts["twin"] = twin


def test_words_that_fit_one_session_alone_resume_it(world):
    """Catches a single clear match refused, or resolved to the wrong session."""
    before = counts(world)
    resumed = in_the_persons_shell(world, "resume", "resume me")   # the goal's objective
    said = " ".join((resumed.stdout + resumed.stderr).split())
    assert resumed.returncode == 0, said
    assert f"resuming 1." in said and world.session in said and "s_twin0001" not in said, said
    assert counts(world) == before


def test_a_goal_committed_before_its_holder_has_a_thread_is_typed_once_it_has(world):
    """Catches a goal called undeliverable because it came first (6d). The order is
    FORCED: by the time a request has been read in the builder's pane its thread is
    bound, so the case above meets the early goal only by luck. Here the wake is taken
    away until the hub shows no thread for the builder, the goal is committed, and only
    then is the wake armed again."""
    from collab import wake
    from collab.client.daemon_files import DaemonPaths
    intake = ready_request(world, "a request before the thread", "early bird")
    home, session = _home_of(world, "builder")
    root = DaemonPaths(home / "sessions" / session).root
    armed = wake.read_config(root)
    assert armed.enabled
    wake.write_config(root, wake.WakeConfig())
    try:
        world.wait(lambda: published(world, "builder") is None, "the builder without a thread", 60)
        done, goal = commit(world, intake)
        assert done.returncode == 0 and goal, done.stdout
        assert "publishes no bound thread" in " ".join(done.stdout.split()), done.stdout
        row = world.wait(lambda: deliveries(world).get(goal), "the goal at the builder's daemon", 60)
        assert (row["state"], row["handle"]) == ("pending", ""), row
        assert not told(world, f"Collab goal {goal}")
    finally:
        wake.write_config(root, armed)
    world.wait(lambda: told(world, f"Collab goal {goal}"), "the goal typed once the thread was back", 150)
    world.wait(lambda: deliveries(world)[goal]["state"] == "delivered", "the delivery recorded", 30)
    assert len(told(world, f"Collab goal {goal}")) == 1
