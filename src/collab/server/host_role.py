"""Whether this machine may still host its session, asked before it publishes anything (H6.6).

A machine that hosted a session keeps everything it needs to host it again: the
database, `hub.json`, the tunnel's domain. After a handoff that is a second hub
waiting to happen – a daemon revives it, a person runs `collab host --resume`,
the laptop is opened a week later. Two things say it may not:

* THE FILE, whose `authority` row says `relinquished`. It cannot be written,
  and it still holds the one grant, which the new host may not have received:
  such a hub is started, so that the grant can be fetched, and ends as soon as
  the new host has shown that it has it.
* THE NEW HOST ITSELF. A disk put back from a backup made before the handoff
  says `active` in good faith. So a host that has had a standby asks at the
  address that standby published whether the session is served there under a
  later term – proved, as any member would have it proved. Before it starts,
  which costs at most `ASK` seconds, and FOR AS LONG AS IT RUNS (`Watch`).
  Asked once only, a restored host that met its successor's silence served
  beside it for good, both acknowledging what people wrote (review R9-10).

NOT REACHED IS NOT «STOP»: a file that says `active` goes on, because the
commonest reason for silence is a standby that is switched off. That leaves a
time in which two hosts take writes: from the start of a restored host until its
successor answers it. If it never does, or if the backup is older than the
standby's address, nothing here ends it; members that have met the new host
refuse the old one, and nobody else can tell.

ONCE LEARNT IT IS WRITTEN DOWN, in the file, as `relinquished` (`give_up`): what
happens next must not depend on whether the new host answers that day too.

A FROZEN FILE WITH NO HUB RUNNING is a handoff that died before its last step.
The grant and `relinquished` are one write, so a frozen file has granted
nothing, and nobody else can have the session: it is thawed, and members are
told.
"""

from __future__ import annotations

import contextlib
import json
import logging
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .. import half_updated

half_updated.look()                     # the first that a bare `collab` loads that brings a kept session back

from . import authority, held_here
from .session import HubConfig, InviteBusy, ResumeBusy, update_fields
from ..private_dirs import private_text

logger = logging.getLogger("collab.hub")

#: Seconds to ask the standby's address for.
ASK = 5.0

#: How often a relinquished hub asks whether its successor serves, and how often
#: `Watch` looks at all.
WATCH = 5.0

#: How often an `active` one asks: when the last answer was no answer, and when
#: it was the standby's own, signed, that it is only waiting. The first bounds
#: how long two hosts can both be up once they can reach each other. The second
#: is two requests in five minutes, about 17,000 a month at an address that may
#: be metered.
UNSURE, WAITING = WATCH, 300.0


class HandedOver(InviteBusy, ResumeBusy):
    """This machine no longer hosts the session. Of both classes the commands
    that resume and rotate already answer with their own words and exit 1."""


class Unreadable(InviteBusy, ResumeBusy):
    """The session's file is there and does not say what it is. Never the same as
    a file that says nothing: whatever was about to be done on it is not done.
    Printed by the same commands as `HandedOver`, for the same reason."""


class Busy(Unreadable):
    """Another process is using the file. Nothing is wrong with it."""


def in_use(exc: sqlite3.Error) -> bool:
    """SQLite's two ways to say that somebody else holds a lock."""
    return isinstance(exc, sqlite3.OperationalError) and any(
        said in str(exc) for said in ("database is locked", "database table is locked", "database is busy"))


@dataclass(frozen=True)
class Role:
    state: str                  # the file's own word, or "" if it cannot be read
    successor: str = ""         # where the session is served under a later, proved term
    term: int = 0               # that term

    @property
    def over(self) -> bool:
        return bool(self.successor) or self.state == authority.STANDBY

    @property
    def said(self) -> str:
        if self.successor:
            return (f"this session was handed to another host and is served at {self.successor}; nothing "
                    "was started here – this machine is a member of it now (`collab status`)")
        return ("this is a copy of a session another machine hosts; it is not started as the session "
                "(`collab standby status`)")


def file_state(path: Path) -> dict[str, Any]:
    """The file's `authority` row, before anything writes to it: opening a `Store`
    would run its start-up writes first. {} when there is no file, or none of its
    tables is this one – a session from before the row.

    OPENED TO WRITE, though nothing here does. A process killed inside a commit
    leaves the file with a journal beside it, and SQLite puts the file right the
    next time it is opened – unless it is opened read-only, and then every read
    fails. That is what this did: a standby killed as it took a session over
    was «unreadable» ever after, that was taken for «nothing to do», and the
    session had no host although both disks were whole (review R9-1; 21 of 200
    kills at a random moment). One that still cannot be read raises."""
    if not Path(path).exists():
        return {}
    try:
        with contextlib.closing(sqlite3.connect(f"file:{quote(str(path))}?mode=rw", uri=True, timeout=5)) as db:
            return authority.read(db)
    except sqlite3.Error as exc:
        if "no such table: authority" in str(exc):
            return {}
        if in_use(exc):
            raise Busy(f"another process is using {path}; nothing was changed – try again in a moment") from None
        raise Unreadable(f"{path} cannot be read ({exc}); nothing was started or replaced – run it again, and "
                         "if it says the same, check this machine's disk") from None


