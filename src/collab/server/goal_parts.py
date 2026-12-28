"""A goal cut into parts by one operation, `goal.split` (R3.12 D).

An agent that holds more than one agent can do says how it is to be cut; collab records it, and thinks nothing up. Each
part is an ORDINARY GOAL, with a holder, checks and a verification of its own, that says which goal AND WHICH REVISION
of it it came from. One operation, so that all of them come into being or none does, and of two splits of one revision
one is made.

* THE REVISION IS THE POINT. The words of the parent change, and what was cut from the old ones may be wrong: every part
  that nobody has begun waits (`parent_moved`), until the parent is split again. One that is begun is not stopped. A
  revision that only gives the parent to somebody else changes no words, and moves no part.
* SPLIT AGAIN, by the same names: a part with the same words is kept, with its holder and whatever was done; one with
  other words is revised; one that is no longer named is cancelled; a new one is made. One that nobody holds is given
  to whom this split names; where somebody else holds it the split is refused. A verified part is never taken
  back: with other words under its name a new goal is made beside it.
* THE PARENT IS NOT DONE BY ITS PARTS. It is reported by its holder when none of them is open, and verified as a whole.
* ONE LEVEL. A part is not split.
"""
from __future__ import annotations

import json
import secrets
import sqlite3
from typing import Any

from .. import half_updated

half_updated.look(begun=True)                     # the first that a bare `collab` loads for a new session, before it starts a hub

from .operations import Refused  # noqa: E402

SCHEMA = """
CREATE TABLE IF NOT EXISTS goal_parts (
    goal_id         TEXT PRIMARY KEY,
    parent          TEXT NOT NULL,
    part            TEXT NOT NULL,
    parent_revision INTEGER NOT NULL
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS goal_parts_parent ON goal_parts(parent, goal_id);
CREATE TABLE IF NOT EXISTS goal_cut (
    goal_id TEXT NOT NULL,
    by_id   TEXT NOT NULL,
    PRIMARY KEY (goal_id, by_id)
) WITHOUT ROWID;
"""

#: What a part takes from what was sent, beside its dependencies.
WORDS = ("objective", "acceptance", "subagents")

#: Parts a goal may have had in all, those cancelled by a later split among them. Each split names 16 at the most.
MAX_PARTS = 64


def of(db: sqlite3.Connection, goal_id: str) -> sqlite3.Row | None:
    """The goal this one is a part of: `parent`, `part`, `parent_revision`; None for one that is no part."""
    return db.execute("SELECT parent, part, parent_revision FROM goal_parts WHERE goal_id=?", (goal_id,)).fetchone()


def moved(db: sqlite3.Connection, goal_id: str) -> list[dict[str, str]]:
    """What a part waits for because its parent has other words now than it was cut from; [] for none."""
    part = of(db, goal_id)
    if part is None:
        return []
    row = db.execute("SELECT revision, state FROM goals WHERE goal_id=?", (part["parent"],)).fetchone()
    return [] if row is None or int(row["revision"]) == int(part["parent_revision"]) else [
        {"goal": part["parent"], "why": "parent_moved", "state": row["state"]}]


def split(db: sqlite3.Connection) -> set[str]:
    """The goals with a part that is still open: what is left to do of them is with the parts' holders."""
    return {row["parent"] for row in db.execute("SELECT DISTINCT p.parent FROM goal_parts p JOIN goals g ON"
                                                " g.goal_id=p.goal_id WHERE g.state IN ('active','reported')")}


def cancel_all(db: sqlite3.Connection, goal_id: str, issuer_id: str, op_id: str, now: float) -> list[dict[str, Any]]:
    """The whole was cancelled, and its open parts with it: each as a split says it."""
    from . import goals
    said = []
    for one in still_open(db, goal_id):
        row = goals._row(db, one)
        said.append(_said(db, of(db, one)["part"], one, int(row["revision"]) + 1, "cancelled"))
        goals.cancel(db, row, issuer_id, op_id, now)
    return said


def cut_by(db: sqlite3.Connection, goal_id: str, who: str) -> bool:
    """Did `who` ever cut this goal into parts?"""
    return db.execute("SELECT 1 FROM goal_cut WHERE goal_id=? AND by_id=?", (goal_id, who)).fetchone() is not None


