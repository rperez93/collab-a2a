"""A goal's report that its agent typed while the hub gave no answer: kept here, and made once the hub is back.

ONLY WHAT A GOAL'S HOLDER SAYS OF ITS OWN WORK, `collab goal complete` and `collab goal progress`. The agent that finishes during a
cut is often gone before the hub is back: told «nothing was sent», it had nobody to try again, and its giver waited for work that
was done. A request, a release or a cancel is refused as it always was: those decide something about somebody else, by what stood when
they were typed.

A REPORT IS CHECKED BEFORE IT IS MADE, unlike what waits in the outbox. The listener asks the hub for the goal first (`judged`), and
makes the report only on the revision it was typed for, while the goal is still this agent's and open, and where the hub has not got
it already. Otherwise it is let go, and THE AGENT IS TOLD which of these it was and what to run (`followup_notices.NOT_MADE`).

A TABLE OF ITS OWN in `operations.db` and not `owed`, where the listener keeps what it says of goals itself: that one holds one
row a goal, and the receipt for a goal's next revision takes the row away again. A collab 2.5 leaves this table alone: the reports in it
wait for a newer one.

IT STAYS UNTIL THE HUB ANSWERS, AND IS NEVER SENT WITHOUT A LOOK. The outbox sends an entry again and again for five minutes, and what stood
as it was put there may be over by the second time: its agent has reported something newer, or its work was sent back. So the outbox
passes over an entry that a kept report names (`operations.Outbox.due`). The listener looks, sends once, and looks again before each
further try (`make`), UNDER THE SAME ID: where the first try had arrived and its answer was lost, the hub knows the id and does nothing
twice. Between the look and the sending the hub itself refuses one whose agent did not know of a rejection (`known_rejections`).
A command that reports and the listener's try do not overlap (`alone`).
"""
from __future__ import annotations

import contextlib
import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterator

from ..atomic import to_read
from ..held import HELD_MAX, SAID_FROM, length, stamp, waited
from ..private_dirs import private_open

KINDS = ("goal.complete", "goal.progress")

#: One a goal, the latest: as many as goals are kept of what the listener owes (`operations.MAX_OWED`). A report is at most 16 pieces
#: of evidence or a note of 500 characters, some 3 KiB, so all of them are under 2 MiB.
MOST = 512

#: Reports asked about in one look. Each is a question of up to 15 s to the hub, and the outbox waits behind them.
A_LOOK = 16

#: Between two tries while the hub is away, at the most. Where the listener hears it come back it does not wait (`back`).
PAUSE = 60.0

_TABLE = ("CREATE TABLE IF NOT EXISTS kept_reports (goal_id TEXT PRIMARY KEY, kind TEXT NOT NULL, body TEXT NOT NULL,"
          " kept TEXT NOT NULL, at REAL NOT NULL, op_id TEXT NOT NULL DEFAULT '', rejected INTEGER NOT NULL DEFAULT 0,"
          " next_at REAL NOT NULL DEFAULT 0, not_before REAL NOT NULL DEFAULT 0, sent INTEGER NOT NULL DEFAULT 0, stuck TEXT NOT NULL DEFAULT '')")
# `rejected`: how often reports on that revision had been sent back, as far as its agent knew. `not_before`: the hub asked for that. `sent`: a
# try may have arrived. `stuck`: the hub's code where it does not take this participant at all.

#: Why a report was not made. The words for each are in `followup_notices`.
CHANGED, CANCELLED, VERIFIED, NOT_YOURS, SENT_BACK, LATER, REFUSED = (
    "changed", "cancelled", "verified", "not_yours", "sent_back", "later", "refused")


#: Seconds a command waits for the listener's try under way: a look and a sending, of 15 s at the most each.
BESIDE = 32.0


@contextlib.contextmanager
def alone(profile: Any, wait: float) -> Iterator[bool]:
    """ONE AT A TIME makes a report on this machine: a newer one that was answered while the listener was sending the older one had the older one
    land over it. False if somebody else is at it after `wait` seconds; a command goes on all the same, and the listener looks again later."""
    try:
        import fcntl
    except ImportError:                     # shortcut: nothing holds the two apart on Windows; the look before each try still does its part
        yield True
        return
    with private_open(Path(profile.dir) / "kept-reports.lock", "a") as lock:
        until = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= until:
                    yield False
                    return
                time.sleep(0.05)
        yield True


