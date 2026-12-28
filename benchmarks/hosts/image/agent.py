#!/usr/local/bin/python3
"""A stand-in for an agent's CLI, on a simulated host. No model, no account: it writes down what its pane is given.

Its process has the name of the CLI it stands for (`codex`, `claude`), by which collab knows an agent. `!run COMMAND` runs that
command as the agent would, with its kind's marker set. A line that begins with «collab:» is the listener's wake: it reads the
file that the line names, and then its messages.

EVERY LINE IT IS TYPED IS ON RECORD WITH ITS TIME, twice if it was typed twice: «arrives once» is counted here and not at the
hub, where one event is one event however often it was put before somebody.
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
MARKER = {"codex": {"CODEX_THREAD_ID": f"stand-in-{os.getpid()}"}, "claude": {"CLAUDECODE": "1"}}[KIND]
folder = Path.home() / "agents"
folder.mkdir(exist_ok=True)
log = folder / f"{os.getpid()}.jsonl"


def note(what, **more):
    with log.open("a") as out:
        out.write(json.dumps({"at": time.time(), "what": what, **more}) + "\n")


def run(command, **how):
    done = subprocess.run(command, env={**os.environ, **MARKER}, capture_output=True, text=True, timeout=180, stdin=subprocess.DEVNULL, **how)
    return {"rc": done.returncode, "out": done.stdout[-8000:], "err": done.stderr[-3000:]}


note("start", kind=KIND, argv=sys.argv[1:], home=os.environ.get("COLLAB_HOME", ""), ppid=os.getppid())
if sys.stdin.isatty():
    # AS AN AGENT'S PROMPT DOES: collab types into no terminal that takes whole lines.
    mode = termios.tcgetattr(0)
    mode[3] &= ~termios.ICANON
    termios.tcsetattr(0, termios.TCSANOW, mode)
for line in sys.stdin:
    line = line.rstrip("\n")
    note("typed", text=line)
    if line.startswith("!run "):
        note("ran", command=line[5:], **run(line[5:], shell=True))
    elif line.startswith("collab:"):
        if named := re.search(r"read (/\S+) at the next", line):
            try:
                note("file", text=Path(named.group(1)).read_text())
            except OSError as error:
                note("file", error=repr(error))
        note("recv", **run(["collab", "recv", "--json"]))
