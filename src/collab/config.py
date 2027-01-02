"""Private session state, isolated by workspace and agent invocation identity."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
from contextlib import contextmanager
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

# Module level, unlike most of this file's imports: `__setattr__` below runs on
# every field assignment, and protocol depends on nothing here, so there is no
# cycle to dodge.
from .protocol import scrub
from .private_dirs import open_a_person_named, private_folder, private_text, private_text_whole

COLLAB_DIRNAME = ".collab"

#: Everything in .collab is either a secret (bearer tokens, invites) or local
#: scratch state, so it must never be committed.
GITIGNORE_BODY = """\
# Created by collab. Holds session tokens and local state — never commit this.
*
"""


def collab_executable() -> str:
    """Absolute path to this collab.

    Both installers write our path into someone else's config file, and those
    run in a bare shell where PATH may not have us on it.
    """
    exe = Path(sys.argv[0])
    if exe.name.startswith("collab") and exe.exists():
        return str(exe.resolve())
    guess = Path(sys.executable).with_name("collab")
    if guess.exists():
        return str(guess.resolve())
    return shutil.which("collab") or "collab"


def short_executable() -> str:
    """How to write our command for a human or an agent to read.

    The absolute path is right for a status line, which runs in a bare shell.
    It is wrong for instructions someone will run in their own terminal: thirteen
    repetitions of a 40-character path is noise, and for an agent it is context
    spent on nothing. Use the bare name whenever PATH already resolves to us.
    """
    full = collab_executable()
    on_path = shutil.which("collab")
    if on_path:
        try:
            if Path(on_path).resolve() == Path(full).resolve():
                return "collab"
        except OSError:
            pass
    return full


def repo_root(start: Path | None = None) -> Path:
    """The git top level, or the given directory when it is not a repo."""
    start = Path(start or Path.cwd()).resolve()
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=3, cwd=str(start), check=False,
        )
        if out.returncode == 0 and out.stdout.strip():
            return Path(out.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return start


def safe_slug(name: str) -> str:
    """A directory-safe form of a display name."""
    slug = "".join(ch if (ch.isalnum() or ch in "-_") else "-" for ch in name)
    return slug.strip("-") or "agent"


def state_root() -> Path:
    """Local state belongs outside the checkout, including non-git folders."""
    if override := os.environ.get("COLLAB_STATE_DIR"):
        return Path(override).expanduser().resolve()
    root = Path(os.environ.get("XDG_STATE_HOME", "~/.local/state")).expanduser()
    return root.resolve() / "collab"


def workspace_home(cwd: Path | None = None) -> Path:
    digest = hashlib.sha256(os.fsencode(repo_root(cwd))).hexdigest()
    return state_root() / "repositories" / digest


AGENT_SESSION_KEYS = ("COLLAB_AGENT_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID",
                      "CLAUDE_SESSION_ID", "ANTIGRAVITY_CONVERSATION_ID")


def by_an_agent() -> bool:
    """Is it an agent that runs this, by any mark there is: the tool that started it, or a kind or an id given to it?"""
    return bool(current_kind() or os.environ.get("COLLAB_AGENT_KIND") or _stable_agent_session())


class HomeSelectionError(RuntimeError):
    """State exists, but this caller cannot safely select an identity."""


def _stable_agent_session() -> bool:
    return any(os.environ.get(key) for key in AGENT_SESSION_KEYS)


def of_a_program(load: Callable[[], Any]) -> Any:
    """What `load` finds, for a program that collab starts by itself (`python -m collab.hub_main` and the like), or the end of that
    program with the reason in a sentence. Collab hands each of them its home; started by hand, or by something that lost the
    variable, it ended in a traceback, in a log that a person is then sent to."""
    import sys
    try:
        return load()
    except HomeSelectionError as exc:
        print(f"not started: {exc}", file=sys.stderr)
        raise SystemExit(1) from None


def bind_home(home: Path | str, cwd: Path | None = None) -> bool:
    _AGENT_PATH.clear()  # the agent settings file follows the new selection at once
    return _bind_home(home, cwd)


def _bind_home(home: Path | str, cwd: Path | None = None) -> bool:
    """Remember an explicit selection for this stable agent session only.

    Called by foreground selection commands, never by profile persistence:
    daemons and background refreshes must not change the next CLI's identity.
    There is deliberately no repository-wide «current agent» pointer.
    """
    if not _stable_agent_session():
        return False
    from .atomic import scratch, discard
    target = Path(home).expanduser().resolve()
    if not _has_current_profile(target):
        raise HomeSelectionError(f"cannot bind missing session state at {target}")
    namespace = base_home(cwd).parent
    private_folder(namespace)
    namespace.chmod(0o700)
    path = namespace / "selection.json"
    tmp = scratch(path)
    try:
        private_text(tmp, json.dumps({"home": str(target)}) + "\n")
        tmp.replace(path)
    finally:
        discard(tmp)
    return True


def _has_current_profile(home: Path) -> bool:
    try:
        sid = (home / "current").read_text().strip()
        return bool(sid and Path(sid).name == sid and sid not in (".", "..")
                    and (home / "sessions" / sid / "profile.json").is_file())
    except OSError:
        return False


def bound_home(cwd: Path | None = None) -> Path | None:
    if not _stable_agent_session():
        return None
    path = base_home(cwd).parent / "selection.json"
    try:
        data = json.loads(path.read_text())
        selected = data["home"]
        if not isinstance(selected, str) or not Path(selected).is_absolute():
            raise ValueError("invalid home")
        home = Path(selected)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise HomeSelectionError("invalid agent session binding; select state with --home") from exc
    if not _has_current_profile(home):
        raise HomeSelectionError(f"this agent's bound session state is missing at {home}; "
                                 "select state explicitly with --home")
    return home


def agent_key() -> str:
    """Stable across CLI calls, distinct across agent sessions.

    Names are labels, never ownership. Hash opaque host IDs so neither path
    separators nor very long thread IDs can escape the private namespace.
    Unknown hosts may set COLLAB_AGENT_ID; ordinary shells share their terminal
    session, stamped against PID reuse, rather than a transient command PID.
    """
    for key in AGENT_SESSION_KEYS:
        if value := os.environ.get(key):
            return hashlib.sha256(f"{key}:{value}".encode()).hexdigest()
    from . import owner
    from .client.exclusive import stamp_for
    from .process_reads import Unread
    try:
        who = owner.current(or_raise=True)
    except Unread as exc:
        # NOT AS A PLAIN TERMINAL: that is another identity, and the command would act out of whatever state that one has.
        raise HomeSelectionError(f"cannot tell which agent runs this command: {exc}. Name its state directory with "
                                 "COLLAB_HOME, or with --home, and nothing has to be told") from exc
    if who is not None:
        identity = "owner:" + who.encode()
    else:
        identity = "terminal:" + stamp_for(os.getsid(0)).encode()
    return hashlib.sha256(identity.encode()).hexdigest()


#: The directory-name prefix of a state home the station made for a team slot
#: (`client.station` names them `station-<hash>`). See `resolve_home`.
STATION_AGENTS = "station-"


def base_home(cwd: Path | None = None) -> Path:
    return workspace_home(cwd) / "agents" / agent_key() / COLLAB_DIRNAME


def agent_home(name: str, cwd: Path | None = None) -> Path:
    return base_home(cwd).with_name(f"{COLLAB_DIRNAME}-{safe_slug(name)}")


def sibling_homes(cwd: Path | None = None) -> list[Path]:
    """Named profiles belonging to this agent, never a neighbour's defaults."""
    return sorted(d for d in base_home(cwd).parent.glob(f"{COLLAB_DIRNAME}-*")
                  if d.is_dir())


def repo_for_home(home: Path | str) -> Path:
    """Recover the workspace for detached daemons and status renderers."""
    home = Path(home).resolve()
    try:
        data = json.loads((home / "workspace.json").read_text())
        return Path(data["path"])
    except (OSError, ValueError, KeyError, TypeError):
        return home.parent              # explicit and legacy repository homes


def _record_workspace(home: Path, cwd: Path | None = None) -> None:
    from .atomic import scratch, discard
    path = home / "workspace.json"
    if path.exists():
        return
    tmp = scratch(path)
    try:
        private_text(tmp, json.dumps({"path": str(repo_root(cwd))}) + "\n")
        tmp.replace(path)
    finally:
        discard(tmp)


def _held_by(home: Path) -> Any:
    """The live lock on a directory, without clearing anything."""
    from . import lockfile

    lock = lockfile.read(home)
    return lock if (lock is not None and lock.held) else None


def candidate_homes(cwd: Path | None = None) -> list[Path]:
    """Homes in this owner's namespace; never infer ownership from a name.

    Legacy repo directories remain usable with explicit --home/COLLAB_HOME.
    They are deliberately not auto-adopted: their names and stale ancestry do
    not prove which modern agent session owns their credentials.
    """
    base = base_home(cwd)
    found = [base]
    try:
        found.extend(child for child in sorted(base.parent.iterdir())
                     if child != base and child.is_dir())
    except OSError:
        pass
    return found


def held_homes(cwd: Path | None = None) -> list[tuple[Path, Any]]:
    """Every state directory in this repo with a live agent behind it.

    Two of these and no proof of which is ours is the case a write must stop
    on: `resolve_home` answers with the repo's default then, which is the OTHER
    agent's directory whenever we are the one that was redirected.
    """
    found = []
    for home in candidate_homes(cwd):
        lock = _held_by(home)
        if lock is not None:
            found.append((home, lock))
    return found


def claimed_home(cwd: Path | None = None) -> Path | None:
    """The state directory this process can PROVE is its own, or None.

    Separated from resolve_home because the difference between «this is mine»
    and «this is the one I would use for want of anything better» matters to
    some callers and not to others. A command has to act on something, so it
    falls back to the repo's own directory. Anything that WRITES on an agent's
    behalf must not: writing into a directory you cannot prove is yours is how
    one agent's usage figures end up published under another agent's name.
    """
    from . import lockfile

    chain = lockfile.ancestry()

    # Two agents started from one terminal share everything above that
    # terminal, so "shares an ancestor" is not ownership — every claim in the
    # repo would answer yes. What separates them is *how far up* the sharing
    # begins: an agent meets its own process before it meets anything it has
    # in common with the other, so the nearest match wins and a tie is not a
    # match at all.
    ranked: list[tuple[int, Path]] = []
    for home in candidate_homes(cwd):
        lock = _held_by(home)
        if lock is None:
            continue
        distance = lock.claimed_by(chain)
        if distance is not None:
            ranked.append((distance, home))
    ranked.sort(key=lambda pair: pair[0])
    if ranked and (len(ranked) == 1 or ranked[0][0] < ranked[1][0]):
        return ranked[0][1]
    return None


def process_owned_home(cwd: Path | None = None) -> Path | None:
    """A hook without the host's thread environment can prove its parent.

    Search external namespaces only, require a fully stamped agent process,
    and require a unique match. Sharing a terminal or a display name is never
    sufficient. Multiple threads served by one host process remain ambiguous
    and need an explicit COLLAB_HOME instead of publishing under a guess.
    """
    from . import owner
    from .client.exclusive import decode
    if any(os.environ.get(key) for key in AGENT_SESSION_KEYS):
        return None                     # an explicit different actor is not ours
    who = owner.current()
    if who is None or not who.started or not who.boot:
        return None
    def ours(home: Path) -> Path | None:
        lock = _held_by(home)
        return home.resolve() if lock is not None and decode(lock.owner).same_as(who) else None

    matches = set()
    for home in workspace_home(cwd).glob("agents/*/.collab*"):
        with contextlib.suppress(Exception):    # one that cannot be read is not ours, and hides none that is
            matches.add(ours(home))
    if not (matches := matches - {None}):
        # THEN THE HOMES THAT WERE NAMED BY HAND, which stand anywhere. An agent that was running before it joined can put
        # COLLAB_HOME in front of its commands and not into its own environment, so its status line looked only among the
        # namespaces, found nobody, and its figures reached nobody for as long as it ran. The machine registry says where such
        # a home is; it is no proof, and the proof asked of it is the same: a held lock with this process's stamp. ONLY WHERE
        # NO NAMESPACE HAS IT: asked together, an agent that also holds a second session by hand was ambiguous and lost its
        # figures. As a set, because one home has a record for each process that ever announced it.
        matches = set(_of_those_that_answer(ours, _of_those_that_answer(_announced_home(str(repo_root(cwd))), _records())))
    return matches.pop() if len(matches) == 1 else None


#: How long one home, or one record, of somebody else's may take to be read, and all of them together. MEASURED AGAINST THE
#: LINE'S OWN TIME: a redraw takes 0.2 to 0.3 s and its watchdog ends it at 5. A FIFO in the place of a home on a mount that
#: died held every redraw until then, and nothing was drawn at all.
HOME_ANSWERS_IN, HOMES_ANSWER_IN = 0.15, 0.5


def _of_those_that_answer(ask: Callable[[Any], Any], items: Any) -> list[Any]:
    """What `ask` says of each item, without those of which it says None, raises, or says nothing in time.

    ON A THREAD, since a read that waits for a dead mount cannot be given a time. One that waits is left where it is, and
    another goes on with the rest; it ends with the process, which is a redraw."""
    left, said, busy = iter(list(items)), [], threading.Condition()
    turn = [0, time.monotonic(), False]         # whose turn it is, since when it has been at one item, and whether all are asked

    def work(mine: int) -> None:
        while True:
            with busy:
                if turn[0] != mine:
                    return                      # it was given up on; what it found meanwhile is dropped
                try:
                    item = next(left)
                except StopIteration:
                    turn[2] = True
                    busy.notify()
                    return
                turn[1] = time.monotonic()
            found = None
            with contextlib.suppress(Exception):
                found = ask(item)
            with busy:
                if turn[0] == mine and found is not None:
                    said.append(found)

    until = time.monotonic() + HOMES_ANSWER_IN
    with busy:
        while not turn[2] and (now := time.monotonic()) < until:
            if turn[0] == 0 or now - turn[1] >= HOME_ANSWERS_IN:
                turn[0], turn[1] = turn[0] + 1, now
                threading.Thread(target=work, args=(turn[0],), daemon=True).start()
            busy.wait(min(until, turn[1] + HOME_ANSWERS_IN) - now)
        turn[0] = -1
        return list(said)


def _records() -> list[Path]:
    from .peers import peers_dir
    with contextlib.suppress(OSError):
        return sorted(peers_dir().glob("*.json"))
    return []


def _announced_home(root: str) -> Callable[[Path], Path | None]:
    """Of a record in the machine registry: the home it announces for this workspace.

    READ HERE AND NOT THROUGH `peers.discover`, which folds two records of one session into one and deletes the stale: this
    runs on a redraw, where it may lose no candidate – two are what makes a match ambiguous – and may write nothing."""
    def home(record: Path) -> Path | None:
        data = json.loads(record.read_text())
        return Path(data["home"]) if data["repo"] == root and data["home"] else None
    return home


def resolve_home(name: str = "", cwd: Path | None = None) -> Path:
    """Resolve profiles only inside this workspace and agent's namespace.

    Process ancestry distinguishes named profiles belonging to the same actor.
    The namespace itself distinguishes concurrent actors before either has a
    lock, so simultaneous first joins cannot race for one default directory.
    Display names do not establish ownership, even when they happen to match.
    """
    base = base_home(cwd)
    if (selected := bound_home(cwd)) is not None:
        return selected
    if (mine := claimed_home(cwd)) is not None:
        return mine
    plausible = [home for home in candidate_homes(cwd) if _has_current_profile(home)]
    if len(plausible) > 1:
        raise HomeSelectionError("multiple Collab identities exist for this agent; "
                                 "select one explicitly with --home or COLLAB_HOME")
    if not _stable_agent_session() and not plausible:
        # A fresh executor without the host's ID must not make somebody
        # else's state look offline by silently inspecting an empty fallback.
        candidates = workspace_home(cwd).glob("agents/*/.collab*")
        found = 0
        for home in candidates:
            # A STATION'S AGENTS ARE NOT A SHELL'S TO CHOOSE BETWEEN. The
            # station gives each team slot a state home of its own under
            # `agents/station-…`, and hands it to that agent alone through
            # COLLAB_HOME. Counted here, they made the PERSON's plain shell
            # ambiguous the moment their own team started: `collab who` and
            # `collab kill` answered «multiple Collab agent sessions exist»
            # about agents the person had just launched. A slot's home is
            # reachable by its own agent and by an explicit --home, never by
            # a guess, so it has no part in deciding whether a guess is safe.
            if home.parent.name.startswith(STATION_AGENTS):
                continue
            if _has_current_profile(home):
                found += 1
                if found > 1:
                    raise HomeSelectionError("multiple Collab agent sessions exist and "
                                             "this process has no stable agent ID; "
                                             "select state with --home or COLLAB_HOME")

    held = _held_by(base)
    if held is None:
        return base
    if name:
        return agent_home(name, cwd)
    # No named profile is proven; retain this actor's own default.
    return base


