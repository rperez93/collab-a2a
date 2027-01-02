"""Dashboard panels that are scripts of the person's own, or of their agent's making.

A SCRIPT IS A FILE IN `panels/` BESIDE config.json, and nowhere else: not in a repository, not in a session's
folder, never something a participant sent. It runs as the owner. So what is checked is whose file it is and that
nobody else could have written it (`find`), and it does not run because it is there: only once its panel is placed
in the layout, or called by its name.

WHAT IT GETS: the session as `collab dashboard --json` says it, on standard input, from what the dashboard holds
already. No token, and of the environment a short list (`PASSED`). THAT IS NO SANDBOX: it runs as you, and can read
what you can.

WHAT IT GIVES IS SHOWN AND NOTHING ELSE. Plain lines with a few marks, or JSON; every control character is written
out as its code point, as in a peer's text, and so is what it wrote to standard error. Never typed into a pane, never
made an operation. It is started in a session of its own, with no controlling terminal: so it does not write on the screen
past that BY ACCIDENT. One that means to can open the terminal by its name, like any program of yours.

IT IS NAMED BY COLLAB: a heading always begins with `my:` and its file's name. A title of its own stood in the same rule
and colours as Collab's panels, and «NEEDS YOU» read as Collab asking.

THE BOUNDS (`Runner`, `run`), and what each is for:

    SECONDS     a script that hangs
    MAX_OUTPUT  one that floods, both pipes together; the group is ended by KILL at once
    MAX_INPUT   one that never reads: written beside the reading, under the same seconds
    MAX_MEMORY  one that grows, itself or in what it starts: what they really hold, looked at while it runs (`Memory`)
    CPU_LEFT    one whose dashboard was killed, and what it started: the system ends it, since nobody else is there to
    LEAVES      the same, at once and for the script itself: Linux ends it with the thread that started it
    REST        one that spins: never sooner again than ten times what the last run took
    ONE AT A TIME, on a thread that lives while a panel is on screen; the screen waits for none

THE FIGURES ARE PROPOSED (2026-12-24): chosen by reading, and not yet set against a measurement of real panels.

A RUN THAT FAILED says so in the panel's heading and leaves the last good output under it. NOT COVERED: a child that
begins a session of its own is not in the group, and is ended only where the run is cut for its memory; one that grows by
gigabytes a second is past MAX_MEMORY by what it took between two looks; and with the dashboard killed nobody looks, so what the
script had started goes on, whatever it holds, until it ends or has used its CPU_LEFT.
"""
from __future__ import annotations

import contextlib
import functools
import json
import math
import os
import re
import selectors
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

PREFIX = "my:"
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")

SECONDS = 5.0
MAX_OUTPUT = 64 * 1024
MAX_INPUT = 256 * 1024
#: What a script and its children may hold in memory together. CHOSEN, NOT MEASURED. What was measured beside it (2026-12-24)
#: is the address space that ordinary ones need: python and git 64 MiB, python with eight threads 128. NOT `RLIMIT_AS`: one `fetch` in node wants 16 GiB of
#: ADDRESSES, of which it touches little, so a limit that lets it run stops nothing, and one that stops something has node die
#: by a signal, with a dump of its memory, at every run.
MAX_MEMORY = 512 * 1024 * 1024
#: Between two looks at it. Without /proc each look is a program (`ps`), so there are fewer.
MEMORY_EVERY, MEMORY_EVERY_PS = 0.05, 0.5
#: And how often the whole group is looked for in /proc, which reads one line of every process there is.
GROUP_EVERY = 0.5
#: Seconds of a core that each process of a script may use, held by the system (`ulimit -t`): a dashboard that is killed
#: ends nothing, and `while True` then held a core until somebody found it. Chosen, not measured, and far over SECONDS: one
#: with eight threads uses forty in five. At the hard limit the system sends KILL, which dumps nothing.
CPU_LEFT = 60
#: How long the pipes of a script that has ended may stay open: a child of its own that left the group holds them.
DRAIN = 0.5
EVERY, EVERY_MIN, EVERY_MAX = 30.0, 5.0, 3600.0
REST = 10.0
#: Failures in a row before the wait is doubled, and where that ends.
PATIENCE, LONGEST = 3, 300.0
MAX_PLACED = 6

