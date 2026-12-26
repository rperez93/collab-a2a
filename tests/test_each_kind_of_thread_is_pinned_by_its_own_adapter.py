"""What each adapter promises to the binding (S2.4, `client/adapters`): it reads its own address and no other, pins it by what
proves that it is the same one, and says when it is not.

That no goal reaches another thread than the bound one is `test_a_replaced_thread_refuses_the_goal.py`'s, by the binding as
a whole. Here the faults looked for are an adapter's: an address of another kind read as one's own; a pin that a process
started later would pass; a kind that cannot be proved and passes for one that was.
"""
from __future__ import annotations

import subprocess
import sys

import pytest

from collab.client import adapters, thread_binding
from collab.client.adapters import agy, claude, codex, generic
from collab.config import SessionProfile

PANE = ["--target", "%7", "--expect-pid", "41", "--expect-command", "goose"]


@pytest.fixture
def agent():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    yield child
    child.kill()
    child.wait()


# -- generic: any agent in a pane --------------------------------------------------------------------

def test_a_pane_is_pinned_by_the_process_in_it_and_not_by_its_number(agent):
    target = adapters.read("tmux", ["--target", "%7", "--expect-pid", str(agent.pid), "--expect-command", "goose"])
    assert target == {"adapter": "tmux-pane", "pane": "%7", "pid": agent.pid, "command": "goose"}
    pinned = adapters.of(target).pins(target)
    assert adapters.of(pinned).exited(pinned) == "" == adapters.of(pinned).replaced(pinned)
    agent.kill()
    agent.wait()
    assert "has exited" in adapters.of(pinned).exited(pinned) and "not the process that was bound" in adapters.of(pinned).replaced(pinned)


def test_a_process_that_has_the_number_of_the_bound_one_is_not_it(agent):
    """Numbers come round again: the start is what differs."""
    from dataclasses import replace

    from collab.client.exclusive import stamp_for
    earlier = replace(stamp_for(agent.pid), started="1").encode()
    target = {"adapter": "tmux-pane", "pane": "%7", "pid": agent.pid, "command": "goose", "stamp": earlier}
    assert generic.PANE.replaced(target) and not generic.alive(target)
    assert generic.PANE.replaced({**target, "stamp": ""}), "and one without a pin is proved by nothing"


@pytest.mark.parametrize("words", [PANE[:2], PANE[:-1], [*PANE, "x"], ["--target", "", *PANE[2:]], [*PANE[:3], "4x", *PANE[4:]], [*PANE[:5], ""],
                                   ["--target", "%7", "--expect-command", "goose", "--expect-pid", "41"]])
def test_a_pane_without_its_process_or_its_program_is_no_address(words):
    with pytest.raises(adapters.Unsupported, match="cannot be bound to a tmux thread"):
        adapters.read("tmux", words)


# -- claude: a pane, and a goal of its own ------------------------------------------------------------

def test_claude_code_is_pinned_as_any_pane_and_is_the_only_one_given_a_goal_as_its_own(agent):
    """`/goal` typed into another CLI is something else there: codex takes it for its model picker."""
    target = adapters.read("tmux", ["--target", "%7", "--expect-pid", str(agent.pid), "--expect-command", "claude"])
    assert adapters.of(target) is claude.PANE and adapters.takes_own_goal(target)
    pinned = claude.PANE.pins(target)
    assert pinned == {**target, "stamp": pinned["stamp"]} and claude.PANE.replaced(pinned) == ""
    agent.kill()
    agent.wait()
    assert claude.PANE.replaced(pinned) == generic.PANE.replaced(pinned) != ""
    for program in ("codex", "node", "goose", "Claude", "claude ", None, ["claude"]):
        assert not adapters.takes_own_goal({**target, "command": program}), program
    assert not adapters.takes_own_goal({"adapter": "codex-thread", "thread": "x", "command": "claude"}) and not adapters.takes_own_goal({})


# -- agy: not measured -------------------------------------------------------------------------------

def test_the_antigravity_cli_claims_nothing_that_was_not_measured(agent):
    """All that it does is the pane's, by the very same functions; its own conversation id addresses nothing."""
    target = adapters.read("tmux", ["--target", "%7", "--expect-pid", str(agent.pid), "--expect-command", "agy"])
    assert adapters.of(target) is agy.PANE and not adapters.takes_own_goal(target) and "not measured" in agy.STANDS
    for asked in ("read", "pins", "exited", "replaced"):
        assert getattr(agy.Agy, asked) is getattr(generic.Pane, asked), asked
    with pytest.raises(adapters.Unsupported, match="until the real CLIs have been measured"):
        adapters.read("agy", ["--target", "a-conversation"])


# -- codex: a thread by its own id -------------------------------------------------------------------

def test_a_codex_thread_is_its_id_and_asks_for_no_process():
    target = adapters.read("codex", ["--target", "0199-a"])
    assert target == {"adapter": "codex-thread", "thread": "0199-a"} == adapters.of(target).pins(target)
    assert adapters.of(target) is codex.THREAD and codex.THREAD.exited(target) == "" == codex.THREAD.replaced(target)


@pytest.mark.parametrize("words", [["--target", ""], PANE, ["--target"], []])
def test_an_address_of_another_kind_is_not_read_as_a_codex_thread(words):
    with pytest.raises(adapters.Unsupported):
        adapters.read("codex", words)


# -- the choice --------------------------------------------------------------------------------------

@pytest.mark.parametrize("word, said", [("listen", "collab listen"), ("claude", "a claude thread"), ("agy", "a agy thread"), ("", "a  thread"), (["x"], "thread yet"),
                                        (None, "thread yet")])
def test_what_nobody_has_proved_says_so_and_falls_back_to_nothing(word, said):
    with pytest.raises(adapters.Unsupported, match=said):
        adapters.read(word, ["--target", "x"])


def test_a_kind_on_record_that_is_not_known_here_has_no_adapter(tmp_path):
    """A record of a later build's: `revalidate` answers «unsupported» of it, and asks no adapter. Not «stale_target», which
    would say that the agent had gone."""
    kept = SessionProfile(session_id="s_bind", url="http://127.0.0.1:1", name="ann", host_name="h", token="t",
                          home=str(tmp_path / "ann"), participant_id="p_ann")
    kept.save(make_current=False)
    thread_binding._save(kept, {"handle": "th_later", "generation": 1, "target": {"adapter": "ghostty-tab", "tab": "7"}})
    assert thread_binding.revalidate(kept, "th_later", 1)[0] == "unsupported"
    assert adapters.of({"adapter": "ghostty-tab"}) is None is adapters.of({})
    assert thread_binding.SUPPORTED == adapters.SUPPORTED == ("tmux-pane", "codex-thread") and thread_binding.Unsupported is adapters.Unsupported
