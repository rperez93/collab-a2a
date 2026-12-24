"""Session memory (M5.1): a timeline derived from the event log, and summaries as a cache.

MEMORY IS A VIEW OVER WHAT THE HUB ALREADY KEEPS (plan 4.10), not a second
store of truth. The event log is never pruned, and an operation's event keeps
its operation and its outcome after the ledger row is gone, so every timeline
row can be rebuilt from its source event, and every summary from the timeline.

THE TIMELINE has one row per decision-bearing event, keyed by that event's
seq: a goal set, revised, cancelled, reported, verified, released, or kept
aside as a conflict or dispute; a progress stage that CHANGED (a repeated
«working» is not news) and every ending; a session pause or resume; a launch
or wake asked for, and its terminal state; an intake made ready or cancelled;
a task handed off, accepted, released, reported or verified. Classified by the
OUTCOME the hub recorded, not by the kind alone — a revise answered
`conflict` is not a revision, an `already_paused` is not a pause, a former
holder's `late_evidence` is not a report on the current assignment.

WHO MAY READ A ROW is not stored with it. The row keeps its source seq, and a
read joins the event's own audience columns and asks `Store._reader` — the
one predicate every feed uses — about THAT event, NOW: two-party events, the
operations a reader negotiated, a private room from the seq a member joined.
So removal from a room, a revoke, a recipient rewritten in the source
transaction (a kept-aside edit) all apply with nothing here to rewrite, and a
migration that one day re-addresses old events cannot leave a stale copy.

POINTERS AND SHORT FIELDS ONLY: ids, revisions, states, results, the goal's
COMMITTED objective and a task's title cut to 200 characters, a reason cut to
200. Never an intake's words, a question or an answer: an intake row carries
its id and state. A goal that came from an intake shows the goal's own
objective — session-visible through its own event — and nothing of the
request.

BOUNDS. `MAX_ROWS` per session; at it the builder STOPS and says how far its
record goes («record complete to seq N») — it never evicts, because an answer
that ends at N is honest and one that quietly lost its oldest decisions is
not. Summaries: capped, freely deletable, rebuilt byte-for-byte the same.

BUILT LAZILY AND INCREMENTALLY, in pages, off the store lock: a page is READ
under the lock (one indexed range select), classified outside it, and
WRITTEN in one short transaction that first checks the watermark has not
moved — so live delivery waits at most for one select or one insert batch,
and two readers building at once cannot both write a page. Figures in
tests/test_a_deleted_summary_is_rebuilt_the_same.py.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from typing import Any

from ..protocol import KIND_OP, KIND_SYSTEM, KIND_TASK
from .report_budget import ENDINGS, TRUE_ENDINGS

#: Timeline rows kept per session. At ~300 bytes a row (the plan's figure,
#: measured below for this schema) 50,000 rows are about 15 MB; a full goal
#: lifecycle makes about six, so this is some 8,000 goals — a runaway long
#: before it is a real session.
MAX_ROWS = 50_000

#: Events scanned per page. One page is one select under the lock and one
#: insert transaction; see the test for what each costs.
PAGE = 2000

#: Characters kept of any person-written field (objective, title, reason).
SHORT = 200

#: Summaries cached per session, and their total size. Deleting any of them
#: loses nothing.
MAX_SUMMARIES = 200
MAX_SUMMARY_BYTES = 2 * 1024 * 1024

SCHEMA = """
CREATE TABLE IF NOT EXISTS timeline (
    seq      INTEGER PRIMARY KEY,
    at       TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    kind     TEXT NOT NULL,
    subject  TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0,
    detail   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS timeline_subject ON timeline(subject, seq);
CREATE TABLE IF NOT EXISTS memory_state (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    built_to  INTEGER NOT NULL,
    full_at   INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS memory_summaries (
    viewer_id TEXT NOT NULL,
    scope     TEXT NOT NULL,
    up_to_seq INTEGER NOT NULL,
    sources   TEXT NOT NULL,
    body      TEXT NOT NULL,
    built_at  REAL NOT NULL,
    PRIMARY KEY (viewer_id, scope, up_to_seq)
);
"""

#: The task actions that move responsibility or settle work.
TASK_ACTIONS = frozenset({"handoff", "accept", "release", "report", "verify"})

#: Per operation kind, the outcome results that are decisions. A kind absent
#: here makes no row; a result absent from its set makes none either.
DECISIONS: dict[str, frozenset[str]] = {
    "goal.set": frozenset({"committed"}),
    "goal.revise": frozenset({"committed", "conflict", "dispute"}),
    "goal.cancel": frozenset({"cancelled"}),
    "goal.split": frozenset({"split"}),
    "goal.complete": frozenset({"reported"}),
    "goal.verify": frozenset({"verified", "rejected"}),
    "goal.release": frozenset({"released"}),
    "goal.progress": frozenset({"noted", "reconciled"}),
    "dispute.open": frozenset({"opened"}),
    "decision.record": frozenset({"decided"}),
    "decision.reopen": frozenset({"reopened"}),
    "assignments.pause": frozenset({"paused"}),
    "assignments.resume": frozenset({"resumed"}),
    "intake.ready": frozenset({"ready"}),
    "intake.cancel": frozenset({"cancelled"}),
}

#: Requests and statuses: recorded before outcomes carried a result, so an
#: event from an older log has none and is still a row.
REQUESTS = frozenset({"launch.request", "wake.request"})
STATUSES = frozenset({"launch.status", "wake.status"})


def _short(value: Any) -> str:
    return str(value or "")[:SHORT]


def _state(db: sqlite3.Connection) -> tuple[int, int]:
    row = db.execute("SELECT built_to, full_at FROM memory_state WHERE singleton=1").fetchone()
    return (int(row[0]), int(row[1])) if row else (0, 0)


def classify(kind: str, payload: dict[str, Any], sender_id: str,
             recipient_id: str | None) -> dict[str, Any] | None:
    """The timeline row one event makes, without its seq — or None.

    Pure: the same event always makes the same row, which is what lets a
    deleted timeline be rebuilt the same."""
    body = payload.get("body") or {}
    at = str(payload.get("ts") or "")
    if kind == KIND_TASK:
        action = body.get("action")
        # The two-party notices a handoff also sends are copies of the room
        # event, addressed to one participant: the room event is the record.
        if action not in TASK_ACTIONS or recipient_id:
            return None
        detail = {"action": action, "title": _short(body.get("title")),
                  "state": body.get("state", ""), "owner": body.get("owner") or "",
                  "to": body.get("handoff_to_id", ""), "result": body.get("result", "")}
        return {"at": at, "actor_id": sender_id, "kind": f"task.{action}",
                "subject": str(body.get("id", "")), "revision": 0, "detail": detail}
    if kind == KIND_SYSTEM:
        # THE HUB'S OWN WORD, never a client's (the hub refuses the kind): a
        # thread's dispute that ended undecided, or it would only be open.
        if body.get("event") != "dispute-expired":
            return None
        return {"at": at, "actor_id": "collab", "kind": "dispute.expired",
                "subject": str(body.get("dispute", "")), "revision": 0,
                "detail": {"result": "expired", "dispute_revision": int(body.get("revision") or 0),
                           "opened_by": str(body.get("opened_by", "")),
                           "decision_stands": bool(body.get("decision_stands"))}}
    if kind != KIND_OP:
        return None
    op = body.get("op") or {}
    op_kind, op_body = op.get("kind", ""), op.get("body") or {}
    outcome = body.get("outcome") or {}
    result = outcome.get("result", "")
    detail: dict[str, Any] = {"result": result} if result else {}
    if outcome.get("notice"):
        # THE LAST EVENT BEFORE A SUBJECT WENT QUIET: always a row, whatever
        # its stage, so an answer can say the record of it is partial.
        detail["notice"] = outcome["notice"]
    if op_kind in REQUESTS:
        target = op.get("target") or {}
        detail.update({"target": target.get("participant") or target.get("machine") or "",
                       "goal": op_body.get("goal_id", ""),
                       "reason": _short(op_body.get("reason"))})
        return {"at": at, "actor_id": sender_id, "kind": op_kind, "subject": op.get("op_id", ""),
                "revision": 0, "detail": detail}
    if op_kind in STATUSES:
        state = op_body.get("state", "")
        if state not in ENDINGS.get(op_kind, ()) and "notice" not in detail:
            return None
        detail.update({"state": state, "class": op_body.get("class", "")})
        # Nobody's id: the hub's own word, of a launch that ended unheard (`remote_launch.expire`).
        return {"at": at, "actor_id": sender_id or "collab", "kind": op_kind,
                "subject": str(op_body.get("of", "")), "revision": 0, "detail": detail}
    if result not in DECISIONS.get(op_kind, ()):
        return None
    if op_kind.startswith("intake."):
        # AN INTAKE ROW IS ITS ID AND ITS STATE. Its words, questions,
        # answers and even its brief stay in the intake, which only its two
        # parties read; the goal it becomes says the objective on its own.
        return {"at": at, "actor_id": sender_id, "kind": op_kind,
                "subject": str(outcome.get("intake_id") or (op.get("intake") or {}).get("id", "")),
                "revision": int(outcome.get("revision") or 0), "detail": detail}
    if op_kind.startswith("assignments."):
        detail.update({"reason": _short(op_body.get("reason")),
                       "policy_revision": outcome.get("policy_revision", 0)})
        return {"at": at, "actor_id": sender_id, "kind": op_kind, "subject": "session",
                "revision": 0, "detail": detail}
    goal_id = str(outcome.get("goal_id") or op_body.get("goal_id") or "")
    if op_kind == "dispute.open":
        # The words are the OPENER's, who may be a party: the row says who.
        return {"at": at, "actor_id": sender_id, "kind": op_kind,
                "subject": str(outcome.get("dispute", "")), "revision": 0,
                "detail": {**detail, "opened_by": sender_id, "question": _short(op_body.get("question")),
                           "options": [_short(o) for o in op_body.get("options") or []][:4],
                           "parties": list(outcome.get("parties") or [])[:16],
                           "thread": _short(op_body.get("thread"))}}
    if op_kind.startswith("decision."):
        # UNDER ITS GOAL (or, over a thread, its dispute), so the goal's history cites the decision and its
        # reopening (acceptance scenario 13). The row's revision is a GOAL's
        # everywhere else, so the dispute's goes in the detail.
        detail.update({"dispute": str(op_body.get("dispute", "")),
                       "dispute_revision": int(outcome.get("revision") or 0),
                       "evidence": [e.get("id", "") for e in op_body.get("evidence") or []][:16]})
        if op_kind == "decision.record":
            detail["chosen"] = _short(op_body.get("chosen"))
            detail["dissent"] = list(op_body.get("dissent") or [])[:16]
        reason = op_body.get("rationale") or op_body.get("reason")
        detail["reason"] = _short(reason)
        return {"at": at, "actor_id": sender_id, "kind": op_kind,
                "subject": goal_id or detail["dispute"],
                "revision": 0, "detail": detail}
    if op_kind in ("goal.set", "goal.revise"):
        if "objective" in op_body:
            detail["objective"] = _short(op_body["objective"])
        if op.get("target"):
            detail["target"] = (op.get("target") or {}).get("participant", "")
        if op.get("intake"):
            detail["intake"] = (op.get("intake") or {}).get("id", "")
        if op_body.get("reason"):
            detail["reason"] = _short(op_body["reason"])
        if outcome.get("proposal_id"):
            detail["proposal"] = outcome["proposal_id"]
        detail.update({k: outcome[k] for k in ("was", "checks_changed", "by_holder") if outcome.get(k)})
    elif op_kind == "goal.progress":
        detail["stage"] = op_body.get("stage", "")
        if op_body.get("note"):
            detail["note"] = _short(op_body["note"])
    elif op_kind == "goal.split":
        detail["parts"] = [{k: str(p.get(k) or "")[:64] for k in ("part", "goal_id", "did")}
                           for p in outcome.get("parts") or [] if isinstance(p, dict)][:32]
    elif op_kind in ("goal.cancel", "goal.release"):
        if op_body.get("reason"):
            detail["reason"] = _short(op_body["reason"])
    elif op_kind == "goal.verify":
        if isinstance(outcome.get("checks_by"), dict):
            # Whose checks it was verified by, where somebody had changed them: its holder may have.
            by = outcome["checks_by"]
            detail["checks_by"] = {"by": str(by.get("by") or ""), "revision": int(by.get("revision") or 0),
                                   "side": [str(s)[:16] for s in by.get("side") or []][:3]}
        if op_body.get("note"):
            detail["note"] = _short(op_body["note"])
    elif op_kind == "goal.complete":
        detail["evidence"] = [e.get("id", "") for e in op_body.get("evidence") or []][:16]
    return {"at": at, "actor_id": sender_id, "kind": op_kind, "subject": goal_id,
            "revision": int(outcome.get("revision") or op_body.get("revision") or 0),
            "detail": detail}


def catch_up(store, *, pages: int | None = None) -> dict[str, int]:
    """Extend the timeline to the committed log, a page at a time.

    Returns {built_to, full_at, committed}. Safe to call from any number of
    readers at once: each page is written only if the watermark it was read
    from is still the watermark."""
    done = 0
    while pages is None or done < pages:
        with store._lock:
            built_to, full_at = _state(store._db)
            top = int(store._db.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0])
            if full_at or built_to >= top:
                return {"built_to": built_to, "full_at": full_at, "committed": top}
            rows = store._db.execute(
                "SELECT seq, kind, sender_id, recipient_id, payload FROM events"
                " WHERE seq > ? AND seq <= ? AND kind IN (?, ?, ?) ORDER BY seq LIMIT ?",
                (built_to, top, KIND_OP, KIND_TASK, KIND_SYSTEM, PAGE)).fetchall()
        # OFF THE LOCK: parsing and classifying is the expensive part.
        reach = int(rows[-1]["seq"]) if len(rows) == PAGE else top
        made = []
        for r in rows:
            try:
                payload = json.loads(r["payload"] or "{}")
            except ValueError:
                continue
            row = classify(r["kind"], payload, r["sender_id"] or "", r["recipient_id"])
            if row is not None:
                made.append((int(r["seq"]), row))
        try:
            _write_page(store, built_to, reach, made)
        except sqlite3.IntegrityError as exc:
            # A FILE THAT DOES NOT HOLD THE SESSION is read as far as its
            # timeline goes (H6.1). The page cannot be written there, and a
            # refused catch-up made every read of a goal, the timeline or a
            # summary a 503 on a frozen host (review R7H-6, run) – the reads
            # a handover most needs. The answer below says how far it reaches.
            from . import authority
            if not authority.refused(exc):
                raise
            break
        done += 1
    with store._lock:
        built_to, full_at = _state(store._db)
        top = int(store._db.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0])
    return {"built_to": built_to, "full_at": full_at, "committed": top}


def _write_page(store, read_from: int, reach: int, made: list[tuple[int, dict[str, Any]]]) -> None:
    with store._lock:
        db = store._db
        db.execute("BEGIN IMMEDIATE")
        try:
            built_to, full_at = _state(db)
            if built_to != read_from or full_at:
                db.rollback()       # somebody else built this page first
                return
            count = int(db.execute("SELECT COUNT(*) FROM timeline").fetchone()[0])
            last_stage: dict[str, str] = {}
            stopped: int | None = None
            for seq, row in made:
                if row["kind"] == "goal.progress":
                    # A STAGE THAT DID NOT CHANGE IS NOT NEWS — unless it ends
                    # the work, settles a cancel, or carries the quiet notice.
                    key = f"{row['subject']}:{row['revision']}"
                    if key not in last_stage:
                        prior = db.execute(
                            "SELECT detail FROM timeline WHERE subject=? AND revision=? AND"
                            " kind='goal.progress' ORDER BY seq DESC LIMIT 1",
                            (row["subject"], row["revision"])).fetchone()
                        last_stage[key] = json.loads(prior[0]).get("stage", "") if prior else ""
                    stage = row["detail"].get("stage", "")
                    # `blocked` is always WRITTEN to the log, but a repeated
                    # «blocked» is no more news in the timeline than a
                    # repeated «working»: only the true endings always are.
                    plain = (stage not in TRUE_ENDINGS["goal.progress"]
                             and "notice" not in row["detail"]
                             and row["detail"].get("result") != "reconciled")
                    if plain and stage == last_stage[key]:
                        continue
                    last_stage[key] = stage
                if count >= MAX_ROWS:
                    # FULL: stop, and say where the record ends. Never evict.
                    stopped = seq - 1
                    break
                db.execute("INSERT OR IGNORE INTO timeline (seq, at, actor_id, kind, subject,"
                           " revision, detail) VALUES (?,?,?,?,?,?,?)",
                           (seq, row["at"], row["actor_id"], row["kind"], row["subject"],
                            row["revision"], json.dumps(row["detail"], sort_keys=True,
                                                        separators=(",", ":"))))
                count += 1
            db.execute("INSERT INTO memory_state (singleton, built_to, full_at) VALUES (1,?,?)"
                       " ON CONFLICT(singleton) DO UPDATE SET built_to=excluded.built_to,"
                       " full_at=excluded.full_at",
                       (reach if stopped is None else stopped, 0 if stopped is None else 1))
            db.commit()
        except BaseException:
            db.rollback()
            raise


def timeline(store, viewer: str, *, after: int = 0, limit: int = 200) -> dict[str, Any]:
    """One page of the timeline this viewer may read NOW.

    `cursor` is the last row READ, not the last returned — filtering is in
    Python on purpose, as `Store.ops_page` does, so a page of other people's
    rows does not look like the end."""
    state = catch_up(store)
    with store._lock:
        rows = store._db.execute(
            "SELECT t.*, e.kind AS e_kind, e.room AS e_room, e.recipient_id, e.sender_id"
            " FROM timeline t JOIN events e ON e.seq = t.seq WHERE t.seq > ? AND t.seq <= ?"
            " ORDER BY t.seq LIMIT ?", (after, state["built_to"], limit)).fetchall()
    may = store._reader(viewer)
    out = []
    for r in rows:
        if may({"seq": r["seq"], "kind": r["e_kind"], "room": r["e_room"],
                "recipient_id": r["recipient_id"], "sender_id": r["sender_id"]}):
            out.append({"seq": r["seq"], "at": r["at"], "actor": r["actor_id"], "kind": r["kind"],
                        "subject": r["subject"], "revision": r["revision"],
                        "detail": json.loads(r["detail"])})
    cursor = int(rows[-1]["seq"]) if rows else max(after, state["built_to"])
    return {"rows": out, "cursor": cursor, "complete_to_seq": state["built_to"],
            "full": bool(state["full_at"]), "committed_seq": state["committed"]}


#: Rows read per locked select when a summary or a count walks the timeline:
#: the lock is released between chunks, so live delivery waits for one chunk
#: at most (review H6: one select of 50,000 rows held it 98–115 ms).
CHUNK = 2000

#: The rendered summary's ceiling. A summary is for reading: past this it
#: shows the NEWEST rows and says that earlier ones are paged by the timeline
#: route, instead of returning 7.7 MB (review H6) that no cache could keep.
SUMMARY_BODY = 64 * 1024


def _visible_rows(store, viewer: str, scope: str, up_to: int, *, after: int = 0,
                  newest_bytes: int | None = None) -> tuple[list[dict[str, Any]], bool]:
    """The rows `viewer` may read now, in seq order, between `after` and
    `up_to` — and whether earlier ones were left out. Read in CHUNKS under
    the lock, never all at once; with `newest_bytes`, walked from the newest
    back and stopped once their rendered size would pass it."""
    subject = scope.split(":", 1)[1] if scope.startswith("goal:") else None
    may = store._reader(viewer)
    kept: list[dict[str, Any]] = []
    size, cut = 0, False
    newest_first = newest_bytes is not None
    lo, hi = after, up_to
    while True:
        bound = ("t.seq > ? AND t.seq <= ?", (lo, hi))
        with store._lock:
            rows = store._db.execute(
                "SELECT t.*, e.kind AS e_kind, e.room AS e_room, e.recipient_id, e.sender_id"
                " FROM timeline t JOIN events e ON e.seq = t.seq WHERE " + bound[0]
                + (" AND t.subject = ?" if subject else "")
                + (" ORDER BY t.seq DESC" if newest_first else " ORDER BY t.seq") + " LIMIT ?",
                (*bound[1], *((subject,) if subject else ()), CHUNK)).fetchall()
        for r in rows:
            if not may({"seq": r["seq"], "kind": r["e_kind"], "room": r["e_room"],
                        "recipient_id": r["recipient_id"], "sender_id": r["sender_id"]}):
                continue
            if newest_first:
                size += len(r["detail"]) + len(r["kind"]) + len(r["subject"]) + 64
                if size > newest_bytes:
                    cut = True
                    break
            kept.append(dict(r))
        if cut or len(rows) < CHUNK:
            break
        if newest_first:
            hi = int(rows[-1]["seq"]) - 1
        else:
            lo = int(rows[-1]["seq"])
    if newest_first:
        kept.reverse()
    return kept, cut


def render(rows: list[dict[str, Any]], up_to: int, *, earlier_left_out: bool = False) -> str:
    """The summary text: deterministic in its input. Ids, not names (a name
    can change; the consumer maps ids to today's names); UTC times from the
    source events (their own `ts`); detail as sorted JSON. No clock is read
    here."""
    lines = [f"record complete to seq {up_to}"]
    if earlier_left_out and rows:
        lines.append(f"earlier rows, before seq {rows[0]['seq']}, are left out of this "
                     "summary; the timeline route pages them")
    for r in rows:
        when = r["at"]
        rev = f" r{r['revision']}" if r["revision"] else ""
        lines.append(f"{when} {r['actor_id']} {r['kind']} {r['subject']}{rev} "
                     f"{r['detail']} [seq {r['seq']}]")
    return "\n".join(lines) + "\n"


def summary(store, viewer: str, scope: str = "session") -> dict[str, Any]:
    """The summary of `scope` ("session" or "goal:<id>") for this viewer.

    CACHED PER VIEWER, and re-checked before it is served: the cache entry
    lists its source seqs, and if this viewer may no longer read any of them
    (removed from a room, say) the entry is discarded and rebuilt from what
    they may read now. Two viewers never share an entry: the same audience
    key today can be different access tomorrow."""
    state = catch_up(store)
    up_to = state["built_to"]
    with store._lock:
        cached = store._db.execute(
            "SELECT sources, body FROM memory_summaries WHERE viewer_id=? AND scope=? AND"
            " up_to_seq=?", (viewer, scope, up_to)).fetchone()
    rows, cut = _visible_rows(store, viewer, scope, up_to, newest_bytes=SUMMARY_BODY)
    sources = [int(r["seq"]) for r in rows]
    if cached is not None and json.loads(cached["sources"]) == sources:
        return {"scope": scope, "complete_to_seq": up_to, "body": cached["body"], "cached": True,
                "earlier_left_out": cut}
    for r in rows:
        r["detail"] = json.loads(r["detail"]) if isinstance(r["detail"], str) else r["detail"]
    body = render(rows, up_to, earlier_left_out=cut)
    with store._lock:
        db = store._db
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute("INSERT OR REPLACE INTO memory_summaries (viewer_id, scope, up_to_seq,"
                       " sources, body, built_at) VALUES (?,?,?,?,?,?)",
                       (viewer, scope, up_to, json.dumps(sources), body, time.time()))
            _trim_summaries(db)
            db.commit()
        except sqlite3.IntegrityError as exc:
            db.rollback()
            # THE CACHE is not kept on a file that may not be written (H6.1);
            # the summary itself was just built and is returned all the same.
            # A summary is a cache by definition – «deleted at any time,
            # rebuilt identically» – so nothing is owed here but the answer.
            from . import authority
            if not authority.refused(exc):
                raise
        except BaseException:
            db.rollback()
            raise
    return {"scope": scope, "complete_to_seq": up_to, "body": body, "cached": False,
            "earlier_left_out": cut}


#: A participant id as the store mints it (`new_participant_id`).
_PARTICIPANT = re.compile(r"\bp_[0-9a-f]{12}\b")


def named(store, body: str) -> tuple[str, dict[str, str]]:
    """`body` with participant ids replaced by today's names, and the map.

    AT SERVE TIME, NEVER STORED: the cached body keeps ids, so a rename
    neither invalidates it nor makes a rebuild differ. A name is text its
    participant chose, so it is cleaned for the terminal (`protocol.scrub`)
    before it is shown. Only ids that appear in `body` are mapped — and
    `body` holds only rows this reader may read — so the map tells nobody of
    a participant they had not already seen."""
    from ..protocol import scrub
    names: dict[str, str] = {}
    for pid in sorted(set(_PARTICIPANT.findall(body))):
        person = store.participant_by_id(pid)
        if person is not None:
            names[pid] = scrub(person.name)[:64] or pid
    return _PARTICIPANT.sub(lambda m: names.get(m.group(0), m.group(0)), body), names


#: What `scope=since:<seq>` counts, by timeline row kind and result.
COUNTED = {
    "goal.revise": "goals revised", "goal.complete": "goals reported",
    "goal.verify": "goals verified or rejected", "goal.cancel": "goals cancelled",
    "goal.release": "goals released", "task.report": "tasks reported",
    "task.verify": "tasks verified or rejected", "task.handoff": "tasks handed off",
    "assignments.pause": "pauses", "decision.record": "decisions",
    "decision.reopen": "decisions reopened", "dispute.open": "disputes opened",
    "dispute.expired": "disputes expired",
}


def since(store, viewer: str, after: int) -> dict[str, Any]:
    """COUNTS of what happened after seq `after`, over the rows this reader may
    read NOW — for «since you left». The caller keeps `after` (the visit mark
    lives on the user's own machine, never here) and must not ask beyond the
    record: `ValueError` for a negative seq or one past the committed head."""
    state = catch_up(store)
    if after < 0 or after > state["committed"]:
        raise ValueError(f"since is a seq from 0 to {state['committed']}")
    rows, _ = _visible_rows(store, viewer, "session", state["built_to"], after=after)
    counts: dict[str, int] = {}
    for r in rows:
        detail = json.loads(r["detail"]) if isinstance(r["detail"], str) else r["detail"]
        label = COUNTED.get(r["kind"])
        if r["kind"] == "goal.revise" and detail.get("result") in ("conflict", "dispute"):
            label = "edits kept aside"
        elif r["kind"] == "goal.progress" and detail.get("stage") == "blocked":
            label = "blocked"
        elif r["kind"] in ("launch.status", "wake.status") and detail.get("state") == "failed":
            label = "launches or wakes failed"
        if label:
            counts[label] = counts.get(label, 0) + 1
    return {"scope": f"since:{after}", "since": after, "complete_to_seq": state["built_to"],
            "full": bool(state["full_at"]), "counts": dict(sorted(counts.items()))}


def _trim_summaries(db: sqlite3.Connection) -> None:
    """Oldest first, past either cap. Nothing is lost: each is rebuilt on demand."""
    extra = int(db.execute("SELECT COUNT(*) FROM memory_summaries").fetchone()[0]) - MAX_SUMMARIES
    if extra > 0:
        db.execute("DELETE FROM memory_summaries WHERE rowid IN (SELECT rowid FROM"
                   " memory_summaries ORDER BY built_at LIMIT ?)", (extra,))
    while int(db.execute("SELECT COALESCE(SUM(LENGTH(body) + LENGTH(sources)), 0) FROM"
                         " memory_summaries").fetchone()[0]) > MAX_SUMMARY_BYTES:
        db.execute("DELETE FROM memory_summaries WHERE rowid = (SELECT rowid FROM"
                   " memory_summaries ORDER BY built_at LIMIT 1)")

