"""End this machine's station of a session, when no agent that it started still runs. (S2.6)

A station used to outlive its session: `collab kill` stopped the hub and the listener, and the station went on
until the machine stopped, with nothing that named it. So `collab kill` ends it too, and `collab remote-launch off`.

NEVER AN AGENT. Those that the station started are a person's to close: with one running the station is left as it
is, and what is said names the agents and what ends them. THE STATION DECIDES (`end_unused`), in the lock in which it
reserves a launch: asked in two steps from here, one could begin between the question and the end.

BY THE SESSION'S ID, FROM ANYWHERE. A guest's folder goes with its `kill`, so whatever is left must be ended with
nothing but the id.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, NamedTuple

from . import station_ipc

#: A station that ends stops the listeners of agents that are gone first, each within seconds.
GONE_WAIT = 15.0


class Said(NamedTuple):
    """What became of it: `ended`, `ending` (told to, and not gone yet), `agents` (some still run), `others` (it
    serves somebody here) or `stuck`."""
    state: str
    line: str
    how: str = ""


def _stamp(session_id: str) -> Any:
    from .exclusive import decode
    return decode(str(station_ipc.read_record(session_id).get("stamp") or ""))


def _others(session_id: str, home: str = "") -> list[str]:
    """Who else is in that session on this machine: a hub or a listener, but not `home`'s, nor one whose home a
    station made: those belong to the agents, which the station counts itself."""
    from .. import peers
    from .station import _station_home
    mine = Path(home).resolve() if home else None
    return sorted({p.name for p in peers.live_records(session_id)
                   if not _station_home(p.home) and (mine is None or Path(p.home).resolve() != mine)})


def _named(names: list[str]) -> str:
    from ..names import quoted
    return ", ".join(quoted(n) for n in names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")


def end(session_id: str, *, hub_ended: bool = False, home: str = "", asked: bool = True,
        listeners: bool = True) -> Said | None:
    """End it if it is unused; None where none runs. Never raises for a station that will not answer.

    `asked`: False leaves it to whoever else on this machine is in the session. `listeners`: stop those of its
    agents that are gone as well, which is for whoever leaves the session."""
    try:
        stamp = _stamp(session_id)
    except (ValueError, OSError, station_ipc.StationError):
        return None
    if not stamp or not stamp.alive():
        return None
    if not asked and not hub_ended and (names := _others(session_id, home)):
        return Said("others", f"the station that starts agents here goes on for {_named(names)}, in this session too")
    again = f"`collab kill {session_id}`"
    stuck = Said("stuck", f"the station that starts agents here (process {stamp.pid}) did not answer, and still runs",
                 f"{again} tries again")
    try:
        client = station_ipc.StationClient.connect(session_id)
        try:
            reply = client.end_unused(listeners=listeners)
        except station_ipc.StationRefused as refused:
            if refused.kind != "unknown_op":
                return stuck
            # AN OLDER COLLAB'S STATION knows only `stop`, which closes its agents: so it is asked first.
            running = [s for s in client.status()["slots"] if s.get("started_by") == "station"
                       and s.get("state") in ("reserved", "started", "joined", "orphaned")]
            reply = {"agents": running, "unseen": []}
            if not running:
                client.stop()
    except (station_ipc.StationError, OSError, KeyError, TypeError):
        return stuck if stamp.alive() else None
    if agents := reply.get("agents"):
        one = len(agents) == 1
        names = _named([str(a.get("name") or a.get("slot") or "") for a in agents])
        return Said("agents", f"{'an agent' if one else f'{len(agents)} agents'} that this machine's station started "
                    f"still {'runs' if one else 'run'}: {names}. {'It' if one else 'They'} and the station go on"
                    + (", without the session's hub" if hub_ended else ""),
                    f"close {'its pane' if one else 'their panes'}, then {again} ends the station")
    until = time.monotonic() + GONE_WAIT
    while stamp.alive():
        if time.monotonic() >= until:
            # IT ANSWERED, and stops one listener after another: «did not answer, and still runs» was not true of it.
            return Said("ending", f"the station that started agents here (process {stamp.pid}) is ending: it still stops the "
                        "listeners of agents that are gone", "`collab sessions` names it if it stays")
        time.sleep(0.05)
    if reply.get("unread"):
        return Said("ended", "the station that started agents here is ended too",
                    "its record of launches could not be read: an agent it started may still run, so no listener was "
                    "stopped; look for its window")
    unseen = [str(s) for s in reply.get("unseen") or []]
    return Said("ended", "the station that started agents here is ended too",
                f"whether an agent began in {_named(unseen)} could not be told: look for its window" if unseen else "")


def orphans() -> list[tuple[str, str]]:
    """`(session, what to do)` for each station that runs while no hub and no listener of its session does here,
    but for those of its own agents. By this machine's own records; nothing is started or ended."""
    from .workspace import station_state
    try:
        found = sorted(p.name for p in station_ipc.stations_root().iterdir() if p.is_dir())
    except OSError:
        return []
    return [(sid, f"close the panes of the agents it started, if any still run, then `collab kill {sid}`")
            for sid in found if station_state(sid) == "live" and not _others(sid)]


__all__ = ["Said", "end", "orphans"]
