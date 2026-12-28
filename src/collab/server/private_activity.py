"""What a member says that it is doing, where that is about a private room (S2.8): whole for whoever reads the room, «private work» for everybody else.

THE ROW THAT EVERYBODY IS SERVED HOLDS NO SUCH WORDS. `meta["activity"]` is always the outside's version; the words lie beside it (`KEPT`), with the rooms
that have to be read to see them. So whoever forgets to ask serves «private work», and so does a 2.5 hub that opens this session again. It was the other
way round: the words stood in the row and each reader had to be asked, and a status that decayed, a sender who had left the room, and a hub that had
taken out the id and left the title each brought them to everybody.

WHOSE WORDS ARE ABOUT A PRIVATE ROOM is told by what their sender HOLDS and not by a likeness:

* they name a task: that one decides. A private room's: that room. Any other that exists: they are for everybody.
* they name none: they are kept in if their sender holds a private task, or if what it said before was kept in. A renewal, a decay and a 2.5 client's
  words come like that, and cannot be told from new ones. UNTIL ITS AGENT SAYS SOMETHING NEW (`restate`, which a listener never sends) while it holds
  none, or says that it is idle with no words. The price: whoever holds a private task says nothing free to everybody meanwhile.

Matched by a task's title, whoever was in a room with somebody could hide what that one said to everybody, by proposing a private task of those words;
could try titles and see which is one; and an open task was taken for a private one of the same name.

WHAT WAS STORED BEFORE THIS has the words and no id: that hub took the id out. What they were about is not known, so it is not guessed either.
* A LINE in the open room, «[working] …» of some day, goes to whoever reads every private room that has a task, and to nobody else. A guess proposed as a
  task shows nobody whether it was right, and no words are compared.
* THE ROW may be about any private room with a task that its member was in as it was said, or holds a task in, or whose task has that very title. It is
  «private work» until its agent says something new.
"""
from __future__ import annotations

from typing import Any, Mapping

from ..activity import IDLE, PRIVATE_WORK, WORKING, as_seen, shown_title, titles

#: Beside the member's row: `{at, rooms, task, said}`. `at` is the row's own time: a 2.5 hub writes the row and not this, and it is then of another one.
KEPT = "activity_kept_in"

#: In a line to everybody that was made by this rule. One without it is from before, and is looked at.
TOLD = "told"


def outside(said: Mapping[str, Any]) -> dict[str, Any]:
    """As everybody else has it: that somebody is at work, and since when. No words, no files, no task, and not how many."""
    seen = {k: said[k] for k in ("state", "since", "updated_at", "stated_at", "decayed", "until") if k in said}
    return seen if said.get("state") == IDLE else {**seen, "what": PRIVATE_WORK}


def about(store: Any, sender: str, reported: Mapping[str, Any]) -> dict[str, Any]:
    """What the board says about a report, read before the member's row is held: `task` that it names if that is a private room's, `open` if it names
    another one that exists, `held`: the rooms of the private tasks that its sender holds, `reads`: may the sender read the named task's room?"""
    tasks, rooms_of_title, held = store.private_tasks()
    named = str(reported.get("task") or "")
    task = tasks.get(named)
    since = {room: at for room in store.rooms_with_private_tasks() if (at := store.member_since(room, sender)) is not None}
    return {"in_since": since, "task": task, "open": bool(named) and task is None and store.get_task(named) is not None, "held": held.get(sender, frozenset()),
            "reads": task is not None and store.may_read_room(task["room"], sender), "titles": rooms_of_title}


def _before(meta: Mapping[str, Any], facts: Mapping[str, Any]) -> tuple[frozenset[str], dict[str, Any]]:
    """The rooms that what this member said last is kept in, and the words as they were said."""
    row = meta.get("activity") if isinstance(meta.get("activity"), dict) else {}
    kept = kept_in(meta)
    if kept is not None:
        return frozenset(kept["rooms"]), kept["said"] or row
    return _from_before(row, facts["titles"], facts["held"], facts["in_since"]), row


def _from_before(row: Mapping[str, Any], rooms_of_title: Mapping[str, Any], held: frozenset[str], since: Mapping[str, float]) -> frozenset[str]:
    """The rooms that a row of an earlier hub's may be about."""
    if row.get("task") or not row.get("what"):
        return frozenset()
    stated = row.get("stated_at") or row.get("updated_at") or 0
    # AS IT WAS SAID: let into a room afterwards, nobody is silenced by that.
    then = {room for room, at in since.items() if isinstance(stated, (int, float)) and at <= stated}
    return held.union(then, *(rooms_of_title.get(title, ()) for title in titles(row["what"])))


def kept_in(meta: Mapping[str, Any]) -> dict[str, Any] | None:
    """What lies beside the row, if it is this row's; None for one written by a hub that knew nothing of this."""
    row, kept = meta.get("activity"), meta.get(KEPT)
    return kept if isinstance(row, dict) and isinstance(kept, dict) and kept.get("at") == row.get("updated_at") else None


