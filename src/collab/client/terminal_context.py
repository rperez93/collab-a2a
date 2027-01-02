"""Which terminal is this caller in, and may Collab drive it?

The launcher must answer one question before it opens anything: is there a
terminal here that Collab can prove belongs to the caller, and which backend
drives it? Getting that wrong is not cosmetic. A guessed tmux pane opens agent
windows in somebody else's session; a stale ``TERM_PROGRAM`` forwarded over SSH
would drive the laptop's terminal from a remote shell. So this module turns the
signals into one of a few decisions (plan section 3, «Terminal detection») and
says why in words a person can read.

Public surface
--------------

``decide(override=None, *, env=None, platform=None, detect_tmux=None,
verify_tmux=None, ghostty_above=None) -> TerminalContext``
    The decision. Every probe is injectable so the table can be tested
    without a terminal, a tmux server or ``/proc``. In production all of them
    default to the real probes.

``TerminalContext``
    Frozen result: ``backend`` (``tmux``, ``ghostty`` or ``none``),
    ``decision`` (which row of the table applied), ``reason``, ``automation``,
    ``stop``, and for tmux the verified ``socket`` and ``pane``.

``verify_tmux_pane(target, ...) -> tuple[bool, str]``
    The default tmux verifier: the server answers, the pane exists, and the
    pane is the caller's (same tty, or the pane's process is an ancestor).

``OVERRIDES`` – the values ``--terminal`` accepts.

The decision table
------------------

===================================  ===============  ==========================
signals                              decision         result
===================================  ===============  ==========================
tmux pane verified                   ``tmux``         drive that socket and pane
``TERM_PROGRAM=ghostty``, macOS      ``ghostty-macos``  Ghostty, no automation yet
``TERM_PROGRAM=ghostty``, Linux      ``ghostty-linux``  Ghostty, in place
tmux inside Ghostty                  ``tmux``         tmux wins: it holds the caller
over SSH                             ``remote``       never the local terminal
``TMUX`` set, pane not proven        ``conflict``     STOP – never guess
nothing                              ``unknown``      in place
``--terminal none``                  ``override-none``  in place, as asked
``--terminal`` not provable          ``override-refused``  STOP, with the reason
===================================  ===============  ==========================

``stop`` is a field of its own because a conflict reported as «backend none»
reads exactly like «unknown, so in place», and a launcher would carry on. A
caller that sees ``stop`` must ask the person, not fall back.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
from typing import Callable, Mapping

from .tmux_context import Target

#: What ``--terminal`` accepts. ``auto`` is the absence of an override.
OVERRIDES = ("tmux", "none")
BACKENDS = ("tmux", "ghostty", "none")

#: The rows of the table, by name. Tests and the launcher's log key on these.
DECISIONS = ("tmux", "ghostty-macos", "ghostty-linux", "remote", "conflict",
             "unknown", "override-none", "override-refused")

#: Any one of these means the caller's shell is on the far end of an SSH
#: connection. ``SSH_TTY`` alone is absent for a non-interactive command, and
#: ``SSH_CONNECTION`` alone is absent under some daemons that rewrite the
#: environment, so any of the three is enough.
SSH_VARIABLES = ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")

# Verification talks to a tmux server that may be wedged or hostile. The same
# bounds the panel launch has used since 2.x (watch.open_tmux_pane): two
# seconds and 64 KiB for the whole exchange, plus a per-row cap so one absurd
# line cannot be mistaken for a pane record.
TMUX_SECONDS = 2.0
TMUX_MAX_OUTPUT = 64 * 1024
TMUX_MAX_LINE = 4096
#: How far up the process tree an ancestry proof may walk. Twelve is the same
#: hop limit tmux_context uses: a pane shell, an agent CLI, its tool shell and a
#: few wrappers fit with room to spare, and a cycle or a deep tree cannot spin.
MAX_ANCESTOR_HOPS = 12
ANCESTRY_SECONDS = 1.0


@dataclass(frozen=True)
class TerminalContext:
    """One decision about the caller's terminal.

    ``automation`` means a backend may open, focus and close windows here.
    ``stop`` means signals conflict or an override cannot be honoured: the
    launcher must stop and show ``reason`` instead of choosing for the person.
    """

    backend: str
    decision: str
    reason: str
    automation: bool = False
    stop: bool = False
    socket: str | None = None
    pane: str | None = None
    #: The tmux session that pane is in (`tmux_backend.PLACE`), out of the answer that proved it.
    place: dict | None = field(default=None, compare=False)

    @property
    def in_place(self) -> bool:
        """Nothing will be opened; the dashboard runs in this terminal."""
        return not self.automation and not self.stop

    def to_dict(self) -> dict:
        """Plain JSON, for the CLI to hand its verdict to the detached station.

        The station has no terminal of its own, so it cannot decide; it can
        only carry out what the foreground caller proved.
        """
        return {"backend": self.backend, "decision": self.decision, "reason": self.reason,
                "automation": self.automation, "stop": self.stop,
                "socket": self.socket, "pane": self.pane, **({"place": self.place} if self.place else {})}

    @classmethod
    def from_dict(cls, data: Mapping) -> "TerminalContext":
        """Rebuild a context; unknown keys are dropped, malformed values refused.

        Refused rather than repaired: a context read back as «tmux, automation»
        with a missing pane would hand the backend nothing to anchor to, and a
        junk ``stop`` read as False would turn a conflict into a launch.
        """
        if not isinstance(data, Mapping):
            raise ValueError("a terminal context must be a JSON object")
        backend, decision = data.get("backend"), data.get("decision")
        reason = data.get("reason")
        automation, stop = data.get("automation", False), data.get("stop", False)
        socket, pane = data.get("socket"), data.get("pane")
        if backend not in BACKENDS or decision not in DECISIONS:
            raise ValueError(f"unknown terminal backend or decision: {backend!r}, {decision!r}")
        if not isinstance(reason, str) or not isinstance(automation, bool) or not isinstance(stop, bool):
            raise ValueError("a terminal context needs a reason string and boolean flags")
        for value in (socket, pane):
            if value is not None and not isinstance(value, str):
                raise ValueError("socket and pane must be strings or null")
        if backend == "tmux" and automation:
            if not socket or not os.path.isabs(socket) or not re.fullmatch(r"%[0-9]+", pane or ""):
                raise ValueError("a tmux context needs an absolute socket and a pane id")
        if stop and automation:
            raise ValueError("a context cannot both stop and automate")
        from .tmux_backend import place_of
        return cls(backend, decision, reason, automation=automation, stop=stop,
                   socket=socket, pane=pane, place=place_of(data.get("place")))


def _ssh(env: Mapping[str, str]) -> bool:
    return any((env.get(name) or "").strip() for name in SSH_VARIABLES)


def _ghostty_named(env: Mapping[str, str]) -> bool:
    return (env.get("TERM_PROGRAM") or "").strip().lower() == "ghostty"


def _platform_kind(platform: str) -> str:
    if platform == "darwin":
        return "macos"
    if platform.startswith("linux"):
        return "linux"
    return "other"


def _stop(decision: str, reason: str) -> TerminalContext:
    return TerminalContext("none", decision, reason, automation=False, stop=True)


def _tmux(env, detect_tmux, verify_tmux, *, why: str):
    """Return a verified tmux context, a conflict, or None for «no tmux here».

    ``TMUX`` in the environment is a claim, not a proof. tmux_context.detect
    returns the inherited TMUX/TMUX_PANE pair without asking the server, so a
    shell that outlived its server, or a variable exported into an unrelated
    terminal, would read as verified. Every candidate pane therefore goes to
    the verifier, and a claim that the server does not confirm is a conflict:
    the person is evidently in some tmux, and choosing for them is how agent
    windows end up in another session.
    """
    claimed = bool((env.get("TMUX") or "").strip())
    target = detect_tmux()
    if target is None or not target.socket or not target.pane:
        if claimed:
            return _stop("conflict", "TMUX is set but this terminal's pane could not be found "
                                     "on its server; refusing to guess which pane is yours")
        return None
    ok, detail, *place = verify_tmux(target)
    if not ok:
        source = "TMUX names" if claimed else "the tty scan found"
        return _stop("conflict", f"{source} pane {target.pane} on {target.socket}, but {detail}; "
                                 "refusing to guess which pane is yours")
    return TerminalContext("tmux", "tmux", f"tmux pane {target.pane} on {target.socket} "
                                           f"verified ({detail}){why}",
                           automation=True, socket=target.socket, pane=target.pane,
                           place=place[0] if place else None)


def _ghostty(env, platform, ghostty_above):
    """Ghostty, when the variable is backed by a Ghostty process above us.

    Neither row claims automation. A backend for Linux was built and is held
    back: a new tab takes the keyboard, and a key or a paste could reach an
    agent (docs/watch-panel.md, «What Ghostty allows»). macOS is not built. So
    the honest answer is «Ghostty, in place», with attach instructions.
    """
    if not _ghostty_named(env):
        return None
    kind = _platform_kind(platform)
    if kind == "other":
        return None
    proven = ghostty_above()
    if proven is not True:
        why = ("no Ghostty process is above the caller" if proven is False
               else "the process tree could not be read to confirm it")
        return TerminalContext("none", "unknown",
                               f"TERM_PROGRAM says ghostty but {why}; staying in place")
    if kind == "macos":
        return TerminalContext("ghostty", "ghostty-macos",
                               "Ghostty on macOS; no window operation is verified yet, "
                               "so the dashboard stays in place")
    return TerminalContext("ghostty", "ghostty-linux",
                           "Ghostty on Linux has no automation; the dashboard stays in place "
                           "and agents are attached by hand")


def decide(override: str | None = None, *,
           env: Mapping[str, str] | None = None,
           platform: str | None = None,
           detect_tmux: Callable[[], Target | None] | None = None,
           verify_tmux: Callable[[Target], tuple[bool, str]] | None = None,
           ghostty_above: Callable[[], bool | None] | None = None) -> TerminalContext:
    """Apply the decision table to this caller.

    ``override`` is the ``--terminal`` value (``tmux``, ``none``,
    or None/``auto`` for no override). An override chooses among backends the
    checks can prove; it never replaces the proof. Inject ``env``,
    ``platform`` and the three probes to test without a terminal.
    """
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    detect_tmux = detect_tmux or _default_detect
    verify_tmux = verify_tmux or verify_tmux_pane
    ghostty_above = ghostty_above or _default_ghostty_above
    override = (override or "").strip().lower() or None
    if override == "auto":
        override = None
    remote = _ssh(env)

    if override is not None and override not in OVERRIDES:
        return _stop("override-refused", f"unknown terminal {override!r}; "
                                         f"choose one of {', '.join(OVERRIDES)}")
    if override == "none":
        # Doing nothing needs no proof: no window opens, no pane is touched.
        return TerminalContext("none", "override-none",
                               "--terminal none: the dashboard stays in place")

    tmux = _tmux(env, detect_tmux, verify_tmux,
                 why=" over SSH" if remote else (" inside Ghostty" if _ghostty_named(env) else ""))
    if override == "tmux":
        if tmux is None:
            return _stop("override-refused", "--terminal tmux refused: this terminal is not "
                                             "in a tmux pane that could be verified")
        if tmux.stop:
            return _stop("override-refused", "--terminal tmux refused: " + tmux.reason)
        return tmux
    if tmux is not None:
        # Verified tmux wins over Ghostty and over SSH: it is the workspace
        # that actually contains the caller. A conflict also returns here,
        # because nothing below it may run once signals disagree.
        return tmux
    if remote:
        return TerminalContext("none", "remote",
                               "over SSH with no verified tmux pane; the local terminal is "
                               "never driven from a remote shell, so the dashboard stays in place")
    ghostty = _ghostty(env, platform, ghostty_above)
    if ghostty is not None:
        return ghostty
    return TerminalContext("none", "unknown",
                           "no terminal Collab can drive was found; the dashboard stays in place")


# --- default probes -----------------------------------------------------------

def _default_detect() -> Target | None:
    from .tmux_context import detect
    return detect()


def _tmux_run(argv: list[str]):
    from ..source_command import run
    return run("exec " + shlex.join(argv), timeout=TMUX_SECONDS, max_bytes=TMUX_MAX_OUTPUT)


def _parent(pid: int) -> int:
    raw = (Path("/proc") / str(pid) / "stat").read_bytes()[:8192]
    return int(raw[raw.rindex(b")") + 2:].split()[1])


def _ancestor_pids(deadline: float) -> list[int]:
    """The caller's ancestors, nearest first. Empty where /proc is absent."""
    found, pid = [], os.getpid()
    if not Path("/proc/self").exists():
        return found
    for _ in range(MAX_ANCESTOR_HOPS):
        if time.monotonic() >= deadline:
            break
        try:
            pid = _parent(pid)
        except (OSError, ValueError, IndexError):
            break
        if pid <= 1 or pid in found:
            break
        found.append(pid)
    return found


