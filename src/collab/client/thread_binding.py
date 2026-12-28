"""Thread binding (S2.4): a goal reaches the bound thread or nobody.

A participant's agent runs in one place — a tmux pane, a Codex thread — and a
goal meant for it must never land in whatever happens to be in that place
later. So this machine keeps a BINDING: a random `handle` and a `generation`,
and, privately, the target they stand for and the pins that prove it is still
the same (the pane's process by its start-time Stamp and command; the Codex
thread id).

THE HUB SEES ONLY THE HANDLE AND THE GENERATION. They are published in the
capability document (`binding: {handle, generation}`), and a goal names them as
its target (`thread`, `generation`). Never a pane id, a pid or a thread id:
those name things on this machine and say nothing anybody else needs. ONE
EXCEPTION, and not from here: the target a person bound for remote requests is
told, through the hub, to a member that asks and whom this machine lets start
agents (`remote_targets`), because such a request has to name it.

REVALIDATED AT DELIVERY, NEVER AT QUEUEING. A goal waits; the pane's agent can
be replaced while it does. `revalidate` is asked at the moment of typing, and
anything that does not match — another handle, an older generation, a pane
whose process is not the one bound, a Codex thread that is no longer the one
armed — is `stale_target`, and nothing is typed.

When the target changes (a new pane, a new process in the same pane, another
Codex thread) the generation goes up: a goal addressed to the old generation
is refused, never delivered to the replacement.

WHAT EACH KIND OF THREAD IS, how it is pinned and what says that it was replaced, its
adapter knows (`client/adapters`). Here is what belongs to no CLI: the file, the
handle and its generations, which wake command is ours, and arming it again.

SUPPORTED: `tmux-pane` (any agent in a pane, pinned by process and command)
and `codex-thread`. Everything else — Claude's or Antigravity's own session
addressing, a `listen` stream, an unknown adapter — answers `unsupported`
and says so, until the capability matrix (X0.3), measured on the real CLIs,
says what they can do.
"""
from __future__ import annotations

import ast
import contextlib
import functools
import io
import json
import os
import secrets
import stat
import struct
import threading
import time
import warnings
import zipfile
import zlib
from pathlib import Path
from typing import Any, Iterator

from . import adapters
from .adapters import SUPPORTED, Unsupported
from ..private_dirs import private_open, private_text

_lock = threading.Lock()


def _path(profile: Any) -> Path:
    return Path(profile.dir) / "binding.json"


#: The largest launcher script that is read. The ones pip, uv, Nix and `python -m
#: zipapp` write are under 2 KB; a longer file is somebody's program.
_LAUNCHER_MAX = 16 * 1024
#: An archive larger than this is not opened: a zipapp of collab with everything
#: it depends on is some 20 MB.
_ARCHIVE_MAX = 64 * 1024 * 1024
#: Nor one whose directory is larger than this, or lists more members. The
#: reader makes an object of every member: 400,000 empty ones, in a file of
#: 34 MiB, took 1.3 s and 438 MiB (R7C-14). Collab and its dependencies are
#: under 5,000 files, half a megabyte of directory.
_DIRECTORY_MAX = 2 * 1024 * 1024
_MEMBERS_MAX = 20_000
#: The entry point pyproject.toml names, which every installer starts.
_ENTRY = "collab.cli:main"


def _starts_collab(path: Path) -> bool:
    """Does this file start collab's own command line? Read, never run.

    NEVER RAISES (R8C-7). The file is any file the person armed, its readers
    raise what they like on a strange one – `lzma.LZMAError`, a RecursionError –
    and a goal that arrived meanwhile was lost with the exception. A file that
    cannot be read through is not known to be ours.
    """
    try:
        seen = path.stat()
        # A REGULAR FILE, asked before it is opened: opening a fifo waits for
        # a writer that may never come.
        if not stat.S_ISREG(seen.st_mode):
            return False
        return _read_launcher(str(path), seen.st_mtime_ns, seen.st_size)
    except Exception:                                         # noqa: BLE001
        return False


