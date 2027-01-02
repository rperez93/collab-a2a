"""A Codex thread, addressed by its own id (`codex queue --thread`), wherever its terminal is.

THE ID IS THE PIN. There is no process to look at, so nothing here says that a thread has exited or was replaced: another
thread is another id in the armed wake, and that comparison is `thread_binding.revalidate`'s, the same for every kind.

THAT A QUEUED LINE REACHES THE PROCESS THAT HAS THE THREAD OPEN was verified with codex-cli 0.151 (2026-09-01, the recipe in
`wake.py`) and NOT MEASURED AGAIN with 0.179.0, the version of the table in docs/orchestration-protocol.md (2026-12-22).
"""
from __future__ import annotations

from typing import Any

KIND = "codex-thread"


class Thread:
    """See `adapters` for what each of these is asked for."""

    own_goal = False                    # `/goal` opens its model picker, and the next Enter changes the model (`native_goal`)

    def history(self, cli: str) -> str:
        """As for a pane (`generic.Pane.history`): its rollout files are its own."""
        return f"history: not available ({cli})"

    def read(self, words: list[str]) -> dict[str, Any] | None:
        """`--target THREAD`, and nothing after it."""
        return {"adapter": KIND, "thread": words[1]} if len(words) == 2 and words[1] else None

    def pins(self, target: dict[str, Any]) -> dict[str, Any]:
        return dict(target)

    def exited(self, target: dict[str, Any]) -> str:
        return ""

    def replaced(self, target: dict[str, Any]) -> str:
        return ""


THREAD = Thread()

__all__ = ["KIND", "THREAD", "Thread"]