def verify_tmux_pane(target: Target, *, run=None, tty: str | None = None,
                     ancestors: list[int] | None = None) -> tuple[bool, str] | tuple[bool, str, dict]:
    """Is ``target`` a live pane on its socket, and is it the caller's?

    Asked of ``list-panes -a`` and matched on an exact row, never on a return
    code: ``display-message -p -t %55`` answers rc 0 with an empty line for a
    pane that does not exist (tmux 3.4, measured). The pane is the caller's
    when its tty is the caller's tty, or when its process is one of the
    caller's ancestors – the second covers a coding agent whose tool shell
    has no terminal of its own.

    AND WHERE IT IS, in the same answer, for the station: which session that
    pane belongs to was asked by the station afterwards, and a tmux slow for
    that one moment left it unknown for good. A pane that two sessions show is
    listed once for each, by name; `TMUX` says which of them it was made in.
    """
    from .tmux_backend import PLACE, WHERE, place_of
    run = run or _tmux_run
    try:
        response = run(["tmux", "-u", "-S", target.socket, "list-panes", "-a", "-F",
                        "#{pane_id}\t#{pane_tty}\t#{pane_pid}\t" + WHERE.partition("\t")[2]])
    except (OSError, subprocess.SubprocessError):
        return False, "its server did not answer within its bounds"
    if response.returncode:
        return False, "its server refused the query"
    row, rows = None, []
    for line in response.stdout.splitlines():
        if len(line) > TMUX_MAX_LINE:
            return False, "its server returned a malformed pane list"
        fields = line.split("\t")
        if len(fields) in (3, 6) and fields[0] == target.pane:
            rows.append(fields)
    inherited = os.environ.get("TMUX", "").rsplit(",", 2)
    made_in = f"${inherited[2]}" if len(inherited) == 3 and inherited[0] == target.socket else None
    row = next((r for r in rows if r[3:4] == [made_in]), None) or next(iter(rows), None)
    if row is None:
        return False, "the server has no such pane"
    pane_tty, pane_pid = row[1:3]
    place = filter(None, [place_of(dict(zip(PLACE, row[3:])))])         # none from a tmux that does not say
    if tty is None:
        from .tmux_context import own_tty
        tty = own_tty()
    if tty and pane_tty == tty:
        return True, "pane tty matches the caller's", *place
    if ancestors is None:
        ancestors = _ancestor_pids(time.monotonic() + ANCESTRY_SECONDS)
    if pane_pid.isdecimal() and int(pane_pid) in ancestors:
        return True, "pane process is the caller's ancestor", *place
    return False, "that pane is neither the caller's tty nor its ancestor"