def successor(cfg: HubConfig, term: int) -> tuple[str, int]:
    """(address, term with its host's key) of a host that PROVES it was handed
    this session, or ("", 0)."""
    from .. import routes, succession
    from .replica_routes import Enrolment
    where = Enrolment(cfg.dir / "replica").last_route()
    if not where or not (cfg.dir / succession.FILE).exists():
        return "", 0
    try:
        known = succession.Term(term, succession.host_key(cfg.dir)[1])
    except OSError:
        return "", 0
    proved = routes.proved_at(where, cfg.session_id, known, timeout=ASK)
    return (where, proved) if proved is not None and proved > term else ("", 0)


def look(cfg: HubConfig) -> Role:
    """What this machine is to the session now. Raises `Unreadable`."""
    held = file_state(cfg.db_path)
    state = held.get("state", "")
    if state == authority.STANDBY:
        return Role(state)
    return Role(state, *successor(cfg, int(held.get("term") or 1)))


def still_waiting(cfg: HubConfig) -> bool:
    """Whether the standby itself says, signed, that it has not been handed the session."""
    from .. import standby_main
    from .replica_routes import Enrolment
    kept = Enrolment(cfg.dir / "replica")
    return bool(kept.standby) and standby_main.ask(
        kept.last_route(), cfg.session_id, kept.standby["signing"], deadline=ASK) == ""


#: Why such a file is relinquished. An ordinary handoff has another reason, and nothing to list.
_REPLACED = "replaced under term {}"


def give_up(store: Any, role: Role) -> bool:
    """Write into a file that says it holds the session that another host proved
    it does. From this ONE commit no write is taken here, by any hub that is ever
    started on it. As two – frozen, then relinquished – a death in between left a
    file that the next start took for an abandoned handoff and thawed (review
    R9b-3). Whether it did: a file that had given the session away took nothing since."""
    if store.authority()["state"] in (authority.ACTIVE, authority.FROZEN):
        store.move_authority("give_up", getattr(role.term, "key", "") or "unknown",
                             _REPLACED.format(int(role.term)))
        logger.warning("this file was from before the session was handed over (term %s); what was written to it "
                       "here since is in this file only", int(role.term))
        return True
    return False


def let_go(cfg: HubConfig, store: Any, role: Role, begun: dict[str, Any] | None,
           answered: held_here.Answered | None = None, tell_authors: Any = None) -> None:
    """Another host proved that it has the session: take nothing more, list for this machine's person what only this
    host has, and be a member from here on. NEVER RAISES, since the hub ends after it whatever became of each step.

    A FILE THAT CANNOT BE WRITTEN ANY MORE, on a full disk, cannot be marked either. It was asked about again and again
    then, and the host never ended. So its connection writes no more (`Store.stop_writing`), and it says that it holds
    nothing, which every route asks first. The mark is tried once more after the list, since a lock that somebody held is
    a passing thing; and where that fails too, the next start learns the same again before it serves."""
    marked = moved = True
    try:
        moved = give_up(store, role)
    except Exception as exc:                                  # noqa: BLE001
        marked = False
        logger.warning("this file could not be marked as given up (%s); the host ends all the same", type(exc).__name__)
        try:
            store.stop_writing()
        except Exception as worse:                            # noqa: BLE001
            logger.warning("and its connection could not be closed for writing: %s", type(worse).__name__)
    if moved:
        held_here.tell(cfg, role.successor, begun, answered, tell_authors)
    if not marked:
        try:
            store.move_authority("give_up", getattr(role.term, "key", "") or "unknown", _REPLACED.format(int(role.term)))
        except Exception as exc:                              # noqa: BLE001
            logger.warning("nor afterwards (%s): the next start asks again", type(exc).__name__)
    try:
        retire(cfg, role)
    except Exception as exc:                                  # noqa: BLE001
        logger.warning("this machine's records still say that it hosts the session: %s", type(exc).__name__)


def settle(cfg: HubConfig) -> Role:
    """`look`, and what follows from it for the file. Only while no hub runs on it."""
    role = look(cfg)
    if role.state == authority.RELINQUISHED and (begun := held_here.since(cfg.dir)) is not None and str(
            file_state(cfg.db_path).get("reason") or "").startswith(_REPLACED.format("")):
        # MARKED, AND NOT LISTED: it was killed between the two, or the disk had no room for the list.
        held_here.tell(cfg, role.successor, begun)
    if role.state not in (authority.ACTIVE, authority.FROZEN) or (
            role.state == authority.ACTIVE and not role.successor):
        return role
    from ..protocol import DEFAULT_ROOM, KIND_SYSTEM, Envelope
    from .store import Store
    if role.successor:
        try:
            with contextlib.closing(Store(cfg.db_path)) as store:
                moved = give_up(store, role)
        except sqlite3.Error as exc:
            # KNOWN TO BE ANOTHER'S, so it is not started, marked or not. This raised out of the hub's start: a traceback
            # in its log, and nothing said to anybody.
            moved = True
            logger.warning("this file could not be marked as given up (%s); it is not started all the same", type(exc).__name__)
        if moved:
            # WHAT AN EARLIER RUN TOOK, one that ended before it heard: a laptop closed and opened again.
            held_here.tell(cfg, role.successor, held_here.since(cfg.dir))
        return role
    store = Store(cfg.db_path)
    try:
        try:
            store.move_authority("thaw")
        except authority.WrongState:
            return look(cfg)            # it moved between the two reads
        store.append(Envelope(
            kind=KIND_SYSTEM, sender="collab", room=DEFAULT_ROOM,
            text="the handoff of this session was not finished; its host holds it again, and approvals "
                 "asked for before it have to be asked for again",
            body={"event": "handoff-abandoned"}))
    finally:
        store.close()
    logger.warning("a handoff of this session was left unfinished; it is hosted here again")
    return Role(authority.ACTIVE)


