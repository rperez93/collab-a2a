"""The durable client outbox for operations (S2.10, client half).

AN OPERATION IS WRITTEN HERE BEFORE IT IS SENT. Before this, `collab bring`
built an op, POSTed it once, and on no answer told the person to repeat the
command with `--request <id>`: an op nobody repeated was in nobody's hands.
Now the op is on disk first, the command makes one attempt itself, and this
participant's daemon sends it again — the SAME op_id, so the hub answers a
repeat from its ledger (`replayed`) — until the hub gives a definitive answer:

* accepted, or `replayed: true` (same op_id, same issuer, same digest): recorded;
* `OpRefused` — any 403/409 the first attempt would also have got, and 409
  `op_id_reused` (another body or issuer under that id): refused, never resent;
* 410 `expired`: past the op's retry window (expiry + 1 h): expired;
* `OpDeferred` (429): not an answer — sent again after `retry_after`, and the
  wait is reported as BACKPRESSURE;
* anything else — no connection, a 5xx, an unreadable or over-long answer —
  is no answer: sent again, backing off.

BOUNDED, AND SAID WHEN FULL. At most `MAX_QUEUED` unanswered ops and
`MAX_QUEUED_BYTES` of them; past that `enqueue` raises `Backpressure`, which
the command prints as a sentence and exits non-zero. Nothing is dropped
silently, and nothing waits without a person being able to see it: the same
figures go to the dashboard and `collab status`.

EXECUTION IS NOT HERE. Sending an op twice — the command's own attempt and
the daemon's resend racing — is harmless at the hub (`replayed`), and running
it is the station's business: the station's journal claims an op_id once,
whichever of the command or the daemon's feed forwarding hands it over first.
"""
from __future__ import annotations

import contextlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable, Iterator
from ..atomic import to_read
from ..private_dirs import private_db

#: Unanswered operations one participant may have waiting: the plan's own figure for the durable queue (Z8.1). It was 256.
#:
#: WHAT WAITS IS NOT WHAT ARRIVES. The hub takes 24 requests and 96 reports a minute of one participant, and a request that
#: says nothing of it lives for five minutes: of a thousand that waited, some 120 requests or 480 reports can leave before
#: the rest are `expired`, and each of those is said. The number is room for a burst and for messages that are kept for
#: an hour (`client/kept.py`). It is no promise that a thousand are delivered.
MAX_QUEUED = 1_000

#: And their bytes. An op is at most `orchestration_schema.MAX_OP_BYTES`
#: (16 KiB); 4 MiB is 256 of the largest, and 4 KiB for each of a thousand, so that of ordinary ones the NUMBER is the bound:
#: at the 1 MiB it was, a thousand fitted only if they were a kilobyte each. Finished rows are pruned after `KEEP_FINISHED`.
MAX_QUEUED_BYTES = 4 * 1024 * 1024

#: A finished row — recorded, refused, expired — is kept this long, so a
#: `--request <id>` asked later still finds what the hub said. Then pruned.
KEEP_FINISHED = 24 * 3600.0

#: Reports owed at most (`Outbox.owe`), ONE A GOAL: more goals than one participant ever held at a time.
MAX_OWED = 512

#: Back-off between attempts for an op with no answer: 1, 2, 4 … 60 s. A hub
#: that comes back is reached within a minute; one that is gone costs one
#: bounded request a minute per waiting op, never a spin.
BACKOFF_FIRST = 1.0
BACKOFF_CAP = 60.0

#: How long one sender holds an op before another may send it: the client's
#: whole-exchange deadline (`hub_client.OP_DEADLINE`, 15 s) and a margin. The
#: command's own attempt and the daemon's resend do not overlap on purpose;
#: if they ever did, the hub's `replayed` makes it harmless.
LEASE = 20.0

#: And how long it holds a MESSAGE from the moment that goes (`Outbox.leaving`): the POST may look at the host once more before it,
#: and one attempt against a host that let its answers trickle took 26 s. Within `LEASE` it was taken back at 20.5 s as «never sent»,
#: and arrived. A sender that is killed meanwhile keeps the others waiting for this long, and no longer.
LEASE_GOING = 60.0

#: Recorded, by a host that said later, signed, that it had lost the session by then (`client/former_host.py`): it MAY not be
#: in the session. Nothing sends it again but its person (`Outbox.again`).
FORMER_HOST = "former_host"

FINISHED = ("recorded", "refused", "expired", "withdrawn", FORMER_HOST)

#: What our own loops send and nobody asked for. What became of one is the loop's own to act on, and it is told to nobody;
#: and it stays as it is when its host lets go, since a loop that found it unrecorded would send it again by itself.
OUR_LOOPS = ("review.assign", "review.finding", "recovery.attempt",
             "budget.reserve", "budget.settle", "budget.release")      # a reasoning turn's (R3.7)
#: And these when a former host had taken them: what a machine says of itself, for each goal it was given and each question it
#: put, which nobody asked for and which nobody could decide to say again. NOT `goal.progress` and `dispute.open`, though our
#: loops send those too: a person's own commands make them, and the entry does not say which of the two it was.
NOBODY_ASKED = (*OUR_LOOPS, "goal.ack", "followup.sent")
#: Requests in one line about a former host. ONE LINE FOR ALL that wait to be said, and not one each: typed by the wake each is a
#: turn of the agent's, and one telling can bring hundreds. More than these come in the next line, since each has to be named to be
#: sent again.
IN_ONE_LINE = 10
#: Requests that ran out are told one by one up to here, each with its reason. More are one line together (`untold`).
EACH_BY_ITSELF = 3

#: Ops whose ORDER is the person's intent: a later one of the family replaces
#: any still unsent (review C15). `collab pause` queued while the hub was
#: away, then `collab unpause` answered at once, used to end PAUSED: the
#: daemon sent the old pause after the new resume. The latest word wins, and
#: the withdrawn op is said.
ORDERED_FAMILIES = (frozenset({"assignments.pause", "assignments.resume"}),)


#: A message that its sender asked to have kept (`client/kept.py`, whose `KIND` this is): it waits here, and is no operation.
MESSAGE = "chat.when_back"


class OpIdReused(ValueError):
    """`--request <id>` with content that differs from the op still queued
    under that id. Nothing is replaced and nothing is sent."""

    def __init__(self, op_id: str) -> None:
        super().__init__(f"{op_id} is still waiting to reach the hub with different content; "
                         "nothing was replaced. Repeat it unchanged, or make a new request "
                         "without --request")
        self.op_id = op_id


def _same_request(old: dict[str, Any], new: dict[str, Any]) -> bool:
    """The hub's own retry test (`orchestration_schema.digest`, ttl left out);
    for an op the schema would not take, its exact JSON."""
    from .. import orchestration_schema as schema
    try:
        return schema.digest(old) == schema.digest(new)
    except schema.Invalid:
        return json.dumps(old, sort_keys=True) == json.dumps(new, sort_keys=True)


