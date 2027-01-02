"""What each kind of agent's thread is, for the binding that a goal is addressed to (S2.4).

`thread_binding` keeps the handle, the generation and the file, and asks here. An ADAPTER knows one kind of place an agent
can be reached in:

    read(words)      the target that the armed wake addresses, from what follows `--to`; None where these are not its words
    pins(target)     that target with what proves later that it is still the same one
    exited(target)   why nothing can be bound to it, "" where there is somebody
    replaced(target) why it is not the one that was bound any more, "" where it is. Asked as the goal is given, never as it is queued
    history(cli)     what of its conversation can be read here: «not available», of every one
    own_goal         does this CLI take a goal as an operation of its own? Else it is a line to read, and is labelled so.
                     TRUE IS NOT ENOUGH for a second one: `native_goal` looks for the program `claude` as it types, by name

THE CHOICE IS BY PLACE FIRST: a wake names a pane or a thread and says nothing of whose program it is. In a pane the program
that it was armed on says which CLI it is (`of`), and that decides what is the CLI's own; how a pane is pinned is the same
for all of them.

WHAT CANNOT BE BOUND SAYS SO (`Unsupported`), and nothing falls back to a place that nobody has proved.
"""
from __future__ import annotations

from typing import Any


class Unsupported(RuntimeError):
    """This agent's thread cannot be bound: said to the person as is."""


from . import agy, claude, codex, generic  # noqa: E402 – below the class: `read` here is what raises it

#: By what follows `--to` in the wake command that `collab wake set` writes.
_BY_WORD = {"tmux": generic.PANE, "codex": codex.THREAD}

#: By the program that the wake was armed on. Every other is `generic`.
_IN_A_PANE = {"claude": claude.PANE, "agy": agy.PANE}

#: The kinds of target there are, as they stand in `binding.json`.
SUPPORTED = (generic.KIND, codex.KIND)


def read(word: str, words: list[str]) -> dict[str, Any]:
    """The target of `--to WORD --target …`, or `Unsupported` saying why."""
    adapter = _BY_WORD.get(word) if isinstance(word, str) else None      # a config is whatever somebody wrote into it
    if adapter is not None and (target := adapter.read(words)) is not None:
        return target
    if word == "listen":
        raise Unsupported("an agent that follows by `collab listen` has no thread a goal can be "
                          "typed into; arm a tmux or codex wake to bind it")
    raise Unsupported(f"goals cannot be bound to a {word} thread yet: only tmux panes and "
                      "Codex threads are, until the real CLIs have been measured (X0.3)")


def of(target: dict[str, Any]) -> Any:
    """The adapter of a target that was read or is on record; None for a kind that is not known here."""
    kind, program = target.get("adapter"), target.get("command")
    if kind == codex.KIND:
        return codex.THREAD
    if kind != generic.KIND:
        return None
    return _IN_A_PANE.get(program, generic.PANE) if isinstance(program, str) else generic.PANE


def history(cli: str) -> str:
    """What collab can read of the conversation of an agent of that kind, in the plan's own words."""
    adapter = codex.THREAD if cli == "codex" else _IN_A_PANE.get({"claude-code": "claude", "antigravity": "agy"}.get(cli, cli), generic.PANE)
    return adapter.history(cli if cli.replace("-", "").isalnum() else "unknown")


def takes_own_goal(target: dict[str, Any]) -> bool:
    """Is a goal given to it as the CLI's own, where all else allows that (`native_goal`)? Not known is no."""
    adapter = of(target)
    return adapter is not None and adapter.own_goal


__all__ = ["SUPPORTED", "Unsupported", "history", "of", "read", "takes_own_goal"]