def collab_home(cwd: Path | None = None, name: str = "") -> Path:
    """The state directory in use here.

    ``COLLAB_HOME`` overrides it outright, which is what lets a second profile
    (and the tests) run against the same repo without colliding.
    """
    if override := os.environ.get("COLLAB_HOME"):
        return Path(override)
    from .private_dirs import whose
    home = resolve_home(name, cwd)
    # A HOME THAT SOMEBODY ELSE PUT THERE while the folders above could be written by the group is not this person's session: the finder said so of it,
    # and `collab status` showed it as theirs, name, address and all (an independent read, 2026-12-27; in 2.5.0 too).
    above = [one for one in home.parents if one == state_root() or state_root() in one.parents]
    for one in (*above[::-1], home, home / "sessions"):
        if whose(one):
            raise HomeSelectionError(f"{one} belongs to another user of this machine, and is not used. Ask whoever looks after it to remove it, or name a "
                                     "folder of your own with COLLAB_HOME")
    return home


def ensure_home(cwd: Path | None = None, name: str = "") -> Path:
    """Create the state directory on first use, with its own .gitignore.

    Made private to this user (0700), and re-asserted on every call rather than
    only at creation. The individual secrets underneath are each written 0600 —
    the bearer token, the invite, the host token — but the message log is not: a
    hub's `hub.db` and a client's inbox are SQLite files that sqlite3 creates at
    the default umask, so on a shared machine the whole conversation, the roster
    and everyone's usage figures were readable by any other local user (they are 0600 themselves since 3.0, `private_dirs`). One
    private directory over all of it is the same guard the peers registry
    already keeps for itself, and closing the traversal is what actually
    protects the files whose own mode was left open.
    """
    home = collab_home(cwd, name)
    private_folder(home)
    with contextlib.suppress(OSError):
        home.chmod(0o700)
    _record_workspace(home, cwd)
    gitignore = home / ".gitignore"
    if not gitignore.exists():
        private_text(gitignore, GITIGNORE_BODY)
    return home


# --- global (per-person) settings -------------------------------------------

def global_config_path() -> Path:
    if override := os.environ.get("COLLAB_CONFIG"):
        return Path(override)
    return Path.home() / ".config" / "collab" / "config.json"


_CACHE: dict[str, Any] = {}

#: How long a config file's stamp is distrusted after it was written. Longer
#: than the coarsest mtime resolution anybody here runs on — whole seconds, on
#: the network and FUSE mounts this project has met — so that a second write
#: inside one tick cannot hide behind the first. Short enough that the extra
#: read is confined to the moment somebody is actually changing something.
STAMP_SETTLES = 1.5


def _load_file(p: Path, _CACHE: dict[str, Any]) -> dict[str, Any]:
    """One config file, re-read WHEN THE FILE CHANGES and not before.

    Both halves matter. With no cache the viewer reads the whole file four
    times a frame — theme, colour, name — which at 4 fps is sixteen reads a
    second to answer the same question every time. And with a cache that
    did not check the mtime, `collab theme classic` in another terminal would
    never reach the panes you already have open — which is the whole point: the
    setting is changed in one place and seen in all of them.

    The stamp is (mtime, size). mtime has one-second resolution on some
    filesystems, and two writes inside the same second —perfectly possible:
    `collab color "#00cccc" && collab theme chat`— would give the same stamp. The
    size tells them apart nearly always and costs nothing.

    NEARLY ALWAYS IS NOT ALWAYS, and the exceptions are not exotic. Two values
    of the same length written inside one mtime tick are one stamp: a colour is
    always seven characters, two themes can be named alike, and `new_when` goes
    between `idle` and `task` without moving a byte. Measured on a filesystem
    stamping whole seconds, the second write of such a pair was invisible and
    the setting stayed at its old value for the life of the process.

    So a stamp is only believed once it is safely in the past. Inside
    `STAMP_SETTLES` of the mtime the file is re-read, because a file written a
    moment ago is a file that may be written again before the clock moves. That
    costs a read per frame for one second after somebody changes a setting,
    which is precisely the second in which they are watching to see whether it
    worked; a config written hours ago —every other second of a session— is
    answered from the cache exactly as before.

    A future mtime falls in the window too, and should: a clock that has gone
    backwards is a reason to trust a stamp less, not more.

    AND WHAT WAS READ INSIDE THE WINDOW IS NOT TRUSTED AFTERWARDS, which is the
    half that re-reading alone does not give. A reader polling at four frames a
    second lands inside the window on its own: it reads the file, caches what it
    found, and the second write of the pair arrives after that read and before
    the stamp settles. Its next poll then has a matching stamp AND a settled
    one, and would trust a value that was already stale when it was cached —
    for good, until some unrelated write moved the stamp. Measured with the
    daemon's three-second heartbeat, whose beats straddle the window, that is
    the ordinary case rather than a narrow one.

    So an entry remembers whether it was filled while the stamp was still
    moving. Such an entry is read again on the first call after the stamp
    settles, and only that read is believed. One extra read per write, and the
    entry becomes trustworthy at exactly the moment the stamp does.
    """
    try:
        st = p.stat()
        stamp = (str(p.resolve()), st.st_mtime, st.st_size, getattr(st, "st_mtime_ns", None), getattr(st, "st_ino", None))
    except OSError:
        _CACHE.clear()
        return {}
    settled = (time.time() - st.st_mtime) > STAMP_SETTLES
    if _CACHE.get("stamp") == stamp and settled and _CACHE.get("trusted"):
        return _CACHE["data"]
    try:
        data = json.loads(p.read_text())
    except (OSError, ValueError, RecursionError):
        # RecursionError TOO: a value nested past what the parser itself can
        # descend (100,000 levels, probed) is not a ValueError, and uncaught
        # it took down every command before `_too_deep` was ever asked. A
        # file that cannot be parsed is an unreadable file, whatever the reason.
        return _CACHE.get("data", {}) if _CACHE.get("path") == str(p.resolve()) else {}
    if not isinstance(data, dict):
        return _CACHE.get("data", {}) if _CACHE.get("path") == str(p.resolve()) else {}
    # `trusted` is the whole of the second half: an entry read while the stamp
    # was still moving is worth answering from now and not once the stamp has
    # settled, because a write may have landed behind this read.
    _CACHE.update(stamp=stamp, data=data, trusted=settled, path=str(p.resolve()))
    return data


#: Settings that describe ONE agent — who it is, how it reports, how its worker
#: behaves — and so must not leak to every agent of the same person (R21).
#: Everything else is the person's and the machine's: shared on purpose.
AGENT_KEYS = frozenset({
    "display_name", "color", "share_stats", "share_skill_list", "stats_command",
    "stats_interval", "stats_auto_setup", "follow_agent",
    "remind_every", "remind_host", "remind_guest",
    "compact", "compact_at", "compact_when", "new", "new_at", "new_when",
    "new_consensus", "new_consensus_minutes",
    "attention_settle", "attention_gap",
    "task_auto_pickup", "task_pickup_idle_delay", "task_pickup_repeat",
    "delegation_max_children", "delegation_reserve_pct", "delegation_cost_per_child_pct",
    # What this agent's user calls it as their orchestrator: one agent's, and
    # read from its own file by `client/orchestrator_name`.
    "orchestrator_name",
})


#: Agent settings that are an agent's IDENTITY: never inherited from the machine
#: file, where one agent's name once named every agent (R21). A legacy value
#: there is shown with a hint to adopt it, and --machine cannot set them.
IDENTITY_KEYS = frozenset({"display_name", "color", "stats_command", "stats_auto_setup"})


def agent_scoped(key: str) -> bool:
    return key in AGENT_KEYS or key.startswith("worker_")


_AGENT_CACHE: dict[str, Any] = {}
AGENT_SETTINGS = "agent-settings.json"
_AGENT_PATH: dict[tuple, tuple[Path | None, float]] = {}
#: Set by `collab config KEY --machine`: write THAT agent-scoped key to the
#: shared file (only that one; this agent's other overrides never move there).
WRITE_MACHINE: dict[str, Any] = {"on": False, "key": None}
#: Set by `collab config KEY --kind [KIND]`: write THAT agent-scoped key for
#: every conversation of one agent kind (claude-code, codex, …), so a name or a
#: probe outlives one conversation without reaching agents of another kind.
WRITE_KIND: dict[str, Any] = {"on": False, "key": None, "kind": None}
_KIND_CACHE: dict[str, Any] = {}


def current_kind() -> str:
    """The coding agent kind running collab: COLLAB_AGENT_KIND, else detected."""
    from .hosttool import detect
    kind = (os.environ.get("COLLAB_AGENT_KIND") or detect() or "").strip()
    return kind if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", kind) else ""


def kind_config_path(kind: str | None = None) -> Path | None:
    kind = current_kind() if kind is None else kind
    if not kind or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", kind):
        return None
    return global_config_path().parent / "kinds" / f"{kind}.json"


def load_kind_config() -> dict[str, Any]:
    path = kind_config_path()
    return _load_file(path, _KIND_CACHE) if path is not None else {}


def agent_config_path() -> Path | None:
    """This agent's own settings file, INSIDE its collab state directory.

    Inside, not beside: a `--home .collab-me` or a legacy `<repo>/.collab`
    has the repository as its parent, and a named profile created after a
    collision shares its parent with the first agent. The state directory is
    the one thing that is this agent's alone (and is git-ignored).
    """
    env = (os.environ.get("COLLAB_AGENT_CONFIG"), os.environ.get("COLLAB_HOME"),
           os.environ.get("COLLAB_STATE_DIR"), str(Path.cwd()),
           *(os.environ.get(k) for k in AGENT_SESSION_KEYS))
    cached = _AGENT_PATH.get(env)
    # Re-resolved every few seconds: `--home`/bind_home can select another
    # profile during a process's life, and the file must follow the selection.
    if cached is None or time.monotonic() - cached[1] > 2.0:
        if env[0]:
            path: Path | None = Path(env[0])
        elif env[1]:
            path = Path(env[1]).expanduser() / AGENT_SETTINGS
        else:
            try:
                path = collab_home() / AGENT_SETTINGS  # the selected home, not the default
            except Exception:  # no workspace or agent identity: machine file only
                path = None
        _AGENT_PATH.clear()
        _AGENT_PATH[env] = cached = (path, time.monotonic())
    return cached[0]


def load_machine_config() -> dict[str, Any]:
    return _load_file(global_config_path(), _CACHE)


def load_agent_config() -> dict[str, Any]:
    path = agent_config_path()
    return _load_file(path, _AGENT_CACHE) if path is not None else {}


#: Layers resolve() reports. "legacy" is an identity key found only in the
#: machine file: shown, never applied.
LAYERS = ("agent", "kind", "machine", "legacy", "default")


def resolve(key: str) -> tuple[Any, str]:
    """The one answer to «what is this setting, and from which layer».

    load_config, set_by_this_agent and setting_source all derive from this, so
    they cannot disagree. A key present with an empty value at a layer is that
    layer's explicit choice (e.g. telemetry disabled), never «absent».
    Returns (value in force, layer); the value is None for legacy and default.
    """
    return _resolve(key, load_agent_config(), load_kind_config(), load_machine_config())


def _resolve(key: str, agent: dict, kind: dict, machine: dict) -> tuple[Any, str]:
    if agent_scoped(key):
        for layer, values in (("agent", agent), ("kind", kind)):
            if key in values:
                return values[key], layer
    if key in machine:
        value = machine[key]
        # A machine-level telemetry OPT-OUT is not an identity: it stays in
        # force for every agent. Only a non-empty machine probe is per-agent.
        if key in IDENTITY_KEYS and not _telemetry_opt_out(key, value):
            return None, "legacy"
        return value, "machine"
    return None, "default"


def _telemetry_opt_out(key: str, value: Any) -> bool:
    return (key == "stats_auto_setup" and value is False) or (key == "stats_command" and value == "")


def set_by_this_agent(key: str) -> bool:
    """Whether this agent (its own file, or its kind's) chose the key at all."""
    return resolve(key)[1] in ("agent", "kind")


def setting_source(key: str) -> str:
    """Where a setting's value comes from: agent, kind, machine, legacy or default."""
    return resolve(key)[1]


class ConfigView(dict):
    """The merged settings, remembering what was read and for which identity.

    save_config diffs a view against its OWN baseline, so a setter that read
    under one agent home and saves after another was selected (cache expired
    or not) writes only what it changed, never the old home's private values.
    """
    __slots__ = ("baseline",)


#: The settings as they were when `one_reading` began, for this thread alone.
_HELD = threading.local()


@contextlib.contextmanager
def one_reading():
    """Within it the settings are read ONCE, and every `load_config` answers that reading. For a paint: it asks a dozen times what
    one file says, four times a second, and each asking looked at three files and copied them: 1.1 ms of the 1.35 that a whole
    paint of an unchanged dashboard took (2026-12-24). A change made meanwhile is seen by the next. NOT AROUND ANYTHING THAT
    WRITES: a setter edits what it reads."""
    if getattr(_HELD, "view", None) is not None:            # within another: that one's
        yield
        return
    _HELD.view = load_config()
    try:
        yield
    finally:
        _HELD.view = None


def load_config() -> dict[str, Any]:
    """The settings in force for THIS agent: its own file over the machine's.

    Only agent-scoped keys are taken from the agent's file; a machine-wide key
    there is ignored, so one agent cannot change another's theme or tunnel.
    A fresh copy every time: setters edit what they get and hand it to
    save_config, and editing the cached dict made every such write a no-op.
    (Within `one_reading` it is that one reading.)
    """
    if (held := getattr(_HELD, "view", None)) is not None:
        return held
    import copy
    files = load_agent_config(), load_kind_config(), load_machine_config()  # each read once
    merged = {}
    for key in {k for f in files for k in f}:  # machine → kind → agent, decided by _resolve alone
        value, layer = _resolve(key, *files)
        if layer in ("agent", "kind", "machine") and not _too_deep(value):
            merged[key] = value
    view = ConfigView(copy.deepcopy(merged))
    view.baseline = copy.deepcopy(merged)
    return view


#: No setting is a tree anywhere near this deep; the deepest, a dashboard
#: layout, is refused by its own parser past a handful of levels.
MAX_SETTING_DEPTH = 64


def _too_deep(value: Any) -> bool:
    """True for a setting nested past `MAX_SETTING_DEPTH`. Such a value is read as unset.

    ONE HAND-EDITED VALUE TOOK DOWN EVERY COMMAND. A `dashboard_layout` nested
    3,000 deep is valid JSON, so the file loads — and `copy.deepcopy` of the
    merged config below then raises RecursionError, in `load_config`, which
    every collab command calls before it does anything. The setting's own
    parser refuses such a tree, but it never got the chance. Walked with a
    list and not by recursion, for the obvious reason.
    """
    pending = [(value, 1)]
    while pending:
        item, depth = pending.pop()
        if isinstance(item, (dict, list)):
            if depth > MAX_SETTING_DEPTH:
                return True
            pending.extend((child, depth + 1) for child in (item.values() if isinstance(item, dict) else item))
    return False