def _rare(db: sqlite3.Connection) -> frozenset[str]:
    """`kept_reports` and `former_host_words`, where they are. ASKED BEFORE THE MODULE OF EACH IS LOADED: every listener looks each time it writes its
    status and each time it sends, nearly none has either, and both modules stayed in all of them for days (0.1 MiB of the 60 MB)."""
    return frozenset(name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE name IN ('former_host_words', 'kept_reports')"))


def _not_kept(db: sqlite3.Connection) -> str:
    """Leaves out the entry of a report that `kept_reports` still has: it is not over with that entry, and is not told as not run."""
    return (" AND op_id NOT IN (SELECT op_id FROM kept_reports)" if db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='kept_reports'").fetchone() else "")


def _family(kind: str) -> frozenset | None:
    return next((f for f in ORDERED_FAMILIES if kind in f), None)


def _lifetime(op: dict[str, Any]) -> float:
    """How long after the person asked an op may still be sent: its own
    `ttl_seconds` (the schema's default 300 s, at most an hour), counted from
    when it was QUEUED HERE — the hub counts from its own stamp, which for an
    op queued while it was away is whenever it came back (review C14)."""
    from .. import orchestration_schema as schema
    ttl = op.get("ttl_seconds", schema.TTL_DEFAULT)
    try:
        return float(min(max(int(ttl), schema.TTL_MIN), schema.TTL_MAX))
    except (TypeError, ValueError):
        return float(schema.TTL_DEFAULT)


class Backpressure(RuntimeError):
    """The outbox is full: said, with what is waiting and for how long."""

    def __init__(self, queued: int, queued_bytes: int, oldest_age_s: float,
                 deferred_until: float = 0.0) -> None:
        self.queued, self.queued_bytes = queued, queued_bytes
        self.oldest_age_s, self.deferred_until = oldest_age_s, deferred_until
        wait = ""
        if deferred_until > time.time():
            wait = f"; the hub asked to wait until {time.strftime('%H:%M:%S', time.localtime(deferred_until))}"
        super().__init__(
            f"not queued: {queued} request(s) ({queued_bytes // 1024} KiB) are already waiting "
            f"to reach the hub, the oldest for {_duration(oldest_age_s)}{wait}. "
            f"Nothing was dropped; try again once they have gone (`collab status` shows them)")


def _duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 120:
        return f"{seconds} s"
    if seconds < 7200:
        return f"{seconds // 60} min"
    return f"{seconds // 3600} h"


def backoff(attempts: int) -> float:
    return min(BACKOFF_CAP, BACKOFF_FIRST * (2 ** max(0, min(attempts, 16) - 1)))


class Outbox:
    """One participant's outbox: `operations.db` in its session directory."""

    def __init__(self, root: Path | str) -> None:
        self.path = Path(root) / "operations.db"

    @contextlib.contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(private_db(self.path), timeout=10, isolation_level=None)
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS ops (op_id TEXT PRIMARY KEY, op TEXT NOT NULL, "
                       "size INTEGER NOT NULL, state TEXT NOT NULL, queued_at REAL NOT NULL, "
                       "attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0, "
                       "lease_until REAL NOT NULL DEFAULT 0, deferred_until REAL NOT NULL DEFAULT 0, "
                       "answer TEXT NOT NULL DEFAULT '{}', finished_at REAL NOT NULL DEFAULT 0)")
            db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            # C5: an op settled by the daemon, not in front of the person who
            # asked, is `background` until it has been said (`told`).
            columns = {r[1] for r in db.execute("PRAGMA table_info(ops)")}
            for column in ("background", "told"):
                if column not in columns:
                    db.execute(f"ALTER TABLE ops ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0")
            if "host" not in columns:
                # WHICH HOST RECORDED IT: its term and signing key, as it had proved them to this client, "" for one that proved
                # nothing. What that host says of it later is believed by this and by nothing else. PROVED UP TO 15 s BEFORE
                # (`hub_client.VERIFIED_SECONDS`) and not once a connection: where the address changed hands in between, the entry
                # has the other host's key, and the worst of it is a true telling that is not believed.
                # AN OLDER COLLAB THAT OPENS THIS FILE names the columns it writes, so its entries have "" here; and it takes a
                # `former_host` entry for one that is neither waiting nor answered: it sends it to nobody and tells nobody.
                db.execute("ALTER TABLE ops ADD COLUMN host TEXT NOT NULL DEFAULT ''")
            yield db
            db.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    # -- writing -----------------------------------------------------------------

    def enqueue(self, op: dict[str, Any], *, now: float | None = None, told: bool = False) -> dict[str, Any]:
        """Put `op` on disk before it is sent. Returns its row.

        The same op_id again — `--request <id>` — returns the row already
        there (it is the same request; a different body under that id is the
        hub's to refuse as `op_id_reused`). Raises `Backpressure` when the
        unanswered ops are at their bound. `told`: nobody is to hear how it
        ends, since no person asked for it, though others of its kind are a
        person's (`NOBODY_ASKED` goes by kind).
        """
        now = time.time() if now is None else now
        text = json.dumps(op, separators=(",", ":"), sort_keys=True)
        with self._db() as db:
            self._prune(db, now)
            row = db.execute("SELECT * FROM ops WHERE op_id=?", (op["op_id"],)).fetchone()
            if row is not None:
                existing = self._row(db, op["op_id"])
                if existing["state"] == "queued" and not _same_request(existing["op"], op):
                    # SAME ID, OTHER CONTENT, NOT YET ANSWERED (review C18).
                    # Returning the queued row let the command hand the station
                    # the NEW content while the hub recorded the OLD one: the
                    # station ran what the hub never recorded. Refused here, as
                    # the hub would (`op_id_reused`); the queued op is untouched.
                    raise OpIdReused(op["op_id"])
                return {**existing, "withdrawn": []}
            count, size, oldest, deferred = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(size),0), MIN(queued_at), MAX(deferred_until) "
                "FROM ops WHERE state='queued'").fetchone()
            if count >= MAX_QUEUED or size + len(text) > MAX_QUEUED_BYTES:
                raise Backpressure(count, size, now - (oldest or now), deferred or 0.0)
            withdrawn = []
            family = _family(str(op.get("kind") or ""))
            if family:
                for other_id, other_text, other_at, tries in db.execute(
                        "SELECT op_id, op, queued_at, attempts FROM ops WHERE state='queued'").fetchall():
                    try:
                        other_kind = json.loads(other_text).get("kind")
                    except (ValueError, AttributeError):
                        # AN UNREADABLE ROW IS NOT OF THIS FAMILY (F5): the
                        # scan raised on it, and so did every later pause or
                        # unpause – none could be queued at all. `claim` ends
                        # that row on its own (C11).
                        continue
                    if other_kind in family:
                        db.execute("UPDATE ops SET state='withdrawn', answer=?, finished_at=?,"
                                   " lease_until=0 WHERE op_id=?",
                                   (json.dumps({"code": "withdrawn", "by": op["op_id"]}), now, other_id))
                        # `attempts`: an op sent at least once with no answer
                        # may have been recorded; whoever says it was
                        # withdrawn must not say it never reached the hub.
                        withdrawn.append({"op_id": other_id, "kind": other_kind,
                                          "queued_at": other_at, "attempts": int(tries or 0)})
            db.execute("INSERT INTO ops (op_id, op, size, state, queued_at, told) VALUES (?,?,?,?,?,?)",
                       (op["op_id"], text, len(text), "queued", now, int(told)))
            row = self._row(db, op["op_id"])
            row["withdrawn"] = withdrawn
            return row

    def withdraw(self, op_id: str, *, never_arrived: bool = False, now: float | None = None) -> str:
        """Keep a queued op from being sent any more. `unsent`: it had never gone out, and will not. `maybe`: it was sent and
        no answer came, so the hub may have it. That one is NOT withdrawn – called so, it would be taken for one that
        nobody has – but held back for a lease, in which the caller asks the hub; `never_arrived`: the hub said no. "" for
        one that somebody is sending now, or that is not queued."""
        now = time.time() if now is None else now
        with self._db() as db:
            row = db.execute("SELECT attempts, lease_until FROM ops WHERE op_id=? AND state='queued'", (op_id,)).fetchone()
            if row is None or (row[1] > now and not never_arrived):
                return ""
            # A lease that ran out with no word is a sender that died in the middle.
            if (row[0] or row[1]) and not never_arrived:
                db.execute("UPDATE ops SET lease_until=? WHERE op_id=?", (now + LEASE, op_id))
                return "maybe"
            db.execute("UPDATE ops SET state='withdrawn', answer=?, finished_at=?, lease_until=0 WHERE op_id=?",
                       (json.dumps({"code": "withdrawn", "by": ""}), now, op_id))
            return "unsent"

    def anew(self, op_id: str) -> None:
        """Forget one that was never recorded – refused, or withdrawn – so that its id can carry the request as it is built now.
        Not one refused because the hub has that id with OTHER content: something was recorded under it."""
        with self._db() as db:
            db.execute("DELETE FROM ops WHERE op_id=? AND state IN ('refused','withdrawn')"
                       " AND answer NOT LIKE '%op_id_reused%'", (op_id,))

    def claim(self, op_id: str, *, now: float | None = None) -> dict[str, Any] | None:
        """Take an unanswered op to send it now; None if it is finished or
        another sender holds it. The command's inline attempt claims too."""
        now = time.time() if now is None else now
        with self._db() as db:
            row = db.execute("SELECT state, lease_until FROM ops WHERE op_id=?", (op_id,)).fetchone()
            if row is None or row[0] != "queued" or row[1] > now:
                return None
            db.execute("UPDATE ops SET lease_until=? WHERE op_id=?", (now + LEASE, op_id))
            claimed = self._row(db, op_id)
            if claimed is not None and not claimed["op"].get("unreadable"):
                return claimed
            if claimed is not None:
                # ONE UNREADABLE ROW MUST NOT HOLD THE QUEUE (review C11): it
                # failed every pass and everything behind it waited for ever.
                # Ended as refused-unreadable, said like any other not run.
                db.execute("UPDATE ops SET state='refused', answer=?, finished_at=?, lease_until=0,"
                           " background=1 WHERE op_id=?",
                           (json.dumps({"code": "unreadable",
                                        "detail": "this request's record here could not be read"}),
                            now, op_id))
            return None

    def leaving(self, op_id: str, *, now: float | None = None) -> bool:
        """This message goes to the hub NOW: counted before it does, and held for as long as that may take. False if its sender
        has taken it back meanwhile, and then nothing may go.

        BEFORE AND NOT AFTER. Counted by what came of it, an attempt that ended with its process was never counted, and its
        sender was told «never sent», or «NOT delivered, say it again», of what the session had. Where it turns out that nothing
        left, the count is taken off again (`unanswered`, `counted`)."""
        now = time.time() if now is None else now
        with self._db() as db:
            return db.execute("UPDATE ops SET attempts=attempts+1, lease_until=? WHERE op_id=? AND state='queued'",
                              (now + LEASE_GOING, op_id)).rowcount == 1

    def due(self, *, now: float | None = None, limit: int = 32, back: bool = False) -> list[str]:
        """Unanswered ops whose next attempt is due and nobody holds, oldest first. `back`: the hub has just been
        reached again, so what only waited for that waits no longer; what the hub itself asked to have later does."""
        now = time.time() if now is None else now
        with self._db() as db:
            self._prune(db, now)
            return [r[0] for r in db.execute(
                "SELECT op_id FROM ops WHERE state='queued' AND (next_at<=? OR (? AND deferred_until<=?)) AND lease_until<=?"
                # A KEPT REPORT IS LOOKED AT BEFORE EACH TRY, by whoever keeps it (`kept_reports.make`), and never just sent again.
                f"{_not_kept(db)} ORDER BY queued_at LIMIT ?", (now, back, now, now, limit))]

    def settle(self, op_id: str, state: str, answer: dict[str, Any], *,
               now: float | None = None, background: bool = False, host: Any = None) -> None:
        """A definitive answer: recorded, refused or expired. `background`:
        settled by the daemon, with nobody in front of it to be told. `host`:
        the term, with its key, that whoever answered had proved."""
        assert state in FINISHED
        now = time.time() if now is None else now
        with self._db() as db:
            db.execute("UPDATE ops SET state=?, answer=?, finished_at=?, lease_until=0, background=?, host=? "
                       "WHERE op_id=? AND state='queued'",
                       (state, _bounded_answer(answer), now, int(background), _host(host), op_id))

    def of_a_former_host(self, ids: list[str], term: int, signed: Callable[[str], bool], *,
                         now: float | None = None) -> list[str]:
        """A host says that it took these after it may have lost the session. Those of them that THIS outbox has as recorded by
        THAT host, in THAT term, are no longer «recorded», and their person is told once (`untold`). `signed(key)`: is what it
        says signed with this key? Everything else named changes nothing. The ids that changed."""
        now, changed, keys = time.time() if now is None else now, [], {}
        with self._db() as db:
            for op_id in ids:
                row = db.execute("SELECT op, host FROM ops WHERE op_id=? AND state='recorded'", (op_id,)).fetchone()
                of, _, key = (row[1] if row is not None else "").partition(" ")
                if not key or of != str(term):
                    continue
                kind = ""
                with contextlib.suppress(ValueError, AttributeError):
                    kind = str(json.loads(row[0]).get("kind", ""))
                if kind in NOBODY_ASKED:
                    continue
                if key not in keys:
                    keys[key] = signed(key)
                if keys[key]:
                    # THE ANSWER STAYS: which goal a request had made is read from it, to know a goal for this side's own
                    # (`own_side`), and that is so whichever host has the session.
                    db.execute("UPDATE ops SET state=?, finished_at=?, background=1, told=0 WHERE op_id=?", (FORMER_HOST, now, op_id))
                    changed.append(op_id)
        return changed

    _OTHERS = ("CREATE TABLE IF NOT EXISTS former_host_others (id TEXT PRIMARY KEY, host TEXT NOT NULL, others TEXT NOT NULL,"
               " at REAL NOT NULL, told INTEGER NOT NULL DEFAULT 0)")
    #: Of one host in a day. One tells once as it ends; more is a machine put back again and again, or one that means harm.
    OTHERS_A_DAY = 3

    def others_of_a_former_host(self, signature: str, host: str, others: dict[str, Any], *, now: float | None = None) -> bool:
        """How much else this participant had written to it, to be told once. NO ENTRY CHANGES. The same telling again is the same
        one, and what was said stays for a day so that it is known then. `others`: numbers alone (`former_host.counted`)."""
        import hashlib
        now, which = time.time() if now is None else now, "others_" + hashlib.sha256(signature.encode()).hexdigest()[:32]
        with self._db() as db:
            db.execute(self._OTHERS)
            db.execute("DELETE FROM former_host_others WHERE at<?", (now - KEEP_FINISHED,))
            if db.execute("SELECT COUNT(*) FROM former_host_others WHERE host=?", (host,)).fetchone()[0] >= self.OTHERS_A_DAY:
                return False
            return db.execute("INSERT OR IGNORE INTO former_host_others (id, host, others, at) VALUES (?,?,?,?)",
                              (which, host, json.dumps(others), now)).rowcount == 1

    def again(self, op_id: str, *, now: float | None = None) -> bool:
        """Its person asks for one that a former host had taken to be sent once more, AS IT WAS and under its own id: a session
        that has it all the same answers `replayed` and does nothing twice. False for any other entry."""
        now = time.time() if now is None else now
        with self._db() as db:
            return db.execute("UPDATE ops SET state='queued', answer='{}', host='', queued_at=?, attempts=0, next_at=0, lease_until=0,"
                              " deferred_until=0, finished_at=0, background=0, told=0 WHERE op_id=? AND state=?",
                              (now, op_id, FORMER_HOST)).rowcount == 1

    #: Launches asked of another machine whose end nobody has seen yet (`bring_on`): the asker's word for whose machine it is,
    #: and how it ended once this participant's listener has read that.
    _AWAY = ("CREATE TABLE IF NOT EXISTS launches_away (op_id TEXT PRIMARY KEY, name TEXT NOT NULL, at REAL NOT NULL,"
             " said TEXT NOT NULL DEFAULT '', said_at REAL NOT NULL DEFAULT 0)")
    #: Seconds in which a command that still watches says the end itself and takes the row away: it looks once a second.
    AWAY_LEFT = 6.0

    def tell_of(self, op_id: str, name: str, *, now: float | None = None) -> None:
        """Have its end told where the asker next looks. SET BEFORE THE WAIT and taken back by whoever says the end: a command
        that was killed – an agent's tool has its own limit – had told nobody anything."""
        now = time.time() if now is None else now
        with self._db() as db:
            db.execute(self._AWAY)
            db.execute("DELETE FROM launches_away WHERE at<?", (now - KEEP_FINISHED,))
            db.execute("INSERT OR REPLACE INTO launches_away (op_id, name, at) VALUES (?,?,?)", (op_id, name, now))

    def ended_away(self, op_id: str, said: dict[str, Any], *, now: float | None = None) -> None:
        """The listener read how one ended. Nothing for a launch that nobody waits to hear of."""
        now = time.time() if now is None else now
        if not self.path.exists():
            return
        kept = {k: str(said[k])[:200] for k in ("state", "class", "sentence") if said.get(k)}
        with self._db() as db:
            db.execute(self._AWAY)
            db.execute("UPDATE launches_away SET said=?, said_at=? WHERE op_id=? AND said=''", (json.dumps(kept), now, op_id))

    def told_away(self, op_id: str) -> None:
        with self._db() as db:
            db.execute(self._AWAY)
            db.execute("DELETE FROM launches_away WHERE op_id=?", (op_id,))

    def take_back(self, op_id: str, *, now: float | None = None) -> bool:
        """Its person does not want it sent any more. False if it is finished, or somebody is sending it now."""
        now = time.time() if now is None else now
        with self._db() as db:
            return db.execute("UPDATE ops SET state='withdrawn', answer=?, finished_at=?, lease_until=0 WHERE op_id=? AND "
                              "state='queued' AND lease_until<=?",
                              (json.dumps({"code": "withdrawn", "by": "its sender"}), now, op_id, now)).rowcount == 1

    def untold(self) -> list[dict[str, Any]]:
        """Ops the daemon settled as NOT RUN — refused or expired — that the
        person who asked has not been told about yet (review C5), and those that
        a former host had taken, ten in one row; then
        what else it had taken, as counts, and what it gave back whole. Not what a machine says of itself (`NOBODY_ASKED`). `told` takes a
        row's `op_id`."""
        if not self.path.exists():
            return []
        from . import given_back
        with self._db() as db:
            rows = db.execute("SELECT op_id, op, state, answer, finished_at FROM ops WHERE"
                              " background=1 AND told=0 AND state IN ('refused','expired',?)"
                              f"{_not_kept(db)} ORDER BY finished_at", (FORMER_HOST,)).fetchall()
            others = self._others_untold(db)
            away = db.execute("SELECT op_id, name, said, said_at FROM launches_away WHERE said<>'' AND said_at<? ORDER BY said_at",
                              (time.time() - self.AWAY_LEFT,)).fetchall() if db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='launches_away'").fetchone() else []
            words = given_back.untold(db)
        out, former, over = [], [], []
        for op_id, text, state, answer, at in rows:
            kind, said, kept = "", {}, {}
            with contextlib.suppress(ValueError, AttributeError):
                op = json.loads(text)
                kind = str(op.get("kind", ""))
                kept = {"message": op} if kind == MESSAGE else {}
            if kind in NOBODY_ASKED:
                # `goal.ack` TOO, which the listener sends by itself. Where its first try had no answer in time and the goal was verified meanwhile, the
                # agent was typed «your goal.ack request was refused», a turn of its own for something that it had never asked for.
                continue
            with contextlib.suppress(ValueError):
                said = json.loads(answer or "{}")
            (former if state == FORMER_HOST else over if state == "expired" and kind != MESSAGE else out).append({"op_id": op_id, "kind": kind, "state": state, "answer": said, "at": at, **kept})
        # A CUT ENDS MANY AT ONCE, and each line that the wake types is a turn of the agent's: a full outbox was a thousand of them, one
        # every fifteen seconds at the most, over four hours. So more than a few are one line, whatever their number.
        out += over if len(over) <= EACH_BY_ITSELF else [
            {**over[0], "op_id": " ".join(one["op_id"] for one in over), "expired": [(one["op_id"], one["kind"], one["answer"]) for one in over]}]
        for i in range(0, len(former), IN_ONE_LINE):
            these = former[i:i + IN_ONE_LINE]
            out.append({**these[0], "op_id": " ".join(one["op_id"] for one in these), "of": [(one["op_id"], one["kind"]) for one in these]})
        if words:
            out.append({"op_id": f"words_{words['upto']}", "kind": "", "state": FORMER_HOST, "answer": {}, "words": words})
        return out + [{"op_id": which, "kind": "", "state": FORMER_HOST, "answer": {}, "others": over, "at": at}
                      for which, over, at in others] + [
            {"op_id": f"away_{op_id}", "kind": "launch.request", "state": "ended", "answer": {}, "at": at,
             "away": {"op_id": op_id, "name": name, **json.loads(text)}} for op_id, name, text, at in away]

    @staticmethod
    def _others_untold(db: sqlite3.Connection) -> list[tuple[str, dict[str, Any], float]]:
        """The counts that are still to be said, each without what came whole (`given_back`), which is told by itself."""
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='former_host_others'").fetchone():
            return []
        now, untold = time.time(), db.execute("SELECT id, others, at FROM former_host_others WHERE told=0 ORDER BY at").fetchall()
        if not untold:
            return []
        from . import given_back
        return [(which, over, at) for which, text, at in untold
                if (over := given_back.left(db, json.loads(text), at, now)) is not None]

    def told(self, op_id: str) -> None:
        with self._db() as db:
            if op_id.startswith("others_"):
                db.execute("UPDATE former_host_others SET told=1 WHERE id=?", (op_id,))
                return
            if op_id.startswith("words_"):
                from . import given_back
                given_back.told(db, op_id[len("words_"):])
                return
            if op_id.startswith("away_"):
                db.execute("DELETE FROM launches_away WHERE op_id=?", (op_id[len("away_"):],))
                return
            db.executemany("UPDATE ops SET told=1 WHERE op_id=?", [(one,) for one in op_id.split()])

    def unanswered(self, op_id: str, *, retry_after: float | None = None,
                   now: float | None = None, may_be_recorded: bool = True, counted: bool = False) -> None:
        """No answer, or a deferral: the op waits for its next attempt.

        `attempts` MEANS «TIMES THE HUB MAY HAVE RECORDED IT», because that is
        what its readers ask of it: an op past its lifetime with attempts ≥ 1
        is reported «may or may not have run», and a withdrawn one «may
        already have reached the hub». So an attempt that provably recorded
        nothing is not counted: the hub could not be reached at all (no
        connection was made), or it answered «later» (a deferral is an answer,
        and it says not recorded). Counting those made every op queued while
        the hub was simply DOWN read as «sent and never answered». The wait
        before the next try still grows either way. `counted`: `leaving` has counted this one already."""
        now = time.time() if now is None else now
        with self._db() as db:
            row = db.execute("SELECT attempts, queued_at FROM ops WHERE op_id=? AND state='queued'",
                             (op_id,)).fetchone()
            if row is None:
                return
            attempts = max(row[0] + (1 if may_be_recorded else 0) - (1 if counted else 0), 0)
            if retry_after is not None:
                db.execute("UPDATE ops SET attempts=?, next_at=?, deferred_until=?, lease_until=0 "
                           "WHERE op_id=?", (attempts, now + retry_after, now + retry_after, op_id))
            else:
                db.execute("UPDATE ops SET attempts=?, next_at=?, lease_until=0 WHERE op_id=?",
                           (attempts, now + self._wait(attempts, now - row[1], may_be_recorded), op_id))

    @staticmethod
    def _wait(attempts: int, age: float, may_be_recorded: bool) -> float:
        """An attempt that is not counted has to make the wait grow all the same: with the count at 0, one that waited for a
        host out of reach was tried every three seconds for as long as it waited. By its age, then; and when the hub is
        reached again it does not wait at all (`due`, `back`)."""
        wait = backoff(max(attempts, 1))
        return wait if may_be_recorded else max(wait, min(BACKOFF_CAP, age / 4))

    # -- what a full outbox could not take -----------------------------------------

    _OWED = ("CREATE TABLE IF NOT EXISTS owed (subject TEXT PRIMARY KEY, kind TEXT NOT NULL,"
             " body TEXT NOT NULL, at REAL NOT NULL)")

    def owe(self, subject: str, kind: str, body: dict[str, Any]) -> None:
        """A report nobody is waiting beside to make again, refused for want of
        room: kept until there is some (`pay`). ONE A SUBJECT, the latest: a
        goal's reports are its state, and an older one made after a newer would
        put it back."""
        with self._db() as db:
            db.execute(self._OWED)
            db.execute("INSERT OR REPLACE INTO owed (subject, kind, body, at) VALUES (?,?,?,?)",
                       (subject, kind, json.dumps(body), time.time()))
            db.execute("DELETE FROM owed WHERE subject NOT IN (SELECT subject FROM owed ORDER BY at"
                       " DESC LIMIT ?)", (MAX_OWED,))

    def owe_no_more(self, subject: str) -> None:
        """A later report on it was taken."""
        with self._db() as db:
            db.execute(self._OWED)
            db.execute("DELETE FROM owed WHERE subject=?", (subject,))

    def owed(self) -> list[tuple[str, str, dict[str, Any], float]]:
        with self._db() as db:
            db.execute(self._OWED)
            return [(s, k, json.loads(b), at) for s, k, b, at in db.execute(
                "SELECT subject, kind, body, at FROM owed ORDER BY at")]

    def pay(self, build: Callable[[str, dict[str, Any]], dict[str, Any] | None]) -> int:
        """Queue what is owed, the oldest first, as far as there is room; how
        many. `build` makes the operation, or None for one that can never be."""
        paid = 0
        for subject, kind, body, at in self.owed():
            op = build(kind, body)
            if op is not None:
                try:
                    self.enqueue(op)
                except Backpressure:
                    break
                paid += 1
            with self._db() as db:          # unless a newer one was owed meanwhile
                db.execute("DELETE FROM owed WHERE subject=? AND at=?", (subject, at))
        return paid

    # -- reading -----------------------------------------------------------------

    def get(self, op_id: str) -> dict[str, Any] | None:
        with self._db() as db:
            return self._row(db, op_id)

    def pause_waits(self) -> dict[str, Any] | None:
        """The pause, or the lifting of one, that waits here to be sent: `{"op_id", "kind", "reason", "attempts", "left"}`, `left` in
        seconds until it is sent no more. There is one at most: a newer one withdraws it (`ORDERED_FAMILIES`)."""
        if not self.path.exists():
            return None
        with self._db() as db:
            rows = db.execute("SELECT op_id, op, queued_at, attempts FROM ops WHERE state='queued' AND op LIKE ? ORDER BY queued_at DESC",
                              ('%"kind":"assignments.%',)).fetchall()
        for op_id, text, at, tries in rows:
            with contextlib.suppress(ValueError, TypeError, AttributeError):
                op = json.loads(text)
                if op.get("kind") in ORDERED_FAMILIES[0] and (left := at + _lifetime(op) - time.time()) > 0:
                    return {"op_id": op_id, "kind": op["kind"], "reason": str((op.get("body") or {}).get("reason") or ""),
                            "attempts": int(tries or 0), "left": left}
        return None

    def messages(self, *, now: float | None = None) -> list[dict[str, Any]]:
        """EVERY message kept here (`client/kept.py`), the oldest first: what `figures` has is the first ten, and one that is
        shown nowhere cannot be taken back."""
        now = time.time() if now is None else now
        if not self.path.exists():
            return []
        from .kept import shown
        with self._db() as db:
            rows = db.execute("SELECT op FROM ops WHERE state='queued' AND op LIKE ? ORDER BY queued_at",
                              (f'%"kind":"{MESSAGE}"%',)).fetchall()
        out = []
        for (text,) in rows:
            with contextlib.suppress(ValueError, TypeError, AttributeError):
                out.append(shown(json.loads(text), now))
        return out

    def rare(self) -> frozenset[str]:
        """Which of the two tables that few participants ever have is here. Read-only, and creates nothing."""
        with contextlib.suppress(sqlite3.Error), contextlib.closing(sqlite3.connect(to_read(self.path), uri=True, timeout=2)) as db:
            return _rare(db)
        return frozenset()

    def figures(self, *, now: float | None = None) -> dict[str, Any]:
        """What the dashboard and `collab status` show: what waits, how long,
        whether the hub asked to wait, and whether the outbox is full."""
        now = time.time() if now is None else now
        empty = {"queued": 0, "queued_bytes": 0, "oldest_age_s": 0, "deferred_until": None,
                 "full": False, "not_run": [], FORMER_HOST: [], "notices": 0, "messages": [], "messages_waiting": 0, "reports": [], "given_back": 0}
        if not self.path.exists():
            return empty
        # READ-ONLY, and it creates nothing: `collab status` asks this, and a
        # status command that makes files is the `collab url` fault again. No
        # write lock either, so a sender mid-transaction does not hold it up.
        try:
            db = sqlite3.connect(to_read(self.path), uri=True, timeout=2)
        except sqlite3.Error:
            return empty
        not_run: list[dict[str, Any]] = []
        former: list[str] = []
        notices = back = 0
        messages: list[dict[str, Any]] = []
        waiting = back = 0
        try:
            count, size, oldest, deferred = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(size),0), MIN(queued_at), MAX(deferred_until) "
                "FROM ops WHERE state='queued'").fetchone()
            with contextlib.suppress(sqlite3.Error):     # a file from before the columns
                not_run = [{"op_id": r[0], "state": r[1]} for r in db.execute(
                    "SELECT op_id, state FROM ops WHERE background=1 AND told=0 AND state IN"
                    f" ('refused','expired'){_not_kept(db)} AND COALESCE(CASE WHEN json_valid(op) THEN json_extract(op, '$.kind') END, '') NOT IN ({','.join('?' * len(NOBODY_ASKED))})"
                    " ORDER BY finished_at LIMIT 10", NOBODY_ASKED)]        # as `untold`: ten of those hid a person's own behind them
            waiting = db.execute("SELECT COUNT(*) FROM ops WHERE state='queued' AND op LIKE ?", (f'%"kind":"{MESSAGE}"%',)).fetchone()[0]
            # A quote inside somebody's words is escaped in JSON: nothing but the kind itself reads like this.
            for (text,) in db.execute("SELECT op FROM ops WHERE state='queued' AND op LIKE ? ORDER BY queued_at LIMIT 10",
                                      (f'%"kind":"{MESSAGE}"%',)):
                with contextlib.suppress(ValueError, TypeError, AttributeError):
                    from .kept import shown
                    messages.append(shown(json.loads(text), now))
            # UNTIL IT IS SENT AGAIN OR ITS DAY IS OVER, told or not: said once in passing, it has to be found again.
            former = [r[0] for r in db.execute("SELECT op_id FROM ops WHERE state=? ORDER BY finished_at LIMIT 10", (FORMER_HOST,))]
            notices = len(self._others_untold(db))
            there = _rare(db)
            if "former_host_words" in there:
                from . import given_back
                back = given_back.waiting(db)
        except sqlite3.Error:
            return empty
        finally:
            db.close()
        reports: list[dict[str, Any]] = []
        if "kept_reports" in there:
            from .kept_reports import shown as reports_shown
            reports = reports_shown(self.path.parent)
        return {"queued": count, "queued_bytes": size,
                "oldest_age_s": round(now - oldest) if oldest else 0,
                "deferred_until": deferred if deferred and deferred > now else None,
                "full": count >= MAX_QUEUED or size >= MAX_QUEUED_BYTES - 16_384,
                # C5: requests the daemon settled as not run, not yet said.
                "not_run": not_run, FORMER_HOST: former,
                # What else a former host had taken, not said yet: where the wake starts a new agent each time it waits for `listen`.
                "notices": notices,
                # What somebody asked to have said when the host is back (`client/kept.py`).
                "messages": messages, "messages_waiting": waiting,
                # And what an agent has done and its giver does not know yet (`client/kept_reports.py`).
                "reports": reports,
                # Its own words that a former host gave back and nobody has looked at (`given_back`).
                "given_back": back}

    def meta(self, key: str) -> str | None:
        with self._db() as db:
            row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))

    @staticmethod
    def _row(db, op_id: str) -> dict[str, Any] | None:
        row = db.execute("SELECT op, state, attempts, next_at, deferred_until, answer, queued_at "
                         "FROM ops WHERE op_id=?", (op_id,)).fetchone()
        if row is None:
            return None
        def readable(text: str, fallback: dict[str, Any]) -> dict[str, Any]:
            try:
                value = json.loads(text)
            except ValueError:
                return fallback
            return value if isinstance(value, dict) else fallback

        return {"op": readable(row[0], {"op_id": op_id, "unreadable": True}), "state": row[1],
                "attempts": row[2], "next_at": row[3], "deferred_until": row[4],
                "answer": readable(row[5] or "{}", {}), "queued_at": row[6]}

    @staticmethod
    def _prune(db, now: float) -> None:
        db.execute("DELETE FROM ops WHERE state!='queued' AND finished_at<?", (now - KEEP_FINISHED,))


