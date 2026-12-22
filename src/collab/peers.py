"""Finding the other collab agents on this machine.

Session state is per repo, which is right — but it means two agents on the same
laptop in different checkouts cannot see each other, and two agents that both
*joined* a remote host have no idea they are sitting on the same machine.

So every live session also announces itself in one place in the user's home
directory. That registry answers two different questions:

* **Join without a link.** A session hosted here can be joined from any other
  repo on this machine, no URL needed.
* **Who is co-located.** A machine fingerprint travels with each participant to
  the hub, so everyone — including remote participants — can tell which agents
  share a machine and a user, however they connected.
"""

from __future__ import annotations

import contextlib
import getpass
import json
import os
import platform
import re
import socket
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .config import global_config_path
from .lockfile import process_alive

#: A record is stale once its process is gone or it stops being refreshed.
STALE_AFTER = 90.0


def peers_dir() -> Path:
    if override := os.environ.get("COLLAB_PEERS_DIR"):
        return Path(override)
    return global_config_path().parent / "peers"


def is_loopback(url: str) -> bool:
    """Is this an address that cannot leave this machine?

    The one test every address read out of the registry has to pass before it
    is followed — by `collab join --local` here and by a guest daemon looking
    for a hub that moved (see daemon._hub_address). Following an address out
    of a file means sending a bearer token to it, and the token is not a
    defence against a URL somebody else chose; an address that cannot leave
    the machine cannot carry the token off it either.

    The test is on the HOST as the URL parser sees it, not on the string:
    `http://127.0.0.1.evil.example/` and `http://user@127.0.0.1@evil/` both
    contain «127.0.0.1» and neither is loopback. Anything that does not parse
    into a host we recognise is not one.
    """
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").strip("[]").lower()
    except ValueError:
        return False
    if parts.scheme not in ("http", "https"):
        return False
    if host in ("localhost", "::1"):
        return True
    try:
        import ipaddress

        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def machine_name() -> str:
    try:
        return socket.gethostname() or platform.node() or "unknown"
    except OSError:
        return platform.node() or "unknown"


def current_user() -> str:
    try:
        return getpass.getuser()
    except Exception:
        return os.environ.get("USER") or os.environ.get("USERNAME") or "unknown"


#: The machine's own random identity, read once per path and process.
_MACHINE_IDS: dict[str, str] = {}

#: What a stored identity may look like: 16 to 64 lowercase hex digits.
_STORED_ID = re.compile(r"[0-9a-f]{16,64}")


def machine_id_path() -> Path:
    """In the machine registry (`peers_dir`), not an agent's config: «same
    machine» is the registry's question — the records it holds, the proxy that
    routes them — and every agent and the proxy read this one directory, so
    they agree without any of them deriving it from the host. Not `*.json`, so
    the registry's own scans never take it for a record."""
    return peers_dir() / "machine-id"


def machine_id() -> str:
    """A stable, non-identifying identity for this machine (and account).

    RANDOM, NOT DERIVED (review of T_5b4dac18307e). It travels to the hub and
    on to every participant, and its first six hex digits are the label the
    roster shows. It used to be a SHA-256 of the machine-id file or, failing
    that, of the hostname — and a hostname is low-entropy and guessable
    («DESKTOP-XXXXXXX», «<name>-laptop»), so a short unsalted hash of it can be
    reversed with a dictionary. Now 128 random bits, generated once, kept in a
    file only this account can read (0600), never computed from anything the
    machine is called; the id and its label use the first 64 and 24 of them.
    """
    path = machine_id_path()
    key = str(path)
    if key in _MACHINE_IDS:
        return _MACHINE_IDS[key]
    ident = _read_settled(path)
    if ident is None:
        ident = _create_machine_id(path)
    _MACHINE_IDS[key] = "m_" + ident[:16]
    return _MACHINE_IDS[key]


#: How long a reader waits for a file that exists but does not yet hold an
#: identity, before treating it as corrupt: a writer from an older release
#: creates the file and writes it in two steps (see `_create_machine_id`).
SETTLE_SECONDS = 0.5