ITEMS, ROWS, COLUMNS, CELL, LINE = 200, 200, 12, 200, 2000
TONES = ("good", "bad", "warn", "dim", "accent", "bold")
_MARK = re.compile(r"\[(good|bad|warn|dim|accent|bold|title|/)\]")

#: Text and its tone, side by side on one row.
Segments = list[tuple[str, str]]


class PanelError(ValueError):
    """Why a script is not run, or its output not drawn, in words for a panel."""


def is_script(name: str) -> bool:
    return isinstance(name, str) and name.startswith(PREFIX) and NAME.fullmatch(name[len(PREFIX):]) is not None


def owned(path: Path, what: str) -> os.stat_result:
    """Its stat, if it is this user's and nobody else may write to it."""
    found = path.stat()
    if found.st_uid != os.getuid():
        raise PanelError(f"{what} is not yours")
    if found.st_mode & 0o022:
        raise PanelError(f"others may write to {what}: chmod go-w {path}")
    return found


#: What of this user's environment a script is given, by name or by the beginning of one. A LIST OF WHAT GOES, not of what
#: stays behind: without the names of agents and sessions there were still their tokens, `GH_TOKEN` and the keys of a cloud.
#: `PYTHONPATH`: where Collab itself may have been found.
PASSED = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "TZ", "TERM", "COLORTERM", "TMPDIR", "PYTHONPATH", "VIRTUAL_ENV",
          "COLLAB_CONFIG", "COLLAB_STATE_DIR", "COLLAB_PEERS_DIR")
PASSED_PREFIXES = ("LC_", "XDG_")

#: How a Python script is started, a `.py` and one whose first line names a Python. ITS FOLDER IS TAKEN OFF `sys.path`, where Python puts it first: a `json.py` beside a script was what
#: `import json` ran, placed or not and whoever may write to it; and a panel called `collab` broke the helper for all the
#: others. By hand and not by PYTHONSAFEPATH, which Python has from 3.11 on, and which goes on to EVERYTHING that the script
#: starts: `python3 ~/tools/report.py` no longer found the module beside it, as a panel and nowhere else. `os` is loaded before
#: this begins.
_START = ("import os, sys\n"
          "path = sys.argv[1]\n"
          "mine = {os.path.realpath(p) for p in (os.getcwd(), os.path.dirname(path))}\n"
          "sys.path[:] = [p for p in sys.path if os.path.realpath(p or '.') not in mine]\n"
          "sys.argv[:] = [path]\n"
          "import runpy\n"
          "runpy.run_path(path, run_name='__main__')\n")


def folder(kind: str = "panels") -> Path:
    from ..config import global_config_path
    return global_config_path().parent / kind


def names(kind: str = "panels") -> list[str]:
    """What could be a panel by its file's name, once each; whether it may run is `find`'s to say."""
    try:
        found = {p.name.split(".")[0] for p in folder(kind).iterdir() if not p.name.startswith(".") and not p.name.endswith("~")
                 and p.is_file()}
    except OSError:
        return []
    return sorted(n for n in found if NAME.fullmatch(n))


def find(name: str, kind: str = "panels") -> Path:
    """The file of that name, checked. Raises PanelError with the reason and, where there is one, the way out."""
    if NAME.fullmatch(name) is None:
        raise PanelError("a name is of a-z, 0-9, _ and -, at most 32")
    where = folder(kind)
    if not where.is_absolute():
        raise PanelError("COLLAB_CONFIG is a relative path: which folder this is would hang on where one stands")
    try:
        there = [p for p in where.iterdir() if p.name.split(".")[0] == name and not p.name.endswith("~")]
    except OSError:
        there = []
    if not there:
        raise PanelError(f"no file for it in {where}")
    if len(there) > 1:
        raise PanelError("two files have its name: " + ", ".join(sorted(p.name for p in there)))
    try:
        root, path = where.resolve(strict=True), there[0].resolve(strict=True)
        if not path.is_relative_to(root):
            raise PanelError(f"{there[0].name} is a link that leads out of {where}")
        for parent in (root, *(p for p in path.parents if p != root and p.is_relative_to(root))):
            owned(parent, "its folder")
        if not stat.S_ISREG(owned(path, there[0].name).st_mode):
            raise PanelError(f"{there[0].name} is no regular file")
    except OSError as exc:
        raise PanelError(f"it cannot be read ({type(exc).__name__})") from exc
    return path


