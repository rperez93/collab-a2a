"""Checking whether a newer collab has been released.

Two agents on different versions can disagree about the wire format, so the
moment to notice is when someone starts or joins a session — not at some random
later point. The check is cached, best-effort, and never blocks the thing you
actually asked for: no network, no GitHub, or no answer in time all mean "carry
on".
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import own_python
from . import __version__
from .config import collab_executable, global_config_path
from .private_dirs import private_folder, text_a_person_named

RELEASES_API = "https://api.github.com/repos/rperez93/collab-a2a/releases/latest"
#: Every tag that begins so. Asked only when the newest release is another major: by then
#: «latest» no longer names the newest of the one that is installed.
TAGS_API = "https://api.github.com/repos/rperez93/collab-a2a/git/matching-refs/tags/v{major}."
REPO_URL = "https://github.com/rperez93/collab-a2a"

#: The name on PyPI, which is not the import name.
PACKAGE = "collab-a2a"

#: Installations that upgrade themselves without being asked. Each replaces
#: only files it owns, and re-running the command is a no-op — so the question
#: «may I?» has no answer worth waiting for. A checkout is not on this list and
#: should not be: it is a working copy, and pulling into one is the user's
#: decision to make, not a side effect of starting a session.
_SELF_UPGRADING = frozenset({"pip", "pipx", "uv"})

#: Long enough that starting sessions all day costs one request.
CACHE_SECONDS = 6 * 3600
TIMEOUT = 4.0

#: The most that either answer may weigh. A release's own notes are at most 125,000
#: characters; thirty tags are some 10 KiB. Without it an answer of 600 MiB was read
#: whole, 1,238 MiB resident, at the start of `collab join` (measured 2026-12-27).
MAX_ANSWER = 512 * 1024


def cache_path() -> Path:
    return global_config_path().parent / "update-check.json"


def _parse(version: str) -> tuple[int, ...]:
    cleaned = version.strip().lstrip("vV")
    parts: list[int] = []
    for chunk in cleaned.split("."):
        digits = ""
        for ch in chunk:
            if ch.isdigit():
                digits += ch
            else:
                break
        parts.append(int(digits) if digits else 0)
    return tuple(parts or [0])


def is_newer(candidate: str, current: str) -> bool:
    return _parse(candidate) > _parse(current)


def major(version: str) -> int:
    return _parse(version)[0]


def crosses_major(candidate: str, current: str = __version__) -> bool:
    """Would going to `candidate` leave everybody who stays on `current`?

    A MAJOR IS NOT ONE MORE RELEASE. It may speak another protocol
    (`compatibility.PROTOCOL_MAJOR`), as 3.0 did after 2.x, and hosts and guests of
    two protocols refuse each other. This one cannot know that of a release that is not made
    yet, so it says «may» and asks. Every 2.x up to 2.5.0 took the newest release as it came –
    a package without a question, at the start of `collab host` or `collab
    join` – so the first 3.x would have carried people out of the session
    they were joining. From 2.5.1 on that step is taken only when asked for.
    """
    return major(candidate) > major(current)


@dataclass
class UpdateInfo:
    current: str
    latest: str = ""
    available: bool = False
    checked_at: float = 0.0
    error: str = ""
    #: The newest release of the major that is installed, where `latest` is of another
    #: and this one is newer than ours too.
    within: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "current": self.current,
            "latest": self.latest,
            "available": self.available,
            "checked_at": self.checked_at,
            "error": self.error,
            "within": self.within,
        }


def read_cache() -> UpdateInfo | None:
    p = cache_path()
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    info = UpdateInfo(
        current=str(data.get("current") or __version__),
        latest=str(data.get("latest") or ""),
        available=bool(data.get("available")),
        checked_at=float(data.get("checked_at") or 0),
        error=str(data.get("error") or ""),
        within=str(data.get("within") or ""),
    )
    # A cached answer about an older build says nothing about this one.
    if info.current != __version__ and info.latest:
        info.available = is_newer(info.latest, __version__)
        info.current = __version__
    if info.within and not (is_newer(info.within, __version__) and major(info.within) == major(__version__)):
        info.within = ""
    return info


def _write_cache(info: UpdateInfo) -> None:
    p = cache_path()
    try:
        private_folder(p.parent)
        text_a_person_named(p, json.dumps(info.to_dict()))
    except OSError:
        pass


def _read(url: str, *, maximum: int = MAX_ANSWER, deadline: float = TIMEOUT) -> Any:
    """GET public JSON, under three bounds. Raises `LightError`, with the status of a refusal.

    IN FRONT OF `host` AND `join`, so nobody there may hold it. `httpx.get(timeout=4)`
    is four seconds for EACH read: a server that sent a byte a second kept it for
    44 s, until the server stopped. `light_http` has the size and one deadline under
    the bytes, headers included; a name server that does not answer is the one thing
    it cannot cut, so it runs on a thread that is waited for no longer than that.
    """
    import threading
    import urllib.request

    from .client.light_http import LATE, LightError, _opener

    def get() -> Any:
        from .routes import shared_trust
        until = time.monotonic() + deadline
        opener = _opener((until, deadline, maximum), shared_trust() if url.startswith("https:") else None)
        asked = urllib.request.Request(url, headers={
            "Accept": "application/vnd.github+json", "Accept-Encoding": "identity", "User-Agent": "collab"})
        try:
            with opener.open(asked) as answer:
                body = answer.read(maximum + 1)
        except urllib.error.HTTPError as exc:
            raise LightError(f"github returned {exc.code}", exc.code) from None
        if len(body) > maximum:
            raise LightError(f"the answer is over {maximum // 1024} KiB")
        return json.loads(body)

    said: list[Any] = []

    def work() -> None:
        try:
            said.append((get(), None))
        except LightError as exc:
            said.append((None, exc))
        except Exception as exc:                              # noqa: BLE001 – offline, a proxy, no JSON
            said.append((None, LightError(f"{type(exc).__name__}: {exc}"[:120])))
    # IMPORTED HERE, ON THE ONE PATH THAT GOES TO GITHUB. cli.py imports this
    # module for every command, and a network stack at the top of it was 80 ms of a
    # 180 ms `import collab.cli` — paid by `recv`, `send`, `status` and every
    # other command that never opens a connection.
    thread = threading.Thread(target=work, name="collab-update-check", daemon=True)
    thread.start()
    thread.join(deadline + 0.5)
    if not said:
        raise LightError(LATE)
    answer, failed = said[0]
    if failed is not None:
        raise failed
    return answer


def _newest_within() -> str:
    """The newest stable release of our own major that is newer than this one, or ""."""
    named = _read(TAGS_API.format(major=major(__version__)))
    tags = [str(row.get("ref") or "").rpartition("/v")[2] for row in named if isinstance(row, dict)] if isinstance(named, list) else []
    newer = [t for t in tags if re.fullmatch(r"\d+(\.\d+){2}", t) and major(t) == major(__version__) and is_newer(t, __version__)]
    return max(newer, key=_parse, default="")


def check(*, force: bool = False, timeout: float = TIMEOUT) -> UpdateInfo:
    """Return what we know about newer releases, consulting the cache first."""
    if os.environ.get("COLLAB_NO_UPDATE_CHECK") == "1":
        return UpdateInfo(current=__version__, error="disabled")

    cached = read_cache()
    if cached and not force and (time.time() - cached.checked_at) < CACHE_SECONDS:
        return cached

    info = UpdateInfo(current=__version__, checked_at=time.time())
    try:
        answer = _read(RELEASES_API, deadline=timeout)
        info.latest = str((answer if isinstance(answer, dict) else {}).get("tag_name") or "").lstrip("vV")
        info.available = bool(info.latest) and is_newer(info.latest, __version__)
        if info.available and crosses_major(info.latest):
            info.within = cached.within if cached else ""
            info.within = _newest_within()
    except RuntimeError as exc:
        # Offline, rate-limited, behind a proxy — none of it is our problem.
        info.error = str(exc)[:120]
        if cached and not info.latest:
            info.latest, info.available, info.within = cached.latest, cached.available, cached.within

    _write_cache(info)
    return info


def repo_dir() -> Path | None:
    """The checkout this collab runs from, if it is one we could update."""
    here = Path(__file__).resolve()
    candidate = here.parent.parent.parent  # src/collab/update.py -> repo root
    return candidate if (candidate / "install.sh").exists() else None


@dataclass(frozen=True)
class Install:
    """How this collab got here, and therefore how it is upgraded.

    There are two supported ways in and they update by different commands.
    Running the wrong one does not fail cleanly: `git pull` in a directory that
    is not a checkout reports nothing to pull, and `pip install --upgrade` from
    inside a clone upgrades the *installed* copy while the clone the user is
    editing stays where it was. Both leave somebody convinced they are on a
    version they are not, which is the failure this whole module exists to
    prevent — so the question is answered from the filesystem rather than
    assumed.
    """

    kind: str                       # checkout | pipx | uv | pip | unknown
    where: Path | None
    #: What a person should run. Also what `apply` runs, except for a checkout,
    #: which is two commands and is handled on its own path.
    command: list[str]

    @property
    def can_apply(self) -> bool:
        return self.kind != "unknown"

    def describe(self) -> str:
        return " ".join(self.command) if self.command else f"reinstall from {REPO_URL}"


def installed_as() -> Install:
    """Work out which of the two installations this is.

    A checkout is decided by `install.sh` sitting above the package, which is
    the same test `repo_dir` has always used. Everything else is a wheel in an
    environment, and the only question left is which tool owns that environment
    — pipx and uv put their environments in known places and have their own
    upgrade verbs, and using pip inside one of those would work once and then
    be undone by the tool the next time it touched it.
    """
    repo = repo_dir()
    if repo is not None:
        return Install("checkout", repo, ["git", "pull", "&&", "./install.sh"])

    prefix = Path(sys.prefix).resolve()
    parts = prefix.parts
    # OR BY WHAT EACH LEAVES IN IT, since both folders can be put elsewhere (PIPX_HOME, UV_TOOL_DIR). Such an
    # environment was taken for pip's, which uv does not even put there: «No module named pip», for an update and
    # for the way back alike (uv 0.14.0, 2026-12-27).
    if "pipx" in parts or (prefix / "pipx_metadata.json").is_file():
        return Install("pipx", prefix, ["pipx", "upgrade", PACKAGE])
    # uv tool environments live under .../uv/tools/<name>; the directory named
    # `tools` next to `uv` is what distinguishes one from an ordinary venv uv
    # happens to have created, which pip upgrades perfectly well.
    if ("uv" in parts and "tools" in parts) or (prefix / "uv-receipt.toml").is_file():
        return Install("uv", prefix, ["uv", "tool", "upgrade", PACKAGE])
    if _is_installed():
        return Install("pip", prefix,
                       [sys.executable, "-m", "pip", "install", "--upgrade",
                        PACKAGE])
    return Install("unknown", None, [])


def _is_installed() -> bool:
    """Is there a distribution behind this import, or is it a loose tree?

    Running from a source tree that is neither a checkout nor an install —
    someone's `PYTHONPATH`, a vendored copy — has no upgrade command that could
    be right, and inventing one would overwrite something they arranged
    deliberately.
    """
    try:
        from importlib import metadata

        metadata.version(PACKAGE)
        return True
    except Exception:                                   # noqa: BLE001
        return False


def _within_major() -> str:
    return f"{PACKAGE}<{major(__version__) + 1}"


#: The 2.x that somebody goes back to, for a checkout, which goes to a tag. The last there is, and THE FIRST THAT
#: STAYS WHERE IT IS PUT: 2.5.0 and older take the newest release at the next `collab
#: join` – 3.x, again, by the very command that was to join the 2.x session.
LAST_BEFORE = "2.5.1"


def back_to(old: int) -> str:
    """The command that puts this install on the newest release that speaks protocol `old`.
    Known for 2 alone, whose releases are the 2.x."""
    if old == major(LAST_BEFORE) and (how := installed_as()).kind == "checkout":
        return f"cd {shlex.quote(str(how.where))} && git checkout v{LAST_BEFORE} && ./install.sh"
    return _package_at(f"{PACKAGE}<{old + 1}")


def _package_at(wanted: str, how: Install | None = None) -> str:
    how, spec = how or installed_as(), shlex.quote(wanted)
    if how.kind == "pipx":
        return f"pipx install --force {spec}"
    if how.kind == "uv":
        return f"uv tool install --force {spec}"
    # OUT OF THE REPOSITORY FIRST, for whoever types it in one: `python -m pip` looks for its modules there. Not by `-P`,
    # which Python 3.10 does not know, and which leaves an empty entry of `PYTHONPATH` meaning that folder.
    return f"cd / && {shlex.quote(sys.executable)} -m pip install {spec}"


def _package_step(how: Install, across: bool, held: str) -> tuple[list[str], dict[str, str]]:
    """The command that upgrades a package, and its environment.

    THE LIST OF RELEASES AND THE INDEX ARE TWO PLACES. `check` asks GitHub, and
    its answer is kept for six hours; pip, pipx and uv take the newest that
    PyPI has at the moment. A person told «2.5.2 is available» could so be given
    3.0.0. So the bound goes with the command, in the form each tool honours
    (run against stand-in wheels, 2026-12-27): a specifier for pip and for
    `uv tool upgrade`, which ignores UV_CONSTRAINT and does not keep the
    specifier; a constraint file, `held`, for pipx, which takes no specifier
    there and runs pip or uv underneath. As a `file://` address: both variables are
    lists split at spaces, and a temporary folder may have one in its path.

    Across, uv needs `tool install --upgrade`: `tool upgrade` stays inside the
    bound a person came back with (`way_back`), and says «Nothing to upgrade».
    """
    env = dict(os.environ)
    if across:
        command = (["uv", "tool", "install", "--upgrade", PACKAGE] if how.kind == "uv"
                   else how.command)
        return command, env
    if how.kind == "pipx":
        for name in ("PIP_CONSTRAINT", "UV_CONSTRAINT"):
            env[name] = " ".join(filter(None, [env.get(name), held]))
        return how.command, env
    return [_within_major() if part == PACKAGE else part for part in how.command], env


def way_back(how: Install | None = None) -> str:
    """What puts this install on the newest release of the major it has now; a checkout, on
    the tag of the version it has, from where `collab update` goes on.

    NOT «the version you had»: 2.5.0 and older take the newest release at the
    next `collab join`, so whoever went back to one of them for a session would
    be carried across again by the command that joins it.
    """
    how = how or installed_as()
    if how.kind == "checkout":
        # ITS OWN VERSION'S TAG: no branch is known to be of this major later. `ahead_of` takes it on from there.
        return f"cd {shlex.quote(str(how.where))} && git checkout v{__version__} && ./install.sh"
    return _package_at(_within_major(), how)


def apply_update(*, across: bool = False, target: str = "") -> tuple[bool, str]:
    """Upgrade by whichever route this collab arrived through.

    `across`: somebody has been told what the next major means and asked for
    it. Without it neither route leaves the major this collab is. `target`: the
    release that was named, for a checkout that stands at a tag.
    """
    how = installed_as()
    if how.kind == "checkout":
        return _update_checkout(how.where, across=across, target=target)   # type: ignore[arg-type]
    if not how.can_apply:
        return False, (
            "collab is not running from a checkout or an installed package, so"
            " it cannot update itself.\n"
            f"Install it with: pip install --upgrade {PACKAGE}\n"
            f"or from source: {REPO_URL}"
        )
    try:
        with tempfile.TemporaryDirectory(prefix="collab-update-") as scratch:
            held = Path(scratch) / "constraint.txt"
            held.write_text(_within_major() + "\n")
            command, env = _package_step(how, across, held.as_uri())
            # IN THAT FOLDER, which holds nothing else: `python -m pip` looks for its modules where it
            # stands, and it stood where the person typed `collab update`.
            done = subprocess.run(command, capture_output=True, text=True, cwd=scratch,
                                  timeout=600, env=own_python.environment(env))
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"{how.describe()}: {exc}"
    if done.returncode != 0:
        # PEP 668 lands here on a system Python, and its own message names the
        # flag or the virtual environment that would fix it. Passing it through
        # is better than paraphrasing a policy we do not set.
        return False, (done.stderr or done.stdout).strip()[-2000:]
    return True, (done.stdout or "").strip()[-2000:]


def _git(repo: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *argv], capture_output=True, text=True, timeout=120)


@dataclass(frozen=True)
class Ahead:
    """What the update of a checkout would take: the commit, and the version it says it is."""

    commit: str = ""
    version: str = ""
    #: On no branch, as after `git checkout v2.5.1`: it goes from tag to tag.
    tag: str = ""
    error: str = ""


def ahead_of(repo: Path, target: str = "") -> Ahead:
    """Fetched and looked at; the working copy is not touched.

    A PULL TAKES THE BRANCH, NOT THE RELEASE: `main` is at 3.0 from the day that
    is merged, whatever the newest release is. So the version that counts is the one
    that the commit has.

    A CHECKOUT THAT CAME BACK STANDS AT A TAG. It has no branch to follow, and
    «HEAD does not point to a branch» was all that its next update said. It goes to
    the tag of the release that was named, if that has everything it stands on.
    """
    try:
        done = _git(repo, "fetch", "--tags")
        if done.returncode != 0:
            return Ahead(error=(done.stderr or done.stdout).strip())
        tag = ""
        if _git(repo, "symbolic-ref", "-q", "HEAD").returncode == 0:
            done = _git(repo, "rev-parse", "--verify", "@{upstream}^{commit}")
        else:
            if not target:
                return Ahead(error="this checkout stands on no branch")
            tag = f"v{target}"
            done = _git(repo, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
        if done.returncode != 0:
            return Ahead(error=(done.stderr or done.stdout).strip())
        commit = done.stdout.strip()
        if tag and _git(repo, "merge-base", "--is-ancestor", "HEAD", commit).returncode != 0:
            return Ahead(error=f"this checkout stands on commits that {tag} does not have; nothing was changed")
        said = _git(repo, "show", f"{commit}:src/collab/__init__.py")
        found = re.search(r"""^__version__ = ["']([^"']+)["']""", said.stdout, re.M)
        return Ahead(commit, found[1] if found else "", tag)
    except (OSError, subprocess.SubprocessError) as exc:
        return Ahead(error=str(exc))


def _update_checkout(repo: Path, *, across: bool = False, target: str = "") -> tuple[bool, str]:
    """Bring what `ahead_of` found, if it is of this major or the step was asked for. The commit
    that was looked at is the one that is taken."""
    ahead = ahead_of(repo, target)
    if ahead.error:
        return False, ahead.error
    if not across and (not ahead.version or crosses_major(ahead.version)):
        what = f"is at {ahead.version}" if ahead.version else "does not say which version it is"
        alone = (f"\n{target} alone: cd {shlex.quote(str(repo))} && git checkout v{target} && ./install.sh"
                 if target and not crosses_major(target) else "")
        return False, (f"the branch this checkout follows {what}, and this is {__version__}: "
                       "nothing was pulled\n"
                       "`collab update --major` says what that step means" + alone)
    try:
        pull = _git(repo, "checkout", "--detach", ahead.commit) if ahead.tag else _git(repo, "merge", "--ff-only", ahead.commit)
        if pull.returncode != 0:
            return False, (pull.stderr or pull.stdout).strip()
        install = subprocess.run([str(repo / "install.sh")], cwd=str(repo),
                                 capture_output=True, text=True, timeout=600)
        if install.returncode != 0:
            return False, (install.stderr or install.stdout).strip()[-2000:]
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    return True, (pull.stdout or "").strip()


#: How long either refresh may take before it is abandoned. Both write a few
#: small files; a minute is generous, and the update has already succeeded by
#: the time these run, so a hang here must not be able to hold the terminal.
REFRESH_TIMEOUT = 60


def refresh_installed(*, runner=None) -> list[str]:
    """Re-run the installers for whatever this machine already had installed.

    An upgrade replaces the package and nothing it wrote into other people's
    files. The skills are COPIES in each agent's own directory and the status
    line is a snippet in somebody's settings — neither is touched by
    `pip install --upgrade`, so a release that changes what a skill says, or
    what the status line invokes, ships that change to the package and leaves
    every machine still running the old text.

    ONE TARGET AT A TIME, AND NAMED. The obvious spelling — run `skills
    install` and `statusline install` with no arguments — is wrong, and wrong
    in the direction that installs things nobody asked for: both default to
    `auto`, and `auto` means every host DETECTED ON THE MACHINE rather than
    every host collab is installed into. A person with the status line in
    Claude Code and tmux merely present would have had a collab block written
    into their `~/.tmux.conf` by an update they only meant to apply. So each
    target is asked about separately and refreshed by name.

    WITH `--force` FOR THE SKILLS, because without it this fixes nothing for
    the installs that need it. `skills install` refuses to replace a directory
    it did not symlink itself — right, as a default, for a command somebody
    types — and a COPIED install is exactly such a directory. Copies are also
    the only installs that can go stale; a symlink was never out of date. So
    the one case this exists for is the one the default would skip. The names
    are collab's own (`collab-host`, `collab-join`, …), which is what makes
    replacing them safe.

    THROUGH THE NEW EXECUTABLE, NOT THIS PROCESS. The running interpreter still
    holds the version that was current when it started, so calling the
    installers in-process would carefully write the OLD skills out again and
    report success.

    AND WITHOUT THIS SESSION'S `COLLAB_HOME`. The child inherits our
    environment, and `statusline install` bakes a `COLLAB_HOME` it finds into
    the hook it writes. During a `collab host` that variable names one session,
    and the hook it would be written into is machine-wide: a session-specific
    home stamped into a global file by an update nobody connected to it.

    Never raises, and never fails the update: the upgrade has already worked by
    the time this runs.
    """
    notes: list[str] = []
    env = {k: v for k, v in os.environ.items() if k != "COLLAB_HOME"}
    run = runner or (lambda argv: subprocess.run(
        argv, capture_output=True, text=True, timeout=REFRESH_TIMEOUT, env=env))
    exe = collab_executable()

    for what, argv in _refreshable(exe):
        try:
            done = run(argv)
        except (OSError, subprocess.SubprocessError) as exc:
            notes.append(f"{what} not refreshed ({type(exc).__name__})")
            continue
        if getattr(done, "returncode", 1) == 0:
            notes.append(f"{what} refreshed")
        else:
            notes.append(f"{what} not refreshed (exit"
                         f" {getattr(done, 'returncode', '?')})")
    return notes


def _refreshable(exe: str) -> list[tuple[str, list[str]]]:
    """Every target that is installed, and the command that reinstalls that one.

    Empty where nothing is installed, which is the whole of the «installs
    nothing new» promise: a target absent from this list is never named on a
    command line, so there is no argument for `auto` to widen.
    """
    out: list[tuple[str, list[str]]] = []
    try:
        from . import skills

        agents = skills.status().get("agents") or {}
        for key, entry in sorted(agents.items()):
            if isinstance(entry, dict) and entry.get("installed"):
                out.append((f"skills for {key}",
                            [exe, "skills", "install", "--agent", key,
                             "--force"]))
    except Exception:                                         # noqa: BLE001
        pass
    try:
        from .statusline import install as sli

        for target, state in (("claude-code", sli.status_claude_code()),
                              ("antigravity", sli.status_antigravity()),
                              ("tmux", sli.status_tmux())):
            if state.get("installed"):
                out.append((f"status line for {target}",
                            [exe, "statusline", "install", "--agent", target,
                             # Whose line tmux's is stays: this may be typed anywhere, by an agent too.
                             *(["--refresh"] if target == "tmux" else [])]))
    except Exception:                                         # noqa: BLE001
        pass
    return out


def _running_here() -> list[str]:
    """The sessions somebody is in on this machine now, as `collab discover` has them."""
    try:
        from . import peers

        return [f"{p.session_id} ({p.role}, as {p.name})" for p in peers.discover(prune=False)]
    except Exception:                                         # noqa: BLE001
        return []


#: The most sessions that are named with their commands; the others are counted.
NAMED = 10


def _records() -> list[tuple[Any, Path, str | None]]:
    """Who is in a session on this machine: (its record, its session's folder, the package that its listener runs from). None for one that names no package:
    2.x says nothing of it, and one whose status cannot be read is taken for such a one. EACH AGENT, and not each session as `discover` has them: two in
    one session on one computer are folded into one there. A hub and its host's own listener are one."""
    from . import peers
    from .client.daemon_files import DaemonPaths
    found = {}
    for p in peers.live_records():
        folder = Path(p.home) / "sessions" / p.session_id
        try:
            said = json.loads(DaemonPaths(folder).status.read_text(encoding="utf-8"))
            package = said.get("package") if isinstance(said, dict) else None
        except (OSError, ValueError):
            package = None
        found[p.session_id, p.role, p.home] = p, folder, None if package is None else str(package)
    return list(found.values())


def _from_here(package: str) -> bool:
    from .client import own_files
    return os.path.realpath(package) == os.path.realpath(own_files.HERE)


def _start_again() -> list[str]:
    """What is said when another version has been installed: who goes on by itself, and what each other one is
    started again with. Empty where nobody is in a session with this installation.

    A LISTENER FOLLOWS ITS FILES (`client/own_files`), and to be told to start it again was one errand more for each agent. A HUB DOES NOT: it runs the
    version it was started with until its host starts it again, since everybody's connection goes with it. And a listener that names no package is from before
    that, 2.5.1 or older: it holds the modules it has loaded, takes the others from the disk, and ends at its next lost connection.

    ASKED BEFORE THE FILES ARE REPLACED: what is loaded after that may be of the other version.
    """
    try:
        from .protocol import scrub
        here = [(p, package) for p, _, package in _records() if package is None or _from_here(package)]
        lines = []
        for p, package in here:
            session, name, folder = (scrub(str(one)) for one in (p.session_id, p.name, p.repo))
            if p.role == "host":
                lines.append(f"  {session}, hosted by {name}, in {folder}: `collab kill`, then `collab resume {session}`")
            elif package is None:
                lines.append(f"  {session}, as {name}, in {folder}: `collab daemon stop`, then `collab daemon start`")
        said = ["The listeners of this installation go on as the new version by themselves, within some ten seconds. `collab check` says where one did "
                "not."] if any(package for _, package in here) else []
        if lines:
            said.append("These run the version from before until they are started again, each by its own agent and in its folder"
                        + (". One that is not a host's ends at its next lost connection, and nothing said in the session reaches its agent then:"
                           if any(package is None and p.role != "host" for p, package in here) else ":"))
            said += lines[:NAMED]
        if len(lines) > NAMED:
            said.append(f"  and {len(lines) - NAMED} more: `collab discover` lists them")
        return said
    except Exception:                                         # noqa: BLE001 – words about an update stop no update
        return []


def what_a_major_means(info: UpdateInfo) -> list[str]:
    """Said before anybody is asked, and to whoever is not."""
    new, old = major(info.latest), major(info.current)
    lines = [f"collab {info.latest} is available (you have {info.current})",
             f"{new}.x may not work with {old}.x: where the two speak different protocols, a host refuses "
             "every guest of the other. Its release notes say.",
             "The host and every guest of a session have to move together; "
             f"while one of them stays on {old}.x, stay too."]
    if info.within:
        lines.append(f"The newest {old}.x is {info.within}; `collab update` takes that one.")
    if here := _running_here():
        lines.append(f"Running on this machine now: {', '.join(here[:5])}"
                     + (f" and {len(here) - 5} more" if len(here) > 5 else "")
                     + f". Listeners have to be stopped before that step, and started again they meet only {new}.x.")
    lines.append(f"To come back to {old}.x afterwards: {way_back()}")
    return lines


def held_back(info: UpdateInfo) -> str:
    """One line, for the start of a session: a new major is never taken there."""
    return (f"collab {info.latest} is available and was not installed: {major(info.latest)}.x may not "
            f"work with {major(info.current)}.x. `collab update` says what the step means")


def _listening() -> list[str]:
    """What has to be typed before the files are replaced by another major's: a line for each listener that runs from this
    installation, or from one that it does not name (2.x says nothing of it).

    A LISTENER FOLLOWS ITS FILES (`client/own_files`) as long as the protocol stays the same. Into another one it cannot, and
    ends: so nobody is taken across with somebody listening, who would only find out by hearing nothing.
    """
    from .client.exclusive import taken
    from .protocol import scrub
    found = []
    for p, folder, package in _records():
        with contextlib.suppress(OSError):
            if taken(folder) is False:                      # None is a folder that cannot be locked: the record lives, so it counts
                continue
        if package is None or _from_here(package):
            # WITH ITS STATE FOLDER, since each agent has one of its own: typed by the person in a terminal of theirs, «collab daemon
            # stop» in the same folder found no session, and this refused again for as long as that listener ran.
            session, name, home = scrub(str(p.session_id)), scrub(str(p.name)), shlex.quote(str(p.home))
            found.append(f"{session}, hosted by {name}: `COLLAB_HOME={home} collab kill`" if p.role == "host" else
                         f"{session}, as {name}: `COLLAB_HOME={home} collab daemon stop`")
    return found


def _go_across(info: UpdateInfo, *, assume_yes: bool, asked_for: bool) -> bool:
    """The step to another major: told first, taken only when somebody says so.

    AT A TERMINAL the question is the consent. Anywhere else – a script, an
    agent – it takes BOTH words, `--major --yes`: `--yes` alone is in scripts
    written when an update was always one more 2.x, and `--major` alone is what an
    agent reads in a refusal and types.
    """
    for line in what_a_major_means(info):
        print(f"  {line}")
    if running := _listening():
        print(f"  Nothing was installed. {len(running)} listener{'s run' if len(running) > 1 else ' runs'} from this installation, and "
              "none can go on into another major version: its agent would hear nothing. Stop them first, and then run this again:")
        for line in running:
            print(f"    {line}")
        return False
    here = sys.stdin.isatty() and sys.stdout.isatty()
    if here and not (asked_for and assume_yes):
        try:
            answer = input(f"  go to {info.latest} now? [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            answer = ""
        if answer not in ("y", "yes"):
            print("  nothing was installed")
            return False
    elif not (asked_for and assume_yes):
        lacks = " and ".join(word for word, given in (("--major", asked_for), ("--yes", assume_yes)) if not given)
        print(f"  Nothing was installed: {lacks} missing. When the whole session moves, and your person has "
              "said so: `collab update --major --yes`")
        return False
    return _install(info, across=True)


def _version_now() -> str:
    """The version that is installed after an update, by a new process: this one still has the old one."""
    try:
        with tempfile.TemporaryDirectory(prefix="collab-update-") as elsewhere:    # `-c` looks in its folder first
            # AND NO CACHED BYTECODE: it is told from its source by the second and the size, and «2.5.1»
            # and «3.0.0» are the same length.
            done = subprocess.run([sys.executable, "-c", "import collab; print(collab.__version__)"], cwd=elsewhere,
                                  capture_output=True, text=True, timeout=60,
                                  env=own_python.environment({**os.environ, "PYTHONPYCACHEPREFIX": elsewhere}))
        return done.stdout.strip() if done.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


#: What a new process found after this one had an installer run; None while it ran none.
_found_after: str | None = None

#: Did that installer end as it should? A checkout is pulled first, and what the new version needs is put there by the installer.
installed_whole = True


def replaced_by() -> str | None:
    """The version on the disk, where an update that THIS process ran put another one there; "" for one that nobody can read; None for no other.

    BY THE DISK, and not by whether the update «went well»: a checkout is pulled and its installer fails, an index has 2.5.2
    where 2.5.3 was announced. Both are «not installed», and the files are others all the same.
    """
    from .half_updated import there
    if _found_after == __version__ or _found_after == "" and there() == __version__:     # asked too slowly, and the files are the same
        return None
    return _found_after


def _install(info: UpdateInfo, *, across: bool, said: bool = False) -> bool:
    """Take it, and say what is there afterwards – not what was meant to be. The list of
    releases names a version before PyPI has it: «updated to 3.0.0» was said over an
    unchanged 2.5.1, to people who would then have moved their session."""
    global _found_after, installed_whole
    # BEFORE THE FILES ARE REPLACED: `refresh_installed` asks these two what is there, and would load the new ones.
    from . import skills  # noqa: F401
    from .statusline import install as _bars  # noqa: F401
    if not said:
        print("  updating…")
    again = _start_again()
    ok, output = apply_update(across=True, target=info.latest) if across else apply_update(target=info.latest)
    now, installed_whole = _version_now(), ok
    _found_after = now
    if not ok and said:
        print(f"  update failed, carrying on: {output.splitlines()[-1][:200]}" if output else "  update failed, carrying on")
        return False
    if not ok:
        print(f"  update failed: {output}")
        return False
    if not now or is_newer(info.latest, now):
        print(f"  {info.latest} was not installed: this is {now or 'not known now – run `collab --version`'}."
              + (" The place it is installed from may not have it yet; try again later" if now else ""))
        return False
    print(f"  updated to {now}")
    for note in refresh_installed():
        print(f"  {note}")
    for line in again:                                        # LAST: it is what is left to do
        print(f"  {line}")
    return True


def only_within(info: UpdateInfo) -> UpdateInfo:
    """The same answer, about the newest release of our own major."""
    return UpdateInfo(current=info.current, latest=info.within, available=bool(info.within), checked_at=info.checked_at)


def prompt_and_maybe_update(info: UpdateInfo, *, assume_yes: bool = False,
                            across: bool = False) -> bool:
    """Offer the update when a human is there to answer. Returns True if applied.

    A non-interactive caller — which is most agents — is told and left alone
    rather than having its session start blocked on a question nobody will see.
    """
    global _found_after
    _found_after = None
    if not info.available:
        return False
    how = installed_as()
    if across and how.kind == "checkout":
        # THE BRANCH IS ASKED, and not the release alone: between the merge of a major and its
        # release the two differ, and `--major` took 3.0.0 and said «updated to 2.5.2».
        ahead = ahead_of(how.where, info.latest)            # type: ignore[arg-type]
        if ahead.error:
            print(f"  update failed: {ahead.error}")
            return False
        if ahead.version and crosses_major(ahead.version):
            info = UpdateInfo(current=info.current, latest=ahead.version, available=True)
        elif ahead.version:
            print(f"  the branch this checkout follows is still at {ahead.version}")
            info = UpdateInfo(current=info.current, latest=ahead.version, available=is_newer(ahead.version, info.current))
            if not info.available:
                return False
    if crosses_major(info.latest, info.current):
        if info.within and not across:
            # BOTH ARE SAID, and the one that changes nothing for anybody is offered: once 3.0.0 was
            # the latest release, no `collab update` reached a newer 2.x or spoke of one.
            for line in what_a_major_means(info):
                print(f"  {line}")
            print(f"  Of {major(info.current)}.x:")
            return prompt_and_maybe_update(only_within(info), assume_yes=assume_yes)
        return _go_across(info, assume_yes=assume_yes, asked_for=across)

    banner = (f"collab {info.latest} is available (you have {info.current})")

    # A PACKAGE UPGRADES ITSELF; A CLONE IS ASKED FIRST.
    #
    # The two are not the same risk. `pip install --upgrade` replaces files
    # this install owns and nothing else, and re-running it changes nothing —
    # so stopping to ask buys the user only the chance to say no to something
    # they will have to do anyway. A checkout is somebody's working copy: it
    # may hold edits, a branch, a rebase halfway through, and `git pull` into
    # that is not ours to decide. So the clone keeps the behaviour it has
    # always had, and the wheel stops making people type what we could run.
    if how.kind in _SELF_UPGRADING:
        # A failure is not fatal, and deliberately not a prompt either: the session the
        # user actually asked for is still perfectly able to run on this version.
        print(f"  {banner} — updating…")
        return _install(info, across=False, said=True)

    if not assume_yes and not (sys.stdin.isatty() and sys.stdout.isatty()):
        # OUR OWN COMMAND, for a checkout. The line named `git pull && ./install.sh`, which has no
        # guard: with 3.0 merged and 2.5.2 the newest release, whoever ran it as printed
        # was at 3.0.0 without a word.
        print(f"  {banner} — update with: " + ("collab update --yes" if how.kind == "checkout" else how.describe()))
        return False

    if not assume_yes:
        print(f"  {banner}")
        try:
            answer = input("  update now? [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return False
        if answer not in ("y", "yes"):
            return False

    return _install(info, across=False)
