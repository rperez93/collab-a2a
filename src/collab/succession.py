"""Which host a session belongs to, proved with keys (H6.3, H6.4).

A session's host has a SIGNING KEY. It is kept in a file beside the database
and never in it: the database is copied whole to a standby, and a copy that
carried the key could speak as the host it was copied from. For the same
reason nothing here is proved by what the database does hold – a standby has
every member's token hash.

HOW A MEMBER KNOWS THE HOST (`Term`, `client/host_term.py`). It keeps one term
and the signing key of the host that served it. Then:

* FIRST CONTACT, with nothing kept: the hub shows it knows this member's token
  – by an HMAC over a fresh nonce, the session, the term and its signing key,
  keyed with the token's hash – and the member keeps that term and key. This
  stops a stranger that only knows the session's public id. It does not stop
  somebody holding a COPY of the session, who has the hashes too; that is why
  it is used once, and never to replace a key already kept.
* EVERY LATER TERM: only by a chain of grants (`follow`), each signed with the
  key of the host before and naming the key of the one after, and the last key
  signing the member's own nonce. A chain alone is public and proves nothing
  of who presents it.

A term that is only CLAIMED moves nothing. It used to be kept once a host had
accepted the token, which any program can pretend to: one that said term
2,000,000,000 shut the member out of its own session for good (R7C-16).

What this does not stop is a relay that passes the question on to the real hub
and its answer back; keeping one out is TLS's work – at an address the member
already has for this session. AT ONE IT HAS NOT, somebody's link say, TLS only
proves whose address that is. So a host also signs WHERE it is published
(`answer`'s `at`), from what it knows itself and never from the request, and a
member's token goes to a new address only if that address is among them
(`Question.addresses`, `client/onboard.py`). A relay's own is not, and to change
one it would need the host's key.

Signing is `cryptography`'s, which collab already depends on: imported where it is
used, by a host and a standby. CHECKING is `ed25519_check`'s, without that library:
every listener does it ten times a minute once its session has moved.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any, Iterable

from .private_dirs import private_folder

#: The host's own key, in the session's directory.
FILE = "host-signing.json"

#: Grants one answer may carry: a session handed over 64 times. A member further
#: behind than that joins again with a fresh link.
MAX_LINKS = 64

_NONCE = re.compile(r"[0-9a-f]{32}")

#: Two first requests at once would otherwise each make a key and answer with
#: it, and one member would keep the key that was then overwritten.
_making = threading.Lock()


class Term(int):
    """A term, with the signing key of the host that proved it."""

    key: str = ""
    #: Where it is kept, and why that could not be read (`client/host_term.known`): then nobody can be held to the key in it.
    file: str = ""
    unread: str = ""
    #: Is the certificate of its entrance on the network kept too (`routes.pinned`)? Then no plain address of the network is spoken to at all.
    pinned: bool = False
    #: Has it to be shown whatever the address?
    demanded: bool = False

    def __new__(cls, term: int, key: str = "") -> "Term":
        made = super().__new__(cls, term)
        made.key = key
        return made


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


def _message(what: str, doc: dict[str, Any]) -> bytes:
    # WHAT it is comes first, so that a signature given for one purpose is
    # never one for another.
    return f"collab succession 1\0{what}\0".encode() + json.dumps(
        doc, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()


def sign(private: str, what: str, doc: dict[str, Any]) -> str:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    return encode(Ed25519PrivateKey.from_private_bytes(base64.b64decode(private)).sign(_message(what, doc)))


def signed_by(public: Any, what: str, doc: dict[str, Any], signature: Any) -> bool:
    raw = key_bytes(public)
    if raw is None or type(signature) is not str or len(signature) != 88:
        return False
    from .ed25519_check import verified
    try:
        return verified(raw, base64.b64decode(signature, validate=True), _message(what, doc))
    except (ValueError, TypeError, RecursionError):
        return False


def nonce_in(query: bytes) -> str:
    """The nonce of a raw query string, or ""."""
    found = re.search(rb"(?:^|&)nonce=([0-9a-f]{32})(?:&|$)", query[:4096])
    return found.group(1).decode() if found else ""


# --- what the host answers --------------------------------------------------------

def who(token_hash: str) -> str:
    """How a member says, in public, whose first contact this is: a digest that
    leads back to neither the token nor the hash the HMAC is keyed with."""
    return hashlib.sha256(b"collab succession who\0" + token_hash.encode()).hexdigest()


def _first(token_hash: str, asked: dict[str, Any]) -> str:
    return hmac.new(token_hash.encode(), _message("first contact", asked), hashlib.sha256).hexdigest()


def entrance_named(found: Any) -> bool:
    """Has it the port and the pin of an entrance (`routes.pin_of`)?"""
    return (isinstance(found, dict) and type(found.get("port")) is int and 0 < found["port"] < 65536
            and type(found.get("pin")) is str and re.fullmatch(r"[A-Za-z0-9_-]{43}", found["pin"]) is not None)


def nameable(url: Any) -> bool:
    """Whether an address may be signed, or believed, as a host's: over plain http
    whoever is on the way could answer for it."""
    return type(url) is str and url.startswith("https://") and len(url) <= 2048


def answer(asked: Any, *, session: str, term: int, key: tuple[str, str], token_hash: str = "",
           links: Iterable[dict[str, Any]] = (), at: str = "", entrance: tuple[int, str] | None = None) -> dict[str, Any]:
    """What `/identity` adds for a member that sent a `nonce`; {} for anybody else.
    `token_hash` is that of the member whose `who` was sent, "" for nobody's; `at`
    the address this host is published at; `entrance` the port of its protected entrance on the network and the pin of the certificate there, None
    for a host that has none."""
    nonce, whose = asked.get("nonce"), asked.get("who")
    if type(nonce) is not str or not _NONCE.fullmatch(nonce):
        return {}
    said = {"session": session, "term": int(term), "key": key[1], "nonce": nonce}
    out = {"key": key[1], "signature": sign(key[0], "identity", said), "links": list(links)[-MAX_LINKS:]}
    if nameable(at):
        # BESIDE the signature above, which older members check as it is.
        out["at"] = [at]
        out["at_signature"] = sign(key[0], "identity at", {**said, "at": [at]})
    # ALWAYS SAID, «NONE» TOO, and part of the proof at a plain address of the network: said only where there is one, a machine in between took it out of the answer, and a member that
    # had never known of an entrance went on in the clear. The signature above stays as it was for a 2.x member, which has to get as far as reading that it is too old.
    out["entrance"] = {"port": entrance[0], "pin": entrance[1]} if entrance is not None else None
    out["entrance_signature"] = sign(key[0], "identity entrance", {**said, "entrance": out["entrance"]})
    if type(whose) is str and len(whose) == 64:
        # SOMETHING IS ALWAYS ANSWERED, and for an unknown token it is noise: this
        # answer does not say which digests are members. How OFTEN one is answered can
        # (`server/identity_limit.py`), to somebody who has the digest already.
        out["first"] = _first(token_hash or os.urandom(32).hex(), said)
    return out


# --- what a member believes ----------------------------------------------------------

class Question:
    """One `/identity` question and the judging of its answer."""

    def __init__(self, token: str = "") -> None:
        self.nonce = os.urandom(16).hex()
        self._hash = hashlib.sha256(token.encode()).hexdigest() if token else ""

    @property
    def query(self) -> str:
        return f"?nonce={self.nonce}" + (f"&who={who(self._hash)}" if self._hash else "")

    def _said(self, session: str, term: int, key: Any) -> dict[str, Any]:
        return {"session": session, "term": term, "key": key, "nonce": self.nonce}

    def addresses(self, said: dict[str, Any], session: str, term: int, known: int) -> list[str]:
        """Where the session's host says it is published, PROVED to somebody who keeps
        `known`; [] for no proof – an older hub's, which names no address, included."""
        return _believed_at(self, said, session, term, known)

    def entrance(self, said: dict[str, Any], session: str, term: int, known: int) -> dict[str, Any] | None:
        """`{"port", "pin"}` of the host's protected entrance on the network, or {} where it says that it has none, SIGNED for this question by the key that `known` came with
        or one it handed on, or, with no key kept, by the host that shows it knows our token. None for an answer without that statement, or with another's: no proof."""
        found = said.get("entrance", "")
        if (found is not None and (type(found) is not dict or set(found) != {"port", "pin"} or not entrance_named(found))
                or self.believed(said, session, term, known) is None):
            return None
        return (found or {}) if signed_by(said["key"], "identity entrance", {**self._said(session, term, said["key"]), "entrance": found},
                                  said.get("entrance_signature")) else None

    def believed(self, said: dict[str, Any], session: str, term: int, known: int) -> Term | None:
        """The term and key this answer PROVES to somebody who keeps `known`, or None."""
        key, kept = said.get("key"), getattr(known, "key", "")
        if key_bytes(key) is None:
            return None
        asked = self._said(session, term, key)
        if kept:
            if term == known and key == kept and term == 1:
                # UNSIGNED FOR TERM 1, which nothing is refused by: a hub from
                # before all this is served there too.
                return Term(term, key)
            reached = follow(session, known, said.get("links")) if term > known else known
            if (int(reached), getattr(reached, "key", "")) != (term, key):
                return None
        elif not self._hash or type(said.get("first")) is not str or not hmac.compare_digest(
                said["first"].encode("utf-8", "replace"), _first(self._hash, asked).encode()):
            return None
        elif term == 1:
            return Term(term, key)
        return Term(term, key) if signed_by(key, "identity", asked, said.get("signature")) else None

    def shown(self, said: dict[str, Any], session: str, term: int, known: int) -> bool:
        """Does this answer show the key that `known` came with, or one it handed on? UNDER TERM 1 TOO, where `believed` takes the key's name for
        it: that name is told to whoever asks, and the signature over our own number is not. It shows that the host signed for THIS question, by whatever way
        it came to it: whoever can pass the question on to the host can bring this answer too."""
        if self.believed(said, session, term, known) is None:
            return False
        return signed_by(said["key"], "identity", self._said(session, term, said["key"]), said.get("signature"))