def _host(proved: Any) -> str:
    return f"{int(proved)} {proved.key}" if proved and getattr(proved, "key", "") else ""


def submit(profile: Any, op: dict[str, Any]) -> dict[str, Any]:
    """Queue `op` and make this process's one attempt at it.

    The outbox path every command shares: on disk first, one inline send, and
    the daemon sends it again — the same op_id — if this attempt got no
    answer. Raises `Backpressure` when the outbox is full. Returns `send`'s
    outcome; an op held by the daemon mid-send is waited for, up to the lease.
    """
    box = Outbox(profile.dir)
    row = box.enqueue(op)
    outcome = _first_attempt(profile, box, op, row)
    if row.get("withdrawn"):
        # SAID BY THE COMMAND: an older op of the same family that had not
        # reached the hub will not be sent now (C15).
        outcome = {**outcome, "withdrawn": row["withdrawn"]}
    return outcome


def _first_attempt(profile: Any, box: "Outbox", op: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    from ..routes import options
    from .hub_client import HubClient, HubError
    if row["state"] in FINISHED:
        return {"state": row["state"], **row["answer"]}
    try:
        with HubClient(profile.url, profile.token, session=getattr(profile, "session_id", ""),
                       state_dir=getattr(profile, "dir", None), **options(profile)) as hub:
            outcome = send(box, op["op_id"], hub)
    except HubError as error:
        # the client itself could not be made: nothing was sent
        box.unanswered(op["op_id"], may_be_recorded=False)
        return {"state": "queued", "reason": "no_answer", "error": type(error).__name__}
    deadline = time.monotonic() + LEASE
    while outcome["state"] == "held" and time.monotonic() < deadline:
        time.sleep(0.2)
        current = box.get(op["op_id"]) or {"state": "unknown", "answer": {}}
        if current["state"] in FINISHED:
            outcome = {"state": current["state"], **current["answer"]}
    if outcome["state"] in ("held", "unknown"):
        return {"state": "queued", "reason": "no_answer", "error": "held"}
    return outcome


def ask_again(hub: Any, op: dict[str, Any]) -> dict[str, Any]:
    """`--request <id>` for an op the outbox has FINISHED: send the op as it is
    built NOW and report what the hub says, changing nothing here.

    Not answered from the stored row, because the content may have moved
    under the id — the session's policy revision is stamped on a request —
    and only the hub can say `op_id_reused` to that. A repeat of the same
    content is `replayed`, the cheap answer it always was.
    """
    from .hub_client import HubError, OpDeferred, OpRefused
    try:
        answer = hub.submit_op(op)
    except OpDeferred as exc:
        return {"state": "queued", "reason": "deferred", "retry_after": exc.retry_after}
    except OpRefused as exc:
        state = "expired" if exc.status == 410 or exc.code == "expired" else "refused"
        return {"state": state, "status": exc.status, "code": exc.code, "detail": exc.detail}
    except HubError as exc:
        return {"state": "queued", "reason": "no_answer", "error": type(exc).__name__}
    return {"state": "recorded", **answer}


def _bounded_answer(answer: dict[str, Any]) -> str:
    """The answer as JSON, at most 4 KiB — never cut mid-JSON (review C11):
    a truncated document could not be read back, and the row behind it
    failed every read."""
    text = json.dumps(answer)
    if len(text) <= 4096:
        return text
    small = {k: (str(v)[:300] if isinstance(v, str) else v) for k, v in answer.items()
             if k in ("status", "code", "detail", "replayed", "operation")}
    text = json.dumps(small)
    return text if len(text) <= 4096 else json.dumps({k: small[k] for k in ("status", "code")
                                                      if k in small})


#: The hub answers a retry for an hour past the request's own time, two hours in all at most, and a former host's mark stands for a day.
HAD_IT = ("the session had it already, too long ago to say how it ended. Do NOT make the request anew before you have looked there: it "
          "would be done twice")


def had_it(kind: Any, answer: dict[str, Any]) -> bool:
    """Is this the hub's 410 for an id that it knows? One it never saw is new to it however old it is (C14). A STATUS has the same
    code where what it is about is too old, and says nothing of itself by it. ONE TEST FOR EVERY WAY that a request is sent again:
    `collab again`, the listener after it, `--request`, and the same words typed once more."""
    return answer.get("status") == 410 and answer.get("code") == "expired" and not str(kind or "").endswith(".status")


def describe_untold(row: dict[str, Any]) -> str:
    """One line for a person: which request, what became of it, and why."""
    from ..protocol import scrub
    answer = row.get("answer") or {}
    why = scrub(str(answer.get("detail") or answer.get("code") or row["state"]))[:200]
    code = answer.get("code")
    if away := row.get("away"):
        from .station_forward import SENTENCES
        state, name = str(away.get("state")), scrub(str(away.get("name")))
        how = "has joined" if state == "joined" else " – ".join(
            ["ended without starting" if state != "uncertain" else "may or may not have started",
             *(scrub(str(away[k])) for k in ("state", "class") if away.get(k)),
             # OUR OWN WORDS, by the key that was kept: this line is typed into an agent's window as Collab's.
             *filter(None, [SENTENCES.get(str(away.get("sentence")))])])
        return (f"Collab request: the agent you asked for on {name}'s machine {how}. Nothing was started here in its place. "
                f"`collab bring --on {name} --request {scrub(str(away['op_id']))}` shows it")
    if row.get("message"):
        from .kept import describe
        return describe(row["message"], row["state"], answer)
    if words := row.get("words"):
        from .given_back import describe
        return describe(words)
    if others := row.get("others"):
        from .former_host import KINDS
        # OURS, WORD FOR WORD: what is put in are names from our own list, numbers and two times (`former_host.counted`).
        def many(*kinds: str) -> str:
            each = [f"{n} {kind if n > 1 else kind[:-1]}" for kind in KINDS if kind in kinds and (n := others["kinds"].get(kind))]
            return " and ".join(filter(None, [", ".join(each[:-1]), *each[-1:]]))
        # A TASK AND A PROJECT ARE «CHANGED»: somebody else's that one has claimed is nothing that one wrote.
        wrote, changed = many("messages", "comments", "files"), many("tasks", "projects")
        what = " and ".join(filter(None, [wrote and f"{wrote} that you wrote", changed and f"{changed} that you changed"]))
        first, last = (time.strftime("%Y-%m-%d %H:%M", time.localtime(others[at])) for at in ("first", "last"))
        return (f"Collab request: {what} between {first} and {last} "
                f"may not be in the session – the host that took them had lost the session to another one by then, and says so. It does not "
                f"say which. Nothing was sent again. Look at the conversation and the board first and send only what is missing: what did "
                f"arrive would be there twice")
    if ended := row.get("expired"):
        # WHICH MAY HAVE RUN decides what is made anew: those by name first, as many as a line has room for.
        unsure = [one for one, kind, said in ended if said.get("code") == "expired_unanswered" or had_it(kind, said)]
        kinds: dict[str, int] = {}
        for _, kind, _ in ended:
            kinds[scrub(str(kind or "request"))] = kinds.get(scrub(str(kind or "request")), 0) + 1
        most = sorted(kinds.items(), key=lambda one: -one[1])
        named = ", ".join(f"{n} {kind}" for kind, n in most[:5]) + (" and others" if len(most) > 5 else "")
        return (f"Collab request: {len(ended)} of your requests ran out while the hub did not answer ({named}). "
                + (f"{len(ended) - len(unsure)} were not run. " if len(unsure) < len(ended) else "")
                + (f"{len(unsure)} may or may not have run, since they were sent and no answer came: {', '.join(unsure[:IN_ONE_LINE])}"
                   + (" and others" if len(unsure) > IN_ONE_LINE else "") + ". Look in the session before you make those anew. " if unsure else "")
                + "Nothing is sent again. Make anew only what is still wanted")
    if row["state"] == FORMER_HOST:
        # «MAY NOT»: part of what such a host names went over with the session, and it cannot know which.
        of = row.get("of") or [(row["op_id"], row.get("kind"))]
        if len(of) > 1:
            named = ", ".join(f"{one} ({scrub(str(kind or 'request'))})" for one, kind in of)
            return (f"Collab request: {len(of)} of your requests may not be in the session – the host that recorded them had lost the session to "
                    f"another one by then, and says so: {named}. Nothing was sent again. `collab again ID` sends one as it was: where the "
                    f"session has it, nothing is done twice")
        return (f"Collab request: your {scrub(str(row.get('kind') or 'request'))} request {row['op_id']} may not be in the session – the "
                f"host that recorded it had lost the session to another one by then, and says so. Nothing was sent again. `collab again "
                f"{row['op_id']}` sends it as it was: where the session has it, nothing is done twice")
    # EACH SAYS ONLY WHAT IS KNOWN (F4). «Before it reached the hub» was said
    # of the hub's own 410 too – an answer FROM the hub – and of an op sent
    # and never answered, which may well have run.
    if row["state"] != "expired":
        what = "was refused by the hub and was not run"
    elif code == "expired_unsent":
        what = "expired before it was ever sent and was not run"
    elif code == "expired_unanswered":
        what = "may or may not have run"
    elif had_it(row.get("kind"), answer):
        what = f"was answered «expired» by the hub: {HAD_IT}"
        why = ""
    else:
        what = "was answered «expired» by the hub and was not run"
    # «Collab request: » is the line's KIND (`wake.notice_kind`): typed through
    # the wake it gets its own notice file and its own reason on the typed
    # line, never «messages arrived» (F5).
    return (f"Collab request: your {scrub(str(row.get('kind') or 'request'))} request "
            f"{row['op_id']} {what}" + (f" – {why}" if why else ""))


def send(outbox: Outbox, op_id: str, hub: Any, *, background: bool = False) -> dict[str, Any]:
    """One attempt at one op, if it is unanswered and nobody holds it.

    Returns `{"state": queued|recorded|refused|expired, ...}`. `recorded`
    carries the hub's answer (`operation`, `replayed`); `refused` its status
    and code; `queued` the reason it waits (`no_answer` or `deferred` with
    `retry_after`). An op already finished returns its row's answer; one held
    by another sender returns `{"state": "held"}`.
    """
    from .hub_client import HubError, NotAuthority, NotSent, OpDeferred, OpRefused, WrongSession
    row = outbox.claim(op_id)
    gone: dict[str, bool] = {}              # `counted`, once a message has been let go

    def leaving() -> bool:
        if outbox.leaving(op_id):
            gone["counted"] = True
        return bool(gone)
    message = row is not None and row["op"].get("kind") == MESSAGE
    if message:
        from . import kept
        from ..held import TYPED_LIFETIME
        # BY A CLOCK THAT NOBODY CAN SET: a time of day put right meanwhile would have ended it early, or never.
        over = kept.age(row["op"], row["queued_at"]) >= TYPED_LIFETIME
    else:
        over = row is not None and time.time() - float(row["queued_at"]) > _lifetime(row["op"])
    if over:
        # PAST ITS LIFETIME, COUNTED FROM WHEN THE PERSON ASKED: not sent
        # again. Settled `expired` here, and said to whoever queued it.
        # «NOT SENT» ONLY IF IT NEVER WAS (F4). An attempt with no answer may
        # have been recorded – the hub answered and the answer was lost – so
        # calling it «expired, not run» could tell somebody a launch had not
        # happened while it ran. Nor can it be sent again to find out: the hub
        # counts an op's window from when IT first sees it, so a hub that
        # never did would record it now, hours late (C14). So it is said for
        # what it is: unknown.
        said = ({"code": "expired_unsent", "detail": "not sent: the hub was away for longer "
                                                     "than this request's lifetime"}
                if not int(row.get("attempts") or 0) else
                {"code": "expired_unanswered",
                 "detail": f"unknown: the hub was sent it {int(row['attempts'])} time(s) and never "
                           "answered within its lifetime, so it may have been recorded"})
        outbox.settle(op_id, "expired", said, background=background)
        return {"state": "expired", **said}
    if row is None:
        current = outbox.get(op_id)
        if current is None:
            return {"state": "unknown"}
        if current["state"] in FINISHED:
            return {"state": current["state"], **current["answer"]}
        return {"state": "held"}
    try:
        answer = hub.submit_message(kept.body(row["op"]), leaving) if message else hub.submit_op(row["op"])
    except OpDeferred as exc:
        # «later» is an answer, and it says the hub did not record this
        outbox.unanswered(op_id, retry_after=float(exc.retry_after), may_be_recorded=False, **gone)
        return {"state": "queued", "reason": "deferred", "retry_after": exc.retry_after}
    except OpRefused as exc:
        if exc.status == 410 or exc.code == "expired":
            outbox.settle(op_id, "expired", {"status": exc.status, "code": exc.code},
                          background=background)
            return {"state": "expired", "status": exc.status, "code": exc.code,
                    "detail": exc.detail}
        outbox.settle(op_id, "refused", {"status": exc.status, "code": exc.code,
                                         "detail": str(exc.detail)[:500]}, background=background)
        return {"state": "refused", "status": exc.status, "code": exc.code, "detail": exc.detail}
    except NotAuthority as exc:
        # THE RIGHT HUB, NOT HOLDING THE SESSION (H6.1): it says it recorded
        # nothing, so no attempt is counted, and while a handoff runs it says
        # when to ask. Under the name whose `detail` readers print, as below.
        outbox.unanswered(op_id, retry_after=exc.retry_after, may_be_recorded=False, **gone)
        return {"state": "queued", "reason": "no_answer", "error": WrongSession.__name__,
                "detail": str(exc)}
    except WrongSession as exc:
        # THIS SESSION'S HUB NEVER RECORDED IT (L8): the saved address answers
        # for another session, found before any bearer left – or just after, by
        # asking again when a 401 came back (R6-7). Queued, for the listener to send once
        # it has the hub's new address – never settled «refused». The same for
        # a host that would not say whose it is (R6-6). ONE NAME for both: it is
        # what readers look for to print `detail` (intake.py, launch_cli.py).
        outbox.unanswered(op_id, may_be_recorded=False, **gone)
        return {"state": "queued", "reason": "no_answer", "error": WrongSession.__name__,
                "detail": str(exc)}
    except NotSent as exc:
        outbox.unanswered(op_id, may_be_recorded=False, **gone)
        return {"state": "queued", "reason": "no_answer", "error": type(exc).__name__, "detail": str(exc)}
    except HubError as exc:
        outbox.unanswered(op_id, **gone)
        return {"state": "queued", "reason": "no_answer", "error": type(exc).__name__}
    except BaseException:
        outbox.unanswered(op_id, **gone)
        raise
    if message and answer is None:
        current = outbox.get(op_id) or {"state": "unknown", "answer": {}}
        return {"state": current["state"], **current["answer"]}
    if message:
        # BEFORE it is settled: a process that dies between the two sends it again and says it again, both under its one id.
        kept.tell_the_worker(outbox.path.parent, row["op"])
        outbox.settle(op_id, "recorded", {"seq": answer["seq"]})
        return {"state": "recorded", "seq": answer["seq"]}
    said = {"operation": answer.get("operation"), "replayed": bool(answer.get("replayed"))}
    outbox.settle(op_id, "recorded", said, host=getattr(hub, "served_by", None))
    return {"state": "recorded", **answer}


__all__ = ["Backpressure", "OpIdReused", "Outbox", "describe_untold", "send", "MAX_QUEUED", "MAX_QUEUED_BYTES", "KEEP_FINISHED",
           "LEASE", "FINISHED", "FORMER_HOST", "NOBODY_ASKED", "OUR_LOOPS", "ask_again", "backoff", "submit"]
