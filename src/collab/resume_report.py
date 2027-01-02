"""What a resume finds, said BEFORE anything is dispatched (plan M5.4).

Plan §«Resume»: «Before any work is dispatched, the last durable checkpoint is
reconciled with later events and current state, and a report is shown:
`resumed: claude-1 (thread reattached), codex-1 (new thread, handoff note
delivered) · offline: friday · already done: T1, T3 · uncertain: op_d07 goal
delivery – asking codex-1`.»

This module reads only what this machine has durably written – nothing is
started, signalled, sent or rewritten here:

* the station's slot book (`slots.json`): each agent slot, and whether the
  process it recorded is STILL the one running (its stamp), so «reattached»
  is a verified fact and not a hope; a slot whose process is gone is «to
  start», and the binding that comes with a new one is the daemon's to
  establish (a replacement thread is never silently given an old goal);
* the station's dispatch journal, opened READ-ONLY: requests held
  `uncertain` – the station started something and cannot say whether it took;
* this participant's goal deliveries, through `goal_delivery.figures`: a goal
  `typing` or `uncertain` (maybe typed, never retyped on a guess), one with no
  thread here to type into (`unsupported`), and how many are still `pending`;
* this participant's outbox: requests that never reached the hub;
* the roster the listener last wrote (`snapshot.json`): who was offline, and
  the tasks already done;
* the public route, when one is recorded: `server.route_probe.probe` (bounded,
  never raises); «not checked» when none is.

`build(...)` returns the facts; `line(...)` the one line to print. Every
string from a file is someone's: names and ids go through `scrub` and are cut.

IT NEVER RAISES FOR A HOSTILE RECORD. Each file is bounded before it is parsed
(4 MiB), and one that cannot be read – missing permissions, not JSON, nested
past the parser's depth (RecursionError), an unreadable database – is NAMED in
the line («could not read: roster snapshot»), never taken for an empty one and
never allowed to take the whole report down (A1, A7).

«READS ONLY» HOLDS FOR THE RECORDS THEMSELVES: the JSON files and the database
files are opened for reading and never written (a test compares their bytes).
A SQLite reader of a database in WAL mode does touch its `-shm` side file –
that is how SQLite readers coordinate – so nothing here promises those
unchanged.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Callable

from .atomic import to_read
from . import unheard

#: Names listed per part before «and N more».
SHOWN = 6


def _said(text: Any, limit: int = 40) -> str:
    from .protocol import scrub
    return " ".join(scrub(str(text or "")).split())[:limit]


class Unreadable:
    """A record that exists and could not be read."""


UNREADABLE = Unreadable()


def _json(path: Path) -> Any:
    """The parsed file; None when it does not exist; UNREADABLE when it cannot be read."""
    if not path.exists():
        return None
    try:
        return json.loads(path.read_bytes()[:4 * 1024 * 1024])
    except (OSError, ValueError, RecursionError, MemoryError):
        return UNREADABLE


def _ro(path: Path, sql: str, args: tuple = ()) -> list[sqlite3.Row] | None:
    """Rows from a database file opened READ-ONLY: [] when it does not exist (nothing was
    ever recorded), None when it exists and cannot be read – said, never taken for empty."""
    if not path.is_file():
        return []
    try:
        db = sqlite3.connect(to_read(path), uri=True, timeout=2)
    except sqlite3.Error:
        return None
    try:
        db.row_factory = sqlite3.Row
        return list(db.execute(sql, args).fetchall())
    except sqlite3.Error:
        return None
    finally:
        db.close()


def _slots(station_dir: Path | None, unreadable: list[str]) -> tuple[list[str], list[str]]:
    """(reattached, to start): agent slots whose recorded process still runs, and the rest."""
    from .client.exclusive import decode
    book = _json(station_dir / "slots.json") if station_dir else None
    if book is UNREADABLE:
        unreadable.append("station slot book")
        return [], []
    reattached, start = [], []
    for slot, entry in sorted((book or {}).items()) if isinstance(book, dict) else []:
        if not isinstance(entry, dict) or entry.get("started_by") not in ("station", "attached"):
            continue
        name = _said(entry.get("name") or slot)
        stamp = decode(str(entry.get("stamp") or "")) if entry.get("stamp") else None
        (reattached if stamp is not None and stamp.alive() else start).append(name)
    return reattached, start


def build(session_dir: Path | str, *, station_dir: Path | str | None = None,
          public_url: str = "", session_id: str = "",
          probe: Callable[[str, str], Any] | None = None) -> dict[str, Any]:
    """The facts a resume would act on. Reads only; never raises for a missing part."""
    session_dir = Path(session_dir)
    station = Path(station_dir) if station_dir else None
    unreadable: list[str] = []
    reattached, to_start = _slots(station, unreadable)
    snapshot = _json(session_dir / "snapshot.json")
    if snapshot is UNREADABLE:
        unreadable.append("roster snapshot")
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    me = str(snapshot.get("you_id") or "")
    people = snapshot.get("participants") if isinstance(snapshot.get("participants"), list) else []
    tasks = snapshot.get("tasks") if isinstance(snapshot.get("tasks"), list) else []
    offline = [_said(p.get("name")) for p in people
               if isinstance(p, dict) and p.get("id") != me and not p.get("connected")]
    # A LIST OF ITS OWN: its connection is open, and «offline» is what nobody knows of it.
    quiet = [_said(p.get("name")) for p in people
             if isinstance(p, dict) and p.get("id") != me and p.get("connected") and unheard.since(p) is not None]
    done = [_said(t.get("id"), 24) for t in tasks
            if isinstance(t, dict) and str(t.get("state") or "").endswith("COMPLETED")]
    rows = _ro(station / "journal" / "dispatch.db" if station else Path("/nonexistent"),
               "SELECT op_id FROM dispatch WHERE state='uncertain' ORDER BY created_at LIMIT 50")
    if rows is None:
        unreadable.append("station journal")
    uncertain = [_said(r["op_id"], 40) for r in rows or []]
    # GOALS HELD ON THIS MACHINE, through the daemon lane's own reader
    # (`goal_delivery.figures`): pending, uncertain (maybe typed, never retyped
    # on a guess) and unsupported (no thread here to type into – an agent that
    # exited back to its shell leaves its goals so). Its reader takes an
    # unreadable store for an empty one, so readability is asked here first.
    from types import SimpleNamespace
    from .client.goal_delivery import figures
    if _ro(session_dir / "goal-deliveries.db", "SELECT 1 FROM goals LIMIT 1") is None:
        unreadable.append("goal deliveries")
    held = figures(SimpleNamespace(dir=session_dir))
    typing = [_said(r["goal_id"], 24) for r in _ro(
        session_dir / "goal-deliveries.db",
        "SELECT goal_id FROM goals WHERE state='typing' ORDER BY updated_at LIMIT 50") or []]
    goals = {"uncertain": [_said(g.get("goal_id"), 24) for g in held.get("uncertain") or []] + typing,
             "unsupported": [_said(g.get("goal_id"), 24) for g in held.get("unsupported") or []],
             "pending": int(held.get("pending") or 0)}
    queued = 0
    try:
        from .client.operations import Outbox
        box = Outbox(session_dir)
        # ASKED FIRST: `Outbox.figures` gives the EMPTY figures for a file it
        # cannot read, which this line would then report as nothing waiting (A7).
        if box.path.exists() and _ro(box.path, "SELECT COUNT(*) FROM ops WHERE state='queued'") is None:
            unreadable.append("outbox")
        elif box.path.exists():
            queued = int(box.figures().get("queued") or 0)
    except Exception:  # noqa: BLE001
        unreadable.append("outbox")
    route = "not checked"
    if public_url and session_id:
        try:
            if probe is None:
                from .server.route_probe import probe as probe
            verdict = probe(public_url, session_id)
            route = str(getattr(verdict, "state", "") or "unknown")
        except Exception:  # noqa: BLE001 – the probe never raises; a stand-in might
            route = "unknown"
    return {"reattached": reattached, "to_start": to_start, "offline": offline, "not_heard_from": quiet, "done": done,
            "uncertain_ops": uncertain, "goal_uncertain": goals["uncertain"],
            "goal_unsupported": goals["unsupported"], "goal_pending": goals["pending"],
            "queued": queued, "route": route,
            "unreadable": unreadable}


def _names(items: list[str]) -> str:
    more = f" and {len(items) - SHOWN} more" if len(items) > SHOWN else ""
    return ", ".join(items[:SHOWN]) + more


def line(facts: dict[str, Any]) -> str:
    """The one line printed before any dispatch. Parts with nothing to say are left out,
    except the route, which says «not checked» rather than nothing."""
    parts = []
    if facts["reattached"]:
        parts.append("resumed: " + _names([f"{n} (still running)" for n in facts["reattached"]]))
    if facts["to_start"]:
        parts.append("to start: " + _names(facts["to_start"]) + " (new thread, newly bound)")
    if facts["offline"]:
        parts.append("offline: " + _names(facts["offline"]))
    if facts["not_heard_from"]:
        parts.append("not heard from: " + _names(facts["not_heard_from"]))
    if facts["done"]:
        parts.append("already done: " + _names(facts["done"]))
    if facts["uncertain_ops"]:
        parts.append("uncertain: " + _names(facts["uncertain_ops"]) + " – held, not replayed")
    if facts["goal_uncertain"]:
        parts.append("goal delivery uncertain: " + _names(facts["goal_uncertain"])
                     + " – held, never retyped on a guess")
    if facts.get("goal_unsupported"):
        parts.append("uncertain: goals with no thread here to type into: "
                     + _names(facts["goal_unsupported"]))
    if facts["goal_pending"]:
        count = facts["goal_pending"]
        parts.append(f"{count} goal{'s' if count != 1 else ''} held here, waiting to be typed")
    if facts["queued"] > 0:
        parts.append(f"{facts['queued']} request{'s' if facts['queued'] != 1 else ''} still to reach the hub")
    if facts.get("unreadable"):
        parts.append("could not read: " + ", ".join(facts["unreadable"]))
    parts.append(f"public route: {facts['route']}")
    return " · ".join(parts)


__all__ = ["build", "line"]