@functools.lru_cache(maxsize=32)
def _read_launcher(path: str, _mtime: int, size: int) -> bool:
    """Once per version of the file: the binding is decoded on every beat."""
    if size <= _LAUNCHER_MAX and _runs_collab(Path(path).read_bytes()):
        return True
    if size > _ARCHIVE_MAX:
        return False
    # A ZIPAPP (`collab.pyz`), or a Windows launcher, which is a program with
    # one appended: its `__main__.py` starts collab, or – where a packer writes
    # its own there – the packer's own note of the entry point names it. NOT
    # «collab is somewhere inside»: that is any program that ships it (R7C-14).
    try:
        with _Bounded(path) as f:
            if not _small_directory(f, size):
                return False
            with zipfile.ZipFile(f) as z:
                def member(name: str) -> bytes:
                    try:
                        with z.open(name) as inside:
                            return inside.read(_LAUNCHER_MAX + 1)
                    except KeyError:
                        return b""
                if _runs_collab(member("__main__.py")):
                    return True
                for note in ("environment.json", "PEX-INFO"):       # shiv, pex
                    with contextlib.suppress(ValueError, RecursionError):
                        said = json.loads(member(note) or b"null")
                        if isinstance(said, dict) and said.get("entry_point") == _ENTRY:
                            return True
    except (zipfile.BadZipFile, OSError, ValueError, RuntimeError, NotImplementedError, EOFError,
            zlib.error):
        pass
    return False


class _Bounded(io.FileIO):
    """A file that gives no more than the largest directory allowed in one read.
    `zipfile` reads a directory whole, by the size its own search of the file
    arrived at: whatever that search was led to believe, this is the most."""

    def read(self, size: int | None = -1) -> bytes:
        most = _DIRECTORY_MAX + 1
        got = super().read(most if size is None or size < 0 else min(size, most)) or b""
        if len(got) == most:
            raise zipfile.BadZipFile("more in one read than a directory may hold")
        return got


def _small_directory(f: Any, size: int) -> bool:
    """Is this an archive whose directory may be read? From the record at its
    end, found the way `zipfile` finds it, before `zipfile` reads the rest."""
    # The record, the longest comment after it, and the 20 bytes BEFORE it, where
    # the mark of a 64-bit archive is: behind a full comment it lay outside
    # what was read, and 300,000 members were loaded for the one declared.
    f.seek(max(0, size - (1 << 16) - 22 - 20))
    tail = f.read((1 << 16) + 22 + 20)
    f.seek(0)
    at = len(tail) - 22
    if at < 0 or tail[at:at + 4] != b"PK\x05\x06" or tail[-2:] != b"\0\0":
        at = tail.rfind(b"PK\x05\x06")
    if at < 0 or len(tail) < at + 22 or tail[max(0, at - 20):at].startswith(b"PK\x06\x07"):
        return False                        # no archive, or one of the 64-bit kind
    _, _, _, _, members, directory, _, _ = struct.unpack("<4s4H2LH", tail[at:at + 22])
    return members <= _MEMBERS_MAX and directory <= _DIRECTORY_MAX


def _runs_collab(source: bytes) -> bool:
    """Is this Python that CALLS collab's `main` as it is run – at the top level,
    or under an `if` or a `try` there – and not one that only imports it, or has
    the line in a docstring (R7C-14)? Those exit with codes of their own, which
    were read as our adapter's."""
    if len(source) > _LAUNCHER_MAX or b"collab" not in source or b"\0" in source:
        return False
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")         # somebody's «\d» is not ours to say
            tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    run: list[ast.AST] = []                          # what is executed, not what is defined
    left: list[ast.AST] = [tree]
    while left:
        node = left.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        run.append(node)
        left.extend(ast.iter_child_nodes(node))
    mains = set()                                    # the names `main` goes by here
    for node in run:
        if isinstance(node, ast.ImportFrom) and not node.level:
            for name in node.names:
                if (node.module, name.name) == ("collab.cli", "main"):
                    mains.add(name.asname or "main")
                elif (node.module, name.name) == ("collab", "cli"):
                    mains.add(f"{name.asname or 'cli'}.main")
        elif isinstance(node, ast.Import):
            for name in node.names:
                if name.name == "collab.cli":
                    mains.add(f"{name.asname or 'collab.cli'}.main")
    return any(isinstance(node, ast.Call) and _dotted(node.func) in mains for node in run)


