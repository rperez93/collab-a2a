"""The host's side of a standby copy: a consistent snapshot, cut into blocks (H6.2).

A planned handoff (plan 4.11; docs/proxy-hosting.md) needs a second machine to
hold the session as it was at the last acknowledged write. This module makes
that copy available; `client/standby.py` receives it; moving the authority to
it is H6.3's and nothing here does.

A FILE, NEVER ROWS. A copy that is not `active` refuses every ordinary write
(`server/authority.py`), and events alone do not rebuild the tables. So what
travels is the database file itself, in blocks of `BLOCK` bytes named by their
SHA-256. One round: the host takes a snapshot, lists its blocks, and the
standby asks for those it lacks. The next round moves only what changed.

THE SNAPSHOT is SQLite's own backup, read through a connection of its own. The
store has one connection behind one lock, and a backup through it would hold
up live delivery. Measured 2026-12-21 on a file of 543 MB: 1.1 s for the
snapshot and 0.3 s to hash it, with live writes at a median of 2.4 ms during it
against 2.0 before (one waited 0.6 s, for the disk); a thousand new messages
change about thirty blocks, 2 MB.

THE LAST ROUND RUNS ON A FROZEN FILE, which is the point of it: no write is
acknowledged after the freeze, so that round holds every acknowledged one.
Hence nothing here writes to the session's database – a table of ours in it
would be fenced exactly when it is needed. What a snapshot says of itself (its
term, its last event, its files) is read from the SNAPSHOT.

WHO CAN READ IT AND WHO CAN HAVE SENT IT. A tunnel's provider sees the bytes,
so a round is sealed (`Seal`): the key comes from the two machines' long-term
keys, each pinned by the other at enrolment, and one made for the round. The
standby's key alone would keep the blocks secret and prove nothing of who sent
them – anybody can encrypt to a public key.

WHAT IS IN IT, for the page that asks for consent: the whole file. Private
rooms, direct messages, requests being refined, and approvals waiting – with a
receiver's command line and working directory – until they are used or expire.
What was deleted from the file is not in the copy (`clear_free_pages`).
Participants' tokens and invites are in it as hashes only. The host's own token
and its tunnel's credentials are not in the file at all.
"""

from __future__ import annotations

import base64
import errno
import hashlib
import json
import os
import shutil
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote

from ..private_dirs import private_db, private_folder

#: Bytes of one block. Sixteen of SQLite's pages: small enough that a message
#: moves a few of them, large enough that a big session's list stays short.
BLOCK = 64 * 1024

#: Blocks one snapshot may have: 4 GiB of database, whose list is 2.8 MB. A
#: session of 700 bytes a message reaches it after about five million.
MAX_BLOCKS = 65_536

#: Blocks one request may ask for: 4 MiB, the most of the session either side
#: holds in memory at once.
MAX_REQUEST = 64

#: Shared files one snapshot may list.
MAX_FILES = 10_000

#: Free disk left over on either side after the copy is written.
SPARE_BYTES = 64 * 1024 * 1024

VERSION = 1


class ReplicaError(Exception):
    """Why a round did not happen: `code` is stable, `detail` is for a person."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code, self.detail = code, detail


# --- sealing ------------------------------------------------------------------------

def new_key() -> tuple[str, str]:
    """(private, public) of one machine's long-term key, as text."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    key = X25519PrivateKey.generate()
    return _b64(key.private_bytes_raw()), _b64(key.public_key().public_bytes_raw())


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def fingerprint(public: str, signing: str) -> str:
    """What two people read to each other: the digest of a machine's TWO public
    keys, in groups. One seals its copies, the other would sign as the session's
    host (`collab.succession`); compared apart, the second would be forgotten."""
    digest = hashlib.sha256(base64.b64decode(public) + base64.b64decode(signing)).hexdigest()[:32]
    return " ".join(digest[i:i + 4] for i in range(0, 32, 4))


#: The errors that are THE HUB'S OWN LACK, by the system's numbers: the same file is read a moment later. EVERY OTHER is the file's. The list was the other way
#: round for a day: an error that it did not name (ESTALE, a network disk) ended every round with «busy», for good, with the good files behind it.
OF_THE_HUB = frozenset((errno.EMFILE, errno.ENFILE, errno.ENOMEM, errno.EINTR, errno.EAGAIN))

#: What is wrong with a file at the host: its bytes; that the hub may not read it, which says nothing of its bytes; or that it cannot be read.
WRONG_BYTES, NOT_ALLOWED, UNREADABLE = "wrong_bytes", "not_allowed", "unreadable"


