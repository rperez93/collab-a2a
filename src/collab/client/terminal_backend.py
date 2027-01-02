"""What the launcher may ask of a terminal, and the backend that does nothing.

The station opens one window (or tab) per agent, focuses one on request, and
on stop closes what it opened. Each terminal does that differently; this
module is the contract they share, so the station never learns tmux syntax and
a future Ghostty backend slots in beside tmux.

Public surface
--------------

``WindowIdentity``
    Frozen identity of one window Collab opened: backend, socket, window, pane,
    the pane process's pid and its encoded ``exclusive.Stamp``, plus the slot
    and Collab session it was opened for. ``to_dict``/``from_dict`` round-trip
    it through JSON for the dispatch journal.

``OpenResult(identity, created, detail)``
    ``created`` is False when the slot already had a live window: opening the
    same slot twice creates no second window.

``Outcome(done, reason)``
    The answer of ``focus``, ``close`` and ``verify``. ``done`` False always
    carries a reason a person can read.

``BackendError(message, uncertain=False)``
    A command failed. ``uncertain`` means it may have taken effect (a timeout
    after the request was sent); the caller must not retry blindly – calling
    ``open`` again for the slot is the safe recovery, because it finds a
    window that did open.

``TerminalBackend``
    The abstract interface: ``open``, ``focus``, ``list_owned``, ``close``,
    ``verify``.

``InPlaceBackend``
    Performs nothing and says so.

``MarkedPane``
    A pane carrying Collab's marks as the terminal reports it, including
    unfinished launches; returned by ``marked()`` for reconciliation.

Beyond the five abstract operations every backend has ``marked()``,
``release_slot(slot)`` (unmark a stuck slot, never kills),
``arrange(layout, selected=None)`` and ``zoom(identity)`` (terminal layouts,
D4.6; a backend without them answers Outcome(False, reason)), and the
conveniences ``is_same(identity) -> bool`` and ``close_owned()``.

``backend_for(context, *, session, **options) -> TerminalBackend``
    The backend a ``terminal_context.TerminalContext`` calls for. Anything but
    a verified tmux context gets ``InPlaceBackend``; a context that says
    ``stop`` raises ``BackendError`` – the caller must ask the person first. A
    tmux older than ``tmux_backend.MINIMUM_VERSION`` gets ``InPlaceBackend``
    whose reason says so.

Rules every backend keeps
-------------------------

* **Identity before any act.** ``focus`` and ``close`` re-verify the recorded
  identity first – same pane, same process, same marks – and refuse otherwise.
  A reused pid or pane is refused, never acted on.
* **Only what Collab opened.** Ownership is read from the terminal's own state
  (tmux user options), never from memory, so a restarted station sees the
  same truth and a window the user made is never listed or closed.
* **No input is ever sent to a pane.** Every command names its target.
* **Callers serialise per slot.** ``open`` checks then creates; two concurrent
  callers for one slot could both create. The station holds its lock around it.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, fields
import re
from typing import Mapping, Sequence

#: Slot and session names travel through tmux formats, separated by tabs and
#: newlines. A strict charset makes it impossible for a name to forge a field
#: or a row, which is the whole basis of «decided from tmux's own state».
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


def valid_name(value: str) -> bool:
    return isinstance(value, str) and NAME.fullmatch(value) is not None


class BackendError(RuntimeError):
    """A terminal command failed; ``uncertain`` if it may still have happened."""

    def __init__(self, message: str, *, uncertain: bool = False) -> None:
        super().__init__(message)
        self.uncertain = uncertain


class NoWindow(BackendError):
    """There is no place left to open a window in: the tmux session a person handed over has ended, or its server has.
    Known, never guessed: a server that only did not answer in time is a `BackendError` like any other."""


class Unplaced(BackendError):
    """The window that was handed over has gone, and nobody noted which session it was in. NOT `NoWindow`: that session may
    well stand, so nothing is started and nobody enrolled, but the machine is not taken off offer for it."""


@dataclass(frozen=True)
class WindowIdentity:
    backend: str
    slot: str
    session: str
    socket: str = ""
    window: str = ""
    pane: str = ""
    pid: int = 0
    stamp: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping) -> "WindowIdentity":
        # Unknown keys are dropped, as HubConfig.load and lockfile.read do: a
        # record written by a newer collab must still be readable by this one.
        known = {f.name for f in fields(cls)}
        values = {k: v for k, v in dict(data).items() if k in known}
        values["pid"] = int(values.get("pid") or 0)
        return cls(**values)


@dataclass(frozen=True)
class MarkedPane:
    """A pane carrying Collab's marks, exactly as the terminal reports it.

    Unlike ``list_owned`` this includes panes a launch never finished:
    ``state`` ``pending`` (placeholder, agent not started), ``running``
    without a ``stamp`` (started, never recorded), and ``dead`` panes kept by
    remain-on-exit. It is what a restarted station reconciles its journal
    against instead of relaunching.
    """

    pane: str
    window: str
    session: str
    slot: str
    state: str
    pid: int
    dead: bool
    stamp: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class OpenResult:
    identity: WindowIdentity | None
    created: bool
    detail: str


@dataclass(frozen=True)
class Outcome:
    done: bool
    reason: str

    def __bool__(self) -> bool:
        return self.done


class TerminalBackend(ABC):
    """One terminal's way of giving each agent a window."""

    #: ``tmux``, ``ghostty`` or ``none``; matches ``TerminalContext.backend``.
    name: str = "none"
    #: False for a backend that opens nothing.
    automation: bool = False

    @abstractmethod
    def open(self, slot: str, argv: Sequence[str], *, env: Mapping[str, str],
             cwd: str, title: str | None = None) -> OpenResult:
        """Give ``slot`` a window running ``argv`` in ``cwd`` with exactly ``env``.

        Idempotent per slot: a live window already marked for this slot and
        session is returned with ``created=False`` and nothing is started.
        ``env`` is the complete environment of the agent; the backend adds only
        what the terminal itself supplies (for tmux: TERM, TMUX, TMUX_PANE).
        """

    @abstractmethod
    def focus(self, identity: WindowIdentity) -> Outcome:
        """Bring the window to the front, after re-verifying the identity."""

    @abstractmethod
    def list_owned(self) -> list[WindowIdentity]:
        """Every window this backend's session marked as Collab's, from the terminal."""

    @abstractmethod
    def close(self, identity: WindowIdentity) -> Outcome:
        """Close the agent's pane, only if it is still exactly what was opened."""

    @abstractmethod
    def verify(self, identity: WindowIdentity) -> Outcome:
        """Is this still the same pane, the same process, with Collab's marks?"""

    @abstractmethod
    def marked(self) -> list[MarkedPane]:
        """Every pane marked for this session, finished launches or not."""

    @abstractmethod
    def release_slot(self, slot: str) -> Outcome:
        """Remove Collab's marks from ``slot``'s panes that FAIL verification.

        For a stuck slot: a marked pane whose process is no longer the one
        Collab stamped. Never kills anything, and refuses outright if any
        marked pane for the slot still verifies, so it cannot disown a healthy
        agent.
        """

    def arrange(self, layout: str, *, selected: str | None = None) -> Outcome:
        """Rearrange the agents' windows into ``layout`` without restarting any.

        A backend without layouts says so rather than pretending.
        """
        return Outcome(False, f"{self.name} has no terminal layouts")

    def zoom(self, identity: WindowIdentity) -> Outcome:
        """Toggle one agent's pane to the whole window and back."""
        return Outcome(False, f"{self.name} cannot zoom")

    def is_same(self, identity: WindowIdentity) -> bool:
        """``verify`` as a bare yes/no: False for a recycled or replaced pane."""
        return bool(self.verify(identity))

    def close_owned(self) -> list[Outcome]:
        """Close every window this session owns, each re-verified before the kill."""
        return [self.close(identity) for identity in self.list_owned()]


