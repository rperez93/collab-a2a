"""The local inbox the daemon writes and the agent reads.

Two consumers are served from one write: a JSONL file that ``collab listen
--follow`` tails (what a Monitor watches), and a SQLite table that gives
``collab recv`` a durable cursor and remembers the last ``seq`` for resume.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

from ..atomic import to_read
from ..protocol import KIND_CHAT, Envelope
from ..private_dirs import private_db, private_folder, private_open

#: How many unread rows an agent keeps before old room chatter is aged out.
#: A notice-mode monitor and a worker-driven agent never mark rows read, so
#: without a bound the unread backlog grows for the whole session (2,879 rows
#: in one live run), and every count and drain over it grows with it. 500 is
#: far beyond any batch a notice names (at most 40 seqs) and any page `recv`
#: returns (100 by default), so nothing an agent was just told about is near
#: the edge.
UNREAD_KEEP = 500

#: Kinds that carry no business of their own: an arrival, a presence change, a
#: status line. They may be aged once a notice or the worker has covered them.
_AGEABLE_KINDS = ("activity", "presence", "hello")

#: Hub events for the main agent itself, never aged before it reads them.
_FOR_MAIN = ("approval-security", "remote-outcome")

#: What the conversation worker actually consumes (worker_service.
#: CONVERSATION_KINDS). Only these can be "handled" by its cursor: it skips
#: files and system events, so its cursor passing them proves nothing.
_WORKER_KINDS = ("chat", "task", "project", "request", "response")

SCHEMA = """
CREATE TABLE IF NOT EXISTS inbox (
    seq     INTEGER PRIMARY KEY,
    ts      TEXT NOT NULL,
    kind    TEXT NOT NULL,
    sender  TEXT NOT NULL,
    payload TEXT NOT NULL,
    read    INTEGER NOT NULL DEFAULT 0,
    sender_id TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS repair_pending (seq INTEGER PRIMARY KEY);
"""

#: Brings an inbox written by an older collab up to SCHEMA. `sender_id` was
#: added so that «my own words» is judged by participant id rather than by
#: display name — see `unread_count`; a database from before it has rows with
#: no id, which that query judges by name as it always did.
MIGRATIONS = (
    "ALTER TABLE inbox ADD COLUMN sender_id TEXT NOT NULL DEFAULT ''",
)

#: How long a write here may wait for the database, and no longer.
#:
#: `record` is a synchronous sqlite call made from inside the daemon's `async
#: for` over the feed, so a busy wait does not block one write — it blocks the
#: heartbeat, the bridge and the feed together, for as long as it lasts.
#: Python's default is five seconds, which is enough to take a local lock past
#: READ_TIMEOUT and turn it into a reconnect. Sat well under STATUS_HEARTBEAT,
#: so a wait that does happen costs at most one beat.
BUSY_TIMEOUT_MS = 1000


def _without(kinds: tuple[str, ...]) -> tuple[str, list[Any]]:
    """A ``kind NOT IN (…)`` clause, or nothing when nothing is excluded.

    IN THE QUERY AND NOT AFTER IT, which is the whole point of taking the kinds
    this far down. A reader that fetched fifty rows and then dropped the ones it
    does not show ends up with fewer than fifty; the same subtraction applied to
    a COUNT gives a number of events that will never appear on screen, which is
    how a pane comes to say «3 new below» and then show nothing at all when you
    press End. What the caller does not draw must be out of the page, out of the
    limit and out of the count.
    """
    if not kinds:
        return "", []
    return f" AND kind NOT IN ({','.join('?' * len(kinds))})", list(kinds)


def _not_mine(name: str | None, participant_id: str | None) -> tuple[str, list[Any]]:
    """The clause that leaves out what this participant sent itself (`Inbox.unread_count` says by what)."""
    if participant_id:
        return (" AND NOT (CASE WHEN sender_id <> '' THEN sender_id = ?"
                " ELSE sender = ? END)"), [participant_id, name or ""]
    return (" AND sender <> ?", [name]) if name else ("", [])


class Inbox:
    def __init__(self, directory: Path, *, readonly: bool = False) -> None:
        """Open the inbox. `readonly` opens it WITHOUT WRITING ANYTHING.

        The ordinary path creates the directory, sets the journal mode, runs
        the schema and the migrations, and commits — four writes before a
        single row is read, which is right for the daemon and wrong for a
        reader that has promised to disturb nothing. `collab logs` says every
        file it opens is opened read-only, and opening an inbox to count the
        gaps in it broke that promise: its own test caught the mtimes moving.

        A read-only handle raises rather than creating a database that is not
        there, which is the correct answer for a session that has never
        received anything — there are no gaps in a log that does not exist.
        """
        self.dir = Path(directory)
        self.readonly = readonly
        if not readonly:
            private_folder(self.dir)
        self.jsonl = self.dir / "inbox.jsonl"
        self._lock = threading.Lock()
        with self._lock:
            self._db = self._connect_readonly() if readonly else self._connect()

    def _connect_readonly(self) -> sqlite3.Connection:
        """A handle that cannot write, for a reader that must not.

        No `mkdir`, no `PRAGMA journal_mode`, no schema, no migration, no
        commit. `mode=ro` also means the file must already exist: sqlite raises
        instead of quietly creating an empty database beside a session that
        merely has not received anything yet.

        `busy_timeout` is still set — it is a property of this connection
        rather than of the file — because the daemon is writing while this
        reads, which is the whole reason the file is in WAL mode.
        """
        db = sqlite3.connect(to_read(self.dir / 'inbox.db'),
                             uri=True, check_same_thread=False)
        db.row_factory = sqlite3.Row
        db.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        return db

    def _connect(self) -> sqlite3.Connection:
        """Open the inbox, set up the way every connection to it must be.

        In one place because there are two reasons to open it: starting up,
        and replacing a connection whose transaction could not be rolled back.
        """
        db = sqlite3.connect(private_db(self.dir / "inbox.db"), check_same_thread=False)
        db.row_factory = sqlite3.Row
        # WAL, because the readers are the point: `collab recv`, the viewer and
        # the status line all read this file while the daemon writes it, and
        # under the rollback journal a reader holding a snapshot locks the
        # daemon out of its own inbox. WAL lets them miss each other entirely.
        # It is set every time rather than once: the mode lives in the file,
        # and a database restored from a copy or created by an older collab
        # arrives without it.
        with contextlib.suppress(sqlite3.DatabaseError):
            db.execute("PRAGMA journal_mode=WAL")
        db.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        db.executescript(SCHEMA)
        for statement in MIGRATIONS:
            # Each one is idempotent by construction: a column that is
            # already there is a «duplicate column» error and nothing else.
            with contextlib.suppress(sqlite3.OperationalError):
                db.execute(statement)
        db.commit()
        return db

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def record(self, env: Envelope, *, repaired: bool = False) -> bool:
        """Store one event.  Returns False if this seq was already stored.

        Replay after a reconnect can legitimately resend an event we already
        have; the primary key makes that a no-op rather than a duplicate
        notification.

        THE JSONL IS WRITTEN BEFORE THE DATABASE COMMITS, and the order is not
        an accident — do not tidy it back. Resume asks the database for
        `last_seq`, so an event committed there is an event that will never be
        fetched again; if the process died between the commit and the append,
        the line stream that `collab listen --follow` tails —which is the
        arrangement every skill here prescribes— lost that message silently and
        for good, while `collab recv` still had it and the two views disagreed
        with nothing to say so.

        Written this way round the same crash costs a duplicate line instead,
        because resume re-delivers an event the log already has. That is the
        direction this codebase already argues for out loud in `wake`: an agent
        that was briefly broken should be told twice rather than not at all.
        """
        if env.seq is None:
            return False
        with self._lock:
            existing = self._db.execute(
                "SELECT 1 FROM inbox WHERE seq=?", (env.seq,)
            ).fetchone()
            if existing:
                return False
            try:
                self._db.execute(
                    "INSERT INTO inbox (seq, ts, kind, sender, sender_id, payload)"
                    " VALUES (?,?,?,?,?,?)",
                    (env.seq, env.ts, env.kind, env.sender, env.sender_id,
                     json.dumps(env.to_dict())),
                )
                self._db.execute(
                    "INSERT INTO meta (key, value) VALUES ('last_seq', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = "
                    "CAST(MAX(CAST(meta.value AS INTEGER), CAST(excluded.value AS INTEGER)) AS TEXT)",
                    (str(env.seq),),
                )
                if repaired:
                    # Commit the repair notice with the row. If replay fails
                    # on the next page, retry sees an existing inbox row; only
                    # this durable marker still tells a worker whose cursor is
                    # ahead of it that unseen work has arrived behind it.
                    self._db.execute("INSERT INTO repair_pending (seq) VALUES (?)", (env.seq,))
                # The append goes here, inside the lock and BEFORE the commit:
                # the commit is the moment the event becomes one we will never
                # ask for again, so nothing may become unfetchable while the log
                # a Monitor tails does not have it yet. Inside the lock because
                # two writers appending at once interleave their lines.
                with private_open(self.jsonl, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(env.to_dict(), ensure_ascii=False) + "\n")
                    fh.flush()
                self._db.commit()
            except sqlite3.IntegrityError:
                # SOMEBODY ELSE GOT THERE BETWEEN THE LOOK AND THE LEAP. The
                # primary key is doing its job and the answer is the same one
                # the SELECT above would have given: we already have this
                # event. Uncaught it reached `_connect_forever`'s general
                # handler, where it was logged as a dropped feed and counted as
                # a failure — and after eight of those the hint tells a guest
                # the hub is unreachable and to go and ask a human for a fresh
                # link, over a race that never left this machine.
                #
                # Through `_discard` for the same reason as the arm below: a
                # bare rollback that fails leaves the transaction open AND
                # turns this answer back into a raised exception, which lands
                # on the very hint this path was written to stop — undone by
                # its own error handler. A constraint-aborted INSERT leaves
                # nothing pending, so there is no orphan to commit here and
                # nothing is lost; what is at stake is the misdiagnosis and a
                # read transaction left pinning the WAL against checkpointing.
                self._discard()
                return False
            except BaseException:
                # AND THE APPEND CAN FAIL, not merely be interrupted — a
                # read-only state directory or a full disk raises right here.
                # Without this the write transaction escaped still open, and
                # everything after it read through the transaction rather than
                # the database: `last_seq` answered with a seq that had not
                # been committed, so the resume skipped that event, and the
                # next successful record committed the orphaned row alongside
                # its own. The seq then existed in the database, was absent
                # from the log, and could never be fetched again — the exact
                # divergence the ordering above exists to prevent, moved one
                # step along. Anything that leaves this block leaves it clean,
                # which `_discard` is responsible for even when the rollback
                # itself is what fails.
                #
                # BaseException rather than Exception, on purpose, and the
                # three cases are not equal. CancelledError and GeneratorExit
                # have no suspension point to arrive at: `record` is
                # synchronous, with no await and no yield. KeyboardInterrupt is
                # only mostly disarmed — the daemon, its one caller, installs
                # SIGINT as a handler that sets an event instead of raising,
                # but that install sits under a suppressed
                # NotImplementedError, so wherever `add_signal_handler` is
                # unavailable it never happens and the interrupt is not
                # disarmed here.
                #
                # Whether one then ARRIVES is a further question and nobody has
                # answered it: `spawn_daemon` passes `start_new_session=True`,
                # so on POSIX the daemon is in its own session and never sees
                # the terminal's Ctrl-C at all. What can be said is that
                # `daemon_main` wraps the whole run in `except
                # KeyboardInterrupt`, which is not what anybody writes for a
                # path they believe unreachable.
                #
                # Keep it either way. Moving this write off the event loop, the
                # next change this file is likely to see, opens the other two
                # the moment it lands, and a handler that holds only while
                # nobody threads the caller is a trap laid for whoever does.
                self._discard()
                raise
        return True

    def pending_repairs(self, limit: int = 1000) -> list[int]:
        """Recovered rows awaiting a durable main-agent/worker notice."""
        with self._lock:
            rows = self._db.execute(
                "SELECT seq FROM repair_pending ORDER BY seq LIMIT ?",
                (max(0, min(limit, 1000)),),
            ).fetchall()
        return [int(row["seq"]) for row in rows]

    def acknowledge_repairs(self, seqs: list[int]) -> None:
        """Call only after the corresponding notice is durable and deduplicated."""
        with self._lock:
            self._db.executemany("DELETE FROM repair_pending WHERE seq = ?",
                                 ((seq,) for seq in seqs))
            self._db.commit()

    def _discard(self) -> None:
        """Undo the half-written event, even when the rollback itself fails.

        A rollback that raises leaves the transaction OPEN, and everything
        after it reads through the transaction rather than through the
        database: `last_seq` answers with the uncommitted seq, the next
        `record` finds its own row and reports that we already have it, and
        the first write that does succeed commits the orphan behind it.
        Measured with both failing, the database ended [1, 50, 51] and the log
        [1, 51] — the divergence this ordering exists to prevent, arriving
        through the handler written for it.

        So the connection is closed, which discards the transaction whatever
        state it is in, and a fresh one is opened in its place. A new
        connection starts clean and reads only what was committed, which is
        the consistent state.

        Reopening rather than staying closed, because a transient fault must
        not become a permanent one: this object is built once and never
        rebuilt, so a closed connection would deafen the daemon for the rest
        of its life over one bad moment. Nothing is masked by recovering —
        a fault that persists, a full disk or a read-only directory, fails the
        append again immediately and is just as loud through that path.

        And if the reopen fails too, the closed connection stays: every later
        call then raises, the daemon reports a dropped feed and retries, and
        it is loud and stuck rather than quiet and wrong. Being stuck is the
        intended outcome there and not an oversight — a daemon nobody can hear
        from gets looked at; a log missing one message does not.

        Every failure in here is suppressed because the caller re-raises the
        ORIGINAL one, and that is the useful one: a full disk or a read-only
        directory is what a person can act on. Neither the rollback's
        complaint nor the reopen's may take its place.

        WHAT IS NOT KNOWN is how this is reached. The obvious theory —that the
        append and the rollback share a cause— was tested and did not hold: the
        rollback succeeded through a read-only directory, read-only `-wal` and
        `-shm`, unlinked `-wal` and `-shm`, and a read-only `inbox.db` —
        apparently because a WAL rollback discards frames rather than writing
        them, though that is the explanation offered for the outcome and not
        itself something anybody checked. Four clean rollbacks is the measured
        part. It could only be made to fail by injection. Genuine ENOSPC and a
        hardware EIO remain the candidates and neither is stageable without
        root, so this is three lines against a consequence that is silent, not
        against a rate anybody has measured. Do not quote a likelihood for it;
        there is not one.
        """
        try:
            self._db.rollback()
        except BaseException:
            with contextlib.suppress(BaseException):
                self._db.close()
            with contextlib.suppress(BaseException):
                self._db = self._connect()

    def last_seq(self) -> int:
        with self._lock:
            row = self._db.execute("SELECT value FROM meta WHERE key='last_seq'").fetchone()
        return int(row["value"]) if row else 0

    def unread_count(self, *, exclude_sender: str | None = None,
                     exclude_sender_id: str | None = None,
                     kinds: tuple[str, ...] = ()) -> int:
        """How many messages are waiting for you — that is, NOT YET DELIVERED.

        «Read» here means what `mark_read` says it means: the row was drained
        by `collab recv`, or printed by a full-delivery monitor. Compact notices leave it unread. It
        is not «somebody scrolled past it in `collab watch`», which is a human
        looking at the transcript and says nothing about whether the agent has
        seen it.

        Your own messages come back down the feed (that is what keeps every
        participant's log identical), but counting them as unread would show a
        badge for talking to yourself. Which ones are yours is judged by
        ``exclude_sender_id`` wherever the row carries a `fromId`, and by
        ``exclude_sender`` only for rows that do not — a display name is one
        rename away from being somebody else's, and two agents on one login
        commonly share one, so by name alone a renamed agent's own history
        became other people's unread mail and a same-named colleague's words
        were counted as already read.

        ``kinds`` narrows it to what somebody actually SAID. An arrival, a
        rename or a file notice is an event, not something anybody has to act
        on, and counting them told an agent it had «1 unread — nobody has acted
        on them» because a colleague had walked in.
        """
        others, args = _not_mine(exclude_sender, exclude_sender_id)
        sql = f"SELECT COUNT(*) AS c FROM inbox WHERE read=0{others}"
        if kinds:
            sql += f" AND kind IN ({','.join('?' * len(kinds))})"
            args.extend(kinds)
        with self._lock:
            row = self._db.execute(sql, tuple(args)).fetchone()
        return int(row["c"])

    def unread_figures(self, *, exclude_sender: str | None = None, exclude_sender_id: str | None = None) -> tuple[int, int]:
        """`unread_count` of everything and of what somebody said, in ONE pass over the rows: whoever writes the status wants both, often,
        and every row that is unread is looked at each time."""
        others, args = _not_mine(exclude_sender, exclude_sender_id)
        with self._lock:
            row = self._db.execute(f"SELECT COUNT(*) AS c, COALESCE(SUM(kind = ?), 0) AS said FROM inbox WHERE read=0{others}",
                                   (KIND_CHAT, *args)).fetchone()
        return int(row["c"]), int(row["said"])

    def notice_events(self, *, limit: int = 100, room: str | None = None,
                      exclude_sender: str = "", exclude_sender_id: str = "",
                      kinds: tuple[str, ...] = (), after: int = 0) -> list[Envelope]:
        """Peek at relevant unread events; filter before applying the page limit.

        A hundred presence rows or own echoes must not conceal a request just
        beyond the first page. No row is consumed by ringing the doorbell.
        """
        # Filter the server-owned alarm before LIMIT as well as in the live
        # digest. Otherwise restart/backlog polling silently loses the alarm.
        query = ("SELECT payload FROM inbox WHERE read=0 AND (kind IN "
                 "('chat','task','project','request','response') OR "
                 "(kind='system' AND json_extract(payload, '$.body.event') IN "
                 "('approval-security','remote-outcome')))")
        params: list[Any] = []
        if after:
            query += " AND seq > ?"
            params.append(after)
        if kinds:
            query += " AND kind IN (" + ",".join("?" for _ in kinds) + ")"
            params.extend(kinds)
        if room:
            query += " AND json_extract(payload, '$.room')=?"
            params.append(room)
        if exclude_sender_id:
            query += " AND (kind='system' OR NOT (sender_id=? OR (sender_id='' AND sender=?)))"
            params.extend([exclude_sender_id, exclude_sender])
        elif exclude_sender:
            query += " AND (kind='system' OR sender!=?)"
            params.append(exclude_sender)
        query += " ORDER BY seq LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._db.execute(query, params).fetchall()
        return [Envelope.from_dict(json.loads(row["payload"])) for row in rows]

    def remote_outcome_events(self, limit: int = 2000) -> list[Envelope]:
        """The hub's outcome events for remote requests, read or not."""
        with self._lock:
            rows = self._db.execute(
                "SELECT payload FROM inbox WHERE kind='system' AND "
                "json_extract(payload, '$.body.event')='remote-outcome' ORDER BY seq DESC LIMIT ?",
                (limit,)).fetchall()
        return [Envelope.from_dict(json.loads(row["payload"])) for row in reversed(rows)]

    def take_unread(self, limit: int = 100, *, mark: bool = True, exclude_sender: str | None = None,
                    exclude_sender_id: str | None = None) -> list[Envelope]:
        """The oldest unread. WITH A SENDER LEFT OUT IT IS LEFT OUT BEFORE THE PAGE IS CUT: a hundred of the reader's own words were a page of their own, and
        it was shown nothing, with status 0, while others' messages lay behind them."""
        others, args = _not_mine(exclude_sender, exclude_sender_id)
        others = f" AND (kind='system' OR ({others.removeprefix(' AND ')}))" if others else ""
        with self._lock:
            rows = self._db.execute(
                f"SELECT seq, payload FROM inbox WHERE read=0{others} ORDER BY seq LIMIT ?", (*args, limit)
            ).fetchall()
        if mark and rows:
            self.mark_shown([r["seq"] for r in rows])
        return [Envelope.from_dict(json.loads(r["payload"])) for r in rows]

    def mark_shown(self, seqs: list[int], *, own: str = "", own_id: str = "") -> str:
        """Of what has been shown: "" once it is marked, and why not where it cannot be. Tried for some four seconds, since the listener may be writing. THEN
        IT IS SAID AND NOT RAISED: the words are out already, and a traceback behind them, or before them, took them for lost. `own`: the reader's own words
        up to there go with them; nobody is shown those."""
        why = ""
        for attempt in range(4):
            try:
                with self._lock:
                    self._mark_read(seqs)
                    if own or own_id:
                        others, args = _not_mine(own, own_id)
                        self._db.execute(f"UPDATE inbox SET read=1 WHERE read=0 AND seq <= ? AND kind<>'system' AND NOT ({others.removeprefix(' AND ')})",
                                         (max(seqs), *args))
                        self._db.commit()
                return ""
            except sqlite3.OperationalError as exc:
                why = str(exc)
                with self._lock, contextlib.suppress(sqlite3.Error):
                    self._db.rollback()             # or this connection goes on holding what it had begun
                if attempt < 3:
                    time.sleep(0.05)
        return why

    def mark_read(self, seqs: list[int]) -> int:
        """These events have been put in front of the agent. Says how many
        rows that changed.

        THE ONE PLACE «READ» IS DECIDED, and the definition is DELIVERED: the
        row was drained by `collab recv`, or printed by the monitor the agent
        is watching (`collab listen --follow`). Before this only `recv` marked
        anything, so an agent whose monitor was the line stream —which is what
        every skill here prescribes— had every message it was shown counted
        against it for ever, and the status line's envelope grew to the size
        of the conversation.

        Called from a process that is not the daemon's, against a row the
        daemon may still be committing: the log line is appended BEFORE the
        commit (see `record`), so a tail can see the line while the row is a
        write transaction on another connection. The UPDATE waits on that
        transaction for `BUSY_TIMEOUT_MS`, which is longer than any commit
        here takes; if it does time out the row stays unread and `collab recv`
        clears it later, which is the behaviour this replaces and is loud
        rather than wrong. Marking must never take the monitor down.
        """
        seqs = [int(s) for s in seqs if s is not None]
        if not seqs:
            return 0
        for attempt in range(3):
            try:
                with self._lock:
                    return self._mark_read(seqs)
            except sqlite3.OperationalError:
                if attempt == 2:
                    return 0
                time.sleep(0.1)
        return 0

    def notice_batch(self, seqs: list[int], *, limit: int = 100, mark: bool = True,
                     exclude_sender_id: str = "", exclude_sender: str = "",
                     until: int = 0, ours: Callable[[int, bool], bool] | None = None) -> list[Envelope]:
        """`collab recv --notice`: exactly the events the last notice named,
        plus relevant unread events that arrived after it, oldest first and
        at most `limit`; those are marked read and nothing older is touched.
        Without a recorded notice it is the newest `limit` relevant unread.
        Before `until` only what is `ours(seq, addressed to the agent)`, and what
        the hub says: the rest a worker has answered (`attention.answered_since`)."""
        relevant = ("(kind IN ('chat','task','project','request','response') OR "
                    "(kind='system' AND json_extract(payload, '$.body.event') IN "
                    "('approval-security','remote-outcome')))")
        clean = sorted({int(s) for s in seqs if isinstance(s, int) and s > 0})
        # The agent's own words come back down the feed; not news to it.
        mine, mine_args = "", []
        if exclude_sender_id:
            mine = " AND (kind='system' OR NOT (sender_id=? OR (sender_id='' AND sender=?)))"
            mine_args = [exclude_sender_id, exclude_sender]
        elif exclude_sender:
            mine, mine_args = " AND (kind='system' OR sender!=?)", [exclude_sender]
        if ours is not None:
            mine += (" AND (seq >= ? OR kind='system' OR ours(seq, coalesce(json_extract(payload, '$.toId'), '') || "
                     "coalesce(json_extract(payload, '$.to'), '') <> ''))")
            mine_args.append(until)
        with self._lock:
            if ours is not None:
                self._db.create_function("ours", 2, lambda seq, direct: bool(ours(seq, bool(direct))))
            if clean:
                # FROM THE FIRST NAMED SEQ ON, not only the named ones: a notice
                # keeps at most 40 seqs plus the newest (attention.Digest), so a
                # burst of 100 named 41 and the rows between were never read.
                rows = self._db.execute(
                    f"SELECT seq, payload FROM inbox WHERE read=0 AND seq >= ? AND "
                    f"(seq IN ({','.join('?' * len(clean))}) OR {relevant}){mine} ORDER BY seq LIMIT ?",
                    (clean[0], *clean, *mine_args, limit)).fetchall()
            else:
                rows = list(reversed(self._db.execute(
                    f"SELECT seq, payload FROM inbox WHERE read=0 AND {relevant}{mine} "
                    "ORDER BY seq DESC LIMIT ?", (*mine_args, limit)).fetchall()))
        if rows and mark:
            self.mark_shown([r["seq"] for r in rows])
        return [Envelope.from_dict(json.loads(r["payload"])) for r in rows]

    def newest_to_ring_for(self, *, own_id: str = "", own_name: str = "") -> tuple[Envelope | None, bool]:
        """The newest that a bell rings for, and whether nobody has read it. WHATEVER STANDS BEHIND IT: of the last row alone it was asked before, and a status
        line of the listener's own hid a message, or hid that an alarm was rung for twice. Not this member's own words, by its id, or by its name where a row
        has none."""
        with self._lock:
            row = self._db.execute(
                "SELECT payload, read FROM inbox WHERE (kind IN ('chat','task','project','excerpt','request','response') "
                "AND NOT (CASE WHEN sender_id <> '' THEN sender_id = ? ELSE sender = ? END) OR kind='system' AND "
                "json_extract(payload, '$.body.event') IN ('approval-security','remote-outcome')) ORDER BY seq DESC LIMIT 1", (own_id, own_name)).fetchone()
        return (Envelope.from_dict(json.loads(row["payload"])), not row["read"]) if row else (None, False)

    def aged_count(self) -> int:
        with self._lock:
            row = self._db.execute("SELECT value FROM meta WHERE key='aged'").fetchone()
        return int(row["value"]) if row else 0

    def age(self, *, notice_seq: int = 0, worker_cursor: int = 0,
            self_id: str = "", self_name: str = "", protected: tuple[int, ...] = ()) -> int:
        """Bound the unread backlog: mark read what nobody will ever read, and
        count it. Says how many rows were aged.

        Only rows older than the UNREAD_KEEP-th newest unread row, and only
        rows already covered: by a delivered notice (`notice_seq`) or by the
        worker's cursor. Freely aged: activity, presence, hello, and room chat
        that names neither this participant's id nor its name. Anything
        addressed to it (a direct message, a task, a question naming it) is
        aged only once the worker's cursor shows the worker handled it, and a
        reply in any thread this participant has posted in is never aged. The
        hub's alarm and remote outcomes are never aged unread. Neither is a
        row awaiting repair, nor one in `protected` (rows the worker escalated
        or was told were repaired behind its cursor): a cursor past a row is
        not proof the worker handled it."""
        with self._lock:
            edge = self._db.execute("SELECT seq FROM inbox WHERE read=0 ORDER BY seq DESC LIMIT 1 OFFSET ?",
                                    (UNREAD_KEEP - 1,)).fetchone()
            covered = max(int(notice_seq or 0), int(worker_cursor or 0))
            if edge is None or covered <= 0:
                return 0
            # DEFENCE IN DEPTH: each clause below also requires seq <= covered
            # (or <= the worker cursor). This cap repeats it on purpose, so a
            # later edit to one clause cannot age a row nothing has covered.
            below = min(int(edge["seq"]) - 1, covered)
            names = [n.lower() for n in (self_id, self_name) if n]
            mention = " OR ".join("instr(lower(coalesce(json_extract(payload, '$.text'), '')), ?) > 0"
                                  for _ in names) or "0"
            not_main = ("NOT (kind='system' AND json_extract(payload, '$.body.event') IN "
                        f"({','.join('?' * len(_FOR_MAIN))}))")
            # ANY thread this participant has posted in. Thread ids are
            # free-form, so «whoever posted first» could be a peer's choice.
            own_threads = ("(SELECT DISTINCT json_extract(payload, '$.thread') FROM inbox "
                           "WHERE sender_id = ? AND json_extract(payload, '$.thread') IS NOT NULL)")
            free = (f"(kind IN ({','.join('?' * len(_AGEABLE_KINDS))}) OR "
                    "(kind='chat' AND coalesce(json_extract(payload, '$.toId'), '') = '' "
                    "AND coalesce(json_extract(payload, '$.to'), '') = '' "
                    f"AND NOT ({mention})))")
            handled = f"(seq <= ? AND kind IN ({','.join('?' * len(_WORKER_KINDS))}))"
            keep = sorted({int(s) for s in protected if isinstance(s, int) and s > 0})
            kept = f" AND seq NOT IN ({','.join('?' * len(keep))})" if keep else ""
            cur = self._db.execute(
                f"UPDATE inbox SET read=1 WHERE read=0 AND seq <= ? AND {not_main} AND "
                f"seq NOT IN (SELECT seq FROM repair_pending){kept} AND "
                # A reply in a thread this participant started is its own
                # business: never aged, whatever the worker's cursor says.
                f"coalesce(json_extract(payload, '$.thread'), '') NOT IN {own_threads} AND "
                f"(({free} AND seq <= ?) OR {handled})",
                (below, *_FOR_MAIN, *keep, self_id or "\0", *_AGEABLE_KINDS, *names, covered,
                 int(worker_cursor or 0), *_WORKER_KINDS))
            aged = int(cur.rowcount or 0)
            if aged:
                self._db.execute("INSERT INTO meta (key, value) VALUES ('aged', ?) ON CONFLICT(key) "
                                 "DO UPDATE SET value = CAST(value AS INTEGER) + ?", (str(aged), aged))
            self._db.commit()
        return aged

    def _mark_read(self, seqs: list[int]) -> int:
        """Under the lock. `take_unread` already holds it; `mark_read` takes it."""
        cur = self._db.execute(
            f"UPDATE inbox SET read=1 WHERE read=0 AND seq IN ({','.join('?' * len(seqs))})",
            seqs,
        )
        self._db.commit()
        return int(cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0)

    def all_events(self, limit: int = 100, *,
                   exclude: tuple[str, ...] = ()) -> list[Envelope]:
        """The last ``limit`` events, or every one of them when it is 0.

        SQLite reads a negative LIMIT as no limit at all, which is how «show me
        the whole conversation» is said without building the query twice.
        """
        clause, extra = _without(exclude)
        with self._lock:
            rows = self._db.execute(
                f"SELECT payload FROM inbox WHERE 1=1{clause} "
                "ORDER BY seq DESC LIMIT ?",
                (*extra, limit if limit > 0 else -1),
            ).fetchall()
        return [Envelope.from_dict(json.loads(r["payload"])) for r in reversed(rows)]

    def holding(self, words: tuple[str, ...], limit: int) -> list[Envelope]:
        """Those of the last ``limit`` events that have one of these words anywhere in them, oldest first. SOUGHT IN THE TEXT AS IT IS KEPT, and
        only what is found is made into events: for whoever asks again and again for a kind of event that there is nearly never."""
        with self._lock:
            rows = self._db.execute(
                "SELECT payload FROM (SELECT seq, payload FROM inbox ORDER BY seq DESC LIMIT ?) "
                f"WHERE {' OR '.join('instr(payload, ?)' for _ in words)} ORDER BY seq",
                (limit, *words)).fetchall()
        return [Envelope.from_dict(json.loads(r["payload"])) for r in rows]

    def missed(self, seq: int) -> bool:
        """Did the live feed pass over this event? Its cursor is beyond it and
        it is not here. One that is still to come is not missed."""
        with self._lock:
            last = self._db.execute("SELECT value FROM meta WHERE key='last_seq'").fetchone()
            return last is not None and int(last["value"]) > seq and self._db.execute(
                "SELECT 1 FROM inbox WHERE seq=?", (seq,)).fetchone() is None

    def before(self, seq: int, limit: int = 200, *, exclude: tuple[str, ...] = (),
               only: str = "") -> list[Envelope]:
        """The ``limit`` events immediately before ``seq``, oldest first; of the
        one kind ``only``, if given (see `after`).

        What the viewer reaches for when somebody scrolls off the top of what
        it opened with: the log is complete on disk, so running out of screen
        is not the same as running out of conversation.
        """
        clause, extra = _without(exclude)
        if only:
            clause, extra = clause + " AND kind = ?", [*extra, only]
        with self._lock:
            rows = self._db.execute(
                f"SELECT payload FROM inbox WHERE seq < ?{clause} "
                "ORDER BY seq DESC LIMIT ?",
                (seq, *extra, limit if limit > 0 else -1),
            ).fetchall()
        return [Envelope.from_dict(json.loads(r["payload"])) for r in reversed(rows)]

    def after(self, seq: int, limit: int = 200, *, exclude: tuple[str, ...] = (),
              only: str = "") -> list[Envelope]:
        """The ``limit`` events immediately after ``seq``, oldest first; of the
        one kind ``only``, if given – in the query, for the reason `_without`
        gives, and so a long chat is not decoded to find one operation."""
        clause, extra = _without(exclude)
        if only:
            clause, extra = clause + " AND kind = ?", [*extra, only]
        with self._lock:
            rows = self._db.execute(
                f"SELECT payload FROM inbox WHERE seq > ?{clause} "
                "ORDER BY seq LIMIT ?",
                (seq, *extra, limit if limit > 0 else -1),
            ).fetchall()
        return [Envelope.from_dict(json.loads(r["payload"])) for r in rows]

    def first(self, limit: int = 50, *,
              exclude: tuple[str, ...] = ()) -> list[Envelope]:
        """The oldest ``limit`` events: the beginning of the conversation."""
        clause, extra = _without(exclude)
        with self._lock:
            rows = self._db.execute(
                f"SELECT payload FROM inbox WHERE 1=1{clause} ORDER BY seq LIMIT ?",
                (*extra, limit if limit > 0 else -1),
            ).fetchall()
        return [Envelope.from_dict(json.loads(r["payload"])) for r in rows]

    def count_after(self, seq: int, *, exclude: tuple[str, ...] = ()) -> int:
        """How many events are newer than ``seq``.

        A count and not a fetch: the viewer holds a window of the conversation
        and still has to say how much is below it, which is the number and not
        the messages.

        ``exclude`` has to match whatever the caller is going to SHOW. The
        viewer counts with this to say «N new below», and a count taken over a
        wider set than the pane draws is a promise of messages that are not
        there.
        """
        clause, extra = _without(exclude)
        with self._lock:
            row = self._db.execute(
                f"SELECT COUNT(*) AS c FROM inbox WHERE seq > ?{clause}",
                (seq, *extra),
            ).fetchone()
        return int(row["c"])

    def has_before(self, seq: int, *, exclude: tuple[str, ...] = ()) -> bool:
        """Is there anything older than ``seq`` in here?

        Asked rather than inferred from the seq itself: the numbers are the
        hub's, and a participant never receives what was said in other people's
        direct messages, so «my oldest is 12» does not mean eleven are missing.

        ``exclude`` for the same reason every other read here takes it, and it
        was the one path that did not. This answer labels the pane «older above
        (keep scrolling, or g)», and `load_older` is what has to produce them —
        so an answer taken over a wider set than that call draws from is an
        offer nothing can fill. A daemon publishes its state before anybody
        speaks, which puts undrawable rows at the very bottom of the inbox,
        which is exactly where this question gets asked.
        """
        clause, extra = _without(exclude)
        with self._lock:
            row = self._db.execute(
                f"SELECT 1 FROM inbox WHERE seq < ?{clause} LIMIT 1",
                (seq, *extra),
            ).fetchone()
        return row is not None

    def verify_replay(self, after: int, through: int) -> None:
        """Remember a contiguous authenticated replay, including private gaps."""
        with self._lock:
            row = self._db.execute("SELECT value FROM meta WHERE key='verified_through'").fetchone()
            before = int(row[0]) if row else 0
            if after <= before and through > before:
                self._db.execute("INSERT OR REPLACE INTO meta VALUES ('verified_through', ?)", (str(through),))
                self._db.commit()

    def gaps(self, limit: int = 1000) -> list[int]:
        """Unverified holes in the global sequence, never a loss count.

        Other participants' private DMs consume sequence numbers too. Only a
        viewer-filtered replay from the hub can establish that an event this
        participant was entitled to receive is actually absent.
        """
        # Global seqs can jump by millions when other agents exchange DMs.
        # Never allocate range(min, max): a diagnostic must stay small even
        # when the peer's sequence space is huge. SQL finds only the gaps and
        # this method returns a bounded sample for an explicitly unverified hint.
        limit = max(0, min(limit, 1000))
        missing: list[int] = []
        with self._lock:
            verified = self._db.execute("SELECT value FROM meta WHERE key='verified_through'").fetchone()
            floor = int(verified[0]) if verified else 0
            rows = self._db.execute(
                "SELECT previous, seq FROM (SELECT seq, LAG(seq) OVER (ORDER BY seq) "
                "AS previous FROM inbox) WHERE seq > previous + 1 AND seq > ? + 1 LIMIT ?", (floor, limit)
            )
            for row in rows:
                start = max(row["previous"], floor) + 1
                count = min(row["seq"] - start, limit - len(missing))
                missing.extend(range(start, start + count))
                if len(missing) >= limit:
                    break
        return missing
