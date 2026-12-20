"""S2.4: a goal never reaches a thread other than the bound one.

The binding is a handle and a generation; the hub sees nothing else. It is
revalidated at the moment of delivery: a pane whose agent was replaced, a wake
moved to another thread, an older generation — each is `stale_target`, and
nothing is typed. Only tmux panes and Codex threads can be bound until the
real CLIs have been measured (X0.3); everything else says `unsupported`.
"""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from collab import wake
from collab.client import capabilities, thread_binding
from collab.client.daemon_files import DaemonPaths
from collab.config import SessionProfile


@pytest.fixture
def profile(tmp_path):
    p = SessionProfile(session_id="s_bind", url="http://127.0.0.1:1", name="ann", host_name="h",
                       token="t", home=str(tmp_path / "ann"), participant_id="p_ann")
    p.save(make_current=False)
    return p


@pytest.fixture
def agent():
    """A stand-in for the agent in the pane: a real process with a Stamp."""
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    yield child
    child.kill()
    child.wait()


def _tmux(pid, pane="%7", command="python3"):
    return ["/usr/bin/collab", "wake", "deliver", "--to", "tmux", "--target", pane,
            "--expect-pid", str(pid), "--expect-command", command]


def _arm(profile, command):
    wake.write_config(DaemonPaths(profile.dir).root, wake.WakeConfig(command=command))


def test_a_goal_for_the_bound_pane_is_delivered(profile, agent):
    _arm(profile, _tmux(agent.pid))
    bound = thread_binding.bind_from_wake(profile)
    assert thread_binding.revalidate(profile, bound["handle"], bound["generation"]) == ("ok", "")


def test_a_replaced_agent_in_the_same_pane_refuses_the_goal(profile, agent):
    """The same pane, a new process: the old process's Stamp is no longer
    alive, so the goal addressed while it ran is refused at delivery."""
    _arm(profile, _tmux(agent.pid))
    bound = thread_binding.bind_from_wake(profile)
    agent.kill()
    agent.wait()
    state, why = thread_binding.revalidate(profile, bound["handle"], bound["generation"])
    assert state == "stale_target" and "not the process that was bound" in why


def test_a_new_target_is_a_new_generation_and_the_old_one_is_refused(profile, agent):
    _arm(profile, _tmux(agent.pid))
    first = thread_binding.bind_from_wake(profile)
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        _arm(profile, _tmux(other.pid, pane="%9"))
        second = thread_binding.bind_from_wake(profile)
        assert second["handle"] == first["handle"] and second["generation"] == first["generation"] + 1
        assert thread_binding.revalidate(profile, first["handle"], first["generation"])[0] == "stale_target"
        assert thread_binding.revalidate(profile, second["handle"], second["generation"]) == ("ok", "")
    finally:
        other.kill()
        other.wait()


def test_revalidation_happens_at_delivery_not_at_queueing(profile, agent):
    """Valid when the goal was queued; the wake moved before it was typed."""
    _arm(profile, _tmux(agent.pid))
    bound = thread_binding.bind_from_wake(profile)
    assert thread_binding.revalidate(profile, bound["handle"], bound["generation"])[0] == "ok"
    _arm(profile, ["/usr/bin/collab", "wake", "deliver", "--to", "codex", "--target", "thread-b"])
    state, why = thread_binding.revalidate(profile, bound["handle"], bound["generation"])
    assert state == "stale_target" and "another thread" in why


def test_a_codex_thread_binds_and_another_thread_is_stale(profile):
    _arm(profile, ["/usr/bin/collab", "wake", "deliver", "--to", "codex", "--target", "thread-a"])
    bound = thread_binding.bind_from_wake(profile)
    assert thread_binding.revalidate(profile, bound["handle"], bound["generation"]) == ("ok", "")
    assert thread_binding.revalidate(profile, "th_someone_else", 1)[0] == "stale_target"


@pytest.mark.parametrize("command, said", [
    (["/usr/bin/collab", "wake", "deliver", "--to", "listen", "--target", wake.LISTEN_TARGET],
     "collab listen"),
    (["/usr/bin/collab", "wake", "deliver", "--to", "claude", "--target", "session-1"], "X0.3"),
    (["/usr/bin/collab", "wake", "deliver", "--to", "agy", "--target", "session-1"], "X0.3"),
    ([], "no session adapter"),
])
def test_everything_but_a_pane_or_a_codex_thread_is_unsupported_and_says_so(profile, command, said):
    _arm(profile, command) if command else None
    with pytest.raises(thread_binding.Unsupported) as caught:
        thread_binding.bind_from_wake(profile)
    assert said in str(caught.value)