def _dotted(node: ast.AST) -> str:
    """`a.b.c` as written, "" for anything else or anything longer. Not
    `ast.unparse`, which recurses: 3 KB of `a.a.a…` was past its depth."""
    names: list[str] = []
    while isinstance(node, ast.Attribute) and len(names) < 4:
        names.append(node.attr)
        node = node.value
    return ".".join([node.id, *reversed(names)]) if isinstance(node, ast.Name) else ""


def ours(command: Any) -> bool:
    """Is this wake command collab's own adapter – `collab wake deliver …` run
    by a collab executable – and not merely shaped like it (F15)?

    The shape alone was trusted: `mytool wake deliver --to tmux …` decoded as a
    bound pane, and its exit codes were read as ours. Only collab's adapter
    says 78 for «nothing was sent» and 75 for «not now»; any other program's
    78 is whatever that program means by it.

    BY WHAT IT RUNS WHERE THE NAME DOES NOT SAY (R6-18). What is stored is the
    executable resolved, and an install may keep it under another name – the
    `collab-2.3` a `collab` link points at, a Nix wrapper's `.collab-wrapped`,
    a `collab.pyz` – and by name alone those agents could bind no thread and
    were given no goals. So any other file is read for the call that starts
    collab. The usual names are still taken as they are: they may be gone from
    disk half way through an update, and an agent must not lose its thread to
    that.
    """
    if not isinstance(command, list) or len(command) < 4 or command[1:4] != ["wake", "deliver", "--to"]:
        return False
    # What `collab wake set` writes as {collab}: this executable, resolved –
    # the entry point (`collab`, `collab.exe`), or the package's `__main__.py`
    # when it was run as `python -m collab`.
    exe = Path(str(command[0]))
    return (exe.name in ("collab", "collab.exe")
            or (exe.name == "__main__.py" and exe.parent.name == "collab")
            or _starts_collab(exe))


def decode(command: Any) -> dict[str, Any]:
    """The target a wake command addresses, or `Unsupported` saying why.

    The same shapes `remote_delivery.destination` decodes — the session
    adapters `collab wake set` writes — without its installed-executable
    check, which belongs to delivery: a binding only describes.
    """
    if not isinstance(command, list) or len(command) < 7 or command[1:4] != ["wake", "deliver", "--to"] \
            or not ours(command):
        raise Unsupported("no session adapter is armed for this agent: `collab wake set --agent "
                          "tmux` (or codex) binds it")
    return adapters.read(command[4], command[5:])


def _pins(target: dict[str, Any]) -> dict[str, Any]:
    """What proves later that the target is still the same one."""
    return adapters.of(target).pins(target)


def load(profile: Any) -> dict[str, Any] | None:
    try:
        data = json.loads(_path(profile).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("handle"), str) \
            or type(data.get("generation")) is not int or not isinstance(data.get("target"), dict):
        return None
    return data


def stamp_of(directory: Path | str, pane: str, pid: Any) -> str:
    """The start and boot on record of the process that a wake was armed on, "" where there is none for just this pane and
    number: a binding that cannot be read, one from before stamps were kept, or one of another arming. RAISES NOTHING, and
    says nothing of it: an old record must not stop a wake, which is then compared by its number alone, as it was."""
    from types import SimpleNamespace
    bound = load(SimpleNamespace(dir=directory))
    target = bound["target"] if bound else {}
    known = target.get("adapter") == "tmux-pane" and target.get("pane") == pane and str(target.get("pid")) == str(pid)
    return target["stamp"] if known and isinstance(target.get("stamp"), str) else ""


def _save(profile: Any, data: dict[str, Any]) -> None:
    from ..atomic import discard, scratch
    path = _path(profile)
    tmp = scratch(path)
    try:
        private_text(tmp, json.dumps(data), encoding="utf-8")
        tmp.replace(path)
    finally:
        discard(tmp)


@contextlib.contextmanager
def _alone(profile: Any) -> Iterator[None]:
    """Nobody else binds this participant meanwhile, in this process or another: the listener binds at each look, and
    `collab start` when it arms the wake again. At a FIRST binding each made a handle of its own, and the hub was told
    one that was not the one kept: every goal sent to it would have been refused as another thread's."""
    with _lock, private_open(_path(profile).with_name("binding.lock"), "a") as lock:
        with contextlib.suppress(ImportError, OSError):
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)                # let go of when the file is closed, or its holder dies
        yield


