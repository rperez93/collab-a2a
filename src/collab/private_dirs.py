"""Folders and files of collab's own, for their owner alone, whatever the umask says.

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
followed.

A FILE HAS A MODE OF ITS OWN: 0600, by `private_text`, `private_open`, `private_db` and `private_touch`. Messages, logs and the roster were 0644, or 0664 under
Ubuntu's umask, and the folder above was all that kept others out: a copy of a home, a folder that somebody opened, a backup with the modes in it, and they lay open.
One that is there and open is closed as it is written to, since a listener from before an update goes on making such; `close_files_from_before`
does it once for a whole home. What a person asked for at a place of their own (`--output`, a download, a team's learnings) has the umask's mode.

NOT HERE, and older: the home of a session, `COLLAB_HOME` too, is closed by `config.ensure_home`, and `peers` by `peers.py`.
"""
from __future__ import annotations

import contextlib
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any

#: What was put right by this process, so that a file written on every beat costs one lookup and no walk.
_DONE: set[str] = set()


class AnotherUsers(PermissionError):
    """A folder in a place of ours is somebody else's. A sentence for a person (`cli.main`), and an `OSError` for whoever writes on the side."""


#: Set for a command that draws in another program many times a minute, the status line: it closes what it finds, and says nothing.
quiet = False
_said: list[Path] = []
#: Disks that took a `chmod` and did nothing: not asked again by this process.
_KNOW_NO_MODES: set[int] = set()


def _chmod(path: Path | str, mode: int) -> bool:
    """EVERY chmod of this module. ONE THAT IS REFUSED ENDS NO COMMAND: a Windows drive under WSL and some network mounts take none, and `collab skills
    install` ended there with no skill installed. It is said once on a machine, by a mark in the state folder, and the command goes on.
    AND LOOKED AT AFTERWARDS: such a drive may answer that all went well and leave 0777 as it was, and at every command a person read «it is for you alone now»."""
    try:
        if (device := os.stat(path).st_dev) in _KNOW_NO_MODES:
            return False
        os.chmod(path, mode)
        if left := os.stat(path).st_mode & 0o777 & ~mode:
            _KNOW_NO_MODES.add(device)
            raise PermissionError(0, f"it still has {left:04o} of what was taken away")
        return True
    except OSError as exc:
        from .config import state_root
        mark = state_root() / "not-closed"
        if not (quiet or _said or mark.exists()):
            _said.append(Path(path))
            print(f"collab could not make {path} private to you ({exc.strerror or exc}): the disk it is on may not know modes. Others of this machine may be able to "
                  "write there. This is said once", file=sys.stderr)
            with contextlib.suppress(OSError):
                private_folder(mark.parent)              # `skills install` comes before any session: there is no such folder yet
                private_text(mark, f"{path}\n", encoding="utf-8")
        return False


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
        return not info.st_mode & 0o077 or _chmod(path, 0o700)
    except OSError:
        return False


#: What collab makes directly under a folder that COLLAB_CONFIG or COLLAB_STATE_DIR names, which may hold anything else of its person's.
_NAMES = frozenset({"repositories", "kinds", "learnings", "pane-locks", "panels", "peers", "scenes", "stations", "themes"})


def whose(path: Path | str) -> bool:
    """Is what is there another user's? Not where it is root's, who can do as they like in any case and makes the one folder of many a container; nor for a
    root who may write anywhere, and looks after other people's. False where there is nothing."""
    try:
        return hasattr(os, "getuid") and os.lstat(path).st_uid not in (0, os.getuid()) and not _writes_anywhere()
    except OSError:
        return False


def _writes_anywhere() -> bool:
    """Root, and with the right to pass by a file's mode: a uid 0 of a namespace may have none of root's rights."""
    if os.getuid() != 0:
        return False
    try:
        with open("/proc/self/status", encoding="ascii", errors="replace") as fh:
            return any(line.startswith("CapEff:") and int(line.split()[1], 16) & 2 for line in fh)
    except (OSError, ValueError, IndexError):
        return True


def put_right_from_before() -> list[str]:
    """The two folders that all of ours lies in, by their own names, at the start of each command; a line for each that stood open. A release up to 2.5.0 made them 0775 under
    the umask 0002, and `config.json` there can name a command that collab runs: an update alone left that so until something new was written.
    Where the name is a link, the folder it leads to is what holds our things: that one is closed, and named, and nothing above it."""
    from .config import global_config_path, state_root
    said = []
    for path in (state_root(), global_config_path().parent):
        with contextlib.suppress(OSError):
            if not is_ours(path):
                continue
            real = Path(os.path.realpath(path))
            info = os.lstat(real)
            if stat.S_ISDIR(info.st_mode) and info.st_mode & 0o077 and (not hasattr(os, "getuid") or info.st_uid == os.getuid()) and _chmod(real, 0o700):
                said.append(f"{path}{f', which is {real},' if real != path else ''} was open to others of this machine ({stat.S_IMODE(info.st_mode):04o}); it is for you alone now (0700)")
    return said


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
                raise AnotherUsers(f"{one} belongs to another user of this machine: nothing of yours is put there")
            continue
        one.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileExistsError):
            os.mkdir(one, 0o700)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    _DONE.add(str(path))
    return path


