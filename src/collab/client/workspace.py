"""Which sessions this user has in this repository, whichever terminal asks.

A participant's state lives under `state_root()/repositories/<repo>/agents/
<agent key>/…`, and the agent key is derived from the agent's thread or, in a
plain shell, from the terminal session. That keeps two agents in one checkout
apart — and it means a NEW terminal, with a new key, cannot see the session it
opened an hour ago, so `collab` there would host a second one beside it.

This module answers «what is there for this repository» across every agent
home, from a PRIVATE INDEX per repository (`index.json` beside `agents/`),
written when a participant's daemon starts, when a guest joins and by the
station. Sessions that predate the index are found by scanning the agent
homes, so an upgrade loses nothing.

Three rules, each a test:

* **Only this OS user's.** Every directory and file read is checked with
  `lstat`/`fstat`: owned by us, not writable by group or others, not a
  symlink. Anything else is skipped, never followed.
* **Never guess.** Two candidates are returned as two. `choose` picks only
  when exactly one session remains after the caller's own filter, and
  otherwise raises `Ambiguous` carrying all of them.
* **Facts, not guesses, about liveness.** A daemon is live only if its pid
  file names a process that `is_running` confirms; a station only if its
  record's `Stamp` is alive. A socket file proves nothing.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import stat
import time
from pathlib import Path
from typing import Any

from ..config import COLLAB_DIRNAME, SessionProfile, by_an_agent, repo_root, state_root
from ..private_dirs import private_folder, tighten, whose

INDEX_NAME = "index.json"

#: Entries kept per repository. A repository hosts a handful of sessions over
#: its life; 256 is far past that, and the index is read whole.
MAX_ENTRIES = 256

#: The largest index read. 256 entries of a few hundred bytes each.
MAX_INDEX_BYTES = 256 * 1024

#: Agent homes scanned for sessions that predate the index. Bounded like the
#: peer registry: a directory with millions of entries must not cost a scan of
#: all of them.
MAX_SCAN = 512


class Ambiguous(LookupError):
    """More than one session fits; `candidates` lists them all."""

    def __init__(self, candidates: list[dict[str, Any]]) -> None:
        super().__init__(f"{len(candidates)} sessions fit; choose one explicitly")
        self.candidates = candidates


def _ours(info: os.stat_result, *, directory: bool) -> bool:
    if directory and not stat.S_ISDIR(info.st_mode):
        return False
    if not directory and not stat.S_ISREG(info.st_mode):
        return False
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        return False
    return not info.st_mode & 0o022


def _private_tree(path: Path) -> bool:
    try:
        return _ours(os.lstat(path), directory=True)
    except OSError:
        return False


def repository_dir(directory: Path | str | None = None) -> Path:
    """`state_root()/repositories/<sha of the repository root>`."""
    import hashlib
    root = repo_root(Path(directory) if directory else None)
    return state_root() / "repositories" / hashlib.sha256(os.fsencode(root)).hexdigest()


def index_path(directory: Path | str | None = None) -> Path:
    return repository_dir(directory) / INDEX_NAME


def _read_index(path: Path) -> list[dict[str, Any]]:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return []
    try:
        with os.fdopen(fd, "rb") as fh:
            if not _ours(os.fstat(fh.fileno()), directory=False):
                return []
            raw = fh.read(MAX_INDEX_BYTES + 1)
    except OSError:
        return []
    if len(raw) > MAX_INDEX_BYTES:
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        return []
    rows = data.get("sessions") if isinstance(data, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _home_of(profile_dir: Path) -> Path:
    """`<home>/sessions/<id>` → `<home>`."""
    return profile_dir.parent.parent


def record(profile: SessionProfile, *, source: str = "daemon") -> bool:
    """Put this participant's session in its repository's index. Never raises.

    Keyed by (session id, home): one entry per participant, so a host and a
    guest of the same session in one repository are two entries. Written under
    an exclusive lock on a sibling file and replaced atomically, so two daemons
    starting together lose neither entry.
    """
    try:
        home = Path(profile.home or _home_of(profile.dir)).resolve()
        workspace = Path(profile.working_path) if profile.working_path else None
        repo = repository_dir(workspace) if workspace and workspace.is_dir() else _repo_of_home(home)
        if repo is None:
            return False
        private_folder(repo)
        if not _private_tree(repo):
            return False
        entry = {"session_id": profile.session_id, "home": str(home),
                 "role": "host" if profile.is_host else "guest", "name": profile.name,
                 "participant_id": profile.participant_id,
                 "working_path": profile.working_path or "", "source": source,
                 # WHOSE IT IS, a person's or an agent's: a command in another window offers a person theirs, and never an
                 # agent's (`cli._none_in_this_terminal`). Every process of a member has the marks of whoever started it.
                 "by": "agent" if by_an_agent() else "person",
                 "recorded_at": round(time.time(), 3)}
        lock_fd = os.open(repo / "index.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            path = repo / INDEX_NAME
            known = _read_index(path)
            # AS IT WAS FIRST: a listener is started again by whoever types it, a person for their agent too.
            entry["by"] = next((row["by"] for row in known if row.get("by") in ("agent", "person")
                                and (row.get("session_id"), row.get("home")) == (entry["session_id"], entry["home"])), entry["by"])
            rows = [row for row in known
                    if (row.get("session_id"), row.get("home")) != (entry["session_id"], entry["home"])]
            rows.append(entry)
            rows = sorted(rows, key=lambda r: r.get("recorded_at") or 0)[-MAX_ENTRIES:]
            tmp = path.with_name(f".{INDEX_NAME}.{os.getpid()}.tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"v": 1, "sessions": rows}, fh)
            os.replace(tmp, path)
        finally:
            os.close(lock_fd)
        return True
    except (OSError, ValueError, TypeError):
        return False


def _repo_of_home(home: Path) -> Path | None:
    """The repository directory a home sits under, when it is a modern home."""
    # <state>/repositories/<digest>/agents/<key>/.collab[-name]
    try:
        repo = home.parent.parent.parent
        if home.parent.parent.name == "agents" and repo.parent.name == "repositories":
            return repo
    except IndexError:
        pass
    return None


def _scan_homes(repo: Path) -> list[Path]:
    """Agent homes under `repo/agents`, bounded, ours only."""
    agents = repo / "agents"
    found: list[Path] = []
    if not _private_tree(agents):
        return found
    with contextlib.suppress(OSError):
        with os.scandir(agents) as keys:
            for count, key in enumerate(keys):
                if count >= MAX_SCAN:
                    break
                if not key.is_dir(follow_symlinks=False):
                    continue
                with contextlib.suppress(OSError):
                    with os.scandir(key.path) as homes:
                        for home in homes:
                            if home.is_dir(follow_symlinks=False) and (
                                    home.name == COLLAB_DIRNAME or home.name.startswith(COLLAB_DIRNAME + "-")):
                                found.append(Path(home.path))
    return found


def _sessions_in(home: Path) -> list[tuple[str, Path]]:
    sessions = home / "sessions"
    if not sessions.is_dir() or sessions.is_symlink():
        return []
    out = []
    with contextlib.suppress(OSError):
        for child in sorted(sessions.iterdir())[:MAX_SCAN]:
            if child.is_dir() and not child.is_symlink():
                out.append((child.name, home))
    return out


def _describe(session_id: str, home: Path, repo: Path, hint: dict[str, Any]) -> dict[str, Any] | None:
    """One candidate, from the files on disk, or None if they are not ours."""
    try:
        resolved = home.resolve()
        resolved.relative_to(repo.resolve())          # never a home outside this repository's tree
    except (OSError, ValueError):
        return None
    profile_dir = resolved / "sessions" / session_id
    # THE TWO BESIDE IT AS WELL: whoever owns the folder above a home, or its `sessions`, can put one in the place of another there.
    if not all(map(_private_tree, (resolved.parent, resolved, resolved / "sessions"))) or not profile_dir.is_dir():
        return None
    profile = SessionProfile.load_from(profile_dir)
    hub_file = profile_dir / "hub.json"
    if profile is None and not hub_file.is_file():
        return None
    for path in (profile_dir, profile_dir / "profile.json", hub_file):
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            continue
        except OSError:
            return None
        if stat.S_ISLNK(info.st_mode) or (hasattr(os, "getuid") and info.st_uid != os.getuid()):
            return None
    row = {"session_id": session_id, "home": str(resolved),
           "role": "host" if (profile and profile.is_host) or (profile is None and hub_file.is_file())
                   else "guest",
           "name": profile.name if profile else str(hint.get("name") or ""),
           "participant_id": profile.participant_id if profile else "",
           "working_path": (profile.working_path if profile else "") or str(hint.get("working_path") or ""),
           "by": hint.get("by") if hint.get("by") in ("agent", "person") else "",        # "" from before that was written: not known
           "indexed": bool(hint)}
    row["daemon"] = _daemon_state(profile)
    row["station"] = station_state(session_id)
    return row


def _daemon_state(profile: SessionProfile | None) -> str:
    if profile is None:
        return "absent"
    try:
        from .daemon_files import is_running
        return "live" if is_running(profile) else "stopped"
    except Exception:                                         # noqa: BLE001
        return "unknown"


def station_state(session_id: str) -> str:
    """`live` (its stamp is alive), `stale` (a record whose process is gone) or `absent`."""
    from . import station_ipc
    from .exclusive import decode
    try:
        recorded = station_ipc.read_record(session_id)
    except (ValueError, station_ipc.StationError):
        return "absent"
    if not recorded:
        return "absent"
    stamp = decode(str(recorded.get("stamp") or ""))
    return "live" if stamp and stamp.alive() else "stale"


def _why_not(path: Path) -> str:
    """What `_private_tree` has against a folder that is there, for a person; "" where it has nothing, or where there is none."""
    try:
        info = os.lstat(path)
    except OSError:
        return ""
    if stat.S_ISLNK(info.st_mode):
        return "it is a link"
    if not stat.S_ISDIR(info.st_mode):
        return "it is no folder"
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        return "it belongs to another user of this machine"
    return "other users may write to it" if info.st_mode & 0o022 else ""


def refused(directory: Path | str | None = None) -> list[str]:
    """Where a session of this repository's may lie that `find` does not trust, and why, one sentence each. SILENCE HERE WAS TAKEN FOR «NO
    SESSION»: on every machine with the umask 0002 a second terminal said «no session yet» beside the running one, and offered to start
    another team (2026-12-27)."""
    repo = repository_dir(directory)
    said = []
    for path in (repo.parent.parent, repo.parent):
        if whose(path):
            return [f"what collab keeps is not looked at: {path} – it belongs to another user of this machine"]
    for path in (repo, repo / "agents"):
        if why := _why_not(path):
            return [f"what collab keeps of this folder is not looked at: {path} – {why}"]
    for home in _scan_homes(repo):
        for path in (home.parent, home, home / "sessions", *(home / "sessions" / sid for sid, _ in _sessions_in(home))):
            if why := _why_not(path):
                said.append(f"a session's folder is not trusted and not used: {path} – {why}")
                break
    return said[:4]


def find(directory: Path | str | None = None) -> list[dict[str, Any]]:
    """Every session of this user's for the repository containing `directory`.

    One row per (session, home): a host and a guest of the same session in this
    repository are two rows with different roles. Sorted live first, then most
    recent. Never raises for unreadable state; it is skipped.
    """
    repo = repository_dir(directory)
    # OURS FROM BEFORE, made while the umask let the group write, are put right first (`private_dirs`): the listener that would do it may not
    # be started again for days. What is below is asked for its owner all the same, so what somebody else had put there stays out.
    for path in (state_root(), repo, repo / "agents"):
        tighten(path)
    if not repo.is_dir() or not _private_tree(repo) or whose(repo.parent) or whose(repo.parent.parent):
        return []
    hints: dict[tuple[str, str], dict[str, Any]] = {}
    for row in _read_index(repo / INDEX_NAME):
        sid, home = str(row.get("session_id") or ""), str(row.get("home") or "")
        if sid and home:
            hints[(sid, home)] = row
    pairs = {(sid, str(Path(home))) for sid, home in hints}
    for home in _scan_homes(repo):
        if tighten(home.parent) and tighten(home):
            tighten(home / "sessions")
        pairs.update((sid, str(h)) for sid, h in _sessions_in(home))
    rows = []
    seen = set()
    for sid, home in sorted(pairs):
        described = _describe(sid, Path(home), repo, hints.get((sid, home), {}))
        if described is None:
            continue
        key = (described["session_id"], described["home"])
        if key in seen:
            continue
        seen.add(key)
        rows.append(described)
    recorded = {key: (hints.get(key) or {}).get("recorded_at") or 0 for key in seen}
    rows.sort(key=lambda r: (r["daemon"] != "live", -recorded.get((r["session_id"], r["home"]), 0)))
    return rows


def choose(directory: Path | str | None = None, *, session_id: str = "",
           role: str = "") -> dict[str, Any] | None:
    """The one session that fits, None when none does, `Ambiguous` when several do.

    A session is one choice even with several rows (host and guest homes of
    the same session): the caller gets the rows' session, and the rows.
    """
    rows = [r for r in find(directory)
            if (not session_id or r["session_id"] == session_id) and (not role or r["role"] == role)]
    sessions = {r["session_id"] for r in rows}
    if not rows:
        return None
    if len(sessions) > 1:
        raise Ambiguous(rows)
    return {"session_id": rows[0]["session_id"], "rows": rows}