def _same(a: dict[str, Any], b: dict[str, Any]) -> bool:
    keys = ("adapter", "pane", "pid", "command", "stamp", "thread")
    return all(a.get(k) == b.get(k) for k in keys)


def bind(profile: Any, command: Any) -> dict[str, Any]:
    """The binding for the thread `command` addresses: the same handle and
    generation while the target is the same, the next generation once it is
    not. Raises `Unsupported`."""
    target = _pins(decode(command))
    with _alone(profile):
        current = load(profile)
        if current is not None and _same(current["target"], target):
            return current
        if exited := adapters.of(target).exited(target):
            # A WAKE ARMED ON A DEAD PROCESS IS NOT A NEW THREAD (review B).
            # The Stamp of a pid that has exited reads differently from the
            # one recorded while it ran, so this used to mint generation 2
            # still naming the dead pid — a generation that points at nobody,
            # to which every goal was then refused. Nothing new is bound until
            # the wake is armed on a live process (`rearm_if_replaced`).
            if current is not None:
                return current
            raise Unsupported(exited)
        data = {"handle": current["handle"] if current else "th_" + secrets.token_hex(12),
                "generation": (current["generation"] + 1) if current else 1,
                "target": target, "bound_at": time.time()}
        _save(profile, data)
        return data


def _alive(target: dict[str, Any]) -> bool:
    return adapters.generic.alive(target)


#: The agent CLIs a wake may be RE-ARMED on without a person saying so.
#: An allowlist, not «anything that is not a shell» (F1): the denylist let a
#: `collab start` typed at a bare shell arm the wake on that shell – the next
#: notice is then run by it as a command – and a foreground `collab start`
#: arm it on collab's own python, which types nobody. `collab wake set` is
#: asked by a person who can read what it printed; this is not.
AGENT_CLIS = frozenset({"claude", "codex", "agy", "gemini", "opencode", "cursor-agent"})

#: Runtimes an agent CLI may be launched under (`node …/codex.js`). The
#: process is then named after the runtime, so the script it runs is read.
_SCRIPT_HOSTS = frozenset({"node", "nodejs", "bun", "deno"})

#: How far up the walk goes before it gives up. A pane's tree is a handful
#: deep (shell, agent, the agent's tool shell, collab); 64 is generous and
#: still stops on a /proc that loops.
_WALK_LIMIT = 64


def _process(pid: int) -> tuple[int, str, list[str]] | None:
    """(parent pid, comm, argv) for `pid`, or None once it has gone. `process_reads.Unread` where it is there and does not say."""
    from .. import process_reads
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        comm = stat[stat.index("(") + 1:stat.rindex(")")]
        parent = int(stat.rsplit(")", 1)[1].split()[1])
        argv = process_reads.words(pid)
    except (OSError, ValueError, IndexError):
        return None
    return parent, comm, argv


def _agent_name(comm: str, argv: list[str]) -> str:
    """The agent CLI this process is, or "" for anything else – a shell, an
    interpreter running collab, an editor, a runtime running some other script."""
    first = os.path.basename(argv[0]) if argv else ""
    for name in (comm, first):
        if name in AGENT_CLIS:
            return name
    if first in _SCRIPT_HOSTS or comm in _SCRIPT_HOSTS:
        script = next((a for a in argv[1:] if not a.startswith("-")), "")
        stem = os.path.basename(script).split(".", 1)[0]
        if stem in AGENT_CLIS:
            return stem
        if "claude-code" in Path(script).parts or "@anthropic-ai/claude-code" in script:
            return "claude"
    return ""