def needed(db: sqlite3.Connection, wholes: list[str]) -> set[str]:
    """Every goal that has to be done before these can be: their open parts, and what those depend on, all the way."""
    left, found = [p for whole in wholes for p in still_open(db, whole)], set()
    while left:
        one = left.pop()
        if one in found:
            continue
        found.add(one)
        row = db.execute("SELECT state, record FROM goals WHERE goal_id=?", (one,)).fetchone()
        if row is not None and row["state"] in ("active", "reported"):
            left += [*(json.loads(row["record"]).get("depends_on") or []), *still_open(db, one)]
    return found


def still_open(db: sqlite3.Connection, goal_id: str) -> list[str]:
    return [row["goal_id"] for row in db.execute(
        "SELECT p.goal_id FROM goal_parts p JOIN goals g ON g.goal_id=p.goal_id WHERE p.parent=? AND g.state IN"
        " ('active','reported') ORDER BY p.goal_id", (goal_id,))]


def follow(db: sqlite3.Connection, goal_id: str, was: int, now_at: int) -> None:
    """The parent was only given to somebody else: its parts were cut from the words it still has."""
    db.execute("UPDATE goal_parts SET parent_revision=? WHERE parent=? AND parent_revision=?", (now_at, goal_id, was))


def shown(db: sqlite3.Connection, goal_id: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]] | None]:
    """(what it is a part of, its own parts), as `goals.read` serves them. A cancelled part is over, and not shown."""
    part = of(db, goal_id)
    parts = [{"goal": r["goal_id"], "part": r["part"], "state": r["state"], "stage": r["stage"], "holder": r["assignee_id"]}
             for r in db.execute(
        "SELECT p.goal_id, p.part, g.state, g.stage, (SELECT a.assignee_id FROM goal_assignments a WHERE a.goal_id=p.goal_id"
        " AND a.state='active' ORDER BY a.generation DESC LIMIT 1) AS assignee_id FROM goal_parts p JOIN goals g ON"
        " g.goal_id=p.goal_id WHERE p.parent=? AND g.state!='cancelled' ORDER BY p.part, p.goal_id", (goal_id,))]
    # CHANGED BY A REQUEST OF ITS OWN since it was cut: its words are that request's, and no longer the cutter's.
    settled = part is not None and db.execute(
        "SELECT 1 FROM goals g JOIN intake_goals i ON i.goal_id=g.goal_id AND i.intake_id=json_extract(g.record, '$.intake.id')"
        " WHERE g.goal_id=?", (goal_id,)).fetchone() is not None
    return ({"goal": part["parent"], "part": part["part"], "revision": int(part["parent_revision"]), **({"settled": True} if settled else {})}
            if part is not None else None,
            parts or None)


def _may_split(db: sqlite3.Connection, row: sqlite3.Row, held: sqlite3.Row | None, issuer_id: str) -> None:
    """Its holder, who is to do it; or whoever handled the request that set it, who settled what it is. Not whoever
    changed its words since (`intake.set_by`)."""
    from .intake import set_by
    if held is not None and held["state"] == "active" and held["assignee_id"] == issuer_id:
        return
    if issuer_id and set_by(db, row["goal_id"]) == issuer_id:
        return
    raise Refused(403, "not_yours_to_split", f"{row['goal_id']} is split by its holder, or by whoever handled the request that set it")


