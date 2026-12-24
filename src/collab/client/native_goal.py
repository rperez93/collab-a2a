"""A goal given to a Claude Code agent as that CLI's own `/goal`, and not as a line to read.

Claude Code then works on it turn after turn: after each, a small model of its own is asked whether the goal is met.
That is what the owner wants of a goal of THEIRS, and what nobody else may set going: only a goal that speaks as the
user (`who_speaks`) is given so. Every other goal, every other CLI and every doubt here is the typed line as before.

MEASURED AGAINST THE REAL CLI (2.1.355, docs/orchestration-protocol.md), and each of these is why something is here:

* `/goal X` REPLACES the goal that is set. The person at that pane may have set one, so ours waits for it.
* A text of some 800 characters and more is taken for a paste, and a paste is no command. `TEXT_MAX`.
* A bare `/goal` opens a dialog that swallows what is typed next. It is never typed.
* An Enter by itself ANSWERS a question that is open: «Yes, and always allow» was. So a goal is typed into the CLI's
  empty prompt and nothing else (`wake.send_keys`), and never in one call with its Enter.
* WHILE THE AGENT WORKS, another `/goal X` takes the place of the one that is set and `/goal clear` ends it, both AT
  ONCE, and the record says so within the second. X is queued as well and read next. So the user's change of a goal of
  ours, or their taking it back, does not wait for the end of the work it changes (review R26-2). A goal is SET over
  nothing but that: into other work it waits.
* NO OTHER CLI IS TYPED A LINE THAT BEGINS WITH «/». Codex takes `/goal` for its model picker, and the next Enter
  changes the agent's model. So the pane has to be Claude Code's by a positive test, and unknown is no.

THE RECORD of the session in that pane is what says that the agent is idle, which goal it has and that ours arrived.
WHERE it is, the status line is told on every refresh (`transcript_path`) and keeps in the participant's own home
(`remember`), with the processes above it, so that it is known to be of the bound pane. Of the record itself only the
goal's entries, the kind of the others and how a prompt begins are read, and none of it leaves this module. An agent without Collab's
status line has none, and gets the line.
"""
from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path
from typing import Any, Mapping

from ..goal_evidence import given as words

SESSION, GIVEN = "claude-session.json", "native-goals.json"

#: How old the path may be. The status line is refreshed every 2 s (`statusline.install`), idle or not; twenty is ten
#: refreshes missed, and then the session there may be another one (`/clear`, `/resume`) or none.
FRESH_SECONDS = 20.0
#: The path is written again when it is this old, not at every refresh.
REWRITE_SECONDS = 5.0

#: The longest `/goal …` typed, all of it, in the CLI's own count (`_counted`). 784 were a command and 806 a paste.
TEXT_MAX = 760

#: The end of the record that is read. A turn's entries are far below it; a record can be hundreds of MiB.
TAIL = 4 * 1024 * 1024
#: A longer record is not looked through for its goals: measured, 256 MiB take under a second.
LOOKED_THROUGH = 256 * 1024 * 1024
#: Of a longer line the pieces are looked at, and none of them is an entry.
LINE = 1024 * 1024
#: How often a goal that waits looks at the record again.
LOOKS_EVERY = 5.0

#: How long a goal waits for an agent at work, or for a goal that is not ours, before it is typed as a line instead.
WAITS = 15 * 60.0
#: How long the record may take to show ours. It was there within a second.
SHOWS_WITHIN = 10.0
CLEARS_WITHIN = 3.0

KEPT = 100


def _write(path: Path, data: Any) -> None:
    from ..atomic import discard, scratch
    tmp = scratch(path)
    try:
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.chmod(0o600)
        tmp.replace(path)
    finally:
        discard(tmp)


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


# -- where the record is: told to the status line ------------------------------------------------