def enter(files: Path) -> None:
    """That the folder of shared files can be entered, or why not; asked only where files are on record. NOT THERE AT ALL is its trouble too, as with an outer
    disk that is away: a file that is not there is lost, and a folder that is not there says nothing of its files. ONE TROUBLE AND NOT MANY: each file in it counted as «no longer there», and a handoff went
    through, with 0 and not a word, and left every file behind that the standby did not have (2026-12-29; 2.5.1 as well)."""
    try:
        os.stat(f"{files}/.")                   # not `files / "."`: pathlib takes the dot away, and the folder itself can be asked from outside
    except FileNotFoundError:
        raise ReplicaError("files_unreachable", "the host's folder of shared files is not there – is its disk?") from None
    except OSError as exc:
        if exc.errno in OF_THE_HUB:
            raise ReplicaError("busy", f"this host cannot read its files just now ({exc.strerror})") from None
        raise ReplicaError("files_unreachable", f"the host cannot get into its folder of shared files ({exc.strerror})") from None


class Seal:
    """One round's sealed boxes, between two machines that know each other.

    The key is drawn from two agreements: the long-term keys with each other,
    which only these two machines can compute, and a key made for this round
    with the standby's, so that no two rounds share one. Every box is bound to
    its place (`label`), to the session and to the round, so a block cannot be
    passed off as another, nor one round's as the next's."""

    def __init__(self, *, session_id: str, round_public: str, agreements: Iterable[bytes]) -> None:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        self.round_public = round_public
        self._context = f"collab replica {VERSION}\0{session_id}\0{round_public}".encode()
        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=self._context).derive(
            b"".join(agreements))
        self._box = ChaCha20Poly1305(key)

    @classmethod
    def sending(cls, session_id: str, host_private: str, standby_public: str) -> "Seal":
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
        mine = X25519PrivateKey.from_private_bytes(base64.b64decode(host_private))
        theirs = X25519PublicKey.from_public_bytes(base64.b64decode(standby_public))
        once = X25519PrivateKey.generate()
        return cls(session_id=session_id, round_public=_b64(once.public_key().public_bytes_raw()),
                   agreements=(mine.exchange(theirs), once.exchange(theirs)))

    @classmethod
    def receiving(cls, session_id: str, standby_private: str, host_public: str,
                  round_public: str) -> "Seal":
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
        mine = X25519PrivateKey.from_private_bytes(base64.b64decode(standby_private))
        host = X25519PublicKey.from_public_bytes(base64.b64decode(host_public))
        once = X25519PublicKey.from_public_bytes(base64.b64decode(round_public, validate=True))
        return cls(session_id=session_id, round_public=round_public,
                   agreements=(mine.exchange(host), mine.exchange(once)))

    def _nonce(self, label: str) -> bytes:
        # One key a round and one content a label, so a nonce never covers two.
        return hashlib.sha256(label.encode()).digest()[:12]

    def close(self, label: str, plain: bytes) -> bytes:
        return self._box.encrypt(self._nonce(label), plain, self._context + b"\0" + label.encode())

    def open(self, label: str, sealed: bytes) -> bytes:
        from cryptography.exceptions import InvalidTag
        try:
            return self._box.decrypt(self._nonce(label), sealed, self._context + b"\0" + label.encode())
        except InvalidTag:
            raise ReplicaError("not_from_the_host", f"{label} was not sealed by the enrolled host for "
                                                    "this machine") from None


# --- the snapshot ---------------------------------------------------------------------

def block_hashes(path: Path) -> list[bytes]:
    out = []
    with open(path, "rb") as f:
        while block := f.read(BLOCK):
            out.append(hashlib.sha256(block).digest())
    return out


def identity(hashes: Iterable[bytes]) -> str:
    """What names a whole snapshot: the digest of its blocks' digests."""
    return hashlib.sha256(b"".join(hashes)).hexdigest()


def room_for(directory: Path, size: int) -> None:
    free = shutil.disk_usage(directory).free
    if free < size + SPARE_BYTES:
        raise ReplicaError("disk_full", f"a copy of {size} bytes needs that much free and "
                                        f"{SPARE_BYTES} to spare; {free} are free")


def uri(path: Path, **asked: Any) -> str:
    """A path for SQLite's `file:` form. QUOTED: in a folder called «C#proj» the
    rest of the path was a fragment, and no copy could be taken (review R10H-4)."""
    return f"file:{quote(str(path))}?" + "&".join(f"{k}={v}" for k, v in asked.items())