def _agent_above(pane_pid: int, start: int | None = None) -> tuple[str, int, str, list[str]]:
    """Walk from this process up to the pane's: the nearest agent CLI on the
    way, as (verdict, pid, name tmux shows for it, names passed).

    verdict is "agent"; "no_agent" (the walk reached the pane's process through
    nothing but shells, interpreters and the like – `collab start` typed at a
    bare shell); "not_inside" (it ended without meeting the pane: a stranger);
    or "unseen" (it could not be made, so none of the three is known).
    """
    here = os.getpid() if start is None else start
    passed: list[str] = []
    found: tuple[int, str] | None = None
    from ..process_reads import Unread
    for _ in range(_WALK_LIMIT):
        try:
            seen = _process(here)
        except Unread:
            return "unseen", 0, "", passed
        if seen is None:
            return "unseen" if _running(here) else _outside(pane_pid), 0, "", passed
        parent, comm, argv = seen
        if found is None:
            if _agent_name(comm, argv):
                # `comm` is returned, and the caller requires BOTH that it equals
                # what tmux shows in front and that what tmux shows is itself an
                # agent's name. Neither check alone is enough, and they are not the
                # same field: tmux (3.4, Linux) shows basename(argv[0]) of the
                # pane's foreground process-group leader, not comm. Taking argv[0]
                # here was the second fault in this function: a shebang script
                # named `claude` has comm «claude» and argv[0] «bash», so it was
                # recognised as the agent and then matched against a pane showing
                # «bash» – and the pane's own interactive shell was armed.
                #
                # Nearest first, but never past the pane: the walk goes on, and an
                # agent ABOVE the pane's process (the terminal's own launcher) is
                # not in it.
                found = here, comm
            else:
                passed.append(comm)
        if here == pane_pid:
            return ("agent", *found, passed) if found else ("no_agent", 0, "", passed)
        if parent <= 1:
            return _outside(pane_pid), 0, "", passed
        here = parent
    return _outside(pane_pid), 0, "", passed


def _running(pid: int) -> bool:
    """Is there such a process, whether or not /proc shows it to us?"""
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True                         # somebody else's, and there
    except (OSError, OverflowError):
        return False
    return True


def _outside(pane_pid: int) -> str:
    """The walk ended and did not meet the pane. That says «not in it» only
    where the pane's process can be seen from here: tmux has just named it, so
    one that cannot be is in another namespace (a sandboxed tool shell) or
    behind a restricted /proc, and where this runs is not known."""
    from ..process_reads import Unread
    try:
        return "not_inside" if _process(pane_pid) is not None else "unseen"
    except Unread:
        return "unseen"


