"""One tmux window per agent, opened, found, focused and closed by identity.

Plan layout B: the dashboard stays where the person is, and each agent gets a
window of its own in the tmux session that holds the caller's pane. Everything
here talks to ONE explicit server (``tmux -S <socket>``) and names an explicit
target in every command; nothing is ever typed into a pane.

Public surface
--------------

``TmuxBackend(socket, *, session, anchor_pane=None, executable="tmux",
timeout=COMMAND_SECONDS, max_bytes=MAX_OUTPUT)``
    A ``terminal_backend.TerminalBackend``. ``session`` is the Collab session
    id the windows are marked with; ``anchor_pane`` is the caller's verified
    pane (from ``terminal_context``), whose tmux session receives new windows.
    ``open`` needs it; the other operations do not.

How ownership is known
----------------------

Each agent pane carries tmux user options (pane scope, so a pane the person
splits into the same window carries none of them):

``@collab_session``  the Collab session id
``@collab_slot``     the team slot
``@collab_state``    ``pending`` until the agent is started, then ``running``
``@collab_stamp``    the agent process's ``exclusive.Stamp``, base64

``list_owned``, «is this slot already open» and «may this be closed» are all
read back from the server, so a restarted station reaches the same answer and
a window the person made is invisible to Collab.

How a window is opened without a crash leaving a duplicate
-----------------------------------------------------------

1. ``new-window`` running a placeholder (``sleep``) under a random name, and in
   the SAME tmux invocation the marks with ``@collab_state pending``, targeted
   by that name. tmux 3.4 applied a chained ``set-option -p`` WITHOUT ``-t`` to
   the server's current pane, not the new one (measured), so the target is
   explicit. If we die here, the next ``open`` finds the marked placeholder and
   resumes; an unmarked placeholder cannot exist, and the placeholder exits by
   itself after ``PLACEHOLDER_SECONDS`` anyway.
2. ``set-option @collab_state running`` and ``respawn-pane -k`` with the agent,
   again one invocation. The agent never starts in an unmarked pane.
3. Read the pane's pid, stamp it, store the stamp in ``@collab_stamp``.

A timeout at any step raises ``BackendError(uncertain=True)`` and is never
retried here: the request may have reached the server. ``open`` again for the
same slot is the recovery, because it reads what actually happened.

Bounds, measured in tests/test_tmux_backend_native.py
------------------------------------------------------

Every tmux call goes through ``source_command.run``: one process group, killed
at the end, ``COMMAND_SECONDS`` for the whole call even while tmux writes
nothing, ``MAX_OUTPUT`` for everything it writes, and ``MAX_LINE`` for any one
row of a listing. Those are the bounds ``watch.open_tmux_pane`` has shipped
with since 2.x.

The agent's environment is passed on the tmux command line, so for the moment
the tmux client is alive it is visible in ``ps`` to the same user. Secrets
belong in files or descriptors, not in ``env``.
"""
from __future__ import annotations

import base64
import binascii
import os
import re
import secrets
import shlex
import subprocess
from dataclasses import dataclass
from typing import Mapping, Sequence

from .exclusive import Stamp, decode, stamp_for
from .terminal_backend import (BackendError, OpenResult, Outcome, TerminalBackend,
                               WindowIdentity, valid_name)

#: The whole-call deadline. Two seconds is what watch.open_tmux_pane gives a
#: split; a local tmux answers in single-digit milliseconds, so this is only
#: ever reached by a wedged server or a stopped client.
COMMAND_SECONDS = 2.0
#: Everything one call may write. A listing row is ~120 bytes, so 64 KiB is
#: over 500 panes – far beyond any team – while a flooding fake is cut off
#: before it costs anything (see the native test for the figures).
MAX_OUTPUT = 64 * 1024
#: One row of a listing. A real row is under 200 bytes; a longer one is
#: damage or forgery and is refused rather than parsed.
MAX_LINE = 4096
#: How long an unlaunched placeholder lives. Step 2 follows step 1 within
#: milliseconds; fifteen seconds outlasts any honest delay and then removes a
#: window a crashed launcher would otherwise leave behind.
PLACEHOLDER_SECONDS = 15