def _first_line(path: Path) -> str:
    with contextlib.suppress(OSError), path.open("rb") as fh:
        line = fh.readline(256).decode("utf-8", "replace").strip()
        return line[2:].strip() if line.startswith("#!") else ""
    return ""


def _python(first: str) -> list[str] | None:
    """The Python that this first line names, with its options; None for anything else."""
    words = first.split()
    by_env = words[:1] if words and Path(words[0]).name == "env" else []
    rest = words[len(by_env):]
    if by_env and rest[:1] == ["-S"]:
        rest = rest[1:]
    return [*by_env, *rest] if rest and re.fullmatch(r"python[\d.]*", Path(rest[0]).name) else None


def command(path: Path) -> list[str]:
    """A `.py` by the Python that Collab runs on, or `from collab.panels import …` would find no Collab where it was
    installed by itself; anything else by its own first line."""
    if path.suffix == ".py":
        return [sys.executable, "-c", _START, str(path)]
    if not os.access(path, os.X_OK):
        raise PanelError(f"{path.name} cannot be executed: chmod u+x {path}")
    if (python := _python(_first_line(path))) is not None:
        return [*python, "-c", _START, str(path)]
    return [str(path)]


def _looked_in(path: str) -> str:
    """`PYTHONPATH` without what is the panels' folder: an entry that is empty or relative means the folder one stands in, and a
    `sitecustomize.py` there ran before `_START` could say no. `export PYTHONPATH=$PYTHONPATH:/x` makes an empty one."""
    here = os.path.realpath(folder())
    return os.pathsep.join(p for p in path.split(os.pathsep) if os.path.isabs(p) and os.path.realpath(p) != here)


def environment(profile: Any, name: str, width: int, height: int) -> dict[str, str]:
    """The short list, and what the script is for. WHERE THE SESSION IS goes too (COLLAB_HOME), or no `collab … --json`
    that a script calls would find it; and one that calls `collab send` speaks as this participant."""
    kept = {k: v for k, v in os.environ.items() if k in PASSED or k.startswith(PASSED_PREFIXES)}
    if looked := _looked_in(kept.pop("PYTHONPATH", "")):
        kept["PYTHONPATH"] = looked
    return {**kept, "COLLAB_PANEL": name, "COLLAB_PANEL_WIDTH": str(max(width, 1)), "COLLAB_PANEL_HEIGHT": str(max(height, 1)),
            "COLLAB_SESSION": str(getattr(profile, "session_id", "") or ""), "COLLAB_HOME": str(getattr(profile, "home", "") or "")}


# --- one run ----------------------------------------------------------------------------------

@dataclass(frozen=True)
class Ran:
    out: str = ""
    why: str = ""                       # "" where it ended by itself with 0
    seconds: float = 0.0


#: The runs in hand in this process, for `end_all`.
_RUNNING: set[subprocess.Popen] = set()


def end_all() -> None:
    """End the group of every run in hand. FOR A SIGNAL'S HANDLER: takes no lock, waits for nothing."""
    for proc in tuple(_RUNNING):
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)


def end_with_this_process() -> None:
    """A closed terminal (HUP) and TERM end this process where it stands, and no `finally` runs: the script, in a session of
    its own, heard of neither. Then the signal does what it would have done. Only where nobody else handles it."""
    def gone(number: int, _frame: Any) -> None:
        end_all()
        signal.signal(number, signal.SIG_DFL)
        os.kill(os.getpid(), number)
    if threading.current_thread() is threading.main_thread():
        for one in (signal.SIGHUP, signal.SIGTERM):
            if signal.getsignal(one) is signal.SIG_DFL:
                signal.signal(one, gone)


def _end(proc: subprocess.Popen) -> None:
    if proc.returncode is None:                             # once it is reaped, its number may be somebody else's
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()