def keep(meta: dict[str, Any], reported: Any, facts: Mapping[str, Any], *, by_hub: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    """Write one down: (what its sender is answered and will send again, what everybody is told). ({}, {}) for one that says nothing. `by_hub`: the hub
    says it, of a member whose task was ended or taken over."""
    from ..activity import sanitise
    before, said_last = _before(meta, facts)
    clean = sanitise(reported, previous=said_last)
    if not clean:
        return {}, {}
    task, rooms = facts["task"], frozenset()
    if task is not None:
        rooms = frozenset([task["room"]])
    elif not facts["open"]:
        rooms = facts["held"] | (frozenset() if reported.get("restate") else before)
    if clean["state"] == IDLE and not clean.get("what"):
        # NOTHING IS SAID, and nothing of before is left to keep in: its client has no words any more. BUT NOT WHERE THE HUB SAYS SO: that client knows
        # nothing of it, and goes on with the words that it has. They came out as somebody else took the task.
        rooms = before if by_hub else frozenset()
    if not rooms:
        meta["activity"], meta[KEPT] = clean, {"at": clean["updated_at"], "rooms": [], "task": "", "said": None}
        return clean, {**clean, TOLD: 1}
    if task is not None and clean.get("what") and shown_title(clean["what"]) == shown_title(task["title"]):
        clean["what"] = PRIVATE_WORK                # a client from before keeps what it is answered, and sends that again: no title there either
    # ONE WHO HAS LEFT THE ROOM has nothing to say of it any more, to its members neither.
    whole = clean if task is None or facts["reads"] else None
    meta["activity"] = outside(clean)
    meta[KEPT] = {"at": clean["updated_at"], "rooms": sorted(rooms), "task": task["id"] if task is not None else "", "said": whole}
    return whole or meta["activity"], {**meta["activity"], TOLD: 1}


def is_on(meta: Mapping[str, Any], task: Mapping[str, Any], held: frozenset[str]) -> bool:
    """Is what this member says about that task, which it has just let go or ended? `held`: the rooms of the private tasks it holds yet."""
    row, kept = meta.get("activity") if isinstance(meta.get("activity"), dict) else {}, kept_in(meta)
    if row.get("task") == task["id"]:
        return True
    if kept is None:
        return not row.get("task") and shown_title(task.get("title")) in titles(row.get("what"))
    return kept["task"] == task["id"] or bool(kept["rooms"]) and not kept["task"] and not held and task.get("room") in kept["rooms"]


def served(store: Any, person: Any, viewer: str | None, *, open_tasks: Mapping[str, dict], last_spoke: float) -> dict[str, Any]:
    """This member's activity, for one reader. NOBODY IN PARTICULAR reads no private room."""
    row = person.meta.get("activity") or {}
    if not isinstance(row, dict):
        return {}

    def seen(said: Mapping[str, Any], board: Mapping[str, dict]) -> dict[str, Any]:
        return as_seen(said, owner_id=person.id, open_tasks=dict(board), last_spoke=last_spoke)
    kept = kept_in(person.meta)
    if kept is None:
        facts = about(store, person.id, {})
        rooms = _from_before(row, facts["titles"], facts["held"], facts["in_since"])
        return seen(row if _reads(store, viewer, rooms) else outside(row), open_tasks)
    if not kept["rooms"]:
        return seen(row, open_tasks)
    task = store.private_tasks()[0].get(kept["task"]) if kept["task"] else None
    if kept["task"] and (task is None or task["over"] or task["owner_id"] != person.id):
        return {}                                   # over with the task, for its room too
    said = kept["said"]
    if not said or not _reads(store, viewer, kept["rooms"]):
        return seen({k: v for k, v in row.items() if k != "task"}, open_tasks)
    if task is not None:
        # A command sends no title, to no hub: its members have it from the board, as it is called now.
        said = {**said, "task": task["id"], "what": task["title"] if said.get("what") in (None, "", PRIVATE_WORK) else said["what"]}
    return {**seen(said, {task["id"]: task} if task is not None else {}), "private": True}


def _reads(store: Any, viewer: str | None, rooms: Any) -> bool:
    return not rooms or bool(viewer) and all(store.may_read_room(room, viewer) for room in rooms)


def line_is_open(store: Any, body: Any, viewer: str | None) -> bool:
    """May this reader have a line of an activity in the open room? One made by this rule has nothing in it, and one that names a task named an open one."""
    return (not isinstance(body, dict) or bool(body.get(TOLD)) or not body.get("what") or bool(body.get("task"))
            or _reads(store, viewer, store.rooms_with_private_tasks()))


__all__ = ["KEPT", "TOLD", "about", "is_on", "keep", "kept_in", "line_is_open", "outside", "served"]
