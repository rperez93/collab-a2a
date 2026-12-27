"""Which host may write this session, held by the session's own file (H6.1).

A session lives in one database on one host. Host transfer (plan 4.11) means
there will be moments when a file that used to be the session no longer is:
frozen for a handoff, relinquished to a successor, or a copy that was never
promoted. A hub holding such a file must not add one row to it – not from a
route, not from a background job, not from code written after this.

WHY THE DATABASE HOLDS THE RULE. The hub writes from more than forty places in
ten modules. A check at each is a check missing at the forty-first, and the
evaluation that chose this design (`benchmarks/recovery_model.py`, the
«timeout» and «backup» rows) shows what one unfenced writer costs: two
histories, and acknowledged rows lost. So:

* ONE ROW says which term this file belongs to and whether it is `active`,
  `frozen`, `relinquished` or a `standby` copy. It is in the same file as the
  data, so a restored or copied file carries its own answer.
* A TRIGGER ON EVERY OTHER TABLE refuses an insert, update or delete unless
  that row says `active` (`fence`). Tables are listed from the database, not
  from a list kept here, so one added later is fenced the next time the file
  is opened – and again, inside the same transaction, whenever the state
  leaves `active`. Measured (`recovery_model.py --fence-cost`): 0.6–1.1 µs a
  row against a commit of about 2 ms.
* THE ROW GUARDS ITSELF: a term never goes down, `relinquished` is never
  left, and the row cannot be deleted. An operator with the file and `sqlite3`
  can still drop a trigger; this is a fence against our own code and against
  a stale process, not against the machine's owner.

An older collab that opens this file sees triggers it does not know and an
`authority` table it never reads. While the row says `active` – which is every
file until a handoff exists – they refuse nothing, so a downgrade behaves as
before. (This is why the trigger raises with SQLite's own RAISE and calls no
function of ours: a function an older build has not registered would make
every write in that build fail to compile.)

The refusal reaches Python as `sqlite3.IntegrityError('not_authority')`, the
class a duplicate key raises too. Code that reads IntegrityError as «already
there» must ask `refused(exc)` first; the routes are stopped earlier, by
`server/app.py`'s gate, so the trigger is what stops everything else.

TWO THINGS LEFT TO THE HANDOFF (H6.2, H6.3), said here so they are not
found late. A `standby` copy is fenced like any file that is not active, so
how a replica is FED is H6.2's to settle – it will not be by ordinary writes.
And whatever must be written on the old host before it goes – voiding
approvals not yet used, clearing an expired review's private argv – has to
happen BEFORE `freeze`, or in its transaction: after it, nothing can be.

Nothing here moves authority between machines. `freeze`, `thaw`, `relinquish`
and `adopt` are the four durable steps a handoff is built from; what asks for
them, and proves that it may, is `server/handoff.py` on the old host and
`client/takeover.py` on the new one (H6.3).

`succession` keeps the grant of every handoff so far, signed: what a member
follows from the host it knew to this one (`collab.succession`). They are public
and hold no secret, and are part of the session, so a copy carries them on.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any, Callable

ACTIVE, FROZEN, RELINQUISHED, STANDBY = "active", "frozen", "relinquished", "standby"

#: The longest grant kept, as JSON. One is about 700 bytes.
MAX_GRANT = 4096

#: The message the fence raises with; `refused` reads it back.
REFUSAL = "not_authority"

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS authority (
    one          INTEGER PRIMARY KEY CHECK (one = 1),
    term         INTEGER NOT NULL CHECK (term >= 1),
    state        TEXT NOT NULL CHECK (state IN ('{ACTIVE}', '{FROZEN}', '{RELINQUISHED}', '{STANDBY}')),
    grant_term   INTEGER,
    grant_target TEXT NOT NULL DEFAULT '',
    reason       TEXT NOT NULL DEFAULT '',
    changed_at   REAL NOT NULL DEFAULT 0,
    grant_json   TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS succession (
    term INTEGER PRIMARY KEY CHECK (term > 1),
    link TEXT NOT NULL
);
INSERT OR IGNORE INTO authority (one, term, state) VALUES (1, 1, '{ACTIVE}');
CREATE TRIGGER IF NOT EXISTS authority_term_never_falls BEFORE UPDATE ON authority
    WHEN NEW.term < OLD.term
    BEGIN SELECT RAISE(ABORT, 'authority_term_never_falls'); END;
CREATE TRIGGER IF NOT EXISTS authority_relinquished_is_final BEFORE UPDATE ON authority
    WHEN OLD.state = '{RELINQUISHED}'
    BEGIN SELECT RAISE(ABORT, 'authority_relinquished_is_final'); END;
CREATE TRIGGER IF NOT EXISTS authority_is_never_deleted BEFORE DELETE ON authority
    BEGIN SELECT RAISE(ABORT, 'authority_is_never_deleted'); END;
"""

