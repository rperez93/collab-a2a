"""The executing daemon's durable record of what it was asked to do, and did.

The plan's 4.2 «Local execution», in one small SQLite file per participant state
directory. The rule it exists to keep: **a launch, a wake or a delivery is never
replayed blindly.** Hub acceptance gives no exactly-once guarantee for an
external effect — a CLI started is started — so the daemon writes down that it
is about to act BEFORE it acts, and anything it cannot prove the outcome of
after a crash is held as `uncertain` for somebody to resolve, never retried.

States (`orchestration_schema.DISPATCH_STATES`) and the only moves between them::

    queued ──reserve──▶ reserved ──mark──▶ submitted ──mark──▶ acknowledged
                           │                   │
                           ├──mark──▶ failed ◀─┤
                           └──mark──▶ uncertain ◀┘
                                         │
                                      resolve ──▶ acknowledged | failed

* `reserve` is the claim, and it is taken ONCE: two consumers racing for one
  operation get one `Entry` and one `AlreadyClaimed`, decided inside a
  `BEGIN IMMEDIATE` transaction (the pattern `collab.worker.Store` uses).
* A `failed` entry may be reserved again, with a HIGHER attempt number: failure
  is recorded only where the effect is known not to have happened, so a second
  deliberate attempt is safe. `uncertain` may not — that is the whole point.
* `recover` is what a restart does. An entry left `reserved` or `submitted` by a
  process that is no longer alive — identified by its `Stamp`, so a recycled
  pid is not mistaken for it — becomes `uncertain`. An entry whose reserver is
  still running is left alone: opening a second handle on this file is not a
  restart, and flipping a live consumer's claim would hand its work to whoever
  resolves it next.

Durability: `synchronous=FULL` under WAL. WAL's default (`NORMAL`) can lose the
last committed transaction on power loss, and the last committed transaction is
exactly the reservation that says «I may have started this»; losing it turns an
uncertain effect into a blind replay.

Bounded: at most `MAX_ENTRIES` rows. `failed` rows are pruned oldest first to
make room, and `acknowledged` ones once they are older than any operation can
live (`TTL_MAX`); otherwise `reserve` refuses with `JournalFull` rather than
evicting — an evicted live row is a forgotten reservation, and an acknowledged
one forgotten too early lets a redelivery launch twice.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from ..orchestration_schema import DISPATCH_STATES, OP_ID, TTL_MAX
from .exclusive import decode, stamp_for
from ..private_dirs import private_folder

JOURNAL_FILE = "dispatch.db"

#: Rows kept. A daemon handles a launch or a wake at human pace — a busy
#: session sees tens an hour — so a thousand is days of history for a few
#: hundred kilobytes, and the bound exists for the runaway case (a loop
#: requesting wakes), not the ordinary one.
MAX_ENTRIES = 1000

#: How long `sqlite3` waits for another connection's write lock. Every
#: transaction here is a handful of statements on a tiny table; ten seconds is
#: the figure `collab.worker.Store` already uses for the same kind of file.
BUSY_SECONDS = 10.0

TERMINAL = ("acknowledged", "failed")
LIVE = ("reserved", "submitted")

#: Where each state may go by `mark`. `resolve` is the only way out of
#: `uncertain`, and nothing leaves a terminal state but a new `reserve` of a
#: failed entry.
MOVES: dict[str, tuple[str, ...]] = {
    "queued": ("failed",),
    "reserved": ("submitted", "failed", "uncertain"),
    "submitted": ("acknowledged", "failed", "uncertain"),
}

assert set(MOVES) | set(TERMINAL) | {"uncertain"} == set(DISPATCH_STATES)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS dispatch (
    op_id       TEXT PRIMARY KEY,
    digest      TEXT NOT NULL,
    state       TEXT NOT NULL,
    attempt     INTEGER NOT NULL,
    owner       TEXT NOT NULL DEFAULT '',
    receipt     TEXT NOT NULL DEFAULT '',
    error_class TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    reserved_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS dispatch_state ON dispatch(state, updated_at);
"""


