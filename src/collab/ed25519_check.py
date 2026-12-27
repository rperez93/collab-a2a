"""One question: did the holder of this Ed25519 key sign these bytes? Asked of the OpenSSL that Python already has in memory.

WHY NOT `cryptography`, which collab depends on and signs with. From a session's second host on, each listener checks its host ten
times a minute (`succession.signed_by`), and that library, loaded for this one question, stayed: 6.92 MiB in each listener – 1.0 of its own and 5.9
of the library's file. Listeners that stood at 47.2 and 47.4 MiB were at 58.0 and 58.5 ten minutes after a handoff, and are held to 57.2
(60,000,000 bytes); with this they are at 50.4 and 50.5. Asked here it costs 0.02 MiB and the same 0.07 ms. A process of its own for each check kept nothing either and
took 21 ms of processor time, a third of a percent of a core for a listener that has nothing to do.

IT IS THE SAME CODE THAT ANSWERS: `cryptography` asks its OpenSSL for Ed25519 as well, and Python's own already decides whom TLS trusts here.
9,590 inputs – RFC 8032's vectors, good signatures, broken ones, keys of small order, wrong lengths – had the same answer from both
(`benchmarks/ed25519_paths.py`; a part of them in the suite).

BY `_hashlib`, a module of Python's own that is linked to that OpenSSL: a handle on it finds the library's functions as the module
does. No file is looked for, no name guessed, nothing new is loaded.

IT FAILS CLOSED, in three ways:
* Believed is 1 from `EVP_DigestVerify` and nothing else. 0, a negative number, no key, no context, an exception: not believed. A «no» is
  final and is not asked again of the other path.
* THE VERIFIER IS ASKED FIRST about a signature that is good and one that is not, in every process before its first use. One that
  gets either wrong is not used in that process again.
* Where it cannot be used, `cryptography` answers, as it did up to 2.5.0; and where that cannot be loaded, nobody is believed.

WHERE IT CANNOT BE USED: a Python with its OpenSSL built in and none of its functions to be found from outside (uv's own builds), one
built on another library, which numbers its algorithms otherwise and so finds no key, and by reading Windows. What such a process does is what it did, 7
MiB larger, and it says so (`how`).

A PROCESS THAT HAS `cryptography` ALREADY goes on with it: the hub, which signs with it, and a standby's listener. There is nothing to save there.
"""
from __future__ import annotations

import logging
import os
import sys
import threading
from typing import Any

logger = logging.getLogger("collab.signatures")

#: OpenSSL's number for Ed25519 (`NID_ED25519`). LibreSSL has 952 and BoringSSL 949: asked for 1087 they give no key.
ED25519 = 1087
#: What of `cryptography` holds the memory. Once it is loaded there is nothing left to save.
_LIBRARY = "cryptography.hazmat.bindings._rust"

#: RFC 8032, 7.1, the third test: (public key, message, signature). A message that is not empty, so that it takes part.
KNOWN = tuple(bytes.fromhex(x) for x in (
    "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025", "af82",
    "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a"))


def _calls() -> dict[str, tuple[Any, tuple[Any, ...]]]:
    """What is called: name -> (what it returns, what it takes). EVERY ONE IS DECLARED: ctypes takes an undeclared result for a C int, and
    half of a pointer is a pointer to somewhere else."""
    from ctypes import c_char_p, c_int, c_size_t, c_void_p
    return {
        "EVP_PKEY_new_raw_public_key": (c_void_p, (c_int, c_void_p, c_char_p, c_size_t)),
        "EVP_PKEY_free": (None, (c_void_p,)),
        "EVP_MD_CTX_new": (c_void_p, ()),
        "EVP_MD_CTX_free": (None, (c_void_p,)),
        "EVP_DigestVerifyInit": (c_int, (c_void_p, c_void_p, c_void_p, c_void_p, c_void_p)),
        "EVP_DigestVerify": (c_int, (c_void_p, c_char_p, c_size_t, c_char_p, c_size_t)),
        "ERR_set_mark": (c_int, ()),
        "ERR_pop_to_mark": (c_int, ()),
    }


class _OpenSSL:
    """The functions of one library, declared. Raises where one is missing."""

    def __init__(self, library: Any) -> None:
        for name, (gives, takes) in _calls().items():
            function = getattr(library, name)
            function.restype, function.argtypes = gives, takes
            setattr(self, name, function)

    def verify(self, key: bytes, signature: bytes, message: bytes) -> bool:
        """NOTHING IS SHARED between two that run at once: the key and the context are made here, held by this call's own names and freed here.

        THE LIBRARY'S LIST OF ERRORS IS ONE FOR EACH THREAD, and a refusal leaves its reason on it. The next `ssl` call of the thread would have
        found it there and raised it as its own. So the place is marked before and gone back to after, by the thread that made the calls: Python
        lets others run meanwhile and never moves a call to another thread."""
        if len(key) != 32 or len(signature) != 64:           # read by their length below, whatever was handed in
            return False
        made = context = None
        self.ERR_set_mark()
        try:
            made = self.EVP_PKEY_new_raw_public_key(ED25519, None, key, len(key))
            context = self.EVP_MD_CTX_new() if made else None
            return bool(made and context
                        and self.EVP_DigestVerifyInit(context, None, None, None, made) == 1
                        and self.EVP_DigestVerify(context, signature, len(signature), message, len(message)) == 1)
        finally:
            self.EVP_MD_CTX_free(context)                    # either may be NULL, which frees nothing
            self.EVP_PKEY_free(made)
            self.ERR_pop_to_mark()


