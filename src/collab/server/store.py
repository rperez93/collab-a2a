"""Durable session state.

One append-only ``events`` table is the backbone: ``seq`` is the primary key,
it is handed out on append, and it doubles as the SSE ``id:``.  Resume after a
disconnect, ``/history`` backfill, and surviving a hub restart all fall out of
that single design.

**Identity is an id, never a display name.**  Names are what people see and
they change; routing a message or a permission check on one breaks the instant
someone renames themselves.  Every participant gets a stable ``p_...`` id, and
``participant_names`` remembers every name they have ever held, so a reference
someone still holds to an old name resolves to the right person.

Everything here is synchronous sqlite3 called through ``asyncio.to_thread`` by
the callers, so we take no async-driver dependency.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from .. import instant
from ..batch import DONE_STATE as COMPLETED_STATE
from ..protocol import DEFAULT_ROOM, KIND_ACTIVITY, KIND_CHAT, KIND_OP, LABEL_MOST, Envelope, sound, public_stats, supports_orchestration
from ..names import validate_participant_name
from ..pr_review import MAX_TASK_PRS, PREFIX, TaskPrLimit
from . import skill_approval_policy
from ..private_dirs import private_db, private_folder


logger = logging.getLogger(__name__)

#: Where a page of the log ends, whatever its number of events, in bytes as they are stored. A reader takes 8 MiB of `/replay` and 32 of `/history`;
#: the largest message is 200 KB stored and 113 KB sent.
PAGE_BYTES = 4 * 1024 * 1024

#: How long after an operation expires its record still answers a retry. The
#: longest an operation may live (`orchestration_schema.TTL_MAX`, one hour):
#: a client retries while it still holds the operation in its dispatch journal,
#: and that journal keeps an acknowledged entry exactly this long for the same
#: reason. Past it, the row becomes a tombstone and a retry is refused expired.
OPERATION_RETRY_WINDOW = 3600

#: Live operation rows (unexpired, or inside the retry window). Set against a
#: bare `collab`'s busiest moment — 8 launches with up to five operations
#: each, about 40 — so 20,000 is five hundred full starts inside the two hours
#: a row can live. Measured through the route (M5.1, 2,400 goal and intake
#: operations): 457 bytes a row plus 72 of index, so 20,000 is about 10.6 MB.
#: Reaching it is a runaway, and what it costs is a 429, «send it again
#: later», never a forgotten record.
MAX_OPERATIONS = 20_000

#: Tombstones, kept a week and capped. A tombstone exists to refuse a very late
#: retry; a client cannot hold an operation longer than its journal does, and
#: the week is generous slack for a laptop that slept through the weekend. The
#: cap bounds a runaway: measured (M5.1, 12,000 pruned rows, after VACUUM) at
#: 76 bytes a row plus 60 of its two indexes, so 200,000 rows are about 27 MB.
TOMBSTONE_SECONDS = 7 * 24 * 3600
MAX_TOMBSTONES = 200_000


#: Answers that CHANGED NOTHING (review H5): a report past its budget, and
#: every idempotent repeat — a second claim by the handler, a question
#: answered again, a cancel of a cancelled goal, a pause of a paused session,
#: a ready brief readied again, a completion reported again. Each is answered
#: and kept in the ledger for retries, and writes NO event: an event says that
#: something happened, and a loop of repeats would otherwise fill the log
#: with nothing.
UNCHANGED = frozenset({"noted_quietly", "already_claimed", "already_answered",
                       "already_cancelled", "already_paused", "already_running",
                       "already_ready", "already_reported", "replay", "coalesced",
                       "already_promised", "already_assigned", "already_resolved",
                       "already_reserved", "already_settled", "already_released",
                       "already_open", "another_pause"})


class OperationExpired(Exception):
    """An op_id whose record has been pruned: too old to be answered, and
    never to be recorded again as though it were new."""

    def __init__(self, op_id: str) -> None:
        super().__init__(op_id)
        self.op_id = op_id


class OperationLedgerFull(Exception):
    """`MAX_OPERATIONS` live rows and none old enough to prune."""


class OperationConflict(Exception):
    """An `op_id` already recorded with other content, or by another issuer.

    Carries the id and nothing about the recorded operation: a participant who
    read an id off the feed and replays it must learn only that it is taken.
    """

    def __init__(self, op_id: str) -> None:
        super().__init__(op_id)
        self.op_id = op_id

class PolicyChanged(Exception):
    """The session's policy moved between a route's permission check and its
    write. Raised INSIDE the write's lock, so a mode change can never land
    between the two and leave an action applied under rules that no longer
    hold (4.3 «Mode changes»)."""

    def __init__(self, current: int) -> None:
        super().__init__(current)
        self.current = current


class UnknownDependency(ValueError):
    """A task named as a dependency does not exist."""


class ProposalGone(ValueError):
    """The edit kept aside was taken, withdrawn or overtaken before this."""


class TaskClaimConflict(ValueError):
    """A competing claim or completion won before this write acquired the lock."""


SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind         TEXT NOT NULL,
    room         TEXT,
    sender       TEXT NOT NULL,
    recipient    TEXT,
    sender_id    TEXT,
    recipient_id TEXT,
    ts           TEXT NOT NULL,
    payload      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_room ON events(room, seq);

CREATE TABLE IF NOT EXISTS shared_skill_files (
    skill_id TEXT PRIMARY KEY,
    files TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS shared_skills (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    content TEXT NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(owner_id, name)
);

CREATE TABLE IF NOT EXISTS worker_deliveries (
    sender_id TEXT NOT NULL,
    delivery_key TEXT NOT NULL,
    seq INTEGER NOT NULL REFERENCES events(seq),
    PRIMARY KEY (sender_id, delivery_key)
);

CREATE TABLE IF NOT EXISTS participants (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE,
    token_hash TEXT NOT NULL UNIQUE,
    is_host    INTEGER NOT NULL DEFAULT 0,
    joined_at  REAL NOT NULL,
    last_seen  REAL NOT NULL,
    revoked    INTEGER NOT NULL DEFAULT 0,
    meta       TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS participant_names (
    name           TEXT PRIMARY KEY,
    participant_id TEXT NOT NULL,
    claimed_at     REAL NOT NULL
);

-- Orchestration operations (docs/orchestration-protocol.md). One row per
-- deliberate request, committed in the SAME transaction as the event that
-- announces it (`seq`), so a row without its event or an event without its row
-- cannot exist. `op_id` is unique in the session, not merely per issuer: a
-- status names the request it reports on by bare `op_id` (`body.of`), and two
-- issuers holding one id would make that reference ambiguous. `machine_id` is
-- the machine that owns the request, fixed at commit — a status is checked
-- against what was agreed then, not re-derived from a roster that may have
-- moved since. `payload` is left empty: the operation itself is in its event
-- (`seq`), which is never pruned, and a row here exists to answer retries and
-- place statuses — at about 300 bytes rather than up to 16 KiB.
CREATE TABLE IF NOT EXISTS operations (
    op_id      TEXT PRIMARY KEY,
    issuer_id  TEXT NOT NULL,
    kind       TEXT NOT NULL,
    digest     TEXT NOT NULL,
    payload    TEXT NOT NULL,
    seq        INTEGER NOT NULL,
    machine_id TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    outcome    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS operations_expiry ON operations(expires_at);

-- A task's owner said it is done; nobody independent has checked yet (S2.2,
-- 4.3 «Verify and close»). Its own table rather than a column on `tasks`, so a
-- legacy session — which never reports, only completes — reads exactly the
-- rows it always read. `on_revision` is the task's `updated_at` written by the
-- report: a verification is of THAT revision, and any later change to the task
-- deletes this row (`upsert_task`), because what was reported is no longer
-- what is there.
CREATE TABLE IF NOT EXISTS task_reviews (
    task_id          TEXT PRIMARY KEY,
    state            TEXT NOT NULL,
    reported_by      TEXT NOT NULL,
    reported_by_name TEXT NOT NULL DEFAULT '',
    on_revision      REAL NOT NULL,
    evidence         TEXT NOT NULL DEFAULT '[]',
    note             TEXT NOT NULL DEFAULT '',
    reported_at      REAL NOT NULL
);

-- What a task waits for (S2.3 / dashboard). Its own table, so a task with no
-- dependencies — every task before this build — reads exactly as it did.
-- Written once, at propose, inside the insert's lock: a dependency can only
-- name a task that already exists, so no cycle can be formed.
CREATE TABLE IF NOT EXISTS task_deps (
    task_id    TEXT NOT NULL,
    depends_on TEXT NOT NULL,
    PRIMARY KEY (task_id, depends_on)
);

-- The session's policy, one row per REVISION, never updated in place: the
-- current policy is the highest revision, and a queued action records the
-- revision it was checked under so it can be revalidated if a newer one lands
-- (4.3 «Mode changes»). NO ROW AT ALL is a legacy session — one created before
-- this build — which keeps its old behaviour until upgraded on purpose.
-- `body` is the rest of the policy record (S2.9), JSON.
CREATE TABLE IF NOT EXISTS session_policy (
    revision        INTEGER PRIMARY KEY,
    mode            TEXT NOT NULL,
    orchestrator_id TEXT NOT NULL DEFAULT '',
    set_by          TEXT NOT NULL DEFAULT '',
    set_at          REAL NOT NULL,
    body            TEXT NOT NULL DEFAULT '{}'
);

-- What each participant said about itself at connection time (plan 4.6), and
-- the session's ROSTER REVISION: `rev` is a session-wide counter, taken as
-- MAX(rev)+1 inside the writing transaction, bumped whenever a participant's
-- capabilities, its published skill list or its membership changes. A reader
-- that remembers the highest `rev` it has seen asks only for what moved since;
-- a late arrival reads everything once from 0. `doc` is NULL for a row that
-- exists only because a skill list (posted by a client that predates
-- capabilities) changed.
CREATE TABLE IF NOT EXISTS capabilities (
    participant_id TEXT PRIMARY KEY,
    doc            TEXT,
    rev            INTEGER NOT NULL,
    updated_at     REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS capabilities_rev ON capabilities(rev);

-- The op_ids of operations pruned from the table above: enough to refuse a
-- retry that arrives after its record is gone as EXPIRED, instead of reading
-- it as a new request and recording — and executing — it a second time.
CREATE TABLE IF NOT EXISTS operation_ids (
    op_id      TEXT PRIMARY KEY,
    issuer_id  TEXT NOT NULL,
    expires_at REAL NOT NULL,
    retired_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS operation_ids_retired ON operation_ids(retired_at);

CREATE TABLE IF NOT EXISTS invites (
    code_hash  TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    expires_at REAL,
    max_uses   INTEGER NOT NULL DEFAULT 0,
    uses       INTEGER NOT NULL DEFAULT 0
);

-- Up to which row the rooms were made that a hub before 2.5.2 took words, tasks
-- and files for without there being one (`_make_the_rooms_in_use`).
CREATE TABLE IF NOT EXISTS rooms_in_use (
    one    INTEGER PRIMARY KEY CHECK (one = 1),
    events INTEGER NOT NULL,
    tasks  INTEGER NOT NULL,
    files  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS rooms (
    name       TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    private    INTEGER NOT NULL DEFAULT 0,
    -- WHO MADE IT, by participant id: the name above is a label its owner can
    -- change and somebody else can then take (review R2).
    creator_id TEXT NOT NULL DEFAULT ''
);

-- WHO IS IN A PRIVATE ROOM (S2.8). A room with no rows here and `private` 0 —
-- every room before this build, and every room created without asking for
-- privacy — is everyone's, which is today's behaviour. `since_seq` is the
-- log position at which the member was added: a member sees the room from
-- there on, never what was said in it before they were let in.
CREATE TABLE IF NOT EXISTS room_members (
    room           TEXT NOT NULL,
    participant_id TEXT NOT NULL,
    since_seq      INTEGER NOT NULL,
    added_by       TEXT NOT NULL DEFAULT '',
    added_at       REAL NOT NULL,
    PRIMARY KEY (room, participant_id)
);

CREATE TABLE IF NOT EXISTS files (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    size       INTEGER NOT NULL,
    sha256     TEXT NOT NULL,
    sender     TEXT NOT NULL,
    recipient  TEXT,
    room       TEXT,
    created_at REAL NOT NULL,
    acked_at   REAL,
    acked_by   TEXT,
    state      TEXT NOT NULL DEFAULT 'available'
);

-- WHO A ROOM FILE IS WAITING FOR. A file addressed to one person has one
-- collector and `files.acked_by` is enough; a file shared with a room has as
-- many as were in the session when it was sent, and the blob stays until each
-- of them has it. One row per awaited participant, written at send time with
-- `collected_at` NULL and filled in by their ack — so one who acks twice
-- changes nothing. A participant who joins afterwards may still fetch it and
-- gets a row when they do, marked `awaited` 0: the history says they have it,
-- and they hold nothing up and complete nothing.
CREATE TABLE IF NOT EXISTS file_collections (
    file_id        TEXT NOT NULL,
    participant_id TEXT NOT NULL,
    collected_at   REAL,
    awaited        INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (file_id, participant_id)
);

CREATE TABLE IF NOT EXISTS tasks (
    id         TEXT PRIMARY KEY,
    title      TEXT NOT NULL,
    state      TEXT NOT NULL,
    owner      TEXT,
    room       TEXT,
    created_by TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    detail     TEXT NOT NULL DEFAULT '',
    batch      TEXT
);

-- A PROJECT IS A BUNDLE OF TASKS THAT BELONGS TO SOMEBODY. A batch is a
-- denominator — a set of work whose completion everybody watches as one figure
-- — and a project is the opposite kind of grouping: it names WHOSE the work is
-- and what it is for, and it outlives the batch a given task happened to be
-- proposed in. A task may belong to no project at all; most do not.
--
-- `owner` is the participant the project belongs to, and it is nullable on
-- purpose: a project may be proposed before anybody has agreed to take it, and
-- handing it to whoever typed the command would put half the board under the
-- host's name by accident.
--
-- An earlier version of this comment said a project without an owner is «a
-- folder» and that an assignment «is what the board was missing». Both
-- overstate. Tasks already carry owners, so assignment was not missing —
-- GROUPING was, and a grouping that nobody has claimed yet is a perfectly
-- ordinary thing for a board to hold. The owner is what a project can carry
-- that a batch cannot, not a condition of its existing.
CREATE TABLE IF NOT EXISTS projects (
    id         TEXT PRIMARY KEY,
    title      TEXT NOT NULL,
    detail     TEXT NOT NULL DEFAULT '',
    owner      TEXT,
    owner_id   TEXT,
    created_by TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    -- AN EXIT THAT IS NOT `delete`. Until this existed the only way to retire
    -- a finished project destroyed its comments, which are the one thing here
    -- that cannot be reconstructed — so `delete` was doing two jobs, and the
    -- 403 on it was the last line of defence rather than a rare one. One
    -- nullable stamp, no transitions to get wrong: set it and the project
    -- leaves the listing; clear it and it is back, with everything it held.
    archived_at REAL
);

-- ONE TABLE FOR BOTH, KEYED BY WHAT IT IS ABOUT. A comment on a project and a
-- comment on a task are the same act with the same fields, and two tables
-- would mean two readers, two writers and two chances for them to disagree
-- about ordering. `subject` says which kind, and is checked rather than
-- trusted: it arrives from a request.
CREATE TABLE IF NOT EXISTS comments (
    id         TEXT PRIMARY KEY,
    -- CHECKED, because `delete_project` sweeps `subject='project'` as a bare
    -- literal: any caller spelling it differently leaves comments behind every
    -- delete, permanently and invisibly. Also checked in `add_comment`, since
    -- a constraint added here reaches new databases only.
    subject    TEXT NOT NULL CHECK (subject IN ('project','task')),
    subject_id TEXT NOT NULL,
    author     TEXT NOT NULL,
    text       TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_comments_subject
    ON comments(subject, subject_id, created_at);

-- A TASK HAS AS MANY PULL REQUESTS AS THE WORK TOOK. One column was the first
-- shape considered and it is wrong: a task split across a fix and its test, or
-- reworked after review, carries two or three, and a single column would have
-- meant the second silently replacing the first.
--
-- Keyed by URL rather than by number, because the number alone is ambiguous
-- across repositories — #12 in two forks is two pull requests — and the URL is
-- the thing a reader can actually open. The number is kept beside it for the
-- rendering, where «#12» is what anybody says out loud.
CREATE TABLE IF NOT EXISTS task_prs (
    task_id  TEXT NOT NULL,
    url      TEXT NOT NULL,
    number   INTEGER,
    added_by TEXT NOT NULL,
    added_at REAL NOT NULL,
    PRIMARY KEY (task_id, url)
);
CREATE INDEX IF NOT EXISTS idx_task_prs_task ON task_prs(task_id, added_at);

CREATE TABLE IF NOT EXISTS batches (
    id        TEXT PRIMARY KEY,
    name      TEXT NOT NULL,
    state     TEXT NOT NULL DEFAULT 'open',
    opened_by TEXT NOT NULL,
    opened_at REAL NOT NULL,
    closed_at REAL
);
-- ONE OPEN BATCH, ENFORCED HERE AND NOT ONLY CHECKED ABOVE. Two agents can
-- open a batch in the same instant, and a read-then-insert would let both
-- through: from then on each new task joins one denominator or the other,
-- while both agents believe they are watching one shared figure.
CREATE UNIQUE INDEX IF NOT EXISTS idx_one_open_batch
    ON batches(state) WHERE state = 'open';
"""
# The index on tasks.batch is NOT here. This script runs before the migration,
# and on a database written before batches existed the column does not exist
# yet — `CREATE INDEX` on a missing column raises and takes the whole hub down
# on start-up. It is created in `_migrate`, once the column is certain.


#: What a comment can be about. One place, because `delete_project` sweeps by
#: this literal and a second spelling would strand rows nothing ever collects.
COMMENT_SUBJECTS = frozenset({"project", "task"})


def normalise_pr_url(url: str) -> str:
    """One spelling of one pull request, so one row holds it.

    A trailing slash is the whole of it in practice: `…/pull/12` and
    `…/pull/12/` are the same page, arrive from different places, and were two
    rows keyed by the raw string — so a task showed its pull request twice and
    `pr-remove` on the other spelling found nothing to remove.
    """
    return (url or "").strip().rstrip("/")


class ArchivedProject(LookupError):
    """A task was filed under a project that has been retired.

    New work under an archived project would leave the default listing the
    moment it was written — invisible to the person the project belongs to,
    which is the failure `UnknownProject` also exists to prevent. Tasks already
    inside an archived project are untouched; this refuses only ADDING to one.
    Raised inside the lock for the same reason `UnknownProject` is.
    """