def retire(cfg: HubConfig, role: Role) -> None:
    """This machine is a member from here: its own records say so, so that
    nothing revives a hub and the profile dials the new host."""
    update_fields(cfg.dir, stopped={"at": time.time(), "why": "handed_over"}, public_url="", tunnel="none")
    if not role.successor:
        return
    path = cfg.dir / "profile.json"
    from ..atomic import discard, scratch
    temporary = scratch(path)
    try:
        doc = json.loads(path.read_text())
        doc.update(is_host=False, url=role.successor)
        private_text(temporary, json.dumps(doc, indent=2) + "\n")
        temporary.replace(path)
        # THE TERM IT PROVED, with its key: what this machine's own daemon believes
        # that address by. Where no daemon had ever been served by its own hub it
        # knew no key, and the former host needed a fresh link to its own session.
        from ..client import host_term
        host_term.remember(cfg.dir, role.term, role.successor)
    except (OSError, ValueError, AttributeError) as exc:
        logger.warning("the profile still says this machine hosts the session: %s", type(exc).__name__)
    finally:
        discard(temporary)


class Watch(threading.Thread):
    """Ask whether another host serves this session, and end this hub – and with
    it the tunnel – once one does. A relinquished host asks every `WATCH`
    seconds. An `active` one that has a standby's address asks too, less often
    (`UNSURE`, `WAITING`): its file may be older than it knows. A host that never
    had a standby pays one row's read and one small file's, each `WATCH`."""

    def __init__(self, cfg: HubConfig, store: Any, end: Any) -> None:
        super().__init__(daemon=True, name="handed-over")
        self.cfg, self.store, self.end, self.quit = cfg, store, end, threading.Event()
        #: What was answered as done and is no event (`app.state.answered`), set by whoever has the app.
        self.answered: held_here.Answered | None = None
        #: Says to those who are connected which of their requests this host took (`server/tell_authors.py`), set likewise.
        self.tell_authors: Any = None
        self.begun: dict[str, Any] | None = None
        self._unsure()

    def _unsure(self, sure: int | None = None, asked: float = 0.0, noted: int = 0) -> None:
        """From when on what is taken here may be this host's alone. Nothing for a host that never had a standby: no
        other one can have the session. `sure`: the last event before the standby said that it still waits."""
        try:
            if sure is not None:
                self.begun = held_here.unsure_from(self.cfg.dir, sure, asked=asked)
                if self.answered is not None:
                    self.answered.session_has(noted)
            elif self.begun is None:
                from .replica_routes import Enrolment
                if Enrolment(self.cfg.dir / "replica").last_route():
                    self.begun = held_here.unsure_from(self.cfg.dir, self.store.max_seq())
        except Exception as exc:                              # noqa: BLE001 – what follows does not depend on it
            logger.warning("from when on this host may be alone was not kept: %s", type(exc).__name__)

    def run(self) -> None:
        due = 0.0
        while not self.quit.wait(WATCH):
            try:
                held = self.store.authority()
                # A frozen one is in the middle of a handoff: nobody has it yet.
                if held["state"] == authority.FROZEN or (
                        held["state"] == authority.ACTIVE and time.monotonic() < due):
                    continue
                self._unsure()
                # ALL THREE BEFORE THE QUESTION: what is taken while it is out may be this host's alone.
                noted, asked = len(self.answered) if self.answered is not None else 0, time.time()
                upto = self.store.max_seq() if self.begun is not None else 0
                role = Role(held["state"], *successor(self.cfg, held["term"]))
                if held["state"] == authority.ACTIVE and not role.successor:
                    waits = still_waiting(self.cfg)
                    due = time.monotonic() + (WAITING if waits else UNSURE)
                    if waits:
                        self._unsure(sure=upto, asked=asked, noted=noted)
                if role.successor:
                    logger.warning("%s", role.said)
                    let_go(self.cfg, self.store, role, self.begun, self.answered, self.tell_authors)
                    self.end()
                    return
            except Exception as exc:                          # noqa: BLE001 – it asks again
                logger.warning("could not ask for the session's new host: %s", type(exc).__name__)


__all__ = ["Busy", "HandedOver", "Role", "Unreadable", "Watch", "give_up", "in_use", "let_go", "still_waiting", "file_state", "look", "retire", "settle", "successor"]