def remember(profile: Any, raw: str, *, now: float | None = None) -> None:
    """Keep where this agent's own session is recorded. For the status line, which has proved whose directory
    `profile` is, and has a budget: one small read, and a write every few seconds."""
    try:
        told = json.loads(raw)
        session, path = told["session_id"], told["transcript_path"]
    except (KeyError, TypeError, ValueError, RecursionError):
        return
    if (told.get("product") or not isinstance(session, str) or not isinstance(path, str) or len(path) > 4096
            or not os.path.isabs(path) or os.path.basename(path) != f"{session}.jsonl"):
        return                                              # not Claude Code's, or not a shape that was measured
    from ..lockfile import ancestry
    now = time.time() if now is None else now
    file = Path(profile.dir) / SESSION
    # NOTHING ASKED OF A MODEL YET (measured: both are 0 until the first answer, and again after `/clear`).
    spent = [part.get(key) if isinstance(part := told.get(name), dict) else None
             for name, key in (("cost", "total_api_duration_ms"), ("context_window", "total_input_tokens"))]
    row = {"session": session, "path": path, "above": ancestry()[1:], "new": spent == [0, 0]}
    kept = _read(file)
    # The status line and its shell are new processes each time; those above them are the agent's.
    same = kept.get("path") == path and kept.get("new") == row["new"] and set(_pids(kept)) & set(row["above"][1:])
    if same and 0 <= now - _at(kept) < REWRITE_SECONDS:
        return
    with contextlib.suppress(OSError):
        _write(file, {**row, "at": now})


def _pids(kept: dict[str, Any]) -> list[int]:
    above = kept.get("above")
    return [pid for pid in above if type(pid) is int] if isinstance(above, list) else []


def _at(kept: dict[str, Any]) -> float:
    return float(kept["at"]) if type(kept.get("at")) in (int, float) else 0.0


def record(profile: Any, *, now: float | None = None) -> tuple[Path | None, str]:
    """(the record of the session in the bound pane, "") or (None, why there is none to go by)."""
    from . import thread_binding
    bound = thread_binding.load(profile)
    target = bound["target"] if bound else {}
    if target.get("adapter") != "tmux-pane" or target.get("command") != "claude":
        return None, "other_program"
    kept = _read(Path(profile.dir) / SESSION)
    if not kept:
        return None, "no_status_line"
    age = (time.time() if now is None else now) - _at(kept)
    if not 0 <= age <= FRESH_SECONDS:
        return None, "no_status_line"
    if target.get("pid") not in _pids(kept):
        return None, "no_status_line"         # it spoke from another pane
    path = Path(str(kept.get("path") or ""))
    with contextlib.suppress(OSError):
        if hasattr(os, "getuid") and path.stat().st_uid != os.getuid():
            return None, "record"
    return path, ""


# -- what the record says ---------------------------------------------------------------------------

def state(path: Path) -> dict[str, Any]:
    """`{"idle", "goal", "met"}`: is a turn under way or a prompt queued, and the last goal set. No record is NOT
    KNOWN, an `OSError` like one that cannot be read: what it says of a new session is `found`'s.

    WHAT WAS NOT SEEN IS NOT «IDLE» AND NOT «NO GOAL». Of a record longer than `TAIL` the turns are read from its end,
    and an end that shows none – one pasted picture is a line of megabytes – is an agent at work. Its goals are looked
    for in all of it. Raises `OSError` for a record that cannot be read, or is longer than is looked through. Blocking."""
    out: dict[str, Any] = {"idle": True, "goal": "", "met": True}
    queued = 0
    with path.open("rb") as file:
        size = os.fstat(file.fileno()).st_size
        if size > LOOKED_THROUGH:
            raise OSError("the record is too long to look through")
        if size > TAIL:
            out["idle"] = False
            # TO THE END OF THE LINE THAT LIES ACROSS THE MARK. Read up to the mark alone it was half a line here and
            # left out below as the other half: a person's goal in it was not seen, and ours was set over it.
            line = b"\n"
            while (file.tell() < size - TAIL or not line.endswith(b"\n")) and (line := file.readline(LINE)):
                if b'"goal_status"' in line:
                    out.update(_goal_in(_row(line)) or {})
        lines = file.read(TAIL).split(b"\n")
    for line in lines:
        row = _row(line)
        if not row or row.get("isSidechain") is True:
            continue                                        # an agent's own helper is not its turn
        kind = row.get("type")
        if found := _goal_in(row):
            out.update(found)
        elif kind == "assistant":
            out["idle"] = False
        elif kind == "user":
            said = _text(row.get("message"))
            if said.startswith("[Request interrupted"):
                out["idle"] = True
            elif not said.startswith(("<command-name>", "<local-command")):
                out["idle"] = False
        elif kind == "system" and row.get("subtype") == "turn_duration":
            out["idle"] = True
        elif kind == "queue-operation":
            queued = max(0, queued + (1 if row.get("operation") == "enqueue" else -1))
    out["idle"] = out["idle"] and not queued
    return out


