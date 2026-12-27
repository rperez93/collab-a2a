#!/usr/bin/env python3
"""The one story that needs three machines: a session goes from ann's to bob's while cal talks on, and back.

    docs/media/make/handoff.py OUT_DIR --hosts TREE/benchmarks/hosts

The machines are the containers of `benchmarks/hosts` (its `harness.py` says what a «host» is there, and that they are one computer), with the
collab of the tree that folder lies in. Each has a pane of one terminal, which is recorded as text; `make.sh` draws it as it draws the others.

THE APPROVAL IS A STAND-IN'S (`image/person.py`): no window opens and nobody touches a key. All else is collab. What takes minutes
and shows nothing – the key's enrolment, the first copy – is done before the recording begins."""
import argparse
import fcntl
import json
import os
import pty
import re
import select
import shlex
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
from pathlib import Path

ROWS, COLUMNS = 41, 120
#: What tmux asks the terminal about itself: played again, the terminal answers, and the answers stood on the last line.
ASKS = re.compile(r"\x1b\[[>=]?\d*[cq]|\x1b\[6n|\x1b\]1[01];\?(?:\x07|\x1b\\)|\x1bP[^\x1b]*\x1b\\")
RC = "collab() {{ /opt/stand-ins/person.py \"$@\"; }}\nPS1='\\[\\e[36m\\]{0}\\[\\e[0m\\] $ '\n"


class Desk:
    """One tmux of this run's own, with a pane for each machine, and what it shows as a cast."""

    def __init__(self, harness, hosts) -> None:
        self.folder = tempfile.TemporaryDirectory(prefix="ho-", dir="/tmp")         # short: a socket's path has a limit
        self.env = {**{k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}, "TMUX_TMPDIR": self.folder.name, "TERM": "xterm-256color"}
        self.panes, self.rows, self.stop = {}, [], threading.Event()
        for n, host in enumerate(hosts):
            host.write(".bashrc", RC.format(host.hostname))
            flags = [part for key, value in host.env.items() for part in ("-e", f"{key}={value}")]
            enter = shlex.join([harness.docker_program(), "exec", "-it", "-u", host.name, "-w", f"/home/{host.name}/work", *flags, host.container, "bash"])
            made = ("new-session", "-d", "-s", "d", "-x", str(COLUMNS), "-y", str(ROWS)) if n == 0 else ("split-window", "-t", "d", "-h" if n == 1 else "-fv")
            self.panes[host.name] = self.tmux(*made, "-P", "-F", "#{pane_id}", enter).strip()
        for name, value in (("status", "off"), ("pane-border-style", "fg=#45475a"), ("pane-active-border-style", "fg=#45475a"), ("escape-time", "0")):
            self.tmux("set", "-g", name, value)
        self.tmux("resize-pane", "-t", self.panes[hosts[-1].name], "-y", "15")

    def tmux(self, *args: str) -> str:
        done = subprocess.run(["tmux", "-f", "/dev/null", *args], env=self.env, capture_output=True, text=True, timeout=30)
        assert done.returncode == 0, done.stderr
        return done.stdout

    def record(self) -> None:
        pid, fd = pty.fork()
        if not pid:
            os.execvpe("tmux", ["tmux", "attach", "-t", "d"], self.env)
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLUMNS, 0, 0))
        self.began, self.fd = time.monotonic(), fd

        def reads() -> None:
            import codecs
            text = codecs.getincrementaldecoder("utf-8")("replace")
            while not self.stop.is_set():
                if select.select([fd], [], [], 0.1)[0]:
                    try:
                        self.rows.append([round(time.monotonic() - self.began, 3), "o", ASKS.sub("", text.decode(os.read(fd, 65536)))])
                    except OSError:
                        return
        self.thread = threading.Thread(target=reads, daemon=True)
        self.thread.start()
        time.sleep(1)

    def type(self, who: str, text: str) -> None:
        for letter in text:
            self.tmux("send-keys", "-t", self.panes[who], "-l", "\\;" if letter == ";" else letter)       # which ends a command of tmux's
            time.sleep(0.03)
        self.tmux("send-keys", "-t", self.panes[who], "Enter")

    def shows(self, who: str, words: str, seconds: float = 180) -> None:
        end = time.monotonic() + seconds
        while words not in (seen := " ".join(self.tmux("capture-pane", "-p", "-J", "-t", self.panes[who]).split())):
            if "[y/N]" in seen and not getattr(self, "said", False):
                self.said = True
                time.sleep(1.5)
                self.type(who, "y")
            assert time.monotonic() < end, f"{who} never saw «{words}»:\n{seen[-1500:]}"
            time.sleep(0.3)

    def end(self) -> None:
        self.stop.set()
        if hasattr(self, "thread"):
            self.thread.join(3)
        self.tmux("kill-server")
        self.folder.cleanup()


def main() -> int:
    ask = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    ask.add_argument("out", type=Path)
    ask.add_argument("--hosts", type=Path, required=True)
    args = ask.parse_args()
    sys.path.insert(0, str(args.hosts.resolve()))
    import harness
    import stories
    marks: dict[str, float] = {}
    with harness.Hosts(args.out / "raw-handoff" / "record") as world:
        ann, bob, cal = (world.host(*one) for one in (("ann", "ann-desk"), ("bob", "bob-laptop"), ("cal", "cal-tower")))
        for host in (ann, bob, cal):
            stories.configure(host)
            host.terminal()
        world.certificates()
        stories.begin(world, ann, bob, cal)
        stories.with_standby(world, ann, bob)
        time.sleep(10)                                      # the members' listeners are told of the standby's address
        desk = Desk(harness, (ann, bob, cal))
        try:
            time.sleep(2)
            for name in desk.panes:
                desk.type(name, "clear")
            desk.record()
            desk.type("bob", "collab standby status")
            desk.shows("bob", "ready")
            time.sleep(2)
            desk.type("cal", "for n in $(seq 40); do collab send \"count $n\"; sleep 1; done")
            time.sleep(4)
            desk.type("ann", "collab handoff bob")
            desk.shows("ann", "this machine is a member of it", 300)
            marks["handoff"] = time.monotonic() - desk.began + 1
            time.sleep(8)
            for name in ("ann", "bob"):
                desk.type(name, "clear; collab who")
            desk.shows("bob", "cal")
            time.sleep(4)
            marks["clip"] = time.monotonic() - desk.began
            # AND BACK, off the clip: the same three steps from the other side, and a picture of the last.
            desk.tmux("send-keys", "-t", desk.panes["cal"], "C-c")
            for name in desk.panes:
                desk.type(name, "clear")
            stories.key(world, bob, bob, wait=False)
            stories.with_standby(world, bob, ann)
            time.sleep(10)
            desk.said = False
            desk.type("bob", "collab handoff ann")
            desk.shows("bob", "this machine is a member of it", 300)
            desk.type("cal", "collab send \"still here\"")
            desk.shows("cal", "sent")
            time.sleep(3)
            marks["handoff-back"] = time.monotonic() - desk.began
            time.sleep(3)
        finally:
            desk.end()
    head = {"version": 2, "width": COLUMNS, "height": ROWS}
    raw = args.out / "raw-handoff"
    (raw / "handoff.cast").write_text("\n".join(json.dumps(one, ensure_ascii=False) for one in (head, *desk.rows)) + "\n")
    (raw / "marks.json").write_text(json.dumps(marks))
    print("handoff: recorded", {name: round(at) for name, at in marks.items()})
    return 0


if __name__ == "__main__":
    sys.exit(main())
