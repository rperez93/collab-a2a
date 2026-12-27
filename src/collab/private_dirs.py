"""Folders of collab's own, for their owner alone, whatever the umask says.

UBUNTU GIVES A PERSON THE UMASK 0002, and there our folders were made 775: `mkdir(mode=0o700, parents=True)` gives its mode to the last
folder only, and most places gave none. Two things came of it (2026-12-27, on a clean Ubuntu 24.04). Whoever is in the person's group could
put a folder of their own in the place of a session's. And `client/workspace` rightly trusts no folder that others may write to, so it
found no session there, said nothing, and a bare `collab` in a second terminal offered to start a second team. With the umask 022, which every
machine it was written and tested on has, none of it shows.

THE RULE, and there is no other: THE MODE OF A FOLDER IS CHANGED ONLY WHERE THIS VERY CALL MADE IT, or where it is collab's own by its place:

  ~/.local/state/collab and ~/.config/collab            by their own names; not a folder that COLLAB_STATE_DIR or COLLAB_CONFIG names
  STATE/repositories/<64 hex digits>                    and below it agents, agents/KEY, agents/KEY/.collab…, its sessions and sessions/s_<8 hex digits>

`tighten` asks that itself, so that no caller can forget it. Everything else that was there keeps its mode, whatever lies above or below it: with
COLLAB_CONFIG=~/collab.json all of a home lies «below the config folder», and a `collab host` once closed ~/projects to those it was shared
with (found by an independent read, 2026-12-27, before any release had it). A folder that is another user's is neither changed nor trusted, and a link is not
followed. NOT HERE, and older: the home of a session, `COLLAB_HOME` too, is closed by `config.ensure_home`, and `peers` by `peers.py`.
"""
from __future__ import annotations

import contextlib
import os
import re
import stat
from pathlib import Path

#: What was put right by this process, so that a file written on every beat costs one lookup and no walk.
_DONE: set[str] = set()


_REPOSITORY, _SESSION = re.compile(r"[0-9a-f]{64}"), re.compile(r"s_[0-9a-f]{8}")


def _is_home(name: str) -> bool:
    from .config import COLLAB_DIRNAME
    return name == COLLAB_DIRNAME or name.startswith(COLLAB_DIRNAME + "-")


def _in_state(path: Path) -> tuple[str, ...]:
    """What follows `STATE/repositories` in it, where a repository's folder does; else ()."""
    from .config import state_root
    root = state_root() / "repositories"
    rest = path.relative_to(root).parts if root in path.parents else ()
    return rest if rest and _REPOSITORY.fullmatch(rest[0]) else ()


def is_ours(path: Path) -> bool:
    """Is a folder in this place collab's own, whoever made it? The rule's list, and nothing by a guess."""
    from .config import global_config_path, state_root
    if path == state_root():
        return not os.environ.get("COLLAB_STATE_DIR")
    if path == global_config_path().parent:
        return not os.environ.get("COLLAB_CONFIG")
    rest = _in_state(path)
    return bool(rest) and len(rest) <= 6 and all((
        rest[1:2] in ((), ("agents",)), len(rest) < 4 or _is_home(rest[3]), rest[4:5] in ((), ("sessions",)), len(rest) < 6 or bool(_SESSION.fullmatch(rest[5]))))


def tighten(path: Path | str) -> bool:
    """A folder that was there: 0700, if it is ours by its place and by its owner, and no link. False where it is not, and then nothing was changed."""
    try:
        info = os.lstat(path)
        if not stat.S_ISDIR(info.st_mode) or hasattr(os, "getuid") and info.st_uid != os.getuid() or not is_ours(Path(os.path.abspath(path))):
            return False
        if info.st_mode & 0o077:
            os.chmod(path, 0o700)
        return True
    except OSError:
        return False


#: What collab makes directly under a folder that COLLAB_CONFIG or COLLAB_STATE_DIR names, which may hold anything else of its person's.
_NAMES = frozenset({"repositories", "kinds", "learnings", "pane-locks", "panels", "peers", "scenes", "stations", "themes"})


def whose(path: Path | str) -> bool:
    """Is what is there another user's? Not where it is root's, who can do as they like in any case and makes the one folder of many a container; nor for
    root, who looks after other people's. False where there is nothing."""
    try:
        return hasattr(os, "getuid") and os.getuid() != 0 and os.lstat(path).st_uid not in (0, os.getuid())
    except OSError:
        return False


