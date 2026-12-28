"""The person of a story: types into the first window what the story's `person` list says.

The recorder can type too, but it cannot know an id that collab has just made. This reads the screen, as a person
does, and types what it finds there or what a command answers.

  {"see": "regex"}            wait until the window shows it; named groups are kept, and are `{name}` from then on
  {"ask": "cmd", "for": "…"}  wait until a command's output matches, off screen; its groups are kept the same way
  {"type": "…"}  {"key": "Enter"}  {"pause": 1.5}
  {"key": "Down", "till": "…"}  that key again, once a second, till this is seen: who joined first stands first in a list, and that changes
  {"at": 28}                  not before this many seconds: the start that the clip leaves out
  {"tmux": ["…"]}             a command of tmux's own, off screen: a second pane, say
  {"in": "work:0.1"}          the pane that this step and those after it are typed into and read from
  {"picture": "name"}         this is one of the story's pictures; it is looked at for two seconds. With "rows": 5, its last five rows alone
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

TMUX = ["tmux", "-L", "demo"]
PANE = "work:0.0"
CAUGHT: dict[str, str] = {}


def tmux(*args: str) -> str:
    return subprocess.run([*TMUX, *args], capture_output=True, text=True, timeout=10).stdout


def until(read, pattern: str, seconds: float = 120) -> None:
    end, last = time.monotonic() + seconds, ""
    while time.monotonic() < end:
        last = read()
        if found := re.search(pattern, last):
            CAUGHT.update({k: v for k, v in found.groupdict().items() if v})
            return
        time.sleep(0.3)
    raise SystemExit(f"never seen: {pattern}\nlast:\n{last}")


def main() -> None:
    home = tmux("display-message", "-p", "-t", PANE, "#{pane_pid}").strip()
    pane = PANE
    env = {**os.environ, "TMUX_PANE": tmux("display-message", "-p", "-t", PANE, "#{pane_id}").strip(),
           "TMUX": tmux("display-message", "-p", "#{socket_path},#{pid},0").strip()}
    assert home, "the first window is not there"
    began, pictures, rows = time.monotonic(), {}, {}
    for step in json.loads((Path.home() / "story.json").read_text()).get("person", []):
        for name, value in CAUGHT.items():
            step = {k: [one.replace("{%s}" % name, value) for one in v] if isinstance(v, list) else
                    v.replace("{%s}" % name, value) if isinstance(v, str) else v for k, v in step.items()}
        if "tmux" in step:
            tmux(*step["tmux"])
        pane = step.get("in", pane)
        if "see" in step:
            until(lambda: tmux("capture-pane", "-p", "-J", "-t", pane), step["see"])
        if "ask" in step:
            until(lambda: subprocess.run(step["ask"], shell=True, env=env, capture_output=True, text=True).stdout,
                  step["for"])
        if "at" in step:
            time.sleep(max(0.0, began + step["at"] - time.monotonic()))
        if "picture" in step:
            time.sleep(0.4)                                 # what was asked for is seen in tmux, and has to reach the terminal too
            pictures[step["picture"]] = time.monotonic()
            if "rows" in step:
                rows[step["picture"]] = step["rows"]
            time.sleep(2)
        if "pause" in step:
            time.sleep(step["pause"])
        for letter in step.get("type", ""):
            tmux("send-keys", "-t", pane, "-l", letter)
            time.sleep(0.04)
        if "key" in step:
            tmux("send-keys", "-t", pane, step["key"])
        if "till" in step:
            def pressed() -> str:
                time.sleep(1)
                if not re.search(step["till"], seen := tmux("capture-pane", "-p", "-J", "-t", pane)):
                    tmux("send-keys", "-t", pane, step["key"])
                return seen
            until(pressed, step["till"], 15)
    (Path.home() / "marks.json").write_text(json.dumps({"pictures": pictures, "rows": rows, "ended": time.monotonic()}))


if __name__ == "__main__":
    try:
        main()
    except SystemExit as why:
        # `make.sh` reads this file, and stops at a line with rc=1.
        with open(Path.home() / "stand-in.log", "a") as log:
            log.write(f"person rc=1 {why}\n")
        sys.exit(1)