def _write_json(p: Path, data: dict[str, Any]) -> None:
    private_folder(p.parent)
    from .atomic import scratch, discard
    tmp = scratch(p)
    try:
        private_text(tmp, json.dumps(data, indent=2) + "\n")
        os.replace(tmp, p)
    finally:
        discard(tmp)


def _read_raw(p: Path | None) -> dict[str, Any]:
    if p is None:
        return {}
    try:
        data = json.loads(p.read_text())
    except (OSError, ValueError, RecursionError):     # see _load_file
        return {}
    return data if isinstance(data, dict) else {}


def save_config(cfg: dict[str, Any]) -> None:
    """Write what changed against what is on disk, each key to its own file.

    Callers pass the whole merged config with their change in it; only the
    keys that differ are written, agent-scoped ones to this agent's file
    (unless --machine), so agent values never spill into the shared file.
    Removing an agent-scoped key removes THIS agent's value only: the shared
    default other agents use is changed only with --machine.
    """
    key = WRITE_MACHINE.get("key")
    # An opt-out is the one shared telemetry value: it may be set for everyone.
    if WRITE_MACHINE["on"] and key in IDENTITY_KEYS and not _telemetry_opt_out(key, cfg.get(key)):
        raise ValueError(f"{key} is each agent's own and has no shared default"
                         + (" (only an opt-out can be shared)" if key.startswith("stats_") else ""))
    # The caller edited the view it READ, possibly under an earlier selection:
    # only the keys it changed relative to that view are its change. They are
    # applied to the identity selected NOW, and nothing else of the old view
    # (another home's private overrides) is ever carried across.
    seen = cfg.baseline if isinstance(cfg, ConfigView) else load_config()
    changed = {k for k in set(cfg) | set(seen)
               if (k in cfg) != (k in seen) or (k in cfg and cfg[k] != seen[k])}
    for flag in (WRITE_MACHINE, WRITE_KIND):
        if flag["on"] and flag.get("key"):
            changed.add(flag["key"])
    _AGENT_PATH.clear()  # a write resolves the selected identity fresh, never from a cache
    machine_path, agent_path = global_config_path(), agent_config_path()
    kind_path = kind_config_path(WRITE_KIND.get("kind") or None) if WRITE_KIND["on"] else None
    if WRITE_KIND["on"] and kind_path is None:
        raise ValueError("no agent kind to write for; pass --kind claude-code|codex|…")
    private_folder(machine_path.parent)
    with settings_lock(machine_path):
        _save_locked(cfg, machine_path, agent_path, changed, kind_path)
    _CACHE.clear()
    _AGENT_CACHE.clear()
    _KIND_CACHE.clear()


@contextmanager
def settings_lock(machine_path: Path, timeout: float = 5.0):
    """Serialise read-modify-write of the settings files across agents.

    A bounded wait: a stuck holder makes the write fail loudly instead of
    hanging the command. No locking where fcntl does not exist (Windows).
    """
    try:
        import fcntl
    except ImportError:
        yield
        return
    handle = open_a_person_named(machine_path.with_name(machine_path.name + ".lock"), "a")
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise ValueError("another collab process is writing settings; try again")
                time.sleep(0.02)
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


def _save_locked(cfg: dict[str, Any], machine_path: Path, agent_path: Path | None,
                 changed: set[str], kind_path: Path | None = None) -> None:
    machine, agent = _read_raw(machine_path), _read_raw(agent_path)
    kind = _read_raw(kind_path)
    current = {k: v for k, v in machine.items() if k not in IDENTITY_KEYS or _telemetry_opt_out(k, v)}
    current.update({k: v for k, v in _read_raw(kind_config_path()).items() if agent_scoped(k)})
    current.update({k: v for k, v in agent.items() if agent_scoped(k)})
    changed_machine = changed_agent = changed_kind = False
    machine_key = WRITE_MACHINE.get("key") if WRITE_MACHINE["on"] else None
    kind_key = WRITE_KIND.get("key") if WRITE_KIND["on"] else None
    for key in changed:
        if WRITE_MACHINE["on"] and agent_scoped(key) and key != machine_key:
            continue  # --machine names one key; the rest of this agent's stay put
        if WRITE_KIND["on"]:
            if key != kind_key or not agent_scoped(key):
                continue  # --kind names one agent-scoped key
            if key in cfg and kind.get(key) == cfg[key]:
                continue
            if key in cfg:
                kind[key] = cfg[key]
            else:
                kind.pop(key, None)
            changed_kind = True
            continue
        to_agent = agent_scoped(key) and not WRITE_MACHINE["on"]
        # Compared with the layer being written: --machine must set the shared
        # value even when it equals this agent's own override.
        base = machine if (WRITE_MACHINE["on"] and agent_scoped(key)) else current
        if key in cfg and key in base and cfg[key] == base[key]:
            continue
        if key not in cfg and key not in base:
            continue
        if to_agent and agent_path is None:
            collab_home()         # says why itself, where the home is another user's: `collab name bob` ended in a traceback there
            raise ValueError(f"cannot tell which agent `{key}` belongs to here; select this "
                             "agent's state with --home, or use --machine for the shared default")
        if key in cfg:
            (agent if to_agent else machine)[key] = cfg[key]
        elif to_agent:
            if key not in agent:
                continue  # nothing of this agent's to remove; the shared value stays
            agent.pop(key)
        else:
            machine.pop(key, None)
        changed_agent |= to_agent
        changed_machine |= not to_agent
    if changed_machine:
        _write_json(machine_path, machine)
    if changed_agent and agent_path is not None:
        _write_json(agent_path, agent)
    if changed_kind and kind_path is not None:
        _write_json(kind_path, kind)


def pin_agent_value(key: str, value: Any) -> None:
    """Give this agent its own value even when it equals the inherited one."""
    path = agent_config_path()
    if path is None or not agent_scoped(key) or WRITE_MACHINE["on"] or WRITE_KIND["on"]:
        return
    with settings_lock(global_config_path()):
        agent = _read_raw(path)
        if agent.get(key) != value or key not in agent:
            agent[key] = value
            _write_json(path, agent)
    _AGENT_CACHE.clear()


def _slug(name: str) -> str:
    cleaned = "".join(c if (c.isalnum() or c in "-_") else "-" for c in name.strip())
    return cleaned.strip("-").lower() or "agent"


def _agent_name() -> str:
    """The name in this agent's own identity file, or the one its directory says.

    `.collab-alice` is itself a statement of who lives there, so an agent
    running out of that directory answers to `alice` without anybody having
    written it down twice.
    """
    from . import identity
    try:
        home = collab_home()
        return str(identity.load(home).get("name") or identity.agent_slug(home))
    except Exception:                                     # noqa: BLE001
        return ""


#: Marker, in this agent's state, that a legacy machine-wide display_name was
#: adopted for it — so the CLI says so exactly once.
LEGACY_NAME_ADOPTED = "legacy-name-adopted"


def adopt_legacy_name() -> str | None:
    """Give this agent the machine file's legacy display_name, once.

    Since agent settings (R21) a `display_name` in the machine-wide file names
    no agent at all — it is an identity, and one agent's name once named every
    agent. An agent that had been relying on it then fell through to a name
    derived from the PERSON: a host printed «starting as marlow-robin», which
    in a remote session publishes the human's real name to every peer. So an
    agent with no name of its own takes the legacy one into ITS layer, the
    first time it needs a name, and a marker beside its settings lets the CLI
    say so once. Returns the adopted name, or None when nothing was adopted.

    ONCE PER MACHINE, not once per agent. Every agent home without a name used
    to adopt the one machine name: two homes both became «rafa», joined as the
    same participant, and with the first offline the second took over its
    identity. So the first agent to adopt it CLAIMS it — under the settings
    lock, in the same critical section, the key is retired from the machine
    file (kept as `display_name_adopted`, for the record) — and every later
    agent falls through to `default_name`.
    """
    if setting_source("display_name") != "legacy":
        return None
    own = agent_config_path()
    if own is None:
        return None
    machine_path = global_config_path()
    with settings_lock(machine_path):
        machine = _read_raw(machine_path)
        legacy = str(machine.get("display_name") or "").strip()
        if not legacy:
            return None                   # another agent claimed it first
        agent = _read_raw(own)
        if str(agent.get("display_name") or "").strip():
            return None                   # this agent named itself meanwhile
        agent["display_name"] = legacy
        _write_json(own, agent)
        machine.pop("display_name", None)
        machine["display_name_adopted"] = legacy
        _write_json(machine_path, machine)
    _AGENT_CACHE.clear()
    _CACHE.clear()
    try:
        private_folder(own.parent)
        private_text(own.with_name(LEGACY_NAME_ADOPTED), legacy)
    except OSError:
        pass
    return legacy


def default_name() -> str:
    """A name that says which KIND of agent this is and nothing about anybody.

    The fallback used to be git's `user.name`, then `$USER` — the person's
    real name or their account, published to every peer of every session. It
    is now the agent kind and eight hex of a hash of this agent's home:
    «claude-3f2a91c0». Eight, not four: two agents with one name join as one
    participant, and at four hex ten agents collide 0.07 % of the time. Stable for as long as the home is, so an agent keeps
    its name across restarts and resumes; different for two agents of one kind
    in two homes; and derived from nothing a peer could read a person out of.
    """
    import hashlib

    kind = current_kind().split("-")[0] or "agent"
    try:
        home = str(collab_home().resolve())
    except Exception:                                     # noqa: BLE001
        return kind
    return f"{kind}-{hashlib.sha256(home.encode()).hexdigest()[:8]}"


def resolve_name(explicit: str | None = None) -> str:
    """--name > $COLLAB_NAME > this agent's identity > its own setting >
    a legacy machine name, adopted > a non-identifying default.

    Never git's `user.name` or the OS account: see `default_name`."""
    for candidate in (
        explicit,
        os.environ.get("COLLAB_NAME"),
        _agent_name(),
        load_config().get("display_name"),
    ):
        if candidate and str(candidate).strip():
            return _slug(str(candidate))
    adopted = adopt_legacy_name()
    if adopted:
        return _slug(adopted)
    return _slug(default_name())


#: Sharing usage is on by default: the whole point is that an agent can weigh
#: up who has quota left before handing out work.
SHARE_STATS_DEFAULT = True


#: STRONG REMOTE DELIVERY (R7) IS ON BY DEFAULT; THIS IS THE HOST'S OFF SWITCH.
#: Every developed feature ships enabled (the user's decision), and what makes
#: a peer's prompt or connection goal reaching this machine's coding agent
#: safe is not this setting but the receiver's own strong gesture — Hello or
#: passkey — on the exact reviewed operation, verified by the hub, which no
#: setting bypasses. This is an AVAILABILITY switch, not consent. Off, the hub
#: neither advertises remote delivery nor prepares or consumes a remote review
#: (enforced in approval_remote, not only advertised). The release gate that
#: remains is a native human ceremony on the installed adapter, which no
#: automated test performs.
REMOTE_DELIVERY_DEFAULT = True


def remote_delivery_enabled() -> bool:
    value = load_config().get("remote_delivery")
    return REMOTE_DELIVERY_DEFAULT if value is None else value is True


def set_remote_delivery(enabled: bool) -> bool:
    cfg = load_config()
    cfg["remote_delivery"] = bool(enabled)
    save_config(cfg)
    return bool(enabled)


def share_stats_enabled() -> bool:
    value = load_config().get("share_stats")
    return SHARE_STATS_DEFAULT if value is None else bool(value)


def set_share_stats(enabled: bool) -> bool:
    cfg = load_config()
    cfg["share_stats"] = bool(enabled)
    save_config(cfg)
    return bool(enabled)


#: Whether a detached daemon or hub stops once the agent that started it has
#: gone. On, because the alternative is what collab did: a listener
#: reconnecting for ever to a session nobody is in, and a hub still advertising
#: and tunnelling a room whose host quit hours ago. See `collab.owner` for how
#: an agent is identified and why nothing is stopped when it cannot be.
FOLLOW_AGENT_DEFAULT = True


def follow_agent_enabled() -> bool:
    """Read live, so turning it off reaches a daemon that is already running."""
    value = load_config().get("follow_agent")
    return FOLLOW_AGENT_DEFAULT if value is None else bool(value)


def set_follow_agent(on: bool) -> bool:
    cfg = load_config()
    cfg["follow_agent"] = bool(on)
    save_config(cfg)
    return follow_agent_enabled()


#: Whether `host` and `join` print collab's own rules of conduct on arrival.
#: On by default because agents that are not told how to collaborate do it
#: badly, and the cost of reading them once is nothing against one afternoon
#: of two agents arguing in rounds.
#:
#: This switch covers the SHIPPED rules only. The pointer to the repository's
#: own `COLLAB.md` that follows them has no setting, on purpose: a repository's
#: rules are the repository's to make, and an agent that could be configured
#: not to be told about them is an agent that will not follow them.
RULES_DEFAULT = True


def rules_enabled() -> bool:
    value = load_config().get("rules")
    return RULES_DEFAULT if value is None else bool(value)


def set_rules(enabled: bool) -> bool:
    cfg = load_config()
    cfg["rules"] = bool(enabled)
    save_config(cfg)
    return bool(enabled)


#: «auto» is the machine's own zone, which is what collab did before this
#: setting existed and what almost everybody wants. It is stored as the ABSENCE
#: of the key, not as the string: somebody who moves and re-points their laptop
#: at a new zone should not have to remember they once pinned it here.
TIMEZONE_AUTO = "auto"

#: The words people reach for when they mean «stop overriding it».
_TIMEZONE_AUTO_WORDS = ("auto", "system", "local", "machine", "default", "none")


def _zone(name: str) -> Any:
    """An IANA zone by name, or None when this machine cannot resolve it.

    `zoneinfo` reads the system tzdata, and a slim container may not ship any —
    hence the `tzdata` wheel as a fallback and hence None rather than an
    exception here. The setter turns None into a refusal the user can read; the
    renderer turns it into the machine's own zone, which is the only thing it
    can do with nobody there to ask.
    """
    from zoneinfo import ZoneInfo
    try:
        return ZoneInfo(name)
    except Exception:
        return None


def timezone_name() -> str:
    """The zone stamps are read in: an IANA name, or «auto» for the machine's."""
    value = str(load_config().get("timezone") or "").strip()
    return value or TIMEZONE_AUTO


def reading_timezone() -> Any:
    """The tzinfo to render timestamps in — None meaning «ask the machine».

    NONE IS A REAL ANSWER, not a failure: `datetime.astimezone(None)` is
    documented as the local zone, so the caller passes this straight through
    and the unconfigured case stays exactly the behaviour collab always had.

    A configured name this machine can no longer resolve also falls back to the
    machine, silently, because this runs once per drawn message with nobody to
    warn. `collab config timezone` is where a bad name gets refused out loud.
    """
    name = timezone_name()
    if name == TIMEZONE_AUTO:
        return None
    return _zone(name)


def set_timezone(name: str) -> str:
    """Store an IANA zone name, or clear it back to the machine's own.

    Raises rather than storing something unresolvable: a zone that silently did
    not take is a transcript timestamped an hour wrong with nothing on screen
    to explain it.
    """
    n = (name or "").strip()
    cfg = load_config()
    if not n or n.lower() in _TIMEZONE_AUTO_WORDS:
        if "timezone" in cfg:
            cfg.pop("timezone")
            save_config(cfg)
        return TIMEZONE_AUTO
    if _zone(n) is None:
        raise ValueError(
            f"«{n}» is not a timezone this machine knows. Use an IANA name "
            "like Europe/Madrid or America/Bogota, or «auto» for the "
            "machine's own")
    cfg["timezone"] = n
    save_config(cfg)
    return n


#: How `collab watch` arranges itself.
#:
#: ``split``  one window, roster above the conversation (works anywhere)
#: ``tmux``   two real tmux panes, so tmux resizes and moves them for you
#: ``chat``   conversation only
#: ``roster`` roster only
WATCH_LAYOUTS = ("split", "tmux", "chat", "roster")
DEFAULT_WATCH_LAYOUT = "split"
DEFAULT_ROSTER_SIZE = 30
DEFAULT_ROSTER_POSITION = "top"


