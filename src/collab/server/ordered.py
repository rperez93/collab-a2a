"""The ordered record of a store's writes, for a session of several voting machines (H6.5). NOTHING IN COLLAB REACHES THIS.

`server/quorum.py` says who may write and what is settled. This is the way between a `Store` and that record: each commit
is one entry, and it is a commit only once a majority of the machines has the entry on disk. No hub stands in front of it,
nothing enrols a voter, and automatic promotion is not built (`quorum.promote` refuses). What has been shown, of a `Store` for each
of three machines, is in tests/test_a_majority_has_each_write_before_it_is_one.py (in one process) and in
tests/test_three_stores_keep_one_history.py (in three, killed and cut off).

THE ROWS AND NOT THE STATEMENTS. A statement may choose its rows by a plan that differs between two versions of SQLite; a
row is a row. They are taken by triggers THAT LIVE IN THE CONNECTION (`watch`): no part of the file, gone with it, and
rolled back with the transaction they belong to. The forty-one places of `store.py` that commit are not touched.

VALUES TRAVEL BY THEIR TYPE AND ARE NEVER EXECUTED. Text and bytes go as hexadecimal: SQLite's own `quote()` ends a text
at its first NUL, so two machines kept the beginning of what the third had whole (review of the design, 4). They are bound
as parameters where they arrive, and a table or a column that is not there is refused.

AT REST SUCH A FILE SAYS `standby`, with the reason `voters`, on the machine that leads too. The fence of H6.1 then
refuses every other writer: a second process, an older collab, `sqlite3` by hand. Only this connection opens it, inside
its own transaction, so nobody else ever reads `active`.

ONE THREAD OWNS THE VOTER (`Record`), because its connection belongs to the thread that made it and because it must never
wait: it does not take the store's lock, which a committer holds while it waits for that thread.

WHAT A WRITER CAN BE TOLD: `Paused`, nothing was written anywhere; `NotKnown`, it may be there, now or later. An entry
that no majority had in time is not taken back, since it cannot be: it is on this machine's record and may be on
another's. The store takes nothing more until it is known what became of it.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import queue
import re
import sqlite3
import tempfile
import threading
import time
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from typing import Any, Callable, Iterable

from . import authority
from .quorum import LEADS, Refused, Voter
from ..private_dirs import private_db

logger = logging.getLogger("collab.hub")

#: What the `authority` row of such a file says at rest, beside `standby`: a copy of a session (H6.2) says nothing there.
VOTERS = "voters"

#: How long a commit waits for a majority. The hub's own slowest fsync, behind another program's, was 2.7 s.
WAIT = 3.0

#: Seconds between two signs of life of a leader that has nothing to send, and how long one is believed without any: more
#: than that slowest fsync. WHO IS RIGHT NEVER HANGS ON THEM: too short, and a healthy leader is replaced for nothing.
BEAT, PATIENCE = 1.0, 4.0

#: The form of an entry. One of another form is refused: with its rows under a name that this version does not look at, it
#: was put in as an empty one, and the files were no longer the same.
FORM = 1

#: The largest entry, as it travels. A voter holds one in memory. Known before anything is written.
MOST = 8 * 1024 * 1024

#: What goes to another machine, or comes into this file, at a time: as many entries as fit, and one at least. A machine that
#: was away for ten thousand of them was read all of it by the one thread that every write needs, again after each silence.
AT_A_TIME, SO_MANY = 1024 * 1024, 256

#: The pause after a silence, or a disk that is full: longer each time, up to this.
PAUSES = 0.05, 1.0

#: Tables that are this module's and the fence's own, and no row of the session.
_OURS = ("authority", "record_applied")

#: REFUSED, in this cut. A later one puts in what is settled first, and only then changes the tables.
OTHER_TABLES = "this build's tables are not those the voters began with; a session of voters does not take a new version yet"

LEFT = "it is not known yet whether an earlier write is stored"

_READS = re.compile(r"\s*(SELECT|PRAGMA|EXPLAIN|ROLLBACK)\b", re.I)
_BEGINS = re.compile(r"\s*BEGIN\b", re.I)
_NOT_HERE = re.compile(r"\s*(CREATE|ALTER|DROP|COMMIT|END|SAVEPOINT|RELEASE|ATTACH|DETACH|VACUUM|REINDEX)\b|\s*UPDATE\s+authority\b", re.I)


class Paused(Exception):
    """Not written, and written nowhere: this machine does not lead, or an earlier write is still to be settled. SAID OF
    THIS ATTEMPT ALONE: an operation that is asked for again may be on a record from its first one. Whoever answers a
    request that carries an id has to say «not known» here (a condition for the hub, section 13 of the design)."""


class NotKnown(Exception):
    """It may be there, now or later: it is on a record, and no majority was heard to have it."""


class TooLarge(Exception):
    """Not written: more than one entry may hold."""


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


# --- the rows a transaction changed ------------------------------------------------------

def shape(db: sqlite3.Connection) -> dict[str, tuple[list[str], list[str]]]:
    """Table → (its columns, its key's columns, none for one that is known by its rowid)."""
    out = {}
    for name, sql in db.execute("SELECT name, sql FROM main.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
        if name in _OURS:
            continue
        columns = [(row[1], row[5]) for row in db.execute(f"PRAGMA main.table_info({_q(name)})").fetchall()]
        bare = re.search(r"WITHOUT\s+ROWID\s*;?\s*$", sql or "", re.I)
        out[name] = ([c for c, _ in columns], [c for c, place in columns if place] if bare else [])
    return out


def _real(value: float) -> str:
    """A number as Python writes it, ONE SPELLING ON EVERY MACHINE. SQLite's own `quote()` has as many as it has versions: 3.45 says «Inf» where 3.54 says
    `9.0e+999`, which this file could not read, and of one number in thirty thousand 3.45 loses the last bit, times by the clock among them:
    two machines had another number than the third, and nobody was told."""
    return repr(value)


def _carried(value: str) -> str:
    """SQL for one value as text: its type's letter, and what brings it back exactly."""
    return (f"CASE typeof({value}) WHEN 'null' THEN 'n' WHEN 'integer' THEN 'i' || {value} WHEN 'real' THEN 'r' || carried_real({value})"
            f" WHEN 'text' THEN 't' || hex(CAST({value} AS BLOB)) ELSE 'b' || hex({value}) END")


def _value(carried: Any) -> Any:
    """What `_carried` made, back. Raises ValueError for anything else: it came from another machine."""
    if not isinstance(carried, str) or not carried:
        raise ValueError("not a value")
    kind, rest = carried[0], carried[1:]
    if carried == "n":
        return None
    if kind == "i" and re.fullmatch(r"-?[0-9]{1,19}", rest):
        return int(rest)
    if kind == "r" and re.fullmatch(r"-?([0-9]+(\.[0-9]+)?(e[+-]?[0-9]+)?|[Ii]nf)", rest):     # «not a number» is none: SQLite keeps it as NULL
        return float(rest)
    if kind in "tb" and re.fullmatch(r"([0-9A-F]{2})*", rest):
        data = bytes.fromhex(rest)
        return data if kind == "b" else data.decode("utf-8", errors="strict")
    raise ValueError("not a value")


def watch(db: sqlite3.Connection) -> dict[str, tuple[list[str], list[str]]]:
    """Have this connection write down each row it changes, in a table of its own. After the file's tables are as they are
    to stay: SQLite refuses to drop a column that a trigger names."""
    tables = shape(db)
    db.create_function("carried_real", 1, _real, deterministic=True)
    db.execute("PRAGMA recursive_triggers=ON")          # or a REPLACE takes a row away and no trigger says so
    db.execute("CREATE TEMP TABLE taken (i INTEGER PRIMARY KEY, verb TEXT, tab TEXT, old TEXT, new TEXT, row TEXT)")
    for name, (columns, key) in tables.items():
        def text(who: str, names: Iterable[str]) -> str:
            return "json_array(" + ",".join(_carried(f"{who}.{_q(c)}") for c in names) + ")"

        def where(who: str) -> str:
            return text(who, key) if key else f"json_array('i' || {who}.rowid)"
        for verb, old, new, row in (("I", "NULL", where("NEW"), text("NEW", columns)), ("U", where("OLD"), where("NEW"), text("NEW", columns)),
                                    ("D", where("OLD"), "NULL", "NULL")):
            event = {"I": "INSERT", "U": "UPDATE", "D": "DELETE"}[verb]
            literal = name.replace("'", "''")
            db.execute(f"CREATE TEMP TRIGGER {_q(f'taken_{verb}_{name}')} AFTER {event} ON main.{_q(name)} BEGIN"
                       f" INSERT INTO taken (verb, tab, old, new, row) VALUES ('{verb}', '{literal}', {old}, {new}, {row}); END")
    return tables


def take(db: sqlite3.Connection) -> list[list[Any]]:
    """What the open transaction has changed so far, in order, and forget it."""
    size = db.execute("SELECT COALESCE(SUM(40 + length(tab) + COALESCE(length(old),0) + COALESCE(length(new),0)"
                      " + COALESCE(length(row),0)), 0) FROM temp.taken").fetchone()[0]
    if size > MOST:
        raise TooLarge(f"one write of {size // 1024} KiB; an entry holds {MOST // 1024}")
    rows = [[verb, tab, old and json.loads(old), new and json.loads(new), row and json.loads(row)]
            for verb, tab, old, new, row in db.execute("SELECT verb, tab, old, new, row FROM temp.taken ORDER BY i").fetchall()]
    if rows:
        db.execute("DELETE FROM temp.taken")
    return rows


def put(db: sqlite3.Connection, tables: dict[str, tuple[list[str], list[str]]], rows: Any) -> None:
    """The same changes, in this file: inside the caller's transaction, on a file that is open for it.

    A ROW TOO MANY IS NOT WRITTEN OVER. One that the leader's statement replaced comes as a deletion of its own
    (`recursive_triggers`), so an insert that meets a row here meets one that the leader did not have."""
    if not isinstance(rows, list):
        raise Refused("bad_entry", "an entry without a list of rows")
    for each in rows:
        try:
            verb, tab, old, new, row = each
            columns, key = tables[tab]
            names = key or ["rowid"]
            old, new, row = ([_value(v) for v in part] if part is not None else None for part in (old, new, row))
            if (verb not in ("I", "U", "D") or (old is None) != (verb == "I") or (new is None) != (verb == "D")
                    or (row is None) != (verb == "D") or any(len(part) != len(names) for part in (old, new) if part is not None)
                    or (row is not None and len(row) != len(columns))):
                raise ValueError("not a change")
        except KeyError:
            raise Refused("other_schema", "an entry names a table that this file does not have") from None
        except (ValueError, TypeError) as exc:
            raise Refused("bad_entry", f"an entry that this machine cannot read ({exc})") from None
        if old is not None and db.execute(f"DELETE FROM main.{_q(tab)} WHERE " + " AND ".join(
                f"{c if c == 'rowid' else _q(c)} IS ?" for c in names), old).rowcount != 1:
            # THE LEADER HAD THIS ROW. Gone on with, an update put it in here, and hid that the two files are not the same.
            raise Refused("diverged", f"an entry changes a row of {tab} that this file does not have")
        if row is not None:
            into, values = ([_q(c) for c in columns], row) if key else (["rowid", *(_q(c) for c in columns)], [new[0], *row])
            db.execute(f"INSERT INTO main.{_q(tab)} ({','.join(into)}) VALUES ({','.join('?' * len(values))})", values)


# --- the file ------------------------------------------------------------------------------

def schema(db: sqlite3.Connection) -> str:
    """The tables and indexes of the file in one word. Entries are made and applied under the same one, or not at all."""
    said = sorted((kind, name, sql or "") for kind, name, sql in db.execute(
        "SELECT type, name, sql FROM main.sqlite_master WHERE type IN ('table', 'index') AND name NOT LIKE 'sqlite_%'")
        if name != "record_applied")
    return hashlib.sha256(json.dumps(said).encode()).hexdigest()[:32]


def for_voters(path: Path | str) -> None:
    """Make a session's file one that a majority writes. All the voters begin with the same file, so once, before it is
    copied to them; and only one that is `active`, whoever may do so being somebody else's to say."""
    with contextlib.closing(sqlite3.connect(str(path), isolation_level=None)) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            if authority.read(db)["state"] != authority.ACTIVE:
                raise Refused("not_active", "only a file that holds its session becomes the voters'")
            db.execute("CREATE TABLE record_applied (one INTEGER PRIMARY KEY CHECK (one = 1), n INTEGER NOT NULL, schema TEXT NOT NULL)")
            db.execute("INSERT INTO record_applied VALUES (1, 0, ?)", (schema(db),))
            db.execute("UPDATE authority SET state=?, reason=?", (authority.STANDBY, VOTERS))
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")       # all of it in the one file that is about to be copied


def _tables_after(path: Path | str) -> tuple[str, str]:
    """(what the entries of this file are made under, what its tables would be once this build's store had opened it).
    LOOKED AT BESIDE IT: opened first and looked at then, a newer build had changed the tables already, refused the file, and
    so did the older one from then on – all three machines, if they were updated together. A store on a file with the same
    tables and no rows does what it would do here."""
    with contextlib.closing(sqlite3.connect(f"{Path(path).absolute().as_uri()}?mode=ro", uri=True)) as db:
        if not is_voters(authority.read(db)):
            raise Refused("not_voters", "this file is not one that a majority writes")
        made_under = db.execute("SELECT schema FROM record_applied").fetchone()[0]
        parts = [sql for (sql,) in db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%'"
                                              " ORDER BY type='trigger', type='index', rowid")]
        version = db.execute("PRAGMA user_version").fetchone()[0]
    from .store import Store
    with tempfile.TemporaryDirectory(prefix="collab-tables-") as folder:
        beside = Path(folder) / "tables.db"
        with contextlib.closing(sqlite3.connect(beside)) as db:
            db.execute("BEGIN")                         # or each of 300 is a commit, and a start took five seconds
            for sql in parts:
                db.execute(sql)
            db.execute(f"PRAGMA user_version={int(version)}")
            db.commit()
        store = Store(beside)
        try:
            return made_under, schema(store._db)
        finally:
            store.close()


def is_voters(held: dict[str, Any]) -> bool:
    """Is this `authority` row a voter's file, and not a copy of a session that another machine hosts? THE ONE PLACE that
    says so: both say `standby`."""
    return held.get("state") == authority.STANDBY and held.get("reason") == VOTERS


def _open(db: sqlite3.Connection) -> None:
    if db.execute("UPDATE authority SET state=? WHERE state=? AND reason=?", (authority.ACTIVE, authority.STANDBY, VOTERS)).rowcount != 1:
        raise Refused("not_voters", "this file is not one that a majority writes")


def _close(db: sqlite3.Connection, n: int) -> None:
    """Entry `n` is in this file now, and the file is shut. THE NUMBER FIRST, since its table is fenced like any other. From
    `n - 1` alone: an entry that could not be put in is not stepped over by the next one."""
    if db.execute("UPDATE record_applied SET n=? WHERE n=?", (n, n - 1)).rowcount != 1:
        raise Refused("out_of_order", f"entry {n} does not follow what this file has")
    db.execute("UPDATE authority SET state=? WHERE reason=?", (authority.STANDBY, VOTERS))


class Recording(sqlite3.Connection):
    """A store's connection whose commits are entries. Until `begin` it is an ordinary one, for the store's own start."""

    record: "Record | None" = None
    tables: dict[str, tuple[list[str], list[str]]] = {}
    digest = ""

    def begin(self, record: "Record") -> int:
        """From here on. The number of the last entry this file has."""
        held = authority.read(self)
        if not is_voters(held):
            raise Refused("not_voters", "this file is not one that a majority writes")
        n, made_under = super().execute("SELECT n, schema FROM record_applied").fetchone()
        self.digest = schema(self)
        if self.digest != made_under:                   # `Record.connect` has looked before anything was changed
            raise Refused("other_schema", OTHER_TABLES)
        self.tables = watch(self)
        super().commit()
        self.record = record
        return int(n)

    # --- what the store calls ---------------------------------------------------------------

    def _before(self, sql: str) -> bool:
        """Ready for this statement? Whether it is the BEGIN, which is done then."""
        if not self.in_transaction and super().execute("SELECT EXISTS (SELECT 1 FROM temp.taken)").fetchone()[0]:
            # A WAY TO COMMIT THAT DOES NOT COME THROUGH HERE loses no row and carries it one commit late, after it was
            # visible. `with db:` was one: Python commits there without calling `commit`.
            self.record.broken("something was committed around the record")
        if _READS.match(sql):
            return False
        if _NOT_HERE.match(sql):
            raise Refused("not_in_a_record", f"{sql.split()[0].upper()} is no change that an entry carries")
        if not self.in_transaction:                     # a BEGIN inside one goes on to SQLite, which refuses it
            self.record.may_write()
            super().execute("BEGIN IMMEDIATE")
            try:
                _open(super())
            except BaseException:
                super().rollback()
                raise
            return bool(_BEGINS.match(sql))
        return False

    def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
        if self.record is None or not self._before(sql):
            return super().execute(sql, *args)
        return self.cursor()

    def executemany(self, sql: str, *args: Any) -> sqlite3.Cursor:
        if self.record is not None:
            self._before(sql)
        return super().executemany(sql, *args)

    def executescript(self, script: str) -> sqlite3.Cursor:
        if self.record is not None:
            raise Refused("not_in_a_record", "a script commits by itself")
        return super().executescript(script)

    def commit(self) -> None:
        if self.record is None:
            return super().commit()
        if not self.in_transaction:
            return None
        try:
            rows = take(super())
            if not rows:
                return super().rollback()               # opened for it, and nothing was changed
            n = self.record.settle({"form": FORM, "rows": rows, "schema": self.digest})
        except BaseException as exc:
            super().rollback()
            self.record.let_go(not isinstance(exc, Exception))
            raise
        try:
            _close(super(), n)
            super().commit()
        except BaseException as exc:
            # SETTLED, AND NOT IN THIS FILE: a full disk. The callers roll back and go on, and the next write would have been
            # made on a file without it. Nothing is written here until it is in.
            super().rollback()
            self.record.let_go()
            if not isinstance(exc, Exception):          # an interrupt is its caller's, and no answer
                raise
            raise NotKnown(f"settled, and not in this machine's file yet ({type(exc).__name__})") from exc
        try:
            self.record.done(n)
        except BaseException:                           # an interrupt, just here: `put_in` finds that the file has it
            self.record.let_go()
            raise
        return None

    def __exit__(self, kind: Any, value: Any, trace: Any) -> bool:
        if self.record is None:
            return super().__exit__(kind, value, trace)
        if kind is None:
            self.commit()
        else:
            self.rollback()
        return False

    def put_in(self, n: int, body: dict[str, Any]) -> None:
        """An entry that this file does not have yet, on whichever machine."""
        if super().execute("SELECT n FROM record_applied").fetchone()[0] >= n:
            return                                      # its writer was interrupted between its commit and saying so
        # ONE THAT NAMES A FORM, with nothing else beside it that this version looks at, was still taken for an empty one.
        if (set(body) - {"form", "rows", "schema", "members"} or body.get("form", None if "rows" in body else FORM) != FORM
                or not isinstance(body.get("rows", []), list)):
            raise Refused("other_form", "an entry of a form that this version does not know")
        if body.get("rows") and body.get("schema") != self.digest:
            raise Refused("other_schema", "an entry of another version's tables")
        super().execute("BEGIN IMMEDIATE")
        try:
            _open(super())
            put(super(), self.tables, body.get("rows") or [])
            super().execute("DELETE FROM temp.taken")       # our own triggers saw them too
            _close(super(), n)
            super().commit()
        except BaseException:
            super().rollback()
            raise


# --- the record ----------------------------------------------------------------------------

class _Waiting:
    """The one entry of this machine's that is not in its file yet."""

    def __init__(self, n: int, term: int) -> None:
        self.n, self.term, self.known = n, term, threading.Event()
        self.settled = self.lost = self.left = False


class Record:
    """One machine's voter and its store, and the threads between them and the other machines.

    `send(machine, message)` gives the other's answer, or None for silence; it may take as long as it likes, each machine
    has a thread of its own. What arrives from another machine goes to `receive`. WHO STANDS AND WHEN is the caller's; `stand`
    asks first, and does nothing where a leader is heard or this machine cannot win.

    A LEADER THAT HEARS NO MAJORITY takes no writes and tells its followers so, that they may choose another; it goes on by
    itself once it is heard again. Else one whose words arrive and whose answers do not would keep everybody waiting.

    ITS READS GO ON MEANWHILE, from a file that may be behind, also of who may read a private room, which another machine may
    have changed since. Nothing here stops them: A HUB HAS TO, by hearing from a majority before a read that decides access."""

    def __init__(self, votes: Path | str, me: str, send: Callable[[str, dict[str, Any]], dict[str, Any] | None],
                 *, wait: float = WAIT, voter: Callable[..., Voter] = Voter, beat: float = BEAT, patience: float = PATIENCE,
                 vouched: bool = False) -> None:
        self.me, self.send, self.wait, self.beat, self.patience = me, send, wait, beat, patience
        self.vouched = vouched                          # `quorum.Voter`: a person's word, and never an agent's
        self._led_at = -patience                        # when a leader was last heard; steady time, and in memory
        self._beyond = ""                               # after standing in vain: who has heard of more than this machine has
        self._answers: dict[str, float] = {}            # machine → when this machine, leading, last had its answer
        self.store: Any = None
        self.applied = 0
        self.why = "this machine does not lead"         # why nothing may be written, "" where it may
        #: Why this machine's file takes nothing more until somebody has looked at it, "" while it does.
        self.shut = ""
        self.ended = threading.Event()
        self._made = voter
        self._asked: queue.Queue = queue.Queue()
        self._waiting: _Waiting | None = None
        self._late = threading.Event()
        self._more: dict[str, threading.Event] = {}
        self._told: dict[str, tuple[int, int]] = {}     # machine → the term and the number it was told is settled
        opened: Future = Future()
        self._owner = threading.Thread(target=self._own, args=(votes, opened), daemon=True, name=f"voter-{me}")
        self._owner.start()
        self._more = {machine: threading.Event() for machine in opened.result()}
        self._others = [threading.Thread(target=self._keep_up, args=(machine,), daemon=True, name=f"record-to-{machine}") for machine in self._more]
        for each in self._others:
            each.start()

    # --- the thread that owns the voter ---------------------------------------------------------

    def _own(self, votes: Path | str, opened: Future) -> None:
        try:
            self.voter = self._made(votes, self.me, vouched=self.vouched)
            others = [m for m in self.voter.members() if m != self.me]
        except BaseException as exc:                    # noqa: BLE001 – raised where it was asked for
            opened.set_exception(exc)
            return
        opened.set_result(others)
        while not self.ended.is_set():
            try:
                asked = self._asked.get(timeout=self.beat)
            except queue.Empty:
                asked = (lambda: None, Future())        # time has passed, which `_look` has to see
            if asked is None:
                break
            what, answer = asked
            found, failed = None, None
            try:
                found = what()
            except BaseException as exc:                # noqa: BLE001 – the same
                failed = exc
            try:
                self._look()
            except Exception as exc:                    # noqa: BLE001
                # NOT INTO THE ANSWER: what was asked is done, an entry written among it. But nothing is known any more.
                self.shut = self.why = f"this machine's votes cannot be read ({type(exc).__name__})"
                logger.error("%s", self.shut)
                if self._waiting is not None:
                    self._waiting.known.set()
            answer.set_result(found) if failed is None else answer.set_exception(failed)
        self.voter.close()

    def _ask(self, what: Callable[[], Any]) -> Any:
        """On the owner's thread. NEVER CALLED BY IT, and it takes no lock of the store's: whoever asks may hold that."""
        if self.ended.is_set():
            raise Paused("the record is closed")
        answer: Future = Future()
        self._asked.put((what, answer))
        while True:
            # NOT FOR EVER: asked in the moment in which the thread ended, nobody is there to answer.
            with contextlib.suppress(FutureTimeout):
                return answer.result(timeout=0.2)
            if not self._owner.is_alive() and not answer.done():
                raise Paused("the record is closed")

    def _heard_enough(self) -> bool:
        """Leading: has a majority answered lately? On the voter's thread."""
        since = time.monotonic() - self.patience
        return self.voter._enough({self.me, *(m for m, at in self._answers.items() if at > since)})

    def _hears(self) -> bool:
        """Is a leader heard here, this machine itself or another? On the voter's thread."""
        if self.voter.role == LEADS:
            return self._heard_enough() and not self.shut
        return time.monotonic() - self._led_at < self.patience

    def _look(self) -> None:
        """After anything that may have settled an entry, or taken the lead away."""
        voter, mine = self.voter, self._waiting
        settled, (_, last), leads = voter.settled, voter.last(), voter.role == LEADS
        if mine is not None and not mine.known.is_set():
            # OF THE TERM IT WAS WRITTEN IN. By its number alone, a leader that had been replaced took the next one's
            # entry for its own, and answered «stored» for a write that was gone (review of the design, 1).
            if voter._term_at(mine.n) != mine.term:
                mine.lost = True
                mine.known.set()
            elif settled >= mine.n:
                mine.settled = True
                mine.known.set()
            elif not leads:
                mine.known.set()                        # it waits for nobody; what became of it, `_put_late` finds
        if mine is not None and mine.left and voter._term_at(mine.n) != mine.term:
            self._waiting = mine = None                 # replaced by a later leader's: it is nowhere
        if mine is None and settled > self.applied or (mine is not None and mine.left and settled >= mine.n):
            self._late.set()
        if self.shut:
            self.why = self.shut
        elif mine is not None and mine.left:
            self.why = LEFT
        elif voter.unheard:
            self.why = (f"this machine opened its votes file again and has not heard {' and '.join(sorted(voter.unheard))} since: it counts"
                        " for nothing until then, or until a person says that nothing was put back from a copy")
        elif not leads:
            # WHAT IT WAITS FOR, on each of them: the one that heard of nothing said only that it does not lead.
            behind = voter.last() < voter.floor
            self.why = "this machine does not lead" + (
                f", and cannot: {'another had entries that it lacks' if behind else self._beyond}, and only one that has them can. If no"
                " machine has them any more, nothing ends this yet" if behind or self._beyond else "")
        elif not self._heard_enough():
            self.why = "this machine leads, and has not heard a majority of the machines lately"
        elif mine is None and (settled != last or self.applied != last):
            self.why = "this machine does not have all of the record in its file yet"
        else:
            self.why = ""
        for machine, more in self._more.items():
            if leads and (voter.held.get(machine, 0) < last or self._told.get(machine) != (voter.term, settled)):
                more.set()

    # --- a write ----------------------------------------------------------------------------------

    def may_write(self) -> None:
        mine = self._waiting                            # once: the voter's thread may let go of it meanwhile
        if mine is not None and mine.left:
            raise NotKnown(self.why or LEFT)
        if self.why:
            raise Paused(self.why)

    def settle(self, body: dict[str, Any]) -> int:
        """Put an entry on the record and wait for a majority. Its number, or `Paused`, or `NotKnown`."""
        def write() -> _Waiting:
            voter = self.voter
            if self._waiting is not None:
                raise NotKnown("an earlier write is not settled yet")
            if voter.role != LEADS or not voter.last()[1] == voter.settled == self.applied:
                raise Paused(self.why or "this machine does not lead")
            term, last = voter.term, voter.last()[1]
            try:
                self._waiting = _Waiting(voter.write(body), term)
            except Refused as exc:
                raise Paused(exc.detail) from exc       # by a rule, before anything was written
            except Exception as exc:
                try:
                    written = voter.last()[1] != last
                except sqlite3.Error:                   # the file that failed is the one that would say so
                    raise NotKnown(f"this machine's own record cannot be read ({type(exc).__name__})") from exc
                if not written:
                    # NOT «NOWHERE»: where it is the sync that fails, the entry was written before it. It is not in the
                    # record of this process, and may be in that of the next one that opens the file (second read, M1).
                    raise NotKnown(f"this machine's own record could not take it for sure ({type(exc).__name__})") from exc
                self._waiting = _Waiting(last + 1, term)
                self._waiting.left = True
                raise NotKnown(f"written here, and then something failed ({type(exc).__name__})") from exc
            return self._waiting

        def leave() -> bool:
            """One side decides, here, on the one thread: settled in this very moment is settled."""
            if mine.settled:
                return True
            mine.left = True
            if mine.lost:
                self._waiting = None
            return False
        mine = self._ask(write)
        # FROM HERE ON IT IS WRITTEN, and nothing may say that it is nowhere: a record that was closed under a write said so,
        # by the words for one that was never begun.
        try:
            mine.known.wait(self.wait)
            if mine.settled or self._ask(leave):
                return mine.n
        except Paused as exc:
            raise NotKnown("the record was closed before it was known") from exc
        raise NotKnown("no majority of the machines was heard to have it")

    def done(self, n: int) -> None:
        def put() -> None:
            self.applied, self._waiting = n, None
        with contextlib.suppress(Paused):               # closed meanwhile, and it is stored all the same
            self._ask(put)

    def let_go(self, interrupted: bool = False) -> None:
        """The committer goes, with an error or an interrupt, WHEREVER IT WAS: what it had written, settled or not, is nobody's
        now and comes into the file by `_put_late`. NOT WAITED FOR: a second interrupt would lose this too. An interrupt
        while the entry was being synced left it there as if somebody still waited, and every later write was «not known»
        until a restart, by a record that called itself ready (second read, S1). Behind whatever it had asked for, since the
        voter's thread takes one after the other; and before anybody else's, who has the store's lock only after this."""
        def leave() -> None:
            if (mine := self._waiting) is not None:
                mine.left = True
                if mine.lost:
                    self._waiting = None
        if self._waiting is not None or interrupted:
            self.why = LEFT                             # at once, for whoever asks `ready` before that thread has come to it
        self._asked.put((leave, Future()))

    def broken(self, why: str) -> None:
        self.why = why
        self.ended.set()
        self._asked.put(None)
        logger.error("the record of this session is closed: %s", why)
        raise Refused("around_the_record", why)

    # --- what this file does not have yet -----------------------------------------------------------

    def attach(self, store: Any) -> None:
        """From here on the store's commits are entries, and settled ones come into its file."""
        with store._lock:
            try:
                self.applied = store._db.begin(self)
            except Refused as exc:
                self._shut(exc.detail)
                raise
        self.store = store
        self._others.append(threading.Thread(target=self._put_late, daemon=True, name=f"late-{self.me}"))
        self._others[-1].start()
        self._ask(lambda: None)

    def _shut(self, why: str) -> None:
        """This machine's file takes nothing more. Its votes still count, and it leads nobody: a machine whose store had been
        refused could be elected, and then took no write."""
        self.shut = why
        logger.error("%s", why)
        with contextlib.suppress(Paused):
            self._ask(lambda: None)

    def _put_late(self) -> None:
        """Entries that are settled and not in this file: another machine's, or one of ours whose writer has gone. A thread
        of its own, since it takes the store's lock."""
        pause = PAUSES[0]
        while not self.ended.is_set():
            if not self._late.wait(0.5):
                continue
            self._late.clear()
            try:
                with self.store._lock:
                    if self._waiting is not None and not self._waiting.left:
                        continue                        # a committer is at it
                    # AS MANY AS COME AT A TIME, and the lock let go between them: `_look` calls again for the rest.
                    for n, _, body in self._ask(lambda: self._some(self.applied, self.voter.settled)):
                        self.store._db.put_in(n, body)
                        self.store.forget_what_was_read()
                        self._ask(lambda n=n: self._came_in(n))
                pause = PAUSES[0]
            except (Refused, sqlite3.IntegrityError) as exc:
                # FOR GOOD, and kept: it was written over by the next thing heard, and a machine that could not take an entry
                # was then only one that «does not lead».
                self._shut(f"an entry cannot come into this machine's file: {getattr(exc, 'detail', exc)}")
                return
            except Exception as exc:                    # noqa: BLE001 – a full disk: tried again
                if self.ended.is_set():
                    return
                logger.warning("a settled entry is not in this machine's file yet: %s: %s", type(exc).__name__, exc)
                self.ended.wait(pause)
                pause = min(pause * 2, PAUSES[1])
                self._late.set()

    def _some(self, after: int, upto: int) -> list[tuple[int, int, dict[str, Any]]]:
        """Entries after this one, as many as go at a time. On the voter's thread."""
        found, size = [], 0
        for n, term, body in self.voter.db.execute(
                "SELECT n, term, body FROM entries WHERE n>? AND n<=? ORDER BY n LIMIT ?", (after, upto, SO_MANY)):
            size += len(body)
            if found and size > AT_A_TIME:
                break
            found.append((int(n), int(term), json.loads(body)))
        return found

    def _came_in(self, n: int) -> None:
        self.applied = n
        if self._waiting is not None and self._waiting.left and self._waiting.n <= n:
            self._waiting = None

    # --- the other machines ---------------------------------------------------------------------------

    def receive(self, message: dict[str, Any]) -> dict[str, Any]:
        """Another machine's question. The answer, once what it says is on this machine's disk."""
        what, said = message.get("do"), {k: v for k, v in message.items() if k not in ("do", "heard")}
        if what not in ("back", "would", "vote", "take"):
            raise Refused("bad_message", "no question that one machine asks another")

        def answer() -> dict[str, Any]:
            if what == "back":
                return self.voter.told(**said)
            if what == "would":
                return self.voter.would(**said, hears=self._hears())
            if what == "vote":
                return self.voter.asked(**said, hears=self._hears())
            taken = self.voter.take(**said)
            # A LEADER THAT IS ITSELF HEARD BY NOBODY keeps nobody from choosing another.
            if taken["term"] == said["term"] and message.get("heard"):
                self._led_at, self._beyond = time.monotonic(), ""
            if (leader := said["leader"]) in self.voter.asks_again and leader in self._more:
                self._more[leader].set()
            return taken
        return self._ask(answer)

    def _of_all(self, message: dict[str, Any], heard: Callable[[dict[str, Any]], Any]) -> None:
        """The same question to every other machine at once, and each answer to the voter as it comes."""
        def ask(machine: str) -> None:
            with contextlib.suppress(Exception):
                if (answer := self.send(machine, message)) is not None:
                    self._ask(lambda: heard(answer))
        threads = [threading.Thread(target=ask, args=(m,), daemon=True) for m in self._more]
        for t in threads:
            t.start()
        until = time.monotonic() + self.wait            # for all of them, and not for each
        for t in threads:
            t.join(max(0.0, until - time.monotonic()))

    def stand(self) -> bool:
        """Ask the others to be led by this machine. Whether it leads now. WHERE A LEADER IS HEARD, or this machine cannot
        win, nothing comes of it, no term either: whoever kept standing ended a healthy leader's each time."""
        if self.shut:
            raise Refused("shut", self.shut)            # it could be elected, and would take no write
        if self.store is None:
            raise Refused("no_store", "this machine has no file to write in")

        def first() -> dict[str, Any] | bool:
            if self._hears():
                return self.voter.role == LEADS
            return self.voter.would_ask()
        try:
            if isinstance(question := self._ask(first), bool):
                return question
            said: list[dict[str, Any]] = []
            self._of_all({"do": "would", **question}, said.append)

            def could() -> bool:
                won, mine = self.voter.enough(said), self.voter.last()
                more = sorted(a["from"] for a in said if tuple(a["goes"]) > mine)
                self._beyond = "" if won or not more or any(a["hears"] for a in said) else (
                    f"{' and '.join(more)} had or heard of entries that it lacks")
                return won
            if not self._ask(could):
                return False
            asked = self._ask(lambda: self.voter.stand())
        except Refused as no:
            if no.code not in ("behind", "not_heard"):
                raise
            logger.info("%s does not stand: %s", self.me, no.detail)
            return False
        won = self._ask(lambda: self._won(None))
        if not won:
            self._of_all({"do": "vote", **asked}, self._won)
        return self._ask(lambda: self.voter.role == LEADS)

    def _won(self, answer: dict[str, Any] | None) -> bool:
        """On the voter's thread. WHOEVER GAVE ITS VOTE IS HEARD: a new leader has had no other answer yet."""
        if self.voter.role == LEADS:
            return True
        if answer is not None:
            if answer["given"]:
                self._answers[answer["from"]] = time.monotonic()
            return self.voter.answered(answer)
        self._answers.clear()
        return False

    def _keep_up(self, machine: str) -> None:
        """What this machine leads with, to one other, until it has all of it and knows how far it is settled; and a sign of
        life where there is nothing to send. Before all that, on a file just opened: what the other knows of it."""
        def next_of_it() -> dict[str, Any] | None:
            voter = self.voter
            if machine in voter.unheard or machine in voter.asks_again:
                return {"do": "back", **voter.back()}
            if voter.role != LEADS:
                return None
            before = voter.held.get(machine, voter.settled)     # as `Voter.for_machine`, and not all of it at once
            return {"do": "take", "term": voter.term, "leader": self.me, "before_n": before, "before_term": voter._term_at(before) or 0,
                    "entries": self._some(before, voter.last()[1]), "settled": voter.settled, "heard": self._hears(),
                    "knows": voter.openings.get(machine, "")}
        self._more[machine].set()                       # at once: until all have answered this machine counts for nothing
        pause = PAUSES[0]

        def rest() -> None:
            nonlocal pause
            self.ended.wait(pause)
            pause = min(pause * 2, PAUSES[1])
            self._more[machine].set()
        while not self.ended.is_set():
            self._more[machine].wait(self.beat)
            self._more[machine].clear()
            try:
                if (message := self._ask(next_of_it)) is None:
                    continue
                answer = self.send(machine, message)
                if answer is None:
                    rest()
                    continue

                def heard() -> bool:
                    """Did it bring the two any nearer?"""
                    if message["do"] == "back":
                        self.voter.heard_of(answer)
                        older, self.voter.older = self.voter.older, ""
                        if older:
                            logger.warning("this machine's votes file is OLDER than what it has told %s: it was put back from a copy."
                                           " It counts again once all the others have been heard", older)
                        return True
                    if not self.voter.known(answer):
                        # AS GOOD AS SILENCE, with its growing pause. Sent again at once, with nothing ever counted, it was
                        # 7,798 messages in five seconds and half a core on each of the two (fourth read). It asks again.
                        return False
                    if self.voter.role == LEADS and answer["term"] == self.voter.term:
                        self._answers[machine] = time.monotonic()
                    if answer.get("took"):
                        self._told[machine] = (message["term"], min(message["settled"], answer["has"]))
                    self.voter.taken(answer)
                    return answer.get("took") or answer["has"] != message["before_n"]
                if self._ask(heard):
                    pause = PAUSES[0]
                else:
                    rest()                              # refused from the same place: again, and not at once for ever
            except Exception as exc:                    # noqa: BLE001 – a line that breaks is silence
                if not self.ended.is_set():
                    logger.debug("%s was not reached: %s", machine, type(exc).__name__)
                    rest()

    # --- the ends ------------------------------------------------------------------------------------------

    def connect(self, path: str) -> Recording:
        """The connection of a `Store` that is given this record."""
        try:
            made_under, after = _tables_after(path)
            if made_under != after:
                raise Refused("other_schema", OTHER_TABLES)
        except Refused as exc:
            self._shut(exc.detail)
            raise
        return sqlite3.connect(private_db(path), check_same_thread=False, factory=Recording)

    def ready(self, seconds: float) -> bool:
        """Whether writes are taken, waited for: a new leader settles an entry of its own term first."""
        until = time.monotonic() + seconds
        while self.why and time.monotonic() < until:
            time.sleep(0.01)
        return not self.why

    def close(self) -> None:
        def wake() -> None:
            if self._waiting is not None:
                self._waiting.known.set()               # else its writer holds the store's lock to the end of its wait
        self._asked.put((wake, Future()))
        self._asked.put(None)                           # after it, and after all that was asked before
        if self._owner is not threading.current_thread():
            self._owner.join(1.0)
        self.ended.set()
        self._asked.put(None)
        for more in self._more.values():
            more.set()
        self._late.set()
        for each in (*self._others, self._owner):
            if each is not threading.current_thread():
                each.join(2.0)
                if each.is_alive():
                    logger.warning("the record is closed, and %s is still at something", each.name)


__all__ = ["MOST", "NotKnown", "Paused", "Record", "Recording", "TooLarge", "VOTERS", "WAIT", "for_voters", "is_voters", "put", "schema",
           "shape", "take", "watch"]