def _believed_at(question: Question, said: dict[str, Any], session: str, term: int, known: int) -> list[str]:
    key, at = said.get("key"), said.get("at")
    if (not getattr(known, "key", "") or type(term) is not int or term < known or type(at) is not list
            or not 0 < len(at) <= 8 or not all(nameable(a) for a in at)):
        return []
    reached = follow(session, known, said.get("links")) if term > known else known
    if (int(reached), getattr(reached, "key", "")) != (term, key):
        return []
    asked = {**question._said(session, term, key), "at": at}
    return at if signed_by(key, "identity at", asked, said.get("at_signature")) else []


def digest(private: dict[str, Any]) -> str:
    """What a grant says in public of the part only its two machines read. The
    part carries a random salt, so that nobody finds it by trying names."""
    return hashlib.sha256(_message("details", private)).hexdigest()


def follow(session: str, known: int, links: Any) -> int:
    """The furthest term, with its key, that grants lead to from the one kept.

    Each link is `{"grant": {session, term, key, …}, "signature"}`. One that does
    not fit is where the walk ends: what came before it is still proved."""
    if not isinstance(links, list) or len(links) > MAX_LINKS:
        return known
    for link in links:
        grant = link.get("grant") if isinstance(link, dict) else None
        if not isinstance(grant, dict) or grant.get("session") != session:
            return known
        if type(grant.get("term")) is not int or grant["term"] <= known:
            continue
        if (grant["term"] != known + 1 or key_bytes(grant.get("key")) is None
                or not signed_by(getattr(known, "key", ""), "grant", grant, link.get("signature"))):
            return known
        known = Term(grant["term"], grant["key"])
    return known