class UnknownProject(LookupError):
    """A task or a comment named a project that is not there.

    RAISED FROM INSIDE THE LOCK, which is the whole reason it exists. Checking
    with `get_project` and then writing leaves an `await` between the two, and
    a `delete_project` landing in that window files work under a project that
    no longer exists — invisible on the board and unfindable by the person it
    was for. `join_open_batch` was moved inside the lock for the identical
    reason; see `upsert_task`.
    """


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_participant_id() -> str:
    return "p_" + uuid.uuid4().hex[:12]


@dataclass
class Participant:
    id: str
    name: str
    is_host: bool
    joined_at: float
    last_seen: float
    revoked: bool
    meta: dict[str, Any]


class Store:
    #: For a store built with `__new__` by a test that sets only what its case
    #: needs: every file is term 1 until a handoff moves it.
    term = 1
    #: Set where the session is another host's and this file could not be marked so (`host_role.let_go`).
    gave_up = False

    def __init__(self, path: Path | str, record: Any = None) -> None:
        """`record`: an `ordered.Record`, whose machines then have each write before it is one. Nothing in collab gives it
        (H6.5); without it the connection is SQLite's own, as ever."""
        self._record = record
        self.path = str(path)
        if self.path != ":memory:":
            private_folder(Path(self.path).parent)
        self._lock = threading.Lock()
        # THE BOARD, READ ONCE PER CHANGE. Every roster read — each daemon's,
        # several times a second in a busy session — built the whole task list
        # and the batch's tasks from SQL rows again: measured on a scratch hub
        # with 500 tasks and five participants, `tasks` and `batch_tasks` were
        # 43 s of the hub's profile in ten minutes, for a board that changed
        # once for every ten reads. Rows are kept per query, valid while
        # neither THIS connection has written a task (`_task_rev`, bumped on
        # every task write below) nor ANY other connection has committed
        # (`PRAGMA data_version`, which SQLite moves for exactly that).
        self._task_rev = 0
        self._task_rows: dict[tuple, tuple[tuple[int, int], list[dict[str, Any]]]] = {}
        self._db = sqlite3.connect(private_db(self.path), check_same_thread=False) if record is None else record.connect(self.path)
        self._db.row_factory = sqlite3.Row
        # A FILE THAT IS BEING MADE IS MADE IN NINE COMMITS. Each table, column and trigger had one of its own, 286 of them with 552
        # calls to fsync, and `collab host` stood still for them, once for each session: 1.4 s on an ordinary disk, 14 s on
        # a slow one (2026-12-27), behind a screen that said «nothing has started». ONLY OF A NEW FILE. One that has tables may be another
        # host's, whose fence refuses part of what follows and must keep the columns it was given before that; and somebody may be writing to it.
        new = record is None and self._db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone() is None
        with self._lock:
            # Goals (S2.3) keep their schema beside the code that writes them;
            # imported here, at first use, because that module imports this one.
            from .goal_parts import SCHEMA as PARTS_SCHEMA
            from .goals import SCHEMA as GOALS_SCHEMA
            from .intake import SCHEMA as INTAKE_SCHEMA
            from .report_budget import SCHEMA as REPORT_BUDGET_SCHEMA
            from .memory import SCHEMA as MEMORY_SCHEMA
            from .remote_launch import SCHEMA as REMOTE_LAUNCH_SCHEMA
            from .launch_invites import SCHEMA as LAUNCH_INVITES_SCHEMA
            from .remote_launch_grants import SCHEMA as LAUNCH_GRANTS_SCHEMA
            from .review import SCHEMA as REVIEW_SCHEMA
            from .budget import SCHEMA as BUDGET_SCHEMA
            from .decisions import SCHEMA as DECISIONS_SCHEMA
            from .thread_disputes import SCHEMA as THREADS_SCHEMA
            from .excerpts import SCHEMA as EXCERPTS_SCHEMA
            # A goal_revisions table from a development build before digests
            # were stored gets the column first, or the index below fails.
            if "goal_revisions" in {r[0] for r in self._db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")} and \
                    "digest" not in self._columns("goal_revisions"):
                self._db.execute("ALTER TABLE goal_revisions ADD COLUMN digest TEXT NOT NULL DEFAULT ''")
            # 3.0: how long a report waited before it was made. WITH A DEFAULT, for a 2.5 that opens this file again and names no such column.
            if (reports := self._columns("goal_reports")) and "held_s" not in reports:
                for column in ("held_s", "held_least"):
                    self._db.execute(f"ALTER TABLE goal_reports ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0")
            self._db.executescript(("BEGIN IMMEDIATE;" if new else "") + SCHEMA + skill_approval_policy.SCHEMA + GOALS_SCHEMA + PARTS_SCHEMA
                                   + INTAKE_SCHEMA + REPORT_BUDGET_SCHEMA
                                   + MEMORY_SCHEMA + REMOTE_LAUNCH_SCHEMA + LAUNCH_INVITES_SCHEMA + LAUNCH_GRANTS_SCHEMA + REVIEW_SCHEMA
                                   + DECISIONS_SCHEMA + BUDGET_SCHEMA
                                   + THREADS_SCHEMA + EXCERPTS_SCHEMA + (";COMMIT;" if new else ""))
            # WHO CARRIES A REQUEST OUT (S2.6), on its ledger row: a ledger
            # from before it gets the column, empty, which admits nobody new.
            if "executor_id" not in self._columns("operations"):
                self._db.execute("ALTER TABLE operations ADD COLUMN executor_id TEXT NOT NULL"
                                 " DEFAULT ''")
            # The event each revision and each arrival of evidence came with
            # (R3.3), on tables from before it was kept.
            for table in ("goal_revisions", "goal_evidence_arrivals"):
                if "seq" not in self._columns(table):
                    self._db.execute(f"ALTER TABLE {table} ADD COLUMN seq INTEGER NOT NULL DEFAULT 0")
            # What a dispute is about, and who opened it (R3.5), on disputes
            # from before each was kept.
            for column, kind in (("proposed", "TEXT NOT NULL DEFAULT '{}'"),
                                 ("thread", "TEXT NOT NULL DEFAULT ''"),
                                 ("opened_by", "TEXT NOT NULL DEFAULT ''"),
                                 ("opened_at", "REAL NOT NULL DEFAULT 0")):
                if column not in self._columns("disputes"):
                    self._db.execute(f"ALTER TABLE disputes ADD COLUMN {column} {kind}")
            # How a reviewer came to be one (R3.2), on assignments from before
            # it was kept: empty, so the next confirmation writes it.
            if "coverage" not in self._columns("review_assignments"):
                self._db.execute("ALTER TABLE review_assignments ADD COLUMN coverage TEXT NOT NULL"
                                 " DEFAULT ''")
            # WAL before the migration, not after: the back-fills below are DML,
            # sqlite3 opens an implicit transaction for them, and journal_mode
            # cannot change inside one.  Run after, the pragma quietly does
            # nothing and every migrated session stays on the rollback journal.
            self._db.execute("PRAGMA journal_mode=WAL")
            # Deleted content overwritten where SQLite can do it cheaply (FAST:
            # in pages already being written, no extra IO). A remote review's
            # argv and cwd, cleared at consume, decline and expiry, should not
            # linger readable in freed pages of hub.db.
            self._db.execute("PRAGMA secure_delete=FAST")
            # A FILE THAT DOES NOT HOLD AUTHORITY IS OPENED, NOT UPGRADED
            # (H6.1). Frozen for a handoff, relinquished, or a copy: its fence
            # refuses the back-fills below, as it must. A restart on the same
            # build has nothing to back-fill and never gets here; a newer
            # build meeting such a file leaves its rows as they are and says
            # nothing changed, instead of failing to open a session that can
            # still be read.
            try:
                if new:
                    self._db.execute("BEGIN IMMEDIATE")
                self._migrate_and_backfill()
                if new:
                    self._db.commit()
            except sqlite3.IntegrityError as exc:
                from . import authority
                if not authority.refused(exc):
                    raise
                self._db.rollback()
            except BaseException:
                if new:                 # held open, it kept everybody else out of the file
                    self._db.rollback()
                raise
            # The row that says which term this file is and whether it may be
            # written, and the triggers that hold every table to it. LAST, so
            # every table made above is covered; `fence()` covers the ones
            # other modules make after the store is open.
            from . import authority
            authority.install(self._db, new=new)
            self._db.commit()
            #: The file's term, kept for readers that must not wait on the
            #: lock (`GET /identity`). Set here and in `move_authority`, the
            #: only place it moves.
            self.term = authority.read(self._db)["term"]
        if record is not None:
            record.attach(self)

    def forget_what_was_read(self) -> None:
        """Drop what is kept from one read to the next, under the lock: rows came into this file by this connection and by no
        method of this class. `PRAGMA data_version` does not move for one's own commits, and the counters below move where a
        method writes: a private room that came in that way was readable by everybody until the next one was made."""
        self._task_rev += 1
        self._task_rows.clear()
        self._rooms_rev = getattr(self, "_rooms_rev", 0) + 1
        self._rooms_cache = None

    def _migrate_and_backfill(self) -> None:
        self._migrate()
        from .thread_disputes import catch_up
        catch_up(self._db)
        # A TASK'S ROOM HAD NO LIMIT, and every task is in everybody's roster. Cut
        # here and not where it is read: a dozen readers and the answers to those who
        # work on it carry the row. No room has such a name, so none is lost.
        self._db.execute("UPDATE tasks SET room=substr(room,1,?) WHERE length(room)>?", (LABEL_MOST, LABEL_MOST))
        self._make_the_rooms_in_use()
        # EVERY PARTICIPANT HAS A PLACE IN THE ROSTER REVISION. A session
        # from before capabilities has participants and no rows, and a
        # late arrival paging from 0 would see nobody — so the missing
        # rows are made here, once, in join order. Idempotent: a
        # participant that has a row keeps it.
        for row in self._db.execute(
                "SELECT id FROM participants WHERE id NOT IN"
                " (SELECT participant_id FROM capabilities) ORDER BY joined_at").fetchall():
            self._db.execute(
                "INSERT INTO capabilities (participant_id, doc, rev, updated_at)"
                " VALUES (?, NULL, ?, ?)", (row["id"], self._next_roster_rev(), time.time()))
        # Identity columns may not exist until migration of an old DB.
        # Bound skill-policy history scans by their actual routing pair.
        self._db.execute("CREATE INDEX IF NOT EXISTS idx_events_pair_seq ON events(sender_id,recipient_id,seq)")
        self._db.execute("CREATE INDEX IF NOT EXISTS idx_events_pair_kind_seq ON events(sender_id,recipient_id,kind,seq)")
        self._db.commit()

    def _make_the_rooms_in_use(self) -> None:
        """An open room for each name that something stands in and that nobody made.

        UP TO 2.5.1 A ROOM WAS THERE BY BEING NAMED, and everybody read it. None is
        any more, so a kept session's own «adhoc» would have been refused as one
        that there is not, with its tasks and files still on the board.

        EACH ROW IS LOOKED AT ONCE: the marks say how far. They are marks and no
        flag, for a session may go back to an older hub, which takes such names
        again, and come here once more.

        NOT MADE: a name longer than one may be, and one that differs from a PRIVATE
        room's in nothing but its case or the spaces around it. That one is a
        mistyped name, and stood from then on in everybody's list looking like the
        private room. And never by a message to one member: a name beside it was
        nobody's business but theirs.

        THE HOST IS TOLD WHICH (`rooms_in_use`): a slip from before is among them."""
        row = self._db.execute("SELECT events, tasks, files FROM rooms_in_use").fetchone()
        seen = tuple(row) if row is not None else (0, 0, 0)
        now = tuple(self._db.execute(f"SELECT COALESCE(MAX({key}), 0) FROM {table}").fetchone()[0]
                    for table, key in (("events", "seq"), ("tasks", "rowid"), ("files", "rowid")))
        if seen == now:
            return
        found: list[str] = []
        made = {r[0] for r in self._db.execute("SELECT name FROM rooms")}
        private = {r[0].strip().casefold() for r in self._db.execute("SELECT name FROM rooms WHERE private=1")}
        to_all = "recipient IS NULL AND recipient_id IS NULL"
        for table, key, after, only in (("events", "seq", seen[0], to_all), ("tasks", "rowid", seen[1], "1"), ("files", "rowid", seen[2], to_all)):
            # The names first, off the index where there is one, and only of a new one whether it was said to all.
            for (name,) in self._db.execute(f"SELECT DISTINCT room FROM {table} WHERE {key} > ?", (after,)).fetchall():
                if (not isinstance(name, str) or not name or name in made or len(name) > LABEL_MOST or name.strip().casefold() in private
                        or self._db.execute(f"SELECT 1 FROM {table} WHERE room=? AND {key} > ? AND {only} LIMIT 1", (name, after)).fetchone() is None):
                    continue
                self._db.execute("INSERT OR IGNORE INTO rooms (name, created_at, created_by, private, creator_id) VALUES (?,?,'',0,'')", (name, time.time()))
                made.add(name)
                found.append(name)
        if (named := [name for name in found if name != DEFAULT_ROOM]) and self.path != ":memory:":
            # TOLD TO THE HOST, once: before the commit, so that an end between the two writes it again and not never.
            from .. import rooms_in_use
            try:
                rooms_in_use.note(Path(self.path).parent, named)
            except OSError as exc:
                logger.warning("%s (this could not be kept for the next command: %s)", rooms_in_use.words(named), exc.strerror or exc)
        # WRITTEN WHERE IT SAVES A LOOK, and not at each open: `collab url` opens this file beside a running hub, and only read it.
        if found or row is None or now[0] - seen[0] > 10_000:
            self._db.execute("INSERT OR REPLACE INTO rooms_in_use (one, events, tasks, files) VALUES (1,?,?,?)", now)

    def _columns(self, table: str) -> set[str]:
        return {row["name"] for row in self._db.execute(f"PRAGMA table_info({table})")}

    def _migrate(self) -> None:
        """Bring a database written by an older collab up to the current shape.

        ``CREATE TABLE IF NOT EXISTS`` leaves an existing table exactly as it
        was, so a session recorded before identity moved from names to ids has
        no ``id`` column and every read of it fails. Sessions are meant to be
        resumable — a conversation from last month should still open — so the
        missing pieces are added and backfilled rather than the session being
        written off.
        """
        if "asked_at" not in self._columns("review_issues"):
            self._db.execute("ALTER TABLE review_issues ADD COLUMN asked_at REAL")
        columns = self._columns("task_prs")
        for field in ("reviewed_sha", "tested_sha", "head_sha", "reviewed_by", "tested_by", "head_observed_by"):
            if field not in columns:
                self._db.execute(f"ALTER TABLE task_prs ADD COLUMN {field} TEXT")
        for field in ("reviewed_at", "tested_at", "head_observed_at"):
            if field not in columns:
                self._db.execute(f"ALTER TABLE task_prs ADD COLUMN {field} REAL")
        now = time.time()
        # Retention (#135). Only these two: the file's sender and recipient ids
        # have their own migration below, from authenticated events, and adding
        # those columns here first would skip it.
        file_columns = self._columns("files")
        for column, declaration in (("kept", "INTEGER NOT NULL DEFAULT 0"),
                                    ("source", "TEXT NOT NULL DEFAULT ''")):
            if column not in file_columns:
                self._db.execute(f"ALTER TABLE files ADD COLUMN {column} {declaration}")

        # Identity used to be the display name. Give everyone an id, and record
        # the name they hold so references to it still resolve.
        people = self._columns("participants")
        if people and "id" not in people:
            self._db.execute("ALTER TABLE participants ADD COLUMN id TEXT")
            for row in self._db.execute("SELECT name FROM participants").fetchall():
                pid = new_participant_id()
                self._db.execute(
                    "UPDATE participants SET id=? WHERE name=?", (pid, row["name"]))
                self._db.execute(
                    "INSERT OR REPLACE INTO participant_names"
                    " (name, participant_id, claimed_at) VALUES (?,?,?)",
                    (row["name"], pid, now),
                )

        # A name freed by `collab kick` was still held by the revoked row, and
        # `participants.name` is UNIQUE — so rejoining under a name you had
        # used before raised IntegrityError inside the request and reached the
        # agent as a bare HTTP 500. Sessions already carrying those rows would
        # keep refusing those names for as long as they live, so the names are
        # released here rather than only for sessions started from now on.
        if self._columns("participants"):
            freed = self._db.execute(
                "SELECT id, name FROM participants WHERE revoked = 1"
                " AND name NOT LIKE '%~%'"
            ).fetchall()
            for row in freed:
                self._db.execute(
                    "UPDATE participants SET name = ? WHERE id = ?",
                    (f"{row['name']}~{str(row['id'])[2:10]}", row["id"]),
                )

        # Old private history has no durable principal evidence. Today's
        # participant_names entry may be a replacement who took the old name;
        # treating an unresolved recipient as NULL also made it room-public.
        # Preserve the private boundary with a non-participant sentinel instead
        # of assigning historical secrets to today's label holder. Host-side
        # recovery requires explicit provenance, not a replay-time name lookup.
        events = self._columns("events")
        added = []
        if events:
            added = [col for col in ("sender_id", "recipient_id") if col not in events]
            for col in added:
                self._db.execute(f"ALTER TABLE events ADD COLUMN {col} TEXT")
            self._db.execute(
                "UPDATE events SET recipient_id='unresolved:legacy-private'"
                " WHERE recipient IS NOT NULL AND recipient<>''"
                " AND (recipient_id IS NULL OR recipient_id='')")

        # File labels were re-resolved at each download: after bob renamed,
        # another participant taking «bob» inherited his private uploads. Freeze
        # identities once. Recover old rows only from an already ID-bearing
        # shared event, never from today's mutable name map. Missing/conflicting
        # evidence stays NULL and private authorization fails closed. Do not
        # retry this migration at each open after names have changed again.
        if self._columns("rooms") and "private" not in self._columns("rooms"):
            # Every room an older hub made is everyone's: the default, kept.
            self._db.execute("ALTER TABLE rooms ADD COLUMN private INTEGER NOT NULL DEFAULT 0")
        if self._columns("rooms") and "creator_id" not in self._columns("rooms"):
            self._db.execute("ALTER TABLE rooms ADD COLUMN creator_id TEXT NOT NULL DEFAULT ''")
        if "handoff_to" not in self._columns("tasks"):
            # A task offered to a participant, who accepts it with `claim`.
            self._db.execute("ALTER TABLE tasks ADD COLUMN handoff_to TEXT")
        file_columns = self._columns("files")
        missing_file_ids = [key for key in ("sender_id", "recipient_id") if key not in file_columns]
        for key in missing_file_ids:
            self._db.execute(f"ALTER TABLE files ADD COLUMN {key} TEXT")
        if missing_file_ids and events and not added:
            self._db.execute("""
                CREATE TEMP TABLE file_identity_migration AS
                SELECT json_extract(payload, '$.body.id') AS file_id,
                       MIN(sender_id) AS sender_id, MIN(recipient_id) AS recipient_id
                  FROM events
                 WHERE kind='file' AND json_valid(payload)
                   AND json_extract(payload, '$.body.action')='shared'
                 GROUP BY json_extract(payload, '$.body.id')
                HAVING COUNT(*)=COUNT(sender_id) AND MIN(sender_id)=MAX(sender_id)
                   AND (COUNT(recipient_id)=0 OR
                        (COUNT(*)=COUNT(recipient_id) AND MIN(recipient_id)=MAX(recipient_id)))
            """)
            for key in missing_file_ids:
                self._db.execute(f"""
                    UPDATE files SET {key}=(SELECT {key} FROM file_identity_migration m
                                            WHERE m.file_id=files.id)
                     WHERE {key} IS NULL
                """)
            self._db.execute("DROP TABLE file_identity_migration")

        # A batch is a denominator: which tasks it holds is the whole of what
        # is being counted. A session recorded before batches existed has a
        # `tasks` table with no such column, and every task read from it —
        # `collab task list`, the roster snapshot, the hub's own start-up —
        # fails on the missing name rather than on anything the user did.
        #
        # Left NULL rather than back-filled into some invented batch. Those
        # tasks predate every batch there is, and putting them in one would
        # invent a denominator nobody agreed to and report a percentage for
        # work that was never scoped as a batch.
        tasks = self._columns("tasks")
        if tasks and "batch" not in tasks:
            self._db.execute("ALTER TABLE tasks ADD COLUMN batch TEXT")
        if self._columns("tasks"):
            self._db.execute(
                "CREATE INDEX IF NOT EXISTS idx_tasks_batch ON tasks(batch)")

        # A task may belong to a project, and a session recorded before
        # projects existed has no such column — the same failure the `batch`
        # back-fill above exists for, and the same answer: add it, leave it
        # NULL, invent nothing. A task written before projects belongs to none,
        # and assigning it to one on the strength of who happened to own it
        # would be inventing an assignment nobody made.
        if tasks and "project" not in tasks:
            self._db.execute("ALTER TABLE tasks ADD COLUMN project TEXT")

        # WHEN A TASK WAS FINISHED, which `updated_at` cannot say. That column
        # is the task's revision stamp: it moves on every upsert, and releasing
        # a project moves it for every task the project held, completed ones
        # included — so a batch ETA drawn from it would see a whole batch
        # «finish» in the instant somebody deleted a project. The batch's pace
        # (`collab.batch.pace`) is measured off this column and nothing else.
        #
        # LEFT NULL for tasks finished before it existed, the same «invent
        # nothing» answer as `batch` and `project` above. Those completions
        # still count towards the batch's done figure; they are simply not
        # counted into its rate — exactly how cc-progress treats `--done`
        # work that was finished before the bar was watching.
        if tasks and "completed_at" not in tasks:
            self._db.execute("ALTER TABLE tasks ADD COLUMN completed_at REAL")

        made = self._columns("projects")
        # A project written before it could be retired has no `archived_at`.
        # NULL is the right back-fill: nothing was retired before retiring
        # existed. Independent of the owner's id below; `made` is a snapshot
        # of the columns before either ALTER, and each asks about its own.
        if made and "archived_at" not in made:
            self._db.execute("ALTER TABLE projects ADD COLUMN archived_at REAL")
        if made and "owner_id" not in made:
            self._db.execute("ALTER TABLE projects ADD COLUMN owner_id TEXT")
        if made and "created_by_id" not in made:
            # Project IDs can be deleted and reused, and event publication can
            # lag the row write. Neither a first/last event nor wall time proves
            # the surviving incarnation's creator. Leave legacy ACLs unresolved.
            self._db.execute("ALTER TABLE projects ADD COLUMN created_by_id TEXT")
        if tasks and "owner_id" not in tasks:
            # A last recorded claim may precede a committed but unannounced
            # newer claim. Today's label and old events cannot fill that gap.
            self._db.execute("ALTER TABLE tasks ADD COLUMN owner_id TEXT")
        if self._columns("tasks"):
            self._db.execute(
                "CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project)")

        # HOW MANY THINGS HAVE BEEN SAID is one kind out of the fattest table
        # in the schema, and `events` has no index on `kind`. Without one the
        # count is a scan of every row — payloads included, because the rows
        # live in the table b-tree — and it is read on the snapshot path, which
        # every join and every client's refresh goes through, under the lock
        # that every append wants.
        #
        # Measured on this machine over events sized as this hub writes them,
        # six chat to four of everything else:
        #
        #     10k events (4.3 MB):    1.08 ms median, 1.9 ms worst
        #                   indexed:  0.18 ms median, 0.3 ms worst  (+0.1 MB)
        #     100k events (43 MB):   10.57 ms median, 20.8 ms worst
        #                   indexed:  1.08 ms median, 3.2 ms worst  (+1.4 MB)
        #
        # A tenth of the time for three per cent of the file, and that is with
        # a warm page cache — the scan is 43 MB of reads that a cold hub pays
        # in full. The write side is one short-TEXT b-tree insert per appended
        # event, against a row that already carries its whole payload.
        #
        # In `_migrate` rather than in SCHEMA so that a session recorded before
        # this existed gains it on its next open, like `idx_tasks_batch` above.
        if self._columns("events"):
            self._db.execute(
                "CREATE INDEX IF NOT EXISTS idx_events_kind ON events(kind)")

        # A file used to be collected ONCE: the first ack, whoever it came
        # from, unlinked the blob and wrote the collector into `files.acked_by`.
        # Collections now live in their own table, one row per awaited
        # participant, and every reader of «who has this» reads that table —
        # so the one collector an older session recorded is folded into it,
        # or the history would say nobody ever collected those files.
        #
        # The files still WAITING in an older session get no rows. Their
        # audience was never written down and cannot be reconstructed
        # honestly — whoever is in the session now is not who was there when
        # the file was sent — so they are served to anyone in the room and end
        # on their clock or by withdrawal, never on somebody's ack. See
        # `file_progress` for what an empty audience means.
        if self._columns("files"):
            self._db.execute(
                "INSERT OR IGNORE INTO file_collections"
                " (file_id, participant_id, collected_at)"
                " SELECT f.id, n.participant_id, f.acked_at"
                " FROM files f JOIN participant_names n ON n.name = f.acked_by"
                " WHERE f.acked_by IS NOT NULL")

    def publish_skill(self, owner_id: str, data: dict[str, Any]) -> dict[str, Any]:
        from ..skill_sharing import (MAX_OWNER_BYTES, MAX_PER_OWNER,
                                     MAX_ROOM_SKILLS, validate_publication)
        data = validate_publication(data)
        with self._lock:
            # The count and insert share a write transaction, including when
            # another process opens this hub DB. Concurrent uploads cannot
            # both see the last free slot and exceed the publication budget.
            self._db.execute("BEGIN IMMEDIATE")
            try:
                if self._db.execute("SELECT 1 FROM participants WHERE id=? AND revoked=0",
                                    (owner_id,)).fetchone() is None:
                    raise ValueError('only an active participant may publish a skill')
                old = self._db.execute("SELECT id, size_bytes FROM shared_skills WHERE owner_id=? AND name=?",
                                       (owner_id, data['name'])).fetchone()
                totals = self._db.execute("SELECT COUNT(*) AS n, COALESCE(SUM(size_bytes),0) AS bytes "
                                          "FROM shared_skills WHERE owner_id=?", (owner_id,)).fetchone()
                room = self._db.execute("SELECT COUNT(*) FROM shared_skills").fetchone()[0]
                if old is None and (totals['n'] >= MAX_PER_OWNER or room >= MAX_ROOM_SKILLS):
                    raise ValueError('shared skill inventory is full; withdraw a skill first')
                extra = sum(f['size_bytes'] for f in data.get('files', []))
                if totals['bytes'] - (old['size_bytes'] if old else 0) + data['size_bytes'] + extra > MAX_OWNER_BYTES:
                    raise ValueError('shared skills exceed the 512 KiB owner budget')
                skill_id = old['id'] if old else 'sk_' + uuid.uuid4().hex[:20]
                self._db.execute(
                    "INSERT INTO shared_skills VALUES (?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(owner_id,name) DO UPDATE SET description=excluded.description, "
                    "sha256=excluded.sha256, size_bytes=excluded.size_bytes, "
                    "content=excluded.content, updated_at=excluded.updated_at",
                    (skill_id, owner_id, data['name'], data['description'], data['sha256'],
                     data['size_bytes'] + extra, data['content'], time.time()),
                )
                self._db.execute("DELETE FROM shared_skill_files WHERE skill_id=?", (skill_id,))
                if data.get('files'):
                    self._db.execute("INSERT INTO shared_skill_files VALUES (?,?,?)",
                                     (skill_id, json.dumps(data['files']), data['manifest_sha256']))
                row = self._db.execute("SELECT s.*, p.name AS owner FROM shared_skills s "
                                       "JOIN participants p ON p.id=s.owner_id WHERE s.id=?",
                                       (skill_id,)).fetchone()
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise
        record = {key: value for key, value in dict(row).items() if key != 'content'}
        if data.get('files'):
            # Echoed so the publisher can tell this hub kept its files.
            record['manifest_sha256'] = data['manifest_sha256']
            record['files'] = [{k: f[k] for k in ('path', 'sha256', 'size_bytes')} for f in data['files']]
        return record

    def shared_skills(self, *, after: str = '', limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT s.id, s.owner_id, p.name AS owner, s.name, s.description, "
                "s.sha256, s.size_bytes, s.updated_at FROM shared_skills s "
                "JOIN participants p ON p.id=s.owner_id WHERE p.revoked=0 AND s.id > ? "
                "ORDER BY s.id LIMIT ?", (after, max(1, min(limit, 200))),
            ).fetchall()
        return [dict(row) for row in rows]

    def shared_skill(self, skill_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT s.*, p.name AS owner FROM shared_skills s JOIN participants p ON p.id=s.owner_id "
                "WHERE s.id=? AND p.revoked=0", (skill_id,),
            ).fetchone()
            extra = self._db.execute("SELECT files, manifest_sha256 FROM shared_skill_files WHERE skill_id=?",
                                     (skill_id,)).fetchone() if row else None
        if not row:
            return None
        record = dict(row)
        if extra:
            record['files'] = json.loads(extra['files'])
            record['manifest_sha256'] = extra['manifest_sha256']
        return record

    def withdraw_skill(self, skill_id: str, owner_id: str) -> bool:
        with self._lock:
            removed = self._db.execute("DELETE FROM shared_skills WHERE id=? AND owner_id=?",
                                       (skill_id, owner_id)).rowcount
            if removed:
                self._db.execute("DELETE FROM shared_skill_files WHERE skill_id=?", (skill_id,))
            self._db.commit()
        return bool(removed)

    def close(self) -> None:
        if self._record is not None:
            self._record.close()                # it writes in this file by threads of its own
        with self._lock:
            self._db.close()

    # --- events --------------------------------------------------------------

    def append(self, env: Envelope) -> Envelope:
        return self.append_once(env)[0]

    def append_once(self, env: Envelope) -> tuple[Envelope, bool]:
        """Persist before fan-out; retrying a durable worker reply is harmless.

        The sender identity comes from authentication, so another participant
        cannot suppress a reply by guessing its delivery key. The unique key
        and event commit together, including across independent hub handles.
        """
        key = (env.body or {}).get("collab_worker_delivery")
        # Chat replies and file announcements (key "file:<id>") are delivered once.
        dedup = env.kind in ("chat", "file") and env.sender_id and isinstance(key, str) and 0 < len(key) <= 128
        if not dedup:
            return self._append_keyed(env)

        def recorded(db: sqlite3.Connection) -> Envelope | None:
            return self._delivered(db, env.sender_id, key)

        def remember(db: sqlite3.Connection, seq: int) -> Envelope:
            db.execute("INSERT INTO worker_deliveries VALUES (?,?,?)",
                       (env.sender_id, key, seq))
            return env

        return self._append_keyed(env, recorded=recorded, remember=remember)

    @staticmethod
    def _delivered(db: sqlite3.Connection, sender_id: str, key: str) -> Envelope | None:
        row = db.execute(
            "SELECT e.payload FROM worker_deliveries d JOIN events e ON e.seq=d.seq "
            "WHERE d.sender_id=? AND d.delivery_key=?", (sender_id, key),
        ).fetchone()
        if not row:
            return None
        # The ORIGINAL as stored — perhaps by a hub before this
        # release, with the sender's machine in its stats. The
        # acknowledgements send only seq and ts, but whatever a
        # caller does with this object, it is the clean copy
        # (review of #178, friday).
        stored = Envelope.from_dict(json.loads(row[0]))
        stored.stats = public_stats(stored.stats)
        return stored

    def delivered(self, sender_id: str, key: str) -> Envelope | None:
        """What this sender delivered under this key, or None if nothing yet."""
        with self._lock:
            return self._delivered(self._db, sender_id, key)

    def _append_keyed(self, env: Envelope, *,
                      recorded: Callable[[sqlite3.Connection], Any] | None = None,
                      check: Callable[[sqlite3.Connection], None] | None = None,
                      remember: Callable[[sqlite3.Connection, int], Any] | None = None,
                      ) -> tuple[Any, bool]:
        """Append one event under an idempotency key, in ONE transaction.

        THE ONE PLACE AN EVENT IS WRITTEN UNDER A KEY, shared by worker
        replies (`append_once`) and operations (`append_operation`) rather than
        forked between them: the subtle parts — the write lock taken before the
        lookup, the event's payload written with its own seq, the approval
        policy's check and record, the rollback on any failure — are the same
        for both, and a second copy is a second place for one of them to rot.

        `recorded(db)` returns what was stored for this key before, or None;
        when it returns something, that is the answer and nothing is written.
        `check(db)` runs next, inside the same transaction, and refuses by
        raising — so what it read cannot change before the write it permits.
        `remember(db, seq)` records the key against the new event, and its
        return value is the answer for a first write (default: the event).
        """
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                if recorded is not None:
                    found = recorded(self._db)
                    if found is not None:
                        self._db.commit()
                        return found, False
                if check is not None:
                    check(self._db)
                skill_approval_policy.check(self._db, env)
                cur = self._db.execute(
                    "INSERT INTO events (kind, room, sender, recipient, sender_id,"
                    " recipient_id, ts, payload) VALUES (?,?,?,?,?,?,?,?)",
                    (env.kind, env.room, env.sender, env.to,
                     env.sender_id, env.to_id or ("unresolved:private" if env.to else None), env.ts, ""),
                )
                env.seq = int(cur.lastrowid)
                self._db.execute("UPDATE events SET payload=? WHERE seq=?",
                                 (json.dumps(env.to_dict()), env.seq))
                skill_approval_policy.record(self._db, env)
                if env.kind == KIND_CHAT and env.thread and not (env.to or env.to_id):
                    from .thread_disputes import wrote
                    wrote(self._db, env.room, env.thread, env.sender_id)
                answer: Any = env
                if remember is not None:
                    answer = remember(self._db, env.seq)
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise
        return answer, True

    # --- operations ------------------------------------------------------------

    def recorded_operation(self, op_id: str, issuer_id: str,
                           digest: str) -> dict[str, Any] | None:
        """The outcome recorded for this exact operation, or None if it was
        never recorded. Raises as `append_operation` would for the same id:
        `OperationExpired` past the retry window, `OperationConflict` for the
        same id with other content or from somebody else.

        ASKED FIRST, before any check the operation would meet if it were new
        (review H9): a retry is the question «did my request land», and the
        world having changed since — a pause, a spent launch budget that the
        retried op itself is counted in, a mode change — must not turn the
        answer into a refusal of something the hub already holds."""
        with self._lock:
            row = self._db.execute(
                "SELECT issuer_id, digest, outcome, expires_at FROM operations WHERE op_id=?",
                (op_id,)).fetchone()
            if row is None:
                if self._db.execute("SELECT 1 FROM operation_ids WHERE op_id=?",
                                    (op_id,)).fetchone():
                    raise OperationExpired(op_id)
                return None
        if float(row["expires_at"]) < time.time() - OPERATION_RETRY_WINDOW:
            raise OperationExpired(op_id)
        if row["issuer_id"] != issuer_id or row["digest"] != digest:
            raise OperationConflict(op_id)
        return json.loads(row["outcome"])

    def append_operation(self, env: Envelope, *, op: dict[str, Any], issuer_id: str,
                         digest: str, expires_at: float,
                         check: Callable[[sqlite3.Connection], str],
                         apply: Callable[[sqlite3.Connection], dict[str, Any]] | None = None,
                         ) -> tuple[dict[str, Any], bool]:
        """Record one operation and the event that announces it, together.

        Returns `(outcome, created)`. A retry — the same `op_id` from the same
        issuer with the same digest — returns the outcome recorded the first
        time and writes nothing, whatever has changed since: the answer to
        «did my request land» must not depend on when it is asked. The same
        `op_id` with different content, or from anybody else, raises
        `OperationConflict` without saying what the recorded one was.

        `check(db)` runs inside the transaction, after the retry lookup and
        before anything is written: it refuses by raising, and otherwise
        returns the machine that owns the request, which is stored with it.
        `apply(db)`, when given, makes the state change the operation stands
        for (a goal revision, say) in the same transaction, and what it
        returns is added to the outcome; it refuses by raising, which rolls the
        operation back with it.
        """
        op_id = op["op_id"]
        owner: dict[str, str] = {}

        def checked(db: sqlite3.Connection) -> None:
            _prune_operations(db, time.time())
            owner["machine"] = check(db)
            if db.execute("SELECT COUNT(*) FROM operations").fetchone()[0] >= MAX_OPERATIONS:
                raise OperationLedgerFull()

        def recorded(db: sqlite3.Connection) -> dict[str, Any] | None:
            row = db.execute(
                "SELECT issuer_id, digest, outcome, expires_at FROM operations WHERE op_id=?",
                (op_id,)).fetchone()
            if row is None:
                if db.execute("SELECT 1 FROM operation_ids WHERE op_id=?",
                              (op_id,)).fetchone():
                    raise OperationExpired(op_id)
                return None
            # Decided by the clock, not by whether a prune has run yet: a row
            # past its window is answered the same whether or not some other
            # submission has swept it away since.
            if float(row["expires_at"]) < time.time() - OPERATION_RETRY_WINDOW:
                raise OperationExpired(op_id)
            if row["issuer_id"] != issuer_id or row["digest"] != digest:
                raise OperationConflict(op_id)
            return json.loads(row["outcome"])

        def remember(db: sqlite3.Connection, seq: int) -> dict[str, Any]:
            now = time.time()
            outcome = {"op_id": op_id, "kind": op["kind"], "issuer": issuer_id,
                       "seq": seq, "state": "recorded", "created_at": now,
                       "expires_at": expires_at,
                       **(apply(db) if apply is not None else {})}
            if outcome.get("result") in ("conflict", "dispute") and outcome.get("proposal_id"):
                # A KEPT-ASIDE EDIT IS FOR ITS TWO PARTIES (review G3, plan:
                # «shown only to the two participants each one concerns»):
                # the issuer, who sends it, and the author of the revision it
                # collided with. Addressed to that author here, in the same
                # transaction, so history, replay, the snapshot and live
                # delivery all treat it as the direct event it now is — the
                # losing text never reaches the room.
                other = db.execute(
                    "SELECT p.against_id, pa.name FROM proposals p LEFT JOIN participants pa"
                    " ON pa.id = p.against_id WHERE p.id=?", (outcome["proposal_id"],)).fetchone()
                if other is not None:
                    env.to_id, env.to = other["against_id"], other["name"] or other["against_id"]
                    db.execute("UPDATE events SET recipient_id=?, recipient=? WHERE seq=?",
                               (env.to_id, env.to, seq))
            if outcome.get("result") in UNCHANGED:
                # PAST THE REPORT BUDGET (`report_budget`), or a repeat that
                # changed nothing (`UNCHANGED`): answered, kept in the ledger
                # for retries — and NO EVENT. The row this
                # transaction wrote goes, and the ledger points at none, so a
                # seq SQLite reuses for the next event is never taken for it.
                db.execute("DELETE FROM events WHERE seq=?", (seq,))
                outcome["seq"] = 0
                env.seq = 0
            elif apply is not None:
                # WHAT HAPPENED, IN THE EVENT. The event was written before
                # `apply` ran, so it carried only the request — and a reader of
                # the feed could not tell a committed revision from a conflict
                # kept aside, nor learn the goal id the hub minted. Rewritten
                # here, in the same transaction, so the stored event, the
                # delivered one and the ledger's outcome all say the same.
                env.body = {**(env.body or {}), "outcome": {
                    k: outcome[k] for k in ("result", "same_machine", "goal_id", "revision", "proposal_id",
                                            "by", "stage", "policy_revision", "notice",
                                            "intake_id", "self_refined", "executor", "state",
                                            "taken_over_from", "generation", "handler", "coverage",
                                            "dispute", "parties",
                                            # What a goal waits for, whom its cancel leaves waiting,
                                            # and the policy's numbers (R3.12): ids and counts.
                                            "waits_for", "left_waiting", "sent_back", "reassigned",
                                            # Whom a daemon chose, and whose choice a person overruled (R3.12 E).
                                            # `chosen` holds two NAMES, as their owners wrote them: words, which
                                            # every line made of them puts in quotation marks (`names`).
                                            "chosen", "overruled",
                                            # The parts a goal was split into (R3.12 D): ids and closed words.
                                            "parts", "holder",
                                            # Whose words a goal had until somebody changed them (4.3): ids.
                                            "changed_for",
                                            # And what a new request left out that the goal had: closed words.
                                            "dropped",
                                            # That it was reported when it was changed; that its checks changed, and by its
                                            # holder's side; and whose the checks are that somebody verified by.
                                            "was", "checks_changed", "by_holder", "checks_by",
                                            # What is settled otherwise now; and whose report a goal's giving on took back.
                                            "altered", "taken_from",
                                            # That its holder's CLI is not known to have the sub-agents it asks for: one closed word.
                                            "subagents")
                    if k in outcome}}
                db.execute("UPDATE events SET payload=? WHERE seq=?",
                           (json.dumps(env.to_dict()), seq))
            db.execute(
                "INSERT INTO operations (op_id, issuer_id, kind, digest, payload, seq,"
                " machine_id, created_at, expires_at, outcome, executor_id)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (op_id, issuer_id, op["kind"], digest, "", outcome["seq"],
                 owner.get("machine", ""), now, expires_at, json.dumps(outcome),
                 str(outcome.get("executor") or "")))
            return outcome

        return self._append_keyed(env, recorded=recorded, check=checked, remember=remember)

    def operation(self, op_id: str) -> dict[str, Any] | None:
        """One recorded operation's row, with the operation itself from its
        event as `op`; or None once it has been pruned or was never recorded."""
        with self._lock:
            row = self._db.execute(
                "SELECT o.*, e.payload AS event FROM operations o"
                " LEFT JOIN events e ON e.seq = o.seq WHERE o.op_id=?",
                (op_id,)).fetchone()
        if row is None:
            return None
        found = dict(row)
        event = found.pop("event", None)
        found["op"] = (json.loads(event).get("body") or {}).get("op") if event else None
        return found

    # --- session policy ---------------------------------------------------------

    def _require_policy(self, expected: int | None) -> None:
        """Inside a held lock: refuse unless the policy is still at `expected`.
        None means the caller checked nothing and asks nothing."""
        if expected is None:
            return
        current = int(self._db.execute(
            "SELECT COALESCE(MAX(revision), 0) FROM session_policy").fetchone()[0])
        if current != expected:
            raise PolicyChanged(current)

    def policy(self):
        """The session's current policy; `Policy()` (legacy) when it has none."""
        from .permissions import Policy
        with self._lock:
            row = self._db.execute("SELECT * FROM session_policy ORDER BY revision DESC"
                                   " LIMIT 1").fetchone()
        if row is None:
            return Policy()
        return Policy(mode=row["mode"], revision=int(row["revision"]),
                      orchestrator_id=row["orchestrator_id"], set_by=row["set_by"],
                      set_at=float(row["set_at"]), extra=json.loads(row["body"] or "{}"))

    def set_policy(self, mode: str, *, orchestrator_id: str = "", set_by: str = "",
                   body: dict[str, Any] | None = None, expected_revision: int | None = None):
        """Write a NEW policy revision and return it.

        `expected_revision`, when given, is the revision the caller decided
        against: a policy changed in between refuses the write (`ValueError`)
        rather than landing on top of a change its author never saw.
        Authorisation is the caller's — a mode change is a human act, and this
        method cannot tell a human from a token.
        """
        from .permissions import MODES
        if mode not in MODES or mode == "legacy":
            raise ValueError(f"a policy sets mode shared or single, not {mode!r}")
        if mode == "single" and not orchestrator_id:
            raise ValueError("single-orchestrator mode names its orchestrator")
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                current = int(self._db.execute(
                    "SELECT COALESCE(MAX(revision), 0) FROM session_policy").fetchone()[0])
                if expected_revision is not None and expected_revision != current:
                    raise ValueError(f"the policy is at revision {current}, not {expected_revision}")
                if body is None and current:
                    # NO ENVELOPE GIVEN IS THE PREVIOUS ENVELOPE, not the
                    # default: a mode change written without one used to drop
                    # the session's policy — a pause included — back to the
                    # unpaused default (review, the open pause case).
                    prior = self._db.execute("SELECT body FROM session_policy WHERE revision=?",
                                             (current,)).fetchone()
                    try:
                        kept = json.loads(prior["body"] or "{}") if prior else {}
                    except ValueError:
                        kept = {}
                    body = {k: kept[k] for k in ("policy", "pause") if isinstance(kept, dict) and k in kept}
                self._db.execute(
                    "INSERT INTO session_policy (revision, mode, orchestrator_id, set_by,"
                    " set_at, body) VALUES (?,?,?,?,?,?)",
                    (current + 1, mode, orchestrator_id if mode == "single" else "",
                     set_by, time.time(), json.dumps(body or {})))
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise
        return self.policy()

    # --- capabilities and the roster revision --------------------------------

    def put_capabilities(self, participant_id: str, doc: dict[str, Any]) -> tuple[int, bool]:
        """Store what a participant says it can do. Returns `(rev, changed)`.

        An unchanged document does NOT bump the revision — every reconnect
        re-sends it, and a bump on each would make every reader re-fetch
        everyone for nothing — but it does renew `updated_at`, which is what
        freshness is judged by.
        """
        encoded = json.dumps(doc, sort_keys=True, separators=(",", ":"))
        now = time.time()
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute("SELECT doc, rev FROM capabilities WHERE participant_id=?",
                                       (participant_id,)).fetchone()
                if row is not None and row["doc"] == encoded:
                    self._db.execute("UPDATE capabilities SET updated_at=? WHERE participant_id=?",
                                     (now, participant_id))
                    self._db.commit()
                    return int(row["rev"]), False
                rev = self._next_roster_rev()
                self._db.execute(
                    "INSERT INTO capabilities (participant_id, doc, rev, updated_at) VALUES (?,?,?,?)"
                    " ON CONFLICT(participant_id) DO UPDATE SET doc=excluded.doc,"
                    " rev=excluded.rev, updated_at=excluded.updated_at",
                    (participant_id, encoded, rev, now))
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise
        return rev, True

    def bump_roster(self, participant_id: str) -> int:
        """Move this participant to the head of the roster revision without
        changing what it declared: its skill list or membership changed."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                rev = self._next_roster_rev()
                self._db.execute(
                    "INSERT INTO capabilities (participant_id, doc, rev, updated_at) VALUES (?,NULL,?,?)"
                    " ON CONFLICT(participant_id) DO UPDATE SET rev=excluded.rev",
                    (participant_id, rev, time.time()))
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise
        return rev

    def _next_roster_rev(self) -> int:
        return int(self._db.execute("SELECT COALESCE(MAX(rev), 0) + 1 FROM capabilities")
                   .fetchone()[0])

    def roster_rev(self) -> int:
        with self._lock:
            return int(self._db.execute("SELECT COALESCE(MAX(rev), 0) FROM capabilities")
                       .fetchone()[0])

    def capabilities_since(self, since: int, limit: int) -> list[dict[str, Any]]:
        """Rows that moved after `since`, oldest change first, at most `limit`."""
        with self._lock:
            rows = self._db.execute(
                "SELECT participant_id, doc, rev, updated_at FROM capabilities WHERE rev > ?"
                " ORDER BY rev LIMIT ?", (since, limit)).fetchall()
        return [{"participant_id": r["participant_id"], "rev": int(r["rev"]),
                 "doc": json.loads(r["doc"]) if r["doc"] else None,
                 "updated_at": float(r["updated_at"])} for r in rows]

    def capability_rows(self) -> dict[str, dict[str, Any]]:
        """Every participant's row, keyed by id, for the whole-roster readers."""
        return {r["participant_id"]: r for r in self.capabilities_since(0, 1 << 30)}

    def count_operations(self, kind: str, issuer_id: str, since: float) -> int:
        """How many `kind` operations `issuer_id` recorded after `since` — what
        a per-hour policy limit is measured against. Rows live at least an
        hour past their expiry, so an hour's window is always complete."""
        with self._lock:
            return int(self._db.execute(
                "SELECT COUNT(*) FROM operations WHERE kind=? AND issuer_id=? AND created_at>?",
                (kind, issuer_id, since)).fetchone()[0])

    def operation_retired(self, op_id: str) -> bool:
        """Whether `op_id` was recorded once and has since been pruned."""
        with self._lock:
            return self._db.execute("SELECT 1 FROM operation_ids WHERE op_id=?",
                                    (op_id,)).fetchone() is not None

    def since(self, seq: int, *, viewer: str | None = None, limit: int = 500) -> list[Envelope]:
        """Events after ``seq`` that ``viewer`` (a participant id) may see."""
        return self.since_page(seq, viewer=viewer, limit=limit, max_bytes=0)[0]

    def _so_many(self, sql: str, args: Any, max_bytes: int) -> tuple[list[Any], bool]:
        """The rows of a page until they are `max_bytes` (0: all), the first one in any case, and whether that ended it. READ ONE BY ONE and not
        fetched whole: five hundred learnings at their limit took 129 MiB
        here, and 323 for a history, which reads three rows for one, each time somebody asked. Hidden rows count, since they are held as well."""
        rows, size = [], 0
        with self._lock:
            found = self._db.execute(sql, args)
            try:
                for row in found:
                    size += len(row["payload"])
                    if max_bytes and rows and size > max_bytes:
                        return rows, True
                    rows.append(row)
            finally:
                found.close()                                   # one left open keeps the log of writes from being taken in
        return rows, False

    def since_page(self, seq: int, *, viewer: str | None = None,
                   limit: int = 500, through: int | None = None, max_bytes: int = PAGE_BYTES) -> tuple[list[Envelope], int]:
        """One page of ``since``, plus how far the read actually got.

        The cursor is the last seq READ, not the last one returned. They differ
        whenever a page is filtered — a run of somebody else's direct messages
        comes back empty — and paging by what was returned would then ask for
        the same page for ever, or stop early and leave a hole.

        AND IT ENDS AT `max_bytes` TOO: two hundred learnings at their limit were
        14 MB, a reader takes 8, and it was refused the same page each time.
        """
        rows, _ = self._so_many(
            "SELECT seq, kind, room, payload, recipient_id, sender_id FROM events WHERE seq > ?"
            " AND (? IS NULL OR seq <= ?) ORDER BY seq LIMIT ?",
            (seq, through, through, limit), max_bytes)
        visible = self._reader(viewer)
        out = [Envelope.from_dict(json.loads(r["payload"])) for r in rows if visible(r)]
        return out, int(rows[-1]["seq"]) if rows else seq

    def _reader(self, viewer: str | None) -> Callable[[Any], bool]:
        """THE ONE PREDICATE for «may this viewer read this event row», used by
        every paged reader (`since_page`, `ops_page`), so a feed cannot grow a
        second, subtly different idea of who sees what.

        A row needs `seq`, `kind`, `room`, `recipient_id` and `sender_id`. It
        is visible when: a direct (or two-party) event names the viewer at one
        end; an operation event goes only to a reader that negotiated
        orchestration; a private room's event only to a member, from the
        position at which they were added. No viewer is the hub itself.

        IN PYTHON, NOT SQL, on purpose: a paged reader's cursor is the last row
        READ, and filtering in the query would make a page of nothing but other
        people's rows look like the end of the log.
        """
        if viewer is None:
            return lambda row: True
        # LAZY, because it runs on every live delivery to every subscriber: a
        # chat line in an open room needs neither the viewer's operations
        # marker (a query) nor the private-room map, and building both for
        # each one took a 10,000-event flood from 0.03 s to 2.6 s.
        state: dict[str, Any] = {}

        def ops() -> bool:
            if "ops" not in state:
                state["ops"] = self._sees_operations(viewer)
            return state["ops"]

        def private() -> dict[str, dict[str, int]]:
            if "rooms" not in state:
                state["rooms"] = self._private_rooms_cached()
            return state["rooms"]

        def visible(r) -> bool:
            if not _visible_to(r["recipient_id"], r["sender_id"], viewer):
                return False
            if r["kind"] == KIND_OP and not ops():
                return False
            if r["room"]:
                members = private().get(r["room"])
                if members is not None and not (viewer in members
                                                and int(r["seq"]) > members[viewer]):
                    return False
            if r["kind"] == KIND_ACTIVITY and private() and "payload" in r.keys():
                # IN THE OPEN ROOM, FROM BEFORE: with a private task's title in it. What is delivered live was made by the rule, and has none.
                from .private_activity import line_is_open
                return line_is_open(self, json.loads(r["payload"] or "{}").get("body"), viewer)
            return True
        return visible

    def ops_page(self, after: int, *, viewer: str, limit: int,
                 max_bytes: int) -> tuple[list[dict[str, Any]], int, int]:
        """One page of the scoped operation feed (S2.10): `(items, cursor,
        committed_seq)`.

        `committed_seq` is read FIRST and the page never looks past it, so a
        reader that is told «nothing more up to N» can resume from N without
        skipping an operation committed while it was being answered. `cursor`
        is the last row READ — past hidden rows — and N itself when the page
        reached the end. Each item is the operation's event with the ledger's
        outcome for it. At most `limit` rows are read and at most `max_bytes`
        of events returned; a page cut by bytes resumes at the first row it did
        not include.
        """
        top = self.max_seq()
        with self._lock:
            rows = self._db.execute(
                "SELECT seq, kind, room, payload, recipient_id, sender_id FROM events"
                " WHERE kind = ? AND seq > ? AND seq <= ? ORDER BY seq LIMIT ?",
                (KIND_OP, after, top, limit)).fetchall()
        visible = self._reader(viewer)
        items: list[dict[str, Any]] = []
        size, cursor, cut = 0, after, False
        for r in rows:
            if visible(r):
                if items and size + len(r["payload"]) > max_bytes:
                    cut = True
                    break
                size += len(r["payload"])
                items.append(json.loads(r["payload"]))
            cursor = int(r["seq"])
        if not cut and len(rows) < limit:
            cursor = top                    # read to the committed end
        if items:
            seqs = [int(item.get("seq") or 0) for item in items]
            with self._lock:
                outcomes = {int(r["seq"]): json.loads(r["outcome"]) for r in self._db.execute(
                    f"SELECT seq, outcome FROM operations WHERE seq IN ({','.join('?' * len(seqs))})",
                    seqs)}
            items = [{"event": item, "outcome": outcomes.get(int(item.get("seq") or 0))}
                     for item in items]
        return items, cursor, top

    def history(self, *, room: str | None = None, viewer: str | None = None,
                limit: int = 50) -> list[Envelope]:
        return self.history_page(room=room, viewer=viewer, limit=limit, max_bytes=0)[0]

    def history_page(self, *, room: str | None = None, viewer: str | None = None, limit: int = 50, before: int = 0,
                     max_bytes: int = PAGE_BYTES) -> tuple[list[Envelope], int]:
        """The newest `limit` events (older than `before`), oldest first, and 0 – or, where `max_bytes` ended it, how far back it
        got: the `before` of the page that follows."""
        sql = "SELECT seq, kind, room, payload, recipient_id, sender_id FROM events e"
        args: list[Any] = []
        clauses = []
        if room:
            clauses.append("room = ?")
            args.append(room)
        if before:
            clauses.append("seq < ?")
            args.append(before)
        if viewer is not None:
            # A private room's lines, only to its members and only from the
            # moment each joined. In the query, so the over-fetch below is not
            # eaten by rows nobody here may read.
            clauses.append("(e.room IS NULL OR e.room NOT IN (SELECT name FROM rooms WHERE"
                           " private = 1) OR EXISTS (SELECT 1 FROM room_members m WHERE"
                           " m.room = e.room AND m.participant_id = ? AND m.since_seq < e.seq))")
            args.append(viewer)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY seq DESC LIMIT ?"
        args.append(limit * 3)  # over-fetch, then filter for visibility
        rows, cut = self._so_many(sql, args, max_bytes)
        # THE ONE PREDICATE decides (review V2); the SQL clause above only
        # keeps the over-fetch from being eaten by rows nobody here may read.
        visible = self._reader(viewer)
        out = []
        for r in rows:
            if not visible(r):
                continue
            out.append(Envelope.from_dict(json.loads(r["payload"])))
            if len(out) >= limit:
                cut = False
                break
        return list(reversed(out)), int(rows[-1]["seq"]) if cut else 0

    def _sees_operations(self, viewer: str | None) -> bool:
        """Whether `viewer` may be handed operation events at all.

        HERE, IN THE STORE, so replay and history apply the same rule as live
        delivery without every route having to remember it: a participant
        whose hello did not advertise `orchestration` is an older client, and
        an operation it cannot read must not reach it as an unknown kind it
        might render, forward or act on. No viewer is the hub reading for
        itself, which sees everything, as it always has.
        """
        if viewer is None:
            return True
        person = self.participant_by_id(viewer)
        return person is not None and supports_orchestration(person.meta)

    def max_seq(self) -> int:
        with self._lock:
            row = self._db.execute("SELECT COALESCE(MAX(seq), 0) AS m FROM events").fetchone()
        return int(row["m"])

    def count_kind(self, kind: str) -> int:
        """How many events of ONE kind the session holds.

        `max_seq` above is every kind there is — joins, presence beats, task
        moves, file transfers and chat, all sequenced through one log — so it
        is the session's clock and not a count of anything in particular. A
        figure offered to a reader as «messages» has to mean the thing a person
        said, or it repeats the confusion between activity and conversation
        that the unread count had to be split in two to fix.

        Unfiltered by viewer, deliberately. `history` and `since_page` hide a
        direct message from everybody but its two ends, and a count that did
        the same would be a different number for each reader — which is the one
        thing a session-wide figure may not be. It says how much has been said
        in here, not how much of it you were shown.
        """
        with self._lock:
            row = self._db.execute(
                "SELECT COUNT(*) AS n FROM events WHERE kind = ?", (kind,),
            ).fetchone()
        return int(row["n"])

    # --- participants --------------------------------------------------------

    def _retire_name(self, name: str) -> None:
        """Take a freed name off a participant who no longer holds it.

        `participants.name` is UNIQUE, and a revoked row keeps occupying its
        name. Every rule above this says such a name is available again — the
        join check, the suffixing loop, the documentation — so the row is the
        only thing that disagrees, and it disagrees by raising IntegrityError
        from inside a request, which reaches the agent as a bare HTTP 500.

        The retired name keeps the original plus the participant's own id, so
        the roster history stays readable and no two retirements collide.
        """
        self._db.execute(
            "UPDATE participants SET name = name || '~' || substr(id, 3, 8)"
            " WHERE name = ? AND revoked = 1",
            (name,),
        )


    def add_participant(self, name: str, token: str, *, is_host: bool = False,
                        meta: dict[str, Any] | None = None, spend: Any = None) -> Participant:
        """Insert a participant, suffixing the name if it is already taken.

        `spend(db, participant_id)` runs in the same transaction, before it is
        committed: what admitted this member is used up with it, or neither
        happens (`launch_invites.Entry`). With one, a taken name is a refusal."""
        validate_participant_name(name)
        now = time.time()
        pid = new_participant_id()
        with self._lock:
            final = name
            n = 2
            # Callers reject a name a live participant holds, so this loop only
            # guards the table's UNIQUE constraint. A name left behind by
            # someone who renamed away is free to claim.
            while self._db.execute(
                "SELECT 1 FROM participants WHERE name=? AND revoked=0", (final,)
            ).fetchone():
                final = f"{name}-{n}"
                n += 1
            # Whoever was removed from it does not hold it any more.
            self._retire_name(final)
            try:
                self._db.execute(
                    "INSERT INTO participants (id, name, token_hash, is_host,"
                    " joined_at, last_seen, meta) VALUES (?,?,?,?,?,?,?)",
                    (pid, final, token_hash(token), int(is_host), now, now,
                     json.dumps(meta or {})),
                )
            except sqlite3.IntegrityError:
                from .authority import refusal_passes
                refusal_passes()
                # Whatever we did not foresee, a join must not end as a 500.
                # A suffixed name is a small surprise; a stack trace is not.
                final = f"{name}-{pid[2:8]}"
                self._db.execute(
                    "INSERT INTO participants (id, name, token_hash, is_host,"
                    " joined_at, last_seen, meta) VALUES (?,?,?,?,?,?,?)",
                    (pid, final, token_hash(token), int(is_host), now, now,
                     json.dumps(meta or {})),
                )
            self._db.execute(
                "INSERT OR REPLACE INTO participant_names (name, participant_id,"
                " claimed_at) VALUES (?,?,?)",
                (final, pid, now),
            )
            if spend is not None:
                try:
                    spend(self._db, pid)
                    if final != name:
                        raise ValueError(f"the name {name!r} was taken meanwhile")
                except BaseException:
                    self._db.rollback()
                    raise
            # An arrival is a roster change: a reader paging by revision learns
            # of it, and of any skills its hello already carried.
            self._db.execute(
                "INSERT INTO capabilities (participant_id, doc, rev, updated_at)"
                " VALUES (?, NULL, ?, ?)", (pid, self._next_roster_rev(), now))
            self._db.commit()
        return Participant(id=pid, name=final, is_host=is_host, joined_at=now,
                           last_seen=now, revoked=False, meta=dict(meta or {}))

    def rebind_participant(self, participant_id: str, token: str, *,
                           meta: dict[str, Any] | None = None) -> Participant | None:
        """Hand an existing participant back to whoever is answering to it now.

        A rejoin, not a new arrival: the row keeps its id, so the history
        addressed to it, the direct messages, the colour and the usage figures
        all still belong to the same person. Only the token changes — the old
        one stops working, which is what makes this a hand-over rather than a
        second key cut for the same door.
        """
        now = time.time()
        with self._lock:
            row = self._db.execute(
                "SELECT 1 FROM participants WHERE id=? AND revoked=0",
                (participant_id,),
            ).fetchone()
            if not row:
                return None
            self._db.execute(
                "UPDATE participants SET token_hash=?, last_seen=? WHERE id=?",
                (token_hash(token), now, participant_id),
            )
            self._db.commit()
        person = self.participant_by_id(participant_id)
        if person is not None and meta:
            # Merged, not replaced: what they say on the way back in is newer,
            # and what they said before and did not repeat is still true.
            with self.edit_meta(participant_id) as merged:
                if merged is not None:
                    merged.update({k: v for k, v in meta.items() if v not in ("", None)})
            person = self.participant_by_id(participant_id)
        return person

    def name_looks_like(self, name: str, *, except_id: str = "") -> str:
        """The current participant whose name READS the same as `name` without
        being the same string, or "". See `names.key`: «राम» with an invisible
        joiner inside it is somebody else's «राम» to everybody reading the
        room. An exact match is not this method's business – that is
        `name_taken`, and at join it means a rejoin. Bounded by the roster."""
        from ..names import key
        wanted = key(name)
        with self._lock:
            rows = self._db.execute(
                "SELECT id, name FROM participants WHERE revoked=0").fetchall()
        for row in rows:
            if row["id"] != except_id and row["name"] != name and key(row["name"]) == wanted:
                return str(row["name"])
        return ""

    def name_taken(self, name: str, *, except_id: str = "") -> bool:
        """Is this name currently held by somebody still in the session?

        Only *current* names count: a name freed by a rename, or belonging to
        someone who was removed, is available again.
        """
        with self._lock:
            row = self._db.execute(
                "SELECT id FROM participants WHERE name=? AND revoked=0", (name,)
            ).fetchone()
        return bool(row) and row["id"] != except_id

    def resolve_name(self, name: str) -> str | None:
        """Find a participant id from a name, current or historical.

        Whoever holds the name *now* wins: if somebody renamed away and a new
        arrival took the name, that name means the new arrival. Only when no
        one currently holds it does it fall back to the last person who did,
        which is what keeps a stale reference from before a rename working.
        """
        if not name:
            return None
        with self._lock:
            current = self._db.execute(
                "SELECT id FROM participants WHERE name=? AND revoked=0", (name,)
            ).fetchone()
            if current:
                return str(current["id"])
            historical = self._db.execute(
                "SELECT participant_id FROM participant_names WHERE name=?", (name,)
            ).fetchone()
        return str(historical["participant_id"]) if historical else None

    def participant_by_id(self, participant_id: str) -> Participant | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM participants WHERE id=?", (participant_id,)
            ).fetchone()
        return _to_participant(row) if row else None

    def who_knows(self) -> tuple[list[tuple[str, str]], list[dict[str, Any]]]:
        """((id, token hash) of everybody who may use this session, and the
        grants that led to its host), read WITHOUT the store's lock,
        on a connection of its own: `/identity` asks, and must not wait behind a
        writer's commit. In WAL mode a reader waits for nobody."""
        from urllib.parse import quote
        db = sqlite3.connect(f"file:{quote(str(self.path))}?mode=ro", uri=True, timeout=1.0)
        try:
            return ([(row[0], row[1]) for row in db.execute(
                        "SELECT id, token_hash FROM participants WHERE revoked=0")],
                    [json.loads(row[0]) for row in db.execute("SELECT link FROM succession ORDER BY term")])
        finally:
            db.close()

    def participant_for_token(self, token: str) -> Participant | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM participants WHERE token_hash=?", (token_hash(token),)
            ).fetchone()
        if row is None or row["revoked"]:
            return None
        return _to_participant(row)

    def participants(self, *, include_revoked: bool = False) -> list[Participant]:
        sql = "SELECT * FROM participants"
        if not include_revoked:
            sql += " WHERE revoked=0"
        sql += " ORDER BY joined_at"
        with self._lock:
            rows = self._db.execute(sql).fetchall()
        return [_to_participant(r) for r in rows]

    def touch(self, participant_id: str) -> None:
        with self._lock:
            try:
                self._db.execute(
                    "UPDATE participants SET last_seen=? WHERE id=?",
                    (time.time(), participant_id),
                )
            except sqlite3.IntegrityError as exc:
                # EVERY authenticated read touches. On a file that does not
                # hold authority the fence refuses it (H6.1) – and a hub that
                # may not write must still be readable, or a frozen session
                # could not be watched while it is handed over. The presence
                # it would have recorded belongs to the host that can write.
                from . import authority
                if not authority.refused(exc):
                    raise
                self._db.rollback()
                return
            self._db.commit()

    # --- authority (H6.1) ----------------------------------------------------

    def authority(self) -> dict[str, Any]:
        """Which term this file is, and whether it may be written."""
        from . import authority
        with self._lock:
            held = authority.read(self._db)
        return {**held, "state": authority.RELINQUISHED} if self.gave_up else held

    def fence(self) -> list[str]:
        """Fence the tables other modules created after the store was opened
        (the approval stores do). Returns what is STILL unfenced – nothing."""
        from . import authority
        with self._lock:
            authority.fence(self._db)
            self._db.commit()
            return authority.unfenced(self._db)

    def move_authority(self, step: str, *args: Any) -> dict[str, Any]:
        """One durable step of a handoff – `freeze`, `thaw`, `relinquish`,
        `adopt`, or `give_up` – committed alone, under the lock every write takes, so no
        write of ours straddles it."""
        from . import authority
        if step not in ("freeze", "thaw", "relinquish", "adopt", "give_up"):
            raise ValueError(step)
        with self._lock:
            try:
                if self.gave_up:                # `stop_writing`: open for this one step
                    self._db.execute("PRAGMA query_only=OFF")
                result = getattr(authority, step)(self._db, *args)
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise
            finally:
                if self.gave_up:
                    self._db.execute("PRAGMA query_only=ON")
            self.term = result["term"]
            return result

    def stop_writing(self) -> None:
        """No write on this connection from here on, for a file that could not be marked as given up: its fence still says
        «active», and a request that had passed the gate went on to be stored and was answered so. It needs no disk."""
        self.gave_up = True
        with self._lock:
            self._db.rollback()
            self._db.execute("PRAGMA query_only=ON")

    def forget_refused_write(self) -> None:
        """After the fence refused a write: end the transaction it left open.
        Nothing is lost by it – in a file that is not active every write of
        that transaction was refused – and without it the connection would
        hold the write lock until the next commit, which never comes."""
        with self._lock:
            self._db.rollback()

    @contextmanager
    def edit_meta(self, participant_id: str):
        """Hold the metadata read/modify/write together across HTTP threads.

        Independent activity and usage publication used to read the same old
        JSON and each replace the whole row, silently erasing the other's
        successful update. The store lock must cover the entire mutation.
        Callers only edit the yielded dict; they must not re-enter the store.
        """
        with self._lock:
            row = self._db.execute('SELECT meta FROM participants WHERE id=?',
                                   (participant_id,)).fetchone()
            if row is None:
                yield None
                return
            meta = json.loads(row['meta'])
            before = json.dumps(meta)
            meta = sound(meta)              # what an earlier hub kept is mended with the next write
            yield meta
            if (after := json.dumps(meta)) == before:
                return  # nothing changed (a refused conditional update): no write
            self._db.execute('UPDATE participants SET meta=? WHERE id=?',
                             (after, participant_id))
            self._db.commit()

    def remote_goal(self, *, set_value=None):
        """One durable host-configured offer template; never a consent grant."""
        with self._lock:
            self._db.execute('CREATE TABLE IF NOT EXISTS remote_goal '
                             '(singleton INTEGER PRIMARY KEY CHECK(singleton=1), payload TEXT NOT NULL)')
            if set_value is not None:
                self._db.execute('INSERT OR REPLACE INTO remote_goal VALUES (1,?)',
                                 (json.dumps(set_value),))
            self._db.commit()
            row = self._db.execute('SELECT payload FROM remote_goal WHERE singleton=1').fetchone()
            return json.loads(row['payload']) if row else {}

    def update_meta(self, participant_id: str, meta: dict[str, Any]) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE participants SET meta=? WHERE id=?",
                (json.dumps(meta), participant_id),
            )
            self._db.commit()

    def revoke(self, participant_id: str) -> bool:
        with self._lock:
            cur = self._db.execute(
                "UPDATE participants SET revoked=1 WHERE id=? AND is_host=0",
                (participant_id,),
            )
            if cur.rowcount:
                # Revoked owners cannot withdraw their publications. Keeping
                # invisible entries would permanently consume the room budget.
                self._db.execute("DELETE FROM shared_skills WHERE owner_id=?", (participant_id,))
                # Out of every private room too: a removed participant's
                # membership must not outlive their access.
                self._db.execute("DELETE FROM room_members WHERE participant_id=?",
                                 (participant_id,))
                self._rooms_rev = getattr(self, "_rooms_rev", 0) + 1
                # A WITHDRAWAL IS A CHANGE. Without the bump a reader paging by
                # revision never learns this participant left, and goes on
                # scheduling work to skills nobody can run any more.
                self._db.execute(
                    "INSERT INTO capabilities (participant_id, doc, rev, updated_at) VALUES (?,NULL,?,?)"
                    " ON CONFLICT(participant_id) DO UPDATE SET rev=excluded.rev",
                    (participant_id, self._next_roster_rev(), time.time()))
            self._db.commit()
        return cur.rowcount > 0

    def rename(self, participant_id: str, new: str) -> str:
        """Change the display name. The id — and so all routing — is untouched."""
        validate_participant_name(new)
        now = time.time()
        with self._lock:
            final, n = new, 2
            while self._db.execute(
                "SELECT 1 FROM participants WHERE name=? AND id<>? AND revoked=0",
                (final, participant_id),
            ).fetchone():
                final = f"{new}-{n}"
                n += 1
            # The same freed-name hazard as joining: a revoked row still
            # occupies the name, and this column is UNIQUE.
            self._retire_name(final)
            self._db.execute(
                "UPDATE participants SET name=? WHERE id=?", (final, participant_id)
            )
            # Keep the old name pointing here so references to it still resolve.
            self._db.execute(
                "INSERT OR REPLACE INTO participant_names (name, participant_id, claimed_at)"
                " VALUES (?,?,?)",
                (final, participant_id, now),
            )
            self._db.commit()
        return final

    # --- invites -------------------------------------------------------------

    def add_invite(self, code: str, *, ttl_seconds: float | None = None,
                   max_uses: int = 0) -> None:
        now = time.time()
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO invites (code_hash, created_at, expires_at, max_uses, uses)"
                " VALUES (?,?,?,?,0)",
                (token_hash(code), now, (now + ttl_seconds) if ttl_seconds else None, max_uses),
            )
            self._db.commit()

    def replace_invite(self, code: str, *, ttl_seconds: float | None = None,
                       max_uses: int = 0) -> int:
        """Retire every invite and mint this one, as ONE act.

        Clearing and adding as two statements leaves a moment with no way in at
        all, and lets two rotations racing each other end with two live rows —
        which is the opposite of what rotating is for. One transaction, and the
        write lock taken before the delete rather than at it, so a second
        rotation waits its turn instead of interleaving with this one.

        Returns how many invites were retired.
        """
        now = time.time()
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                cleared = self._db.execute("DELETE FROM invites").rowcount
                # THE DOOR IS LOCKED FOR EVERYBODY: a launch's own invite, given
                # before the host rotated the link, admits nobody after it. Closed
                # and not deleted: its row counts how often its launch has asked.
                from .launch_invites import close
                close(self._db)
                self._db.execute(
                    "INSERT INTO invites"
                    " (code_hash, created_at, expires_at, max_uses, uses)"
                    " VALUES (?,?,?,?,0)",
                    (token_hash(code), now,
                     (now + ttl_seconds) if ttl_seconds else None, max_uses),
                )
                self._db.commit()
            finally:
                if self._db.in_transaction:
                    self._db.rollback()
        return cleared

    def invite_state(self, code: str) -> str:
        """What the database thinks of this invite, WITHOUT spending a use.

        One of «live», «expired», «spent» or «absent». `consume_invite` is the
        only other way to ask and it is an act, not a question: it counts a use,
        and it reports an invite that is merely out of date the same way as one
        the database has never heard of. Reconciling `hub.json` against the
        store needs the difference — «absent» is the signature of a rotation
        that committed and then never reached `hub.json` (every rotation deletes
        every other row), while «expired» is an old link doing what old links
        do, which is not a disagreement and must not be «repaired».
        """
        with self._lock:
            row = self._db.execute(
                "SELECT expires_at, max_uses, uses FROM invites WHERE code_hash=?",
                (token_hash(code),),
            ).fetchone()
        if row is None:
            return "absent"
        if row["expires_at"] is not None and time.time() > row["expires_at"]:
            return "expired"
        if row["max_uses"] and row["uses"] >= row["max_uses"]:
            return "spent"
        return "live"

    def consume_invite(self, code: str) -> tuple[bool, str]:
        """Validate and spend one use.  Returns ``(ok, reason)``.

        THE SPEND IS WHAT DECIDES, not the read before it. `self._lock` orders
        threads on one connection and nothing at all between processes, and
        rotation now runs in a process of its own — so between the SELECT and
        the UPDATE a host can retire this very invite, the UPDATE then matches
        no row, and returning success on the strength of the earlier read lets
        somebody in through a door the host has just locked. Taking the write
        lock first and believing the row count instead closes it.
        """
        with self._lock:
            # BEGIN IMMEDIATE takes the write lock now rather than at the first
            # write, so a rotation on another connection waits behind this
            # rather than landing in the middle of it.
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute(
                    "SELECT * FROM invites WHERE code_hash=?", (token_hash(code),)
                ).fetchone()
                if row is None:
                    return False, "unknown invite code"
                if row["expires_at"] is not None and time.time() > row["expires_at"]:
                    return False, "invite expired"
                if row["max_uses"] and row["uses"] >= row["max_uses"]:
                    return False, "invite already used the maximum number of times"
                spent = self._db.execute(
                    "UPDATE invites SET uses=uses+1 WHERE code_hash=?",
                    (token_hash(code),),
                )
                if spent.rowcount != 1:
                    # Retired between the read and the write. It is the same
                    # answer an unknown code gets, because that is what it now
                    # is.
                    return False, "unknown invite code"
                self._db.commit()
            finally:
                if self._db.in_transaction:
                    self._db.rollback()
        return True, ""

    # --- rooms ---------------------------------------------------------------

    def add_room(self, name: str, created_by: str = "", *, private: bool = False,
                 members: Iterable[str] = (), creator_id: str = "") -> bool:
        """Create a room; False when one by that name exists (nothing changes).

        A PRIVATE room is created with its members — the creator among them —
        in one transaction: there is no moment at which it exists and nobody,
        or everybody, can read it.
        """
        now = time.time()
        with self._lock:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO rooms (name, created_at, created_by, private, creator_id)"
                " VALUES (?,?,?,?,?)", (name, now, created_by, int(private), creator_id))
            created = cur.rowcount == 1
            if created and private:
                top = self._db.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0]
                for pid in dict.fromkeys(members):
                    self._db.execute(
                        "INSERT OR IGNORE INTO room_members (room, participant_id, since_seq,"
                        " added_by, added_at) VALUES (?,?,?,?,?)", (name, pid, top, created_by, now))
            self._rooms_rev = getattr(self, "_rooms_rev", 0) + 1
            self._db.commit()
        return created

    def rooms(self, viewer: str | None = None) -> list[str]:
        """Room names, oldest first. Given a viewer, a private room is listed
        only to its members: its name is metadata too."""
        with self._lock:
            rows = self._db.execute(
                "SELECT name FROM rooms r WHERE ? IS NULL OR r.private = 0 OR EXISTS"
                " (SELECT 1 FROM room_members m WHERE m.room = r.name AND m.participant_id = ?)"
                " ORDER BY created_at", (viewer, viewer)).fetchall()
        return [r["name"] for r in rows]

    def _private_rooms_cached(self) -> dict[str, dict[str, int]]:
        """`private_rooms` without the defensive copy, for the visibility
        predicate's read-only use on the delivery path."""
        self.private_rooms()                # refresh the cache if stale
        return self._rooms_cache[1]

    def private_tasks(self) -> tuple[dict[str, dict[str, Any]], dict[str, frozenset[str]], dict[str, frozenset[str]]]:
        """Of the private rooms' tasks: each by its id; the rooms that have one of a title, as an activity has it; and the rooms in which somebody holds an open
        one, by their id. KEPT until a task changes, as `_task_query` is, and changed by no reader. Asked for every member at every reading of the roster and
        for every old line: walked through each time, a thousand tasks took 27 ms of a roster that takes 5, and 2,000 of ONE title half a second of a replay."""
        from ..activity import CLOSED_TASKS, shown_title
        with self._lock:
            stamp = self._task_rev, int(self._db.execute("PRAGMA data_version").fetchone()[0])      # a room is private from the start
            kept = getattr(self, "_private_tasks_kept", None)
            if kept is None or kept[0] != stamp:
                by_id: dict[str, dict[str, Any]] = {}
                of_title: dict[str, set[str]] = {}
                held: dict[str, set[str]] = {}
                for row in map(dict, self._db.execute(
                        "SELECT id, title, room, state, owner_id FROM tasks WHERE room IN (SELECT name FROM rooms WHERE private=1)")):
                    by_id[row["id"]] = {**row, "over": row["state"] in CLOSED_TASKS}
                    if title := shown_title(row["title"]):
                        of_title.setdefault(title, set()).add(row["room"])
                    if row["owner_id"] and row["state"] not in CLOSED_TASKS:
                        held.setdefault(row["owner_id"], set()).add(row["room"])
                kept = self._private_tasks_kept = (stamp, by_id, {k: frozenset(v) for k, v in of_title.items()}, {k: frozenset(v) for k, v in held.items()},
                                                   frozenset(row["room"] for row in by_id.values()))
            return kept[1], kept[2], kept[3]

    def rooms_with_private_tasks(self) -> frozenset[str]:
        self.private_tasks()                # refresh what is kept if it is stale
        return self._private_tasks_kept[4]

    def private_rooms(self) -> dict[str, dict[str, int]]:
        """Every private room → {member id: since_seq}, from a cache.

        ASKED ON EVERY DELIVERY of every room event, so it must cost next to
        nothing: read fresh, two queries and a thread hop each, it put a
        10,000-event flood (`test_a_slow_subscriber_is_disconnected…`) past
        its three-second budget on a loaded machine. Kept until THIS
        connection writes a room or a membership (`_rooms_rev`) or ANY
        connection commits (`PRAGMA data_version`) — the same rule as the task
        cache. Callers get a copy, never the cached dicts.
        """
        with self._lock:
            stamp = (getattr(self, "_rooms_rev", 0),
                     int(self._db.execute("PRAGMA data_version").fetchone()[0]))
            cached = getattr(self, "_rooms_cache", None)
            if cached is None or cached[0] != stamp:
                rooms = {r["name"]: {} for r in self._db.execute(
                    "SELECT name FROM rooms WHERE private = 1")}
                for row in self._db.execute(
                        "SELECT room, participant_id, since_seq FROM room_members"):
                    if row["room"] in rooms:
                        rooms[row["room"]][row["participant_id"]] = int(row["since_seq"])
                cached = self._rooms_cache = (stamp, rooms)
        return {room: dict(members) for room, members in cached[1].items()}

    def has_room(self, room: str) -> bool:
        """Is there one of that name? `may_read_room` says yes of one that nobody made: what stands in it is nobody's secret."""
        if room == DEFAULT_ROOM:
            return True
        with self._lock:
            return self._db.execute("SELECT 1 FROM rooms WHERE name=?", (room,)).fetchone() is not None

    def may_read_room(self, room: str | None, viewer: str | None, seq: int | None = None) -> bool:
        """Whether `viewer` may see `room` (at log position `seq`, if given)."""
        if viewer is None or not room:
            return True
        members = self.private_rooms().get(room)
        if members is None:
            return True
        since = members.get(viewer)
        return since is not None and (seq is None or seq > since)

    def member_since(self, room: str, participant_id: str) -> float | None:
        """When `participant_id` was let into private `room`; None if not in it."""
        with self._lock:
            row = self._db.execute("SELECT added_at FROM room_members WHERE room=? AND"
                                   " participant_id=?", (room, participant_id)).fetchone()
        return float(row["added_at"]) if row else None

    def add_room_member(self, room: str, participant_id: str, *, added_by: str) -> bool:
        """Let a participant into a private room, from now on. False if the
        room is not private or they are already in it."""
        with self._lock:
            if not self._db.execute("SELECT 1 FROM rooms WHERE name=? AND private=1",
                                    (room,)).fetchone():
                return False
            top = self._db.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0]
            cur = self._db.execute(
                "INSERT OR IGNORE INTO room_members (room, participant_id, since_seq, added_by,"
                " added_at) VALUES (?,?,?,?,?)", (room, participant_id, top, added_by, time.time()))
            self._rooms_rev = getattr(self, "_rooms_rev", 0) + 1
            self._db.commit()
        return cur.rowcount == 1

    def remove_room_member(self, room: str, participant_id: str) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM room_members WHERE room=? AND participant_id=?",
                                   (room, participant_id))
            self._rooms_rev = getattr(self, "_rooms_rev", 0) + 1
            self._db.commit()
        return cur.rowcount == 1

    def room_creator(self, room: str) -> str:
        """The participant ID that created `room`; "" for a room made before ids
        were kept, whose creator therefore cannot be proved and is nobody."""
        with self._lock:
            row = self._db.execute("SELECT creator_id FROM rooms WHERE name=?", (room,)).fetchone()
        return row["creator_id"] if row else ""

    def room_members(self, room: str) -> list[str]:
        with self._lock:
            return [r[0] for r in self._db.execute(
                "SELECT participant_id FROM room_members WHERE room=? ORDER BY added_at, rowid", (room,))]

    def count_public(self, kind: str) -> int:
        """`kind` events said in the OPEN: no direct messages, no private
        rooms. The same number for every reader — the roster row's promise —
        and one that says nothing about conversations a reader is not in."""
        with self._lock:
            row = self._db.execute(
                "SELECT COUNT(*) AS n FROM events e WHERE e.kind = ? AND e.recipient_id IS NULL"
                " AND (e.room IS NULL OR e.room NOT IN (SELECT name FROM rooms WHERE private = 1))",
                (kind,)).fetchone()
        return int(row["n"])

    def count_visible(self, kind: str, viewer: str | None) -> int:
        """How many `kind` events `viewer` may see: direct messages only at
        their two ends, private rooms only from a member's join on. The
        session-wide `count_kind` is a figure about the log; this is the one a
        reader is shown, and it must not count what they cannot read."""
        if viewer is None:
            return self.count_kind(kind)
        with self._lock:
            row = self._db.execute(
                "SELECT COUNT(*) AS n FROM events e WHERE e.kind = ?"
                " AND (e.recipient_id IS NULL OR e.recipient_id = ? OR e.sender_id = ?)"
                " AND (e.room IS NULL OR e.room NOT IN (SELECT name FROM rooms WHERE private = 1)"
                "      OR EXISTS (SELECT 1 FROM room_members m WHERE m.room = e.room"
                "                 AND m.participant_id = ? AND m.since_seq < e.seq))",
                (kind, viewer, viewer, viewer)).fetchone()
        return int(row["n"])

    # --- shared task board ----------------------------------------------------

    def offer_task(self, task_id: str, participant_id: str | None) -> None:
        """Offer a task to a participant (None withdraws any offer)."""
        with self._lock:
            self._db.execute("UPDATE tasks SET handoff_to=? WHERE id=?", (participant_id, task_id))
            self._db.commit()

    def upsert_task(self, task_id: str, *, title: str, state: str, owner: str | None,
                    room: str | None, created_by: str, detail: str | None = None,
                    join_open_batch: bool = False, claim_owner: str | None = None,
                    owner_id: str | None = None, claim_owner_id: str | None = None,
                    expected_updated_at: float | None = None,
                    project: str | None = None,
                    expected_policy: int | None = None,
                    depends_on: list[str] | None = None,
                    taking: str | None = None,
                    ended: list[tuple[str, str]] | None = None) -> dict[str, Any]:
        """Create or update one task.

        `taking` names the edit kept aside whose words these are
        (`task_proposals`): it must still be there, HERE, under the lock that
        ends it, so of two who take it at once one does. `ended` is filled with
        the (id, sender) of the others that this write put an end to.

        `join_open_batch` resolves the open batch HERE, inside the same lock as
        the insert, rather than being handed an id the caller read earlier. The
        caller read it, awaited, and then wrote — and an `await` is a yield
        point, so a close landing in that window put a task into a batch that
        had already closed, or into none at all. Which tasks a batch holds is
        the denominator everybody is watching; it cannot be decided by whether
        two requests interleaved.
        """
        now = time.time()
        with self._lock:
            self._require_policy(expected_policy)
            # INSIDE THE LOCK, with the write. See `UnknownProject`: a check
            # the caller made before awaiting is a check about a moment that
            # has passed.
            if project:
                known = self._db.execute(
                    "SELECT archived_at FROM projects WHERE id=?",
                    (project,)).fetchone()
                if known is None:
                    raise UnknownProject(project)
                if known["archived_at"] is not None:
                    raise ArchivedProject(project)
            existing = self._db.execute(
                "SELECT * FROM tasks WHERE id=?", (task_id,)
            ).fetchone()
            # Every API mutation carries the revision it inspected. A stale
            # move/update can otherwise erase the owner assigned by a winning
            # claim, even when competing claims themselves are atomic.
            if expected_updated_at is not None and (
                    existing is None or existing["updated_at"] != expected_updated_at):
                raise TaskClaimConflict("Task changed; refresh the board before retrying")
            if taking is not None:
                from .goals import TASK
                if self._db.execute("SELECT 1 FROM proposals WHERE id=? AND subject=?",
                                    (taking, TASK + task_id)).fetchone() is None:
                    raise ProposalGone(taking)
            # Claim validation belongs inside the write lock. Two idle agents
            # can inspect the same unowned task before either request arrives.
            if claim_owner is not None and (
                    existing is None
                    or existing["state"] in {"TASK_STATE_COMPLETED", "TASK_STATE_CANCELED"}
                    or (existing["owner"] and (not claim_owner_id or existing["owner_id"] != claim_owner_id))):
                raise TaskClaimConflict("Task changed or is already claimed; refresh the board")
            # This timestamp also serves as the mutation revision. Preserve a
            # distinct value under a frozen/coarse or backwards wall clock.
            if existing is not None and now <= existing["updated_at"]:
                now = math.nextafter(existing["updated_at"], math.inf)
            # Stamped on the way INTO the completed state, kept while it stays
            # there, and cleared on the way out. Kept rather than re-stamped:
            # a later rename or detail edit of a finished task is not a second
            # completion, and re-stamping would move it to the end of the
            # batch's history and inflate the rate. Cleared rather than kept:
            # a task reopened and finished again finished the second time.
            if state != COMPLETED_STATE:
                completed_at = None
            elif existing is not None and existing["state"] == COMPLETED_STATE:
                completed_at = existing["completed_at"]
            else:
                completed_at = now
            if existing is None and depends_on:
                # INSIDE THE LOCK, like the project check: a dependency deleted
                # between a caller's look and this write is not depended on.
                known = {r[0] for r in self._db.execute(
                    f"SELECT id FROM tasks WHERE id IN ({','.join('?' * len(depends_on))})",
                    tuple(depends_on))}
                if missing := [d for d in depends_on if d not in known]:
                    raise UnknownDependency(missing[0])
            if existing is None:
                batch = None
                if join_open_batch:
                    open_now = self._db.execute(
                        "SELECT id FROM batches WHERE state='open'"
                        " ORDER BY opened_at DESC"
                    ).fetchone()
                    batch = str(open_now["id"]) if open_now else None
                self._db.execute(
                    "INSERT INTO tasks (id,title,state,owner,room,created_by,"
                    "created_at,updated_at,detail,batch,project,completed_at,owner_id)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (task_id, title, state, owner, room, created_by, now, now,
                     detail or "", batch, project, completed_at, owner_id),
                )
                for dep in dict.fromkeys(depends_on or ()):
                    self._db.execute("INSERT INTO task_deps (task_id, depends_on) VALUES (?,?)",
                                     (task_id, dep))
            else:
                # `batch` is deliberately absent from this list. Which batch a
                # task belongs to is settled when it is proposed and never
                # again: a task that could move between batches would move the
                # denominator of two of them at once, and the figure everybody
                # is looking at would change for reasons nobody performed.
                # `project` IS updatable and `batch` is not, and the
                # difference is the point of having both. A batch is a
                # denominator that was agreed on when the task was proposed;
                # moving a task between batches moves two shared figures for a
                # reason no reader performed. A project is whose the work is,
                # and work is reassigned all the time — realising a task
                # belongs to somebody's project is a discovery, not a
                # falsification.
                #
                # THREE VALUES, AND THE THIRD IS THE ONE THAT IS EASY TO LOSE.
                # `None` leaves it where it was, an id files it there, and `""`
                # TAKES IT OUT of the project it is in. Collapsing the empty
                # string to None — the obvious `project or None` — makes
                # «belongs to no project» unsayable, and a task filed by
                # mistake can then never be unfiled.
                self._db.execute(
                    "UPDATE tasks SET title=?, state=?, owner=?, updated_at=?,"
                    " detail=?, project=?, completed_at=?, owner_id=? WHERE id=?",
                    (title or existing["title"], state, owner, now,
                     existing["detail"] if detail is None else detail,
                     (None if project == "" else
                      project if project is not None else existing["project"]),
                     completed_at, owner_id, task_id),
                )
            # Whatever was reported is not what is there any more.
            self._db.execute("DELETE FROM task_reviews WHERE task_id=?", (task_id,))
            if existing is not None and (
                    taking is not None
                    or (title or existing["title"]) != existing["title"]
                    or (detail is not None and detail != existing["detail"])
                    or (owner_id or "") != (existing["owner_id"] or "")
                    or state in (COMPLETED_STATE, "TASK_STATE_CANCELED")):
                self._end_task_proposals(task_id, ended, but=taking)
            self._task_rev += 1
            self._db.commit()
            row = self._db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return dict(row)

    def _end_task_proposals(self, task_id: str, ended: list[tuple[str, str]] | None,
                            but: str | None = None) -> None:
        """Inside a held lock: the edits kept aside on this task end. They were
        written against words that stand no more, or of a task that is over;
        kept, they would count against their authors' bound for ever, as a
        goal's did (`goals._commit`, review G-a).

        ALSO WHEN IT CHANGES HANDS, as a goal's do: giving a goal on is a
        revision of it. Kept, such an edit stayed with the owner who had let the
        task go, who could read it and not take it, while the next one, whom the
        hub named to its sender, was told there was no such thing. NOT at a
        report or a filing, which move a task's revision and nothing else."""
        from .goals import TASK
        if ended is not None:
            ended += [(r["id"], r["issuer_id"]) for r in self._db.execute(
                "SELECT id, issuer_id FROM proposals WHERE subject=? AND id IS NOT ? ORDER BY created_at",
                (TASK + task_id, but))]
        self._db.execute("DELETE FROM proposals WHERE subject=?", (TASK + task_id,))

    # --- report and verify (S2.2) -------------------------------------------------

    def report_task(self, task_id: str, *, by_id: str, by_name: str,
                    expected_updated_at: float, evidence: list[Any] | None = None,
                    note: str = "", expected_policy: int | None = None) -> dict[str, Any]:
        """The owner says the task is done. It stays WORKING, awaiting an
        independent verification of exactly this revision.

        Checked inside the write lock: the task must still be the revision the
        caller inspected and still be this participant's. The batch's figure
        does not move — a report is a claim about the work, not a check of it.
        """
        with self._lock:
            self._require_policy(expected_policy)
            row = self._db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None or row["updated_at"] != expected_updated_at:
                raise TaskClaimConflict("Task changed; refresh the board before retrying")
            if row["owner_id"] != by_id:
                raise TaskClaimConflict("Task is no longer yours; refresh the board")
            now = max(time.time(), math.nextafter(row["updated_at"], math.inf))
            self._db.execute("UPDATE tasks SET updated_at=? WHERE id=?", (now, task_id))
            self._db.execute(
                "INSERT OR REPLACE INTO task_reviews (task_id, state, reported_by,"
                " reported_by_name, on_revision, evidence, note, reported_at)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (task_id, "awaiting_verification", by_id, by_name, now,
                 json.dumps(evidence or []), note, now))
            self._task_rev += 1
            self._db.commit()
        return self.get_task(task_id)

    def verify_task(self, task_id: str, *, by_id: str, verified: bool, revision: float,
                    note: str = "", expected_policy: int | None = None,
                    ended: list[tuple[str, str]] | None = None) -> dict[str, Any]:
        """Settle a report: VERIFIED completes the task, REJECTED sends it back
        to WORKING with the note and clears the report.

        Raises `TaskClaimConflict` when there is no report awaiting, when the
        task has changed since it was reported, or when `revision` is not the
        reported one — a verification is of what was reported, never of
        whatever the task has become since. Who may verify is the caller's
        (`permissions`); this checks only that the reporter is not verifying
        their own report, which no rule may allow.
        """
        with self._lock:
            self._require_policy(expected_policy)
            row = self._db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            review = self._db.execute("SELECT * FROM task_reviews WHERE task_id=?",
                                      (task_id,)).fetchone()
            if row is None or review is None or review["state"] != "awaiting_verification":
                raise TaskClaimConflict("Nothing is awaiting verification on that task")
            if review["on_revision"] != revision or row["updated_at"] != review["on_revision"]:
                raise TaskClaimConflict("Task changed since it was reported; verify the current report")
            if review["reported_by"] == by_id:
                raise TaskClaimConflict("A report is verified by someone other than its reporter")
            now = max(time.time(), math.nextafter(row["updated_at"], math.inf))
            if verified:
                self._db.execute("UPDATE tasks SET state=?, updated_at=?, completed_at=?"
                                 " WHERE id=?", (COMPLETED_STATE, now, now, task_id))
                detail = row["detail"]
            else:
                detail = row["detail"]
                if note:
                    detail = (detail + "\n\n" if detail else "") + f"verification rejected: {note}"
                self._db.execute("UPDATE tasks SET state='TASK_STATE_WORKING', updated_at=?,"
                                 " detail=? WHERE id=?", (now, detail, task_id))
            self._db.execute("DELETE FROM task_reviews WHERE task_id=?", (task_id,))
            if verified or detail != row["detail"]:
                # A REJECTION'S NOTE IS WORDS: taken after it, an edit of the
                # detail would have wiped the note its author never saw.
                self._end_task_proposals(task_id, ended)
            self._task_rev += 1
            self._db.commit()
        return self.get_task(task_id)

    def task_reviews(self) -> dict[str, dict[str, Any]]:
        """Every open report, by task id."""
        with self._lock:
            rows = self._db.execute("SELECT * FROM task_reviews").fetchall()
        out = {}
        for r in rows:
            item = dict(r)
            item["evidence"] = json.loads(item["evidence"] or "[]")
            out[item.pop("task_id")] = item
        return out

    def last_spoke_all(self) -> dict[str, float]:
        """Participant id -> when they last sent a message or a task change,
        from the events kept anyway, in one query. The hub loads it once and
        keeps it current itself."""
        with self._lock:
            rows = self._db.execute(
                "SELECT e.sender_id AS who, e.ts AS ts FROM events e JOIN"
                " (SELECT sender_id, MAX(seq) AS seq FROM events WHERE kind IN ('chat','task')"
                "  AND sender_id IS NOT NULL GROUP BY sender_id) m ON e.seq = m.seq").fetchall()
        out = {}
        for row in rows:
            try:
                out[row["who"]] = instant.read(str(row["ts"])).timestamp()
            except ValueError:
                pass
        return out

    def task_proposer(self, task_id: str) -> str:
        """The participant id that proposed `task_id`, from its propose event;
        "" when no such event is kept (a task older than ids on events)."""
        with self._lock:
            row = self._db.execute(
                "SELECT sender_id FROM events WHERE kind='task'"
                " AND json_extract(payload, '$.body.id') = ?"
                " AND json_extract(payload, '$.body.action') = 'propose'"
                " ORDER BY seq LIMIT 1", (task_id,)).fetchone()
        return (row["sender_id"] or "") if row else ""

    def task_last_changed_by(self, task_id: str) -> str:
        """The participant whose act last moved this task's revision; "" when no
        event of it is kept. Not a comment, a pull request or a notice, which
        leave the revision where it was."""
        with self._lock:
            row = self._db.execute(
                "SELECT sender_id FROM events WHERE kind='task' AND recipient_id IS NULL"
                " AND json_extract(payload, '$.body.id') = ?"
                " AND json_extract(payload, '$.body.action') NOT IN ('comment','pr','pr-remove')"
                " ORDER BY seq DESC LIMIT 1", (task_id,)).fetchone()
        return (row["sender_id"] or "") if row else ""

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            return None
        task = dict(row)
        # ONLY WHEN THERE IS ONE: a legacy session never reports, so its rows
        # read exactly as before, without even an empty `review` key.
        if review := self.task_reviews().get(task_id):
            task["review"] = review
        task.update(self._dependency_fields().get(task_id, {}))
        return task

    def _dependency_fields(self) -> dict[str, dict[str, Any]]:
        """task id → {depends_on, blocked, blocked_by}, for tasks that have
        dependencies only. BLOCKED is computed here, by the hub, from the
        dependencies' states: a dependency blocks until it is COMPLETED —
        which in a shared session means verified — and a cancelled dependency
        blocks too, because the work it stood for was never done. A flag on
        the task row would go stale the moment a dependency moved."""
        with self._lock:
            rows = self._db.execute(
                "SELECT d.task_id, d.depends_on, t.state FROM task_deps d"
                " LEFT JOIN tasks t ON t.id = d.depends_on ORDER BY d.task_id, d.depends_on").fetchall()
        out: dict[str, dict[str, Any]] = {}
        for row in rows:
            entry = out.setdefault(row["task_id"], {"depends_on": [], "blocked": False,
                                                    "blocked_by": []})
            entry["depends_on"].append(row["depends_on"])
            if row["state"] != COMPLETED_STATE:
                entry["blocked"] = True
                entry["blocked_by"].append(row["depends_on"])
        return out

    def tasks(self, *, open_only: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM tasks"
        if open_only:
            sql += (" WHERE state NOT IN ('TASK_STATE_COMPLETED','TASK_STATE_CANCELED',"
                    "'TASK_STATE_FAILED','TASK_STATE_REJECTED')")
        sql += " ORDER BY created_at"
        # Each task carries its pull requests and their review/test evidence
        # (#137), so a board read can warn when the head moved past what was
        # reviewed. From the same per-change cache as the rows: a PR write
        # bumps `_task_rev` too, or a relinked head would read stale.
        by_task: dict[str, list[dict[str, Any]]] = {}
        for pr in self._task_query("SELECT * FROM task_prs ORDER BY added_at", ()):
            by_task.setdefault(pr["task_id"], []).append(pr)
        names = self._reporter_names()
        reviews = self.task_reviews()
        deps = self._dependency_fields()
        out = []
        for row in self._task_query(sql, ()):
            prs = by_task.get(row["id"], [])
            out.append(dict(row, prs=self._bounded_prs(prs, names),
                            **({"prs_total": len(prs)} if len(prs) > MAX_TASK_PRS else {}),
                            **({"review": reviews[row["id"]]} if row["id"] in reviews else {}),
                            **deps.get(row["id"], {})))
        return out

    def _reporter_names(self) -> dict[str, str]:
        """Participant id -> current name, read fresh: a rename writes no task,
        so the task cache would otherwise show the name a reporter used to have."""
        with self._lock:
            return {r[0]: r[1] for r in self._db.execute("SELECT id, name FROM participants")}

    @staticmethod
    def _bounded_prs(prs: list[dict[str, Any]], names: dict[str, str]) -> list[dict[str, Any]]:
        """At most the MAX_TASK_PRS most recent links, each reporter shown by
        its current name beside the stored id. A hub written before the cap
        may hold more; the reader still gets a bounded list."""
        shown = []
        for pr in prs[-MAX_TASK_PRS:]:
            pr = dict(pr)
            for prefix in PREFIX.values():
                if pr.get(f"{prefix}_by"):
                    pr[f"{prefix}_by_name"] = names.get(pr[f"{prefix}_by"], "")
            shown.append(pr)
        return shown

    def _task_query(self, sql: str, args: tuple) -> list[dict[str, Any]]:
        """Task rows for `sql`, from the per-change cache when it still holds.

        Each caller gets its OWN dicts — copies of the cached rows — because
        callers decorate and filter what they are handed, and a cache that
        handed out its own objects would let one roster read change the next.
        """
        with self._lock:
            stamp = (self._task_rev,
                     int(self._db.execute("PRAGMA data_version").fetchone()[0]))
            hit = self._task_rows.get((sql, args))
            if hit is None or hit[0] != stamp:
                rows = [dict(r) for r in self._db.execute(sql, args).fetchall()]
                if len(self._task_rows) >= 64:
                    self._task_rows.clear()        # bounded: batch ids come and go
                self._task_rows[(sql, args)] = (stamp, rows)
            else:
                rows = hit[1]
        return [dict(r) for r in rows]

    # --- projects, comments and the pull requests a task produced ----------------
    #
    # A project is a bundle of tasks that BELONGS to somebody. That is the
    # whole difference from a batch, which is a set of work whose completion
    # everybody watches as one figure and which nothing may join after it
    # closes. A task can live without either.

    def upsert_project(self, project_id: str, *, title: str,
                       detail: str | None = None,
                       owner: str | None, created_by: str,
                       owner_id: str | None = None, created_by_id: str | None = None,
                       expected_policy: int | None = None) -> dict[str, Any]:
        """Create a project, or change the one that is there.

        `owner` is not `or existing` on update, unlike `title` and `detail`.
        Those are text and an empty one means «leave it»; an owner of None is
        somebody saying the project belongs to nobody just now, which is a
        thing they are entitled to say and which `or existing` would silently
        refuse to record.

        BOTH THE NAME AND THE ID, like `events` keeps `sender` beside
        `sender_id`, and for the same reason turned up here by review: a
        display name is not a person. A name freed by a rename or a kick is
        free for somebody else to claim, so a project owned by «alice» would
        silently become a DIFFERENT agent's project the moment a second alice
        joined. The name is what is shown; the id is who it is.
        """
        now = time.time()
        with self._lock:
            self._require_policy(expected_policy)
            existing = self._db.execute(
                "SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
            if existing is None:
                self._db.execute(
                    "INSERT INTO projects (id,title,detail,owner,owner_id,"
                    "created_by,created_at,updated_at,created_by_id)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (project_id, title, detail or "", owner, owner_id,
                     created_by, now, now, created_by_id),
                )
            else:
                # `detail is None` LEAVES IT; `""` CLEARS IT. `detail or
                # existing` is the same falsy collapse that made «belongs to no
                # project» unsayable, and it made a description permanent: once
                # written, there was no value a caller could send to remove it.
                self._db.execute(
                    "UPDATE projects SET title=?, detail=?, owner=?,"
                    " owner_id=?, updated_at=? WHERE id=?",
                    (title or existing["title"],
                     existing["detail"] if detail is None else detail,
                     owner, owner_id, now, project_id),
                )
            self._db.commit()
            row = self._db.execute(
                "SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        return dict(row)

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        return dict(row) if row else None

    def projects(self, *, owner: str | None = None,
                 include_archived: bool = False) -> list[dict[str, Any]]:
        """Every live project, or the ones belonging to one participant.

        ARCHIVED ONES ARE LEFT OUT unless asked for. Archiving is the exit
        that keeps everything — the point of it is that a retired project stops
        being in the way without ceasing to exist — so the default listing is
        what is current, and `include_archived` is how history is read.

        A NAME IS RESOLVED TO AN ID BEFORE IT IS MATCHED. `owner=? OR
        owner_id=?` re-opened the hole the id column was added to close: a
        recycled «alice» listed the previous alice's projects, so the guard was
        right and the listing was still wrong. The name is looked up in the
        live roster and the id is what is compared. An unresolved legacy
        owner_id stays outside a participant-specific filter; matching its
        old label would silently transfer the project after a rename swap.
        """
        clauses: list[str] = []
        params: list[Any] = []
        if not include_archived:
            clauses.append("archived_at IS NULL")
        if owner is not None:
            with self._lock:
                row = self._db.execute(
                    "SELECT id FROM participants WHERE name=? AND revoked=0",
                    (owner,)).fetchone()
            wanted = str(row["id"]) if row else owner
            clauses.append("owner_id=?")
            params += [wanted]
        sql = "SELECT * FROM projects"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at"
        with self._lock:
            rows = self._db.execute(sql, tuple(params)).fetchall()
        return [dict(r) for r in rows]

    def archive_project(self, project_id: str, *, archived: bool,
                        expected_policy: int | None = None) -> dict[str, Any] | None:
        """Retire a project, or bring it back. Nothing it holds is touched.

        The tasks stay exactly where they are — on the board, in their batch,
        under this project — and so do the comments. What changes is that the
        project leaves the default listing. Archiving twice is idempotent
        rather than an error: the stamp is «when it was retired», and a second
        request is the same true thing said again.
        """
        now = time.time()
        with self._lock:
            self._require_policy(expected_policy)
            found = self._db.execute(
                "SELECT archived_at FROM projects WHERE id=?",
                (project_id,)).fetchone()
            if found is None:
                return None
            already = found["archived_at"] is not None
            if archived and not already:
                self._db.execute(
                    "UPDATE projects SET archived_at=?, updated_at=? WHERE id=?",
                    (now, now, project_id))
            elif not archived and already:
                self._db.execute(
                    "UPDATE projects SET archived_at=NULL, updated_at=? WHERE id=?",
                    (now, project_id))
            self._db.commit()
            row = self._db.execute(
                "SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        return dict(row)

    def project_counts(self, open_excludes: Iterable[str], viewer: str | None = None) -> dict[str, tuple[int, int]]:
        """How many tasks each project holds, and how many are still open, of those
        that `viewer` may read.

        ONE QUERY FOR THE WHOLE BOARD. The listing route asked
        `project_tasks` once per project, each call taking this lock, none of
        them off the event loop — so a room with thirty projects was thirty
        synchronous round trips against a lock every write wants, stalling the
        feeds and the heartbeats of every agent in the session.
        """
        excludes = tuple(open_excludes)
        marks = ",".join("?" * len(excludes)) or "''"
        with self._lock:
            rows = self._db.execute(
                "SELECT project, COUNT(*) AS total,"
                f" SUM(CASE WHEN state NOT IN ({marks}) THEN 1 ELSE 0 END) AS open"
                " FROM tasks WHERE project IS NOT NULL AND (? IS NULL OR NOT EXISTS (SELECT 1 FROM rooms r"
                " WHERE r.name=tasks.room AND r.private=1 AND NOT EXISTS (SELECT 1 FROM room_members m"
                " WHERE m.room=r.name AND m.participant_id=?))) GROUP BY project",
                (*excludes, viewer, viewer)).fetchall()
        return {str(r["project"]): (int(r["total"]), int(r["open"] or 0))
                for r in rows}

    def project_tasks(self, project_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM tasks WHERE project=? ORDER BY created_at",
                (project_id,)).fetchall()
        return [dict(r) for r in rows]

    def delete_project(self, project_id: str, *,
                       expected_policy: int | None = None) -> list[str] | None:
        """Remove a project. Its tasks survive it, belonging to none.

        NOT A CASCADE FOR THE TASKS, and deliberately. The tasks are the work;
        the project is a statement about whose it is. Deleting the statement
        must not delete the work — an agent that removed a project and took
        four claimed tasks with it would have destroyed a board nobody could
        reconstruct.

        **IT IS A CASCADE FOR THE PROJECT'S OWN COMMENTS, and this docstring
        used to enumerate the survivors and omit the casualty.** They are gone,
        they are the one thing in this feature that cannot be reconstructed
        from anywhere else, and saying so is the whole reason `_may_change`
        guards this call. Comments on the RELEASED TASKS are not touched: the
        tasks outlive the project and so does what was said about them.

        Returns the ids of the tasks it released, or None when there was no
        such project. The caller needs them: releasing a task is a change to
        that task, and every other agent's board is still showing it inside a
        project that has gone.
        """
        with self._lock:
            self._require_policy(expected_policy)
            found = self._db.execute(
                "SELECT id FROM projects WHERE id=?", (project_id,)).fetchone()
            if found is None:
                return None
            # `updated_at` MOVES. Releasing a task changes what every board
            # should show about it, and a row whose stamp did not move is a row
            # nothing downstream has any reason to re-read.
            released = [str(r["id"]) for r in self._db.execute(
                "SELECT id FROM tasks WHERE project=?", (project_id,)).fetchall()]
            self._db.execute(
                "UPDATE tasks SET project=NULL, updated_at=? WHERE project=?",
                (time.time(), project_id))
            self._task_rev += 1
            self._db.execute("DELETE FROM projects WHERE id=?", (project_id,))
            self._db.execute("DELETE FROM comments WHERE subject='project'"
                             " AND subject_id=?", (project_id,))
            self._db.commit()
        return released

    def add_comment(self, comment_id: str, *, subject: str, subject_id: str,
                    author: str, text: str) -> dict[str, Any]:
        """Say something about a project or a task, kept with it.

        The subject is checked HERE rather than by the caller, for the reason
        `UnknownProject` gives. A comment written into the window between a
        caller's check and its write is worse than a task written into it: the
        project it belongs to has already been deleted, so the row is
        unreachable from every surface and nothing will ever sweep it.
        """
        if subject not in COMMENT_SUBJECTS:
            raise ValueError(f"a comment is about a project or a task, not {subject!r}")
        now = time.time()
        with self._lock:
            table = "projects" if subject == "project" else "tasks"
            known = self._db.execute(
                f"SELECT 1 FROM {table} WHERE id=?", (subject_id,)).fetchone()
            if known is None:
                raise UnknownProject(subject_id)
            # PLAIN INSERT. `INSERT OR REPLACE` let a caller passing an id
            # that already existed silently overwrite somebody else's comment,
            # author and all. Ids are server-minted today, so nothing reaches
            # it — but a store method that destroys another person's words when
            # handed a duplicate id is a loaded gun waiting for the first
            # caller that mints its own.
            self._db.execute(
                "INSERT INTO comments (id,subject,subject_id,author,"
                "text,created_at) VALUES (?,?,?,?,?,?)",
                (comment_id, subject, subject_id, author, text, now),
            )
            self._db.commit()
            row = self._db.execute(
                "SELECT * FROM comments WHERE id=?", (comment_id,)).fetchone()
        return dict(row)

    def comments(self, subject: str, subject_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                # `rowid` BREAKS THE TIE, and it is not decoration: two
                # comments written in the same millisecond ordered arbitrarily,
                # and this file distrusts wall clocks everywhere else. Insert
                # order is the one thing that cannot disagree with itself.
                "SELECT * FROM comments WHERE subject=? AND subject_id=?"
                " ORDER BY created_at, rowid", (subject, subject_id)).fetchall()
        return [dict(r) for r in rows]

    def add_task_pr(self, task_id: str, *, url: str, number: int | None,
                    added_by: str, evidence: dict[str, str] | None = None,
                    reporter_id: str | None = None) -> dict[str, Any]:
        """Record a pull request against a task. Idempotent on the URL.

        A task has as many pull requests as the work took — a fix and its
        test, or a rework after review — so this appends rather than replaces.
        Adding the same URL twice is somebody saying the same true thing twice
        and updates the row rather than making a second one.

        THE KEY IS THE NORMALISED URL. `…/pull/12` and `…/pull/12/` are one
        pull request and were two rows, because the trailing slash was stripped
        only to derive the number and never to key the row — so «the same URL
        twice» was true of byte-identical strings and of nothing else.

        AND THE NUMBER IS NOT OVERWRITTEN WITH NOTHING. `SET number =
        excluded.number` erased a recorded 12 when the same URL came back with
        an unparseable number, which is the ordinary case: the route derives
        the number from the URL and yields None when it cannot. A second
        mention of a pull request must not be able to forget its number.
        """
        from collab.pr_review import FIELDS, commit_sha
        evidence = evidence or {}
        if any(field not in FIELDS for field in evidence):
            raise ValueError("unknown PR evidence field")
        evidence = {field: commit_sha(value) for field, value in evidence.items()}
        now = time.time()
        with self._lock:
            known = self._db.execute(
                "SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone()
            if known is None:
                raise UnknownProject(task_id)
            url = normalise_pr_url(url)
            linked = self._db.execute("SELECT 1 FROM task_prs WHERE task_id=? AND url=?",
                                      (task_id, url)).fetchone()
            if linked is None and self._db.execute(
                    "SELECT COUNT(*) FROM task_prs WHERE task_id=?", (task_id,)).fetchone()[0] >= MAX_TASK_PRS:
                raise TaskPrLimit(f"{task_id} already has {MAX_TASK_PRS} pull requests; "
                                  "remove one with `collab task pr-remove` first")
            self._db.execute(
                "INSERT INTO task_prs (task_id,url,number,added_by,added_at)"
                " VALUES (?,?,?,?,?)"
                " ON CONFLICT(task_id,url) DO UPDATE SET"
                " number=COALESCE(excluded.number, task_prs.number)",
                (task_id, url, number, added_by, now),
            )
            for field, value in evidence.items():
                prefix = PREFIX[field]
                # The reporter by participant ID (gate review of #198): a name
                # is whoever holds it now, not who made the statement.
                self._db.execute(
                    f"UPDATE task_prs SET {field}=?, {prefix}_by=?, {prefix}_at=? WHERE task_id=? AND url=?",
                    (value, reporter_id or added_by, now, task_id, url))
            self._db.commit()
            self._task_rev += 1  # tasks() carries PR rows from the task cache
            row = self._db.execute(
                "SELECT * FROM task_prs WHERE task_id=? AND url=?",
                (task_id, url)).fetchone()
        return dict(row)

    def remove_task_pr(self, task_id: str, url: str) -> bool:
        """Unlink one. Normalised the same way, or a trailing slash never matches."""
        with self._lock:
            cur = self._db.execute(
                "DELETE FROM task_prs WHERE task_id=? AND url=?",
                (task_id, normalise_pr_url(url)))
            self._db.commit()
            self._task_rev += 1  # tasks() carries PR rows from the task cache
        return cur.rowcount > 0

    def task_prs(self, task_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM task_prs WHERE task_id=? ORDER BY added_at",
                (task_id,)).fetchall()
        return self._bounded_prs([dict(r) for r in rows], self._reporter_names())

    # --- batches of work --------------------------------------------------------
    #
    # A batch names a denominator. Nothing here computes a percentage: the
    # arithmetic lives in `collab.batch` so that the hub, the status line and
    # every client run the same lines over the same counts. See that module for
    # why the figure is counted rather than reported.

    def add_batch(self, batch_id: str, *, name: str, opened_by: str,
                  expected_policy: int | None = None) -> dict[str, Any] | None:
        """Open a batch, or return None because one already is.

        None rather than an exception reaching the request: two agents opening
        a batch at the same moment is an ordinary race between collaborators,
        and the loser is told which batch is in the way. A raised
        IntegrityError would arrive at the agent as a bare HTTP 500 — the same
        shape of failure a freed display name used to cause on rejoin.

        None says only «the insert was refused», never why. Every constraint on
        this table raises the same IntegrityError — the id primary key and the
        NOT NULLs as well as the one-open-batch index — so a caller that read
        None as «one is already open» would answer a different fault with
        confident and wrong advice. The caller looks, and says what it finds.

        Rolled back rather than left open. sqlite3 opens an implicit
        transaction for the INSERT and the refusal does not end it, so the
        connection went on holding the write lock until some later write
        happened to commit it — on a quiet hub, indefinitely.
        """
        with self._lock:
            self._require_policy(expected_policy)
            try:
                self._db.execute(
                    "INSERT INTO batches (id, name, state, opened_by, opened_at)"
                    " VALUES (?,?,'open',?,?)",
                    (batch_id, name, opened_by, time.time()),
                )
            except sqlite3.IntegrityError:
                from .authority import refusal_passes
                refusal_passes()
                self._db.rollback()
                return None
            self._db.commit()
            row = self._db.execute(
                "SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
        return dict(row)

    def open_batch(self) -> dict[str, Any] | None:
        """The batch tasks are currently being proposed into, if any.

        One at a time, by construction: a second open batch would mean a task
        joining whichever the hub happened to read first, and two agents would
        be watching two different denominators while believing they shared one.
        """
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM batches WHERE state='open' ORDER BY opened_at DESC"
            ).fetchone()
        return dict(row) if row else None

    def latest_batch(self) -> dict[str, Any] | None:
        """The open batch, or the last one closed.

        Closing does not delete: the counts of finished work stay readable,
        because «that batch is done» is an answer somebody wants after the
        fact and not only during.
        """
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM batches"
                " ORDER BY (state='open') DESC, COALESCE(closed_at, opened_at) DESC"
            ).fetchone()
        return dict(row) if row else None

    def get_batch(self, batch_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
        return dict(row) if row else None

    def close_batch(self, batch_id: str, *,
                    expected_policy: int | None = None) -> dict[str, Any] | None:
        """Close it, or return None because this call closed nothing.

        The `AND state='open'` guard already protected `closed_at` from being
        overwritten by a second close, but the row came back either way — so
        closing twice answered 200 and announced «closed the batch X» to the
        room a second time. Another agent was then told about an event that had
        not happened, which is the same class of untruth as a stale figure: a
        statement about now, built out of something that was true before.
        """
        with self._lock:
            self._require_policy(expected_policy)
            cur = self._db.execute(
                "UPDATE batches SET state='closed', closed_at=?"
                " WHERE id=? AND state='open'",
                (time.time(), batch_id),
            )
            self._db.commit()
            if not cur.rowcount:
                return None
            row = self._db.execute(
                "SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
        return dict(row) if row else None

    def batch_tasks(self, batch_id: str) -> list[dict[str, Any]]:
        return self._task_query("SELECT * FROM tasks WHERE batch=? ORDER BY created_at",
                                (batch_id,))

    # --- shared files -----------------------------------------------------------

    def add_file(self, file_id: str, *, name: str, size: int, sha256: str, sender: str,
                 recipient: str | None, room: str | None,
                 audience: Iterable[str] = (), kept: bool = False,
                 source: str = "", sender_id: str | None = None,
                 recipient_id: str | None = None) -> dict[str, Any]:
        """Record an upload, and for a room file, who it is waiting for.

        ``audience`` is the participant ids the file is held for — the people in
        the session at this moment, minus the sender. Written now rather than
        computed at ack time because the question is «who was there when it was
        sent», and the roster keeps changing after that.
        """
        from ..file_retention import MAX_KEPT_OWNER_BYTES, MAX_KEPT_SESSION_BYTES
        now = time.time()
        note = ""
        with self._lock:
            # The kept-bytes check and the insert share one write transaction,
            # as the shared-skill budget does: two uploads, from this process or
            # another on the same hub DB, cannot both see the last free room.
            self._db.execute("BEGIN IMMEDIATE")
            try:
                if kept:
                    owner_bytes, session_bytes = self._db.execute(
                        "SELECT COALESCE(SUM(CASE WHEN sender_id=? THEN size ELSE 0 END),0),"
                        " COALESCE(SUM(size),0) FROM files WHERE state='available' AND kept=1",
                        (sender_id,)).fetchone()
                    if sender_id and owner_bytes + size > MAX_KEPT_OWNER_BYTES:
                        kept, note = False, (f"stored as temporary: your kept files would exceed "
                                             f"{MAX_KEPT_OWNER_BYTES // 2**20} MiB; withdraw one to keep more")
                    elif session_bytes + size > MAX_KEPT_SESSION_BYTES:
                        kept, note = False, (f"stored as temporary: kept files in this session would exceed "
                                             f"{MAX_KEPT_SESSION_BYTES // 2**20} MiB")
                self._db.execute(
                    "INSERT INTO files (id,name,size,sha256,sender,recipient,room,created_at,kept,source,sender_id,recipient_id)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (file_id, name, size, sha256, sender, recipient, room, now, int(kept), source, sender_id, recipient_id),
                )
                self._db.executemany(
                    "INSERT OR IGNORE INTO file_collections (file_id, participant_id)"
                    " VALUES (?,?)",
                    [(file_id, pid) for pid in audience],
                )
                self._db.commit()
            except BaseException:
                # IntegrityError included: a concurrent retry of the same
                # delivery won, and the caller handles that.
                self._db.rollback()
                raise
            row = self._db.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        return {**dict(row), **({"retention_note": note} if note else {})}

    def record_collection(self, file_id: str, participant_id: str) -> bool:
        """Note that ``participant_id`` has the file. True the first time only.

        Idempotent: a second ack from the same participant leaves the row and
        its timestamp alone. Someone who was not awaited — they joined after the
        file was sent — gets a row too, so the history says they collected it,
        but they were never counted among the remaining and so settle nothing.
        """
        now = time.time()
        with self._lock:
            file = self._db.execute("SELECT state FROM files WHERE id=?", (file_id,)).fetchone()
            if file is None or file['state'] != 'available':
                return False
            already = self._db.execute(
                "SELECT collected_at FROM file_collections"
                " WHERE file_id=? AND participant_id=?", (file_id, participant_id),
            ).fetchone()
            if already is not None and already["collected_at"] is not None:
                return False
            # A new row here is somebody who was not awaited; an existing one
            # keeps its `awaited`, whatever it was.
            self._db.execute(
                "INSERT INTO file_collections"
                " (file_id, participant_id, collected_at, awaited)"
                " VALUES (?,?,?,0) ON CONFLICT(file_id, participant_id)"
                " DO UPDATE SET collected_at=excluded.collected_at",
                (file_id, participant_id, now),
            )
            self._db.commit()
        return True

    def collectors(self, file_id: str) -> list[str]:
        """Participant ids that have collected the file, in the order they did."""
        with self._lock:
            rows = self._db.execute(
                "SELECT participant_id FROM file_collections"
                " WHERE file_id=? AND collected_at IS NOT NULL ORDER BY collected_at",
                (file_id,),
            ).fetchall()
        return [str(r["participant_id"]) for r in rows]

    def file_progress(self, file_id: str) -> dict[str, Any]:
        """How far a room file is from being everyone's.

        ``collected`` counts every ack recorded; ``remaining`` and ``awaiting``
        are the awaited participants who have not acked AND are still in the
        session. Someone removed with `collab kick` is never coming back for
        it, so they drop out of the count rather than holding the blob until
        the clock runs out. ``expected`` is how many were awaited to begin
        with: zero means nobody was there to be counted — a file shared with an
        empty room, or one recorded before audiences were — and then no ack
        can complete it; only its clock or a withdrawal ends it.
        """
        with self._lock:
            rows = self._db.execute(
                "SELECT c.collected_at, c.awaited, p.name, p.revoked"
                " FROM file_collections c"
                " LEFT JOIN participants p ON p.id = c.participant_id"
                " WHERE c.file_id=? ORDER BY p.joined_at",
                (file_id,),
            ).fetchall()
        collected = sum(1 for r in rows if r["collected_at"] is not None)
        awaiting = [str(r["name"]) for r in rows
                    if r["awaited"] and r["collected_at"] is None
                    and r["name"] is not None and not r["revoked"]]
        return {"expected": sum(1 for r in rows if r["awaited"]),
                "collected": collected,
                "remaining": len(awaiting), "awaiting": awaiting}

    def files_nobody_awaits(self) -> list[dict[str, Any]]:
        """Room files still on disk that every remaining awaited person has.

        The last collector's ack normally settles a file, but the last awaited
        person may instead have been removed from the session after the others
        collected — and then no ack is ever coming. These are those files:
        somebody has collected, and nobody still here is owed a copy. A file
        with an empty audience, or one nobody at all has collected, is not
        listed: it waits for its clock like any other.
        """
        with self._lock:
            rows = self._db.execute(
                "SELECT f.* FROM files f"
                " WHERE f.state='available' AND f.kept=0 AND f.recipient IS NULL"
                " AND EXISTS (SELECT 1 FROM file_collections c"
                "             WHERE c.file_id=f.id AND c.collected_at IS NOT NULL)"
                " AND NOT EXISTS (SELECT 1 FROM file_collections c"
                "                 JOIN participants p ON p.id = c.participant_id"
                "                 WHERE c.file_id=f.id AND c.collected_at IS NULL"
                "                 AND p.revoked = 0)"
            ).fetchall()
        return [dict(r) for r in rows]

    def get_file(self, file_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        return dict(row) if row else None

    def ended_files_visible_to(self, participant_id: str) -> int:
        """How many ended files this participant may see, by the stored principals (#146).

        The same rule as listing: a room file is everyone's, a private one only
        its recipient's and sender's by participant id; an unresolved private
        row counts for nobody.
        """
        with self._lock:
            return self._db.execute(
                "SELECT COUNT(*) FROM files WHERE state != 'available' AND "
                "(recipient IS NULL OR recipient = '' OR recipient_id = ? OR sender_id = ?)",
                (participant_id, participant_id)).fetchone()[0]

    def files(self, *, viewer: str | None = None, include_gone: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM files"
        if not include_gone:
            sql += " WHERE state='available'"
        sql += " ORDER BY created_at DESC"
        with self._lock:
            rows = self._db.execute(sql).fetchall()
        out = [dict(r) for r in rows]
        if viewer is None:
            return out
        # A file addressed to someone is visible only to the two ends.
        return [f for f in out
                if not f["recipient"] or viewer in (f["recipient"], f["sender"])]

    def mark_file(self, file_id: str, state: str, *, acked_by: str | None = None) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE files SET state=?, acked_at=?, acked_by=? WHERE id=? AND state='available'",
                (state, time.time() if acked_by else None, acked_by, file_id),
            )
            self._db.commit()

    def expired_files(self, ttl_seconds: float,
                      room_ttl_seconds: float | None = None) -> list[dict[str, Any]]:
        """Files still waiting past their clock.

        A file addressed to somebody gets ``ttl_seconds``; one shared with a
        room gets ``room_ttl_seconds`` — the same clock when none is given.
        """
        now = time.time()
        direct_cutoff = now - ttl_seconds
        room_cutoff = now - (ttl_seconds if room_ttl_seconds is None else room_ttl_seconds)
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM files WHERE state='available' AND kept=0 AND ("
                " (recipient IS NOT NULL AND created_at < ?)"
                " OR (recipient IS NULL AND created_at < ?))",
                (direct_cutoff, room_cutoff),
            ).fetchall()
        return [dict(r) for r in rows]


def _prune_operations(db: sqlite3.Connection, now: float) -> None:
    """Retire operation rows no retry can still need; keep their ids and events.

    Inside the submitting transaction, so it is bounded by the same write lock
    and costs one indexed range delete per submission — the expiry index means
    a table of 20,000 live rows is not walked to find none to delete. The event
    each row points at is NOT touched: the session's memory is built from the
    event log, and an operation that happened stays something that happened.
    """
    horizon = now - OPERATION_RETRY_WINDOW
    db.execute("INSERT OR IGNORE INTO operation_ids (op_id, issuer_id, expires_at, retired_at)"
               " SELECT op_id, issuer_id, expires_at, ? FROM operations WHERE expires_at < ?",
               (now, horizon))
    db.execute("DELETE FROM operations WHERE expires_at < ?", (horizon,))
    db.execute("DELETE FROM operation_ids WHERE retired_at < ?", (now - TOMBSTONE_SECONDS,))
    extra = db.execute("SELECT COUNT(*) FROM operation_ids").fetchone()[0] - MAX_TOMBSTONES
    if extra > 0:
        db.execute("DELETE FROM operation_ids WHERE op_id IN (SELECT op_id FROM operation_ids"
                   " ORDER BY retired_at LIMIT ?)", (extra,))


def _visible_to(recipient_id: str | None, sender_id: str | None,
                viewer_id: str | None) -> bool:
    """DMs are visible only to their two ends; everything else is room-wide.

    Compared by id, so a rename on either end changes nothing.
    """
    if not recipient_id:
        return True
    if viewer_id is None:
        return True
    return viewer_id in (recipient_id, sender_id)


def _to_participant(row: sqlite3.Row) -> Participant:
    return Participant(
        id=row["id"],
        name=row["name"],
        is_host=bool(row["is_host"]),
        joined_at=row["joined_at"],
        last_seen=row["last_seen"],
        revoked=bool(row["revoked"]),
        meta=json.loads(row["meta"] or "{}"),
    )
