"""Which host a session belongs to, proved with keys (H6.3, H6.4).

A session's host has a SIGNING KEY. It is kept in a file beside the database
and never in it: the database is copied whole to a standby, and a copy that
carried the key could speak as the host it was copied from. For the same
reason nothing here is proved by what the database does hold – a standby has
every member's token hash.

Ed25519 from `cryptography`, which collab already depends on. Imported where it
is used: the dashboard reads this module's callers and must not pay for it.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
from pathlib import Path
from typing import Any

#: The host's own key, in the session's directory.
FILE = "host-signing.json"


def encode(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def key_bytes(text: Any) -> bytes | None:
    """The 32 bytes of a public key said by somebody else, or None."""
    try:
        if type(text) is str and len(text) == 44:
            raw = base64.b64decode(text, validate=True)
            # One spelling a key: the last character has bits nobody reads, and
            # keys are compared as text.
            return raw if len(raw) == 32 and encode(raw) == text else None
    except ValueError:
        pass
    return None


def new_signing_key() -> tuple[str, str]:
    """(private, public), as text."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    key = Ed25519PrivateKey.generate()
    return encode(key.private_bytes_raw()), encode(key.public_key().public_bytes_raw())


def write_private(path: Path, doc: dict[str, Any]) -> None:
    """`doc` at `path`, whole or not at all, and readable by this user alone
    from its first byte."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".writing")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(doc, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    # The NAME too, where a directory can be synced: a key that members have
    # pinned and a power cut then took away is one they never accept again.
    with contextlib.suppress(OSError):
        where = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(where)
        finally:
            os.close(where)


def host_key(directory: Path | str) -> tuple[str, str]:
    """(private, public) of the session kept in `directory`, made the first time.

    A file that is there and cannot be read is an error, never a new key:
    members have pinned the old one."""
    path = Path(directory) / FILE
    try:
        doc = json.loads(path.read_text())
        private, public = doc["private"], doc["public"]
        if key_bytes(private) and key_bytes(public):
            return private, public
        raise ValueError("not a key")
    except FileNotFoundError:
        private, public = new_signing_key()
        write_private(path, {"private": private, "public": public})
        return private, public
    except (KeyError, TypeError, ValueError) as exc:
        raise OSError(f"{path} does not hold this session's signing key ({exc})") from None


__all__ = ["FILE", "encode", "host_key", "key_bytes", "new_signing_key", "write_private"]
