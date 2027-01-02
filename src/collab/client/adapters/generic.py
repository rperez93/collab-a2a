"""Any agent in a tmux pane, pinned by its process and the name of its program.

The pane's number says nothing by itself: another program can stand in it tomorrow, and after a restart the numbers begin
again. So the PROCESS is pinned, by its number and by when it began and on which boot (`exclusive.Stamp`).
"""
from __future__ import annotations

from typing import Any

KIND = "tmux-pane"


class Pane:
    """See `adapters` for what each of these is asked for."""

    own_goal = False

    def history(self, cli: str) -> str:
        """What can be read of its conversation: NOTHING, for every kind there is (S2.8). No program was asked in what form it
        keeps one, and a format read from a guess is the fault that measuring them is for. Ask the agent for the fact."""
        return f"history: not available ({cli})"

    def read(self, words: list[str]) -> dict[str, Any] | None:
        """`--target PANE --expect-pid N --expect-command NAME`."""
        if len(words) == 6 and words[1] and words[2] == "--expect-pid" and str(words[3]).isdigit() \
                and words[4] == "--expect-command" and words[5]:
            return {"adapter": KIND, "pane": words[1], "pid": int(words[3]), "command": words[5]}
        return None

    def pins(self, target: dict[str, Any]) -> dict[str, Any]:
        from ..exclusive import stamp_for
        return {**target, "stamp": stamp_for(target["pid"]).encode()}

    def exited(self, target: dict[str, Any]) -> str:
        return "" if alive(target) else ("the armed pane's agent has exited: `collab start` from the new "
                                         "agent in that pane, or `collab wake set --agent tmux`, binds it")

    def replaced(self, target: dict[str, Any]) -> str:
        return "" if alive(target) else "the bound pane's agent is not the process that was bound"


def alive(target: dict[str, Any]) -> bool:
    """Is the process that was pinned there, and still that one?"""
    from ..exclusive import decode
    return decode(target.get("stamp") or "").alive()


PANE = Pane()

__all__ = ["KIND", "PANE", "Pane", "alive"]