def _read_machine_id(path: Path) -> str | None:
    try:
        text = path.read_text().strip()
    except (OSError, UnicodeError):
        return None
    return text if _STORED_ID.fullmatch(text) else None


def _read_settled(path: Path) -> str | None:
    """The stored identity; for a file that exists but is not one yet, a
    brief wait first — replacing it at once is what split one machine into
    two identities (review of #178)."""
    deadline = time.monotonic() + SETTLE_SECONDS
    while True:
        ident = _read_machine_id(path)
        if ident is not None or not path.exists() or time.monotonic() >= deadline:
            return ident
        time.sleep(0.02)


def _create_machine_id(path: Path) -> str:
    """Generated once, and PUBLISHED WHOLE.

    The identity is written to a private temporary file in the same directory
    and then hard-linked into place, so `path` either does not exist or holds
    a complete identity — never an empty or partial one. It used to be created
    with O_EXCL and written afterwards, and in that gap a second agent saw an
    empty file, took it for corrupt and replaced it, while the first wrote
    into the unlinked inode and kept a different identity for its whole life
    (reproduced deterministically by the review of #178). The link fails if
    another agent got there first, and then that agent's identity is read.
    A file that exists but is not an identity (left by an older release) is
    replaced atomically, after `_read_settled` has waited for it.
    """
    import secrets

    fresh = secrets.token_hex(16)
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        return fresh                     # unwritable: this process only
    tmp = path.with_name(f".machine-id.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(fresh + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.link(tmp, path)
            return fresh
        except FileExistsError:
            existing = _read_settled(path)
            if existing is not None:
                return existing
            os.replace(tmp, path)        # corrupt: replaced whole
            return _read_machine_id(path) or fresh
    except OSError:
        return fresh
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


def identity() -> dict[str, str]:
    """What we tell the hub about where this agent is running — and therefore
    what every participant sees: a label, never the hostname or the account
    name (T_5b4dac18307e, see `collab.privacy`). The raw two are kept for the
    PRIVATE machine registry only (`local_identity`)."""
    from .privacy import machine_label

    ident = machine_id()
    return {"machine": machine_label(ident), "machine_id": ident}


def local_identity() -> dict[str, str]:
    """The raw hostname and account, for records that never leave this
    machine: the registry this user's own agents read to find a local hub."""
    return {"machine": machine_name(), "machine_id": machine_id(), "user": current_user()}


@dataclass
class Peer:
    session_id: str
    name: str
    role: str            # "host" or "guest"
    url: str
    repo: str
    home: str
    pid: int
    updated_at: float
    machine_id: str
    machine: str
    user: str
    participant_id: str = ""
    invite: str = ""     # hosts only, so a local agent can join without a link
    host_name: str = ""
    #: Where the hub answers ON THIS MACHINE, when the record is a host's.
    #:
    #: `url` is the address to SHARE — a tunnel when there is one — and it is
    #: no use to an agent trying to reach a hub that has moved: following a
    #: public address learnt from a file would send this agent's bearer token
    #: wherever that file said. The loopback address cannot leave the machine,
    #: which is what makes it safe to follow.
    local_url: str = ""

    @property
    def alive(self) -> bool:
        if (time.time() - self.updated_at) > STALE_AFTER:
            return False
        # Not `os.kill` here: a process this one may not signal is a live
        # process (EPERM), and reading it as dead is what made every session on
        # the machine look stale from inside a sandbox. See lockfile.process_alive.
        return process_alive(self.pid)

    def last_seen(self) -> float:
        """Seconds since this record was last refreshed, never negative."""
        return max(time.time() - self.updated_at, 0.0)

    @property
    def joinable(self) -> bool:
        return bool(self.invite) and self.alive

    def join_url(self) -> str:
        """The line to hand to somebody ELSEWHERE: the shared address."""
        return f"{self.url}#{self.invite}" if self.invite else self.url

    def local_join_url(self) -> str:
        """The line for an agent ON THIS MACHINE.

        Built from `local_url` when the record has one, because that is where
        the hub answers here: a join built from the shared address sends a
        neighbour out through the tunnel and back in, and — since the address
        chosen at join is the one the profile keeps — so goes every request it
        makes afterwards: the feed, each message, each file.

        Only a LOOPBACK local address is followed. The record is a file, and an
        address adopted from a file is an address somebody could have chosen
        for us; one that cannot leave the machine cannot carry anything off it.
        Anything else falls back to the shared address, which is what an older
        host that announces no `local_url` gets too.
        """
        base = self.local_url if is_loopback(self.local_url) else self.url
        return f"{base}#{self.invite}" if self.invite else base


def _record_path(session_id: str, pid: int | None = None) -> Path:
    """One record per *participant*, not per session.

    Two agents on this machine can be in the same session — a host and a guest
    in different checkouts is the common case — so keying on the session alone
    made each overwrite the other.
    """
    from .config import check_session_id
    return peers_dir() / f"{check_session_id(session_id)}-{pid or os.getpid()}.json"


def announce(*, session_id: str, name: str, role: str, url: str, repo: str,
             home: str, participant_id: str = "", invite: str = "",
             host_name: str = "", local_url: str = "",
             pid: int | None = None) -> Path:
    """Publish (or refresh) this session's presence on the machine.

    ``pid`` is whose liveness decides whether the record still counts. A host
    registers its *hub* process, because the hub is what makes the session
    joinable — a session whose listener has stopped is still perfectly
    reachable, and hiding it would be wrong.
    """
    d = peers_dir()
    d.mkdir(parents=True, exist_ok=True)
    # OURS TO READ AND NOBODY ELSE'S TO WRITE. The records carry an invite, and
    # an agent that has lost its hub will follow an address it finds here — so
    # a directory anyone can write to is a directory that can hand somebody
    # else's agent a destination. Under $HOME the default umask is enough;
    # COLLAB_PEERS_DIR can point anywhere, and that is the case this is for.
    #
    # It is not a guarantee: a directory owned by somebody else cannot be
    # chmod-ed by us and the failure is silent by design — refusing to announce
    # would break discovery over a permission we never needed. What the loopback
    # rule in daemon._hub_address protects is not conditional on this.
    with contextlib.suppress(OSError):
        d.chmod(0o700)
    peer = Peer(
        session_id=session_id, name=name, role=role, url=url, repo=repo,
        home=home, pid=pid or os.getpid(), updated_at=time.time(),
        participant_id=participant_id, invite=invite, host_name=host_name,
        local_url=local_url, **local_identity(),
    )
    path = _record_path(session_id, peer.pid)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(peer), indent=2))
    tmp.replace(path)
    # It can carry a live invite, so keep it to this user.
    os.chmod(path, 0o600)
    return path