class JournalError(RuntimeError):
    """A journal refusal. The subclasses say which one."""


class AlreadyClaimed(JournalError):
    """Another consumer — or an earlier attempt — holds or settled this op_id."""


class DigestMismatch(JournalError):
    """The op_id is recorded with other content: not a retry, a different request."""


class JournalFull(JournalError):
    """Every row is still live; nothing may be evicted to make room."""


class BadMove(JournalError):
    """A state change the table above does not allow."""


@dataclass(frozen=True)
class Entry:
    op_id: str
    digest: str
    state: str
    attempt: int
    owner: str
    receipt: dict[str, Any]
    error_class: str
    created_at: float
    updated_at: float
    #: When the effect began (the reservation); 0 for a row from before
    #: this field. A default, so code building an Entry by hand still works.
    reserved_at: float = 0.0


def _entry(row: sqlite3.Row) -> Entry:
    try:
        receipt = json.loads(row["receipt"]) if row["receipt"] else {}
    except ValueError:
        receipt = {}
    return Entry(op_id=row["op_id"], digest=row["digest"], state=row["state"],
                 attempt=int(row["attempt"]), owner=row["owner"],
                 receipt=receipt if isinstance(receipt, dict) else {},
                 error_class=row["error_class"], created_at=float(row["created_at"]),
                 updated_at=float(row["updated_at"]),
                 reserved_at=float(row["reserved_at"]) if "reserved_at" in row.keys() else 0.0)


