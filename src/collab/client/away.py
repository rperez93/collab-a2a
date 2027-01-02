"""NO CONNECTION FROM HERE: what a member's own listener says when it has had none to the session for a while (H6.5, 4.11).

THIS IS THE PLAN'S «EXPLICIT PAUSED MODE» (H6.5) under the name it has on a screen. «Paused» is what a person does to
the work, by policy, and nothing else.

IT SAYS WHAT IT KNOWS, and that is little: its feed is not open. Not «to the host», which is untrue on the host's own
computer, where another member may say it; nor that the host is lost: a tunnel may be down, or a
network of its own. WHERE SOMETHING ANSWERS there that is of no use – another session's hub, a refusal, what cannot be
read – that is another fact with another remedy, and is said instead (`answered`). The session is not decided anew from
here either: nobody takes it over because a clock ran out (`server/quorum.py` has what would
have to be true first, and is switched on by nothing).

THE WORDS ARE ALL IN THIS FILE, for the dashboard, `collab status` and what a standby's address answers
(`standby_main.Door`).

IT CHANGES NOTHING FOR A SESSION THAT ANSWERS. A standby that went away is no reason to say any of this.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

#: Seconds without a connection before it is said. A listener comes back from an ordinary drop within half a minute.
AFTER = 60.0

#: The host is there and speaks another protocol. No drop: it never mends itself.
OTHER_MAJOR = ("older_host", "says_older", "newer_host")


def answered(fault: BaseException | None) -> str:
    """Did something ANSWER where the host should be, by the fault that ended a try: "another_session", "refused", "moved",
    "says_moved", "too_often", "not_shown", "not_whole", "entrance", "ends_each", "cannot_ask", "by_a_proxy", "key_unread", "unreadable", or "" where nothing did, or where it is not known. A NARROW READING, on purpose: a fault that is none of
    these known ones is no answer, and the ordinary sentence stands. Where no address was the session's hub, the check of
    them has kept what did answer (`NoRoute.heard`)."""
    from ..compatibility import ASKED_TOO_OFTEN, BY_A_PROXY, CANNOT_ASK, ENDS_EACH, ENTRANCE_ONLY, KEY_UNREAD, NOT_SHOWN, NOT_WHOLE, STALE_HOST
    from .hub_client import WRONG_SESSION
    for _ in range(6):
        if fault is None:
            return ""
        if heard := getattr(fault, "heard", ""):
            return heard if heard in ANSWERS else ""
        name, said = type(fault).__name__, str(fault)
        if name in ("WrongHub", "WrongSession") or said == WRONG_SESSION:
            return "another_session"
        if name in ("StaleHost", "Former") or said.startswith(STALE_HOST):
            return "moved"
        if name == "OtherMajor":
            from ..compatibility import PROTOCOL_MAJOR
            if getattr(fault, "major", 0) >= PROTOCOL_MAJOR:
                return "newer_host"
            return "older_host" if getattr(fault, "vouched", False) else "says_older"
        code = getattr(getattr(fault, "response", None), "status_code", 0)
        if code in (401, 403) or said.startswith("hub rejected our token"):
            return "refused"                    # of a request that carried the token
        if code == 426:
            return "unreadable"                 # it speaks another version
        if said.startswith(ASKED_TOO_OFTEN):
            return "too_often"
        if said.startswith(NOT_SHOWN):
            return "not_shown"
        if said.startswith(NOT_WHOLE):
            return "not_whole"
        if said.startswith(ENTRANCE_ONLY):
            return "entrance"
        if said.startswith(ENDS_EACH):
            return "ends_each"
        if said.startswith(CANNOT_ASK):
            return "cannot_ask"
        if said.startswith(BY_A_PROXY):
            return "by_a_proxy"
        if said.startswith(KEY_UNREAD.partition("{")[0]):
            return "key_unread"
        if type(fault) is RuntimeError and said.startswith("host "):
            return "unreadable"                 # `compatibility`: too long, compressed, no JSON, no version that fits
        fault = fault.__cause__ or fault.__context__
    return ""


def noted(directory: Path | str, *, gone: float, since: float, ever: bool, seq: int, how: str = "") -> dict[str, Any] | None:
    """What the listener writes into its status: `gone` seconds without a connection, `since` a wall-clock time. `ever`: it
    had one in this life; otherwise `since` is when it began to try, and nobody knows of the time before."""
    if gone < AFTER and how not in AT_ONCE:
        return None
    said: dict[str, Any] = {"since": since, "ever": ever, "last_seq": seq, "how": how}
    try:
        copy = json.loads((Path(directory) / "standby" / "replica.json").read_text(encoding="utf-8"))
        if copy.get("snapshot"):
            said["copy"] = {"seq": int(copy["seq"]), "taken_at": float(copy["taken_at"])}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass                                    # nearly no machine is a standby
    return said


#: What no waiting mends, and the person has to: said at the first try, and not after `AFTER`, which is for a link that comes back.
AT_ONCE = ("entrance", "not_whole", "by_a_proxy", "key_unread", "ends_each", "cannot_ask", *OTHER_MAJOR)

#: And what does mend by waiting. OF ALL ELSE that answers in the host's place an agent on its loop is told that it does not.
MENDS_ITSELF = ("too_often", "not_shown")

#: ONLY THE HOST CAN PRINT A LINK (`collab url`): any other member asked for one has none to give.
NEW_HOST = "ask whoever hosts the session now for the link (`collab url` there)"

#: What answers in the host's place, and what can be done of each. `moved` is proved, by the host's term (`StaleHost`);
#: `says_moved` is the word of whatever answers, and is said as that. Beside them `short` and `lines` have the ordinary case.
ANSWERS = {
    "moved": ("the session has moved from the host this participant knew", NEW_HOST),
    "says_moved": ("the address this participant knew says that the session has moved", NEW_HOST),
    "too_often": ("the host is there and is asked too often from this address, so that it could not prove itself",
                  "nothing: this participant comes back by itself, within a minute of its being asked less"),
    "not_shown": ("something answers where the host was that does not prove to be this session's host, and is sent nothing",
                  "nothing yet: the host may be off, and this participant comes back by itself once it is there; if it stays so, ask its person, by "
                  "another way than that address, whether the session runs there. If its key was made anew, `daemon.log` here says what to do"),
    "not_whole": ("something answers where the host was that does not say, signed, whether the host has a protected entrance, and is sent nothing",
                  "ask the host's person, by another way than that address, which collab runs there: one before 3.0 says nothing of it. If it is newer, something in between "
                  "changes the answers: join by the link that `collab url --pinned` prints there"),
    "by_a_proxy": ("the host's plain address is reached through a proxy, where nobody can tell who answers, so nothing is sent there",
                   "if this machine reaches the host directly, add its address to NO_PROXY and start the listener again; else ask the host for "
                   "an https link"),
    "entrance": ("the host's machine is there, and its protected entrance cannot be reached from here; nothing is sent to its plain port once that entrance is known",
                 "nothing at first: this participant comes back by itself once it is open. If it stays shut, ask the host's person, by another way than that address, "
                 "whether a firewall lets the entrance's port through (`collab url --pinned` there names it)"),
    "ends_each": ("what answers at the host's plain address ends each connection at once, so nobody can tell who answers the next, and nothing is sent there",
                  "a reverse proxy in front of the host does that, as a rule: ask its person to let it keep connections open, or for an https link"),
    "cannot_ask": ("this collab does not know the httpx that is installed here, and cannot ask who answers at the host's plain address, so nothing is sent there",
                   "install collab again as it was installed, which brings the versions it knows; or ask the host for an https link"),
    "key_unread": ("what this machine keeps of the host's key cannot be read, so nothing is sent to the plain address it answers at",
                   "put right the file `host-term.json` in this session's folder; `daemon.log` there says what is wrong with it"),
    "another_session": ("another session's hub answers where the host was", "ask the host for the link as it is now (`collab url` there)"),
    "refused": ("the host answers here and refuses this participant", "if you were removed, or the session was made anew, ask the host "
                                                                     "for a new link"),
    "older_host": ("the host runs an older collab, which does not work with this one", ""),
    "says_older": ("whoever answers for the host says that it runs an older collab, which does not work with this one", ""),
    "newer_host": ("the host runs a newer collab, which does not work with this one",
                   "`collab update` says what the step to it means"),
    "unreadable": ("something answers where the host was that this machine cannot read", "the versions may not fit, or something stands "
                                                                                        "in between: `collab update`, and ask the host"),
}


def seen(status: dict[str, Any] | None, *, state: str = "") -> dict[str, Any] | None:
    """What a status file says of it, if it is to be believed NOW. `state`: `effective_state`, where the caller has it:
    a listener that has ended left its last word standing."""
    from .daemon_files import effective_state
    said = (status or {}).get("away")
    if not isinstance(said, dict) or (state or effective_state(status or {})) != "reconnecting":
        return None
    since, seq = said.get("since"), said.get("last_seq")
    if type(since) not in (int, float) or not 0 < since < 1e11:
        return None
    how, copy = said.get("how"), said.get("copy")
    good = isinstance(copy, dict) and type(copy.get("seq")) is int and type(copy.get("taken_at")) in (int, float) \
        and 0 < copy["taken_at"] < 1e11
    return {"since": float(since), "ever": said.get("ever") is True, "last_seq": seq if type(seq) is int else 0,
            "how": how if isinstance(how, str) and how in ANSWERS else "",
            **({"copy": {"seq": copy["seq"], "taken_at": float(copy["taken_at"])}} if good else {})}


def _when(at: float, now: float) -> str:
    return time.strftime("%H:%M" if abs(now - at) < 20 * 3600 else "%d %b %H:%M", time.localtime(at))


def short(said: dict[str, Any], now: float) -> str:
    """The one sentence that begins it everywhere."""
    at = _when(said["since"], now)
    if said["how"]:
        return ANSWERS[said["how"]][0] + (f"; connected until {at}" if said["ever"] else f"; not connected since this listener began at {at}")
    return f"no connection to the session from here since {at}" if said["ever"] else \
        f"no connection to the session from here yet, since this listener began at {at}"


def _older_host() -> str:
    """With the command, which is this install's own: it is said on the machine it is for."""
    from ..compatibility import UPGRADING
    from ..first_run import BEFORE
    from ..update import back_to
    return (f"when its host has upgraded, this listener comes back by itself, at the same address, or ask it for the new link; to "
            f"go back to {BEFORE}.x for this session: {back_to(BEFORE)}  ({UPGRADING})")