_VERBS = ("INSERT", "UPDATE", "DELETE")


class WrongState(Exception):
    """A step asked of a file that is not in the state the step starts from."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code, self.detail = code, detail


def refused(exc: BaseException) -> bool:
    """Whether ``exc`` is the fence speaking, and not a duplicate key."""
    return isinstance(exc, sqlite3.IntegrityError) and REFUSAL in str(exc)


def refusal_passes() -> None:
    """First line of every `except sqlite3.IntegrityError` that reads the
    error as «that row is already there»: if what is being handled is the
    fence's refusal, it is raised again untouched. Without it a comment sent
    to a frozen host would be answered «duplicate», a join would be retried
    under a suffixed name, and a batch would be reported as already open.
    `tests/test_a_stale_host_cannot_write.py` finds any such handler that
    does not start with this."""
    import sys
    exc = sys.exc_info()[1]
    if exc is not None and refused(exc):
        raise exc


def writable(store: Any) -> bool:
    """Whether this file may be written NOW – what a BACKGROUND job asks
    before it starts. A sweep that runs every second or every minute and is
    refused every time is not a passing fault on a file that will never be
    active again: the approval-alarm loop closed every participant's feed
    once a second on a frozen file with one alarm queued (review R7H-7).
    A job that finds the file not writable does nothing and says nothing;
    what it would have done belongs to whoever holds the session."""
    try:
        return store.authority()["state"] == ACTIVE
    except sqlite3.Error:
        return False


def tables(db: sqlite3.Connection) -> list[str]:
    """Every table the fence must cover: all of them but the row itself and
    SQLite's own. Read from the file, so nobody has to remember a list."""
    return [row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
        " AND name NOT LIKE 'sqlite_%' AND name != 'authority' ORDER BY name")]


def fence(db: sqlite3.Connection) -> int:
    """Put the three triggers on every table that lacks them. Returns how many
    were made. Cheap when there is nothing to do: one read of sqlite_master."""
    have = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'fence_%'")}
    made = 0
    for table in tables(db):
        for verb in _VERBS:
            name = f"fence_{verb.lower()}_{table}"
            if name in have:
                continue
            # The names come from sqlite_master – our own schema – and are
            # quoted all the same: a table called `order` must not break this.
            quoted = table.replace('"', '""')
            db.execute(
                f'CREATE TRIGGER IF NOT EXISTS "{name.replace(chr(34), chr(34) * 2)}"'
                f' BEFORE {verb} ON "{quoted}"'
                f" WHEN (SELECT state FROM authority) IS NOT '{ACTIVE}'"
                f" BEGIN SELECT RAISE(ABORT, '{REFUSAL}'); END")
            made += 1
    return made


def unfenced(db: sqlite3.Connection) -> list[str]:
    """Tables without all three triggers – what a test asks, and
    `Store.fence` answers with, to know that nothing arrived outside the fence."""
    have = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'fence_%'")}
    return [table for table in tables(db)
            if any(f"fence_{verb.lower()}_{table}" not in have for verb in _VERBS)]


def install(db: sqlite3.Connection, *, new: bool = False) -> None:
    """The row, its own guards and the fence. A file from before this gets
    term 1, `active` – what it always was. `new`: nobody else has the file yet, and the fence, three triggers for each
    table, goes in with one commit and not with some two hundred (`Store.__init__`)."""
    db.executescript(SCHEMA)
    if "grant_json" not in {row[1] for row in db.execute("PRAGMA table_info(authority)")}:
        # A file from before a grant was kept whole. Not a write to the row,
        # so its guards and the fence have no say in it.
        db.execute("ALTER TABLE authority ADD COLUMN grant_json TEXT NOT NULL DEFAULT ''")
    if new:
        db.execute("BEGIN IMMEDIATE")
    fence(db)
    if new:
        db.commit()