class Full(RuntimeError):
    """There is no room for one more."""


def _box(directory: Path | str) -> Any:
    from .operations import Outbox
    return Outbox(directory)


def keep(profile: Any, kind: str, body: dict[str, Any], *, known: int | None = None, op_id: str = "") -> None:
    """On disk, as the latest of its goal. `op_id`: a try is in the outbox under that id. `known`: the rejections on this revision that its agent
    knew of, COUNTED BEFORE THE TRY; None: by what this machine has shown it.

    A LATER REPORT TAKES THE PLACE of an earlier one, but progress never that of a finished one: the evidence would be gone.
    `Full` where there are as many as are kept; NOT the oldest dropped, whose agent was told that it is kept."""
    assert kind in KINDS
    goal = str(body["goal_id"])
    known = rejections(profile, goal, int(body["revision"])) if known is None else known
    with _box(profile.dir)._db() as db:
        db.execute(_TABLE)
        had = db.execute("SELECT kind, op_id FROM kept_reports WHERE goal_id=?", (goal,)).fetchone()
        if had is None and db.execute("SELECT COUNT(*) FROM kept_reports").fetchone()[0] >= MOST:
            raise Full(f"{MOST} reports are kept here already")
        if had is not None and had[0] == "goal.complete" and kind != "goal.complete":
            raise Full(f"the report that it is done is kept already, and goes first; `collab goal complete {goal} --take-back` takes that one back")
        if had is not None and had[1] != op_id:
            _withdraw(db, had[1])
        entry = db.execute("SELECT attempts FROM ops WHERE op_id=?", (op_id,)).fetchone() if op_id else None
        db.execute("INSERT OR REPLACE INTO kept_reports (goal_id, kind, body, kept, at, op_id, rejected, sent) VALUES (?,?,?,?,?,?,?,?)",
                   (goal, kind, json.dumps(body), json.dumps(stamp()), time.time(), op_id, known, int(bool(entry and entry[0]))))


def _withdraw(db: sqlite3.Connection, op_id: str) -> None:
    """Its entry in the outbox is not sent any more, and nobody is told of it as of a request that was not run."""
    db.execute("UPDATE ops SET told=1 WHERE op_id=?", (op_id,))
    db.execute("UPDATE ops SET state='withdrawn', answer=?, finished_at=?, lease_until=0 WHERE op_id=? AND state='queued'",
               (json.dumps({"code": "withdrawn", "by": "a kept report"}), time.time(), op_id))


def drop(profile: Any, goal_id: str, by: str) -> None:
    """The hub has a later report of the kind `by` on it: neither the row nor its entry in the outbox goes there any more. Progress does not
    end one that says it is done: that one is still to be made."""
    box = _box(profile.dir)
    if box.path.exists():
        with box._db() as db:
            db.execute(_TABLE)
            for (op_id,) in db.execute("SELECT op_id FROM kept_reports WHERE goal_id=? AND (kind=? OR ?='goal.complete')", (goal_id, by, by)).fetchall():
                _withdraw(db, op_id)
            db.execute("DELETE FROM kept_reports WHERE goal_id=? AND (kind=? OR ?='goal.complete')", (goal_id, by, by))


def take_back(profile: Any, goal_id: str) -> tuple[bool, str]:
    """(taken back?, what is so now): its agent does not want it made after all."""
    with alone(profile, BESIDE):
        row = next((row for row in _rows(profile.dir) if row["goal_id"] == goal_id), None)
        if row is None:
            return False, f"no report on {goal_id} is kept here: it was made, or there was none (`collab goal show {goal_id}`)"
        drop(profile, goal_id, "goal.complete")
    return True, (f"taken back. IT MAY HAVE BEEN MADE ALL THE SAME: a try was under way, and no answer came. Look with `collab goal show {goal_id}`" if row["sent"]
                  else "taken back; it was never sent")