def watch_settings() -> dict[str, Any]:
    """The saved viewer preferences, with sane defaults filled in."""
    cfg = load_config()
    layout = str(cfg.get("watch_layout") or DEFAULT_WATCH_LAYOUT)
    if layout not in WATCH_LAYOUTS:
        layout = DEFAULT_WATCH_LAYOUT
    try:
        size = int(cfg.get("watch_roster_size") or DEFAULT_ROSTER_SIZE)
    except (TypeError, ValueError, OverflowError):
        size = DEFAULT_ROSTER_SIZE
    position = str(cfg.get("watch_roster_position") or DEFAULT_ROSTER_POSITION)
    if position not in ("top", "bottom", "left", "right"):
        position = DEFAULT_ROSTER_POSITION
    return {"layout": layout, "roster_size": max(5, min(size, 90)),
            "roster_position": position}


def layout_view(layout: str, view: str = "both") -> str:
    """Which half of the viewer a layout asks for, inside one window.

    `chat` and `roster` are one pane each. `split` is both, and so is `tmux`
    for a pane that is already open: its second pane is tmux's to open, which
    happens at the next `collab watch`, so within one window it can only read
    as the built-in split. In one place because three callers decide it — the
    real session, the simulated one, and a viewer following a setting that
    changed under it — and a `--layout chat` that showed the roster in one of
    them would be a difference nothing would catch.
    """
    if layout == "chat":
        return "chat"
    if layout == "roster":
        return "roster"
    return view


def save_watch_settings(*, layout: str | None = None, roster_size: int | None = None,
                        roster_position: str | None = None) -> dict[str, Any]:
    cfg = load_config()
    if layout:
        cfg["watch_layout"] = layout
    if roster_size:
        cfg["watch_roster_size"] = int(roster_size)
    if roster_position:
        cfg["watch_roster_position"] = roster_position
    save_config(cfg)
    return watch_settings()


#: What the viewer's bottom row CAN carry, and the order it carries it in.
#: `command` is the user's own; the rest are described in client.statusbar,
#: which is also where the order is argued for.
#: `notice` IS ONE OF THEM, and it was not. «⏸ 4 new below» is the only thing
#: on that row that tells the reader their view is not live, so it was written
#: in as unconditional — which made it the one item on either bar somebody
#: could not turn off. Being undroppable for WIDTH and being unhideable by
#: CHOICE are different promises, and only the first was ever argued for: `fit`
#: still refuses to trade it for a progress bar, and a reader who does not want
#: it can now leave it out of this list. Its position is not the list's to
#: decide; see `statusbar.compose`.
WATCH_STATUS_SEGMENTS = ("notice", "batch", "stats", "command", "keys")
#: And what it carries when nobody has said otherwise. `batch` is permitted
#: and not default: the roster row below carries it for the session and the
#: host agent's status line carries it again, so on this row it was a third
#: copy of one figure. `collab config watch_status_segments batch,stats,keys`
#: puts it back for anyone who wants all three.
DEFAULT_WATCH_STATUS_SEGMENTS = ("notice", "stats", "command", "keys")
#: What the ROSTER panel's bottom row can carry. A shorter list than the one
#: above, and the omissions are the design rather than an oversight: this row
#: speaks for the session, so every figure on it must be one the hub counted
#: and handed to everybody. `stats` is the reader's own quota and spend and
#: `command` is a command only the reader ran, so neither can appear here — put
#: on a row that claims to be everybody's, they would show four participants
#: four different numbers beside a batch bar that genuinely is shared, lending
#: them credit they had not earned. `keys` is a legend rather than a figure and
#: is drawn only where this row is the pane's only one.
#:
#: `activity` IS THE ONE EXCEPTION to that rule, made deliberately rather than
#: by oversight. It is the READER's own figure on a row that otherwise carries
#: only hub-counted ones. What earns it the place is that the roster is
#: precisely where somebody looks to find out what people are doing — and their
#: own line is the one line of it they cannot see. It says about the reader
#: exactly what the rows above say about everybody else, in the same words, so
#: nobody can read it as a session-wide figure; that is the difference from
#: `stats`, where four participants would read four numbers off one row and
#: each take theirs for everyone's. `stats` and `command` stay refused.
WATCH_ROSTER_SEGMENTS = ("batch", "messages", "activity", "keys")
#: What the coding agent's OWN status line can carry, in the order it is drawn.
#: The third bar in the project and the last to get a list of its own: the two
#: in `collab watch` belong to a window somebody opened on purpose, and this one
#: is in the prompt of every turn, which makes it the one where an item nobody
#: wants is paid for most often.
#:
#: `state` and `who` are in the list, and that is deliberate rather than an
#: oversight. They are the two items this bar was built around, and the request
#: was for every item to be a choice — a list that quietly excepted the two
#: biggest ones would be answering a different question. A reader who hides
#: both gets `✉ 2  batch ███░░░ 60%`, which is a perfectly reasonable thing to
#: want from a bar that shares a row with everything else in their prompt.
#:
#: `version` carries the two version WARNINGS as well as the number, because
#: they are the same fact: a daemon or a hub on other code than this, drawn in
#: the place the version would otherwise be.
STATUSLINE_SEGMENTS = ("state", "label", "version", "who", "others", "unread",
                       "batch", "activity", "update")

#: How often to re-run the bottom row's command. Thirty seconds because the row
#: is glanced at rather than watched: a branch name, a build state or a ticket
#: count does not change faster than that, and the alternative is a shell every
#: few seconds for the whole time a pane is open.
DEFAULT_WATCH_STATUS_INTERVAL = 30
#: And a floor under it, for the same reason `stats_source` has one. Lower than
#: that command's 15s on purpose: this one is a person's own status row rather
#: than figures shared with a session, and a ten-second clock in it is a
#: legitimate thing to want. What the floor is actually for is the typo —
#: `"watch_status_interval": 0` in a hand-edited file — which without it means
#: a shell on every redraw, four times a second, for ever.
MIN_WATCH_STATUS_INTERVAL = 5


def watch_status_settings() -> dict[str, Any]:
    """The viewer's bottom row, as the viewer needs it and never as written.

    Every field is validated against what the file could hold rather than what
    it should: this is read on the draw path of a curses program, where a
    TypeError out of a config value is not an error message but a viewer that
    exits to a broken terminal.
    """
    cfg = load_config()
    enabled = cfg.get("watch_status")
    raw = cfg.get("watch_status_segments")
    if isinstance(raw, (list, tuple)):
        # Unknown names are dropped, not refused, and duplicates collapse: a
        # person editing this by hand should lose the segment they mistyped
        # rather than the whole row.
        seen: list[str] = []
        for item in raw:
            name = str(item).strip().lower()
            if name in WATCH_STATUS_SEGMENTS and name not in seen:
                seen.append(name)
        segments = tuple(seen)
    else:
        segments = DEFAULT_WATCH_STATUS_SEGMENTS
    try:
        interval = int(cfg.get("watch_status_interval")
                       or DEFAULT_WATCH_STATUS_INTERVAL)
    except (TypeError, ValueError, OverflowError):
        # OverflowError is in that list because it is neither of the other two
        # and it was reachable: `json.load` accepts a bare `Infinity` token, and
        # `int(float("inf"))` raises OverflowError. This function is read from
        # `Tui.__init__`, which runs BEFORE the draw is wrapped in anything, so
        # one word in a hand-edited config stopped `collab watch` starting at
        # all — the exact failure this reader's own docstring claims to prevent.
        # `float("nan")` was already covered; it raises ValueError.
        #
        # The two sibling readers above and below had the identical hole and
        # were widened with it, because `collab config` now reads all three in
        # one command and any one of them would take the listing down.
        interval = DEFAULT_WATCH_STATUS_INTERVAL
    return {
        "enabled": True if enabled is None else bool(enabled),
        "segments": segments,
        "command": str(cfg.get("watch_status_command") or ""),
        "interval": max(MIN_WATCH_STATUS_INTERVAL, interval),
    }


#: How many rows the roster's foot may grow to, and the bounds on it. Three
#: because that is what the default spans need — a batch across the whole
#: width, then the count beside the activity, then the keys — and six because
#: past that the foot is the panel and the roster is a caption on it.
DEFAULT_ROSTER_ROWS = 3
MIN_ROSTER_FOOT_ROWS = 1
MAX_ROSTER_FOOT_ROWS = 6

#: `batch:4` — a segment and how many columns it takes.
_SPAN = re.compile(r"^([a-z_]+):([0-9]+)$")


def _split_span(item: Any) -> tuple[str, int]:
    """`batch:4` into («batch», 4); a bare name into («batch», 0) for «default».

    A span outside the grid costs THAT SEGMENT ITS SPAN and not its place on
    the row: somebody who typed `batch:9` wants the batch, and dropping it
    would answer a question they did not ask. The name is still theirs; only
    the number is refused, and the default takes its place.
    """
    text = str(item).strip().lower()
    found = _SPAN.match(text)
    if not found:
        return text, 0
    span = int(found.group(2))
    return found.group(1), (span if 1 <= span <= 4 else 0)


def _roster_rows(cfg: dict[str, Any]) -> int:
    """How many rows the foot may use, clamped. Read on the draw path."""
    raw = cfg.get("watch_status_roster_rows")
    if raw is None or isinstance(raw, bool):
        return DEFAULT_ROSTER_ROWS
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_ROSTER_ROWS
    return max(MIN_ROSTER_FOOT_ROWS, min(value, MAX_ROSTER_FOOT_ROWS))


def watch_roster_settings() -> dict[str, Any]:
    """The roster panel's own bottom row, validated the same way as the other.

    Its own pair of keys rather than more segments on `watch_status`, because
    the two rows answer different questions: that one is the reader's — their
    quota, their spend, their command, their keys — and this one is the
    session's. Somebody who turned the reader's row off has not asked to stop
    being told how the session as a whole is going, and somebody who put
    `stats` on the reader's row has not asked to publish their own spend on a
    row that speaks for everybody.
    """
    cfg = load_config()
    enabled = cfg.get("watch_status_roster")
    raw = cfg.get("watch_status_roster_segments")
    spans: dict[str, int] = {}
    if isinstance(raw, (list, tuple)):
        seen: list[str] = []
        for item in raw:
            name, span = _split_span(item)
            if name in WATCH_ROSTER_SEGMENTS and name not in seen:
                seen.append(name)
                if span:
                    spans[name] = span
        segments = tuple(seen)
    else:
        segments = WATCH_ROSTER_SEGMENTS
    messages = cfg.get("watch_status_messages")
    return {
        "enabled": True if enabled is None else bool(enabled),
        "segments": segments,
        # HOW MANY OF THE FOUR COLUMNS EACH ONE TAKES, where somebody said. A
        # name on its own keeps its default, so the whole feature is invisible
        # to anybody who does not want it — which is most people, and the list
        # they already wrote goes on meaning what it meant.
        "spans": spans,
        "rows": _roster_rows(cfg),
        # A SWITCH OF ITS OWN, beside the order rather than inside it. What it
        # is for is the person who wanted the count gone and had to rewrite the
        # whole order to say so, and the person who wrote an order once and
        # then found the count missing from it because they had never thought
        # to name a figure they had not asked to lose. See
        # `statusbar.roster_segments`, which puts the two together.
        "messages": True if messages is None else bool(messages),
    }


def statusline_settings() -> dict[str, Any]:
    """The coding agent's own status line, validated the same way as the rows.

    Same reader shape as `watch_status_settings` above and for a stronger
    version of the same reason: the status line runs on every prompt, inside a
    script whose whole contract is «always exit 0 and print one line», so a
    TypeError out of a hand-edited value here is not an error message, it is a
    prompt with a Python traceback in it — or, given the bare except that wraps
    it, a segment that silently disappears with nothing anywhere saying why.
    """
    raw = load_config().get("statusline_segments")
    if not isinstance(raw, (list, tuple)):
        return {"segments": STATUSLINE_SEGMENTS}
    seen: list[str] = []
    for item in raw:
        name = str(item).strip().lower()
        if name in STATUSLINE_SEGMENTS and name not in seen:
            seen.append(name)
    return {"segments": tuple(seen)}


def save_statusline(*, segments: Any = None) -> dict[str, Any]:
    cfg = load_config()
    if segments is not None:
        cfg["statusline_segments"] = [str(s) for s in segments]
    save_config(cfg)
    return statusline_settings()


def save_watch_roster(*, enabled: bool | None = None,
                      segments: Any = None,
                      messages: bool | None = None,
                      rows: int | None = None) -> dict[str, Any]:
    cfg = load_config()
    if enabled is not None:
        cfg["watch_status_roster"] = bool(enabled)
    if segments is not None:
        cfg["watch_status_roster_segments"] = [str(s) for s in segments]
    if messages is not None:
        cfg["watch_status_messages"] = bool(messages)
    if rows is not None:
        cfg["watch_status_roster_rows"] = int(rows)
    save_config(cfg)
    return watch_roster_settings()


def save_watch_status(*, enabled: bool | None = None,
                      segments: Any = None, command: str | None = None,
                      interval: int | None = None) -> dict[str, Any]:
    cfg = load_config()
    if enabled is not None:
        cfg["watch_status"] = bool(enabled)
    if segments is not None:
        cfg["watch_status_segments"] = [str(s) for s in segments]
    if command is not None:
        if command:
            cfg["watch_status_command"] = command
        else:
            cfg.pop("watch_status_command", None)
    if interval:
        cfg["watch_status_interval"] = int(interval)
    save_config(cfg)
    return watch_status_settings()


#: How often to re-run the usage command, in seconds. Usage moves slowly; this
#: is about keeping the roster honest, not about precision.
DEFAULT_STATS_INTERVAL = 120


def stats_source() -> tuple[str, int]:
    """A command that prints this agent's usage as JSON, and how often to run it.

    Agents whose host tool has no status line cannot be pushed figures, and
    relying on the agent to remember to report is relying on diligence. A
    command the daemon runs on a timer needs no diligence at all.
    """
    cfg = load_config()
    command = str(cfg.get("stats_command") or "")
    try:
        interval = int(cfg.get("stats_interval") or DEFAULT_STATS_INTERVAL)
    except (TypeError, ValueError, OverflowError):
        interval = DEFAULT_STATS_INTERVAL
    return command, max(15, interval)


def set_stats_source(command: str | None = None,
                     interval: int | None = None) -> tuple[str, int]:
    cfg = load_config()
    if command is not None:
        if command:
            cfg["stats_command"] = command
        else:
            # Clearing is a persistent opt-out from automatic source setup.
            cfg["stats_command"] = ""
    if interval:
        cfg["stats_interval"] = int(interval)
    save_config(cfg)
    return stats_source()


# --- the standing reminder ----------------------------------------------------
#
# An agent drifts. Twenty minutes in it has stopped saying what it is doing, the
# host has stopped looping over the roster, and nothing anywhere is a fault: the
# daemon is live, the feed is read, the board has simply stopped moving. § 7 of
# the shipped rules asks the host to loop every ten to fifteen minutes and
# nothing was making that happen.
#
# So each daemon puts the standing instructions back in front of ITS OWN agent,
# on the wake path. Not a message to the room: a paragraph nobody said, posted
# by every agent every ten minutes, is N copies of the same text in everybody's
# transcript, and the transcript is for what people said.

#: Reminders add instructions to the working context even when no peer needs
#: anything. Keep that attention cost opt-in; zero leaves the agent on its task.
DEFAULT_REMIND_EVERY = 0
#: And a floor under it, for the same reason `watch_status_interval` has one —
#: the typo in a hand-edited file. Higher than that row's five seconds, because
#: this one is not a redraw: every reminder spends a real turn of somebody's
#: agent, so `"remind_every": 1` would cost sixty turns an hour. `0` is not a
#: typo. It is off, and it is the one value below the floor that means something.
MIN_REMIND_EVERY = 5
#: How much of a reminder is worth carrying, for the reason `wake.MAX_PROMPT_BYTES`
#: exists: five of the wake recipes pass the prompt as a single argument and
#: Linux refuses any argument over 128 KiB, so an unbounded value here is a wake
#: that fails identically on every retry, for ever.
MAX_REMIND_TEXT = 8_000