def _find() -> _OpenSSL:
    """Python's own, or an exception that says why not."""
    import ctypes
    import _hashlib
    where = getattr(_hashlib, "__file__", None)
    if not where:
        raise LookupError("this Python has its OpenSSL built in, where nothing else can ask it")
    try:
        return _OpenSSL(ctypes.CDLL(where))
    except AttributeError as exc:
        raise LookupError(f"this Python's OpenSSL offers no {str(exc).rsplit(' ', 1)[-1]}") from None


def _sound(asked: Any) -> bool:
    """Does it believe what is signed and nothing else? A good signature, the same with one bit of it turned, and with another message."""
    key, message, signature = KNOWN
    turned = signature[:40] + bytes([signature[40] ^ 1]) + signature[41:]
    return (asked.verify(key, signature, message) is True and asked.verify(key, turned, message) is False
            and asked.verify(key, signature, message + b"\0") is False)


_choosing = threading.Lock()
#: Once chosen in this process: what is asked, or None for «not to be used here», and why not. Never chosen twice.
_chosen: tuple[_OpenSSL | None, str] | None = None
_said: set[str] = set()
_last: dict[str, str] = {}

#: Said of a process that had `cryptography` before the first question.
ALREADY = "it was loaded already"
#: What somebody can do about the 7 MiB. Not said with `ALREADY`, where another Python would change nothing.
INSTEAD = "a Python that links OpenSSL as a shared library (most do) does without it"


def _in_a_child() -> None:
    """A forked child is another process, and asks for itself. Another thread may have held the lock as it was made."""
    global _choosing, _chosen, _said
    _choosing, _chosen, _said = threading.Lock(), None, set()
    _last.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_in_a_child)


def _choose() -> tuple[_OpenSSL | None, str]:
    global _chosen
    if _chosen is None:
        with _choosing:
            if _chosen is None:
                try:
                    found, why = _find(), ""
                    if not _sound(found):
                        found, why = None, "this Python's OpenSSL gave a wrong answer about a known signature"
                except Exception as exc:                     # noqa: BLE001 – whatever it is, it is not used
                    found, why = None, str(exc) or type(exc).__name__
                _chosen = found, why
    return _chosen


def _once(what: str, text: str) -> None:
    if what not in _said:
        _said.add(what)
        logger.warning("%s", text)


def how() -> dict[str, str]:
    """Which path answered here last, for whoever wonders at this process's size: {} before the first question. `by`: `openssl`, `cryptography` or
    `nobody`; `why` where it is not the first."""
    return dict(_last)


def in_words(said: Any) -> str:
    """For a person, of the `how` of a LISTENER of theirs, read from a file; "" for the first path and for what says nothing."""
    by, why = (str(said.get(k) or "") for k in ("by", "why")) if isinstance(said, dict) else ("", "")
    if by == "cryptography":
        return (f"by the `cryptography` library, about 7 MiB more for this listener: {why[:200] or 'no reason was given'}"
                + ("" if why == ALREADY else f"; {INSTEAD}"))
    return f"by nothing, and no host is believed after a handoff: {why[:300]}" if by == "nobody" else ""


def verified(key: bytes, signature: bytes, message: bytes) -> bool:
    """Whether the holder of `key` signed `message`. Never raises: what cannot be checked is not believed."""
    if _LIBRARY in sys.modules:
        return _by_cryptography(key, signature, message, _chosen[1] if _chosen and _chosen[1] else ALREADY)
    openssl, why = _choose()
    if openssl is None:
        _once("library", f"who hosts this session is checked by the `cryptography` library here, about 7 MiB more for this process as long as it "
                         f"runs: {why}; {INSTEAD}. What is believed is the same")
        return _by_cryptography(key, signature, message, why)
    _last.update(by="openssl", why="")
    try:
        return openssl.verify(key, signature, message) is True
    except Exception as exc:                                 # noqa: BLE001 – no answer is no «yes»
        _once("failed", f"a signature could not be checked and is not believed ({type(exc).__name__})")
        return False


def _by_cryptography(key: bytes, signature: bytes, message: bytes, why: str) -> bool:
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except Exception as exc:                                 # noqa: BLE001 – a broken install raises more than ImportError
        _last.update(by="nobody", why=f"{why}; and `cryptography` cannot be loaded ({type(exc).__name__})")
        _once("nobody", f"no signature can be checked here, so no host is believed after a handoff: {_last['why']}")
        return False
    _last.update(by="cryptography", why=why)
    try:
        Ed25519PublicKey.from_public_bytes(key).verify(signature, message)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


__all__ = ["ALREADY", "ED25519", "INSTEAD", "KNOWN", "how", "in_words", "verified"]
