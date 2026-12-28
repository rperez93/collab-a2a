"""What `collab dashboard --json` says beside the roster (D4.8), and the same object for a panel's script (`of_viewer`).

    {"version": 1, "tasks": {"rows": [{id, title, owner, owner_id, state, room}], "more"},
     "goal": {id, revision, objective, state} | null,
     "messages": {"rows": [{seq, at, sender, sender_id, to, room, thread, direct, text}], "more"}}

THESE THREE ARE WORDS, of this participant's own record: a title, a goal's objective and the last `MESSAGES` messages
that the dashboard may draw (`panels.private_to_others`), cut to what it draws of them. READ AND NOT MARKED AS READ. A
script that reads this holds the words of others, under `untrusted`.

    {"reviews": {"assignments": [{subject, reviewer, coverage, counts}], "more"},
     "issues": {"rows": [{issue, subject_kind, subject, condition, state}], "more"},
     "disputes": {"rows": [{id, revision, yours, about, goal, tie_breaker, parties}], "yours": [id]},
     "remote_requests": {"waiting": [{id, sender_id, kind, expires_at}], "more"},
     "held_goals": {"uncertain": [{goal_id, revision}], "unsupported": […], "held": […], "waiting": […]}}

Each part also has `available`. WHERE IT IS FALSE THE PART HAS NO ROWS AT ALL,
only `error`: a script that counts issues must fail on a hub that did not
answer, and not read «none». An answer of the wrong shape is no answer either.

IDS, KINDS AND STATES. The question of a dispute, the words of a goal and what a
remote sender wrote stay out; each has a command that shows it to the person who
may read it. What is here is a peer's or the hub's to choose all the same, so it
is under the output's `untrusted`.

THE FIRST THREE ASK THE HUB, which nothing else in that command does: who
reviews whom and who decides a dispute is known only there. At most
`DEADLINE` seconds for each of two reads, and one where the first had no answer.
The last two are this machine's own files. Opening the remote requests lets
those that are overdue expire, as `collab remote pending` does.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Iterable

#: For the host's check and the read together. A person or a script waits for
#: this command, where the dashboard's poll waits on a thread (15 s).
DEADLINE = 5.0

#: Remote requests listed. Beyond it `more` counts them.
OFFERS = 64


#: Of the object's shape. Keys may be added under one number; a key that changes its meaning moves it.
VERSION = 1
#: Messages, and how much of each: a panel of a few rows shows no more. Tasks as many as a board has.
MESSAGES, SAID, TASKS, WORDS = 50, 500, 200, 500


def _rows(answer: Any, name: str, key: str, fields: Iterable[str]) -> list[dict[str, Any]]:
    found = answer.get(name) if isinstance(answer, dict) else None
    if not isinstance(found, list) or not all(isinstance(r, dict) and isinstance(r.get(key), str) for r in found):
        raise ValueError(f"the hub's list of {name} is malformed")
    return [{k: r.get(k) for k in fields} for r in found]


def _review(answer: Any) -> dict[str, dict[str, Any]]:
    more = answer.get("more") if isinstance(answer, dict) and isinstance(answer.get("more"), dict) else {}
    return {"reviews": {"available": True, "more": more.get("assignments") is True, "assignments": _rows(
                answer, "assignments", "subject", ("subject", "reviewer", "coverage", "counts"))},
            "issues": {"available": True, "more": more.get("issues") is True, "rows": _rows(
                answer, "issues", "subject", ("issue", "subject_kind", "subject", "condition", "state"))}}


def _disputes(answer: Any) -> dict[str, dict[str, Any]]:
    rows = _rows(answer, "disputes", "id", ("id", "revision", "yours", "about", "goal", "tie_breaker", "parties"))
    for row in rows:
        row["yours"] = row["yours"] is True
        row["goal"] = row["goal"].get("id") if isinstance(row["goal"], dict) else None      # its id, not its words
    return {"disputes": {"available": True, "rows": rows, "yours": [r["id"] for r in rows if r["yours"]]}}


def _missing(why: object, *names: str) -> dict[str, dict[str, Any]]:
    return {name: {"available": False, "error": str(why)[:200]} for name in names}


def _from_hub(profile: Any) -> dict[str, dict[str, Any]]:
    from ..protocol import EXT_PREFIX
    from .light_http import LightError, get_json
    if not getattr(profile, "url", "") or not getattr(profile, "token", ""):
        return _missing("this profile has no hub to ask", "reviews", "issues", "disputes")
    out: dict[str, dict[str, Any]] = {}
    checked, silent = False, ""
    parts: tuple[tuple[str, int, Callable[[Any], dict[str, dict[str, Any]]], tuple[str, ...]], ...] = (
        ("/review", 512 * 1024, _review, ("reviews", "issues")),
        ("/disputes", 1024 * 1024, _disputes, ("disputes",)))
    for path, maximum, read, names in parts:
        if silent:
            # NOT ASKED AGAIN: it was refused as this session's host, or it is
            # not answering, and the token must not go to it unchecked.
            out |= _missing(silent, *names)
            continue
        try:
            out |= read(get_json(profile, EXT_PREFIX + path, maximum=maximum, deadline=DEADLINE, checked=checked))
            checked = True
        except LightError as exc:
            # A STATUS is only ever the answer to the read itself, which the
            # host's check went before.
            checked = bool(exc.status)          # 0 where there was none
            silent = "" if checked else str(exc)
            out |= _missing("this hub has no such list" if exc.status == 404 else exc, *names)
        except ValueError as exc:
            checked = True
            out |= _missing(exc, *names)
    return out


def _readable(profile: Any) -> None:
    """Raises where there is a store of held goals and it will not be read:
    `figures` answers that with empty lists, as for no store."""
    import sqlite3
    from contextlib import closing
    from pathlib import Path
    from ..atomic import to_read
    path = Path(profile.dir) / "goal-deliveries.db"
    if path.exists():
        with closing(sqlite3.connect(to_read(path), uri=True, timeout=2)) as db:
            db.execute("SELECT state FROM goals LIMIT 1").fetchone()


def _text(value: Any, limit: int) -> str:
    return value[:limit] if isinstance(value, str) else ""


def work(snapshot: Any, events: Iterable[Any], me_id: str, me_name: str) -> dict[str, Any]:
    """The tasks, the goal and the last messages, from what this machine holds. `events`: the newest last."""
    from .panels import Context, visible
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    tasks = [t for t in snapshot.get("tasks") or [] if isinstance(t, dict) and isinstance(t.get("id"), str)]
    goal = snapshot.get("goal")
    chats = [e for e in visible(Context(snapshot=snapshot, events=list(events), me_id=me_id, me_name=me_name, now=0.0))
             if e.kind == "chat"]
    return {
        "version": VERSION,
        "tasks": {"available": True, "more": len(tasks) > TASKS or bool(snapshot.get("tasks_more")), "rows": [
            {"id": t["id"], "title": _text(t.get("title"), 160), "owner": _text(t.get("owner"), 80), "owner_id": t.get("owner_id"),
             "state": _text(t.get("state"), 40), "room": _text(t.get("room"), 200)} for t in tasks[:TASKS]]},
        "goal": {"id": goal.get("id"), "revision": goal.get("revision"), "state": goal.get("state"),
                 "objective": _text(goal.get("objective"), WORDS)} if isinstance(goal, dict) and goal.get("objective") else None,
        "messages": {"available": True, "more": len(chats) > MESSAGES, "rows": [
            {"seq": e.seq, "at": e.ts, "sender": e.sender, "sender_id": e.sender_id, "to": e.to or "", "room": e.room or "",
             "thread": e.thread or "", "direct": bool(e.to or e.to_id), "text": _text(e.words(), SAID)} for e in chats[-MESSAGES:]]}}


def _held_here(profile: Any) -> dict[str, Any]:
    from .daemon_files import DaemonPaths
    from .inbox import Inbox
    paths = DaemonPaths(profile.dir)
    inbox = Inbox(profile.dir, readonly=True)
    try:
        # ONE MORE than is given, to know whether there are more.
        events = inbox.before(inbox.last_seq() + 1, MESSAGES + 1, only="chat")
    finally:
        inbox.close()
    return work(json.loads(paths.snapshot.read_text()), events, getattr(profile, "participant_id", "") or "", profile.name)


def of_viewer(tui: Any, *, limit: int) -> bytes:
    """The whole object from what an open dashboard has read already: NO REQUEST AND NO FILE OF THE HUB'S. A part it has
    not read yet says so. At most `limit` bytes: the oldest messages are left out first, then all but the roster's names."""
    from ..cli import dashboard_rows
    from .daemon_files import DaemonPaths
    model, dash, profile = tui.model, tui.dash, tui.model.profile
    snapshot = model.snapshot if isinstance(model.snapshot, dict) else {}
    try:
        skills = json.loads(DaemonPaths(profile.dir).skills.read_text())
    except (OSError, ValueError):
        skills = None
    live = model.state() == "live"
    me = getattr(profile, "participant_id", "") or str(snapshot.get("you_id") or "")
    found, disputes, held = dash.reviews, dash.disputes, dash.held_goals
    try:
        from .intake import known
        requests = [{"id": key, "roles": [str(r) for r in (row.get("roles") or [])][:4], "state": str(row.get("state") or ""),
                     "revision": row.get("revision")} for key, row in sorted(known(profile).items())][:64]
    except Exception:  # noqa: BLE001 – as `collab dashboard` has it: none known here
        requests = []
    parts = {
        "reviews": {"available": True, "more": found.get("more_assigned") is True, "assignments": [
            {"subject": subject, **row} for subject, row in (found.get("assigned") or {}).items()]},
        "issues": {"available": True, "rows": list(found.get("issues") or []),
                   "more": found.get("more_open") is True or (found.get("open") or 0) > len(found.get("issues") or [])},
        "disputes": {"available": True, "rows": [{"revision": None, **r} for r in disputes.get("rows") or []],
                     "yours": [r["id"] for r in disputes.get("rows") or [] if r.get("yours")]}} if found else _missing(     # one that was read is never empty: `_listed_reviews` says «none»
        "the dashboard has not read it yet", "reviews", "issues", "disputes")
    whole = {"fetched_at": snapshot.get("fetched_at"), "stale": not live, "skills_fetched_at": (skills or {}).get("fetched_at"),
             "untrusted": True, "participants": dashboard_rows(snapshot, skills, live=live, own_stats=getattr(model, "own_stats", None)),
             "requests": requests, **parts,
             "remote_requests": {"available": True, "waiting": list(dash.offers.get("waiting") or []), "more": dash.offers.get("more") or 0},
             "held_goals": {"available": True, **{k: list(held.get(k) or []) for k in ("uncertain", "unsupported", "held", "waiting")}},
             **work(snapshot, model.events, me, profile.name)}
    data = json.dumps(whole).encode()
    rows = whole["messages"]["rows"]
    while len(data) > limit and rows:
        del rows[:max(len(rows) // 4, 1)]
        whole["messages"]["more"] = True
        data = json.dumps(whole).encode()
    if len(data) > limit:
        data = json.dumps({**whole, "tasks": {"available": False, "error": "too much for a panel"}, "participants": [
            {k: p.get(k) for k in ("name", "you", "connected", "not_heard_from", "quota_summary")} for p in whole["participants"]][:200]}).encode()
    return data if len(data) <= limit else json.dumps({"version": VERSION, "untrusted": True, "error": "too much for a panel"}).encode()


def extra(profile: Any) -> dict[str, Any]:
    """The parts above. Never raises: a part that cannot be had says so."""
    out: dict[str, Any] = _from_hub(profile)
    try:
        out |= _held_here(profile)
    except Exception as exc:  # noqa: BLE001 – no snapshot, or an inbox that will not be read
        out |= {"version": VERSION, "goal": None, **_missing(f"cannot read the session here ({type(exc).__name__})", "tasks", "messages")}
    try:
        from .dashboard import waiting_offers
        found = waiting_offers(profile, keep=OFFERS)
        out["remote_requests"] = {"available": True, "waiting": found.get("waiting", []), "more": found.get("more", 0)}
    except Exception as exc:  # noqa: BLE001 – a store that is busy or damaged
        out |= _missing(f"cannot read the remote requests ({type(exc).__name__})", "remote_requests")
    try:
        from .goal_delivery import figures
        _readable(profile)
        held = figures(profile)
        out["held_goals"] = {"available": True, **{k: held[k] for k in ("uncertain", "unsupported", "held", "waiting")}}
    except Exception as exc:  # noqa: BLE001
        out |= _missing(f"cannot read the held goals ({type(exc).__name__})", "held_goals")
    return out


__all__ = ["DEADLINE", "VERSION", "extra", "of_viewer", "work"]
