"""A standby's side of a copy: fetch what is missing, prove it whole, then keep it (H6.2).

`server/replica.py` says what is copied and why it is a file. Here one ROUND
brings this machine's copy up to one snapshot of the host's.

A HALF-RECEIVED COPY IS NEVER THE REPLICA. Blocks are written to a file called
`replica.db.receiving`. Only when every block has the digest the host listed,
SQLite finds the whole sound, and the file has been marked `standby`
(`authority.receive`) is it renamed to `replica.db`. Whatever goes wrong before
the rename leaves the replica that was there; what had arrived stays under the
other name, and the next round asks only for the rest.

THE ORDER OF THE LAST STEPS MATTERS. The digests are checked before the file
is opened, because marking it changes its bytes; it is marked before it is
renamed, because the host's file says `active` and a second active file is
exactly what this must never make; and it is never opened as a `Store`, whose
start-up writes to it.

WHAT IS REFUSED: a snapshot of another session, one not sealed by the host this
machine enrolled with, and one that is BEHIND the copy held here – an earlier
term, or an earlier event of the same one. A host restored from an old backup
would otherwise take acknowledged writes away from the one place that has them.

THE NETWORK IS THE CALLER'S. `source` has three calls, each of which must keep
its own bounds on what it reads and how long it waits; this module bounds the
round (`deadline`) between them.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import sqlite3
import stat
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Protocol
from urllib.parse import quote

from .. import succession
from ..server import authority
from ..server.replica import (BLOCK, MAX_BLOCKS, MAX_FILES, MAX_REQUEST, VERSION, WRONG_BYTES, ReplicaError, Seal,
                              block_hashes, identity, room_for)
from ..private_dirs import private_folder

NAME = "replica.db"


class Source(Protocol):
    def manifest(self) -> dict[str, str]: ...
    def blocks(self, snapshot: str, wanted: list[int]) -> list[bytes]: ...
    def file_part(self, snapshot: str, file_id: str, part: int) -> bytes: ...


@dataclass
class State:
    """What this machine holds.

    WHICH SNAPSHOT IT IS stands IN THE COPY, written before the copy got its
    name (`Replica._install`), so that the two are never apart. It was only in
    a file beside it, not synced: a power cut could bring back the record of
    the round before, and a standby that held the very snapshot it was being
    given said that it did not, for good (review R9-2). `replica.json` keeps the
    rest, and is believed only about the copy it names."""

    snapshot: str = ""
    term: int = 0
    seq: int = 0
    taken_at: float = 0.0           # by the host's clock
    received_at: float = 0.0
    authority: str = ""             # what the host's file said of itself
    missing: list[str] = field(default_factory=list)
    #: Of all its files, those the HOST itself no longer had: no round brings them.
    lost: list[str] = field(default_factory=list)

    @property
    def owed(self) -> list[str]:
        """The files the host has and this machine lacks. BY NAME: as two counts,
        a file only the host had passed for one only the standby had, and stayed
        behind where no member could fetch it any more (review R9-7)."""
        return sorted(set(self.missing) - set(self.lost))

    @property
    def ready(self) -> bool:
        """Whole, as of its snapshot: every file the session still keeps is
        here too. Not whether it is recent – `seq` against the host's is."""
        return bool(self.snapshot) and not self.missing


@dataclass
class Round:
    state: State
    fetched: int = 0                # blocks that crossed the network
    reused: int = 0
    seconds: float = 0.0
    #: Of the files owed, those whose bytes at the host are not the ones it recorded, or cannot be read there: no round brings them, and no handoff goes past them.
    #: By id, what it is and why (`server.replica.Snapshot.damaged`).
    damaged: dict[str, tuple[str, str]] = field(default_factory=dict)
    #: How many shared files are on record at the host, whatever became of them.
    on_record: int = 0