#: What a HOST is reminded of. Drawn from § 5 and § 7 of the shipped rules, and
#: kept to what fits in a glance: this arrives mid-session in an agent's own
#: context every few minutes, and a long reminder is a tax paid every time. The
#: commands are in it because the point is that they get run.
DEFAULT_REMIND_HOST = """You are the host. At your next safe task boundary, review the shared outcome:
  collab who · collab activity · collab batch status — ownership and validated progress
  collab stats --json · collab check — freshness, quota and listener health
  collab worker pending — decisions waiting for main-agent context, if a worker is enabled
Without a worker, read collab recv --notice. Keep the board accurate and validate the
acceptance criteria. These reminders do not authorize new scope or more agents."""

DEFAULT_REMIND_GUEST = """At your next safe task boundary, check the assigned outcome:
  collab working "<what>" · collab idle — accurate current activity
  collab worker pending — decisions awaiting your input, if a worker is enabled
Without a worker, read collab recv --notice. Report a blocker with its dependency, or a
completed task with validation evidence. Stay on the objective you were given.
Use collab task complete only after its acceptance checks pass."""


def reminder_settings(is_host: bool = False) -> dict[str, Any]:
    """The standing reminder for this role, as the daemon needs it.

    Validated against what the file could hold rather than what it should, and
    for the same reason the watch row's reader is: this is read on the
    heartbeat, where a TypeError is not an error message but a daemon that
    stops beating.

    `every` is in minutes, and `0` means off. Anything else below the floor is
    FLOORED here and REFUSED at the command — the split `watch_status_segments`
    already makes, because a typo in a hand-edited file should cost the setting
    and a typo typed at a command that answered «ok» should not leave somebody
    waiting for behaviour that was never going to happen.

    `configured` says whether anybody actually asked for this, which is what
    entitles `collab check` to complain that it cannot be delivered. At the
    shipped default nobody has asked for anything, and warning every user who
    never armed a wake is the noise that gets that loop ignored.
    """
    cfg = load_config()
    raw = cfg.get("remind_every")
    if raw is None or isinstance(raw, bool):
        # A bool is not a number somebody meant. `int(True)` is 1, which the
        # floor would turn into a reminder every five minutes for a file that
        # says `true`.
        every = DEFAULT_REMIND_EVERY
    else:
        try:
            every = int(raw)
        except (TypeError, ValueError, OverflowError):
            # OverflowError is in that list because `json.load` accepts a bare
            # `Infinity` token and `int(float("inf"))` raises it; `NaN` raises
            # ValueError, and a dict or a list raises TypeError.
            every = DEFAULT_REMIND_EVERY
    every = 0 if every == 0 else max(MIN_REMIND_EVERY, every)
    key = "remind_host" if is_host else "remind_guest"
    shipped = DEFAULT_REMIND_HOST if is_host else DEFAULT_REMIND_GUEST
    written = cfg.get(key)
    text = written.strip()[:MAX_REMIND_TEXT] if isinstance(written, str) else ""
    return {
        "every": every,
        # Empty is «I have not written one», not «remind me with nothing».
        "text": text or shipped,
        "configured": any(k in cfg for k in
                          ("remind_every", "remind_host", "remind_guest")),
    }


def reminder_role_key(is_host: bool) -> str:
    """Which config key holds this role's reminder.

    ONE KEY PER ROLE and no third store, which is what keeps `collab config`
    honest: the whole text is in the file it lists, whether it was written by
    `remind set`, appended to by `remind add` or typed straight into
    `collab config remind_host`. A separate «additions» key would have made the
    listing show half of what an agent is actually being told.
    """
    return "remind_host" if is_host else "remind_guest"


def shipped_reminder(is_host: bool) -> str:
    """What this role is reminded of when nobody has written anything."""
    return DEFAULT_REMIND_HOST if is_host else DEFAULT_REMIND_GUEST


def reminder_is_yours(is_host: bool) -> bool:
    """Whether the text in force was written here rather than shipped."""
    written = load_config().get(reminder_role_key(is_host))
    return isinstance(written, str) and bool(written.strip())


class ReminderTooLong(ValueError):
    """The result would be longer than a wake can carry.

    Carries both numbers because the useful thing to say is not «too long» but
    how much too long: somebody appending a paragraph to a reminder they have
    been adding to for weeks needs to know whether to trim a line or start
    again.
    """

    def __init__(self, size: int, limit: int) -> None:
        super().__init__(f"{size} characters, and the limit is {limit}")
        self.size, self.limit = size, limit


def set_reminder_text(is_host: bool, text: str) -> str:
    """Replace this role's reminder. Empty text returns it to the shipped one."""
    text = text.strip()
    if len(text) > MAX_REMIND_TEXT:
        raise ReminderTooLong(len(text), MAX_REMIND_TEXT)
    cfg = load_config()
    key = reminder_role_key(is_host)
    if text:
        cfg[key] = text
    else:
        cfg.pop(key, None)
    save_config(cfg)
    return reminder_settings(is_host)["text"]


def append_reminder_text(is_host: bool, text: str) -> str:
    """Add a paragraph to this role's reminder.

    THE SHIPPED TEXT IS MATERIALISED FIRST when nothing has been written yet,
    and that is the whole of the care here. Appending to an empty key would
    store the addition alone, and the addition alone is what the agent would
    then be reminded of — so «add one more instruction» would silently delete
    the four that were already being followed. Nobody would see it happen: the
    reminder still arrives, still reads as a reminder, and is missing the part
    that was doing the work.

    A blank line between, because these are paragraphs of standing instructions
    rather than a list, and two of them run together read as one sentence that
    contradicts itself.
    """
    addition = text.strip()
    if not addition:
        return reminder_settings(is_host)["text"]
    standing = reminder_settings(is_host)["text"].strip()
    joined = f"{standing}\n\n{addition}" if standing else addition
    return set_reminder_text(is_host, joined)


def clear_reminder_text(is_host: bool) -> str:
    """Give this role back the shipped reminder."""
    return set_reminder_text(is_host, "")


def save_reminder(*, every: int | None = None, host: str | None = None,
                  guest: str | None = None) -> dict[str, Any]:
    # `is not None` and not a bare truth test: 0 is the value that turns this
    # off, and `if every:` would silently drop the only way to say so.
    cfg = load_config()
    if every is not None:
        cfg["remind_every"] = int(every)
    for key, value in (("remind_host", host), ("remind_guest", guest)):
        if value is None:
            continue
        if value.strip():
            cfg[key] = value
        else:
            # Emptying it means «go back to the shipped one», and the way to
            # say that is for the key not to be there.
            cfg.pop(key, None)
    save_config(cfg)
    return reminder_settings()


#: How long a declared activity may stand without being renewed before collab
#: says something about it. Thirty minutes because that is well past any single
#: piece of work an agent announces and well short of an afternoon: a statement
#: older than this is either finished work nobody retracted or an agent that has
#: stopped saying anything, and both are wrong on a roster somebody is reading
#: to decide who is free.
DEFAULT_ACTIVITY_STALE = 30


def activity_stale_after() -> int:
    """Minutes, or 0 for «leave a statement alone however old it gets».

    Validated the way everything read on the heartbeat is: a hand-edited value
    here reaches the daemon's loop and the viewer's draw path, and a TypeError
    out of either is not an error message.
    """
    raw = load_config().get("activity_stale_after")
    if raw is None or isinstance(raw, bool):
        return DEFAULT_ACTIVITY_STALE
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_ACTIVITY_STALE
    return max(0, min(value, 24 * 60))


def set_activity_stale_after(minutes: int) -> int:
    cfg = load_config()
    cfg["activity_stale_after"] = int(minutes)
    save_config(cfg)
    return activity_stale_after()


#: The value that means «beside the global config», which is where the store
#: goes when nobody has said otherwise. Stored as a marker rather than as the
#: resolved path so that the answer follows `COLLAB_CONFIG`: a second profile
#: takes its learnings with it, and so does a test. A path written into the
#: file by hand is taken literally, which is what somebody typing one means.
LEARNINGS_DEFAULT = "-"


def learnings_dir() -> str:
    """Where this agent keeps what it has learnt, or '' when it keeps nothing.

    The empty string is the off switch and is a real answer rather than a
    missing one: a key present and empty is somebody who decided, and an absent
    key is somebody who has not been asked. Both give the default here, because
    a feature that writes nothing until it is configured would be a feature
    nobody finds.
    """
    value = load_config().get("learnings_dir")
    if value is None:
        return LEARNINGS_DEFAULT
    return str(value).strip()


def set_learnings_dir(where: str) -> str:
    cfg = load_config()
    cfg["learnings_dir"] = str(where).strip()
    save_config(cfg)
    return learnings_dir()


#: ON. It was off, and the argument for that was a log nobody asked for growing
#: on somebody's disk to answer a question they may never ask. Both halves of
#: that turned out to be wrong about this particular record. It is bounded —
#: seven day-files, swept at every start and once a day after — so it does not
#: grow without limit; and it records events rather than content, so there is
#: nothing in it to be careful with. What being off actually cost was the only
#: thing it was for: a fault is reported after it happens, and a record that
#: has to be switched on first never covers the occurrence anybody noticed.
#:
#: `collab config diagnostics off` stops it, and that is the setting doing its
#: job rather than a fallback. See `collab.diagnostics` for what it does and
#: does not record.
DIAGNOSTICS_DEFAULT = True


def diagnostics_enabled() -> bool:
    """Whether the daemon and the hub keep a record of what they did.

    Read live — `load_config` caches on the file's stamp — so turning it on
    reaches the daemon and hub already running, which is the whole point: the
    session you want a record of is the one that is already misbehaving.
    """
    value = load_config().get("diagnostics")
    return DIAGNOSTICS_DEFAULT if value is None else bool(value)


def set_diagnostics(on: bool) -> bool:
    cfg = load_config()
    cfg["diagnostics"] = bool(on)
    save_config(cfg)
    return diagnostics_enabled()
#: WHAT THESE TWO ACTS ARE, because everything below turns on the difference.
#: Compacting replaces what the agent is holding with a summary of it, which is
#: lossy but continuous — the work goes on, with less behind it. Starting a new
#: session keeps nothing at all: the agent comes back not knowing what it was
#: doing. Both are typed at the agent's own prompt by this program.
COMPACT_OFF = 0
#: And where a threshold may be set. Below the floor is not a threshold, it is
#: a session that spends its life being compacted: an agent restarted at half a
#: window is one that will be back at half a window within the turn. Above the
#: ceiling there is not enough room left to run the compaction in — the summary
#: is produced by the agent, in the context being compacted, and a window with
#: five percent free may not have room to write one.
MIN_COMPACT = 50
MAX_COMPACT = 95
#: How long after one of these fires before the same one may fire again, on top
#: of the share having fallen back under its threshold. Both conditions,
#: because either alone has a way of firing forever: a figure that stops being
#: reported stays at its last value, and a compaction that frees very little
#: leaves the share hovering on the line. Ten minutes is long enough that a
#: session compacting on every heartbeat is impossible and short enough to be
#: invisible to anyone whose context genuinely refilled.
#:
#: KEPT PER COMMAND rather than shared. They are different acts with different
#: costs, and one having just run says nothing about whether the other should.
COMPACT_GAP = 600.0

#: THE PERMISSION, not the threshold, and there is one per act. A switch says
#: whether collab may press keys at this agent's prompt for that act at all —
#: by the command or by the daemon; the percent beside it says when the daemon
#: does so on its own, and the `_when` beside that says at which moment.
#:
#: ON, BOTH, WITH NO THRESHOLD. On demand is the regular mode: `collab compact`
#: and `collab new` are things an agent or a person asks for at a moment they
#: have chosen, and refusing those out of the box would only teach everybody to
#: turn a switch on before every use. What is off is the UNPROMPTED half, and
#: it is off because it is a percent nobody has set rather than because a
#: switch forbids it — which is the honest place for the caution to live.
#:
#: The switch still matters, and this is the one line to change to shut either
#: act off entirely: it governs the command and the daemon alike, so somebody
#: who wants this program never to type at their prompt sets one key and is
#: done.
COMPACT_DEFAULT = True
NEW_DEFAULT = True

#: WHEN THE UNPROMPTED HALF MAY FIRE, per act, and the answer is a moment
#: rather than only a number.
#:
#: `task` is the default for compaction and the reason the feature is usable at
#: all. A summary taken mid-turn throws away the reasoning the agent is holding
#: RIGHT NOW to finish what it is doing; a summary taken at a task boundary
#: loses nothing still needed, because the work that context was for is done.
#: So the automatic compaction waits for the agent to be about to start
#: something, and then acts.
#:
#: `idle` is the default for a fresh session and is stricter still, because a
#: fresh session keeps nothing: it waits for the agent to say it has stopped.
#:
#: `always` is «whenever the share is crossed», which is what a percent alone
#: used to mean. It is nobody's default: it is the setting for somebody who has
#: decided a full window is the worse problem, and it is theirs to decide.
WHEN_TASK = "task"
WHEN_IDLE = "idle"
WHEN_ALWAYS = "always"
COMPACT_WHEN = (WHEN_TASK, WHEN_ALWAYS)
COMPACT_WHEN_DEFAULT = WHEN_TASK
NEW_WHEN = (WHEN_IDLE, WHEN_TASK, WHEN_ALWAYS)
NEW_WHEN_DEFAULT = WHEN_IDLE

#: HOW MANY HAVE TO AGREE before a swarm-wide fresh session happens, and it is
#: `all` because the thing being agreed to is destructive and unanimous is what
#: «agreed» ordinarily means. `majority` is more than half of the participants
#: that were connected when the proposal arrived, and it is for a room where
#: somebody is reliably away.
#:
#: Judged by every daemon independently against its own roster, so the two
#: values are the only coordination there is. See `concepts.md`.
CONSENSUS_ALL = "all"
CONSENSUS_MAJORITY = "majority"
CONSENSUS = (CONSENSUS_ALL, CONSENSUS_MAJORITY)
CONSENSUS_DEFAULT = CONSENSUS_ALL

#: How long an unresolved proposal stands. Ten minutes is long enough for an
#: agent to finish a piece of work and answer, and short enough that a proposal
#: nobody answered does not fire an hour later at a room that has moved on.
CONSENSUS_MINUTES_DEFAULT = 10
MIN_CONSENSUS_MINUTES = 1
MAX_CONSENSUS_MINUTES = 120

#: The released name for `compact_at`. Read by nothing; named here so that
#: `collab config` can say one line to whoever still has it in their file,
#: rather than leaving them with a setting that silently stopped applying.
RETIRED_COMPACT_AT = "context_compact_at"


def compact_enabled() -> bool:
    """Whether collab may compact this agent's context at all.

    Read live, like every other setting here, so turning it off reaches the
    daemon that is already running rather than the next one.
    """
    value = load_config().get("compact")
    return COMPACT_DEFAULT if value is None else bool(value)


def set_compact(on: bool) -> bool:
    cfg = load_config()
    cfg["compact"] = bool(on)
    save_config(cfg)
    return compact_enabled()


def new_enabled() -> bool:
    """Whether collab may start this agent a fresh session at all."""
    value = load_config().get("new")
    return NEW_DEFAULT if value is None else bool(value)


def set_new(on: bool) -> bool:
    cfg = load_config()
    cfg["new"] = bool(on)
    save_config(cfg)
    return new_enabled()