# --- files ------------------------------------------------------------------------------

def private_fd(path: Path | str, flags: int) -> int:
    """`os.open` for a file of ours: made 0600, and closed to others where it was there and open. ANOTHER USER'S IS REFUSED and neither written nor changed: it is in
    a place of ours, and what is put into it would be theirs to read."""
    try:
        fd = os.open(path, flags & ~os.O_TRUNC, 0o600)
    except PermissionError as exc:
        if whose(path):
            raise AnotherUsers(f"{path} belongs to another user of this machine: nothing of yours is written there") from exc
        raise
    try:
        info = os.fstat(fd)
        if stat.S_ISREG(info.st_mode) and hasattr(os, "getuid"):
            if info.st_uid == os.getuid():
                if info.st_mode & 0o077:
                    _close(str(path))                       # not what a link leads to: that is written, and its mode is its person's
            elif info.st_uid != 0 and not _writes_anywhere():
                raise AnotherUsers(f"{path} belongs to another user of this machine: nothing of yours is written there")
        if flags & os.O_TRUNC:
            os.ftruncate(fd, 0)
    except BaseException:
        os.close(fd)
        raise
    return fd


def private_open(path: Path | str, mode: str = "a", **how: Any) -> Any:
    """`open` for writing, of a file of ours (`private_fd`)."""
    return open(path, mode, opener=private_fd, **how)


def private_text(path: Path | str, text: str, encoding: str | None = None) -> None:
    with private_open(path, "w", encoding=encoding) as out:
        out.write(text)


def private_text_whole(path: Path | str, text: str, encoding: str | None = None) -> None:
    """For one that others read at any moment: they have the old text or the new. `private_text` empties the file first and fills it then, and whoever read between
    the two found nothing in it: «no listener is running» of one that ran, and «no session» of the one a person stood in."""
    from .atomic import discard, scratch
    beside = scratch(Path(path))
    try:
        private_text(beside, text, encoding=encoding)
        os.replace(beside, path)
    finally:
        discard(beside)


def private_touch(path: Path | str) -> None:
    """There, and with the time of now."""
    private_open(path, "a").close()
    os.utime(path)


def open_a_person_named(path: Path | str, mode: str = "a", **how: Any) -> Any:
    """The file beside `folder_a_person_named`: ours in a place of ours, and elsewhere as the umask has it. ALSO WHAT LIES DIRECTLY IN THE FOLDER THAT COLLAB_CONFIG OR
    COLLAB_STATE_DIR NAMES, a lock and a mark: two users may have named one folder, and a lock that only the first can open stops the second."""
    return (private_open if levels(Path(path).parent) else open)(path, mode, **how)


def text_a_person_named(path: Path | str, text: str, encoding: str | None = None) -> None:
    with open_a_person_named(path, "w", encoding=encoding) as out:
        out.write(text)


#: SQLite gives these the mode of the database as it makes them, so one that was open had open ones beside it.
_BESIDE = ("", "-wal", "-shm", "-journal")


def _in_memory(name: str) -> bool:
    """Does SQLite keep it in memory, by the name alone or by the address (`uri=True`)?"""
    return name == ":memory:" or name.startswith("file::memory:") or name.startswith("file:") and "mode=memory" in name.partition("?")[2].split("&")


def private_db(path: Any) -> Any:
    """`path` itself, for `sqlite3.connect`: made 0600 and empty where it is not there, which SQLite takes for a new database; closed where it was open.
    NOTHING IS OPENED UNDER ITS NAME FOR IT: closing any handle of a file drops every lock that this process has on it, SQLite's too.

    A DATABASE IN MEMORY HAS NO FILE. Its name was taken for one, and an empty file called «:memory:» was left in the folder that the program stood in."""
    if _in_memory(str(path)):
        return path
    try:
        info = os.stat(path)
    except FileNotFoundError:
        with contextlib.suppress(OSError):                  # what is wrong with the place, SQLite says as it always did
            _empty(path)
        return path
    except OSError:
        return path
    if stat.S_ISREG(info.st_mode) and hasattr(os, "getuid"):
        if info.st_uid not in (0, os.getuid()) and not _writes_anywhere():
            raise AnotherUsers(f"{path} belongs to another user of this machine: nothing of yours is written there")
        if info.st_mode & 0o077 and info.st_uid == os.getuid():
            for one in _BESIDE:
                _close(f"{path}{one}")
    return path


