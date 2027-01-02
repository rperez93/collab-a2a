"""WHO WOULD READ WHAT IS TYPED INTO A PANE, by facts about its processes and its terminal, and never by what it shows.

For both who type: a person's words from the dashboard, and a listener's own lines. It types nothing and decides nothing.

AN AGENT'S NAME SOMEWHERE IN FRONT IS NOT ENOUGH. Two cases had one there, and the words went elsewhere:

* An editor opened from the agent's prompt. Both are in the terminal's foreground group, and the editor reads: the words were
  commands to it, on an open file.
* An agent's program that reads no keys (`codex exec …`, `claude -p …`): the line and its Enter waited in the terminal, and the
  shell ran them when it ended.

So `other` is a program that is no agent and HAS THE TERMINAL FOR ITS OWN: as its input, and as its output or its errors. By its
name, or as `/dev/tty`, which is what an editor has that a wrapper started with `</dev/tty`. And A PAGER AT THE END OF A PIPE
(`… | less`) has a pipe for its input and reads its keys elsewhere: known by its name, and only with the terminal as its output. A
tool that an agent runs has pipes or nothing there, and an MCP server's errors may go to the terminal, so those alone are no sign. Not one that the agent was started FROM (a shell's script, a launcher), which only
waits for it. And `line_mode` is the terminal's own word that whoever is in front takes whole lines and not keys, which every
agent's full screen turns off. IT IS A PROXY: a program may well read whole lines. `LINE_READERS` do, and for them it says nothing.

`unseen` IS ONE OF ANOTHER USER'S, which does not say what it has: `sudo`, and whatever runs under it. NEVER `other`. It counted as
having the keys, and an MCP server started as `sudo docker run -i …` is in front for as long as its agent lives, with pipes and nothing
else: every draft for that agent needed overruling, and the listener's lines were «not now» for good, so it was never woken again. A
person's words are kept from it only where the terminal takes whole lines, as at a password. The listener's wait there too, for the
line mode alone: neither ever goes by `unseen` itself.
WHAT THAT LETS THROUGH: a program under `sudo` that takes keys (`sudo vim`, opened from the agent) looks the same as that server, and is
typed into.

NOTHING HERE FIRES because an agent is busy, asks something or has a draft. What it cannot know is None. Between this look and the
keys somebody can still open an editor; nothing outside the terminal can close that gap."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

#: One look at a terminal's processes.
SECONDS = 2.0

#: Where a process does not say what its input is (no /proc): the ones an agent opens for a person, by name. Not complete.
_OPENED = frozenset({"vi", "vim", "nvim", "view", "nano", "pico", "emacs", "emacsclient", "micro", "hx", "helix", "kak", "joe", "ed", "ne", "mcedit",
                     "less", "more", "most", "man", "fzf", "top", "htop", "tig", "lazygit", "ssh", "sudo", "su"})


#: Of those, what stands at the end of a pipe and reads its keys from the terminal all the same.
_PAGERS = frozenset({"less", "more", "most", "vim", "nvim", "view"})
#: One that is run for what it writes to its output, and so draws on its errors: `file=$(ls | fzf)`.
_PICKERS = frozenset({"fzf"})

#: Agents that read lines and have no full screen: between two prompts their terminal takes whole lines, and what is typed is
#: read at the next. Refused there, they would be refused FOR BEING BUSY. BY WHAT IS KNOWN OF IT AND NOT MEASURED: goose is not
#: installed where this was written. What it costs: `goose run …`, which reads no keys, leaves the words to the shell.
LINE_READERS = frozenset({"goose"})


@dataclass(frozen=True)
class Program:
    pid: int
    name: str


@dataclass(frozen=True)
class Front:
    agents: tuple[Program, ...] = ()    # those in front, not stopped
    other: Program | None = None        # one that is no agent and has the terminal for its own
    shell: Program | None = None        # where neither: the shell that would run a line
    line_mode: bool | None = None       # None: the terminal did not say
    unseen: Program | None = None       # another user's, which does not say whether it has the terminal


def is_agent(args: str) -> str:
    """The agent's program this command line starts, "" for none. By the one reading there is (`owner.program_in`)."""
    from ..owner import program_in
    from ..team_settings import DEFAULT_PROGRAMS
    name = program_in(args.split())
    return name if name in DEFAULT_PROGRAMS.values() else ""


def look(tty: str) -> Front | None:
    """What is in front in this terminal now; None where that cannot be told. `process_reads.Unread` where one that is there does
    not say what it is: that one may be the editor, and whoever would type has to know the difference."""
    if re.fullmatch(r"/dev/(?:pts/[0-9]+|tty[A-Za-z0-9]+)", tty or "") is None:
        return None
    rows = _processes(tty)
    if not rows:
        return None
    parents = {pid: parent for pid, parent, _, _ in rows}
    front = [(pid, args) for pid, _, stat, args in rows if "+" in stat and not {"T", "Z"} & set(stat)]
    if not any("+" in stat for _, _, stat, _ in rows):
        return None
    agents = tuple(Program(pid, name) for pid, args in front if (name := is_agent(args)))
    started_from = {up for agent in agents for up in _above(agent.pid, parents)}
    from ..wake import SHELLS
    others = [Program(pid, _name(args)) for pid, args in front if not is_agent(args) and pid not in started_from]
    shells = [one for one in others if one.name in SHELLS] if not agents else []
    said = [(one, _has_the_terminal(one, tty)) for one in others if one not in shells]
    has_it, unseen = ([one for one, has in said if has is wanted] for wanted in (True, None))
    # The last that was started is the one on top: a shell in an editor's window, and what runs in that.
    return Front(agents, *(some[-1] if some else None for some in (has_it, shells)), _line_mode(tty), unseen[-1] if unseen else None)