def _process_name(pid: int) -> str:
    return (Path("/proc") / str(pid) / "comm").read_text(encoding="utf-8",
                                                          errors="replace")[:256].strip()


def _ps_parent_and_name(pid: int) -> tuple[int, str]:
    from .. import process_reads
    try:
        response = process_reads.ps("-o", "ppid=,comm=", "-p", str(pid), within=.5, most=4096)
    except process_reads.Unread as exc:
        raise OSError(str(exc)) from exc
    parent, _, name = response.stdout.strip().partition(" ")
    return int(parent), name.strip()


def _default_ghostty_above() -> bool | None:
    """True if a process named ghostty is among the caller's ancestors.

    None when the tree cannot be read at all, so the caller can say «could
    not confirm» rather than «not Ghostty».
    """
    deadline = time.monotonic() + ANCESTRY_SECONDS
    pid = os.getpid()
    proc = Path("/proc/self").exists()
    try:
        for _ in range(MAX_ANCESTOR_HOPS):
            if time.monotonic() >= deadline:
                return None
            if proc:
                parent = _parent(pid)
                name = _process_name(parent) if parent > 1 else ""
            else:
                parent, _ = _ps_parent_and_name(pid)
                name = _ps_parent_and_name(parent)[1] if parent > 1 else ""
            if parent <= 1:
                return False
            if re.fullmatch(r"ghostty", os.path.basename(name).lower()):
                return True
            pid = parent
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None
    return False