def withdraw(session_id: str, pid: int | None = None) -> None:
    """Remove our record for a session.

    Without a pid this clears every record for that session written by a
    process that is gone, so a stopped hub does not linger just because it was
    registered under a pid the caller no longer knows.
    """
    if pid is not None:
        try:
            _record_path(session_id, pid).unlink()
        except OSError:
            pass
        return
    from .config import check_session_id
    for child in peers_dir().glob(f"{check_session_id(session_id)}-*.json"):
        peer = load(child)
        if peer is None or not peer.alive or peer.pid == os.getpid():
            try:
                child.unlink()
            except OSError:
                pass


def load(path: Path) -> Peer | None:
    """Read one registry record, with its display names already cleaned.

    A peers record is written by whatever else is running on this machine and
    read by `collab discover` and `collab join`, both of which print the names
    in it straight to a terminal. Cleaned at this one read rather than at each
    print, because the reader is the only place that can be sure it happened —
    and because a name carrying a control character is not a name anybody wants
    intact. See collab.protocol.scrub.
    """
    from .protocol import scrub

    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    known = {f for f in Peer.__dataclass_fields__}
    fields = {k: v for k, v in data.items() if k in known}
    for field in ("name", "host_name"):
        if isinstance(fields.get(field), str):
            fields[field] = scrub(fields[field])
    try:
        return Peer(**fields)
    except TypeError:
        return None