class InPlaceBackend(TerminalBackend):
    """The backend for «in place»: it opens, focuses and closes nothing.

    Every answer says so, with the context's reason, so the launcher can show
    the person how to start an agent by hand instead of claiming it did.
    """

    name = "none"
    automation = False

    def __init__(self, reason: str = "no terminal Collab can drive") -> None:
        self.reason = reason

    def open(self, slot, argv, *, env, cwd, title=None) -> OpenResult:
        import shlex
        return OpenResult(None, False, f"in place ({self.reason}); start {slot} by hand: "
                                       f"cd {shlex.quote(cwd)} && {shlex.join(argv)}")

    def focus(self, identity) -> Outcome:
        return Outcome(False, f"in place ({self.reason}); nothing to focus")

    def list_owned(self) -> list[WindowIdentity]:
        return []

    def close(self, identity) -> Outcome:
        return Outcome(False, f"in place ({self.reason}); Collab opened nothing to close")

    def verify(self, identity) -> Outcome:
        return Outcome(False, f"in place ({self.reason}); no window to verify")

    def marked(self) -> list[MarkedPane]:
        return []

    def release_slot(self, slot) -> Outcome:
        return Outcome(False, f"in place ({self.reason}); Collab marked nothing")

    def arrange(self, layout, *, selected=None) -> Outcome:
        return Outcome(False, f"in place ({self.reason}); there are no agent windows to arrange")


def backend_for(context, *, session: str, **options) -> TerminalBackend:
    """The backend a terminal context calls for.

    Only a verified tmux context automates. Ghostty contexts report
    ``automation`` False (tabs there are held back), so they get
    the in-place backend. ``options`` go to the tmux backend (``executable``,
    ``timeout``, ``max_bytes``).
    """
    if context.stop:
        raise BackendError(f"terminal not settled: {context.reason}")
    if context.backend == "tmux" and context.automation and context.socket and context.pane:
        from .tmux_backend import TmuxBackend
        backend = TmuxBackend(context.socket, session=session, anchor_pane=context.pane, **options)
        # Checked here, before anything is marked: a tmux too old for pane
        # options would accept new-window and then refuse the marks, leaving
        # an agent nobody can find. It ends in place, with the reason.
        too_old = backend.unsupported()
        if too_old:
            return InPlaceBackend(too_old)
        return backend
    return InPlaceBackend(context.reason)