def rearm_if_replaced(profile: Any, *, pane: str | None = None, runner=None,
                      start: int | None = None) -> str:
    """An agent replaced in its own pane re-arms the wake on itself.

    Review A: the pane's process was replaced (tmux respawn-pane, the same
    environment, so the same participant), and the new agent's `collab start`
    left the wake on `--expect-pid <old pid>`: every later wake was refused by
    the pid guard, and nothing could be typed to the new agent at all.

    WARRANTED when the armed wake is a tmux pane and either its process has
    exited, or it is armed on something that is not an agent CLI (a shell, an
    interpreter – what the first version of this function could leave behind,
    F1). DONE only when the caller is in that pane (`$TMUX_PANE`), and the
    walk from the caller up to the pane's process meets an agent CLI
    (`AGENT_CLIS`) which is what the pane shows in front – so the wake is
    armed on an agent that its own delivery check will find there. A
    `collab start` typed at a bare shell, in the foreground or in the
    background, meets only the shell and python: nothing is armed, and why is
    said – at EVERY start, each being somebody who may not have heard it: it
    was said once a profile, and the next agent in that pane started, was told
    nothing and got no goals (r4 B3). The binding moves to a NEW generation: a
    goal addressed to the replaced agent stays refused. Returns the sentence
    to say, or "".
    """
    from .. import wake
    from .daemon_files import DaemonPaths
    root = DaemonPaths(profile.dir).root
    config = wake.read_config(root)
    try:
        armed = decode(list(config.command))
    except Unsupported:
        return ""
    if armed["adapter"] != "tmux-pane":
        return ""
    gone = not _alive(_pins(armed))
    here = pane if pane is not None else os.environ.get("TMUX_PANE", "")
    if not gone and here and here == armed["pane"]:
        # SOMEBODY STARTS HERE, and that is news though the wake stays as it is: an agent typed at this shell's prompt a second time is reached by the same
        # command, and it rested on for the failures of the one that had quit (`wake.armed_now`).
        wake.armed_now(root)
    # A live wake armed on an agent's name is left alone – and so is one armed
    # on a runtime (`node`): `collab wake set` arms a node-hosted agent that
    # way on purpose, and it is not this function's to second-guess.
    if not gone and (armed["command"] in AGENT_CLIS or armed["command"] in _SCRIPT_HOSTS):
        return ""
    if not here or here != armed["pane"]:
        return ""
    pid, _mode, what = wake.pane_identity(here, runner)
    if not pid or not str(pid).isdigit() or not what:
        return ""
    verdict, agent, shown, passed = _agent_above(int(pid), start)
    was = (f"the agent in pane {here} has exited (process {armed['pid']})" if gone else
           f"the wake in pane {here} is armed on {armed['command']}, which is not an agent")
    if verdict == "unseen":
        # NOT «not inside that pane» (r4 B3): said by an agent that was in it,
        # behind a /proc that hides other people's processes, it sent whoever
        # read it to look at the wrong thing.
        # Nor «the agent has exited»: its process may only be hidden too.
        return (f"the wake in pane {here} is armed on process {armed['pid']}, and the processes "
                "between here and that pane cannot be read (a sandbox, or a /proc that is missing "
                "or restricted): whether an agent is there is not known, so the wake was NOT "
                "re-armed. `collab wake set --agent tmux` in that pane arms it")
    if verdict == "not_inside":
        return (f"{was}; this is not running inside that pane's process, so the wake was left "
                "as it is")
    if verdict == "no_agent":
        return (f"{was}, and nothing between here and the pane is an agent CLI "
                f"({' → '.join(reversed(passed))}): the wake was NOT re-armed. "
                "Run `collab start` from the agent in that pane, or "
                "`collab wake set --agent tmux` there")
    # TWO CASES, and the difference is what pins the agent.
    #
    # The agent IS the pane's process (`tmux respawn-pane … codex`, or a
    # terminal that starts the agent directly): the wake is armed on that pid,
    # and the pid dies with the agent – nothing started in that pane afterwards
    # can match it. So the name tmux shows need not be an agent's: an agent
    # installed as an interpreter script (`#!/usr/bin/python3`, `#!…/node`)
    # shows as its interpreter, and that is how most of them are installed.
    # Requiring an agent's name here too – the first form of this fix – left
    # exactly those agents unarmed, and the whole-loop acceptance case, whose
    # stand-in is such a script, said so.
    #
    # The agent is a CHILD of the pane's process (started from the pane's
    # shell, directly or through a wrapper): the pid armed is the SHELL's, it
    # outlives the agent, and the name in front is then the only thing that
    # tells the agent from the prompt it leaves behind. That name must be the
    # agent's own, in both readings – the walk's and tmux's.
    direct = agent == int(pid)
    if not direct and shown != what:
        return (f"{was}; the agent here ({shown}, process {agent}) is not what "
                f"the pane shows in front ({what}), so a wake armed on it would "
                "be refused: the wake was NOT re-armed")
    if not direct and what not in AGENT_CLIS:
        # THE NAME DELIVERY WILL CHECK MUST ITSELF BE AN AGENT'S. The wake is
        # armed on the pane's process and the name in front of it, and from
        # then on anything in that pane with that name is typed into. A shell's
        # name is the pane's own prompt once the agent exits (the wrapper-
        # script case: goals were typed into bash); a runtime's name (`node`)
        # is also a REPL or a server started there afterwards. `collab wake
        # set`, run by a person looking at the pane, can still arm those.
        return (f"{was}; what the pane shows in front ({what}) is a shell or a "
                "runtime, not an agent CLI by name, so the wake was NOT "
                "re-armed on it. `collab wake set --agent tmux` in that pane "
                "arms it deliberately")
    if int(pid) == armed["pid"] and what == armed["command"]:
        return ""
    command = wake.recipe("tmux").command(target=here, pid=str(pid), running=what,
                                          collab=str(config.command[0]))
    wake.write_config(root, wake.WakeConfig(**{**config.to_dict(), "command": command}))
    from ..attention import answered, told
    answered(root, told(root))                  # the notice before was typed to the agent that is gone: waiting for ITS `recv`, this one was rung for by none
    bound = bind_from_wake(profile)
    return (f"{was}: the wake now reaches {what} (process {pid}), thread generation "
            f"{bound['generation']}; goals addressed to the replaced one are refused")