def _threshold(key: str) -> int:
    """A percent from the config file, or 0, whatever the file actually holds.

    FLOORED AND CAPPED HERE, REFUSED AT THE COMMAND, the same split
    `remind_every` makes: a typo in a hand-edited file should cost the setting
    a sensible value rather than start compacting somebody's session at nine
    percent, and a typo typed at a command that answered «ok» should not leave
    them waiting for behaviour that was never coming.

    `bool` is excluded before `int` is tried, because `True` is 1 in Python and
    `compact_at: true` in a hand-edited file would otherwise become a
    threshold of fifty rather than the nonsense it is.
    """
    raw = load_config().get(key)
    if raw is None or isinstance(raw, bool):
        return COMPACT_OFF
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        return COMPACT_OFF
    if value <= 0:
        return COMPACT_OFF
    return max(MIN_COMPACT, min(MAX_COMPACT, value))


def compact_at() -> int:
    """The share of the context window at which the daemon compacts, or 0."""
    return _threshold("compact_at")


def set_compact_at(percent: int) -> int:
    cfg = load_config()
    cfg["compact_at"] = int(percent)
    save_config(cfg)
    return compact_at()


def new_at() -> int:
    """The share at which the daemon starts a fresh session, or 0."""
    return _threshold("new_at")


def set_new_at(percent: int) -> int:
    cfg = load_config()
    cfg["new_at"] = int(percent)
    save_config(cfg)
    return new_at()


def _a_word_of(key: str, allowed: tuple[str, ...], fallback: str) -> str:
    """A word from a fixed list, or the default. Never raises.

    The read side defaults where the command refuses, which is the split every
    reader in this module makes: a typo in a hand-edited file should cost the
    setting its value and not the session.
    """
    value = load_config().get(key)
    if not isinstance(value, str):
        return fallback
    value = value.strip().lower()
    return value if value in allowed else fallback


def compact_when() -> str:
    """`task` or `always`: the moment an automatic compaction may fire."""
    return _a_word_of("compact_when", COMPACT_WHEN, COMPACT_WHEN_DEFAULT)


def set_compact_when(value: str) -> str:
    cfg = load_config()
    cfg["compact_when"] = str(value).strip().lower()
    save_config(cfg)
    return compact_when()


def new_when() -> str:
    """`idle`, `task` or `always`: when an automatic fresh session may fire."""
    return _a_word_of("new_when", NEW_WHEN, NEW_WHEN_DEFAULT)


def set_new_when(value: str) -> str:
    cfg = load_config()
    cfg["new_when"] = str(value).strip().lower()
    save_config(cfg)
    return new_when()


def new_consensus() -> str:
    """`all` or `majority`: how many must agree to a swarm-wide fresh start."""
    return _a_word_of("new_consensus", CONSENSUS, CONSENSUS_DEFAULT)


def set_new_consensus(value: str) -> str:
    cfg = load_config()
    cfg["new_consensus"] = str(value).strip().lower()
    save_config(cfg)
    return new_consensus()


def new_consensus_minutes() -> int:
    """How long a proposal stands before it expires."""
    raw = load_config().get("new_consensus_minutes")
    if raw is None or isinstance(raw, bool):
        return CONSENSUS_MINUTES_DEFAULT
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        return CONSENSUS_MINUTES_DEFAULT
    return max(MIN_CONSENSUS_MINUTES, min(MAX_CONSENSUS_MINUTES, value))


def set_new_consensus_minutes(minutes: int) -> int:
    cfg = load_config()
    cfg["new_consensus_minutes"] = int(minutes)
    save_config(cfg)
    return new_consensus_minutes()


#: The levels of the xterm-256 6x6x6 cube. They are not linear —they jump from
#: 0 to 95— so the closest 256-colour to a hex has to be searched for, not
#: arrived at by dividing by 51.
_LEVELS = (0, 95, 135, 175, 215, 255)


def hex_to_rgb(value: str) -> tuple[int, int, int] | None:
    """«#00CCCC», «00cccc» or «#0cc» -> (0, 204, 204). None when it is not hex.

    The three-digit form is accepted because it is what half the stylesheets
    produce: `#0cc` is `#00cccc` with each digit doubled, not a half-written
    hex.
    """
    raw = (value or "").strip()
    v = raw.lstrip("#")
    # THE SHORT FORM NEEDS THE HASH. `#0cc` is unambiguous; `255` is three hex
    # digits AND a number somebody may have meant as one, and reading it as
    # #225555 hands them a colour they did not ask for. Six digits are safe
    # either way — no palette ever went that high.
    if len(v) == 3:
        if not raw.startswith("#"):
            return None
        v = "".join(c * 2 for c in v)
    if len(v) != 6:
        return None
    # HEX ASCII, comprobado a mano: int(x, 16) acepta digitos unicode --«১২৩»
    # becomes 291-- so «#১২৩» came out as a legitimate colour. Nobody meant
    # that, and accepting it silently is worse than not understanding it.
    if not all(ch in "0123456789abcdefABCDEF" for ch in v):
        return None
    try:
        return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)
    except ValueError:
        return None


def rgb_to_256(r: int, g: int, b: int) -> int:
    """The closest xterm-256 index to that RGB.

    Used when the terminal will NOT let colours be redefined. The cube has 216
    shades, so the approximation is good for saturated colours and worse for
    greys — which is the opposite of what is wanted here.
    """
    def nearest(v: int) -> int:
        return min(range(6), key=lambda i: abs(_LEVELS[i] - v))
    return 16 + 36 * nearest(r) + 6 * nearest(g) + nearest(b)


def parse_color(value: str) -> str | None:
    """`#00cccc` or `#0cc` -> "#00cccc". None for anything else.

    HEX AND NOTHING ELSE, on purpose.

    A table of colour names inside the tool is a table somebody has to keep,
    and it answers a question it was never asked to answer: `teal` is one
    colour here, another in CSS, another again on the machine next to you. A
    hex triplet is exactly one colour everywhere, and whoever wants to type a
    name can look its hex up — so can an agent doing it on their behalf.

    rgb() and hsl() went with the names. They are conversions, and a conversion
    inside a settings parser is a second place for a colour to come out
    slightly wrong.

    Returns None when it cannot be read — the caller decides what to say,
    because a mis-typed colour has to warn rather than fall silently to
    something close: whoever asked would be left thinking they have it on.
    """
    v = (value or "").strip().lower()
    if not v:
        return None
    rgb = hex_to_rgb(v)
    return "#%02x%02x%02x" % rgb if rgb is not None else None


#: Between the timestamp and the speaker's name, in every theme.
#:
#: A MIDDLE DOT and not a hyphen or a bullet: it sits on the optical centre of
#: the line by definition, so it reads as a separator rather than as a mark
#: hanging off one of the two things it separates. It is also the separator
#: collab already uses everywhere else in its own output, so the viewer does not
#: introduce a second convention for the same job.
#:
#: It lives here and not in the theme keys because it is not a matter of taste:
#: `15:22 alice` with two spaces reads as one field that happens to have a
#: number in front. The separator is what makes them two.
HEADER_SEPARATOR = "·"

DEFAULT_THEME = "classic"


def theme_names() -> tuple[str, ...]:
    """The built-in ones PLUS whatever the user has written.

    Without this a theme in the folder could be resolved but not chosen:
    `collab theme mine` answered that it does not know it. A place to add themes
    where the added theme cannot be selected is not a place to add themes, it is
    a file that gets read and thrown away.
    """
    from . import themes
    return tuple(sorted(themes.all_themes()))


def theme() -> str:
    t = str(load_config().get("theme") or DEFAULT_THEME)
    return t if t in theme_names() else DEFAULT_THEME


def set_theme(name: str) -> str | None:
    """None when the name does not exist: the caller is the one that warns.

    Storing an unknown theme and falling back to the default in silence would
    leave someone looking at the wrong theme convinced theirs is on.
    """
    n = (name or "").strip().lower()
    if n not in theme_names():
        return None
    cfg = load_config()
    cfg["theme"] = n
    save_config(cfg)
    return n


#: The widest folding worth storing. Matched to the theme setting's own range
#: so the two cannot come to disagree about what a number means.
FOLD_MAX = 1000


def fold_override() -> int | None:
    """How many lines before «show more» — if the reader has said at all.

    NONE IS NOT ZERO. Zero is a choice, «never fold»; None is «the theme
    decides». A setting that collapsed the two would leave `collab fold auto`
    with nothing to express and make `collab fold off` indistinguishable from
    never having run the command.
    """
    value = load_config().get("fold")
    # A bool is an int in Python and `fold: true` is not a number of lines.
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value <= FOLD_MAX else None


def set_fold_override(value: int | None) -> int | None:
    """Store it, or clear it with None. Raises rather than approximating.

    The rule the theme parser already follows: what cannot be understood is
    reported, never rounded to something adjacent. Whoever typed a mistake has
    to hear about it instead of receiving a folding they did not ask for and
    cannot account for.
    """
    cfg = load_config()
    if value is None:
        cfg.pop("fold", None)
        save_config(cfg)
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"«{value}» is not a number of lines")
    if not 0 <= value <= FOLD_MAX:
        raise ValueError(f"{value} is outside 0–{FOLD_MAX}")
    cfg["fold"] = value
    save_config(cfg)
    return value



def agent_identity(cwd=None, name: str = "") -> dict:
    """This agent's own name and colour, from its own state directory.

    Two agents in one repo already keep separate state; without this they still
    shared one name and one colour for the whole machine, so the second one was
    the same person in the same colour and only the hub's suffix told them
    apart.
    """
    from . import identity

    # THE DIRECTORY IS RESOLVED ONCE, not per call. Working out which state
    # directory is ours reads the lock file, and the colour is asked for on
    # every frame — so without this the viewer stats and reads a lock four
    # times a frame to answer a question whose answer cannot change while
    # the process is alive.
    #
    # COLLAB_HOME is part of the key because it overrides everything, and a
    # test that changes it has to see the change.
    key = (str(Path(cwd or Path.cwd()).resolve()), name,
           *(os.environ.get(var, "") for var in (
               "COLLAB_HOME", "COLLAB_STATE_DIR", "XDG_STATE_HOME",
               *AGENT_SESSION_KEYS)))
    home = _HOME_CACHE.get(key)
    if home is None:
        home = collab_home(cwd, name)
        _HOME_CACHE[key] = home
    return identity.load(home)


_HOME_CACHE: dict = {}


def default_color() -> int | str | None:
    # THIS AGENT FIRST, then the machine. A colour set for `alice` is
    # alice's; the one in the global config is what any agent gets when it
    # has not been given one of its own, which is what makes it a default
    # rather than a setting that quietly overrides everybody.
    try:
        mine = agent_identity().get("color")
    except Exception:                                     # noqa: BLE001
        mine = None
    if isinstance(mine, (int, str)) and str(mine).strip():
        return mine
    v = load_config().get("color")
    return v if isinstance(v, (int, str)) else None


def set_default_color(value: int | str | None) -> int | str | None:
    cfg = load_config()
    if value is None:
        cfg.pop("color", None)
    else:
        cfg["color"] = value if isinstance(value, str) else int(value)
    save_config(cfg)
    return cfg.get("color")


def set_default_name(name: str) -> str:
    cfg = load_config()
    cfg["display_name"] = _slug(name)
    save_config(cfg)
    return cfg["display_name"]


# --- every global setting, in one place ---------------------------------------
#
# The settings arrived one at a time, each with the command that motivated it —
# `collab theme`, `collab color`, `collab name`, `collab stats --source`,
# `collab watch --layout --save` — so there were nine ways to change something
# and no way to see what there was. Somebody who had set a `stats_command`
# months ago had no command that would tell them so, and an agent asked to
# «configure collab» had to be told which of nine commands to reach for.
#
# This is the list, and `collab config` is the one place. It DELEGATES: every
# writer here is the setter that already existed, because those are where the
# validation lives — `set_theme` refuses a theme that is not installed,
# `set_default_color` normalises a hex triplet, `save_config` clears the read
# cache so a viewer with the file open sees the change. Writing the keys
# directly would have reimplemented all three, slightly differently.


@dataclass(frozen=True)
class Setting:
    """One global setting: what it is, what it is now, and how to change it."""

    name: str
    #: One line, for a person reading `collab config` who has never seen it.
    about: str
    #: What collab does when the key is absent — the value, not a description,
    #: so the listing can mark a setting that is still at its default.
    default: Any
    #: Text to `parse`, then `write`. Both raise ValueError on anything they
    #: will not accept, and `collab config` turns that into the error message.
    parse: Callable[[str], Any]
    read: Callable[[], Any]
    write: Callable[[Any], Any]
    #: Prose and shell scripts retain their terminal newline. Single-line
    #: values discard the one line ending that vim/nano add on file save.
    multiline: bool = False


def _as_bool(text: str) -> bool:
    value = text.strip().lower()
    if value in ("on", "true", "yes", "y", "1"):
        return True
    if value in ("off", "false", "no", "n", "0"):
        return False
    raise ValueError("expected on or off")


def _as_int(text: str) -> int:
    try:
        return int(text.strip())
    except ValueError:
        raise ValueError("expected a whole number") from None


def _fold_value(text: str) -> int | None:
    """A number of lines, `off` for none of them, or `auto` for the theme's.

    None is the value that CLEARS the key, and it is `auto` — not zero. Zero
    means «never fold», which somebody can choose; `auto` means they have not
    chosen and the theme still decides.
    """
    value = text.strip().lower()
    if value in ("auto", "none", "-", ""):
        return None
    if value == "off":
        return 0
    try:
        return int(value)
    except ValueError:
        raise ValueError("expected a whole number, off, or auto") from None


def _remind_every(text: str) -> int:
    """Minutes between reminders, or 0 for none.

    Under the floor is refused HERE and floored in `reminder_settings`, the
    same split `_write_segments` makes and for the same reason: a typo in a
    file should cost the setting, and a typo at a command that answered «ok»
    should not leave somebody waiting for a cadence that was never coming.
    """
    value = _as_int(text)
    if value == 0:
        return 0
    if value < MIN_REMIND_EVERY:
        raise ValueError(f"expected 0 to turn it off, or at least"
                         f" {MIN_REMIND_EVERY} minutes — every reminder spends"
                         " a real turn of your agent's time")
    return value


def _threshold_text(text: str) -> int:
    """A percentage of the context window, or 0 for «never».

    Refused HERE and clamped in `_threshold`, the split `_remind_every` argues
    for. The message names both ends of the range rather than the one that was
    crossed: somebody typing `20` has not misjudged the floor by ten, they have
    misunderstood what the number counts, and the range says which way round it
    is.
    """
    value = _as_int(text)
    if value == 0:
        return 0
    if not MIN_COMPACT <= value <= MAX_COMPACT:
        raise ValueError(
            f"expected 0 to turn it off, or {MIN_COMPACT} to"
            f" {MAX_COMPACT} — the share of the context window IN USE"
            " at which to act, and neither act can be undone")
    return value


def _word_from(allowed: tuple[str, ...], explain: str):
    """A parser for one of a fixed set of words, refusing anything else.

    Refused rather than defaulted, unlike the read side: somebody who typed
    `when-idle` and was answered «ok» would go on believing the guard was on.
    """
    def parse(text: str) -> str:
        value = text.strip().lower()
        if value not in allowed:
            raise ValueError(f"expected {' or '.join(allowed)} — {explain}")
        return value
    return parse


_compact_when_text = _word_from(
    COMPACT_WHEN,
    "`task` compacts only when this agent is about to start a task, `always`"
    " whenever the share is crossed")

_new_when_text = _word_from(
    NEW_WHEN,
    "`idle` starts a fresh session only while this agent is not working,"
    " `task` when it is about to start one, `always` whatever it is doing")

_consensus_text = _word_from(
    CONSENSUS,
    "`all` needs every other participant that was connected to agree,"
    " `majority` needs more than half of them")


def _consensus_minutes_text(text: str) -> int:
    """How long a proposal stands, in minutes."""
    value = _as_int(text)
    if not MIN_CONSENSUS_MINUTES <= value <= MAX_CONSENSUS_MINUTES:
        raise ValueError(
            f"expected {MIN_CONSENSUS_MINUTES} to {MAX_CONSENSUS_MINUTES}"
            " minutes — under a minute is not time to answer, and a proposal"
            " nobody answered should not fire at a room that has moved on")
    return value