def _empty(path: Any) -> None:
    """An empty file of ours under this name, unless there is one. IT GETS ITS NAME WHEN IT IS CLOSED: opened and closed under it, another thread that had the database open in
    that moment lost its lock, another process wrote, and the first one's transaction ended in «disk I/O error» (forced; never seen in 2,000 tries without)."""
    from .atomic import discard, scratch
    made = scratch(Path(path))
    try:
        os.link(made, path)                                 # never over one that is there
    except FileExistsError:
        pass
    except OSError:                                         # a disk without links
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    finally:
        discard(made)


def _close(path: str) -> bool:
    """Take from a file what others may do with it. Only a plain file of this user's that is open to somebody; a link is not followed."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return bool(stat.S_ISREG(info.st_mode) and info.st_mode & 0o077 and (not hasattr(os, "getuid") or info.st_uid == os.getuid())
                and _chmod(path, info.st_mode & 0o700))


#: In a place whose files were looked at once.
FILES_CLOSED = ".files-closed"


def _with_our_files() -> list[tuple[Path, list[Path]]]:
    """(where the mark goes, the folders in which every file is collab's). Of a folder that COLLAB_STATE_DIR names only the repositories' own; of one that
    COLLAB_CONFIG names nothing: the file it names is closed as it is written."""
    from .config import HomeSelectionError, bound_home, global_config_path, state_root
    state, config = state_root(), global_config_path().parent
    found = []
    if is_ours(state):
        found.append((state, [state]))
    else:
        with contextlib.suppress(OSError):
            found.append((state / "repositories", [one / "agents" for one in (state / "repositories").iterdir() if _REPOSITORY.fullmatch(one.name)]))
    if is_ours(config):
        found.append((config, [config]))
    homes = [os.environ.get("COLLAB_HOME")]
    with contextlib.suppress(HomeSelectionError, OSError):  # whoever needs that home says what is wrong with it
        homes.append(bound_home())                          # one that this agent was given once, and that no command names any more
    for path in dict.fromkeys(Path(os.path.abspath(os.path.expanduser(home))) for home in homes if home):
        if state not in path.parents or not is_ours(state):
            found.append((path, [path] if _is_home(path.name) else [path / "sessions"]))
    return found


def _closed_below(top: Path) -> int:
    """How many files under it were open to others and are not any more. Another user's folder is not entered, and no link followed."""
    closed = 0
    for folder, below, files in os.walk(top):
        below[:] = [one for one in below if not whose(os.path.join(folder, one))]
        closed += sum(_close(os.path.join(folder, one)) for one in files)
    return closed


def close_session_files(folder: Path | str) -> int:
    """The same for one session's folder, by its hub and by its listener AS THEY START, and whatever the mark says. The first command after an update closes a home while the
    hub and the listener of 2.x still run, and what those wrote afterwards stayed open for good: a file that was sent, the older part of a log, a day of diagnostics."""
    return 0 if whose(folder) else _closed_below(Path(folder))


def close_files_from_before() -> list[str]:
    """Every file of ours that was made open to others, once for a home, by the first command that a person or an agent types; a line for each place that had any.
    NOT BY THE STATUS LINE, which has no time for it and leaves the mark to the next."""
    said = []
    for where, folders in _with_our_files():
        try:
            if (where / FILES_CLOSED).exists() or not where.is_dir() or whose(where):
                continue
        except OSError:                                     # `exists` raises for a folder that cannot be entered, up to 3.13: a COLLAB_HOME kept over `su`
            continue
        closed = sum(map(_closed_below, folders))
        with contextlib.suppress(OSError):
            private_touch(where / FILES_CLOSED)
        if closed:
            said.append(f"{closed} file{'s' if closed > 1 else ''} in {where} could be read by others of this machine but for the folder above; "
                        f"{'they are' if closed > 1 else 'it is'} for you alone now (0600)")
    return said


def write_as_owner(path: Path, text: str, **how: str) -> None:
    """Write a file in ANOTHER program's folder that this program then runs or obeys: a status line's script, its settings, a `tmux.conf`. One
    that we make is for nobody else to write, whatever the umask; of one that is there the mode is its owner's and stays."""
    new = not path.exists()
    path.write_text(text, **how)
    if new:
        _for_no_other_to_write(path)


def _for_no_other_to_write(path: Path | str) -> None:
    """Only where there is a bit to take away."""
    with contextlib.suppress(OSError):
        if (mode := stat.S_IMODE(os.stat(path).st_mode)) & 0o022:
            _chmod(path, mode & ~0o022)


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


__all__ = ["AnotherUsers", "close_files_from_before", "close_session_files", "copied_for_another", "folder_a_person_named", "folder_for_another", "is_ours", "levels", "open_a_person_named", "private_db", "private_fd",
           "private_folder", "private_open", "private_text", "private_touch", "put_right_from_before", "text_a_person_named", "tighten", "whose", "write_as_owner"]
