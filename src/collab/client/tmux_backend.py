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
    ``open`` needs it; the other operations do not. Beyond the interface:
    ``unsupported() -> str`` («» when this tmux can be driven, else the
    in-place reason; asked once per instance), ``marked()``,
    ``release_slot(slot)``, ``arrange(layout, selected=None)`` for the
    ``LAYOUTS`` windows / tiled / focus, and ``zoom(identity)``.

``MINIMUM_VERSION = (3, 0)`` – below it every operation raises
``BackendError`` before any command that could leave a half-marked pane.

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
import socket as sockets
import subprocess
from dataclasses import dataclass
from typing import Mapping, Sequence

from .exclusive import Stamp, decode, stamp_for
from .terminal_backend import (BackendError, MarkedPane, NoWindow, OpenResult, Outcome, TerminalBackend, Unplaced,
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
#: The oldest tmux this backend drives. Taken from tmux's CHANGES file, not
#: guessed: pane options («Add pane options, set with set-option -p») arrived
#: in 2.9 -> 3.0, and the marks live there; multi-argument new-window and
#: respawn-pane date from 1.9a -> 2.0. The trailing-«\;» escape in
#: ``_tmux_arg`` is not in CHANGES and was measured on 3.4 only.
MINIMUM_VERSION = (3, 0)

FORMAT = "\t".join(("#{pane_id}", "#{window_id}", "#{session_id}", "#{pane_pid}",
                    "#{pane_dead}", "#{@collab_session}", "#{@collab_slot}",
                    "#{@collab_state}", "#{@collab_stamp}"))

#: Where a pane is, so that its session is still known once the pane has gone. A NUMBER ALONE NAMES NOTHING: tmux counts
#: `$0` and `%0` again in every server, so the session's own start goes with it, and the server's pid with ITS start: after
#: a restart of the machine another tmux may well have the pid of the last one.
WHERE = "\t".join(("#{pane_id}", "#{session_id}", "#{session_created}", "#{pid}:#{start_time}"))
PLACE = ("session", "created", "server")


def place_of(value: object) -> dict[str, str] | None:
    """`{"session", "created", "server"}` out of a file or another process; a damaged one is none."""
    known = isinstance(value, Mapping) and all(isinstance(value.get(k), str) and value[k] for k in PLACE)
    return {k: value[k] for k in PLACE} if known else None


class _Gone(BackendError):
    """The agent's pane was SEEN gone or dead: known, where every other failure after its start is not."""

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


#: The layouts this backend arranges, as `team_settings.TERMINAL_LAYOUTS` names them.
LAYOUTS = ("windows", "tiled", "focus")
#: The tiled window's name, and the window option that marks it as this
#: session's – a window the person happens to call the same is not ours.
TILED_NAME = "collab-agents"
#: Columns the compact dashboard keeps in the focus layout, and the least
#: the agent beside it needs. Below their sum both panes would be unusable,
#: so the agent is zoomed instead: one full-width view, prefix+z to return
#: (plan section 2: «Use C only when both panes meet their minimum dimensions.
#: Otherwise show one full-width view at a time with a return key»).
FOCUS_DASHBOARD_COLUMNS = 40
FOCUS_AGENT_COLUMNS = 60
# NEVER RESIZE THE WINDOW TO MAKE ROOM. Fitting the focus layout by setting
# `window-size manual` and `resize-window` is the obvious move and a crash:
# on tmux 3.4 with no client attached, the next new-window after that
# sequence killed the whole server («server exited unexpectedly»),
# reproduced by hand (2026-12-17) – every agent in it would go with it. The
# backend measures the window it is given and zooms when it is too narrow.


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
        self.place: dict[str, str] | None = None    # the pane's session, from whoever proved the pane or from `where`
        self.proved_at = float("inf")               # when it was proved to be the caller's: `where`, with no place known
        self.handed: object = None                  # which hand-over this is of (`Station.backend`)
        self.executable = executable
        self.timeout = timeout
        self.max_bytes = max_bytes
        self._unsupported: str | None = None    # None: not asked yet

    def unsupported(self) -> str:
        """Why this tmux cannot be driven, or "" if it can. Asked once per instance.

        A too-old tmux accepts new-window and then refuses ``set-option -p``,
        which would leave an agent running in an unmarked pane: invisible to
        list_owned and to «already open», so the next open would start a
        second one. Refusing before the first command is the only safe end.
        """
        if self._unsupported is None:
            from ..source_command import run
            minimum = ".".join(map(str, MINIMUM_VERSION))
            try:
                out = run("exec " + shlex.join([self.executable, "-V"]),
                          timeout=self.timeout, max_bytes=4096).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                out = ""
            found = re.search(r"([0-9]+)\.([0-9]+)", out)
            if found:
                version = (int(found.group(1)), int(found.group(2)))
                self._unsupported = ("" if version >= MINIMUM_VERSION else
                                     f"in place, because {out[:40]} is older than tmux {minimum}, "
                                     f"which Collab needs for pane options")
            elif re.fullmatch(r"tmux (master|next)\S*", out):
                self._unsupported = ""      # a development build, newer than any release
            else:
                self._unsupported = (f"in place, because the tmux version could not be read "
                                     f"(Collab needs tmux {minimum} or newer)")
        return self._unsupported

    def _require(self) -> None:
        problem = self.unsupported()
        if problem:
            raise BackendError(problem)

    # --- talking to the server --------------------------------------------------

    def _run(self, *commands: Sequence[str], mutating: bool) -> str:
        """Send one invocation holding ``commands``; return stdout.

        Several commands in one invocation reach the server together, which is
        what makes «mark, then start» atomic against our own crash.
        """
        # `-u`: IN A C LOCALE tmux writes «_» for the tab between two fields, no list could be read, and no agent opened.
        argv = [self.executable, "-u", "-S", self.socket]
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
        # Every operation reads the rows first, so this one check guards them all.
        self._require()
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

    def marked(self) -> list[MarkedPane]:
        return [MarkedPane(r.pane, r.window, r.session, r.slot, r.state, r.pid, r.dead,
                           _decode_stamp(r.stamp))
                for r in self._rows() if r.session == self.session and r.slot]

    def release_slot(self, slot: str) -> Outcome:
        """Unmark ``slot``'s running panes that fail verification. Never kills.

        Refuses outright if any marked pane for the slot still verifies: this
        exists to unstick a slot whose pane was replaced, and must never be a
        way to disown a healthy agent. Pending and dead panes are left alone,
        because ``open`` already resumes or clears those itself. The process
        in an unmarked pane keeps running; the person can close it.
        """
        if not valid_name(slot):
            raise ValueError(f"invalid slot name {slot!r}")
        rows = [r for r in self._rows() if r.session == self.session and r.slot == slot]
        running = [r for r in rows if r.state == "running" and not r.dead]
        if not running:
            return Outcome(False, f"{slot} has no running marked pane to release")
        failed = []
        for row in running:
            checked = self.verify(self._identity(row))
            if checked:
                return Outcome(False, f"refused: pane {row.pane} for {slot} still verifies, "
                                      "so it is a live agent and keeps its marks")
            failed.append((row, checked.reason))
        for row, _reason in failed:
            self._run(*(["set-option", "-p", "-u", "-t", row.pane, option]
                        for option in ("@collab_session", "@collab_slot", "@collab_state", "@collab_stamp")),
                      mutating=True)
        detail = "; ".join(f"{row.pane} ({reason})" for row, reason in failed)
        return Outcome(True, f"removed Collab's marks from {detail}; nothing was killed")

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
        # The window is a locator, not identity: switching terminal layouts
        # moves agent panes between windows (join-pane, break-pane) without
        # touching their processes. Pane, pid, stamp and marks are identity.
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
        if not recorded.ours_to_signal():
            return Outcome(False, f"process {identity.pid} is not the one Collab started")
        return Outcome(True, f"pane {identity.pane} still runs {identity.slot}")

    def focus(self, identity: WindowIdentity) -> Outcome:
        checked = self.verify(identity)
        if not checked:
            return Outcome(False, "refused to focus: " + checked.reason)
        # Targeted by the PANE, whose window tmux resolves now: the layout may
        # have moved it since the identity was recorded.
        self._run(["select-window", "-t", identity.pane],
                  ["select-pane", "-t", identity.pane], mutating=True)
        return Outcome(True, f"focused {identity.slot} ({identity.pane})")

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
                return OpenResult(self._begun(row.pane, slot), False, f"{slot} was already open")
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
        return OpenResult(self._begun(pane, slot), True, f"opened {slot} in {window}")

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

    def remember(self, place: object, proved_at: object = None) -> None:
        """Where the pane was when somebody last looked, and when it was proved to be the caller's. Both come from a file."""
        self.place = place_of(place)
        self.proved_at = float(proved_at) if type(proved_at) in (int, float) else 0.0

    def where(self) -> dict[str, str]:
        """The tmux session a new window goes to: the caller's pane's, and once that pane has gone, the session it was in.

        A PERSON CLOSES THE WINDOW THEY TYPED IN AND STAYS IN TMUX. Every launch after that failed with «the caller's
        pane %3 is gone», though the session stood there with room for a window: and where another machine had asked, its
        owner sat before that very session. `NoWindow` when the session has ended too, or its server.

        ONLY OF A SESSION THAT IS KNOWN. With no place noted (a tmux that did not answer at the hand-over, a file of an
        older build) a pane that has gone says nothing of its session: that is `Unplaced`, and no word that it ended. Nor
        is the pane's number believed then unless its server was there before the pane was proved: tmux started again
        gives `%0` to somebody else, and the agent opened in that person's session."""
        self._require()
        try:
            out = self._run(["list-panes", "-a", "-F", WHERE], mutating=False)
        except BackendError as exc:
            if self._server_ended():
                raise NoWindow("the tmux server it opened windows in has ended") from exc
            raise
        rows = [dict(zip(("pane", *PLACE), parts)) for line in out.splitlines()
                if len(line) <= MAX_LINE and len(parts := line.split("\t")) == 4]
        known = self.place
        mine = [r for r in rows if r["pane"] == self.anchor_pane
                and (r["server"] == known["server"] if known else self._older(r["server"]))]
        stands = [r for r in rows if known is not None and all(r[k] == known[k] for k in PLACE)]
        # A pane shown by a session GROUP is listed once for each: the one it was in before, where that is among them.
        found = next((r for r in mine if r in stands), None) or next(iter(mine), None) or next(iter(stands), None)
        if found is None and len(rows) < len(out.splitlines()):
            # KNOWN, NEVER GUESSED: a line that cannot be read may be the very session. Taken for «ended», the machine
            # went off offer and nobody was enrolled.
            raise BackendError("tmux returned a malformed pane list")
        if found is None and known is None:
            raise Unplaced("the tmux window it was given has gone, and which session that was in was never noted")
        if found is None:
            raise NoWindow("the tmux session it opened windows in has ended")
        self.place = {k: found[k] for k in PLACE}
        return dict(self.place)

    def _older(self, server: str) -> bool:
        """Was that server there when the pane was proved? STRICTLY BEFORE, IN WHOLE SECONDS, which is all tmux says: one
        started within that second may be the next one, and is not believed."""
        began = server.rpartition(":")[2]
        return began.isdecimal() and int(began) + 1 <= self.proved_at

    def _server_ended(self) -> bool:
        """Does nobody listen on its socket? ASKED OF THE SOCKET: tmux's own words for it differ by version and system."""
        try:
            with sockets.socket(sockets.AF_UNIX, sockets.SOCK_STREAM) as probe:
                probe.settimeout(self.timeout)
                probe.connect(self.socket)
        except (FileNotFoundError, ConnectionRefusedError):
            return True
        except OSError:
            return False
        return False

    def _placeholder(self, slot: str) -> tuple[str, str]:
        tmux_session = self.where()["session"]
        nonce = f"collab-{secrets.token_hex(6)}"
        target = f"{tmux_session}:={nonce}"
        out = self._run(
            ["new-window", "-d", "-P", "-F", "#{pane_id}\t#{window_id}", "-t", f"{tmux_session}:",
             "-n", nonce, "--", "/bin/sh", "-c", f"sleep {PLACEHOLDER_SECONDS}"],
            ["set-option", "-p", "-t", target, "@collab_session", self.session],
            ["set-option", "-p", "-t", target, "@collab_slot", slot],
            ["set-option", "-p", "-t", target, "@collab_state", "pending"],
            mutating=True)
        pane, _, window = out.strip().partition("\t")
        if re.fullmatch(r"%[0-9]+", pane) is None or re.fullmatch(r"@[0-9]+", window) is None:
            raise BackendError("tmux did not report the new window", uncertain=True)
        return pane, window

    def _begun(self, pane: str, slot: str) -> WindowIdentity:
        """The identity of an agent whose start HAS BEEN SENT. From there on a failure is `uncertain`, a read's too: a tmux
        slow for the one look after `respawn-pane` was taken for «nothing was started», the listener of the agent at work
        was ended, and whoever asked was told that nobody had come. Unless its pane was seen gone, or dead."""
        try:
            return self._stamp(pane, slot)
        except _Gone:
            raise
        except BackendError as exc:
            raise BackendError(str(exc), uncertain=True) from exc

    def _stamp(self, pane: str, slot: str) -> WindowIdentity:
        row = next((r for r in self._rows() if r.pane == pane), None)
        if row is None or row.dead:
            raise _Gone(f"{slot} exited as soon as it started")
        stamp = stamp_for(row.pid)
        if not stamp.started:
            # Stamp trusts an empty start time, so recording one would let any
            # later process with this pid pass verification.
            raise (BackendError if stamp.alive() else _Gone)(f"{slot} exited before its process could be stamped")
        try:
            self._run(["set-option", "-p", "-t", pane, "@collab_stamp", _encode_stamp(stamp)], mutating=True)
        except BackendError as exc:
            # Refused: is its pane gone since the look above? Then it is known, and is not opened once more.
            if not exc.uncertain and not any(r.pane == pane and not r.dead for r in self._rows()):
                raise _Gone(f"{slot} exited as soon as it started") from exc
            raise
        return WindowIdentity("tmux", slot, self.session, self.socket, row.window,
                              pane, row.pid, stamp.encode())

    # --- terminal layouts (plan section 2, row D4.6) ------------------------------

    def arrange(self, layout: str, *, selected: str | None = None) -> Outcome:
        """Rearrange this session's agent panes WITHOUT restarting any of them.

        Only join-pane, break-pane, select-layout and resize-pane are used: they
        move a pane and its running process between windows, so every agent's
        pid and stamp are the same afterwards. Only panes carrying this session's
        marks AND passing verify are moved; a pane the person made – a window of
        their own, or a split beside an agent – is never touched, and a window
        tmux closes is only ever one an agent pane left empty. The pane and
        window that were active before are made active again. Arranging the
        current layout again changes nothing.
        """
        if layout not in LAYOUTS:
            raise ValueError(f"tmux layout must be one of {', '.join(LAYOUTS)}")
        if not self.anchor_pane:
            raise ValueError("arranging needs the caller's verified pane")
        rows = self._rows()
        anchor = next((r for r in rows if r.pane == self.anchor_pane), None)
        if anchor is None:
            raise BackendError(f"the caller's pane {self.anchor_pane} is gone")
        agents, skipped = [], []
        for row in rows:
            if row.session == self.session and row.state == "running" and not row.dead and valid_name(row.slot):
                checked = self.verify(self._identity(row))
                (agents if checked else skipped).append(row if checked else f"{row.slot}: {checked.reason}")
        if not agents:
            return Outcome(False, "no verified agent window to arrange" + (f" ({'; '.join(skipped)})" if skipped else ""))
        active = self._active(anchor.tmux_session)
        if layout == "focus":
            chosen = next((r for r in agents if r.slot == selected), None) if selected else agents[0]
            if chosen is None:
                return Outcome(False, f"no verified agent window for {selected}")
            self._own_windows([r for r in agents if r is not chosen], anchor)
            if self._beside(chosen, anchor):
                # Zoomed to one full-width view, which IS the agent now in
                # front; selecting the previous pane would unzoom it again.
                return Outcome(True, f"focused {chosen.slot}: the window is too narrow for both, "
                                     "so it is zoomed – prefix+z returns to the dashboard")
        elif layout == "tiled":
            self._tiled(agents, anchor)
        else:
            self._own_windows(agents, anchor)
        if active:
            # Back to where the person was. Moves keep pane ids, so the pane
            # still exists; only its window may have changed.
            self._run(["select-window", "-t", active], ["select-pane", "-t", active], mutating=True)
        note = f"; left alone: {'; '.join(skipped)}" if skipped else ""
        return Outcome(True, f"arranged {len(agents)} agent(s) as {layout}{note}")


    def _active(self, tmux_session: str) -> str:
        """The active pane of the session holding the dashboard, or ""."""
        out = self._run(["list-panes", "-s", "-t", tmux_session, "-F",
                         "#{window_active}#{pane_active}\t#{pane_id}"], mutating=False)
        for line in out.splitlines()[:4096]:
            flags, _, pane = line.partition("\t")
            if flags == "11" and re.fullmatch(r"%[0-9]+", pane):
                return pane
        return ""


    def _counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for row in self._rows():
            counts[row.window] = counts.get(row.window, 0) + 1
        return counts


    def _own_windows(self, agents, anchor) -> None:
        """Each agent alone in a window named after its slot."""
        counts = self._counts()
        for row in agents:
            if counts.get(row.window, 0) > 1:
                # Sharing a window – the dashboard's, the tiled one, or one the
                # person split. Break only the agent out; the others stay.
                self._run(["break-pane", "-d", "-s", row.pane, "-t", f"{anchor.tmux_session}:",
                           "-n", row.slot], mutating=True)
                counts[row.window] -= 1
            # The window an agent is alone in is the agent's; never set the tiled
            # mark on it again, and name it after the slot.
            self._run(["set-option", "-w", "-u", "-t", row.pane, "@collab_tiled"],
                      ["rename-window", "-t", row.pane, "--", row.slot], mutating=True)


    def _tiled_window(self) -> str:
        """The window marked as this session's tiled window, or ""."""
        out = self._run(["list-windows", "-a", "-F", "#{window_id}\t#{@collab_tiled}"], mutating=False)
        for line in out.splitlines()[:4096]:
            window, _, mark = line.partition("\t")
            if mark == self.session and re.fullmatch(r"@[0-9]+", window):
                return window
        return ""


    def _tiled(self, agents, anchor) -> None:
        """Every agent in one window, tiled, beside the dashboard's window."""
        window = self._tiled_window()
        if window and not any(r.window == window for r in self._rows() if r.pane in {a.pane for a in agents}):
            window = ""     # marked, but no agent of ours is left in it
        if not window:
            first = agents[0]
            counts = self._counts()
            if counts.get(first.window, 0) > 1:
                out = self._run(["break-pane", "-d", "-P", "-F", "#{window_id}", "-s", first.pane,
                                 "-t", f"{anchor.tmux_session}:", "-n", TILED_NAME], mutating=True)
                window = out.strip()
                if re.fullmatch(r"@[0-9]+", window) is None:
                    raise BackendError("tmux did not report the tiled window", uncertain=True)
            else:
                window = first.window
            self._run(["set-option", "-w", "-t", window, "@collab_tiled", self.session],
                      ["rename-window", "-t", window, "--", TILED_NAME], mutating=True)
        current = {r.pane: r.window for r in self._rows()}
        target = next(a.pane for a in agents if current.get(a.pane) == window)
        for row in agents:
            if current.get(row.pane) != window:
                self._run(["join-pane", "-d", "-s", row.pane, "-t", target], mutating=True)
        self._run(["select-layout", "-t", window, "tiled"], mutating=True)


    def _beside(self, chosen, anchor) -> bool:
        """The chosen agent beside the dashboard; zoomed when they cannot both fit."""
        current = {r.pane: r.window for r in self._rows()}
        if current.get(chosen.pane) != anchor.window:
            out = self._run(["display-message", "-p", "-t", self.anchor_pane, "#{pane_id}\t#{window_width}"],
                            mutating=False).strip()
            pane, _, width = out.partition("\t")
            if pane != self.anchor_pane or not width.isdecimal():
                raise BackendError(f"the caller's pane {self.anchor_pane} could not be measured")
            width = int(width)
            agent_columns = max(width - FOCUS_DASHBOARD_COLUMNS - 1, 1)
            self._run(["join-pane", "-d", "-h", "-s", chosen.pane, "-t", self.anchor_pane,
                       "-l", str(agent_columns)], mutating=True)
            if width < FOCUS_DASHBOARD_COLUMNS + 1 + FOCUS_AGENT_COLUMNS:
                self._run(["resize-pane", "-Z", "-t", chosen.pane], mutating=True)
                return True
        return False

    def zoom(self, identity: WindowIdentity) -> Outcome:
        """Zoom the agent's pane to the whole window, or back: «zoom and return»."""
        checked = self.verify(identity)
        if not checked:
            return Outcome(False, "refused to zoom: " + checked.reason)
        self._run(["resize-pane", "-Z", "-t", identity.pane], mutating=True)
        return Outcome(True, f"toggled zoom on {identity.slot}")