def found(profile: Any, path: Path, goal: str = "") -> dict[str, Any]:
    """What `state` says, or for a session THAT HAS HAD NO PROMPT YET, which has no record: idle, and no goal.

    A MISSING RECORD ALONE IS NO SIGN OF THAT (review R26-3). Where Claude Code cannot write, it names the path, works
    on, and writes nothing there: measured with a folder it may not write to. Taken for an idle agent, each goal was
    typed over the one before, and a person's own would have been. So all of: the status line says that nothing was
    asked of a model yet, the folder can be written to, and no other goal than `goal` («id:revision») was given to this
    session. LEFT: a disk that is full, and a person's prompt that has had no answer yet. Raises `OSError`. Blocking."""
    if path.exists():
        return state(path)
    kept = _read(Path(profile.dir) / SESSION)
    folder = next((above for above in path.parents if above.exists()), path.parent)
    if kept.get("new") is not True or not os.access(folder, os.W_OK) or any(
            isinstance(row, dict) and row.get("session") == kept.get("session") and row.get("why") == "native" and key != goal
            for key, row in _read(Path(profile.dir) / GIVEN).items()):
        raise FileNotFoundError("there is no record, and this is no new session")
    return {"idle": True, "goal": "", "met": True}


def _row(line: bytes) -> dict[str, Any]:
    try:
        row = json.loads(line)
    except (ValueError, RecursionError):
        return {}
    return row if isinstance(row, dict) else {}


def _goal_in(row: dict[str, Any]) -> dict[str, Any] | None:
    about = row.get("attachment")
    if not isinstance(about, dict) or about.get("type") != "goal_status" or row.get("isSidechain") is True:
        return None
    return {"goal": str(about.get("condition") or ""), "met": about.get("met") is True}


def _text(message: Any) -> str:
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        content = next((part.get("text") for part in content if isinstance(part, dict) and part.get("type") == "text"), "")
    return content.lstrip() if isinstance(content, str) else ""


# -- the goal ------------------------------------------------------------------------------------------

def _counted(said: str) -> int:
    """As JavaScript counts: an emoji is two. 754 of them, counted as one each, were a paste and no goal was set."""
    return len(said.encode("utf-16-le", "replace")) // 2