class Memory:
    """What a script and everything it started hold, in bytes, as it runs.

    BY DESCENT, AND REMEMBERED: a child whose parent has ended belongs to nobody's descent any more, and goes on growing.
    One that is seen once is asked for by its number and its start time from then on. One whose parent ended BETWEEN TWO
    LOOKS was never seen: twice a second the group itself is looked for. Without /proc only the group is, by `ps`.

    What two of them share is counted for each, as `ps` counts it."""

    def __init__(self, pid: int) -> None:
        from ..resources import Sampler
        self.pid, self._known, self._group_at = pid, {pid: ""}, time.monotonic() + GROUP_EVERY
        self._proc = Sampler(max_processes=64) if Path("/proc/self/stat").exists() else None
        self.every = MEMORY_EVERY if self._proc is not None else MEMORY_EVERY_PS

    def held(self) -> int:
        if self._proc is None:
            return self._by_group()
        look, total = self._proc, 0
        look.reads_left, look.bytes_left, look.deadline = 1024, 2_000_000, None
        if time.monotonic() >= self._group_at:
            self._find_the_group()
            self._group_at = time.monotonic() + GROUP_EVERY
        waiting, seen = list(self._known), set()
        while waiting and len(seen) < 64:
            pid = waiting.pop()
            if pid in seen:
                continue
            seen.add(pid)
            found = look.process(pid)
            if found is None or self._known.get(pid) not in ("", None, found.started):
                self._known.pop(pid, None)                  # ended, and the number may be somebody else's
                continue
            self._known[pid] = found.started
            total += found.rss_bytes
            waiting += look.children(pid)[0]
        return total

    def end_those_that_left(self) -> None:
        """KILL for what was counted and is not in the group. A child with a session of its own was counted, the heading said that
        the run was cut for its memory, and the child grew on; the next run started another.

        BY A HANDLE and never by the number alone: it is opened, then asked for its start, and only then signalled, so that a
        number that came round again is nobody we end. Where there is no such handle nobody is ended."""
        if self._proc is None or not hasattr(os, "pidfd_open"):
            return
        self._proc.reads_left, self._proc.bytes_left = 1024, 2_000_000
        for pid, started in self._known.items():
            if not started or pid == self.pid:
                continue
            with contextlib.suppress(OSError):
                handle = os.pidfd_open(pid)
                try:
                    now = self._proc.process(pid)
                    if now is not None and now.started == started and os.getpgid(pid) != self.pid:
                        signal.pidfd_send_signal(handle, signal.SIGKILL)
                finally:
                    os.close(handle)

    def _find_the_group(self) -> None:
        with contextlib.suppress(OSError), os.scandir("/proc") as entries:
            for entry in entries:
                if entry.name.isdigit() and int(entry.name) not in self._known:
                    with contextlib.suppress(OSError, ValueError, IndexError):      # it ended meanwhile
                        fields = Path(entry.path, "stat").read_text().rsplit(")", 1)[1].split()
                        if int(fields[2]) == self.pid:
                            self._known[int(entry.name)] = fields[19]

    def _by_group(self) -> int:
        from .. import process_reads
        try:
            rows = process_reads.ps("-axo", "pgid=,rss=", within=1.0, most=1024 * 1024).stdout
        except (OSError, process_reads.Unread):
            return 0                                        # not known is not over: the seconds still hold
        return sum(int(parts[1]) * 1024 for row in rows.splitlines()
                   if len(parts := row.split()) == 2 and parts[0] == str(self.pid) and parts[1].isdigit())


@functools.lru_cache(maxsize=1)
def _leaves() -> str:
    """What has the system end the script when the thread that started it is gone, for the shell that starts it; "" where there
    is nothing. ASKED ONCE, since not every `setpriv` can: one that refused would have run no panel at all."""
    program = shutil.which("setpriv")
    if sys.platform != "linux" or program is None:
        return ""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        if subprocess.run([program, "--pdeathsig", "KILL", "true"], stdin=subprocess.DEVNULL, capture_output=True, timeout=2.0).returncode == 0:
            return f"{shlex.quote(program)} --pdeathsig KILL "
    return ""