def read(db: sqlite3.Connection) -> dict[str, Any]:
    try:
        row = db.execute("SELECT term, state, grant_term, grant_target, reason, changed_at, grant_json"
                         " FROM authority").fetchone()
    except sqlite3.OperationalError as exc:
        if "grant_json" not in str(exc):
            raise
        # Read before `install` has seen it, by something that must not write.
        row = db.execute("SELECT term, state, grant_term, grant_target, reason, changed_at, ''"
                         " FROM authority").fetchone()
    if row is None:
        # No row is not «active»: a file whose row is gone is a file nobody
        # can vouch for. (The delete trigger makes this a damaged file.)
        return {"term": 0, "state": "", "grant_term": None, "grant_target": "",
                "reason": "the authority row is missing", "changed_at": 0.0, "grant": ""}
    return {"term": int(row[0]), "state": str(row[1]), "grant_term": row[2],
            "grant_target": str(row[3]), "reason": str(row[4]), "changed_at": float(row[5]),
            "grant": str(row[6])}


def _move(db: sqlite3.Connection, came_from: tuple[str, ...], code: str, sql: str,
          args: tuple) -> dict[str, Any]:
    now = read(db)
    if now["state"] not in came_from:
        raise WrongState(code, f"this file is {now['state'] or 'unreadable'} at term {now['term']}")
    # Whatever was created since the file was opened is fenced BEFORE the
    # state moves, in the same transaction: there is no moment at which the
    # file is not active and a table is open.
    fence(db)
    db.execute(sql, args)
    return read(db)


def freeze(db: sqlite3.Connection, reason: str, now: float | None = None) -> dict[str, Any]:
    """`active` → `frozen`: no new shared write from here. Frozen again is the
    same answer (a handoff that retries its first step)."""
    if read(db)["state"] == FROZEN:
        return read(db)
    return _move(db, (ACTIVE,), "not_active",
                 "UPDATE authority SET state=?, reason=?, changed_at=?",
                 (FROZEN, reason[:200], time.time() if now is None else now))


def void_and_freeze(db: sqlite3.Connection, reason: str, void: Callable[[sqlite3.Connection], Any],
                    now: float | None = None) -> dict[str, Any]:
    """What must not outlive this host's hold on the session, and the freeze, in
    ONE transaction – the caller's. After a freeze nothing can be written, and
    before it something could still use what is being voided. Asked of a file
    that is not `active`, it voids nothing."""
    if read(db)["state"] != ACTIVE:
        raise WrongState("not_active", "only the host that holds the session hands it over")
    void(db)
    return freeze(db, reason, now)


def thaw(db: sqlite3.Connection, now: float | None = None) -> dict[str, Any]:
    """`frozen` → `active`, for a handoff abandoned BEFORE relinquishment. A
    frozen file holds no grant – the grant and `relinquished` are one write –
    so none exists anywhere and the old authority may resume (plan 4.11)."""
    return _move(db, (FROZEN,), "not_frozen",
                 "UPDATE authority SET state=?, reason='', changed_at=?",
                 (ACTIVE, time.time() if now is None else now))


def relinquish(db: sqlite3.Connection, target: str, now: float | None = None,
               grant: str = "") -> dict[str, Any]:
    """`frozen` → `relinquished`, and the ONE grant, in one write: the next
    term, bound to the one machine that may take it. There is no way back from
    here on this file; a crash after it finds the same grant on restart.
    `grant` is that grant as it was signed, whole: signed again later it would
    be a second one."""
    if not target:
        raise WrongState("no_target", "a grant names the one machine that may take it")
    if len(grant) > MAX_GRANT:
        raise WrongState("grant_too_long", f"a grant is at most {MAX_GRANT} characters")
    return _move(db, (FROZEN,), "not_frozen",
                 "UPDATE authority SET state=?, grant_term=term+1, grant_target=?, changed_at=?, grant_json=?",
                 (RELINQUISHED, target[:200], time.time() if now is None else now, grant))


