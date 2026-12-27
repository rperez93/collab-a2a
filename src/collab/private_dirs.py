"""Folders of collab's own, for their owner alone, whatever the umask says.

UBUNTU GIVES A PERSON THE UMASK 0002, and there our folders were made 775: `mkdir(mode=0o700, parents=True)` gives its mode to the last
folder only, and most places gave none. Two things came of it (2026-12-27, on a clean Ubuntu 24.04). Whoever is in the person's group could
put a folder of their own in the place of a session's. And `client/workspace` rightly trusts no folder that others may write to, so it
found no session there, said nothing, and a bare `collab` in a second terminal offered to start a second team. With the umask 022, which every
machine it was written and tested on has, none of it shows.

WHAT IS OURS begins at a folder that nobody but collab makes: the state root, `~/.config/collab`, a `.collab…`, or the `sessions` of a home that
somebody named. From there down each level is made 0700, and one that is there is put right. ABOVE IT NOTHING IS TOUCHED: `~/.local` and
`~/.config` belong to everybody's programs, and a `COLLAB_CONFIG` or a `COLLAB_STATE_DIR` may lie in a folder that holds other things too.
A folder that is another user's is neither changed nor trusted, and a link is not followed to change what it leads to.
"""
from __future__ import annotations

import contextlib
import os
import stat
from pathlib import Path

#: What was put right by this process, so that a file written on every beat costs one lookup and no walk.
_DONE: set[str] = set()


def _root_of(path: Path) -> tuple[Path | None, bool]:
    """(the topmost folder of ours that `path` is or lies in, may it be changed itself), or (None, False)."""
    from .config import COLLAB_DIRNAME, global_config_path, state_root
    for root, named in ((state_root(), "COLLAB_STATE_DIR"), (global_config_path().parent, "COLLAB_CONFIG"), (_peers(), "COLLAB_PEERS_DIR")):
        if path == root or root in path.parents:
            return root, not os.environ.get(named)
    chain = (*reversed(path.parents), path)
    for one, below in zip(chain, (*chain[1:], None)):
        if one.name == COLLAB_DIRNAME or one.name.startswith(COLLAB_DIRNAME + "-"):
            return one, True
        # `s_…` BELOW IT, or a person's own `~/sessions/spring` would be closed to those they share it with.
        if one.name == "sessions" and below is not None and below.name.startswith("s_"):
            return one, True
    return None, False


def _peers() -> Path:
    from .peers import peers_dir
    return peers_dir()


def tighten(path: Path | str) -> bool:
    """A folder that is there: 0700, if it is ours and no link. False where it is not, and then nothing was changed."""
    try:
        info = os.lstat(path)
        if not stat.S_ISDIR(info.st_mode) or hasattr(os, "getuid") and info.st_uid != os.getuid():
            return False
        if info.st_mode & 0o077:
            os.chmod(path, 0o700)
        return True
    except OSError:
        return False


def levels(path: Path) -> list[Path]:
    """Every folder of ours from the first down to `path`, which is the last; empty where `path` is not ours."""
    path = Path(os.path.abspath(path))
    root, itself = _root_of(path)
    if root is None:
        return []
    chain = [one for one in (path, *path.parents) if one == root or root in one.parents][::-1]
    return chain if itself else chain[1:]


def private_folder(path: Path | str) -> Path:
    """Make `path` and whatever is missing above it, ours 0700 each and the rest as `mkdir` would; and put right those of ours that are
    there. Raises what `mkdir` raises. Where the place is none we know as ours, a folder that is NEW is 0700 all the same (many callers asked for that
    themselves before), what is missing above it is as the umask has it, and one that is there stays as it is."""
    path = Path(path)
    if str(path) in _DONE and path.is_dir():
        return path
    for one in (ours := levels(path)):
        if not one.is_dir():
            one.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(FileExistsError):
                os.mkdir(one, 0o700)
        tighten(one)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if ours:
        _DONE.add(str(path))
    return path


def write_as_owner(path: Path, text: str, **how: str) -> None:
    """Write a file in ANOTHER program's folder that this program then runs or obeys: a status line's script, its settings, a `tmux.conf`. One
    that we make is for nobody else to write, whatever the umask; of one that is there the mode is its owner's and stays."""
    new = not path.exists()
    path.write_text(text, **how)
    if new:
        path.chmod(stat.S_IMODE(path.stat().st_mode) & ~0o022)


def folder_for_another(path: Path | str) -> Path:
    """Make a folder where ANOTHER program looks, `~/.claude/skills` say, and what is missing above it. An agent does what a skill there tells it, so
    those we make are for nobody else to write; for reading they are as open as the umask has them, and one that is there stays."""
    path = Path(path)
    for one in (*reversed(path.parents), path):
        with contextlib.suppress(FileExistsError):
            if not one.exists():
                one.mkdir()
                one.chmod(stat.S_IMODE(one.stat().st_mode) & ~0o022)
    path.mkdir(parents=True, exist_ok=True)              # and says what a file in its place says
    return path


def copied_for_another(path: Path | str) -> None:
    """The same for a tree that was copied there: a copy has the modes of what it was copied from, and a checkout made under 0002 is 775."""
    for folder, _, files in os.walk(path):
        for one in (folder, *(os.path.join(folder, f) for f in files)):
            if not os.path.islink(one):
                os.chmod(one, stat.S_IMODE(os.stat(one).st_mode) & ~0o022)


__all__ = ["copied_for_another", "folder_for_another", "levels", "private_folder", "tighten", "write_as_owner"]