class Replica:
    def __init__(self, directory: Path, session_id: str) -> None:
        self.directory, self.session_id = Path(directory), session_id
        self.path = self.directory / NAME
        self.receiving = self.directory / (NAME + authority.RECEIVING)
        self.files = self.directory / "files"

    def state(self, *, strict: bool = False) -> State:
        """What is held; nothing, if there is no copy or it cannot be read. With
        `strict` the second raises `damaged`: for a round it is the same, a copy
        to be made again, and for a takeover it is not – the copy may be the one
        the session was given away for (review R9c-1)."""
        said = self._says_of_itself()
        if said is None:
            if strict and self.path.exists():
                raise ReplicaError("damaged", f"{self.path} is there and cannot be read; nothing was changed")
            return State()
        try:
            raw = json.loads((self.directory / "replica.json").read_text())
            state = State(**{k: raw[k] for k in State.__dataclass_fields__ if k in raw})
            if state.snapshot == said.snapshot:
                return state
        except (OSError, ValueError, TypeError):
            pass
        return said

    def _says_of_itself(self) -> State | None:
        """From the copy alone. A shared file it lists and that is not here is
        missing, whoever lost it."""
        if not self.path.exists():
            return None
        try:
            db = sqlite3.connect(f"file:{quote(str(self.path))}?mode=rw", uri=True, timeout=5)
            try:
                row = db.execute("SELECT term, reason FROM authority").fetchone()
                mark = json.loads(row[1])
                seq = db.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone()
                listed = db.execute("SELECT id, size FROM files WHERE state='available' ORDER BY id").fetchall()
            finally:
                db.close()
            return State(snapshot=str(mark["snapshot"]), term=int(row[0]), seq=int(seq[0]) if seq else 0,
                         taken_at=float(mark["taken_at"]), received_at=self.path.stat().st_mtime,
                         authority=str(mark["authority"]),
                         missing=[i for i, size in listed if not self._have(str(i), int(size))])
        except sqlite3.OperationalError as exc:
            from ..server.host_role import in_use
            if in_use(exc):
                # NOT «nothing held»: that would have a host that is behind this
                # copy taken for one that is ahead of it.
                raise ReplicaError("busy", f"another process is using {self.path}; nothing was changed") from None
            return None
        except (sqlite3.Error, OSError, ValueError, TypeError, KeyError):
            return None

    def _have(self, file_id: str, size: int) -> bool:
        try:
            return _plain(file_id) and (self.files / file_id).stat().st_size == size
        except OSError:
            return False

    def _keep(self, state: State) -> None:
        succession.write_private(self.directory / "replica.json", asdict(state))

    def round(self, source: Source, *, private: str, host_public: str, live: Path,
              deadline: float, clock: Callable[[], float] = time.monotonic, locked: bool = False) -> Round:
        """Bring the copy up to the host's newest snapshot, by `deadline`.
        `locked`: the caller is inside `alone` already.

        `live` is where this machine's own session file is, or would be: the
        one file that must never be marked a standby."""
        private_folder(self.directory)
        os.chmod(self.directory, 0o700)
        with contextlib.nullcontext() if locked else self.alone():
            return self._round(source, private, host_public, live, deadline, clock)

    def _still_a_copy(self) -> None:
        """Raise unless a new copy may take this one's place.

        ASKED OF WHAT IS ON THE DISK, before a round and again before its last
        step, and not left to the lock. Between the commit that makes the copy
        the session and its move to `hub.db` it stands under the copy's name; a
        round that took it for «nothing held» built the copy again and put that
        in its place, and no host was left (review R9b-1). From the grant on, no
        round may write here, whoever holds which lock."""
        if hosts_here(self.directory.parent) or (
                self.path.exists() and _state_of(self.path) not in ("", authority.STANDBY)):
            raise ReplicaError("hosted_here", "this machine was handed the session; it is not a copy any more")

    @contextlib.contextmanager
    def alone(self) -> Iterator[None]:
        """One round at a time on this machine, whoever asked for it, and none
        beside a takeover (`takeover.finish`), which moves the copy away.

        The daemon's round and a person's `collab standby sync` fill the SAME
        receiving file. Together, the slower one goes on writing through its
        open file after the other has checked it and renamed it: into the
        replica itself, past every digest. Refused rather than waited for: the
        round under way brings what this one wanted. The lock is the open
        file's, so a killed round leaves none behind."""
        try:
            import fcntl
        except ImportError:                     # native Windows: no lock to take
            yield
            return
        fd = os.open(self.directory / "round.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ReplicaError("round_running", "another round is bringing this copy up to date") from None
            yield
        finally:
            os.close(fd)

    def _round(self, source: Source, private: str, host_public: str, live: Path, deadline: float,
               clock: Callable[[], float]) -> Round:
        began = clock()
        self._still_a_copy()

        def on_time() -> None:
            if clock() >= deadline:
                raise ReplicaError("too_slow", "the round's time is over; what arrived is kept")
        seal, manifest, hashes = self._manifest(source, private, host_public)
        on_time()
        held = self.state()
        fetched = reused = 0
        if manifest["id"] != held.snapshot:
            fetched, reused = self._blocks(source, seal, manifest, hashes, live, on_time)
            self._install(manifest, hashes, live)
        state = State(snapshot=manifest["id"], term=manifest["term"], seq=manifest["seq"],
                      taken_at=float(manifest["taken_at"]), received_at=time.time(),
                      authority=manifest["authority"], missing=[f["id"] for f in manifest["files"]],
                      lost=[f["id"] for f in manifest["files"] if f["state"] != "present"])
        self._keep(state)           # the copy is in place; its files are not yet
        state.missing = self._files(source, seal, manifest, on_time)
        self._keep(state)
        return Round(state, fetched, reused, clock() - began, dict(self._damaged), len(manifest["files"]))

    # --- the list -------------------------------------------------------------------

    def _manifest(self, source: Source, private: str, host_public: str
                  ) -> tuple[Seal, dict[str, Any], list[bytes]]:
        said = source.manifest()
        try:
            seal = Seal.receiving(self.session_id, private, host_public, said["round"])
            raw = base64.b64decode(said["manifest"], validate=True)
        except (KeyError, TypeError, ValueError):
            raise ReplicaError("bad_manifest", "the host's answer is not a snapshot's list") from None
        opened = seal.open("manifest", raw)
        try:
            m = json.loads(opened)
            packed = base64.b64decode(m["hashes"], validate=True)
            hashes = [packed[i:i + 32] for i in range(0, len(packed), 32)]
            sound = (m["v"] == VERSION and m["block"] == BLOCK and m["session"] == self.session_id
                     and type(m["blocks"]) is int and 0 < m["blocks"] <= MAX_BLOCKS
                     and len(packed) == 32 * m["blocks"] and m["id"] == identity(hashes)
                     and (m["blocks"] - 1) * BLOCK < m["size"] <= m["blocks"] * BLOCK
                     and type(m["term"]) is int and type(m["seq"]) is int
                     and m["authority"] in (authority.ACTIVE, authority.FROZEN)
                     and len(m["files"]) <= MAX_FILES
                     and all(_plain(f["id"]) and type(f["size"]) is int and f["size"] >= 0
                             and f["state"] in ("present", "missing") for f in m["files"]))
        except (KeyError, TypeError, ValueError, RecursionError):
            sound = False
        if not sound:
            raise ReplicaError("bad_manifest", "the host's list does not describe a snapshot of this "
                                               "session")
        held = self.state()
        if (m["term"], m["seq"]) < (held.term, held.seq):
            raise ReplicaError("behind", f"the host offers term {m['term']} up to event {m['seq']}; this "
                                         f"copy holds term {held.term} up to {held.seq}")
        return seal, m, hashes

    # --- the blocks -----------------------------------------------------------------

    def _open_receiving(self, live: Path) -> int:
        """The receiving file, open for writing – once it is certain to be a
        file of our own and no other name for something else.

        BEFORE THE FIRST BYTE. `authority.receive` refuses the file this
        machine serves, but it is asked when every block is in place: through a
        link under this name, the blocks would by then have gone into the live
        session's file."""
        if self.receiving.is_symlink() or (self.receiving.exists() and Path(live).exists()
                                           and self.receiving.samefile(live)):
            raise ReplicaError("live_file", f"{self.receiving} is another file's name; remove it")
        fd = os.open(self.receiving, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        found = os.fstat(fd)
        if not stat.S_ISREG(found.st_mode) or found.st_nlink != 1:
            os.close(fd)
            raise ReplicaError("live_file", f"{self.receiving} is a file with another name too; remove it")
        return fd

    def _blocks(self, source: Source, seal: Seal, manifest: dict[str, Any], hashes: list[bytes],
                live: Path, on_time: Callable[[], None]) -> tuple[int, int]:
        """Fill the receiving file; (fetched, reused)."""
        size = manifest["size"]
        have = self.receiving.stat().st_size if self.receiving.exists() else 0
        room_for(self.directory, max(0, size - have))
        with os.fdopen(self._open_receiving(live), "r+b") as out:
            # WHAT AN EARLIER ROUND LEFT is believed block by block, never as a
            # whole: it may have been for another snapshot.
            missing = []
            for n, digest in enumerate(hashes):
                out.seek(n * BLOCK)
                if hashlib.sha256(out.read(BLOCK)).digest() != digest:
                    missing.append(n)
            reused = len(hashes) - len(missing)
            if missing and self.path.exists():
                still, held = [], {}
                for n, digest in enumerate(block_hashes(self.path)):
                    held.setdefault(digest, n)
                with open(self.path, "rb") as old:
                    for n in missing:
                        if (at := held.get(hashes[n])) is None:
                            still.append(n)
                            continue
                        old.seek(at * BLOCK)
                        out.seek(n * BLOCK)
                        out.write(old.read(BLOCK))
                reused += len(missing) - len(still)
                missing = still
            for i in range(0, len(missing), MAX_REQUEST):
                on_time()
                wanted = missing[i:i + MAX_REQUEST]
                got = source.blocks(manifest["id"], wanted)
                if len(got) != len(wanted):
                    raise ReplicaError("bad_block", "the host sent another number of blocks than asked")
                for n, sealed in zip(wanted, got):
                    block = seal.open(f"block {n}", sealed)
                    if hashlib.sha256(block).digest() != hashes[n]:
                        raise ReplicaError("bad_block", f"block {n} is not the one listed")
                    out.seek(n * BLOCK)
                    out.write(block)
            out.truncate(size)
            out.flush()
            os.fsync(out.fileno())
        return len(missing), reused

    def _install(self, manifest: dict[str, Any], hashes: list[bytes], live: Path) -> None:
        # READ BACK FROM THE DISK, whole, before anything opens it.
        if self.receiving.stat().st_size != manifest["size"] or block_hashes(self.receiving) != hashes:
            raise ReplicaError("bad_copy", "the copy on disk is not the snapshot listed")
        db = sqlite3.connect(self.receiving, isolation_level=None)
        try:
            try:
                found = db.execute("PRAGMA integrity_check(1)").fetchone()[0]
                if found != "ok":
                    raise ReplicaError("damaged", f"SQLite finds the copy damaged: {found[:120]}")
                # No transaction round it: it runs a script, which would end one.
                # Cut short, the file is still only the receiving one, and the
                # next round fetches again whatever block this had touched.
                authority.receive(db, live)
                # AND WHICH SNAPSHOT IT IS, in the one row a copy may write. It
                # goes with the state when the copy is adopted.
                db.execute("UPDATE authority SET reason=?", (json.dumps({
                    "snapshot": manifest["id"], "authority": manifest["authority"],
                    "taken_at": float(manifest["taken_at"])}),))
            except sqlite3.Error as exc:
                raise ReplicaError("damaged", f"the copy is not a session's file: {exc}") from None
            except authority.WrongState as exc:
                raise ReplicaError(exc.code, exc.detail) from None
        except BaseException:
            db.close()
            # It is not the snapshot any more, or never was one: start over.
            self.receiving.unlink(missing_ok=True)
            raise
        db.close()
        with open(self.receiving, "rb") as f:
            os.fsync(f.fileno())
        self._still_a_copy()
        os.replace(self.receiving, self.path)
        _sync(self.directory)

    # --- shared files ---------------------------------------------------------------

    def _files(self, source: Source, seal: Seal, manifest: dict[str, Any],
               on_time: Callable[[], None]) -> list[str]:
        """Fetch the files the session still keeps; those that are not here after."""
        private_folder(self.files)
        self._damaged: dict[str, tuple[str, str]] = {}
        listed, missing = {f["id"]: f for f in manifest["files"]}, []
        for kept in list(self.files.iterdir()):
            if kept.name.removesuffix(authority.RECEIVING) not in listed:
                kept.unlink()           # collected or expired on the host since
        for file_id, f in listed.items():
            path = self.files / file_id
            if path.exists() and path.stat().st_size == f["size"]:
                continue                # it was proved when it was put there
            if f["state"] != "present" or not self._file(source, seal, manifest["id"], f, path, on_time):
                missing.append(file_id)
        # THE NAMES as well as the bytes, before «none is missing» is said: the
        # host gives the session away on that word.
        _sync(self.files)
        return missing

    def _file(self, source: Source, seal: Seal, snapshot: str, f: dict[str, Any], path: Path,
              on_time: Callable[[], None]) -> bool:
        room_for(self.files, f["size"])
        making, digest = path.with_name(path.name + authority.RECEIVING), hashlib.sha256()
        making.unlink(missing_ok=True)      # never through whatever had this name
        fd = os.open(making, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as out:
            for part in range(max(1, -(-f["size"] // BLOCK))):
                on_time()
                try:
                    raw = seal.open(f"file {f['id']} {part}", source.file_part(snapshot, f["id"], part))
                except ReplicaError as exc:
                    if exc.code in ("file_gone", "file_not_allowed", "file_unreadable"):
                        if exc.code != "file_gone":
                            why = re.search(r"cannot be read here \(([^()\"]{1,80})\)", exc.detail)
                            self._damaged[f["id"]] = exc.code.removeprefix("file_"), why[1] if why else "no reason given"
                        making.unlink(missing_ok=True)
                        return False
                    raise
                digest.update(raw)
                out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        if making.stat().st_size != f["size"] or digest.hexdigest() != f["sha256"]:
            if making.stat().st_size == f["size"]:      # each part came sealed: they are the host's own bytes. Of another size it lists it as lost next time
                self._damaged[f["id"]] = WRONG_BYTES, ""
            making.unlink(missing_ok=True)
            return False
        os.replace(making, path)
        return True


# --- the hub at the other end ---------------------------------------------------------

#: The longest answer accepted to each question: a list of 4 GiB of blocks and
#: 10,000 files, sealed and in base64; and one request's blocks with their seals.
MAX_MANIFEST = 12 * 1024 * 1024
MAX_PIECES = MAX_REQUEST * (BLOCK + 64)

#: Seconds without a byte before an answer is given up. The list waits for a
#: snapshot, which took 1.6 s for half a gigabyte on a busy disk.
QUIET = 30.0


class HubSource:
    """`Source` over the hub's routes, bounded by `light_http` beneath the HTTP
    library: one answer's size, the bytes on the wire, and the round's own
    deadline while nothing arrives."""

    def __init__(self, profile: Any, deadline: float) -> None:
        self.profile, self.deadline = profile, deadline

    def _ask(self, call: Callable[..., Any], path: str, params: dict[str, Any], maximum: int) -> Any:
        from ..protocol import EXT_PREFIX
        from . import light_http
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise ReplicaError("too_slow", "the round's time is over; what arrived is kept")
        try:
            return call(self.profile, f"{EXT_PREFIX}/replica{path}", params=params, maximum=maximum,
                        timeout=QUIET, deadline=left)
        except light_http.LightError as exc:
            code = "unreachable"
            for known in ("not_the_standby", "private_rooms_not_replicated", "snapshot_moved", "file_gone", "file_not_allowed", "file_unreadable", "files_unreachable",
                          "rate_limited", "busy", "disk_full", "too_large"):
                if exc.status and f'"{known}"' in str(exc):
                    code = known
            raise ReplicaError(code, str(exc)[:400]) from None

    def manifest(self) -> dict[str, str]:
        from .light_http import get_json
        # `get_json` asks the host who it is before the token leaves; the rest
        # of the round is with the same host.
        return self._ask(get_json, "/manifest", {}, MAX_MANIFEST)

    def _pieces(self, raw: bytes, expected: int) -> list[bytes]:
        out, at = [], 0
        while at < len(raw):
            size = int.from_bytes(raw[at:at + 4], "big")
            piece = raw[at + 4:at + 4 + size]
            if len(raw) - at < 4 or not 0 < size <= BLOCK + 64 or len(piece) != size:
                raise ReplicaError("bad_block", "the hub's answer is not whole")
            out.append(piece)
            at += 4 + size
        if len(out) != expected:
            raise ReplicaError("bad_block", "the hub sent another number of pieces than asked")
        return out

    def blocks(self, snapshot: str, wanted: list[int]) -> list[bytes]:
        from .light_http import get_bytes
        raw = self._ask(get_bytes, "/blocks", {"snapshot": snapshot, "n": ",".join(map(str, wanted))},
                        MAX_PIECES)
        return self._pieces(raw, len(wanted))

    def file_part(self, snapshot: str, file_id: str, part: int) -> bytes:
        from .light_http import get_bytes
        raw = self._ask(get_bytes, "/file", {"snapshot": snapshot, "id": file_id, "part": part}, BLOCK + 64)
        return self._pieces(raw, 1)[0]

    def held(self, state: State) -> None:
        """Tell the host what is held now. Only for its status: a failure to
        say so takes nothing from the copy."""
        from .light_http import get_json
        try:
            self._ask(get_json, "/held", {"snapshot": state.snapshot, "missing": len(state.owed), "lost": len(set(state.missing) - set(state.owed))}, 4096)
        except ReplicaError:
            pass


class Keys:
    """This machine's two keys for one session, and the host's two, once seen:
    one of each seals the copy, the other signs as the session's host.

    THE HOST'S KEYS ARE KEPT THE FIRST TIME the hub says this machine is enrolled
    – over the connection this participant already trusts with its messages –
    and a different SIGNING key later is refused: a person compares the
    fingerprints (`collab.server.replica.fingerprint`). The sealing key may
    change – a host that lost its file makes another – if the signing key known
    here has signed the new one."""

    def __init__(self, directory: Path) -> None:
        self.path = Path(directory) / "key.json"

    def _read(self) -> dict[str, str]:
        try:
            doc = json.loads(self.path.read_text())
            return doc if isinstance(doc, dict) else {}
        except FileNotFoundError:
            return {}

    def _made(self) -> dict[str, str]:
        """The file, with whichever of this machine's keys it lacked."""
        doc = self._read()
        if not doc.get("private") or not doc.get("signing_private"):
            from ..server.replica import new_key
            if not doc.get("private"):
                doc["private"], doc["public"] = new_key()
            if not doc.get("signing_private"):
                doc["signing_private"], doc["signing"] = succession.new_signing_key()
            succession.write_private(self.path, doc)
        return doc

    def mine(self) -> tuple[str, str]:
        doc = self._made()
        return doc["private"], doc["public"]

    def signing(self) -> tuple[str, str]:
        """The key this machine would sign as the session's host with. It is
        approved with the other one, long before anything needs it: a handoff
        then has no key left to exchange."""
        doc = self._made()
        return doc["signing_private"], doc["signing"]

    def host_fingerprint(self) -> str:
        """Of the host's keys as this machine keeps them; "" before the first round."""
        from ..server.replica import fingerprint
        doc = self._read()
        return fingerprint(doc["host"], doc["host_signing"]) if doc.get("host") else ""

    def host_signing(self) -> str:
        return self._read().get("host_signing") or ""

    def forget_host(self) -> None:
        """This machine hosts the session itself now. A host it is enrolled with
        later is another one, with keys of its own."""
        doc = self._read()
        if doc.pop("host", None) or doc.pop("host_signing", None):
            doc.pop("host_signing", None)
            succession.write_private(self.path, doc)

    def hosts(self, said: Any, signing: Any, signature: Any = "", session: str = "", *, proved: str = "") -> str:
        """The host's sealing key, once it is shown to be the known host's.

        `proved` is the signing key of the session's host as this MEMBER knows it
        (`host_term`), which moves only along a chain of grants. A machine that
        was the standby of the host before still had that one's keys here, and
        refused the new host for good, with no command to clear it (review
        R9-8). Another key under the same host is refused as before.

        A SEALING KEY THAT IS NEW HERE IS SIGNED, by the host it is said to be of,
        the first time and after a change of host as much as after a loss: what
        comes sealed with it is a whole session (review R9d-3)."""
        doc = self._read()
        known = (doc["host"], doc.get("host_signing")) if doc.get("host") else None
        if succession.key_bytes(said) is None or succession.key_bytes(signing) is None:
            raise ReplicaError("not_the_standby", "the hub does not count this machine as its standby")
        if known == (said, signing):
            return said
        # Known before: the same host, or one that proved it has the session now.
        if (known and signing not in (known[1], proved)) or not succession.signed_by(
                signing, "sealing", {"session": session, "key": said}, signature):
            raise ReplicaError("host_key_changed", "the host answers with another key than the one this "
                                                   "machine knows; compare the fingerprints with its owner")
        succession.write_private(self.path, {**doc, "host": said, "host_signing": signing})
        return said


#: What a copy kept up in the background may cost the HOST's disk, on average.
#: A round's snapshot is the session's whole file written again, whatever
#: changed: measured unchanged, 11 MB, 109 MB and 543 MB written for files of
#: those sizes (0.02, 0.16 and 0.74 s of the host's CPU). Every minute, the
#: largest would be 780 GB a day. At 256 KiB/s it is at most 23 GB a day for a
#: file of any size: a busy 100 MB session is copied every 7 minutes, one of
#: 543 MB every 35. A handoff brings the last round itself, so nothing waits
#: on this one.
DISK_RATE = 256 * 1024

#: Never closer together than this, however small the file.
LEAST_GAP = 60.0

#: A copy with every event is taken again after this long all the same: some
#: rows change without an event – a name, a token's last use, a waiting
#: approval – and only a new snapshot has them.
REFRESH = 6 * 3600.0


def _state_of(path: Path) -> str:
    """What a session's file says it is; "" for one that says nothing readable:
    a copy like that is there to be replaced."""
    from ..server.host_role import Busy, Unreadable, file_state
    try:
        return str(file_state(path).get("state") or "")
    except Busy as exc:
        raise ReplicaError("busy", str(exc)) from None
    except Unreadable:
        return ""


def hosts_here(home: Path) -> bool:
    """Whether this machine holds the session itself – handed to it, or on the way
    to be. What it was a copy of is then a former host, with nothing to copy."""
    if (home / "standby" / "grant.json").exists():
        return True
    if not (home / "hub.db").exists():
        return False
    from ..server.host_role import Unreadable, file_state
    try:
        return file_state(home / "hub.db").get("state") in (authority.ACTIVE, authority.FROZEN)
    except Unreadable:
        return True                 # not known to be free: nothing is started or copied


def _status(profile: Any, seconds: float) -> dict[str, Any]:
    from .light_http import LightError, get_json
    from ..protocol import EXT_PREFIX
    try:
        said = get_json(profile, f"{EXT_PREFIX}/replica", maximum=64 * 1024, deadline=min(seconds, 30.0))
    except LightError as exc:
        raise ReplicaError("unreachable", str(exc)[:400]) from None
    return said if isinstance(said, dict) else {}


def keep_up_apart(profile: Any) -> Any:
    """`keep_up` as a listener calls it: the question here, and the round, if one is due, in a process that ends with it. Made here it left 12 MiB in the
    listener for good (`collab.standby_round`)."""
    from ..standby_round import apart
    return keep_up(profile, made=apart)


def keep_up(profile: Any, *, seconds: float = 600.0, now: Callable[[], float] = time.time, made: Callable[..., Any] | None = None) -> Any:
    """One round if one is due; None, cheaply, if not. `made`: by what, `one_round` where nothing is said.

    Safe to call every minute: this machine never having offered costs one
    `stat`; too soon after the last round, one small file read; nothing new on
    the host, one status read. Only then is a snapshot asked for. A person's
    `collab standby sync` is `one_round`, which waits for none of this."""
    directory = Path(profile.dir) / "standby"
    if not (directory / "key.json").exists():
        return None
    from .. import standby_main
    handed = (directory / "grant.json").exists()
    if handed or ((directory / standby_main.CHOSEN).exists() and not hosts_here(directory.parent)):
        # THE WAITING PROCESS RUNS while its owner wants the address served, and
        # until a session it was handed is. It is the only thing that asks for
        # a grant. After a reboot nothing started it: the host had let go, the
        # listener was up, and the session waited for a person (review R9-3).
        standby_main.keep_running(profile, now())
    if handed or hosts_here(directory.parent):
        return None
    copy = Replica(directory, profile.session_id)
    state, age = copy.state(), None
    if state.snapshot:
        # A clock put back must not stop the copying until it catches up.
        age = now() - state.received_at if now() >= state.received_at else REFRESH
        if age < max(LEAST_GAP, copy.path.stat().st_size / DISK_RATE):
            return None
    found = _status(profile, seconds).get("standby")
    if not isinstance(found, dict) or found.get("participant") != profile.participant_id:
        # No longer the standby: no address to hold open, now or after a restart.
        standby_main.forget_choice(directory)
        standby_main.stop(directory)
        return None
    if found.get("state") in ("excluded", "removed"):
        return None
    if age is not None and found.get("behind") == 0 and age < REFRESH:
        return None
    return (made or one_round)(profile, seconds=seconds)


def one_round(profile: Any, *, seconds: float = 600.0, locked: bool = False) -> Round:
    """Bring this machine's copy of the profile's session up to date."""
    deadline = time.monotonic() + seconds
    directory = Path(profile.dir) / "standby"
    keys = Keys(directory)
    private, _ = keys.mine()
    status = _status(profile, seconds)
    from . import host_term
    host = keys.hosts(status.get("host_key"), status.get("host_signing_key"), status.get("host_key_signature"),
                      profile.session_id, proved=host_term.known(profile.dir).key)
    source = HubSource(profile, deadline)
    done = Replica(directory, profile.session_id).round(
        source, private=private, host_public=host, live=Path(profile.dir) / "hub.db", deadline=deadline,
        locked=locked)
    source.held(done.state)
    return done


def _sync(path: Path) -> None:
    """A file's bytes, or a directory's names, on the disk and not on its way."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _plain(name: Any) -> bool:
    """A file id that is one name in one directory, and nothing else."""
    return type(name) is str and 0 < len(name) <= 128 and name.replace("_", "").replace("-", "").isalnum()


__all__ = ["HubSource", "Keys", "NAME", "Replica", "Round", "Source", "State", "hosts_here", "keep_up", "one_round"]
