#!/usr/bin/env python3
"""What Ghostty lets another program do: tabs, focus by ID, close-own (X0.2).

Run it on a desktop that has Ghostty:

    python3 benchmarks/ghostty_probe.py                 # a table
    python3 benchmarks/ghostty_probe.py --json out.json # with every command

It opens a Ghostty OF ITS OWN – its own application id, none of the owner's
configuration – does each thing the plan asks for from outside, and has the
processes inside the tabs say what happened to them. The Ghostty the person is
working in is never asked for anything: the bus name this talks to is one it
made up itself, and the process it ends at the close is the one it started.

Why the tabs are the witnesses. Every request here is fire-and-forget: Ghostty
answers a request it could not carry out exactly as it answers one it did (rc 0,
empty reply – row «a stale id» measures that). So no return code below decides a
row. Each tab runs this file in ``--witness`` mode, which writes down the
surface id it was given, its pid and tty, and every focus change the terminal
reports to it (``CSI ? 1004 h``), and the rows are read from those records.

Linux only so far. macOS is another interface altogether (AppleScript), and a
script no Ghostty has parsed would be a guess dressed as a probe: there this
stops with status 2 and says so. The findings, with versions, are in
``docs/watch-panel.md``, «What Ghostty allows».
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time

#: One request's bound. A session bus answers in milliseconds; ten seconds is
#: what a first start with software rendering was allowed, with room to spare.
CALL_SECONDS = 10.0
#: How long a row waits for its witness before it says «did not happen».
#: A tab under Xvfb with llvmpipe reported within 1.5 s.
WITNESS_SECONDS = 8.0
#: How long nothing may happen before «nothing happened» is believed.
QUIET_SECONDS = 2.0

WORKS, ABSENT, CLOSED, FAILS = ("works", "does not exist",
                                "exists, cannot be driven from outside", "did not work")


# --- inside a tab -------------------------------------------------------------

def witness(record: Path, linger: bool) -> int:
    """Say who and where this is, then every focus change, until told to end."""
    import termios
    import tty

    def say(**fields) -> None:
        with record.open("a", encoding="utf-8") as out:
            out.write(json.dumps({"at": time.monotonic(), **fields}) + "\n")

    def ended(signum, _frame):
        say(event="signal", name=signal.Signals(signum).name)
        # Status 0 or not makes no difference to a tab that lived longer than
        # abnormal-command-exit-runtime; both are measured by the caller.
        raise SystemExit(0 if signum == signal.SIGTERM else 3)

    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, ended)
    say(event="start", pid=os.getpid(), ppid=os.getppid(), tty=os.ttyname(0), cwd=os.getcwd(),
        env={k: v for k, v in os.environ.items()
             if k.startswith(("GHOSTTY_", "TERM", "PROBE_"))})
    before = termios.tcgetattr(0)
    try:
        tty.setraw(0)
        os.write(1, b"\x1b[?1004h")
        while linger:
            if not select.select([0], [], [], 1.0)[0]:
                continue
            data = os.read(0, 1024)
            if not data:
                break
            for found in re.findall(rb"\x1b\[([IO])", data):
                say(event="focus" if found == b"I" else "blur")
    finally:
        termios.tcsetattr(0, termios.TCSANOW, before)
    return 0 if linger else 1  # not lingering stands for an agent that could not start


# --- outside --------------------------------------------------------------------

class Probe:
    def __init__(self, ghostty: str, scratch: Path) -> None:
        self.ghostty, self.scratch = ghostty, scratch
        # A name per run: two probes at once, or one that was killed and left
        # its Ghostty behind, must not answer for each other.
        self.name = f"org.collab.probe.p{os.getpid()}"
        self.path = "/" + self.name.replace(".", "/")
        self.process: subprocess.Popen | None = None
        self.log = scratch / "ghostty.log"
        self.commands: list[dict] = []
        self.rows: list[dict] = []
        self.front = False

    # what is asked

    def call(self, *argv: str) -> subprocess.CompletedProcess:
        try:
            done = subprocess.run(argv, capture_output=True, text=True, timeout=CALL_SECONDS,
                                  cwd=self.scratch, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            done = subprocess.CompletedProcess(argv, 124, "", "no answer within the bound")
        self.commands.append({"command": shlex.join(argv), "rc": done.returncode,
                              "out": done.stdout[-2000:], "err": done.stderr[-2000:]})
        return done

    def bus(self, path: str, method: str, *args: str, to: str = "") -> subprocess.CompletedProcess:
        return self.call("gdbus", "call", "--session", "--dest", to or self.name,
                         "--object-path", path, "--method", method, *args)

    def activate(self, action: str, parameter: str, path: str = "") -> subprocess.CompletedProcess:
        return self.bus(path or self.path, "org.gtk.Actions.Activate", action, parameter, "{}")

    # who answers

    def witness_argv(self, label: str, *, linger: bool = True) -> list[str]:
        return [sys.executable, "-I", str(Path(__file__).resolve()), "--witness",
                str(self.scratch / f"{label}.jsonl"), *([] if linger else ["--no-linger"])]

    def heard(self, label: str) -> list[dict]:
        try:
            text = (self.scratch / f"{label}.jsonl").read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        return [json.loads(line) for line in text.splitlines()]

    def until(self, what, seconds: float = WITNESS_SECONDS):
        end = time.monotonic() + seconds
        while True:
            found = what()
            if found or time.monotonic() >= end:
                return found
            time.sleep(0.05)

    def started(self, label: str) -> dict | None:
        return self.until(lambda: next((r for r in self.heard(label) if r["event"] == "start"), None))

    def surface(self, label: str) -> str:
        start = next((r for r in self.heard(label) if r["event"] == "start"), None)
        return start["env"].get("GHOSTTY_SURFACE_ID", "") if start else ""

    def focused(self, label: str) -> bool:
        changes = [r["event"] for r in self.heard(label) if r["event"] in ("focus", "blur")]
        return bool(changes) and changes[-1] == "focus"

    def windows(self) -> list[str]:
        tree = self.bus(self.path + "/window", "org.freedesktop.DBus.Introspectable.Introspect")
        return sorted(re.findall(r'node name="(\d+)"', tree.stdout), key=int)

    def row(self, name: str, verdict: str, shown: str) -> None:
        self.rows.append({"operation": name, "verdict": verdict, "shown": shown})
        print(f"  {name:<44} {verdict:<38} {shown}", flush=True)

    # the run

    def start(self) -> bool:
        # No -e: it forces gtk-single-instance=false, and an instance like that
        # takes no name on the bus, so nothing can be asked of it (measured
        # below in its own row). A command in the configuration keeps the name.
        # Not the owner's configuration either: a theme or a keybinding of
        # theirs has no part in what is measured, and theirs is not ours to read.
        env = {k: v for k, v in os.environ.items() if k not in ("TERM_PROGRAM", "GHOSTTY_SURFACE_ID")}
        env["PROBE_FROM_GHOSTTY"] = "yes"
        with self.log.open("wb") as log:
            self.process = subprocess.Popen(
                [self.ghostty, f"--class={self.name}", "--gtk-single-instance=true",
                 "--config-default-files=false",
                 # Without it the last row's window asks a person whether to close.
                 "--confirm-close-surface=false",
                 "--initial-command=" + shlex.join(self.witness_argv("first"))],
                stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env, cwd=self.scratch)
        return self.until(lambda: self.started("first"), 30) is not None

    # --working-directory always, and always before -e: without one, 1.3.0 adds its
    # own at the END, behind -e, and the command gets it as an argument of its own
    # (run there: «sh -c … --working-directory=/home/probe»; ``touch f`` failed).
    def new_tab(self, label: str, beside: str, **options) -> subprocess.CompletedProcess:
        return self.call(self.ghostty, "+new-tab", f"--class={self.name}", f"--surface-id={beside}",
                         f"--working-directory={self.scratch}", f"--title={label}", "-e", *self.witness_argv(label, **options))

    def run(self) -> None:
        first = self.started("first")
        ours = self.process.pid

        owner = self.bus("/org/freedesktop/DBus", "org.freedesktop.DBus.GetConnectionUnixProcessID",
                         self.name, to="org.freedesktop.DBus")
        said = re.search(r"uint32 (\d+)", owner.stdout)
        same = bool(said) and int(said[1]) == ours
        self.row("which process holds the bus name", WORKS if same else FAILS,
                 f"owner {said[1] if said else '?'}, ours {ours}")
        # Debian's sh stays between the two where Arch's execs away; both count.
        above = [first["ppid"]]
        while above[-1] > 1 and above[-1] != ours and len(above) < 5:
            above.append(parent(above[-1]))
        self.row("Ghostty is above the process in a tab", WORKS if above[-1] == ours else FAILS,
                 "parents " + ", ".join(map(str, above)))
        first_id = self.surface("first")
        self.row("a process reads its own surface id", WORKS if first_id else ABSENT,
                 f"GHOSTTY_SURFACE_ID={first_id or '(not set)'}")

        actions = self.bus(self.path, "org.gtk.Actions.List").stdout
        named = re.findall(r"'([a-z-]+)'", actions)
        self.row("the application's actions", WORKS if named else FAILS, ", ".join(sorted(named)))

        self.call(self.ghostty, "+new-window", f"--class={self.name}",
                  f"--working-directory={self.scratch}", "-e", *self.witness_argv("window"))
        self.row("open a window that runs a command", WORKS if self.started("window") else FAILS,
                 f"surface {self.surface('window') or '–'}")

        if "new-tab" in named:
            self.new_tab("second", first_id)
            second = self.started("second")
            self.row("open a tab beside a given surface", WORKS if second else FAILS,
                     f"surface {self.surface('second') or '–'}")
            self.beside(first_id)
            if second:
                self.row("the caller's environment reaches the tab",
                         ABSENT if second["env"].get("PROBE_FROM_GHOSTTY") else WORKS,
                         "the tab has Ghostty's own environment, not the caller's")
        else:
            self.row("open a tab beside a given surface", ABSENT, "no new-tab action (Ghostty before 1.4)")

        self.focus(first_id)
        self.close()
        if "new-tab" in named:
            self.ends_at_once()
        self.stale(first_id, "new-tab" in named)
        self.from_the_window()
        self.whole_window()
        self.with_e()

    def beside(self, first_id: str) -> None:
        """A tab for the first window, asked for while the OTHER one is in front.

        «The focused surface» is what Ghostty falls back to, so with the named
        window in front the right answer and the fallback would look the same.
        Which window it came into is told at the end, by ``whole_window``.
        """
        if not self.surface("window"):
            return
        self.activate("present-surface", f"[<uint64 {int(self.surface('window'), 16)}>]")
        self.front = self.until(lambda: self.focused("window"), 4)
        self.new_tab("third", first_id)
        self.started("third")
        time.sleep(QUIET_SECONDS)
        took = self.focused("third")
        self.row("a new tab takes the focus", "yes" if took else "no",
                 "the terminal told the new tab so" if took else "the new tab was not told so")

    def focus(self, first_id: str) -> None:
        # Two questions, because a compositor may allow the one and not the other:
        # mutter (GNOME) selects the tab and leaves its window where it was.
        # ``focus`` as a terminal is told it says «selected in its window» there.
        def ask(labels, among) -> list[str]:
            seen = []
            for label in labels:
                self.activate("present-surface", f"[<uint64 {int(self.surface(label), 16)}>]")
                alone = self.until(lambda: self.focused(label) and not any(
                    self.focused(other) for other in among if other != label), 4)
                seen.append(f"{label}:{'yes' if alone else 'no'}")
            return seen

        def tell(name, seen) -> None:
            self.row(name, WORKS if all(s.endswith("yes") for s in seen) else FAILS, " ".join(seen))

        if not first_id:
            self.row("select a tab by id", ABSENT, "no surface has an id to name")
            return
        if self.surface("second") and self.surface("third"):
            tell("select a tab by id", ask(("first", "second", "third", "first"),
                                           ("first", "second", "third")))
        if self.surface("window"):
            tell("bring another window to the front by id",
                 ask(("window", "first", "window", "first"), ("first", "window")))

    def alive(self, label: str) -> bool:
        start = next((r for r in self.heard(label) if r["event"] == "start"), None)
        if not start:
            return False
        try:
            stat = Path(f"/proc/{start['pid']}/stat").read_text()
        except OSError:
            return False
        return stat[stat.rindex(")") + 2] != "Z"

    def unreachable(self, label: str, others: list[str]) -> bool:
        """Is that surface gone from the terminal, not only its process?

        Nobody inside is left to ask, so it is put to one that remains: naming
        a surface that is still drawn takes the focus from it, naming one that
        is gone does not.
        """
        if not others:
            return False
        self.activate("present-surface", f"[<uint64 {int(self.surface(others[0]), 16)}>]")
        if not self.until(lambda: self.focused(others[0]), 4):
            return False
        self.activate("present-surface", f"[<uint64 {int(self.surface(label), 16)}>]")
        time.sleep(QUIET_SECONDS)
        return self.focused(others[0])

    def ends_at_once(self) -> None:
        """What a person sees of an agent that could not start."""
        self.new_tab("brief", self.surface("first"), linger=False)
        if not self.started("brief"):
            self.row("a command that ends at once", FAILS, "it never started")
            return
        time.sleep(QUIET_SECONDS)
        gone = self.unreachable("brief", ["first"])
        self.row("a command that ends at once", "tab closes" if gone else "tab stays",
                 "nothing is left to read" if gone else "Ghostty keeps it until a key is pressed")

    def whole_window(self) -> None:
        """Close the first window: every tab in it is told, and no other."""
        def told(label):
            return any(r["event"] == "signal" and r["name"] == "SIGHUP" for r in self.heard(label))
        there = [n for n in ("first", "third", "window") if self.alive(n)]
        first = self.windows()[:1]
        if not first or "window" not in there or "third" not in there:
            return
        self.bus(f"{self.path}/window/{first[0]}", "org.gtk.Actions.Activate", "close", "[]", "{}")
        self.until(lambda: told("first") and told("third"))
        time.sleep(QUIET_SECONDS)
        ended = [n for n in there if told(n)]
        right = ended == ["first", "third"]
        self.row("the tab came into the named surface's window",
                 WORKS if right and self.front else FAILS,
                 f"window {first[0]} closed; hung up: {', '.join(ended) or 'none'}; "
                 f"the other window was {'in front' if self.front else 'NOT in front'} when it was asked")

    def close(self) -> None:
        label = next((n for n in ("second", "window") if self.alive(n)), "")
        self.row("close a surface by id", ABSENT,
                 "no application action takes an id and closes")
        if not label:
            return
        others = [n for n in ("first", "window", "third") if n != label and self.alive(n)]
        pid = self.started(label)["pid"]
        windows = self.windows()
        os.kill(pid, signal.SIGTERM)
        self.until(lambda: not self.alive(label))
        time.sleep(QUIET_SECONDS)
        # Before 1.4 no surface has an id to ask about, but there the one that
        # ended was a window's only one, and the window is countable.
        gone = (self.unreachable(label, others) if self.surface(label)
                else len(self.windows()) == len(windows) - 1)
        stay = [n for n in others if self.alive(n)]
        self.row("end its process: its tab closes, no other does",
                 WORKS if gone and stay == others else FAILS,
                 f"{label} gone: {'yes' if gone else 'no'}; still there: {', '.join(stay) or 'none'}")

    def stale(self, first_id: str, tabs: bool) -> None:
        if not tabs:
            return
        nobody = "0x00000000000000ff"
        there = [n for n in ("first", "window", "third") if self.alive(n)]
        answer = self.activate("present-surface", f"[<uint64 {int(nobody, 16)}>]")
        self.row("focus on an id nobody has", "refused in silence",
                 f"rc {answer.returncode}, reply {answer.stdout.strip() or answer.stderr.strip()}")
        answer = self.new_tab("stray", nobody)
        opened = self.started("stray") is not None
        self.row("a tab beside an id nobody has", "OPENS ELSEWHERE" if opened else "refused",
                 f"rc {answer.returncode}; {'a tab came at the focused surface' if opened else 'no tab'}"
                 f"; {len(there)} surfaces were there")

    def from_the_window(self) -> None:
        listed = {}
        for number in self.windows():
            out = self.bus(f"{self.path}/window/{number}", "org.gtk.Actions.List").stdout
            listed[number] = sorted(re.findall(r"'([a-z-]+)'", out))
        some = next(iter(listed.values()), [])
        self.row("a window's own actions on the bus", WORKS if some else ABSENT,
                 ", ".join(some) if some else "no window exports any")

    def with_e(self) -> None:
        """An instance started with -e: is there anybody to ask?"""
        name = self.name + ".apart"
        with (self.scratch / "apart.log").open("wb") as log:
            apart = subprocess.Popen(
                [self.ghostty, f"--class={name}", "--gtk-single-instance=true",
                 "--config-default-files=false", "-e", *self.witness_argv("apart")],
                stdin=subprocess.DEVNULL, stdout=log, stderr=log, cwd=self.scratch)
        try:
            came = self.started("apart")
            answer = self.bus("/org/freedesktop/DBus", "org.freedesktop.DBus.NameHasOwner",
                              name, to="org.freedesktop.DBus")
            held = "true" in answer.stdout
            self.row("ask a Ghostty started with -e", WORKS if held else CLOSED,
                     ("it holds its name" if held else "it holds no name on the bus")
                     + ("" if came else "; its command never started"))
        finally:
            end(apart)

    def stop(self) -> None:
        if self.process is not None:
            end(self.process)


def parent(pid: int) -> int:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        return int(stat[stat.rindex(")") + 2:].split()[1])
    except (OSError, ValueError, IndexError):
        return 0


def end(process: subprocess.Popen) -> None:
    """End the one process we started; an unreaped child's pid cannot be reused."""
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ghostty", default="ghostty", help="the ghostty to run")
    parser.add_argument("--json", type=Path, help="write every row and command here")
    parser.add_argument("--witness", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--no-linger", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.witness:
        return witness(args.witness, not args.no_linger)
    if not sys.platform.startswith("linux"):
        print("this probe drives Ghostty over D-Bus, which it has on Linux only; "
              "nothing was run here", file=sys.stderr)
        return 2
    ghostty = shutil.which(args.ghostty)
    missing = [n for n, p in (("ghostty", ghostty), ("gdbus", shutil.which("gdbus"))) if not p]
    if missing or not os.environ.get("DBUS_SESSION_BUS_ADDRESS") \
            or not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        print("needs ghostty, gdbus, a session bus and a display"
              + (f"; not found: {', '.join(missing)}" if missing else ""), file=sys.stderr)
        return 2
    version = subprocess.run([ghostty, "+version"], capture_output=True, text=True,
                             timeout=CALL_SECONDS).stdout.splitlines()[0]
    display = "Wayland" if os.environ.get("WAYLAND_DISPLAY") else "X11"
    print(f"{version}, {display}, {os.environ.get('XDG_CURRENT_DESKTOP') or 'no desktop named'}")
    with tempfile.TemporaryDirectory(prefix="ghostty-probe-") as folder:
        probe = Probe(ghostty, Path(folder))
        try:
            if not probe.start():
                print("Ghostty did not start its command within 30 s; the end of its log:\n"
                      + probe.log.read_text(errors="replace")[-3000:], file=sys.stderr)
                return 1
            probe.run()
        finally:
            probe.stop()
            if args.json:
                args.json.write_text(json.dumps(
                    {"version": version, "display": display, "rows": probe.rows,
                     "witnesses": {f.stem: probe.heard(f.stem)
                                   for f in sorted(Path(folder).glob("*.jsonl"))},
                     "log": probe.log.read_text(errors="replace")[-8000:],
                     "commands": probe.commands}, indent=1, ensure_ascii=False) + "\n",
                    encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