def clear_free_pages(path: Path) -> int:
    """Overwrite with zeros every page the file no longer uses; how many.

    THE COPY MUST NOT HOLD WHAT THE SESSION DELETED. Deleting a long value – the
    command line of an approval that was used – gives its pages back to the file
    and leaves their bytes, `secure_delete=FAST` included, and SQLite's backup
    copies them: 1,121 pieces of one were found on a standby, whose owner had
    been approved for what the session holds (review R10H-5).

    IN PLACE, and not `VACUUM`: that writes every page anew somewhere else, and
    a standby fetches what moved. The list of free pages is SQLite's own
    (fileformat2, 1.5): a chain of trunk pages, each naming leaf pages whose
    content means nothing. Only on a file nobody has open."""
    cleared = 0
    with open(path, "r+b") as f:
        head = f.read(100)
        size = int.from_bytes(head[16:18], "big")
        size = 65536 if size == 1 else size
        trunk, left = int.from_bytes(head[32:36], "big"), int.from_bytes(head[36:40], "big")
        pages = path.stat().st_size // size
        while trunk and left > 0:
            if not 1 < trunk <= pages:
                raise ReplicaError("damaged", "the session's file lists a free page it does not have")
            f.seek((trunk - 1) * size)
            page = f.read(size)
            count = int.from_bytes(page[4:8], "big")
            if count > size // 4 - 2:
                raise ReplicaError("damaged", "the session's file lists more free pages than a page can")
            for n in range(count):
                leaf = int.from_bytes(page[8 + 4 * n:12 + 4 * n], "big")
                if not 1 < leaf <= pages:
                    raise ReplicaError("damaged", "the session's file lists a free page it does not have")
                f.seek((leaf - 1) * size)
                f.write(bytes(size))
            used = 8 + 4 * count
            f.seek((trunk - 1) * size + used)
            f.write(bytes(size - used))
            cleared, left = cleared + count + 1, left - count - 1
            trunk = int.from_bytes(page[:4], "big")
    return cleared


class Snapshot:
    """One consistent copy on the host's disk, being handed to one standby."""

    def __init__(self, path: Path, files: Path, manifest: dict[str, Any], seal: Seal) -> None:
        self.files, self.manifest, self.seal, self.id = files, manifest, seal, manifest["id"]
        # HELD OPEN, not opened again by its name: the next round puts another
        # snapshot under that name, and this one's key would then have sealed
        # two contents for one block – which undoes the sealing of both.
        self._fd = os.open(path, os.O_RDONLY)
        # A read and the close exclude each other: a number closed under a read
        # may already be another file's, whose bytes would then be sent.
        self._reading = threading.Lock()
        self._sizes = {f["id"]: f["size"] for f in manifest["files"] if f["state"] == "present"}
        #: The files that are damaged HERE: they went out whole and are not what is on record, or cannot be read. No round brings those.
        #: By id, what it is and why, in the system's words.
        self.damaged: dict[str, tuple[str, str]] = {}
        self._digests = {f["id"]: f["sha256"] for f in manifest["files"]}
        self._sending, self._sent = threading.Lock(), ("", 0, hashlib.sha256())

    def close(self) -> None:
        with self._reading:
            fd, self._fd = self._fd, -1
            if fd >= 0:
                os.close(fd)

    def __del__(self) -> None:
        if hasattr(self, "_reading"):
            self.close()

    def _block(self, n: int) -> bytes:
        with self._reading:
            if self._fd < 0:
                raise ReplicaError("snapshot_moved", "that snapshot is no longer served")
            return os.pread(self._fd, BLOCK, n * BLOCK)

    def sealed_manifest(self) -> dict[str, str]:
        raw = json.dumps(self.manifest, separators=(",", ":")).encode()
        return {"round": self.seal.round_public, "manifest": _b64(self.seal.close("manifest", raw))}

    def blocks(self, wanted: list[int]) -> list[bytes]:
        """The blocks asked for, each sealed, in the order asked."""
        total = self.manifest["blocks"]
        if not 0 < len(wanted) <= MAX_REQUEST or any(
                type(n) is not int or not 0 <= n < total for n in wanted):
            raise ReplicaError("bad_request", f"ask for 1 to {MAX_REQUEST} blocks of the {total} there are")
        return [self.seal.close(f"block {n}", self._block(n)) for n in wanted]

    def file_part(self, file_id: str, part: int) -> bytes:
        """One block-sized part of a shared file, sealed."""
        size = self._sizes.get(file_id)
        if size is None or type(part) is not int or not 0 <= part * BLOCK < max(size, 1):
            raise ReplicaError("bad_request", "no such part of a file in this snapshot")
        try:
            with open(self.files / file_id, "rb") as f:
                f.seek(part * BLOCK)
                raw = f.read(BLOCK)
        except FileNotFoundError:
            enter(self.files)
            # Collected or expired since the snapshot: the next one says so.
            raise ReplicaError("file_gone", f"{file_id} is no longer kept") from None
        except OSError as exc:
            enter(self.files)
            if exc.errno in OF_THE_HUB:
                raise ReplicaError("busy", f"this host cannot read its files just now ({exc.strerror})") from None
            # A BAD SECTOR: the size is there, so each list has it as present, and it was «no longer kept» here. A handoff stood frozen for its whole
            # limit, `sync` said «run it again» for ever, and nobody was told which file.
            why = exc.strerror or "no reason given"
            said = f"{file_id} cannot be read here ({why})"
            allowed = exc.errno not in (errno.EACCES, errno.EPERM)
            with self._sending:
                self.damaged[file_id] = UNREADABLE if allowed else NOT_ALLOWED, why
            raise (ReplicaError("file_unreadable", said) if allowed else ReplicaError("file_not_allowed", said)) from None
        self._weigh(file_id, part, raw, size)
        return self.seal.close(f"file {file_id} {part}", raw)


    def _weigh(self, file_id: str, part: int, raw: bytes, size: int) -> None:
        """TAKEN AS IT IS SENT, and so a standby that says «I lack one» makes this host read nothing: its word has a number and no names, and a hundred
        gigabytes may be kept here. What it lacks it has just asked for, one part after the other. Asked in another order, nothing is known of it.
        Of another size than on record it is not «damaged»: the next list has it as lost."""
        with self._sending:
            of, following, digest = self._sent if part else (file_id, 0, hashlib.sha256())
            if of != file_id or part != following:
                return
            digest.update(raw)
            self._sent = (file_id, part + 1, digest)
            if part * BLOCK + len(raw) == size and digest.hexdigest() != self._digests[file_id]:
                self.damaged[file_id] = WRONG_BYTES, ""


