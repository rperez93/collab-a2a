"""The pane of a fake tmux, for `wake.send_keys`, which looks for its line there. Not a test file."""
from __future__ import annotations


class DrawnPane:
    """Claude Code's prompt, drawing what it is typed at once, and empty after an Enter; `keeps`: and never is."""

    def __init__(self, keeps=False):
        self.box, self.keeps = "", keeps

    def __call__(self, argv) -> str | None:
        """What tmux says of the pane and its cursor, if these arguments ask for that; keys are taken."""
        if "send-keys" in argv:
            if argv[-1] != "Enter":
                self.box += argv[-1]
            elif not self.keeps:
                self.box = ""
        rule = "\u2500" * 40
        return f"{2 + len(self.box)} 1\n{rule}\n\u276f\xa0{self.box}\n{rule}" if "capture-pane" in argv else None