def _ordered(parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The parts, each after those it waits for; refused if some wait for each other in a circle."""
    left, done, out = {p["part"]: p for p in parts}, set(), []
    while left:
        ready = [p for p in left.values() if all(a in done or a not in left for a in p.get("after") or [])]
        if not ready:
            raise Refused(409, "dependency_circle", f"the parts {', '.join(sorted(left))} wait for each other")
        for part in ready:
            done.add(part["part"])
            out.append(left.pop(part["part"]))
    return out


def apply(db: sqlite3.Connection, op: dict[str, Any], row: sqlite3.Row, issuer_id: str, now: float, *, may_change) -> dict[str, Any]:
    """`goal.split`, inside its commit."""
    from . import goals
    goal_id, current, record = row["goal_id"], int(row["revision"]), json.loads(row["record"])
    may_change(row)
    if row["state"] != "active":
        raise Refused(409, "not_open", f"{goal_id} is {row['state']}: there is nothing left to split")
    if op["expected_revision"] != current:
        # NOT KEPT ASIDE like an edit: parts cut from words that are gone are of no use to anybody.
        raise Refused(409, "stale_revision", f"{goal_id} is at revision {current}, not {op['expected_revision']}: read it, and split that")
    if of(db, goal_id) is not None:
        raise Refused(409, "part_of_another", f"{goal_id} is a part itself, and a part is not split")
    held = goals._assignment(db, goal_id)
    _may_split(db, row, held, issuer_id)
    parts = op["body"]["parts"]
    if len(parts) < 2 or len({p["part"] for p in parts}) != len(parts):
        raise Refused(400, "bad_parts", "a goal is split into two parts or more, each with a name of its own")
    for part in parts:
        if not part.get("acceptance"):
            raise Refused(400, "bad_parts", f"part {part['part']} has no check: nobody could say that it is done")
        if part.get("to"):
            goals._check_target(db, {"target": {"participant": part["to"]}})

    # WHAT IS THERE OF AN EARLIER SPLIT, by name: the newest goal under it that is not cancelled.
    before = {r["part"]: r for r in db.execute(
        "SELECT p.part, p.parent_revision, g.* FROM goal_parts p JOIN goals g ON g.goal_id=p.goal_id WHERE p.parent=?"
        " AND g.state!='cancelled' ORDER BY g.updated_at", (goal_id,))}
    # ANY OF THEM, NOT ALL: a verified part that this revision no longer names stays at the one it was cut from.
    if any(int(r["parent_revision"]) == current for r in before.values()):
        raise Refused(409, "already_split", f"{goal_id} is split at revision {current} already; it is split again when it has changed")
    had = db.execute("SELECT COUNT(*) FROM goal_parts WHERE parent=?", (goal_id,)).fetchone()[0]

    ids = {p["part"]: before[p["part"]]["goal_id"] for p in parts if p["part"] in before}
    said = []
    for part in _ordered(parts):
        words = {k: part[k] for k in WORDS if part.get(k)}
        if part.get("after"):
            # ITS OWN PARTS COME FIRST in this order, so each has its id by now.
            words["depends_on"] = [ids.get(a, a) for a in dict.fromkeys(part["after"])]
        old = before.pop(part["part"], None)
        # WHOM IT IS GIVEN TO is not passed over: a part that nobody holds goes to them, one that is held changes hands
        # only as every goal does (4.3), and saying nothing of it left both sides thinking that it was theirs.
        has = goals._assignment(db, old["goal_id"]) if old is not None else None
        holder = has["assignee_id"] if has is not None and has["state"] == "active" else ""
        gone = holder and db.execute("SELECT revoked FROM participants WHERE id=?", (holder,)).fetchone()
        given = bool(part.get("to")) and part["to"] != holder and old is not None and old["state"] != "verified"
        if given and gone and not gone["revoked"]:
            raise Refused(409, "not_released", f"part {part['part']} ({old['goal_id']}) is held by {holder}: it changes hands after they release it. "
                          "Split without `to` for it, or with its holder")
        if old is not None and not given and goals._words(json.loads(old["record"])) == words:
            db.execute("UPDATE goal_parts SET parent_revision=? WHERE goal_id=?", (current, old["goal_id"]))
            said.append(_said(db, part["part"], old["goal_id"], int(old["revision"]), "kept"))
            continue
        if old is not None and old["state"] != "verified":
            new = {k: v for k, v in json.loads(old["record"]).items() if k not in goals.CONTENT or k in ("target", "intake")}
            # ITS WORDS ARE THE CUTTER'S AGAIN: no longer those of a request that somebody changed this part by.
            new.pop("intake", None)
            new |= {**words, **({"intake": record["intake"]} if record.get("intake") else {}), "revision": int(old["revision"]) + 1, **({"target": {"participant": part["to"]}} if given else {})}
            goals._commit(db, old["goal_id"], new["revision"], "active", new, author_id=issuer_id, op_id=op["op_id"], now=now, reported_by="")
            # CUT TO OTHER WORDS while it waited to be verified: its report is kept and counts no longer, as by any change.
            back = goals.take_back(db, old, issuer_id, new["revision"], now)
            had_it = has["assignee_id"] if has is not None else ""
            if given:
                if holder:
                    db.execute("UPDATE goal_assignments SET state='ended', updated_at=? WHERE goal_id=? AND generation=?",
                               (now, old["goal_id"], has["generation"]))
                # AS A NEW REVISION, though its words be the same: a goal is typed once for each.
                since = goals._assign(db, old["goal_id"], part["to"], new["revision"], now + len(said) / 1e6)
            if had_it and goals.of_the_side(db, part["to"] if given else issuer_id, had_it):
                # AND WHAT STOOD AGAINST ITS HOLDER goes along, as by any change from its own side.
                goals.carry(db, old["goal_id"], int(old["revision"]), new["revision"], now, int(has["generation"]), since if given else None)
            db.execute("UPDATE goal_parts SET parent_revision=? WHERE goal_id=?", (current, old["goal_id"]))
            said.append(_said(db, part["part"], old["goal_id"], new["revision"], "given" if given else "changed") | ({"was": "reported"} if back else {}))
            continue
        if had >= MAX_PARTS:
            raise Refused(409, "too_many_parts", f"{goal_id} has had {MAX_PARTS} parts; set a new goal for what is left")
        had += 1
        made = ids[part["part"]] = "g_" + secrets.token_hex(4)
        target = {"target": {"participant": part["to"]}} if part.get("to") else {}
        fresh = {**words, **target, **({"intake": record["intake"]} if record.get("intake") else {}),
                 "goal_id": made, "issuer": issuer_id, "revision": 1}
        goals.create(db, made, fresh, issuer_id, op["op_id"], now)
        if part.get("to"):
            # IN THE ORDER THEY WERE NAMED: given at one moment, whose turn is first was decided by their ids.
            goals._assign(db, made, part["to"], 1, now + len(said) / 1e6)
        db.execute("INSERT INTO goal_parts (goal_id, parent, part, parent_revision) VALUES (?,?,?,?)", (made, goal_id, part["part"], current))
        said.append(_said(db, part["part"], made, 1, "made"))
    dropped = []
    for name, old in before.items():
        if old["state"] != "verified":
            goals.cancel(db, old, issuer_id, op["op_id"], now)
            dropped.append(old["goal_id"])
            said.append(_said(db, name, old["goal_id"], int(old["revision"]) + 1, "cancelled"))
    # AS IT NOW STANDS, when all of them have their words; refused then, nothing of the split is kept. None may wait for one
    # just dropped, or for nothing there is, nor in a circle for itself, for another part or for what waits for the whole.
    goals.exist(db, [d for one in said if one["did"] != "cancelled" for d in
                     json.loads(goals._row(db, one["goal_id"])["record"]).get("depends_on") or []])
    goals.no_circle(db, goal_id)
    left = goals.left_waiting(db, *dropped)
    db.execute("INSERT OR IGNORE INTO goal_cut (goal_id, by_id) VALUES (?,?)", (goal_id, issuer_id))
    for one in said:
        if one["did"] != "cancelled" and (waits := goals.waits_for(db, one["goal_id"])):
            one["waits_for"] = waits
        if one["did"] != "cancelled":
            one.update(goals.said_of_subagents(db, one["goal_id"]))
    # WHOSE THE WHOLE IS: whoever holds it is told, if it was somebody else who split it.
    return {"goal_id": goal_id, "revision": current, "result": "split", "parts": said, **({"left_waiting": left} if left else {}),
            **({"holder": held["assignee_id"]} if held is not None and held["state"] == "active" else {})}


def _said(db: sqlite3.Connection, name: str, goal_id: str, revision: int, did: str) -> dict[str, Any]:
    """One part in the operation's answer and event: ids and closed words, for the daemons that hand them over."""
    from . import goals
    held = goals._assignment(db, goal_id)
    return {"part": name, "goal_id": goal_id, "revision": revision, "did": did,
            "to": held["assignee_id"] if held is not None and held["state"] == "active" else ""}


__all__ = ["MAX_PARTS", "SCHEMA", "apply", "cut_by", "follow", "moved", "needed", "of", "shown", "split", "still_open"]