def execute(argv: list[str], data: bytes, *, env: Mapping[str, str], cwd: Path, seconds: float = SECONDS,
            cancel: threading.Event | None = None) -> Ran:
    """Run it, bounded. Never raises for what the script does."""
    began = time.monotonic()
    try:
        # `start_new_session` is setsid: no controlling terminal, and a group of its own to end. The shell sets the one
        # limit and becomes the script: same number, same group. `_leaves`: a dashboard ended by KILL ends nothing itself,
        # and a script that waited, or grew, stayed for good. Tied to THIS THREAD, which waits here until the script has ended.
        proc = subprocess.Popen(["/bin/sh", "-c", f'ulimit -t {CPU_LEFT} 2>/dev/null; exec {_leaves()}"$@"', "collab-panel", *argv], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True, env=dict(env), cwd=str(cwd))
    except OSError as exc:
        return Ran(why=f"it did not start ({exc.strerror or type(exc).__name__})")
    _RUNNING.add(proc)
    out, err, total, sent, why = bytearray(), bytearray(), 0, 0, ""
    until, ended = began + seconds, None
    memory = Memory(proc.pid)
    look_at = began + memory.every
    try:
        with selectors.DefaultSelector() as pipes:
            for pipe, keep in ((proc.stdout, out), (proc.stderr, err)):
                os.set_blocking(pipe.fileno(), False)
                pipes.register(pipe, selectors.EVENT_READ, keep)
            os.set_blocking(proc.stdin.fileno(), False)
            pipes.register(proc.stdin, selectors.EVENT_WRITE)
            while True:
                now = time.monotonic()
                if cancel is not None and cancel.is_set():
                    why = "ended with the dashboard"
                elif now >= until:
                    why = f"cut at {seconds:g} s"
                elif total > MAX_OUTPUT:
                    why = f"cut at {MAX_OUTPUT // 1024} KiB of output"
                elif ended is None and now >= look_at:
                    if memory.held() > MAX_MEMORY:
                        why = f"cut at {MAX_MEMORY // 1024 ** 2} MiB of memory"
                        memory.end_those_that_left()
                    look_at = time.monotonic() + memory.every
                if why:
                    break
                if ended is None and proc.poll() is not None:
                    ended = now
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.killpg(proc.pid, signal.SIGKILL)         # what it left behind in its group
                reading = [k for k in pipes.get_map().values() if k.events & selectors.EVENT_READ]
                if ended is not None and (not reading or now - ended > DRAIN):
                    break
                if not pipes.get_map():
                    time.sleep(0.01)                                # it closed everything, and runs on
                    continue
                for key, _ in pipes.select(0.05):
                    if key.fileobj is proc.stdin:
                        try:
                            sent += os.write(key.fd, data[sent:sent + 65536]) if sent < len(data) else 0
                        except BlockingIOError:
                            continue
                        except OSError:
                            sent = len(data)                        # it does not read, which is its right
                        if sent >= len(data):
                            pipes.unregister(proc.stdin)
                            proc.stdin.close()
                        continue
                    try:
                        block = os.read(key.fd, 65536)
                    except BlockingIOError:
                        continue
                    if not block:
                        pipes.unregister(key.fileobj)
                        continue
                    total += len(block)
                    key.data.extend(block[:MAX_OUTPUT])
    finally:
        _end(proc)
        _RUNNING.discard(proc)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            with contextlib.suppress(OSError):
                pipe.close()
    if not why and proc.returncode:
        said = bytes(err[-2000:]).decode("utf-8", "replace").strip().splitlines()
        why = (f"exit {proc.returncode}" if proc.returncode > 0 else f"ended by signal {-proc.returncode}") \
            + (f": {said[-1][:200]}" if said else "")
    return Ran(bytes(out).decode("utf-8", "replace"), why, time.monotonic() - began)


# --- what it printed -----------------------------------------------------------------------------

@dataclass(frozen=True)
class Drawing:
    """A panel's output, checked and cleaned; laid out at whatever width it is drawn."""

    title: str = ""
    items: tuple[tuple[Any, ...], ...] = ()
    every: float = EVERY

    def lines(self, width: int, height: int) -> list[Segments]:
        out: list[Segments] = []
        for kind, *what in self.items:
            if len(out) >= height:
                break
            if kind == "line":
                out.append(what[0])
            elif kind == "rule":
                out.append([("─" * max(width, 0), "dim")])
            elif kind == "gauge":
                out.append(_gauge(*what, width))
            else:
                out += _table(*what, width)
        return [_cut(line, width) for line in out[:max(height, 0)]]


def _clean(text: Any, limit: int = LINE) -> str:
    from ..terminal_text import display_line
    return display_line(str(text)[:limit].expandtabs(4))


def _cut(line: Segments, width: int) -> Segments:
    from ..columns import clip, width as columns
    out, left = [], width
    for text, tone in line:
        if left <= 0:
            break
        text = clip(text, left)
        left -= columns(text)
        out.append((text, tone))
    return out


