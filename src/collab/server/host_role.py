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

from . import authority
from .session import HubConfig, InviteBusy, ResumeBusy, update_fields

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


def give_up(store: Any, role: Role) -> None:
    """Write into a file that says it holds the session that another host proved
    it does. From this ONE commit no write is taken here, by any hub that is ever
    started on it. As two – frozen, then relinquished – a death in between left a
    file that the next start took for an abandoned handoff and thawed (review
    R9b-3)."""
    if store.authority()["state"] in (authority.ACTIVE, authority.FROZEN):
        store.move_authority("give_up", getattr(role.term, "key", "") or "unknown",
                             f"replaced under term {int(role.term)}")
        logger.warning("this file was from before the session was handed over (term %s); what was written to it "
                       "here since is in this file only", int(role.term))


def settle(cfg: HubConfig) -> Role:
    """`look`, and what follows from it for the file. Only while no hub runs on it."""
    role = look(cfg)
    if role.state not in (authority.ACTIVE, authority.FROZEN) or (
            role.state == authority.ACTIVE and not role.successor):
        return role
    from ..protocol import DEFAULT_ROOM, KIND_SYSTEM, Envelope
    from .store import Store
    if role.successor:
        store = Store(cfg.db_path)
        try:
            give_up(store, role)
        finally:
            store.close()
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
        temporary.write_text(json.dumps(doc, indent=2) + "\n")
        temporary.chmod(0o600)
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

    def run(self) -> None:
        due = 0.0
        while not self.quit.wait(WATCH):
            try:
                held = self.store.authority()
                # A frozen one is in the middle of a handoff: nobody has it yet.
                if held["state"] == authority.FROZEN or (
                        held["state"] == authority.ACTIVE and time.monotonic() < due):
                    continue
                role = Role(held["state"], *successor(self.cfg, held["term"]))
                if held["state"] == authority.ACTIVE and not role.successor:
                    due = time.monotonic() + (WAITING if still_waiting(self.cfg) else UNSURE)
                if role.successor:
                    logger.warning("%s", role.said)
                    give_up(self.store, role)
                    retire(self.cfg, role)
                    self.end()
                    return
            except Exception as exc:                          # noqa: BLE001 – it asks again
                logger.warning("could not ask for the session's new host: %s", type(exc).__name__)


__all__ = ["Busy", "HandedOver", "Role", "Unreadable", "Watch", "give_up", "in_use", "still_waiting", "file_state", "look", "retire", "settle", "successor"]