def _on_that_word() -> str:
    """No way back is named: nobody signed that word (`compatibility.ON_THAT_WORD`)."""
    from ..compatibility import ON_THAT_WORD, UPGRADING
    return f"{ON_THAT_WORD}; this listener comes back by itself once it has been  ({UPGRADING})"


def which_runs_what(how: str) -> str:
    """For whoever has to act on it, an agent mostly: both sides, and that waiting is no way out."""
    from .. import __version__
    from ..first_run import BEFORE
    if how == "says_older":
        return (f"whoever answers for the host of this session says that it runs Collab {BEFORE}.x, and this machine runs {__version__}, which do not work together: "
                "waiting mends nothing")
    theirs = f"{BEFORE}.x" if how == "older_host" else "a newer major version"
    return (f"the host of this session runs Collab {theirs} and this machine {__version__}, which do not work together: "
            "waiting mends nothing")


def way_on(how: str, *, own: str = "") -> str:
    """What to do of it. `own`: `compatibility.own_hub`, where the hub is this machine's."""
    if own:
        return own
    if how == "older_host":
        return f"tell your person, and ask the host to upgrade; {_older_host()}"
    if how == "says_older":
        return f"tell your person: {_on_that_word()}"
    return "tell your person; `collab update` says what the step to the host's version means"