def _gauge(label: str, value: float, top: float, tone: str, width: int) -> Segments:
    share = min(max(value / top, 0.0), 1.0)
    said = f" {share * 100:.0f}%"
    room = max(min(width - len(label) - len(said) - 1, 30), 0)
    full = round(room * share)
    return [(f"{label} ", "text"), ("█" * full, tone or "accent"), ("░" * (room - full), "dim"), (said, "text")]


def _table(head: list[str], rows: list[list[str]], width: int) -> list[Segments]:
    from ..columns import clip, width as columns
    count = max([len(head), *(len(r) for r in rows)], default=0)
    full = [[*r, *[""] * (count - len(r))] for r in ([head] if any(head) else []) + rows]
    if not count or not full:                               # no headings and, on a quiet day, no rows
        return []
    wide = [max(columns(r[i]) for r in full) for i in range(count)]
    while sum(wide) + 2 * (count - 1) > width and max(wide) > 1:
        wide[wide.index(max(wide))] -= 1

    def said(row: list[str]) -> str:
        cells = [clip(cell, wide[i]) for i, cell in enumerate(row)]
        return "  ".join(cell + " " * (wide[i] - columns(cell)) for i, cell in enumerate(cells)).rstrip()
    return [[(said(row), "bold" if i == 0 and any(head) else "text")] for i, row in enumerate(full)]


def _marked(text: str) -> Segments:
    """A plain line with its marks. ONLY THE SEVEN WORDS ARE MARKS; any other bracket is text."""
    out: Segments = []
    tone, at = "text", 0
    for mark in _MARK.finditer(text):
        if text[at:mark.start()]:
            out.append((_clean(text[at:mark.start()]), tone))
        word, at = mark.group(1), mark.end()
        tone = "text" if word == "/" else "bold" if word == "title" else word
    if text[at:]:
        out.append((_clean(text[at:]), tone))
    return out


def _number(value: Any) -> float | None:
    try:
        return float(value) if type(value) in (int, float) and math.isfinite(value) else None
    except OverflowError:                                   # a whole number of four hundred digits
        return None


def read(out: str) -> Drawing:
    """What a script printed: JSON that says `collab_panel`, else plain lines."""
    if out.lstrip()[:1] == "{" and '"collab_panel"' in out[:4096]:
        try:
            said = json.loads(out)
        except (ValueError, RecursionError) as exc:
            raise PanelError(f"its JSON cannot be read ({exc})"[:200]) from exc
        return _structured(said)
    lines = out.splitlines()
    title = ""
    if lines and lines[0].startswith("[title]"):
        title = "".join(text for text, _ in _marked(lines.pop(0)))
    return Drawing(title, tuple(("line", _marked(text[:LINE])) for text in lines[:ITEMS]))


def _structured(said: Any) -> Drawing:
    if not isinstance(said, dict) or said.get("collab_panel") != 1 or type(said["collab_panel"]) is not int:
        raise PanelError("collab_panel: only version 1 is understood")
    body, every = said.get("body", []), said.get("every")
    if not isinstance(body, list):
        raise PanelError("body: must be a list")
    items: list[tuple[Any, ...]] = []
    for at, one in enumerate(body[:ITEMS]):
        where = f"body[{at}]"
        if not isinstance(one, dict):
            raise PanelError(f"{where}: must be an object")
        tone = one.get("tone") or "text"
        if tone != "text" and tone not in TONES:
            raise PanelError(f"{where}: a tone is one of {', '.join(TONES)}")
        if "text" in one:
            items += [("line", [(_clean(text), tone)]) for text in str(one["text"])[:LINE].split("\n")]
        elif one.get("rule") is True:
            items.append(("rule",))
        elif isinstance(gauge := one.get("gauge"), dict):
            value, top = _number(gauge.get("value")), _number(gauge.get("max", 100))
            if value is None or top is None or top <= 0:
                raise PanelError(f"{where}: a gauge needs a number for `value`, and one over 0 for `max`")
            colour = gauge.get("tone") or ""
            if colour and colour not in TONES:
                raise PanelError(f"{where}: a tone is one of {', '.join(TONES)}")
            items.append(("gauge", _clean(gauge.get("label", ""), CELL), value, top, colour))
        elif isinstance(table := one.get("table"), dict):
            head, rows = table.get("columns", []), table.get("rows", [])
            if not isinstance(head, list) or not isinstance(rows, list) or not all(isinstance(r, list) for r in rows[:ROWS]):
                raise PanelError(f"{where}: a table has `columns`, a list, and `rows`, a list of lists")
            items.append(("table", [_clean(c, CELL) for c in head[:COLUMNS]],
                          [[_clean("" if c is None else c, CELL) for c in r[:COLUMNS]] for r in rows[:ROWS]]))
        else:
            raise PanelError(f"{where}: one of text, table, gauge or rule")
    asked = _number(every)
    return Drawing(_clean(said.get("title") or "", CELL), tuple(items[:ITEMS]),
                   EVERY if asked is None else min(max(asked, EVERY_MIN), EVERY_MAX))


