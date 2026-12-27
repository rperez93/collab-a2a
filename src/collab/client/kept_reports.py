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

IT STAYS UNTIL THE HUB ANSWERS. It is sent through the outbox like any other, with that one's lifetime of five minutes; one that runs out
there with no answer is judged again and, where the hub has nothing of it, sent under a new id.
"""
from __future__ import annotations

import contextlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from ..held import SAID_FROM, length, stamp, waited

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
          " next_at REAL NOT NULL DEFAULT 0)")

#: Why a report was not made. The words for each are in `followup_notices`.
CHANGED, CANCELLED, VERIFIED, NOT_YOURS, SENT_BACK, LATER, REFUSED = (
    "changed", "cancelled", "verified", "not_yours", "sent_back", "later", "refused")


class Full(RuntimeError):
    """There is no room for one more."""


def _box(directory: Path | str) -> Any:
    from .operations import Outbox
    return Outbox(directory)


def keep(profile: Any, kind: str, body: dict[str, Any], *, op_id: str = "") -> None:
    """On disk, as the latest of its goal. `op_id`: it is in the outbox under that id, and waits here in case it runs out there.

    A LATER REPORT TAKES THE PLACE of an earlier one, but progress never that of a finished one: the evidence would be gone.
    `Full` where there are as many as are kept; NOT the oldest dropped, whose agent was told that it is kept."""
    assert kind in KINDS
    goal = str(body["goal_id"])
    rejected = _rejections(profile, goal, int(body["revision"]))
    with _box(profile.dir)._db() as db:
        db.execute(_TABLE)
        had = db.execute("SELECT kind FROM kept_reports WHERE goal_id=?", (goal,)).fetchone()
        if had is None and db.execute("SELECT COUNT(*) FROM kept_reports").fetchone()[0] >= MOST:
            raise Full(f"{MOST} reports are kept here already")
        if had is not None and had[0] == "goal.complete" and kind != "goal.complete":
            raise Full("the report that it is done is kept already, and goes first")
        db.execute("INSERT OR REPLACE INTO kept_reports (goal_id, kind, body, kept, at, op_id, rejected) VALUES (?,?,?,?,?,?,?)",
                   (goal, kind, json.dumps(body), json.dumps(stamp()), time.time(), op_id, rejected))


def drop(profile: Any, goal_id: str, by: str) -> None:
    """The hub has a later report of the kind `by` on it. Progress does not end one that says it is done: that one is still to be made."""
    box = _box(profile.dir)
    if box.path.exists():
        with box._db() as db:
            db.execute(_TABLE)
            db.execute("DELETE FROM kept_reports WHERE goal_id=? AND (kind=? OR ?='goal.complete')", (goal_id, by, by))


def _rows(directory: Path | str) -> list[dict[str, Any]]:
    """Read-only: `collab status` asks, and creates nothing."""
    path = Path(directory) / "operations.db"
    if not path.exists():
        return []
    with contextlib.closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='kept_reports'").fetchone():
            return []
        return [{**dict(r), "body": json.loads(r["body"]), "kept": json.loads(r["kept"])}
                for r in db.execute("SELECT * FROM kept_reports ORDER BY at")]


def waiting(directory: Path | str, goal_id: str) -> bool:
    """Does a report on this goal wait here? ITS LISTENER LETS NO SUCH GOAL GO: the hub would give work that is done to somebody else."""
    try:
        return any(row["goal_id"] == goal_id for row in _rows(directory))
    except (sqlite3.Error, OSError, ValueError):
        return True                         # not known: the goal stays where it is


def shown(directory: Path | str) -> list[dict[str, Any]]:
    """Those that wait, for `collab status` and the dashboard."""
    with contextlib.suppress(sqlite3.Error, OSError, ValueError):
        return [{"goal_id": row["goal_id"], "revision": row["body"].get("revision"), "done": row["kind"] == "goal.complete",
                 "stage": str(row["body"].get("stage") or ""), "waits_s": waited(row["kept"], row["at"])[0]} for row in _rows(directory)[:10]]
    return []


def line(row: dict[str, Any]) -> str:
    """«goal g_1 r2 is done – kept here for 12 min, not reported: its giver does not know yet»."""
    what = "is done" if row.get("done") else f"is «{row.get('stage')}»"
    return (f"goal {row['goal_id']} r{row['revision']} {what} – kept here for {length(row['waits_s'])}, not reported: its giver does not know "
            "yet. It is sent when the hub answers")


# --- when the hub is back ---------------------------------------------------------------

def _rejections(profile: Any, goal: str, revision: int) -> int:
    """How often reports on this revision were sent back, as far as this machine has heard. ONE MORE at the hub later is one that
    whoever typed this report did not know of. A count and not a time: two machines' clocks differ."""
    from ..protocol import KIND_OP
    from .followup_notices import BACK, _goal_op, _rejects
    from .inbox import Inbox
    try:
        inbox = Inbox(profile.dir)
        for env in reversed(inbox.before(inbox.last_seq() + 1, BACK, only=KIND_OP)):
            if _rejects(env) and _goal_op(env)[1] == goal and (env.body["op"].get("body") or {}).get("revision") == revision:
                said = env.body["outcome"].get("sent_back")
                return int(said["times"]) if isinstance(said, dict) and type(said.get("times")) is int else 1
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


