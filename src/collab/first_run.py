"""What somebody who had the major before is told once, when this one first runs.

An update across a major is a step that a person took, perhaps weeks before they come
back to a session. Released 2.x versions take it without a word (`collab update`, and a
package at `collab join`), so the first word of it is said here: what no longer works
together, what is kept, and which kept session still has a host of the major before –
asked at its saved address, without a token.

ONCE A MACHINE, by a mark beside the settings. ON STDERR, since the first command may
be one whose output is read by a program. AND ONLY BY A COMMAND THAT SOMEBODY READS:
a status line, a hook or the refresh after an update would have used it up unseen.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .compatibility import PROTOCOL_MAJOR, UPGRADING
from .private_dirs import text_a_person_named

#: Beside `config.json`. No released 2.x reads it or minds it.
MARK = "first-run.json"

#: The protocol before this one, which 2.x speaks.
BEFORE = 2

#: The commands that begin or look at a session, which a person or their agent reads.
READ_BY_SOMEBODY = frozenset({"host", "join", "start", "resume", "sessions", "discover", "status", "check", "who", "send", "recv"})

#: Kept sessions that are asked, and the seconds for all of them together: it stands
#: in front of the command somebody typed. Two seconds are a slow tunnel's answer.
ASKED, WAIT = 5, 2.0


def _had_another_before(where: Path) -> bool:
    """Whether a collab from before the mark was here. NOT BY THE SETTINGS ALONE: they are
    written only when somebody changes one, and the registry of peers by every session."""
    from .peers import peers_dir
    return peers_dir().exists() or any((where / name).exists() for name in ("config.json", "update-check.json", "kinds", "stations", "themes"))


def _older_hosts(home: Path | None = None) -> tuple[list[tuple[str, str]], int]:
    """(session, host's name) of the kept sessions whose host answers as an older major; no name
    for one that is hosted here: its hub was started before the update. And how many hosts elsewhere
    were not heard: of those nothing is known, and that is said too."""
    from .client.light_http import LightError, _get
    from .compatibility import other_major
    from .config import SessionProfile
    from .protocol import EXT_PREFIX
    from .saved_sessions import saved_sessions
    found: dict[int, tuple[str, str]] = {}
    heard: set[int] = set()

    def ask(n: int, profile: Any) -> None:
        try:
            said = _get(profile, f"{EXT_PREFIX}/compatibility", maximum=64 * 1024, token=None, timeout=WAIT, deadline=WAIT)
        except (LightError, OSError, ValueError):
            return                              # nobody there now: nothing is known of its version
        heard.add(n)
        if 0 < other_major(said) < PROTOCOL_MAJOR:
            found[n] = profile.session_id, "" if profile.is_host else profile.host_name or "its host"
    asking, elsewhere = [], set()
    for n, row in enumerate(saved_sessions(home)):
        profile = SessionProfile.load_from(Path(row["home"]) / "sessions" / row["session_id"])
        if profile is not None and profile.url:
            if not profile.is_host:
                elsewhere.add(n)
            if len(asking) >= ASKED:
                continue
            asking.append(threading.Thread(target=ask, args=(n, profile), daemon=True))
            asking[-1].start()
    until = time.monotonic() + WAIT
    for one in asking:
        one.join(max(0.0, until - time.monotonic()))
    return [found[n] for n in sorted(list(found))], len(elsewhere - heard)


def lines(version: str) -> list[str]:
    from .update import back_to
    old = BEFORE
    said = [f"collab {version}: this machine had an older one. Said once:",
            f"  3.x does not work with {old}.x. The host and every guest of a session run the same one, or refuse each other.",
            "  Your settings, your team and your kept sessions are read as they are. A hub or a listener that still runs is the "
            "old one until it is started again (a host: `collab kill`, then `collab resume ID`; a guest: `collab daemon stop`, then `start`)."]
    try:
        older, unheard = _older_hosts()
    except Exception:                                         # noqa: BLE001 – a notice stops no command
        older, unheard = [], 0
    for session, host in older:
        said.append(f"  {session} is yours, and its hub still runs as {old}.x: `collab kill`, then `collab resume {session}`" if not host else
                    f"  {session}, hosted by {host}, still answers as {old}.x, by its own word: ask {host}, by another way than that address, and have it updated.")
    if unheard:
        said.append(f"  {unheard} kept session{'s' if unheard > 1 else ''} of another host's could not be asked now: whether "
                    f"{'they still run' if unheard > 1 else 'it still runs'} {old}.x is not known.")
    # WHOEVER WAS CARRIED HERE UNASKED needs it most, and has perhaps nobody up to ask: it was a link only. SAID WHATEVER A HOST ANSWERS, once, of this installation: with a host's word for its
    # version as the reason, somebody in its place could have an older collab put here (`compatibility.ON_THAT_WORD`).
    said.append(f"  To go back to the {old}.x that was here: {back_to(old)}")
    return [*said, f"  {UPGRADING}"]


def notice(command: str, *, out: Any = None) -> bool:
    """Say it if it is due. Never raises, and never holds up a command it cannot say it to."""
    if (command not in READ_BY_SOMEBODY or os.environ.get("COLLAB_BANNER") == "0" or os.environ.get("COLLAB_WORKER") == "1"
            or os.environ.get("COLLAB_FIRST_RUN") == "0"):
        return False
    try:
        from . import __version__
        from .config import global_config_path
        from .private_dirs import private_folder
        where = global_config_path().parent
        try:
            seen = json.loads((where / MARK).read_text(encoding="utf-8")).get("protocol")
        except (OSError, ValueError, AttributeError):
            seen = None
        if type(seen) is int and seen >= PROTOCOL_MAJOR:
            return False
        due = _had_another_before(where)
        # MARKED FIRST. Where it cannot be, it is not said either: it would be said at every command.
        private_folder(where)                                 # often the first thing of collab's in there: under Ubuntu's umask the group could write to it
        text_a_person_named(where / MARK, json.dumps({"protocol": PROTOCOL_MAJOR}) + "\n", encoding="utf-8")
        if due:
            print("\n".join(lines(__version__)), file=out or sys.stderr)
        return due
    except Exception:                                         # noqa: BLE001
        return False
