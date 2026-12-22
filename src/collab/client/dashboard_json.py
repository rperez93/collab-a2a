"""What `collab dashboard --json` says beside the roster (D4.8).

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

from typing import Any, Callable, Iterable

#: For the host's check and the read together. A person or a script waits for
#: this command, where the dashboard's poll waits on a thread (15 s).
DEADLINE = 5.0

#: Remote requests listed. Beyond it `more` counts them.
OFFERS = 64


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
    path = Path(profile.dir) / "goal-deliveries.db"
    if path.exists():
        with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)) as db:
            db.execute("SELECT state FROM goals LIMIT 1").fetchone()


def extra(profile: Any) -> dict[str, dict[str, Any]]:
    """The parts above. Never raises: a part that cannot be had says so."""
    out = _from_hub(profile)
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


__all__ = ["DEADLINE", "extra"]