def make(profile: Any, *, back: bool = False, now: float | None = None) -> int:
    """Put into the outbox what the hub is to have now, and let go what it is not; how many were put there. Blocking: a thread.

    ONE THAT THE HUB DOES NOT ANSWER ABOUT stays, and so do those behind it: they are not asked about in the same look."""
    now = time.time() if now is None else now
    box, made = _box(profile.dir), 0
    waits = []
    for row in _rows(profile.dir):
        entry = box.get(row["op_id"]) if row["op_id"] else None
        if entry is not None and entry["state"] == "queued":
            continue                        # the outbox has it
        if entry is not None and entry["state"] == "recorded":
            result = (entry["answer"].get("operation") or {}).get("result")
            _let_go(profile, box, row, NOT_YOURS if result == "late_evidence" else "", None)
        elif entry is not None and entry["state"] == "refused":
            _let_go(profile, box, row, REFUSED, None, str(entry["answer"].get("code") or ""))
        elif back or row["next_at"] <= now:
            waits.append(row)
    if not waits:
        return 0
    from ..routes import options
    from .hub_client import HubClient, HubError, OpRefused
    from .intake import IntakeError, build
    from .operations import Backpressure
    me = str(getattr(profile, "participant_id", "") or "")
    try:
        with HubClient(profile.url, profile.token, session=getattr(profile, "session_id", ""), state_dir=profile.dir,
                       **options(profile)) as hub:
            for row in waits[:A_LOOK]:
                try:
                    goal = hub.goal(row["goal_id"])
                except OpRefused as refused:
                    if refused.status in (401, 429):
                        raise               # about this participant or about now, and not about the goal
                    _let_go(profile, box, row, REFUSED, None, refused.code)
                    continue
                why = judged(row, goal, me) or (LATER if _later(box, row) else "")
                if why:
                    _let_go(profile, box, row, "" if why == "there" else why, goal.get("revision"))
                    continue
                seconds, least = waited(row["kept"], row["at"])
                held = {"held_s": seconds, **({"held_least": True} if least else {})} if seconds >= SAID_FROM else {}
                try:
                    op = build(profile, row["kind"], {**row["body"], **held})
                except IntakeError:
                    _let_go(profile, box, row, REFUSED, None, "invalid")
                    continue
                # ITS ID FIRST: a listener that dies between the two finds no such entry in the outbox and asks again, where the
                # other way about it would have sent a second one.
                if _under(box, row, op["op_id"]):
                    box.enqueue(op)
                    made += 1
    except Backpressure:
        pass                                # the row names an id that is not there: the next look asks again
    except (HubError, OSError):
        with box._db() as db:
            for row in waits:
                db.execute("UPDATE kept_reports SET next_at=? WHERE goal_id=? AND at=?",
                           (now + min(PAUSE, max(3.0, (now - row["at"]) / 4)), row["goal_id"], row["at"]))
    return made


def _under(box: Any, row: dict[str, Any], op_id: str) -> bool:
    """Is this still the latest of its goal? Its agent may have typed another while the hub was asked."""
    with box._db() as db:
        # THE ENTRY IT HAD ran out, and only this row's name of it kept that from being told as a request that was not run.
        db.execute("UPDATE ops SET told=1 WHERE op_id=?", (row["op_id"],))
        return db.execute("UPDATE kept_reports SET op_id=? WHERE goal_id=? AND at=?", (op_id, row["goal_id"], row["at"])).rowcount == 1


def _let_go(profile: Any, box: Any, row: dict[str, Any], why: str, stands: Any, code: str = "") -> None:
    """`why` "": the hub has it. THE AGENT'S LINE FIRST and the row after: a crash between the two says it twice at the worst."""
    if why:
        from .followup_notices import report_not_made
        report_not_made(profile, row, why, stands, code)
    with box._db() as db:
        db.execute("DELETE FROM kept_reports WHERE goal_id=? AND at=?", (row["goal_id"], row["at"]))
        if row["op_id"]:
            db.execute("UPDATE ops SET told=1 WHERE op_id=?", (row["op_id"],))      # said by that line, and not once more