def _rows(directory: Path | str) -> list[dict[str, Any]]:
    """Read-only: `collab status` asks, and creates nothing. ONE THAT CANNOT BE READ is passed over: with it every other one stayed here."""
    path = Path(directory) / "operations.db"
    if not path.exists():
        return []
    found = []
    with contextlib.closing(sqlite3.connect(to_read(path), uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='kept_reports'").fetchone():
            return []
        for r in db.execute("SELECT * FROM kept_reports ORDER BY at"):
            try:
                row = {**dict(r), "body": json.loads(r["body"]), "kept": json.loads(r["kept"])}
                if row["kind"] in KINDS and isinstance(row["body"], dict) and type(row["body"]["revision"]) is int:
                    found.append(row)
            except (ValueError, KeyError, RecursionError):
                logging.getLogger(__name__).warning("a kept report could not be read, and is passed over")
    return found


def shown(directory: Path | str) -> list[dict[str, Any]]:
    """Those that wait, for `collab status` and the dashboard."""
    with contextlib.suppress(sqlite3.Error, OSError, ValueError):
        return [{"goal_id": row["goal_id"], "revision": row["body"]["revision"], "done": row["kind"] == "goal.complete", "sent": bool(row["sent"]),
                 "stage": str(row["body"].get("stage") or ""), "waits_s": waited(row["kept"], row["at"])[0], "stuck": row["stuck"]}
                for row in _rows(directory)[:10]]
    return []


def line(row: dict[str, Any]) -> str:
    """«goal g_1 r2 is done – kept here for 12 min, not reported: its giver does not know yet»."""
    what = "is done" if row.get("done") else f"is «{row.get('stage')}»"
    head = f"goal {row['goal_id']} r{row['revision']} {what} – kept here for {length(row['waits_s'])}, "
    if row.get("stuck"):
        return head + f"not reported, and it cannot be now: the hub does not take this participant ({row['stuck']}). Were you removed from the session?"
    if row.get("sent"):
        return head + "sent with no answer: its giver may not know yet. The hub is asked when it answers"
    return head + "not reported: its giver does not know yet. It is sent when the hub answers"


# --- when the hub is back ---------------------------------------------------------------

def rejections(profile: Any, goal: str, revision: int) -> int:
    """How often reports on this revision were sent back, as far as THE AGENT HERE has been told. One more at the hub later is one that
    whoever typed this report had not read. A count and not a time: two machines' clocks differ. HEARD BY THIS MACHINE IS NOT READ: one whose
    line still waits to be shown does not count."""
    from ..protocol import KIND_OP
    from .followup_notices import BACK, _goal_op, _rejects, unread_rejections
    from .inbox import Inbox
    try:
        inbox = Inbox(profile.dir)
        for env in reversed(inbox.before(inbox.last_seq() + 1, BACK, only=KIND_OP)):
            if _rejects(env) and _goal_op(env)[1] == goal and (env.body["op"].get("body") or {}).get("revision") == revision:
                said = env.body["outcome"].get("sent_back")
                times = int(said["times"]) if isinstance(said, dict) and type(said.get("times")) is int else 1
                return max(0, times - unread_rejections(profile, inbox, goal, revision))
    except (OSError, sqlite3.Error, ValueError, KeyError):
        pass
    return 0


def judged(row: dict[str, Any], goal: dict[str, Any], me: str) -> str:
    """What becomes of it, by the goal as the hub has it now: "" to make the report, "there" where the hub has it, else why not."""
    body, state, report = row["body"], goal.get("state"), goal.get("report")
    ours = isinstance(report, dict) and report.get("by") == me
    same = ours and row["kind"] == "goal.complete" and _evidence(report.get("evidence")) == _evidence(body.get("evidence"))
    if goal.get("revision") == body["revision"] and same and state in ("reported", "verified"):
        return "there"                      # sent before, and the answer was lost
    if state == "cancelled":
        return CANCELLED
    if state == "verified":
        return VERIFIED
    held = goal.get("assignment")
    if goal.get("holder") != me or isinstance(held, dict) and held.get("state") == "released":
        return NOT_YOURS
    if goal.get("revision") != body["revision"]:
        return CHANGED
    back = goal.get("sent_back")
    if isinstance(back, dict) and type(back.get("times")) is int and back["times"] > row["rejected"]:
        # SENT BACK MEANWHILE, this very report or one before it: whoever typed this had not read why.
        return SENT_BACK
    if row["kind"] == "goal.progress" and state == "reported":
        return LATER
    return ""


def _evidence(found: Any) -> str:
    return json.dumps(found if isinstance(found, list) else [], sort_keys=True)


def _later(box: Any, row: dict[str, Any]) -> bool:
    """Did this machine say something of the goal after progress was typed? Made now, the older word would stand over it."""
    if row["kind"] != "goal.progress":
        return False
    with box._db() as db:
        found = db.execute("SELECT op_id, op FROM ops WHERE queued_at>? AND state IN ('queued','recorded') AND op LIKE ?",
                           (row["at"], f'%"goal_id":"{row["goal_id"]}"%')).fetchall()
    for op_id, text in found:
        with contextlib.suppress(ValueError, AttributeError):
            op = json.loads(text)
            if op_id != row["op_id"] and op.get("kind") in KINDS and (op.get("body") or {}).get("goal_id") == row["goal_id"]:
                return True
    return False


#: What the hub's refusal means, where it came after the look: the same as if the look had seen it.
_REFUSED = {"stale_revision": CHANGED, "goal_cancelled": CANCELLED, "goal_verified": VERIFIED, "not_target": NOT_YOURS, "sent_back": SENT_BACK,
            # THE HUB HAS THIS ID, with what a try before said: that one had arrived.
            "op_id_reused": ""}


def _ended(row: dict[str, Any], state: str, answer: dict[str, Any]) -> tuple[str, str] | None:
    """(why it is let go, the hub's code) by the answer to a try; None where that was no answer about the report."""
    from .operations import had_it
    code = str(answer.get("code") or "")
    if state == "recorded":
        return (NOT_YOURS if (answer.get("operation") or {}).get("result") == "late_evidence" else ""), ""
    if state == "refused" and answer.get("status") not in (401, 429):
        return _REFUSED.get(code, REFUSED), code
    if state == "expired" and had_it(row["kind"], answer):
        return "", ""                       # known there, and too old for its outcome to be told
    return None


def make(profile: Any, *, back: bool = False, now: float | None = None) -> int:
    """Look at each that waits, send the hub what it is to have now, and let go what it is not; how many were sent and answered. Blocking: a thread.

    ONE THAT THE HUB DOES NOT ANSWER ABOUT stays, and so do those behind it: they are not asked about in the same look."""
    now = time.time() if now is None else now
    waits = [row["goal_id"] for row in _rows(profile.dir) if row["not_before"] <= now and (back or row["next_at"] <= now)]
    if not waits:
        return 0
    from ..routes import options
    from .hub_client import HubClient, HubError
    box, made = _box(profile.dir), 0
    try:
        with HubClient(profile.url, profile.token, session=getattr(profile, "session_id", ""), state_dir=profile.dir,
                       **options(profile)) as hub:
            for goal_id in waits[:A_LOOK]:
                with alone(profile, 0) as nobody_else:
                    if not nobody_else:
                        return made         # a command is reporting at this moment
                    # READ AGAIN: that command may have just reported something newer.
                    row = next((one for one in _rows(profile.dir) if one["goal_id"] == goal_id), None)
                    went = None if row is None else _one(profile, box, hub, row, now)
                    if went is False:
                        return made
                    made += bool(went)
    except (HubError, OSError) as error:
        _wait(box, waits, now, stuck=str(getattr(error, "code", "") or "401") if getattr(error, "status", 0) == 401 else "")
    return made


def _one(profile: Any, box: Any, hub: Any, row: dict[str, Any], now: float) -> bool | None:
    """One look, and one try where it says so: True if the hub answered that, None where none was made, False where there was no answer."""
    from .hub_client import HubError, OpRefused
    from .intake import IntakeError, build
    from .operations import Backpressure, send
    me = str(getattr(profile, "participant_id", "") or "")
    entry = box.get(row["op_id"]) if row["op_id"] else None
    if entry is not None:
        with box._db() as db:
            leased = db.execute("SELECT 1 FROM ops WHERE op_id=? AND state='queued' AND lease_until>?", (row["op_id"], time.time())).fetchone()
        if leased:
            return None                     # somebody is sending it now
        if (ended := _ended(row, entry["state"], entry["answer"])) is not None:
            _let_go(profile, box, row, *ended)
            return None
        # NOT SENT AGAIN WITHOUT A LOOK, and whether a try may have arrived is kept.
        row["sent"] = int(bool(row["sent"] or entry["attempts"]))
        with box._db() as db:
            _withdraw(db, row["op_id"])
            db.execute("UPDATE kept_reports SET sent=? WHERE goal_id=? AND at=?", (row["sent"], row["goal_id"], row["at"]))
    try:
        goal = hub.goal(row["goal_id"])
    except OpRefused as refused:
        if refused.status in (401, 429):
            raise                           # about this participant or about now, and not about the goal
        _let_go(profile, box, row, REFUSED, refused.code)
        return None
    why = judged(row, goal, me) or (LATER if _later(box, row) else "")
    if why:
        _let_go(profile, box, row, "" if why == "there" else why, "", goal.get("revision"))
        return None
    seconds, least = waited(row["kept"], row["at"])
    if seconds > HELD_MAX:
        seconds, least = HELD_MAX, True     # the hub believes no more than that, and a report is not dropped for having waited longer
    held = {"held_s": seconds, **({"held_least": True} if least else {})} if seconds >= SAID_FROM else {}
    try:
        op = build(profile, row["kind"], {**row["body"], **held, "known_rejections": row["rejected"]})
    except IntakeError:
        _let_go(profile, box, row, REFUSED, "invalid")
        return None
    op["op_id"] = row["op_id"] or op["op_id"]
    # ITS ID FIRST: a listener that dies between the two finds no such entry in the outbox and looks again, under that id.
    if not _under(box, row, op["op_id"]):
        return None
    try:
        box.enqueue(op)
    except Backpressure:
        return False
    # COUNTED BEFORE IT GOES. Counted by what came of it, one that ended with its process was never counted, and its agent was told
    # «never sent» of a report that the session had. Taken off again below where it turns out that nothing left.
    before = row["sent"]
    _sent(box, row, 1)
    outcome = send(box, op["op_id"], hub, background=True)
    if (ended := _ended(row, outcome["state"], outcome)) is not None:
        (why, code), stands = ended, None
        if why:
            # ONE LOOK MORE, for the words: a cancel moves the revision too, and is refused as «another revision».
            with contextlib.suppress(HubError):
                goal = hub.goal(row["goal_id"])
                why, stands = judged(row, goal, me) or why, goal.get("revision")
        _let_go(profile, box, row, "" if why == "there" else why, code, stands)
        return True
    if not before and not (box.get(op["op_id"]) or {"attempts": 1})["attempts"]:
        _sent(box, row, 0)
    _wait(box, [row["goal_id"]], now, float(outcome.get("retry_after") or 0) if outcome.get("reason") == "deferred" else 0.0,
          "unauthorized" if outcome.get("status") == 401 else "")
    return False


def _sent(box: Any, row: dict[str, Any], may_be: int) -> None:
    with box._db() as db:
        db.execute("UPDATE kept_reports SET sent=? WHERE goal_id=? AND at=?", (may_be, row["goal_id"], row["at"]))
    row["sent"] = may_be


def _wait(box: Any, goals: list[str], now: float, asked: float = 0.0, stuck: str = "") -> None:
    with box._db() as db:
        for goal, at in db.execute("SELECT goal_id, at FROM kept_reports").fetchall():
            if goal in goals:
                db.execute("UPDATE kept_reports SET next_at=?, not_before=?, stuck=? WHERE goal_id=? AND at=?",
                           (now + min(PAUSE, max(3.0, (now - at) / 4)), now + asked if asked else 0, stuck, goal, at))


def _under(box: Any, row: dict[str, Any], op_id: str) -> bool:
    """Is this still the latest of its goal, and has nobody else taken it up? Its id, and room for a new entry under it."""
    with box._db() as db:
        mine = db.execute("UPDATE kept_reports SET op_id=? WHERE goal_id=? AND at=? AND op_id=?", (op_id, row["goal_id"], row["at"], row["op_id"])).rowcount == 1
        if mine:
            db.execute("DELETE FROM ops WHERE op_id=?", (op_id,))
        return mine


def _let_go(profile: Any, box: Any, row: dict[str, Any], why: str, code: str = "", stands: Any = None) -> None:
    """`why` "": the hub has it. THE AGENT'S LINE FIRST and the row after: a crash between the two says it twice at the worst."""
    if why:
        from .followup_notices import report_not_made
        report_not_made(profile, row, why, stands, code)
    with box._db() as db:
        if db.execute("DELETE FROM kept_reports WHERE goal_id=? AND at=?", (row["goal_id"], row["at"])).rowcount and row["op_id"]:
            db.execute("UPDATE ops SET told=1 WHERE op_id=?", (row["op_id"],))      # said by that line, and not once more