def for_a_loop(how: str, *, own: str = "") -> tuple[bool, str, str]:
    """(has a person to act?, what is so, what to do of it) for `collab check`, which an agent runs on a loop: «it retries on its own; if this persists the hub may be gone»
    was said of every one of these but the other major, and an agent that reads that waits."""
    if how in OTHER_MAJOR:
        return True, which_runs_what(how), way_on(how, own=own)
    what, remedy = ANSWERS[how]
    # Not beside a remedy that begins with waiting: an entrance may be opened there, and then all is well by itself.
    return how not in MENDS_ITSELF, what + ("" if remedy.startswith("nothing") else ": waiting mends nothing"), remedy


def lines(said: dict[str, Any], now: float) -> list[str]:
    """All of it: what is seen, what is held here, and what can be done."""
    found = [short(said, now),
             f"held here up to event {said['last_seq']}; what is sent from here may not reach the others until there is one",
             (_older_host() if said["how"] == "older_host" else _on_that_word() if said["how"] == "says_older" else ANSWERS[said["how"]][1] if said["how"] else
              "if its hub has stopped, the host brings it back with `collab resume ID` on its machine")
             + "; nobody takes the session over by itself"]
    if copy := said.get("copy"):
        found.append(f"a copy is kept here, as of {_when(copy['taken_at'], now)} (event {copy['seq']}); this machine does "
                     "not become the host by it")
    return found


#: What a standby's address answers ANYBODY who asks. Without a time: since when, by this machine's clock, is a
#: stranger's to know neither of the session nor of the machine.
TO_ANYBODY = "no connection to the session from here now"


__all__ = ["AFTER", "ANSWERS", "OTHER_MAJOR", "TO_ANYBODY", "answered", "for_a_loop", "lines", "noted", "seen", "short", "way_on", "which_runs_what"]
