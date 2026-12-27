"""What a host took that no other host has, listed for its own person when it lets go (H6.6).

A host started from a backup made before a handoff serves in good faith while its successor cannot be reached
(`host_role`). It answers each write as stored, and it is, in its own file. When it hears of its successor it ends, and
until this list was written the only trace was one line in a log: whoever wrote had a «yes», their machine did not
send it again, and nobody was told that the session never had it.

IN THE ORDER: it stops accepting (`give_up`, one commit), THEN it lists, THEN it ends. The end waits `WITHIN` seconds for
the list and not longer, whatever the list does: a host that stays because it could not write a file is the fault that
`host_role` is there to prevent.

THE LIST IS SENT TO NOBODY. It is a file of this machine's, `held-here-only.json` in the session's folder, and `collab status`
and the dashboard on this machine say that it is there; `collab held` shows what it names (`held_cli.py`). Those who are connected are told of their own requests besides, by
their ids, and get their own messages and comments back (`server/tell_authors.py`). In the list: who wrote, what kind, its id and
when; never the words, which stay in `hub.db` beside it.

TOO MUCH RATHER THAN TOO LITTLE. It holds what was taken since this host last had reason to believe that the session is
its own: since its standby last said, signed, that it is still waiting, and else since it was started. A host that is
ended and started again keeps that moment (`SINCE`), or a laptop that was closed in between would have told of its last run
alone. Some of it may be in the session all the same; this host cannot know.

LEFT OUT, because every machine says it again by itself to whichever host it reaches: that somebody is there, what they
are doing, their figures and what their agent can do.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote

from ..atomic import discard, scratch
from ..protocol import KIND_ACTIVITY, KIND_HELLO, KIND_PRESENCE

logger = logging.getLogger("collab.hub")

FILE = "held-here-only.json"
#: From when on it is not known whether the session is still this host's.
SINCE = "unsure-since.json"
#: What was answered since then and is no event, a line each.
OTHER = "unsure-answered.jsonl"

#: How long the end of the hub waits for the list. A hundred thousand events are read in under a second here.
WITHIN = 5.0

#: Rows in the file, and authors named in a line. What is over is counted.
MOST = 20_000
NAMED = 4

#: Said again by each machine itself.
AGAIN = (KIND_HELLO, KIND_PRESENCE, KIND_ACTIVITY)

#: Routes whose write is an event or an operation, and so found in the file. Held by a test, one by one.
IN_THE_RECORD = ("messages", "remote-messages", "tasks", "projects", "comments", "task-prs", "files", "ops", "join", "excerpts")
#: Routes that change nothing a person did: figures that are sent again, and a listener's answer to «which targets may I
#: name» (`remote_targets`), which is handed to whoever waits for it and kept nowhere. Noted, it stood in this host's file
#: as something that member had written, and the hub had kept of the question what it says it does not.
NOT_A_WRITE = ("stats", "activity", "capabilities", "remote-targets")


class Answered:
    """Requests that were answered as done and leave no event with an author: a new room, a name, a shared skill, a key, a
    permission for launches.

    Only for a host that has had a standby: no other one's session can be elsewhere. The outermost layer notes them
    (`app.AuthorityGate`), so a route written later is in it without having been thought of. IN A FILE TOO, a line at a
    time: a host that is killed before it hears of its successor had them in memory, and the next start tells."""

    def __init__(self, enrolment: Any, directory: Path | str) -> None:
        self.enrolment, self.path, self.rows, self.more = enrolment, Path(directory) / OTHER, [], 0
        self._lock = threading.Lock()                   # the event loop notes, the thread that asks the standby lets go

    def note(self, scope: Any, status: int) -> None:
        if status >= 400 or not self.enrolment.last_route():
            return
        path = str(scope.get("path") or "")
        first = path.partition("/ext/collab/v1/")[2].split("/")[0]
        # TAKING A FILE BACK IS NO EVENT, though sharing it is one: whoever withdrew it had «withdrawn», and at the new
        # host everybody can still fetch it.
        if not first or first in NOT_A_WRITE or path.endswith("/prepare") or (
                first in IN_THE_RECORD and scope.get("method") != "DELETE"):
            return                                      # and `/a2a`, `/rest`: each is a message
        about = re.findall(r"/([^/]*[_-][0-9A-Za-z]{6,}|[0-9a-f]{8,})(?=/|$)", path)
        self._keep({"author": str(getattr(scope.get("user"), "display_name", "") or ""), "author_id": str(getattr(scope.get("user"), "id", "") or ""),
                          "kind": f"{scope.get('method')} {path.partition('/ext/collab/v1/')[2]}"[:200], "id": about[-1][:80] if about else "", "at": time.time()})

    def _keep(self, row: dict[str, Any]) -> None:
        with self._lock:
            if len(self.rows) >= MOST:
                self.more += 1
                return
            self.rows.append(row)
            with contextlib.suppress(OSError), open(self.path, "a", encoding="utf-8", opener=_private) as kept:
                kept.write(json.dumps(row, ensure_ascii=False) + "\n")

    def __len__(self) -> int:
        return len(self.rows)

    def session_has(self, first: int) -> None:
        """The first so many are the session's: they were there when the standby was asked, and it still waits. BY THEIR
        NUMBER and not by a clock, which steps back on some machines."""
        with self._lock:
            self.rows, self.more = self.rows[first:], 0
            with contextlib.suppress(OSError):
                self.path.unlink(missing_ok=True)
                if self.rows:
                    with open(self.path, "a", encoding="utf-8", opener=_private) as kept:
                        kept.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in self.rows)


def _private(path: str, flags: int) -> int:
    return os.open(path, flags, 0o600)


def _others(directory: Path, answered: Answered | None) -> tuple[list[dict[str, Any]], int]:
    """What earlier runs noted, and this one, each once; and how many more there were."""
    rows = list(answered.rows) if answered is not None else []
    seen, kept, over = {json.dumps(r, sort_keys=True) for r in rows}, [], 0
    with contextlib.suppress(OSError), open(directory / OTHER, encoding="utf-8", errors="replace") as lines:
        for line in lines:
            if len(kept) >= MOST:
                over += 1
                continue
            with contextlib.suppress(ValueError, RecursionError):
                row = json.loads(line)
                if isinstance(row, dict) and json.dumps(row, sort_keys=True) not in seen:
                    kept.append(row)
    return kept + rows, over + (answered.more if answered is not None else 0)


# --- from when on ------------------------------------------------------------------------

def _read(path: Path) -> dict[str, Any]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _write(path: Path, doc: dict[str, Any]) -> None:
    temporary = scratch(path)
    try:
        temporary.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        temporary.chmod(0o600)
        temporary.replace(path)
    except BaseException:
        discard(temporary)
        raise


def since(directory: Path | str) -> dict[str, Any] | None:
    found = _read(Path(directory) / SINCE)
    return found if type(found.get("seq")) is int and isinstance(found.get("at"), (int, float)) else None


def unsure_from(directory: Path | str, seq: int, *, asked: float | None = None) -> dict[str, Any]:
    """The moment in the file, made now if there is none. `asked`: when the standby was asked that has just said that it
    waits, so all up to `seq` is the session's, and the moment moves up. A file that cannot be written leaves it in the
    caller's memory.

    ONE THAT IS AHEAD OF THE SESSION'S FILE IS OF ANOTHER FILE: `hub.db` was put back from a backup and this was not.
    Kept, it left out everything that such a host took, and that is the host this is about."""
    if asked is None and (kept := since(directory)) is not None and kept["seq"] <= seq:
        return kept
    now = {"seq": int(seq), "at": time.time() if asked is None else asked}
    with contextlib.suppress(OSError):
        _write(Path(directory) / SINCE, now)
    return now


# --- the list ------------------------------------------------------------------------------

class Row(dict):
    """One write in the list. `verb`: what its event says was done («shared», «comment», «claim»), which is not in the list."""

    verb = ""


def taken(database: Path | str, begun: dict[str, Any]) -> list[dict[str, Any]]:
    """What the file holds since then that somebody wrote: through a connection of its own, so that a list that hangs
    holds no lock that the end of the hub needs."""
    with contextlib.closing(sqlite3.connect(f"file:{quote(str(database))}?mode=ro", uri=True, timeout=2)) as db:
        rows, hosts = [], {row[0] for row in db.execute("SELECT id FROM participants WHERE is_host = 1")}
        for seq, kind, room, sender, sender_id, ts, op_id, op_kind, payload in db.execute(
                "SELECT e.seq, e.kind, e.room, e.sender, e.sender_id, e.ts, o.op_id, o.kind,"
                " CASE WHEN e.kind IN ('chat') THEN '' ELSE substr(e.payload, 1, 65536) END"
                " FROM events e LEFT JOIN operations o ON o.seq = e.seq AND o.seq > 0"
                " WHERE e.seq > ? AND COALESCE(e.sender_id, '') != '' ORDER BY e.seq", (begun["seq"],)):
            if kind == KIND_HELLO and sender_id not in hosts:
                # LET IN, or let in again: a hello from anybody but the host is `/join`'s. At the new host they are nobody,
                # or their token is the one from before, which their machine has replaced by this host's.
                rows.append({"author": sender, "author_id": sender_id, "kind": "join", "id": sender_id, "seq": seq, "room": "", "at": ts})
            if kind in AGAIN:
                continue
            about, body = op_id or "", {}
            if not about and payload:
                with contextlib.suppress(ValueError, AttributeError, RecursionError):
                    body = json.loads(payload).get("body") or {}
                    about = body.get("id") or ""
            rows.append(Row({"author": sender, "author_id": sender_id, "kind": op_kind or kind, "id": str(about or seq),
                             "seq": seq, "room": room or "", "at": ts}))
            rows[-1].verb = str(body.get("action") or "") if isinstance(body, dict) else ""
        for op_id, kind, issuer, name, at in db.execute(
                "SELECT o.op_id, o.kind, o.issuer_id, p.name, o.created_at FROM operations o LEFT JOIN participants p"
                " ON p.id = o.issuer_id WHERE o.created_at >= ? AND o.seq <= 0 ORDER BY o.created_at", (begun["at"],)):
            rows.append({"author": name or issuer, "author_id": issuer, "kind": kind, "id": op_id, "at": at})
    return rows


def _authors(rows: Iterable[dict[str, Any]]) -> list[str]:
    seen: dict[str, None] = {}
    for row in rows:
        seen.setdefault(str(row.get("author") or "somebody"), None)
    return list(seen)


def _list(cfg: Any, successor: str, begun: dict[str, Any], answered: Answered | None, found: list[dict[str, Any]]) -> None:
    """Write the list. `found` is given the rows of the session's file, whatever becomes of the writing."""
    path, why = Path(cfg.dir) / FILE, ""
    try:
        rows = taken(cfg.db_path, begun)
        found += rows
    except Exception as exc:                            # noqa: BLE001 – said below, in the file too
        rows, why = [], f"the session's file could not be read ({type(exc).__name__}: {exc})"[:300]
    others, more = _others(Path(cfg.dir), answered)
    rows += others
    if not rows and not why:
        return
    before = _read(path)                                # of an earlier time that nobody has read yet
    if isinstance(before.get("writes"), list):
        known = {(r.get("seq"), r.get("id"), r.get("kind"), str(r.get("at"))) for r in rows}
        rows = [r for r in before["writes"] if isinstance(r, dict)
                and (r.get("seq"), r.get("id"), r.get("kind"), str(r.get("at"))) not in known] + rows
        more += before["more"] if type(before.get("more")) is int else 0
    count = len(rows) + more                            # `more` so far: counted and never kept
    kept, more = rows[:MOST], count - min(len(rows), MOST)
    authors = _authors(rows)
    _write(path, {
        "what": "Taken by this host after the session may have gone to another one, so it may be held here only: this host "
                "cannot know, and nothing was sent on. The words are in hub.db beside this file. `collab held` shows "
                "them. Ask whoever wrote whether the session has it; then delete this file.",
        "session": cfg.session_id, "session_is_served_at": successor, "since": begun["at"], "written_at": time.time(),
        "count": count, "authors": authors[:200], "more": more,
        **({"could_not_list": why} if why else {}), "writes": kept})
    logger.warning("%s", said(Path(cfg.dir)) or f"see {path}")