def what_waits(profile: Any, *, pane: str | None = None) -> str:
    """For an agent that starts in the pane its wake types into: how many messages wait unread, or "". It may have seen no notice of them, since the agent
    before it was rung for them and never read. IT IS ONLY SAID: nothing is written, marked or rung for here. A ring that a start made owed was tried,
    and three ways were found in which an agent then heard later or less than without it. An inbox that cannot be read within a second says nothing."""
    import contextlib
    import sqlite3
    import time
    from .. import wake
    from ..atomic import to_read
    from .daemon_figures import _epoch
    from .daemon_files import DaemonPaths
    from .inbox import _not_mine
    try:
        armed = decode(list(wake.read_config(DaemonPaths(profile.dir).root).command))
    except Unsupported:
        return ""
    here = pane if pane is not None else os.environ.get("TMUX_PANE", "")
    if armed["adapter"] != "tmux-pane" or not here or here != armed["pane"]:
        return ""
    others, args = _not_mine(getattr(profile, "name", None), getattr(profile, "participant_id", None))
    kinds = ",".join("?" for _ in wake.WAKE_KINDS)
    count, oldest = 0, None
    with contextlib.suppress(OSError, sqlite3.Error), contextlib.closing(
            sqlite3.connect(to_read(profile.dir / "inbox.db"), uri=True, timeout=1)) as db:
        count, oldest = db.execute(f"SELECT COUNT(*), MIN(ts) FROM inbox WHERE read=0 AND kind IN ({kinds}){others}", (*wake.WAKE_KINDS, *args)).fetchone()
    if not count:
        return ""
    at = _epoch(oldest)
    today = at is not None and time.localtime(at)[:3] == time.localtime()[:3]
    since = "" if at is None else ", the oldest since " + time.strftime("%H:%M" if today else "%Y-%m-%d %H:%M", time.localtime(at))
    return f"{count} message{' waits' if count == 1 else 's wait'} unread{since}: read with `collab recv`"


def bind_from_wake(profile: Any) -> dict[str, Any]:
    """Bind from the wake this participant has armed."""
    from .. import wake
    from .daemon_files import DaemonPaths
    return bind(profile, list(wake.read_config(DaemonPaths(profile.dir).root).command))


def public(binding: dict[str, Any] | None) -> dict[str, Any] | None:
    """All the hub is ever told: the handle and the generation."""
    if not binding:
        return None
    return {"handle": binding["handle"], "generation": binding["generation"]}


def revalidate(profile: Any, handle: str, generation: int) -> tuple[str, str]:
    """At the moment of delivery: ("ok", "") or ("stale_target" | "unsupported", why).

    Never at queueing. A goal names a handle and a generation; it is
    delivered only if this machine's binding is that handle at that
    generation AND the target it stands for is still the one bound.
    """
    current = load(profile)
    if current is None:
        return "stale_target", "this agent has no bound thread"
    if handle != current["handle"]:
        return "stale_target", "the goal names another thread"
    if generation != current["generation"]:
        return "stale_target", (f"the goal is for generation {generation}; the thread bound now "
                                f"is generation {current['generation']}")
    target = current["target"]
    if target.get("adapter") not in SUPPORTED:
        return "unsupported", f"a {target.get('adapter')} thread cannot take goals yet"
    try:
        armed = decode(_wake_command(profile))
    except Unsupported as exc:
        return "stale_target", f"the wake that addressed the thread is gone ({exc})"
    if any(armed.get(k) != target.get(k) for k in ("adapter", "pane", "pid", "command", "thread")):
        return "stale_target", "the wake now addresses another thread"
    if replaced := adapters.of(target).replaced(target):
        return "stale_target", replaced
    return "ok", ""


def _wake_command(profile: Any) -> list[str]:
    from .. import wake
    from .daemon_files import DaemonPaths
    return list(wake.read_config(DaemonPaths(profile.dir).root).command)


__all__ = ["SUPPORTED", "Unsupported", "bind", "bind_from_wake", "decode", "load", "public",
           "rearm_if_replaced", "revalidate", "what_waits"]