# --- the key's file --------------------------------------------------------------------

def write_private(path: Path, doc: dict[str, Any]) -> None:
    """`doc` at `path`, whole or not at all, and readable by this user alone
    from its first byte."""
    private_folder(path.parent)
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


#: To the host, at the moment a new key is made for a session that had one. It is the only side that can know, and its members cannot be told in the
#: session: they refuse to hear it.
KEY_LOST = ("this session's signing key (host-signing.json) is gone, and a new one is made now. Members know this host by the old one: whoever "
            "reaches it at a plain http:// address on the network refuses it from here on, and after a handoff every member does. Tell them "
            "yourself, by another way than this session, that the key was made anew: their collab then names the file to delete, host-term.json. "
            "If you have a copy of host-signing.json, stop the session and put it back instead")


def key_lost(directory: Path | str) -> bool:
    """Had this session a key, and has none now? BY WHAT THE HOST'S OWN LISTENER KEEPS beside it (`client/host_term.py`), which it learnt as any member does. A
    session that 2.4 made has none yet, and nobody knows it by one. Where the database alone was put back, nothing here can tell."""
    if (Path(directory) / FILE).exists():
        return False
    try:
        return key_bytes(json.loads((Path(directory) / "host-term.json").read_text()).get("key")) is not None
    except (OSError, ValueError, AttributeError):
        return False


def host_key(directory: Path | str) -> tuple[str, str]:
    """(private, public) of the session kept in `directory`, made the first time.

    A file that is there and cannot be read is an error, never a new key:
    members have pinned the old one."""
    path = Path(directory) / FILE
    with _making:
        return _host_key(path)


def _host_key(path: Path) -> tuple[str, str]:
    try:
        doc = json.loads(path.read_text())
        private, public = doc["private"], doc["public"]
        if key_bytes(private) and key_bytes(public):
            return private, public
        raise ValueError("not a key")
    except FileNotFoundError:
        if key_lost(path.parent):
            logging.getLogger(__name__).warning("%s", KEY_LOST)
        private, public = new_signing_key()
        write_private(path, {"private": private, "public": public})
        return private, public
    except (KeyError, TypeError, ValueError) as exc:
        raise OSError(f"{path} does not hold this session's signing key ({exc})") from None


__all__ = ["FILE", "MAX_LINKS", "Question", "Term", "answer", "digest", "encode", "follow", "host_key", "key_bytes",
           "new_signing_key", "nonce_in", "sign", "signed_by", "who", "write_private"]