def draw(name: str, profile: Any, data: bytes, width: int, height: int, *, cancel: threading.Event | None = None,
         seconds: float = SECONDS) -> tuple[Drawing | None, str, float]:
    """One run of a panel: what it drew, or None and why not, and the seconds it took."""
    try:
        path = find(name)
        ran = execute(command(path), data, env=environment(profile, name, width, height), cwd=folder().resolve(),
                      seconds=seconds, cancel=cancel)
        # CLEANED HERE, whatever it is made of: what a script wrote to standard error stood on the screen as it came, and
        # one NUL in it ended the dashboard, again at each start.
        if ran.why:
            return None, _clean(ran.why, 300), ran.seconds
        return read(ran.out), "", ran.seconds
    except PanelError as exc:
        return None, _clean(exc, 300), 0.0


# --- on the dashboard -------------------------------------------------------------------------------

@dataclass
class Shown:
    size: tuple[int, int]
    drawing: Drawing | None = None
    why: str = ""                       # why the last run gave nothing; the drawing is then an older one
    good_at: float = 0.0                # when `drawing` was made, on the clock on the wall; NOT when the last run was
    due: float = 0.0
    failures: int = 0
    times: int = field(default=0)
    asked: bool = False                 # `r` was pressed, and no run has begun since


class Runner:
    """The panels that are on screen now, run in turn on one thread. The viewer calls `show`, `again` and `stop`, and
    draws what is there; it waits for nothing."""

    def __init__(self, profile: Any, data: Callable[[], bytes], *, clock: Callable[[], float] = time.monotonic,
                 seconds: float = SECONDS) -> None:
        self.profile, self._data, self._clock, self._seconds = profile, data, clock, seconds
        self._panels: dict[str, Shown] = {}
        self._wanted: tuple[str, ...] = ()
        self._changed, self._cancel, self._lock = threading.Event(), threading.Event(), threading.Lock()
        self._thread: threading.Thread | None = None
        self._resting = False
        #: Moves whenever something here would be drawn otherwise.
        self.revision = 0

    def show(self, placed: Mapping[str, tuple[int, int]]) -> None:
        """What is on screen and how large. A panel that comes back is due at once, unless it ran a moment ago."""
        with self._lock:
            chosen = tuple(placed)[:MAX_PLACED]
            for name in chosen:
                kept = self._panels.get(name)
                if kept is None:
                    self._panels[name] = Shown(placed[name])
                elif kept.size != placed[name]:
                    kept.size = placed[name]
            moved, self._wanted = chosen != self._wanted, chosen
            if self._cancel.is_set() or not chosen:
                return
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._go, daemon=True, name="collab-panels")
                self._thread.start()
        if moved:
            self._changed.set()

    def rest(self, yes: bool) -> None:
        """Start no script again while nobody is there to read it (`looked_at`); what has come due meanwhile runs when somebody is.

        Said by the viewer's loop and not by `show`: that is reached only when a frame is laid out anew, and the frame of a dashboard
        that somebody comes back to may be the one it had."""
        if yes != self._resting:
            self._resting = yes
            self._changed.set()

    def again(self, name: str) -> bool:
        """Run it as soon as the one that runs is over. False where it is not on screen."""
        with self._lock:
            if name not in self._wanted:
                return False
            self._panels[name].due, self._panels[name].asked = 0.0, True
        self._changed.set()
        return True

    def stop(self) -> None:
        """End the run in hand and start no other."""
        self._cancel.set()
        self._changed.set()
        if (thread := self._thread) is not None and thread is not threading.current_thread():
            thread.join(1.0)

    def lines(self, name: str, width: int, height: int) -> list[Segments]:
        with self._lock:
            kept = self._panels.get(name)
            if kept is None:
                return [_cut([(f"not run: at most {MAX_PLACED} panels of your own at once", "warn")], width)] if name not in self._wanted else []
            drawing, why = kept.drawing, kept.why
        if drawing is None:
            return [_cut([(why or "running for the first time …", "warn" if why else "dim")], width)]
        try:
            return drawing.lines(width, height) or [_cut([("nothing to show", "dim")], width)]
        except Exception as exc:                              # noqa: BLE001 – ON THE SCREEN'S OWN THREAD, where nothing else would take it
            return [_cut([(f"its output cannot be drawn ({type(exc).__name__})", "warn")], width)]

    def heading(self, name: str) -> str:
        """Its name, that what stands there is old and why, and only then the script's own title: a heading is cut at the
        panel's width, and behind a long title a failure was not seen at all."""
        with self._lock:
            kept = self._panels.get(name)
            if kept is None or kept.drawing is None:
                return name
            made = time.localtime(kept.good_at)
            # WITH ITS DAY WHERE THAT IS NOT TODAY: yesterday's «from 14:31» read as an hour ago.
            when = time.strftime("%H:%M" if made[:3] == time.localtime()[:3] else "%Y-%m-%d %H:%M", made)
            old = f"old, from {when} · {_clean(kept.why, 120)}" if kept.why else ""
            return " · ".join(part for part in (name, old, kept.drawing.title) if part)

    # -- on the thread -------------------------------------------------------------------

    def _next(self) -> tuple[str | None, float]:
        with self._lock:
            now = self._clock()
            # RESTING, ONE THAT NEVER RAN STILL RUNS ONCE: placed by an agent for a person who is away, it stood there as
            # «running for the first time …» until they came.
            waiting = sorted((self._panels[n].due, i, n) for i, n in enumerate(self._wanted) if not (self._resting and self._panels[n].times))
        if not waiting:
            return None, 3600.0
        due, _, name = waiting[0]
        return (name, 0.0) if due <= now else (None, due - now)

    def _go(self) -> None:
        while not self._cancel.is_set():
            self._changed.clear()
            name, wait = self._next()
            if name is None:
                self._changed.wait(wait)
                continue
            self._one(name)

    def _one(self, name: str) -> None:
        kept = self._panels[name]
        with self._lock:
            kept.asked = False
        width, height = kept.size
        try:
            data = self._data()
        except Exception as exc:                              # noqa: BLE001 – the viewer's own reading
            drawing, why, took = None, f"the session's data could not be read ({type(exc).__name__})", 0.0
        else:
            try:
                drawing, why, took = draw(name[len(PREFIX):], self.profile, data, width, height, cancel=self._cancel, seconds=self._seconds)
            except Exception as exc:                          # noqa: BLE001 – it ended the one thread of all the panels, and nothing said so
                drawing, why, took = None, f"it could not be run or read ({type(exc).__name__})", 0.0
        if self._cancel.is_set():
            return
        with self._lock:
            same = kept.drawing == drawing and kept.why == why and bool(kept.times)
            kept.times += 1
            if drawing is not None:
                kept.drawing, kept.why, kept.failures, kept.good_at = drawing, "", 0, time.time()
            else:
                kept.why, kept.failures = why, kept.failures + 1
            every = kept.drawing.every if kept.drawing is not None else EVERY
            if kept.failures >= PATIENCE:
                every = max(every, min(every * 2 ** (kept.failures - PATIENCE + 1), LONGEST))
            # ASKED FOR WHILE IT RAN, IT RUNS AGAIN: this line wrote over what `again` had set, and an `r` pressed
            # during a run was lost until the panel's own time came round, a minute later (2026-12-27).
            kept.due = 0.0 if kept.asked else self._clock() + max(every, REST * took)
            if not same:
                self.revision += 1


__all__ = ["Drawing", "MAX_INPUT", "Memory", "MAX_PLACED", "PREFIX", "PanelError", "Runner", "draw", "end_all", "end_with_this_process", "execute", "find", "folder", "is_script",
           "names", "owned", "read"]