def test_the_hub_sees_only_the_handle_and_the_generation(profile, agent):
    """No pane id, pid, command or thread id in the capability document."""
    _arm(profile, _tmux(agent.pid, pane="%42", command="python3"))
    doc = capabilities.build(profile, skills_count=0, wake_armed=True)
    bound = thread_binding.load(profile)
    assert doc["binding"] == {"handle": bound["handle"], "generation": bound["generation"]}
    text = json.dumps(doc)
    for private in ("%42", str(agent.pid), "python3", bound["target"]["stamp"]):
        assert private not in text, f"{private!r} reached the capability document"
    _arm(profile, ["/usr/bin/collab", "wake", "deliver", "--to", "codex", "--target", "thread-zq9"])
    assert "thread-zq9" not in json.dumps(capabilities.build(profile, skills_count=0, wake_armed=True))
    from collab import orchestration_schema as schema
    schema.CAPABILITIES({"rev": 1, **doc}, "capabilities")


# -- review A/B: a replaced agent, and a generation that names nobody -------------

def _pane_runner(pid, command="python3"):
    def runner(argv, **_kw):
        class Answer:
            returncode, stdout, stderr = 0, f"{pid} 0 {command}\n", ""
        return Answer()
    return runner


def test_a_wake_on_a_dead_pid_never_mints_a_generation_naming_nobody(profile, agent):
    """Review B: the old pid's Stamp read differently once it had exited, and
    `bind` took that for a new target — generation 2, still the dead pid."""
    _arm(profile, _tmux(agent.pid))
    first = thread_binding.bind_from_wake(profile)
    agent.kill()
    agent.wait()
    again = thread_binding.bind_from_wake(profile)
    assert again["generation"] == first["generation"], "a generation was minted for a dead pid"
    assert thread_binding.revalidate(profile, first["handle"], first["generation"])[0] == "stale_target"


def test_with_no_binding_yet_a_dead_pid_binds_nothing(profile, agent):
    _arm(profile, _tmux(agent.pid))
    agent.kill()
    agent.wait()
    with pytest.raises(thread_binding.Unsupported) as caught:
        thread_binding.bind_from_wake(profile)
    assert "exited" in str(caught.value)


def test_an_agent_replaced_in_its_own_pane_rearms_on_itself(profile, agent, monkeypatch):
    """Review A: respawned in the same pane, the new agent's `collab start` left
    the wake on the dead pid, so nothing could be typed to it ever again. Now
    it re-arms on itself — a NEW generation; the old one stays refused."""
    _arm(profile, _tmux(agent.pid, pane="%7"))
    old = thread_binding.bind_from_wake(profile)
    agent.kill()
    agent.wait()
    new = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        said = thread_binding.rearm_if_replaced(profile, pane="%7", runner=_pane_runner(new.pid),
                                                inside=lambda pid: pid == new.pid)
        assert f"→ {new.pid}" in said and "generation 2" in said
        bound = thread_binding.load(profile)
        assert bound["generation"] == old["generation"] + 1 and bound["target"]["pid"] == new.pid
        assert thread_binding.revalidate(profile, old["handle"], old["generation"])[0] == "stale_target"
        assert thread_binding.revalidate(profile, bound["handle"], bound["generation"]) == ("ok", "")
        assert thread_binding.rearm_if_replaced(profile, pane="%7", runner=_pane_runner(new.pid),
                                                inside=lambda pid: True) == "", "said twice"
    finally:
        new.kill()
        new.wait()


@pytest.mark.parametrize("why", ["alive", "another_pane", "not_inside"])
def test_nobody_else_can_rearm_a_pane(profile, agent, why):
    _arm(profile, _tmux(agent.pid, pane="%7"))
    thread_binding.bind_from_wake(profile)
    if why != "alive":
        agent.kill()
        agent.wait()
    said = thread_binding.rearm_if_replaced(
        profile, pane="%8" if why == "another_pane" else "%7", runner=_pane_runner(99999),
        inside=lambda pid: why != "not_inside")
    assert said == ""
    assert thread_binding.load(profile)["generation"] == 1