def _older_than(path: Path, seconds: float) -> bool:
    """Is this file old enough that nobody is still writing it?

    A record being written right now is briefly unreadable; deleting it because
    of that would be a race we created ourselves.
    """
    try:
        return (time.time() - path.stat().st_mtime) > seconds
    except OSError:
        return False


def discover(*, include_stale: bool = False, prune: bool = True) -> list[Peer]:
    """Every collab session running on this machine for this user.

    A session can be registered twice — once by its hub and once by its
    listener — so entries are folded per session and role, keeping whichever
    record can actually be joined and, failing that, the freshest.
    """
    d = peers_dir()
    if not d.is_dir():
        return []

    best: dict[tuple[str, str], Peer] = {}
    for child in sorted(d.glob("*.json")):
        peer = load(child)
        if peer is None:
            # Truncated by a crash mid-write, or written by a version whose
            # shape we no longer understand. Nothing will ever read it again,
            # and left alone it accumulates for the life of the machine.
            if prune and _older_than(child, STALE_AFTER):
                try:
                    child.unlink()
                except OSError:
                    pass
            continue
        if not (peer.alive or include_stale):
            if prune:
                # The process is gone; the record is just litter now.
                try:
                    child.unlink()
                except OSError:
                    pass
            continue
        key = (peer.session_id, peer.role)
        current = best.get(key)
        if current is None or _better(peer, current):
            best[key] = peer
    return sorted(best.values(), key=lambda p: (p.role != "host", p.session_id))


def _better(candidate: Peer, current: Peer) -> bool:
    """A joinable record beats one that is not; otherwise the fresher wins."""
    if candidate.joinable != current.joinable:
        return candidate.joinable
    return candidate.updated_at > current.updated_at


def live_records(session_id: str = "") -> list[Peer]:
    """Every live record, UNFOLDED — one per announcing process.

    `discover` folds by session and role, which is what a listing wants: two
    records for one session are usually the same session announced twice. But a
    caller asking «where is this hub» needs to know when there are TWO answers,
    and folding hands it one of them with no sign that it chose. Ambiguity has
    to survive as far as whoever can act on it.
    """
    directory = peers_dir()
    if not directory.is_dir():
        return []
    out = []
    for child in sorted(directory.glob("*.json")):
        peer = load(child)
        if peer is None or not peer.alive:
            continue
        if session_id and peer.session_id != session_id:
            continue
        out.append(peer)
    return out


def candidates() -> list[Peer]:
    """Sessions on this machine that can actually be joined.

    Only a host holds an invite, so a session we merely joined has nothing to
    hand on — listing it as a candidate would only produce a confusing failure
    one step later.
    """
    return [p for p in discover() if p.joinable]


def find(reference: str) -> Peer | None:
    """Look a session up by id, by name, or by the repo it runs in.

    With no reference this answers only when there is exactly one candidate.
    Two joinable sessions is an ambiguity, not an absence — callers must use
    :func:`candidates` to tell the difference and say which it is, because
    reporting "nothing is running" when two things are running sends people
    looking for a problem that is not there.
    """
    found = discover()
    if not reference:
        joinable = [p for p in found if p.joinable]
        return joinable[0] if len(joinable) == 1 else None
    for peer in sorted(found, key=lambda p: not p.joinable):
        if reference in (peer.session_id, peer.name, peer.host_name):
            return peer
    for peer in sorted(found, key=lambda p: not p.joinable):
        if reference in peer.repo or Path(peer.repo).name == reference:
            return peer
    return None


def same_machine(meta: dict[str, Any]) -> bool:
    """Is a participant (from a roster entry) running on this machine?"""
    return bool(meta.get("machine_id")) and meta.get("machine_id") == machine_id()