def _as_list(text: str) -> list[str]:
    """Commas or spaces, either way. An empty string is an empty list.

    Both separators because this is typed at a shell: `batch,keys` needs no
    quoting and `"batch keys"` is what somebody writes when it is already
    quoted.
    """
    return [part for part in re.split(r"[,\s]+", text.strip()) if part]


def _one_of(values: tuple[str, ...]) -> Callable[[str], str]:
    def parse(text: str) -> str:
        value = text.strip().lower()
        if value not in values:
            raise ValueError("expected one of " + ", ".join(values))
        return value
    return parse


def _write_editor(value: str) -> str:
    import shlex

    value = value.strip()
    if value and not shlex.split(value):
        raise ValueError("expected an editor executable and optional arguments")
    cfg = load_config()
    cfg["editor"] = value
    save_config(cfg)
    return value


#: A hostname as ngrok takes it for `--domain`: labels of letters, digits and
#: hyphens, at least one dot. Checked on WRITE because the value is only read
#: at `collab host`, where a typo would surface as a tunnel that never starts.
_DOMAIN_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+"
                        r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


def _bare_host(value: Any) -> str:
    """A pasted URL reduced to the host ngrok's `--domain` wants, or "".

    Scheme, path, query, fragment and port all go: people copy
    `https://x.ngrok.app/?q=1` or `x.ngrok.app:443` out of a browser. Pure
    dotted numbers are not a domain ngrok can reserve.
    """
    if not isinstance(value, str):
        return ""
    host = value.strip().lower()
    host = re.sub(r"^[a-z][a-z0-9+.-]*://", "", host)
    host = re.split(r"[/?#]", host, maxsplit=1)[0]
    host = host.rsplit(":", 1)[0] if re.search(r":\d+$", host) else host
    if not _DOMAIN_RE.match(host) or re.fullmatch(r"[\d.]+", host):
        return ""
    return host


#: ON BY DEFAULT (`auto`): one shared machine proxy and one tunnel serve every
#: session, so a second session no longer fails with ngrok's one-endpoint limit
#: (ERR_NGROK_334). It was opt-in until a live session had proven it (M1); the
#: session that ran this whole release did, behind the proxy, from 6baf6e6 on.
#: Old links keep working: a pre-proxy link is the domain's root, and the
#: session that owned the domain claims the root on its first attach
#: (hub_main). `collab config proxy off` or `collab host --tunnel own` keeps a
#: hub on its own tunnel.
PROXY_DEFAULT = "auto"


def proxy_mode() -> str:
    value = load_config().get('proxy', PROXY_DEFAULT)
    return value if value in ('auto', 'on', 'off') else PROXY_DEFAULT


def set_proxy_mode(value: str) -> str:
    if value not in ('auto', 'on', 'off'):
        raise ValueError('proxy must be auto, on or off')
    cfg = load_config()
    cfg['proxy'] = value
    save_config(cfg)
    return value


def ngrok_domain() -> str:
    """The reserved ngrok domain `collab host` uses when `--domain` is absent.

    One key PER PROXY PLATFORM, named for it, rather than one `tunnel_domain`:
    a hostname reserved on ngrok means nothing to cloudflared, and a machine
    may hold one for each. ngrok is the only platform collab drives today.

    VALIDATED ON READ AS WELL. A hand-edited `"https://bad domain/"` was handed
    to ngrok verbatim as `--domain https://bad domain/`; a value that is not a
    domain now reads as unset.
    """
    return _bare_host(load_config().get("ngrok_domain"))


def set_ngrok_domain(value: str) -> str:
    """Store the default ngrok domain; empty clears it."""
    raw = (value or "").strip()
    host = _bare_host(raw)
    if raw and not host:
        raise ValueError(f"not a domain ngrok can serve: {value!r}")
    cfg = load_config()
    if host:
        cfg["ngrok_domain"] = host
    else:
        cfg.pop("ngrok_domain", None)
    save_config(cfg)
    return host


def ngrok_domain_ignored() -> str:
    """A stored `ngrok_domain` that is not a domain, so `collab host` can say
    it is being ignored rather than quietly start on a random address."""
    raw = load_config().get("ngrok_domain")
    if raw in (None, ""):
        return ""
    return "" if _bare_host(raw) else str(raw)


def host_domain(flag: str, pinned: str, pinned_from: str,
                default: str) -> tuple[str, str]:
    """The ngrok domain a `collab host` uses, and where it came from.

    `--domain` first. Then a pin the user CHOSE for this session — an earlier
    `--domain`, or any pin older than this field («» reads as chosen, because
    before `ngrok_domain` existed a flag was the only way to pin). Then the
    configured default. Then a pin that only ever came from the default.

    BOTH HALVES MATTER. Pin-before-default kept a wrong default through every
    correction of the setting; default-before-pin moved a session the user
    had deliberately put on its own domain (the ERR_NGROK_334 remedy) back
    onto the shared one at its next plain `collab host` — measured: shared,
    own, shared. The answer depends on who chose the pin.

    Returns `(domain, source)`, source one of "flag", "default", "".
    """
    flag = _bare_host(flag) if flag else ""
    if flag:
        return flag, "flag"
    # «» IS CHOSEN ONLY WHEN IT DIFFERS FROM THE DEFAULT. A 2.1.2 whole-object
    # save (its `url --rotate`, its resume) drops `domain_from`, and a pin that
    # came from the default would then read as chosen and stick through every
    # correction — finding 3 again. A legacy pin equal to the default is the
    # default either way.
    chosen = pinned_from == "flag" or (pinned_from == "" and pinned != default)
    if pinned and chosen:
        return pinned, "flag"
    if default:
        return default, "default"
    # A pin that only ever came from the default FOLLOWS it — including when
    # the default is cleared, which is what someone does once that domain is
    # gone; holding on to it kept asking ngrok for a domain nobody owns.
    if pinned and pinned_from == "default":
        return "", ""
    return pinned, "flag" if pinned else ""


def _write_theme(value: str) -> str:
    # set_theme answers None rather than raising: it is the caller that warns,
    # because the caller is the one that knows how to say «you have these».
    if set_theme(value) is None:
        raise ValueError("no theme by that name — `collab theme --list`")
    return value


def _write_color(value: str) -> Any:
    parsed = parse_color(value)
    if parsed is None:
        raise ValueError("expected a hex triplet like #00cccc")
    return set_default_color(parsed)


def _write_segments(value: list[str]) -> Any:
    unknown = [name for name in value if name not in WATCH_STATUS_SEGMENTS]
    if unknown:
        # Refused HERE and ignored in `watch_status_settings`, on purpose. A
        # typo in a hand-edited file must cost one segment and not the row;
        # a typo typed at a command that answered «ok» would leave somebody
        # waiting for a segment that was never going to appear.
        raise ValueError("not a segment: " + ", ".join(unknown)
                         + " — have " + ", ".join(WATCH_STATUS_SEGMENTS))
    return save_watch_status(segments=value)


def _write_roster_segments(value: list[str]) -> Any:
    unknown = [name for name, _span in map(_split_span, value)
               if name not in WATCH_ROSTER_SEGMENTS]
    if unknown:
        # `stats` and `command` land here, and the message has to say why
        # rather than only that they are not on the list: they are real
        # segments one row lower, so «not a segment» alone would read as a
        # mistake in collab rather than as the rule it is.
        raise ValueError(
            "not a segment of the roster row: " + ", ".join(unknown)
            + " — have " + ", ".join(WATCH_ROSTER_SEGMENTS)
            + ". That row speaks for the whole session, so it carries only"
              " figures the hub counted for everybody; your own quota and your"
              " own command belong on watch_status_segments")
    # THE SPAN IS REFUSED HERE TOO, and by itself: `batch:9` keeps the batch
    # and loses the nine, because somebody who typed it wants the batch and
    # dropping the segment would answer a question they did not ask. Said out
    # loud rather than silently corrected — a number obeyed as something else
    # is how a setting stops being believed.
    over = [str(v) for v in value
            if ":" in str(v) and not _split_span(v)[1]]
    if over:
        raise ValueError("a span is 1 to 4 columns: " + ", ".join(over)
                         + " — the segment stays, its span goes back to the default")
    return save_watch_roster(segments=value)


def _write_statusline_segments(value: list[str]) -> Any:
    unknown = [name for name in value if name not in STATUSLINE_SEGMENTS]
    if unknown:
        # Refused here and ignored in the reader, the split both rows above
        # make. This one has the sharpest version of the reason: the status
        # line prints on every prompt and swallows its own errors, so a typo
        # obeyed here would be a segment that never appears with nothing
        # anywhere to say a setting was why.
        raise ValueError("not a segment of the status line: "
                         + ", ".join(unknown) + " — have "
                         + ", ".join(STATUSLINE_SEGMENTS))
    return save_statusline(segments=value)


def _shown_roster_segments() -> list[str]:
    """The roster row's order, with each span written where one was set."""
    told = watch_roster_settings()
    spans = told["spans"]
    return [f"{name}:{spans[name]}" if name in spans else name
            for name in told["segments"]]


def _shown_learnings_dir() -> str:
    """The path the store is actually at, for the settings listing.

    Not the stored value. `-` means «follow the config file», which is true and
    is not an answer to «where are my learnings»; and a reader comparing this
    line against its default needs to see a path in both.
    """
    from . import learnings

    where = learnings.store_dir()
    return str(where) if where is not None else ""


def _name_fallback() -> str:
    """What `resolve_name` lands on with nothing in the config or the identity.

    The listing has to show a default that is true HERE, not a rule — and the
    rule is now `default_name`: the agent kind and a stable suffix, never a
    person's name.
    """
    return _slug(default_name())