def put_right_from_before() -> list[Path]:
    """The two folders that all of ours lies in, once at the start of a command; which of them stood open. A release up to 2.5.0 made them 0775 under the umask 0002,
    and `config.json` there can name a command that collab runs: an update alone left that as it was until something new was written."""
    from .config import global_config_path, state_root
    stood_open = []
    for path in (state_root(), global_config_path().parent):
        with contextlib.suppress(OSError):
            if is_ours(path) and os.lstat(path).st_mode & 0o022 and tighten(path):
                stood_open.append(path)
    return stood_open


def _first(path: Path) -> Path | None:
    """From which folder on the MISSING ones are for collab alone; what is missing above it is made as the umask has it. None: no place of ours."""
    from .config import global_config_path, state_root
    from .peers import peers_dir
    chain = (path, *path.parents)
    home = next((one for one in chain if _is_home(one.name)), None)
    if home is not None and not _in_state(path):
        return home
    for root in (state_root(), global_config_path().parent, peers_dir()):
        if root in chain:
            if is_ours(root) or not root.exists():
                return root
            rest = path.relative_to(root).parts
            if rest and rest[0] in _NAMES:
                return root / rest[0]
    return next((above for one, above in zip(chain, chain[1:]) if above.name == "sessions" and _SESSION.fullmatch(one.name)), None)


def levels(path: Path) -> list[Path]:
    """Every folder from the first for collab alone down to `path`, which is the last; empty where the place is none of ours."""
    path = Path(os.path.abspath(path))
    first = _first(path)
    return [one for one in (path, *path.parents) if first is not None and (one == first or first in one.parents)][::-1]


def folder_a_person_named(path: Path | str) -> None:
    """Make a folder whose place a person may have chosen, to share it as well: the learnings of a team, a file for `--out`. In a place of ours it is
    ours; elsewhere it is made as the umask and a setgid folder above it have it."""
    if levels(Path(path)):
        private_folder(path)
    else:
        Path(path).mkdir(parents=True, exist_ok=True)


def private_folder(path: Path | str) -> Path:
    """Make `path` and what is missing above it: 0700 from the first for collab alone, and above that as `mkdir` would. Of those that are there the ones of
    THE RULE are put right, and no other is touched. Elsewhere a new `path` is 0700 too: a copy of a session in a folder that somebody named had that before. Raises what `mkdir` raises."""
    path = Path(path)
    if str(path) in _DONE and path.is_dir():
        return path
    for one in levels(path):
        if one.is_dir():
            if not tighten(one) and is_ours(one) and whose(one):
                raise PermissionError(f"{one} belongs to another user of this machine: nothing of yours is put there")
            continue
        one.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileExistsError):
            os.mkdir(one, 0o700)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    _DONE.add(str(path))
    return path


def write_as_owner(path: Path, text: str, **how: str) -> None:
    """Write a file in ANOTHER program's folder that this program then runs or obeys: a status line's script, its settings, a `tmux.conf`. One
    that we make is for nobody else to write, whatever the umask; of one that is there the mode is its owner's and stays."""
    new = not path.exists()
    path.write_text(text, **how)
    if new:
        _for_no_other_to_write(path)


def _for_no_other_to_write(path: Path | str) -> None:
    """ONLY WHERE THERE IS A BIT TO TAKE AWAY, and never at the cost of what was asked for: a Windows drive under WSL and some network mounts refuse
    every `chmod`, and `collab skills install` ended there with no skill installed."""
    with contextlib.suppress(OSError):
        if (mode := stat.S_IMODE(os.stat(path).st_mode)) & 0o022:
            os.chmod(path, mode & ~0o022)


def folder_for_another(path: Path | str) -> Path:
    """Make a folder where ANOTHER program looks, `~/.claude/skills` say, and what is missing above it. An agent does what a skill there tells it, so
    those we make are for nobody else to write; for reading they are as open as the umask has them, and one that is there stays."""
    path = Path(path)
    for one in (*reversed(path.parents), path):
        with contextlib.suppress(FileExistsError):
            if not one.exists():
                one.mkdir()
                _for_no_other_to_write(one)
    path.mkdir(parents=True, exist_ok=True)              # and says what a file in its place says
    return path


def copied_for_another(path: Path | str) -> None:
    """The same for a tree that was copied there: a copy has the modes of what it was copied from, and a checkout made under 0002 is 775."""
    for folder, _, files in os.walk(path):
        for one in (folder, *(os.path.join(folder, f) for f in files)):
            if not os.path.islink(one):
                _for_no_other_to_write(one)


__all__ = ["copied_for_another", "folder_a_person_named", "folder_for_another", "is_ours", "levels", "private_folder", "put_right_from_before", "tighten", "whose", "write_as_owner"]