FORMAT = "\t".join(("#{pane_id}", "#{window_id}", "#{session_id}", "#{pane_pid}",
                    "#{pane_dead}", "#{@collab_session}", "#{@collab_slot}",
                    "#{@collab_state}", "#{@collab_stamp}"))

#: Runs inside the new pane: change directory, then exec the agent with
#: EXACTLY the caller's environment plus what tmux supplies for the pane.
#: ``cd`` is done here rather than with ``new-window -c`` because tmux expands
#: formats in ``-c``: a directory named ``d#{pane_id}x`` silently became the
#: home directory (tmux 3.4, measured). ``env -i`` keeps the tmux SERVER's
#: environment – which can hold another agent's thread id or credentials –
#: out of the agent. ``exec`` twice keeps the pane's pid the agent's pid, so
#: the stamp names the agent itself.
TRAMPOLINE = ('cd -- "$1" || exit 126; shift; '
              'exec /usr/bin/env -i TERM="$TERM" TMUX="$TMUX" TMUX_PANE="$TMUX_PANE" "$@"')
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _tmux_arg(value: str) -> str:
    """Make ``value`` reach the command literally.

    tmux reads ANY argument that ends in ``;`` as a command separator – an
    agent argument ``a;`` produced «unknown command» and nothing ran (tmux 3.4,
    measured). A backslash before the final ``;`` makes it literal, and tmux
    removes exactly that one backslash.
    """
    return value[:-1] + "\\;" if value.endswith(";") else value


@dataclass(frozen=True)
class _Row:
    pane: str
    window: str
    tmux_session: str
    pid: int
    dead: bool
    session: str
    slot: str
    state: str
    stamp: str


def _encode_stamp(stamp: Stamp) -> str:
    # The encoded Stamp contains \x1f, and a macOS start time has spaces and
    # colons; base64 keeps the option value plain text in every tmux format.
    return base64.urlsafe_b64encode(stamp.encode().encode("utf-8")).decode("ascii")


def _decode_stamp(text: str) -> str:
    try:
        return base64.urlsafe_b64decode(text.encode("ascii")).decode("utf-8")
    except (ValueError, binascii.Error, UnicodeError):
        return ""