class DispatchJournal:
    """One participant's dispatch journal, in `root/dispatch.db`.

    Opening it runs `recover()`, so a daemon that starts after a crash finds
    its interrupted work already `uncertain` before it can look for work.
    """

    def __init__(self, root: Path | str, *, max_entries: int = MAX_ENTRIES,
                 recover: bool = True) -> None:
        self.path = Path(root) / JOURNAL_FILE
        self.max_entries = max(1, int(max_entries))
        if recover:
            self.recover()

    @contextmanager
    def _txn(self) -> Iterator[sqlite3.Connection]:
        private_folder(self.path.parent)
        db = sqlite3.connect(self.path, timeout=BUSY_SECONDS, isolation_level=None)
        try:
            with suppress(OSError):
                os.chmod(self.path, 0o600)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            for statement in filter(None, (s.strip() for s in _SCHEMA.split(";"))):
                db.execute(statement)
            # A journal written before `reserved_at` existed gets the column
            # (0: «began at some unknown time before this build», which no
            # `recent(since)` with a real time will count).
            if "reserved_at" not in {r[1] for r in db.execute("PRAGMA table_info(dispatch)")}:
                db.execute("ALTER TABLE dispatch ADD COLUMN reserved_at REAL NOT NULL DEFAULT 0")
            yield db
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    # --- claiming ---------------------------------------------------------------

    def enqueue(self, op_id: str, digest: str) -> Entry:
        """Note an operation this daemon will handle, before anything is claimed.

        Idempotent for the same content. Optional: `reserve` claims an op_id
        that was never queued just as well.
        """
        _check_id(op_id)
        with self._txn() as db:
            row = db.execute("SELECT * FROM dispatch WHERE op_id=?", (op_id,)).fetchone()
            if row is not None:
                if row["digest"] != digest:
                    raise DigestMismatch(op_id)
                return _entry(row)
            self._make_room(db)
            now = time.time()
            db.execute("INSERT INTO dispatch (op_id, digest, state, attempt, created_at,"
                       " updated_at) VALUES (?,?,?,?,?,?)",
                       (op_id, digest, "queued", 0, now, now))
            return _entry(db.execute("SELECT * FROM dispatch WHERE op_id=?", (op_id,)).fetchone())

    def reserve(self, op_id: str, digest: str, attempt: int = 1) -> Entry:
        """Claim `op_id` for this process, durably, BEFORE any effect.

        Returns the reserved `Entry`. Raises `AlreadyClaimed` when somebody
        holds it, settled it, or left it uncertain; `DigestMismatch` when the
        id is recorded with other content; `JournalFull` when there is no room
        that could be made without forgetting a live row.

        The claim names this process by its `Stamp`, which is how `recover`
        tells a reserver that died from one that is merely slow.
        """
        _check_id(op_id)
        attempt = int(attempt)
        if attempt < 1:
            raise ValueError("attempt counts from 1")
        owner = stamp_for().encode()
        with self._txn() as db:
            row = db.execute("SELECT * FROM dispatch WHERE op_id=?", (op_id,)).fetchone()
            now = time.time()
            if row is None:
                self._make_room(db)
                db.execute("INSERT INTO dispatch (op_id, digest, state, attempt, owner,"
                           " created_at, updated_at, reserved_at) VALUES (?,?,?,?,?,?,?,?)",
                           (op_id, digest, "reserved", attempt, owner, now, now, now))
            else:
                if row["digest"] != digest:
                    raise DigestMismatch(op_id)
                again = row["state"] == "failed" and attempt > int(row["attempt"])
                if row["state"] != "queued" and not again:
                    raise AlreadyClaimed(f"{op_id} is {row['state']} (attempt {row['attempt']})")
                db.execute("UPDATE dispatch SET state='reserved', attempt=?, owner=?,"
                           " receipt='', error_class='', updated_at=?, reserved_at=? WHERE op_id=?",
                           (attempt, owner, now, now, op_id))
            return _entry(db.execute("SELECT * FROM dispatch WHERE op_id=?", (op_id,)).fetchone())

    # --- moving -----------------------------------------------------------------

    def mark(self, op_id: str, state: str, *, receipt: dict[str, Any] | None = None,
             error_class: str = "") -> Entry:
        """Move an entry along `MOVES`. Anything else raises `BadMove`.

        `receipt` is what proves the outcome — a provider's id, a verified
        running instance — kept so a later reconciliation can check it.
        """
        if state not in DISPATCH_STATES:
            raise BadMove(f"unknown state {state!r}")
        with self._txn() as db:
            row = db.execute("SELECT * FROM dispatch WHERE op_id=?", (op_id,)).fetchone()
            if row is None:
                raise BadMove(f"{op_id} was never reserved")
            if state not in MOVES.get(row["state"], ()):
                raise BadMove(f"{op_id}: {row['state']} → {state} is not allowed")
            db.execute("UPDATE dispatch SET state=?, receipt=?, error_class=?, updated_at=?"
                       " WHERE op_id=?",
                       (state, json.dumps(receipt) if receipt else row["receipt"],
                        error_class[:40] or row["error_class"], time.time(), op_id))
            return _entry(db.execute("SELECT * FROM dispatch WHERE op_id=?", (op_id,)).fetchone())

    def resolve(self, op_id: str, outcome: str, *, receipt: dict[str, Any] | None = None) -> Entry:
        """Settle an `uncertain` entry, by somebody who has found out.

        The ONLY way out of `uncertain`, and explicit by design: whoever calls
        it has checked — a provider receipt, a running instance, a human — and
        says what happened. `acknowledged` means the effect happened; `failed`
        means it did not, which is what makes a new attempt safe.
        """
        if outcome not in TERMINAL:
            raise BadMove(f"an uncertain entry resolves to {' or '.join(TERMINAL)}")
        with self._txn() as db:
            row = db.execute("SELECT * FROM dispatch WHERE op_id=?", (op_id,)).fetchone()
            if row is None or row["state"] != "uncertain":
                raise BadMove(f"{op_id} is not uncertain")
            db.execute("UPDATE dispatch SET state=?, receipt=?, updated_at=? WHERE op_id=?",
                       (outcome, json.dumps(receipt) if receipt else row["receipt"],
                        time.time(), op_id))
            return _entry(db.execute("SELECT * FROM dispatch WHERE op_id=?", (op_id,)).fetchone())

    def recover(self) -> list[str]:
        """Turn work abandoned by a dead process into `uncertain`. Never replays.

        Returns the op_ids it changed. A `reserved` entry whose owner is dead
        may or may not have reached its effect — the crash could have come
        either side of it — and a `submitted` one without a receipt is the same
        question one step later. Neither is answerable from here, so both are
        held. An owner with no stamp at all (written by something that could
        not read its own start time) counts as dead: holding it uncertain is
        the safe direction, re-running it is not.
        """
        changed: list[str] = []
        with self._txn() as db:
            rows = db.execute("SELECT op_id, owner FROM dispatch WHERE state IN (?,?)",
                              LIVE).fetchall()
            for row in rows:
                owner = decode(row["owner"])
                if owner.pid and owner.alive():
                    continue
                db.execute("UPDATE dispatch SET state='uncertain', updated_at=? WHERE op_id=?",
                           (time.time(), row["op_id"]))
                changed.append(row["op_id"])
        return changed

    # --- reading ----------------------------------------------------------------

    def get(self, op_id: str) -> Entry | None:
        with self._txn() as db:
            row = db.execute("SELECT * FROM dispatch WHERE op_id=?", (op_id,)).fetchone()
        return _entry(row) if row else None

    def pending(self) -> list[Entry]:
        """Queued, reserved and submitted entries, oldest first."""
        return self._in("queued", "reserved", "submitted")

    def uncertain(self) -> list[Entry]:
        """Entries held for resolution, oldest first. Nothing retries them."""
        return self._in("uncertain")

    def recent(self, since: float, *, limit: int = MAX_ENTRIES) -> list[Entry]:
        """Entries whose effect BEGAN at or after `since`, oldest first.

        «Began» is the reservation — the moment before any effect, written
        durably — and a `failed` entry is left out: failure is recorded only
        where the effect is known not to have happened, so it spent nothing a
        per-hour limit counts. Reserved, submitted, acknowledged and uncertain
        all count, uncertain included because it may have happened. Read-only,
        and at most `limit` rows (never more than the journal holds).
        """
        limit = max(1, min(int(limit), self.max_entries))
        with self._txn() as db:
            rows = db.execute(
                "SELECT * FROM dispatch WHERE reserved_at >= ? AND reserved_at > 0"
                " AND state IN ('reserved', 'submitted', 'acknowledged', 'uncertain')"
                " ORDER BY reserved_at, op_id LIMIT ?", (float(since), limit)).fetchall()
        return [_entry(r) for r in rows]

    def _in(self, *states: str) -> list[Entry]:
        marks = ",".join("?" * len(states))
        with self._txn() as db:
            rows = db.execute(f"SELECT * FROM dispatch WHERE state IN ({marks})"
                              " ORDER BY created_at, op_id", states).fetchall()
        return [_entry(r) for r in rows]

    def _make_room(self, db: sqlite3.Connection) -> None:
        """Delete finished rows, oldest first, until one more fits.

        A `failed` row goes freely: it records an effect that did not happen,
        so forgetting it costs nothing a redelivery could misuse. An
        `acknowledged` row is different — it is the only thing that refuses a
        second `reserve` of an op_id whose effect DID happen. Deleted while the
        operation could still be redelivered, it turns that redelivery into a
        fresh claim and a second launch, in exactly the runaway case this bound
        exists for. So it goes only once it is older than `TTL_MAX`, the longest
        any operation may stay valid; before that, `reserve` is refused.
        """
        count = db.execute("SELECT COUNT(*) FROM dispatch").fetchone()[0]
        if count < self.max_entries:
            return
        stale = time.time() - TTL_MAX
        db.execute("DELETE FROM dispatch WHERE op_id IN (SELECT op_id FROM dispatch"
                   " WHERE state='failed' OR (state='acknowledged' AND updated_at < ?)"
                   " ORDER BY updated_at LIMIT ?)",
                   (stale, count - self.max_entries + 1))
        if db.execute("SELECT COUNT(*) FROM dispatch").fetchone()[0] >= self.max_entries:
            raise JournalFull(f"{self.max_entries} entries are live or finished too "
                              "recently to forget; resolve some, or wait")


def _check_id(op_id: str) -> None:
    if not isinstance(op_id, str) or not OP_ID.match(op_id):
        raise ValueError("an op_id is op_ followed by 32 hex digits")