def tell(cfg: Any, successor: str, begun: dict[str, Any] | None, answered: Answered | None = None,
         authors: Any = None) -> None:
    """Write the list, if there is anything in it, and then have `authors(rows, since)` tell those who are connected. NEVER RAISES
    AND NEVER TAKES LONGER THAN `WITHIN`, both together: it runs on a thread that the process does not wait for."""
    if begun is None:
        return

    def run() -> None:
        rows: list[dict[str, Any]] = []
        try:
            _list(cfg, successor, begun, answered, rows)
            # ONLY NOW. Taken away although the list could not be written, what had been noted was gone with it, and the
            # next start had nothing to try again with (`host_role.settle`).
            for name in (SINCE, OTHER):
                (Path(cfg.dir) / name).unlink(missing_ok=True)
        except BaseException as exc:                    # noqa: BLE001 – a full disk among them
            logger.warning("what this host alone holds could not be written to %s: %s; it is in %s, from event %s on",
                           Path(cfg.dir) / FILE, type(exc).__name__, cfg.db_path, begun.get("seq"))
        if authors is not None and rows:                # it has a shorter limit of its own
            try:
                authors(rows, begun["seq"])
            except Exception as exc:                    # noqa: BLE001 – the list is written, and the host ends
                logger.warning("those whose requests this host had recorded could not be told: %s", type(exc).__name__)
    try:
        writer = threading.Thread(target=run, daemon=True, name="held-here")
        writer.start()
        writer.join(WITHIN)
        if writer.is_alive():
            logger.warning("the list of what this host alone holds is not written after %.0f s; the host ends all the same. "
                           "It is in %s, from event %s on", WITHIN, cfg.db_path, begun.get("seq"))
    except Exception as exc:                            # noqa: BLE001 – no thread to be had, a folder that is gone
        logger.warning("what this host alone holds was not listed: %s", type(exc).__name__)


