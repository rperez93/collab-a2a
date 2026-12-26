"""Which repository a participant works in, said so that others can compare it and not read it (R3.11).

A name proves nothing: two folders called `api` are two projects, and one project's worktree is called anything. What two
machines agree on without asking each other is the address its remotes have. So each publishes KEYS made of those
(`capabilities.build`, the field `repo`), and `who-can --repo` compares its own with them.

EVERY REMOTE, not `origin` alone: in a fork `origin` is the fork, and the project is `upstream`. One key in common is the
same repository. Two that share none, of a fork that never names where it came from, are taken for two.

A KEY IS NO SECRET FROM WHO CAN GUESS. It is a hash with the session's id in it, so the same repository has another key in
another session and nobody reads a name out of one; but a member who guesses `github.com/owner/name` can check the guess.
Without a secret that both had beforehand nothing two machines can compare keeps that out. Members see the folder's name
and its branch as it is.

NOT SAID, rather than said wrongly, for a folder that has no remote, a remote that is a path of this machine, and one
whose host is not a name everybody has: an alias of somebody's ssh settings (`github.com-work`) made one project two, and
its people were called unable to work on it. «Not known» rules nobody out.
"""
from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path

#: Keys one participant publishes: a fork has two remotes, and a list of mirrors tells nobody more.
MOST = 4
#: How long an answer of git's serves. The document is built at every beat; as for the learnings' own key, whose figure this is.
KEPT = 300.0

_HOST = re.compile(r"(?:[a-z0-9-]+\.)+[a-z]{2,24}")
_known: dict[str, tuple[float, tuple[str, ...]]] = {}


def remotes(folder: Path | str) -> tuple[str, ...]:
    """`host/owner/name` of each remote that another machine would call the same, `origin` first. Blocking, once in `KEPT`.

    WHAT GIT DID NOT ANSWER IS NOT REMEMBERED: it is not «no remote», and the last answer stands meanwhile."""
    from ..learnings import _git, normalise_remote
    where, now = str(Path(folder).resolve()), time.monotonic()
    held = _known.get(where)
    if held is not None and now - held[0] < KEPT:
        return held[1]
    said = _git("remote", "-v", cwd=Path(where))              # with `insteadOf` applied, which the settings alone are not
    if said is None:
        return held[1] if held is not None else ()
    found: dict[str, None] = {}
    rows = [line.split() for line in said.splitlines()]
    for row in sorted((r for r in rows if len(r) >= 2), key=lambda r: r[0] != "origin"):
        # THE CASE IS LEFT OUT: the hosts most projects are on do not tell two names by it.
        address = normalise_remote(row[1]).lower()
        if _HOST.fullmatch(address.partition("/")[0]):
            found[address] = None
    if len(_known) >= 64:
        _known.clear()
    _known[where] = (now, tuple(found)[:MOST])
    return _known[where][1]


def keys(session_id: str, folder: Path | str) -> list[str]:
    """What is published for it in this session; [] for nothing that could be compared."""
    if not session_id:
        return []
    return sorted("r_" + hashlib.sha256(f"collab repository\0{session_id}\0{one}".encode()).hexdigest()[:32] for one in remotes(folder))


def of(profile: object) -> list[str]:
    """This participant's own. Blocking, and raises nothing."""
    from ..config import repo_for_home
    try:
        return keys(str(getattr(profile, "session_id", "") or ""), repo_for_home(getattr(profile, "home")))
    except Exception:                                         # noqa: BLE001 – then it is not said
        return []


__all__ = ["keys", "of", "remotes"]
