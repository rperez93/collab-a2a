"""A stand-in for a coding agent's CLI: it runs the collab commands a story gives it, and thinks nothing.

The pictures show collab, so what collab does in them is real: these programs are started by the station, join as
participants and speak through `collab`. What an agent would have decided is written in `stories/<story>.json`, by
slot: `start` runs once the pane is up, and each rule of `on` runs once, when a message matching it arrives.
No model is called, and the first line on the screen says so.
"""
import json
import os
import re
import subprocess
import sys
import termios
import time
from pathlib import Path

KIND = Path(sys.argv[0]).name
MARK = {"codex": {"CODEX_THREAD_ID": "stand-in"}, "claude": {"CLAUDECODE": "1"}}[KIND]
ENV = {**os.environ, **MARK}
SLOT = {"claude": "claude-1", "codex": "codex-1"}[KIND]
STORY = Path(os.environ.get("STORY_FILE") or Path.home() / "story.json")
DIM, BOLD, OFF, CYAN = "\x1b[2m", "\x1b[1m", "\x1b[0m", "\x1b[36m"


def act(steps):
    for step in steps:
        if "wait" in step:
            time.sleep(step["wait"])
        if "say" in step:
            print(f"{CYAN}●{OFF} {step['say']}", flush=True)
        if "run" in step:
            print(f"{DIM}  $ {step['run']}{OFF}", flush=True)
            done = subprocess.run(step["run"], shell=True, env=ENV, capture_output=True, text=True, timeout=120)
            with open(Path.home() / "stand-in.log", "a") as log:
                log.write(f"{SLOT} rc={done.returncode} {step['run']}\n{done.stdout}{done.stderr}\n")


def main():
    if sys.stdin.isatty():
        # An agent's prompt reads keys, not whole lines; collab types only into one that does.
        mode = termios.tcgetattr(0)
        mode[3] &= ~termios.ICANON
        termios.tcsetattr(0, termios.TCSANOW, mode)
    story = json.loads(STORY.read_text()).get(SLOT, {}) if STORY.exists() else {}
    print(f"{BOLD}{SLOT}{OFF} {DIM}· a stand-in for an agent's CLI · no model{OFF}\n", flush=True)
    act(story.get("start", []))
    rules = list(story.get("on", []))
    for line in sys.stdin:
        if not line.startswith("collab:") and not line.strip():
            continue
        heard = line
        if line.startswith("collab:"):
            heard += subprocess.run(["collab", "recv", "--json"], env=ENV, capture_output=True, text=True,
                                    timeout=60).stdout
        for rule in [r for r in rules if re.search(r["match"], heard)]:
            rules.remove(rule)
            act(rule["do"])


if __name__ == "__main__":
    main()