class TmuxBackend(TerminalBackend):
    name = "tmux"
    automation = True

    def __init__(self, socket: str, *, session: str, anchor_pane: str | None = None,
                 executable: str = "tmux", timeout: float = COMMAND_SECONDS,
                 max_bytes: int = MAX_OUTPUT) -> None:
        if not socket or not os.path.isabs(socket):
            raise ValueError("a tmux backend needs the absolute socket path of a verified server")
        if not valid_name(session):
            raise ValueError(f"invalid Collab session name {session!r}")
        if anchor_pane is not None and re.fullmatch(r"%[0-9]+", anchor_pane) is None:
            raise ValueError(f"invalid tmux pane {anchor_pane!r}")
        self.socket = socket
        self.session = session
        self.anchor_pane = anchor_pane
        self.executable = executable
        self.timeout = timeout
        self.max_bytes = max_bytes

    # --- talking to the server --------------------------------------------------

    def _run(self, *commands: Sequence[str], mutating: bool) -> str:
        """Send one invocation holding ``commands``; return stdout.

        Several commands in one invocation reach the server together, which is
        what makes «mark, then start» atomic against our own crash.
        """
        argv = [self.executable, "-S", self.socket]
        for index, command in enumerate(commands):
            if index:
                argv.append(";")
            argv.extend(_tmux_arg(part) for part in command)
        from ..source_command import run
        try:
            response = run("exec " + shlex.join(argv), timeout=self.timeout, max_bytes=self.max_bytes)
        except subprocess.TimeoutExpired as exc:
            raise BackendError(f"tmux did not answer within {self.timeout:g} s",
                               uncertain=mutating) from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise BackendError(f"tmux exceeded its response bounds: {exc}", uncertain=mutating) from exc
        if response.returncode:
            detail = (response.stderr or response.stdout or "").strip()[:200] or f"exit {response.returncode}"
            raise BackendError(f"tmux refused: {detail}")
        return response.stdout

    def _rows(self) -> list[_Row]:
        out = self._run(["list-panes", "-a", "-F", FORMAT], mutating=False)
        rows, seen = [], set()
        for line in out.splitlines():
            if len(line) > MAX_LINE:
                raise BackendError("tmux returned a malformed pane list")
            parts = line.split("\t")
            if len(parts) != 9 or not parts[3].isdecimal():
                continue  # a hand-set option holding a tab; not one of ours
            pane, window, tmux_session, pid, dead, session, slot, state, stamp = parts
            if pane in seen:
                # A window shared by a session group is listed once per
                # session (tmux 3.4, measured with `new-session -t main`).
                # Counted twice, one agent became «2 marked panes» and the
                # slot could never be opened again.
                continue
            seen.add(pane)
            rows.append(_Row(pane, window, tmux_session, int(pid), dead == "1",
                             session, slot, state, stamp))
        return rows

    def _identity(self, row: _Row) -> WindowIdentity:
        return WindowIdentity("tmux", row.slot, row.session, self.socket, row.window,
                              row.pane, row.pid, _decode_stamp(row.stamp))

    # --- the interface ---------------------------------------------------------

    def list_owned(self) -> list[WindowIdentity]:
        return [self._identity(row) for row in self._rows()
                if row.session == self.session and valid_name(row.slot)
                and row.state == "running" and not row.dead]

    def verify(self, identity: WindowIdentity) -> Outcome:
        if identity.backend != "tmux" or identity.socket != self.socket:
            return Outcome(False, "that window belongs to another terminal server")
        if identity.session != self.session:
            return Outcome(False, "that window belongs to another Collab session")
        try:
            rows = self._rows()
        except BackendError as exc:
            return Outcome(False, str(exc))
        row = next((r for r in rows if r.pane == identity.pane), None)
        if row is None:
            return Outcome(False, f"pane {identity.pane} no longer exists")
        if row.session != identity.session or row.slot != identity.slot or row.state != "running":
            return Outcome(False, f"pane {identity.pane} no longer carries Collab's marks for {identity.slot}")
        if row.window != identity.window:
            return Outcome(False, f"pane {identity.pane} moved to another window")
        if row.dead:
            return Outcome(False, f"the agent in pane {identity.pane} has exited")
        if row.pid != identity.pid:
            return Outcome(False, f"pane {identity.pane} now runs another process "
                                  f"({row.pid}, recorded {identity.pid})")
        recorded = decode(identity.stamp)
        if not recorded or recorded.pid != identity.pid or not recorded.started:
            # Stamp trusts an empty start time; here that would make the
            # identity match any later process with the pid. No proof, no act.
            return Outcome(False, "no process stamp was recorded for that window")
        if row.stamp and _decode_stamp(row.stamp) != identity.stamp:
            return Outcome(False, f"pane {identity.pane} holds a different process stamp")
        if not recorded.alive():
            return Outcome(False, f"process {identity.pid} is not the one Collab started")
        return Outcome(True, f"pane {identity.pane} still runs {identity.slot}")

    def focus(self, identity: WindowIdentity) -> Outcome:
        checked = self.verify(identity)
        if not checked:
            return Outcome(False, "refused to focus: " + checked.reason)
        self._run(["select-window", "-t", identity.window],
                  ["select-pane", "-t", identity.pane], mutating=True)
        return Outcome(True, f"focused {identity.slot} ({identity.window})")

    def close(self, identity: WindowIdentity) -> Outcome:
        # The row is re-read immediately before the kill. kill-pane, never
        # kill-window: a pane the person split beside the agent has no marks
        # and must survive.
        checked = self.verify(identity)
        if not checked:
            return Outcome(False, "refused to close: " + checked.reason)
        self._run(["kill-pane", "-t", identity.pane], mutating=True)
        return Outcome(True, f"closed {identity.slot} ({identity.pane})")

    def open(self, slot: str, argv: Sequence[str], *, env: Mapping[str, str],
             cwd: str, title: str | None = None) -> OpenResult:
        self._check_launch(slot, argv, env, cwd)
        rows = self._rows()
        mine = [r for r in rows if r.session == self.session and r.slot == slot]
        if len(mine) > 1:
            raise BackendError(f"slot {slot} has {len(mine)} marked panes; refusing to choose one")
        row = mine[0] if mine else None
        if row is not None and row.dead:
            # Ours (marked) and finished, kept only by the person's
            # remain-on-exit. Clear it so the slot can be opened again.
            self._run(["kill-pane", "-t", row.pane], mutating=True)
            row = None
        if row is not None and row.state == "running":
            if not row.stamp:
                # A launcher died between start and stamp. The pane is marked
                # and was started by us; finish recording it.
                return OpenResult(self._stamp(row.pane, slot), False, f"{slot} was already open")
            identity = self._identity(row)
            checked = self.verify(identity)
            if not checked:
                raise BackendError(f"slot {slot} has a window that cannot be verified: {checked.reason}")
            return OpenResult(identity, False, f"{slot} was already open")
        if row is None:
            pane, window = self._placeholder(slot)
        else:
            pane, window = row.pane, row.window   # a pending placeholder: resume
        self._run(["set-option", "-p", "-t", pane, "@collab_state", "running"],
                  ["rename-window", "-t", window, "--", title or slot],
                  ["respawn-pane", "-k", "-t", pane, "--", "/bin/sh", "-c", TRAMPOLINE,
                   "collab-launch", cwd, *(f"{k}={v}" for k, v in env.items()), *argv],
                  mutating=True)
        return OpenResult(self._stamp(pane, slot), True, f"opened {slot} in {window}")

    # --- open, in steps ----------------------------------------------------------

    def _check_launch(self, slot, argv, env, cwd) -> None:
        if not valid_name(slot):
            raise ValueError(f"invalid slot name {slot!r}")
        if not self.anchor_pane:
            raise ValueError("opening a window needs the caller's verified pane")
        if not argv or not all(isinstance(a, str) and "\0" not in a for a in argv):
            raise ValueError("argv must be a non-empty list of strings")
        if "=" in argv[0]:
            raise ValueError("argv[0] must not contain '='; env -i would read it as a variable")
        if not isinstance(cwd, str) or not os.path.isabs(cwd):
            raise ValueError("cwd must be an absolute path")
        for key, value in env.items():
            if ENV_NAME.fullmatch(key) is None or "\0" in value:
                raise ValueError(f"invalid environment entry {key!r}")

    def _placeholder(self, slot: str) -> tuple[str, str]:
        anchor = next((r for r in self._rows() if r.pane == self.anchor_pane), None)
        if anchor is None:
            raise BackendError(f"the caller's pane {self.anchor_pane} is gone")
        nonce = f"collab-{secrets.token_hex(6)}"
        target = f"{anchor.tmux_session}:={nonce}"
        out = self._run(
            ["new-window", "-d", "-P", "-F", "#{pane_id}\t#{window_id}", "-t", f"{anchor.tmux_session}:",
             "-n", nonce, "--", "/bin/sh", "-c", f"sleep {PLACEHOLDER_SECONDS}"],
            ["set-option", "-p", "-t", target, "@collab_session", self.session],
            ["set-option", "-p", "-t", target, "@collab_slot", slot],
            ["set-option", "-p", "-t", target, "@collab_state", "pending"],
            mutating=True)
        pane, _, window = out.strip().partition("\t")
        if re.fullmatch(r"%[0-9]+", pane) is None or re.fullmatch(r"@[0-9]+", window) is None:
            raise BackendError("tmux did not report the new window", uncertain=True)
        return pane, window

    def _stamp(self, pane: str, slot: str) -> WindowIdentity:
        row = next((r for r in self._rows() if r.pane == pane), None)
        if row is None or row.dead:
            raise BackendError(f"{slot} exited as soon as it started")
        stamp = stamp_for(row.pid)
        if not stamp.started:
            # Stamp trusts an empty start time, so recording one would let any
            # later process with this pid pass verification.
            raise BackendError(f"{slot} exited before its process could be stamped")
        self._run(["set-option", "-p", "-t", pane, "@collab_stamp", _encode_stamp(stamp)], mutating=True)
        return WindowIdentity("tmux", slot, self.session, self.socket, row.window,
                              pane, row.pid, stamp.encode())