def text(row: Mapping[str, Any], voice: str) -> str:
    """The goal's condition: something the agent SHOWS, since the model that judges it sees the conversation and
    nothing else. The objective is cleaned and in quotation marks like every text that may be a peer's; the whole of
    it, and its checks, are a command away."""
    from ..protocol import scrub
    from .intake_notices import safe_id
    goal = safe_id(row["goal_id"])
    head = f"Collab goal {goal} (revision {int(row['revision'])}), from {voice}: "
    tail = (f". `collab goal show {goal}` has the whole of it and its checks. This is met once the output of `collab goal "
            f"complete {goal} --commit SHA` says it is reported, or that of `collab goal release {goal}` says it is released.")
    said = " ".join(scrub(str(json.loads(row["brief"]).get("objective") or "")).split())
    from .goal_delivery import may_delegate, part_of
    brief = json.loads(row["brief"])
    tail += (" " + part_of(brief) + may_delegate(brief)).rstrip()
    if brief.get("taken_back"):
        # WHAT THE JUDGE SEES is this conversation, and in it the output that said this goal was reported.
        tail += " A report shown before this was of an earlier revision: the goal was changed since, and that report no longer counts."
    room = TEXT_MAX - _counted("/goal " + head + tail)
    quoted = json.dumps(said, ensure_ascii=False)
    while (over_by := _counted(quoted) - room) > 0 and said:
        said = said[:max(0, len(said) - max(1, over_by // 2))].rstrip()     # what is cut may count for two
        quoted = json.dumps(said + "…", ensure_ascii=False)
    return head + quoted + tail


def switched_off() -> bool:
    from ..runtime_settings import get
    try:
        return get("goal_delivery") == "typed"
    except KeyError:
        return False


def way(profile: Any, row: Mapping[str, Any], voice: str, asked: str = "", *, now: float | None = None) -> tuple[str, str]:
    """How this goal goes to the agent: ("native", the text), ("typed", why not: a word of `goal_evidence.GIVEN`),
    ("wait", for what, the same), ("queue", "": behind another goal of the user's own) or ("clear", the goal of ours that is over and still set).

    `asked`: who else's request it began as. ONLY THE USER'S OWN WORDS SET AN AGENT GOING BY ITSELF: a goal settled
    from a peer's request holds the peer's, whoever sent it on, and is a line to read. Blocking."""
    if not voice:
        return "typed", "peer"                              # FIRST: a peer learns nothing else of this machine
    if asked:
        return "typed", "passed_on"
    if switched_off():
        return "typed", "switched_off"
    path, why = record(profile, now=now)
    if path is None:
        return "typed", why
    from .. import wake
    shown = wake.shows(_pane(profile))
    wake.note_in_the_way(profile.dir, {wake.ASKING: "question", wake.DRAFT: "draft"}.get(shown, ""))
    if shown in (wake.ASKING, wake.DRAFT):
        return "wait", "asking" if shown == wake.ASKING else "draft"
    if shown != wake.EMPTY:
        return "typed", "unknown_prompt"                    # another version may draw it otherwise
    try:
        stands = found(profile, path, f"{row['goal_id']}:{int(row['revision'])}")
    except OSError:
        return "typed", "record"
    said = text(row, voice)
    if _counted("/goal " + said) > TEXT_MAX:
        return "typed", "too_long"
    if stands["goal"] and not stands["met"]:
        if stands["goal"] == said or _replaces(profile, stands["goal"], str(row["goal_id"]), int(row["revision"])):
            return "native", said                           # it stands already: `give` types nothing. Or it is changed
        if stands["goal"] in _ours(profile):
            if stands["goal"] == over(profile):
                return "clear", stands["goal"]
            return ("typed", "changed") if changes(profile, row) else ("queue", "")
        return ("typed", "changed") if changes(profile, row) else ("wait", "own_goal")
    if stands["idle"]:
        return "native", said
    return ("typed", "changed") if changes(profile, row) else ("wait", "busy")


def changes(profile: Any, row: Mapping[str, Any]) -> bool:
    """Is this another revision of a goal that the agent here was given already? It may be at work on the old words,
    so where it cannot be set at once it goes as a line at once: no wait of 15 minutes, and no turn in a queue."""
    from .goal_delivery import Deliveries
    box = Deliveries(profile.dir)
    return int(row["revision"]) > 1 and box.path.exists() and box.was_typed(str(row["goal_id"]))


def _replaces(profile: Any, standing: str, goal_id: str, revision: int) -> bool:
    """Is what stands there an earlier revision of this very goal, given by us?"""
    goal, _, was = _ours(profile).get(standing, "").rpartition(":")
    return bool(goal) and goal == goal_id and was.isdigit() and int(was) < revision


def _ours(profile: Any, session: str = "") -> dict[str, str]:
    """The texts given natively, by what they are: text → «goal:revision». Of one `session`, or of all."""
    rows = _read(Path(profile.dir) / GIVEN)
    return {row["text"]: key for key, row in rows.items() if isinstance(row, dict) and isinstance(row.get("text"), str) and row["text"]
            and (not session or row.get("session", session) == session)}


def note(profile: Any, goal_id: str, revision: int, given: str, why: str = "", said: str = "") -> None:
    """Which way a goal went, and why not natively: for its `goal.ack` and `collab goal show`. `said`: the text, of a native one,
    with the session that it was given to."""
    path = Path(profile.dir) / GIVEN
    session = _read(Path(profile.dir) / SESSION).get("session") if given == "native" else None
    rows = _read(path)
    rows.pop(f"{goal_id}:{revision}", None)
    rows = dict([*list(rows.items())[-KEPT + 1:], (f"{goal_id}:{revision}", {
        "why": "native" if given == "native" else why, "text": said, "at": time.time(),
        **({"session": session} if isinstance(session, str) else {})})])
    with contextlib.suppress(OSError):
        _write(path, rows)


def went(profile: Any, goal_id: str, revision: int) -> str:
    """The word for how it was given (`goal_evidence.GIVEN`); "" for one that was not given here."""
    row = _read(Path(profile.dir) / GIVEN).get(f"{goal_id}:{revision}")
    return row["why"] if isinstance(row, dict) and words(row.get("why")) else ""


def stands_still(profile: Any) -> str:
    """«goal:revision» of ours that is set and not met while its agent is idle: Claude Code paused it, after nine
    checks, or somebody interrupted it. It goes on when somebody writes to that agent. "" for none. Blocking."""
    ours = _ours(profile)
    path, _ = record(profile) if ours else (None, "")
    try:
        found = state(path) if path is not None else {}
    except OSError:
        return ""
    return ours.get(found["goal"], "") if found.get("idle") and not found["met"] else ""


def mark_still(profile: Any, key: str) -> None:
    """Keep which one stands still, for whoever looks (`still`)."""
    path = Path(profile.dir) / GIVEN
    rows = _read(path)
    now = {k: ({**row, "still": True} if k == key else {n: v for n, v in row.items() if n != "still"}) if isinstance(row, dict) else row
           for k, row in rows.items()}
    if now != rows:
        with contextlib.suppress(OSError):
            _write(path, now)


def still(profile: Any) -> list[dict[str, Any]]:
    """The goals of ours that stand still in their agent, for NEEDS YOU: id and revision, never a word of one."""
    return [{"goal_id": key.rpartition(":")[0], "revision": int(key.rpartition(":")[2])}
            for key, row in _read(Path(profile.dir) / GIVEN).items()
            if isinstance(row, dict) and row.get("still") is True and row.get("text") and key.rpartition(":")[2].isdigit()]


# -- the pane --------------------------------------------------------------------------------------------

def _pane(profile: Any) -> str:
    from . import thread_binding
    bound = thread_binding.load(profile)
    return str(bound["target"].get("pane") or "") if bound else ""


def _type(profile: Any, line: str, runner: Any = None) -> tuple[bool, str]:
    """Type a command into the bound pane, if it is Claude Code's at this moment. (typed at all, what tmux said)."""
    from .. import wake
    from . import thread_binding
    bound = thread_binding.load(profile)
    target = bound["target"] if bound else {}
    if target.get("adapter") != "tmux-pane" or target.get("command") != "claude" or not line.startswith("/goal "):
        return False, "not Claude Code's pane"
    held, why = wake.pane_holds_an_agent(target["pane"], runner, expect_pid=str(target["pid"]), expect_command="claude",
                                         expect_stamp=str(target.get("stamp") or ""))
    if not held:
        return False, why
    code, why = wake.send_keys(target["pane"], line, program="claude", runner=runner)
    return code == 0 or why.startswith("typed"), why        # typed and left in the prompt is typed: not twice


def give(profile: Any, condition: str, *, runner: Any = None, within: float = SHOWS_WITHIN) -> str:
    """Set it: "arrived" once the record has a goal with EXACTLY this text, "not_now" if nothing was typed, and
    "unseen" if it was typed and the record does not show it. Asked again here, just before: the person at that pane
    may have begun something, or set a goal of theirs, since `way` looked. Blocking."""
    path, _ = record(profile)
    try:
        about = _ours(profile).get(condition, "")
        stands = found(profile, path, about) if path is not None else {"idle": False, "goal": "", "met": True}
    except OSError:
        return "not_now"
    goal_id, _, revision = about.rpartition(":")
    if not stands["met"]:
        if stands["goal"] == condition:
            return "arrived"
        if not revision.isdigit() or not _replaces(profile, stands["goal"], goal_id, int(revision)):
            return "not_now"
    elif not stands["idle"]:
        return "not_now"
    typed, _ = _type(profile, f"/goal {condition}", runner)
    if not typed:
        return "not_now"
    until = time.monotonic() + within
    while time.monotonic() < until:
        with contextlib.suppress(OSError):
            if state(path)["goal"] == condition:
                return "arrived"                            # met already, too: a short one can be
        time.sleep(0.25)
    return "unseen"


def clear(profile: Any, condition: str, *, runner: Any = None, within: float = CLEARS_WITHIN) -> bool:
    """End OUR goal, if it is the one that is set, whether its agent works or not: asked again here, just before. The
    daemon's beat waits for this, so not for long: one not seen to be cleared is looked at again."""
    path, _ = record(profile)
    if path is None or condition not in _ours(profile):
        return False
    try:
        found = state(path)
        if found["met"] or found["goal"] != condition or not _type(profile, "/goal clear", runner)[0]:
            return False
        until = time.monotonic() + within
        while time.monotonic() < until:
            if state(path)["met"]:
                return True
            time.sleep(0.25)
    except OSError:
        pass
    return False


def over(profile: Any) -> str:
    """A goal of ours that is still set and is cancelled, replaced or let go of; or REPORTED, once its agent is idle:
    Claude Code clears one it finds met by itself, but one it had paused, or whose report was made elsewhere, stood
    there for good, and every later goal of the user's waited behind it (review R26-1). "" for none. Blocking."""
    from .goal_delivery import SUPERSEDED, Deliveries
    # OF THIS SESSION ONLY: one given before a `/clear` is not set here, and stands there still. Forgotten as «set
    # nowhere», it was the person's own when they came back to it with `/resume`, and was never cleared (R26-9).
    here = _read(Path(profile.dir) / SESSION).get("session")
    ours, box = _ours(profile, here if isinstance(here, str) else ""), Deliveries(profile.dir)
    if not ours or not box.path.exists():
        return ""
    # ASKED OF THE STORE FIRST: the record may be megabytes, and this is asked every few seconds.
    of = {said: (goal, int(revision)) for said, key in ours.items() for goal, _, revision in [key.rpartition(":")]}
    ended = {said for said, (goal, revision) in of.items() if (why := box.ended(goal, revision))
             # ITS OWN NEXT REVISION TAKES ITS PLACE, and is set over it. Cleared first, the agent was at work with
             # no goal, and the change waited for the end of that work after all.
             and not (why == SUPERSEDED and (box.latest(goal) or {}).get("state") in ("pending", "typing"))}
    done = {said for said, about in of.items() if said not in ended and box.done(*about)}
    path, _ = record(profile) if ended or done else (None, "")
    if path is None:
        return ""
    try:
        found = state(path)
    except OSError:
        return ""
    standing = "" if found["met"] else found["goal"]
    _forget(profile, (ended | done) - {standing})
    return standing if standing in ended or standing in done and found["idle"] else ""


def _forget(profile: Any, texts: set[str]) -> None:
    """These are over and no longer set anywhere: nothing is left to clear, or to look for."""
    if not texts:
        return
    path = Path(profile.dir) / GIVEN
    rows = {key: {**row, "text": ""} if isinstance(row, dict) and row.get("text") in texts else row
            for key, row in _read(path).items()}
    with contextlib.suppress(OSError):
        _write(path, rows)


__all__ = ["clear", "give", "note", "over", "record", "remember", "stands_still", "state", "still", "switched_off", "text", "way", "went"]