def named(files: list[str]) -> str:
    return ", ".join(files[:5]) + (f" and {len(files) - 5} more" if len(files) > 5 else "")


def left_behind(count: int, all_of: int) -> str:
    """What the host's person reads before they say yes, of the files that will not be at the new host; "" for none. `all_of`: how many are on record, where the
    host has not one of them (`Enrolment.holds`)."""
    if not count:
        return ""
    it = "it" if count == 1 else "them"
    # AN EMPTY MOUNT in the disk's place looks just so.
    every = f"all {all_of} shared files of this session are gone from this host at once: is its disk where it should be? " if all_of > 1 else ""
    return (f"{every}{count} shared file{'' if count == 1 else 's'} will not be there: this host no longer has {it}, or not whole, and the standby's copy has {it} not "
            f"either, as of its last sync. If nobody took {it} away, do not hand over yet: look at the folder `files` in this session's directory. "
            f"`collab standby sync` on the standby's machine names {it}")


def gone_since(count: int) -> str:
    one = count == 1
    it = "it" if one else "them"
    return (f"since the standby's last sync {count} more shared file{' is' if one else 's are'} gone from this host, or not whole, and nobody had said yes to leaving {it} "
            f"behind. If nobody took {it} away, look at the folder `files` in this session's directory; then `collab standby sync` on the standby's machine, "
            f"which names {it}, and the handoff again")


def damage(files: dict[str, Any], then: str = "`collab standby sync` again", where: str = "there") -> str:
    """What is said of files that are damaged at the host or cannot be read there (`Snapshot.damaged`), and THE WAY OUT, by id: a handoff is refused while it keeps
    such a file, and that refusal said only «run `collab standby sync` again», which said the same. AND THE LAST STEP: the host goes by what the
    standby told it last, and a file taken out is no event that a listener would make a round for.

    A FILE THAT THE HUB MAY NOT READ IS NOT TO BE REMOVED for it: after a restore by another user it is whole, and `collab file rm` deletes it."""
    said = []
    for kind, what in ((NOT_ALLOWED, "the host may not read {}"), (WRONG_BYTES, "the host's own copy of {} is damaged"), (UNREADABLE, "the host cannot read {}")):
        some = sorted(one for one, (k, _) in files.items() if k == kind)
        if not some:
            continue
        one = len(some) == 1
        it, they = ("it", "It is") if one else ("them", "They are")
        words = f"{what.format('a shared file' if one else f'{len(some)} shared files')}: {named([f'{f} ({files[f][1]})' if files[f][1] else f for f in some])}. "
        words += f"{they} not in the standby's copy, and no handoff is possible while the host keeps {it}"
        remove = f"`collab file rm {some[0] if one else 'ID'}`"
        if kind == NOT_ALLOWED:
            words += (f" so. {'It' if one else 'They'} may well be whole: the host's owner makes {it} readable for the user that the hub runs as (`files/{some[0] if one else 'ID'}` "
                      f"in the session's directory {where}); then {then}. Only if that does not help: {remove} deletes {it}, and whoever has {it} shares {it} again")
        else:
            words += f" – whoever shared {it if one else 'one'}, or the host's owner, runs {remove}, and shares {it} again; then {then}"
        said.append(words)
    return ". And ".join(said)