def give_up(db: sqlite3.Connection, target: str, reason: str, now: float | None = None) -> dict[str, Any]:
    """`active` or `frozen` → `relinquished`, in the caller's one transaction, for
    a file whose session is shown to be held elsewhere (`host_role.give_up`).
    There is no grant in it: that was given by another copy of this file."""
    freeze(db, reason, now)
    return relinquish(db, target, now)


def adopt(db: sqlite3.Connection, term: int, now: float | None = None) -> dict[str, Any]:
    """`standby` → `active` at a LATER term: a copy consuming the grant made
    out to it. Whether the grant is genuine and for this machine is the
    handoff's to prove (H6.3); this only refuses what can never be right – a
    file that is not a standby copy, or a term that is not ahead of its own."""
    current = read(db)
    if int(term) <= current["term"]:
        raise WrongState("term_not_ahead", f"term {term} is not after {current['term']}")
    return _move(db, (STANDBY,), "not_standby",
                 "UPDATE authority SET state=?, term=?, reason='', changed_at=?",
                 (ACTIVE, int(term), time.time() if now is None else now))


#: What a copy is called while it is being received (H6.2). The name is part
#: of the rule: only a file still under it can be made a standby, so the step
#: below can never be pointed at a file a hub is serving.
RECEIVING = ".receiving"


def receive(db: sqlite3.Connection, live: Path | str | None,
            now: float | None = None) -> dict[str, Any]:
    """A copy just received → `standby`, BEFORE it has its final name (H6.2).

    A snapshot of a host's file arrives saying what the host's said: `active`.
    Renamed into place like that, it would be a second file that believes it
    holds the session. So the receiver marks it while it is still called
    `…​.receiving`, and renames it only afterwards; a half-received copy, or
    one that was never marked, is never the replica.

    Two refusals, each for its own reason: the NAME says what the file is for,
    and `samefile` catches a link to the file this machine serves – marking
    THAT a standby would freeze a live session with one write. A copy of a
    `relinquished` file is refused too: that state is final, and such a file
    is no longer the session. The term stays as it came; `adopt` requires a
    later one.

    Takes a plain connection, not a `Store`: opening a received copy as a
    store would run the store's start-up writes against a file that still
    says `active`.

    THE MARK IS IN THE FILE WHEN THIS RETURNS, not in a journal beside it.
    The step commits and folds the write-ahead log back into the file itself.
    Left to the caller, a copy in WAL mode kept the mark in `….receiving-wal`,
    which a rename leaves behind: the renamed file said `active` again
    (review R8H-8, run). The caller still CLOSES the connection before it
    renames.

    `live` is the path of the session file this machine serves, or the one it
    WOULD serve; it must be given. «None» used to skip the live-file check
    without a word, and a hard link to the served file was then marked.
    A machine that serves no session passes the path where its session file
    would be, which does not exist, and that is said by the path, not by
    leaving the argument out.
    """
    if not live:
        raise WrongState("no_live_path", "say which session file this machine serves, or would")
    listed = db.execute("PRAGMA database_list").fetchone()
    here = Path(listed[2]) if listed is not None and listed[2] else None
    if here is None or not here.name.endswith(RECEIVING):
        raise WrongState("not_a_received_copy",
                         "only a file still being received becomes a standby")
    if Path(live).exists() and here.exists() and here.samefile(live):
        raise WrongState("live_file", "this is the hub's own session file")
    install(db)                                 # a copy from before the fence gets it first
    try:
        held = _move(db, (ACTIVE, FROZEN), "not_receivable",
                     "UPDATE authority SET state=?, grant_term=NULL, grant_target='', reason='',"
                     " changed_at=?", (STANDBY, time.time() if now is None else now))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    # Into the file itself. TRUNCATE also empties the log, so nothing of the
    # mark is left outside the one file that will be renamed.
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return held


__all__ = ["ACTIVE", "FROZEN", "RECEIVING", "RELINQUISHED", "STANDBY", "REFUSAL", "SCHEMA",
           "WrongState", "receive",
           "adopt", "fence", "freeze", "give_up", "install", "read", "refusal_passes", "refused", "relinquish",
           "tables",
           "thaw", "unfenced", "void_and_freeze", "writable"]