def _device(terminal: int) -> int:
    """The seventh field of `stat` as a device's number. The kernel puts the upper bits of the minor above the major: /dev/pts/256
    and later are lost without them."""
    number = terminal & 0xFFFFFFFF
    return os.makedev(number >> 8 & 0xFFF, number & 0xFF | number >> 12 & 0xFFF00) if number else -1


def _on_terminal(tty: str) -> list[tuple[int, int, str, str]]:
    """The processes of this terminal: number, parent, state with a «+» in front, command line, as `ps -t` says them.

    BY THEIR `stat` FIRST, and only those of this terminal are asked for more. `ps -t` reads the command line of every process on the
    machine before it leaves out the others (traced on 2026-12-27, procps 4.0.4: 120 command lines and 120 environments for a terminal
    with one process): one that stood in the kernel, in no terminal at all, held it up. This look takes 3.4 ms among 195 processes and
    `ps -t` 9.5 ms."""
    from .. import process_reads
    device, found = os.stat(tty).st_rdev, []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            raw = Path(f"/proc/{entry}/stat").read_text(errors="replace")
            state, parent, group, _, terminal, front = raw.rpartition(")")[2].split()[:6]
            if _device(int(terminal)) != device:
                continue
            # ONLY THOSE IN FRONT ARE ASKED FOR THEIR WORDS. One behind has the terminal for nothing, and one behind that did not
            # answer held up every wake for as long as it stood.
            args = group == front and " ".join(" ".join(process_reads.words(int(entry))).split()) or f"[{raw[raw.index('(') + 1:raw.rindex(')')]}]"
        except (OSError, ValueError):
            continue                                        # it ended meanwhile
        found.append((int(entry), int(parent), state + ("+" if group == front else ""), args))
    return found


def _processes(tty: str) -> list[tuple[int, int, str, str]]:
    from .. import process_reads
    if Path("/proc/self/stat").exists():
        try:
            return _on_terminal(tty)
        except OSError:
            return []
    try:
        # `-ww`, as `owner` asks: with COLUMNS=80 in the environment `ps` cuts the command line there. An agent that a runner
        # starts from a long path (`/…/bin/python /…/codex exec …`) was no agent then, and the line went to the shell behind it.
        done = process_reads.ps("-ww", "-t", tty.removeprefix("/dev/"), "-o", "pid=", "-o", "ppid=", "-o", "stat=", "-o", "args=", within=SECONDS, most=256 * 1024)
        rows = [line.split(None, 3) for line in done.stdout.splitlines() if line.strip()]
        return [(int(r[0]), int(r[1]), r[2], r[3]) for r in rows if len(r) == 4] if not done.returncode and all(len(r) >= 3 for r in rows) else []
    except (OSError, ValueError):
        return []


def _name(args: str) -> str:
    return Path(args.split()[0]).name.lstrip("-") or "?"


def _above(pid: int, parents: dict[int, int]) -> set[int]:
    found: set[int] = set()
    while (pid := parents.get(pid, 0)) and pid not in found:
        found.add(pid)
    return found


def _has_the_terminal(one: Program, tty: str) -> bool | None:
    """None for another user's: its files are not ours to read."""
    if not Path("/proc/self/fd").is_dir():
        return one.name in _OPENED

    def at(number: int) -> bool:
        # `/dev/tty` is each process's own terminal, and this one is in the list of `tty`'s.
        return os.readlink(f"/proc/{one.pid}/fd/{number}") in (tty, "/dev/tty")
    try:
        if at(0):
            return at(1) or at(2)
        return one.name in _PAGERS and at(1) or one.name in _PICKERS and at(2)
    except PermissionError:
        return None
    except OSError:
        return False                                        # it has ended, or closed its own


def _line_mode(tty: str) -> bool | None:
    try:
        import termios
        file = os.open(tty, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    except (ImportError, OSError):
        return None
    try:
        return bool(termios.tcgetattr(file)[3] & termios.ICANON)
    except (termios.error, OSError):
        return None
    finally:
        os.close(file)


def reads_no_keys(front: Front) -> bool | None:
    """Would a line wait in the terminal for whoever comes after the agent in front? None: the terminal does not say. For both who
    type: a person can overrule it, and a line of the listener's can wait."""
    if not front.agents or front.agents[0].name in LINE_READERS:
        return False
    return front.line_mode


__all__ = ["Front", "LINE_READERS", "Program", "is_agent", "look", "reads_no_keys"]