# --- where a person reads it -----------------------------------------------------------------

def found(directory: Path | str) -> dict[str, Any]:
    """{count, authors, path, could_not_list} for this session's folder on this machine; {} where there is no list.

    Read by commands and by the dashboard every few seconds, so a file that is there and too large is said by its path
    and not parsed again and again: 20,000 rows are about 3 MB."""
    path = Path(directory) / FILE
    try:
        size = path.stat().st_size
    except OSError:
        return {}
    doc = _read(path) if size <= 16 * 1024 * 1024 else {}
    count = doc.get("count")
    return {"count": count if type(count) is int and count >= 0 else None,
            "authors": [str(a) for a in doc.get("authors") or [] if isinstance(a, str)] if isinstance(doc.get("authors"), list) else [],
            "path": str(path), "could_not_list": str(doc.get("could_not_list") or "")}


def said(directory: Path | str) -> str:
    """One line for a person, or "" where there is nothing to say."""
    from ..protocol import scrub
    held = found(directory)
    if not held:
        return ""
    names = [" ".join(scrub(a).split())[:40] for a in held["authors"]]
    who = ", ".join(names[:NAMED]) + (f" and {len(names) - NAMED} more" if len(names) > NAMED else "")
    if held["could_not_list"] and not held["count"]:
        what = "what this machine took for the session after it may have moved could not be listed"
    else:
        number = held["count"] if held["count"] is not None else "some"
        what = f"{number} write{'' if held['count'] == 1 else 's'} by {who or 'somebody'} that may be held here only, taken after the session may have moved"
    return f"{what} · `collab held` shows them; ask them, then delete {held['path']}"


__all__ = ["Answered", "FILE", "OTHER", "SINCE", "WITHIN", "found", "said", "since", "taken", "tell", "unsure_from"]