class Host:
    """Takes snapshots for one standby, one at a time, into a directory that
    is not the database's and is readable by this user alone."""

    def __init__(self, directory: Path, database: Path, files: Path, session_id: str) -> None:
        self.directory, self.database, self.files = Path(directory), Path(database), Path(files)
        self.session_id = session_id
        self._busy = threading.Lock()

    def take(self, host_private: str, standby_public: str) -> Snapshot:
        if not self._busy.acquire(blocking=False):
            raise ReplicaError("busy", "a snapshot is already being taken")
        try:
            private_folder(self.directory)
            os.chmod(self.directory, 0o700)
            size = self.database.stat().st_size + (
                wal.stat().st_size if (wal := self.database.with_name(self.database.name + "-wal")).exists()
                else 0)
            if size > MAX_BLOCKS * BLOCK:
                raise ReplicaError("too_large", f"a session over {MAX_BLOCKS * BLOCK} bytes is not copied")
            target, making = self.directory / "snapshot.db", self.directory / "snapshot.making"
            making.unlink(missing_ok=True)
            room_for(self.directory, size)
            try:
                self._copy(making)
                clear_free_pages(making)
                read = self._read(making)
            except sqlite3.Error as exc:
                raise ReplicaError("no_snapshot", f"no copy of the session's file could be taken: {exc}") from None
            hashes = block_hashes(making)
            manifest = {**read, "v": VERSION, "session": self.session_id,
                        "id": identity(hashes), "size": making.stat().st_size, "block": BLOCK,
                        "blocks": len(hashes), "hashes": _b64(b"".join(hashes)), "taken_at": time.time()}
            os.replace(making, target)
            return Snapshot(target, self.files, manifest,
                            Seal.sending(self.session_id, host_private, standby_public))
        finally:
            self._busy.release()

    def _copy(self, making: Path) -> None:
        os.close(os.open(making, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        source = sqlite3.connect(uri(self.database, mode="ro"), uri=True, timeout=10)
        copy = sqlite3.connect(private_db(making), isolation_level=None)
        try:
            # NOTHING WAITS FOR THE DISK HERE. This copy is read back at once and
            # made again after a crash; it is the standby's that must be on its
            # disk. A sync in this half is part of the time a session is frozen.
            copy.execute("PRAGMA synchronous=OFF")
            source.backup(copy, pages=-1)
            # ONE FILE, whatever the journal of the original: a copy that kept
            # its WAL mode would need its -wal beside it to be the session.
            copy.execute("PRAGMA journal_mode=DELETE")
        finally:
            copy.close()
            source.close()

    def _read(self, making: Path) -> dict[str, Any]:
        """What the copy says of itself, read from the copy."""
        db = sqlite3.connect(uri(making, mode="ro", immutable=1), uri=True)
        db.row_factory = sqlite3.Row
        try:
            row = db.execute("SELECT term, state FROM authority").fetchone()
            seq = db.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone()
            listed = db.execute("SELECT id, size, sha256 FROM files WHERE state='available'"
                                " ORDER BY id LIMIT ?", (MAX_FILES + 1,)).fetchall()
        finally:
            db.close()
        if len(listed) > MAX_FILES:
            raise ReplicaError("too_many_files", f"more than {MAX_FILES} shared files are kept")
        if listed:
            enter(self.files)
        return {"term": int(row["term"]), "authority": row["state"], "seq": int(seq[0]) if seq else 0,
                "files": [{"id": f["id"], "size": int(f["size"]), "sha256": f["sha256"],
                           "state": "present" if self._kept(f["id"], int(f["size"])) else "missing"}
                          for f in listed]}

    def _kept(self, file_id: str, size: int) -> bool:
        try:
            return (self.files / file_id).stat().st_size == size
        except FileNotFoundError:
            return False
        except OSError:
            return True                         # not lost: the read of it says what is wrong


__all__ = ["BLOCK", "Host", "MAX_BLOCKS", "MAX_FILES", "MAX_REQUEST", "ReplicaError", "SPARE_BYTES",
           "Seal", "Snapshot", "VERSION", "block_hashes", "clear_free_pages", "fingerprint", "identity", "new_key",
           "room_for"]