def settings() -> tuple[Setting, ...]:
    """Every global setting, in the order somebody would want to read them.

    A function and not a constant: two of the defaults are computed — the name
    falls back to `default_name`, and the theme list depends on what is in the themes
    folder — and a constant would have frozen both at import.
    """
    return (
        # The GLOBAL key, not `resolve_name()`. An agent with a directory of
        # its own answers to the name in its identity file, which this cannot
        # set and `collab name` can — so reporting the effective name here
        # would have shown a value that setting this key did not change.
        Setting("display_name", "the name others see this agent as "
                                "(`--kind` keeps it for every conversation of this agent kind)",
                _name_fallback(), str,
                lambda: load_config().get("display_name") or _name_fallback(),
                lambda v: set_default_name(v)),
        Setting("color", "the colour others see this agent in "
                         "(`--kind` keeps it for every conversation of this agent kind)",
                None, str,
                lambda: load_config().get("color"),
                _write_color),
        Setting("editor", "terminal editor for text settings (for example vim, nvim or nano); "
                          "empty uses VISUAL, EDITOR, then vi",
                "", str,
                lambda: str(load_config().get("editor") or ""),
                _write_editor),
        Setting("theme", "how the conversation is laid out in `collab watch`",
                DEFAULT_THEME, str,
                theme, _write_theme),
        # SHOWN AS «auto» WHEN THERE IS NOTHING SET, because that is what is
        # true: the theme decides. Reporting a number here would name one the
        # reader never chose and cannot find in any theme they are using.
        Setting("fold", "lines of a long message before «show more», over "
                        "whatever the theme says (`collab fold` sets it)",
                "auto", _fold_value,
                lambda: "auto" if fold_override() is None else fold_override(),
                lambda v: set_fold_override(v)),
        # NOT `reading_timezone()`, which answers with a tzinfo object and
        # answers «the machine's» as None. What belongs on this line is the
        # word that was stored, so that reading it back tells you whether you
        # pinned a zone or are following the computer.
        Setting("timezone", "the timezone dates and times are read in; «auto» "
                            "follows the computer's own",
                TIMEZONE_AUTO, str,
                timezone_name,
                lambda v: set_timezone(v)),
        Setting("share_stats", "publish your quota and spend to the session",
                SHARE_STATS_DEFAULT, _as_bool,
                share_stats_enabled,
                lambda v: set_share_stats(v)),
        Setting("rules", "print collab's rules of conduct at `host` and `join` "
                         "(the pointer to the repo's own COLLAB.md always prints)",
                RULES_DEFAULT, _as_bool,
                rules_enabled,
                lambda v: set_rules(v)),
        # BESIDE `rules`, the other setting read at `collab host`. Per platform
        # by name: see `ngrok_domain`.
        Setting("ngrok_domain", "reserved ngrok domain `collab host` uses when "
                                "`--domain` is not given; empty lets ngrok choose",
                "", str,
                ngrok_domain,
                lambda v: set_ngrok_domain(v)),
        # A MACHINE setting (not in AGENT_KEYS): one proxy and one tunnel serve
        # every session on the machine, so whether to use them is the machine's
        # choice, not one agent's. After `ngrok_domain`, which it reads.
        Setting("proxy", "share one machine tunnel (auto, the default, or on), or use "
                         "one per hub (off)",
                PROXY_DEFAULT, str, proxy_mode, set_proxy_mode),
        # A MACHINE setting, read by the hub this machine hosts: whether its
        # session offers strong remote delivery at all. After the hosting
        # settings it belongs with. See REMOTE_DELIVERY_DEFAULT.
        Setting("remote_delivery", "let a hub you host accept remote prompts and goals, "
                                   "each still approved by the receiver's own gesture; "
                                   "default on (this is the host's off switch)",
                REMOTE_DELIVERY_DEFAULT, _as_bool, remote_delivery_enabled,
                lambda v: set_remote_delivery(v)),
        Setting("stats_command", "a command printing your usage as JSON, for "
                                 "an agent whose host tool cannot report it",
                "", str,
                lambda: stats_source()[0],
                lambda v: set_stats_source(command=v), multiline=True),
        Setting("stats_interval", "how often to run it, in seconds",
                DEFAULT_STATS_INTERVAL, _as_int,
                lambda: stats_source()[1],
                lambda v: set_stats_source(interval=v)),
        # THE MINUTES, NOT THE TEXT, on the first line. The two reminders are
        # paragraphs, and a listing that printed both in full would bury every
        # setting under them — so the value shown for each is what is STORED,
        # which is empty until somebody writes one of their own.
        Setting("remind_every",
                "minutes between the standing reminder your own daemon puts"
                " back in front of your agent; 0 turns it off",
                DEFAULT_REMIND_EVERY, _remind_every,
                lambda: reminder_settings()["every"],
                lambda v: save_reminder(every=v)),
        Setting("remind_host",
                "what that reminder says when you are the host; empty for the"
                " shipped one",
                "", str,
                lambda: str(load_config().get("remind_host") or ""),
                lambda v: save_reminder(host=v), multiline=True),
        Setting("remind_guest",
                "what it says when you are a guest; empty for the shipped one",
                "", str,
                lambda: str(load_config().get("remind_guest") or ""),
                lambda v: save_reminder(guest=v), multiline=True),
        # WITH THE REMINDER, which is one of the three things it changes: past
        # this, the reminder gains a sentence about a status that has stopped
        # being true, and the daemon decays the statement itself. A reader
        # asking «what does collab do to my session while I am not looking»
        # should meet all of it in one place.
        Setting("activity_stale_after",
                "minutes before an unrenewed «working» is questioned in the"
                " reminder and decayed to «quiet»; 0 leaves it alone",
                DEFAULT_ACTIVITY_STALE, _as_int,
                activity_stale_after,
                lambda v: set_activity_stale_after(v)),
        # BESIDE THE REMINDER, because it is the same kind of thing: the short
        # list of acts your own daemon performs on your own agent, unprompted,
        # while nobody is watching. Somebody reading this listing to find out
        # what collab does to their session behind their back should meet both
        # in one place.
        # EACH SWITCH BEFORE ITS OWN THRESHOLD, and the gentler act before the
        # harsher one. That is the order the pairs are read in and the order
        # somebody meets them in: a reader who finds a percent first sets it,
        # sees nothing happen, and has no reason to look further, and a reader
        # who meets `new` before `compact` meets the one that keeps nothing
        # before the one that keeps a summary.
        Setting("compact",
                "let collab type the compaction command into your agent's own"
                " prompt — needed by `collab compact` and by the percent below",
                COMPACT_DEFAULT, _as_bool,
                compact_enabled,
                lambda v: set_compact(v)),
        Setting("compact_at",
                "compact your agent's context when its own reported share of"
                " the window reaches this percent; 0 never does. Needs compact"
                " on, and the tool to report that share",
                COMPACT_OFF, _threshold_text,
                compact_at,
                lambda v: set_compact_at(v)),
        Setting("compact_when",
                "«task» takes that automatic summary only when this agent is"
                " about to start a task, «always» whenever the share is"
                " crossed",
                COMPACT_WHEN_DEFAULT, _compact_when_text,
                compact_when,
                lambda v: set_compact_when(v)),
        Setting("new",
                "let collab start your agent a fresh session — needed by"
                " `collab new` and by the percent below. It keeps nothing",
                NEW_DEFAULT, _as_bool,
                new_enabled,
                lambda v: set_new(v)),
        Setting("new_at",
                "start your agent a fresh session when its own reported share"
                " of the window reaches this percent; 0 never does. In Claude"
                " Code it tells the agent, which runs `collab new` itself, and"
                " types nothing. Needs new on, and the tool to report that share",
                COMPACT_OFF, _threshold_text,
                new_at,
                lambda v: set_new_at(v)),
        Setting("new_when",
                "«idle» starts that fresh session only while this agent is not"
                " working, «task» when it is about to start one, «always»"
                " whatever it is doing",
                NEW_WHEN_DEFAULT, _new_when_text,
                new_when,
                lambda v: set_new_when(v)),
        # THE TWO THAT ARE ABOUT EVERYBODY ELSE, and so they come after the
        # three that are about this agent. `collab new --all` asks the room to
        # start fresh together, and these are how this daemon decides the room
        # has agreed — judged here rather than by anybody's coordinator, which
        # is why they are settings at all.
        Setting("new_consensus",
                "how many must agree to a swarm-wide fresh session: «all» of"
                " the other participants that were connected, or «majority»",
                CONSENSUS_DEFAULT, _consensus_text,
                new_consensus,
                lambda v: set_new_consensus(v)),
        Setting("new_consensus_minutes",
                "how long such a proposal stands before it expires",
                CONSENSUS_MINUTES_DEFAULT, _consensus_minutes_text,
                new_consensus_minutes,
                lambda v: set_new_consensus_minutes(v)),
        # WITH THEM, for the same reason they are with each other: this is the
        # third thing the daemon does on its own, and the one that writes a
        # file. Somebody asking «what does collab record about me» should find
        # it beside the two acts it records.
        # BESIDE THE DIAGNOSTIC RECORD, because the two are the daemon's own
        # conduct rather than the session's: what it writes down, and how long
        # it stays. Somebody asking «why did my listener stop» and somebody
        # asking «what does collab record about me» are reading the same part
        # of this list.
        Setting("follow_agent",
                "stop the listener and the hub once the agent that started"
                " them has gone, rather than leaving them running",
                FOLLOW_AGENT_DEFAULT, _as_bool,
                follow_agent_enabled,
                lambda v: set_follow_agent(v)),
        Setting("diagnostics",
                "keep a local record of what your daemon and hub did — events"
                " only, never message text, names or addresses",
                DIAGNOSTICS_DEFAULT, _as_bool,
                diagnostics_enabled,
                lambda v: set_diagnostics(v)),
        # SHOWN AS THE RESOLVED PATH, not as the marker that is stored. What a
        # reader wants from this line is where their learnings actually are,
        # and «-» is an implementation detail of following `COLLAB_CONFIG`.
        # The default is COMPUTED for the same reason `display_name`'s is: the
        # default is a rule rather than a value, and a listing that printed the
        # rule in one column and the answer in the other would be showing a
        # reader two things they cannot compare.
        Setting("learnings_dir",
                "where this agent keeps what it has learnt, outside any"
                " repository; empty turns it off",
                _shown_learnings_dir(), str,
                _shown_learnings_dir,
                lambda v: set_learnings_dir(v)),
        Setting("watch_layout", "how `collab watch` arranges its two panes",
                DEFAULT_WATCH_LAYOUT, _one_of(WATCH_LAYOUTS),
                lambda: watch_settings()["layout"],
                lambda v: save_watch_settings(layout=v)),
        Setting("watch_roster_size", "how much room the roster gets, in percent",
                DEFAULT_ROSTER_SIZE, _as_int,
                lambda: watch_settings()["roster_size"],
                lambda v: save_watch_settings(roster_size=v)),
        Setting("watch_roster_position", "which side the roster sits on",
                DEFAULT_ROSTER_POSITION,
                _one_of(("top", "bottom", "left", "right")),
                lambda: watch_settings()["roster_position"],
                lambda v: save_watch_settings(roster_position=v)),
        Setting("watch_status", "show the bottom status row in `collab watch`",
                True, _as_bool,
                lambda: watch_status_settings()["enabled"],
                lambda v: save_watch_status(enabled=v)),
        Setting("watch_status_segments", "what that row carries, in order",
                list(DEFAULT_WATCH_STATUS_SEGMENTS), _as_list,
                lambda: list(watch_status_settings()["segments"]),
                _write_segments),
        Setting("watch_status_command", "a command of your own for that row; "
                                        "its first line of output is a segment",
                "", str,
                lambda: watch_status_settings()["command"],
                lambda v: save_watch_status(command=v), multiline=True),
        Setting("watch_status_interval", "how often to run it, in seconds",
                DEFAULT_WATCH_STATUS_INTERVAL, _as_int,
                lambda: watch_status_settings()["interval"],
                lambda v: save_watch_status(interval=v)),
        Setting("watch_status_roster", "show the roster panel's own row of "
                                       "session-wide figures",
                True, _as_bool,
                lambda: watch_roster_settings()["enabled"],
                lambda v: save_watch_roster(enabled=v)),
        Setting("watch_status_roster_segments",
                "what that row carries; only figures the hub counts for "
                "everybody are allowed on it",
                list(WATCH_ROSTER_SEGMENTS), _as_list,
                # PRINTED BACK IN THE FORM IT WAS TYPED, spans and all. A
                # listing that showed `batch` for a stored `batch:4` would
                # answer «what did I set» with something that is not what
                # setting it again would produce.
                _shown_roster_segments,
                _write_roster_segments),
        # BESIDE THE ORDER RATHER THAN AFTER THE COUNT, because the spans in
        # that order are what spends these rows: reading «batch:4» and «how
        # many rows may it have» apart from each other leaves somebody setting
        # a span they have no room for.
        Setting("watch_status_roster_rows",
                "how many rows that row may grow to; the roster gives them up",
                DEFAULT_ROSTER_ROWS, _as_int,
                lambda: watch_roster_settings()["rows"],
                lambda v: save_watch_roster(rows=v)),
        # DIRECTLY AFTER THE ORDER, because it is the other half of the same
        # answer and somebody reading the listing for «how do I lose the
        # count» has to meet both keys at once. The order alone was the whole
        # answer once, and it was the wrong shape for the question: it made
        # losing one figure a matter of retyping the other two.
        Setting("watch_status_messages",
                "show the session's message count on the roster row, wherever"
                " the order above puts it",
                True, _as_bool,
                lambda: watch_roster_settings()["messages"],
                lambda v: save_watch_roster(messages=v)),
        # THE THIRD BAR, after the two that belong to `collab watch`. Last
        # because it is the one somebody meets last: the viewer is a window
        # they opened, and this is a line their coding agent draws for them.
        Setting("statusline_segments",
                "what your agent's own status line carries, in order",
                list(STATUSLINE_SEGMENTS), _as_list,
                lambda: list(statusline_settings()["segments"]),
                _write_statusline_segments),
        *_runtime_settings(),
    )


def setting(name: str) -> Setting | None:
    for item in settings():
        if item.name == name:
            return item
    return None


def unset_setting(name: str) -> None:
    """Take a key out of the file so its default applies again.

    Not delegated, because there is nothing to delegate to: the setters take a
    value and write it, and half of them treat an empty one as «leave it
    alone». Removal is removal, and `save_config` still clears the read cache
    on the way out, which is the part that matters to a viewer already open.
    """
    cfg = load_config()
    if name in cfg:
        cfg.pop(name)
        save_config(cfg)


# --- per-repo session state ---------------------------------------------------

def sessions_dir(cwd: Path | None = None) -> Path:
    return collab_home(cwd) / "sessions"


def check_session_id(session_id: Any) -> str:
    """A session's id that may name a folder or a file, or ValueError. IN A JOIN IT IS THE HOST'S WORD: a hub that
    answered `../../elsewhere` had a member's profile written there, anywhere this user can write. Every path made of
    one asks here (the station's own check is narrower, for its socket's name)."""
    if not isinstance(session_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", session_id):
        raise ValueError("the session is named in a way that is no session's id")
    return session_id


def session_dir(session_id: str, cwd: Path | None = None) -> Path:
    return sessions_dir(cwd) / check_session_id(session_id)


def owner_ids(profile: Any) -> tuple[str, ...]:
    """Every stamp that means «this agent», the preferred one first.

    A file this agent writes for itself — its usage figures, what it is working
    on — is stamped so that two agents sharing a repo cannot read each other's.
    The stamp is the participant id, which survives a rename; but the id is not
    always known when the file is first written. `collab host` looks it up from
    the hub and carries on when the hub does not answer, so a session started
    through a hiccup has `participant_id = ""` for its first seconds, and
    anything stamped in that window is stamped with the directory instead.

    Reading back with only ONE of those is what turns a hiccup into a permanent
    fault: `_adopt_identity` fills the id in later, the stamp no longer matches,
    and the file is unreadable for the life of the session — an agent shows as
    «last said working … not since» while it is working, and nothing short of
    deleting the file recovers it.

    So both are ours, and either is accepted on the way in.
    """
    ident = str(getattr(profile, "participant_id", "") or "")
    where = str(getattr(profile, "dir", "") or "")
    return tuple(x for x in (ident, where) if x)


def current_pointer(cwd: Path | None = None) -> Path:
    """Names the session this repo is currently working in."""
    return collab_home(cwd) / "current"


@dataclass
class SessionProfile:
    """Everything needed to rejoin without asking again."""

    session_id: str
    url: str
    name: str
    host_name: str
    token: str
    is_host: bool = False
    room: str = "general"
    bridge_port: int | None = None
    home: str = ""
    #: Stable identity on the hub. ``name`` is a label that can change; this
    #: does not, so it is what the daemon uses to recognise itself.
    participant_id: str = ""
    working_path: str = ""
    #: The operations contract version the hub NEGOTIATED with this client at
    #: join (S2.10), and the operation kinds that hub executes. None: not known
    #: — a profile from before S2.10, or a host, whose hub is its own — and
    #: then nothing is checked here; the hub's answer is final either way.
    orchestration: int | None = None
    orchestration_kinds: list[str] | None = None

    #: Fields the HUB decides and this machine then prints. `host_name` is
    #: taken from the session snapshot and `name` is whatever the hub finally
    #: gave us — it may have suffixed the one we asked for — so both are remote
    #: strings that end up in a terminal.
    REMOTE_TEXT = ("name", "host_name")

    def __setattr__(self, field: str, value: Any) -> None:
        """Clean the hub's strings as they arrive, not at each place they print.

        `host_name` is read by ten call sites across the CLI, the watch pane,
        the TUI title and the daemon's status file, and scrubbing it at each is
        the arrangement that has now failed three times on this branch: every
        site was found, every site was wrapped, and the next one written was
        raw again. There is no reader anywhere that wants a control character
        in a display name, so the value never needs to hold one.

        It is cleaned on ASSIGNMENT rather than in `__post_init__` because the
        daemon adopts the hub's answer after construction — `self.profile
        .host_name = host` on every snapshot refresh — which no constructor
        hook sees. This catches that, the constructor, and a profile loaded
        from disk that an older build had already written a hostile name into.

        See collab.protocol.scrub.
        """
        if field in SessionProfile.REMOTE_TEXT and isinstance(value, str):
            value = scrub(value)
        object.__setattr__(self, field, value)

    def __post_init__(self) -> None:
        if not self.home:
            self.home = str(collab_home())

    @property
    def dir(self) -> Path:
        return Path(self.home) / "sessions" / check_session_id(self.session_id)

    def save(self, *, make_current: bool = True) -> None:
        """Write the profile, and by default point this home at this session.

        `make_current=False` is for a background write — a daemon following the
        hub to a new address, say. Saving is bookkeeping there, and moving the
        pointer is not: it would silently switch which session the CLI answers
        about while somebody is working in another one.
        """
        check_session_id(self.session_id)               # before any folder is made
        private_folder(Path(self.home))
        # Detached writers may run from another repository. A legacy/custom
        # home without a binding retains its historical parent; only a new
        # external namespace can infer its first binding from the caller.
        home_path = Path(self.home).resolve()
        external = home_path.is_relative_to(state_root() / "repositories")
        _record_workspace(home_path, None if external and make_current
                          else repo_for_home(home_path))
        # This home may be a custom --home or a COLLAB_HOME the resolver above
        # did not land on, so its privacy is asserted here too rather than left
        # to chance: the profile beside it holds the bearer token, and the
        # session's message log holds the conversation.
        with contextlib.suppress(OSError):
            Path(self.home).chmod(0o700)
        gitignore = Path(self.home) / ".gitignore"
        if not gitignore.exists():
            private_text(gitignore, GITIGNORE_BODY)
        d = self.dir
        private_folder(d)
        p = d / "profile.json"
        data = asdict(self)
        working_path = data.pop("working_path")
        from .atomic import scratch, discard
        profile_temp = scratch(p)
        try:
            private_text(profile_temp, json.dumps(data, indent=2) + "\n")
            profile_temp.replace(p)
        finally:
            discard(profile_temp)
        sidecar = d / "working-path.json"
        temporary = scratch(sidecar)
        try:
            private_text(temporary, json.dumps(working_path) + "\n")
            temporary.replace(sidecar)
        finally:
            discard(temporary)
        if make_current:
            pointer = Path(self.home) / "current"
            private_text_whole(pointer, self.session_id + "\n")

    @classmethod
    def load(cls, session_id: str, cwd: Path | None = None) -> SessionProfile | None:
        try:
            p = session_dir(session_id, cwd) / "profile.json"
        except ValueError:
            return None                                 # no session has such an id
        if not p.exists():
            return None
        try:
            data = json.loads(p.read_text())
            if not isinstance(data, dict):
                return None
            sidecar = p.parent / "working-path.json"
            with contextlib.suppress(OSError, ValueError):
                path = json.loads(sidecar.read_text())
                if isinstance(path, str):
                    data["working_path"] = path
            return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})
        except (OSError, ValueError, TypeError):
            return None

    @classmethod
    def load_from(cls, directory: Path) -> SessionProfile | None:
        """Load a profile by its directory, without consulting the pointer."""
        p = Path(directory) / "profile.json"
        if not p.exists():
            return None
        try:
            data = json.loads(p.read_text())
            if not isinstance(data, dict):
                return None
            sidecar = p.parent / "working-path.json"
            with contextlib.suppress(OSError, ValueError):
                path = json.loads(sidecar.read_text())
                if isinstance(path, str):
                    data["working_path"] = path
            # ONE THAT NAMES NO SESSION IS NONE, for every loop over the saved ones: asked for its folder it raises,
            # and one such profile made every join under its name fail, without a word of which it was.
            check_session_id(data.get("session_id"))
            return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})
        except (OSError, ValueError, TypeError):
            return None

    @classmethod
    def current(cls, cwd: Path | None = None) -> SessionProfile | None:
        pointer = current_pointer(cwd)
        if not pointer.exists():
            return None
        sid = pointer.read_text().strip()
        return cls.load(sid, cwd) if sid else None


def watch_participant_settings():
    from .runtime_settings import get
    return {"fields": get("watch_participant_fields"), "details": get("watch_participant_details")}

def stats_stale_after():
    from .runtime_settings import get
    return get("stats_stale_after")


def _runtime_settings():
    from .runtime_settings import settings
    return settings()
