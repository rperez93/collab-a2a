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
* Where it cannot be used, `cryptography` answers, as it did up to 2.5.0, asked about the same two first; and where that cannot be had either, nobody is
  believed.

WHERE IT CANNOT BE USED: a Python with its OpenSSL built in and none of its functions to be found from outside (uv's own builds), one
built on another library, which numbers its algorithms otherwise and so finds no key, and by reading Windows. What such a process does is what it did, 7
MiB larger, and `how` says so to whoever asks.

A PROCESS THAT HAS `cryptography` ALREADY goes on with it: the hub, which signs with it, and a standby's listener. There is nothing to save there.
"""
from __future__ import annotations

import os
import sys
import threading
from typing import Any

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


def _is_one(answer: Any) -> bool:
    """The library's yes. THE NUMBER 1 AND NOT WHAT EQUALS IT: with the call declared as a C bool, a -1 («it could not be done») comes back as True, and
    True == 1."""
    return type(answer) is int and answer == 1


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
        lets others run meanwhile and never moves a call to another thread. (A list that is full, 15 entries, loses its oldest one to ours: nobody reads that far.)"""
        if len(key) != 32 or len(signature) != 64:           # read by their length below, whatever was handed in
            return False
        made = context = None
        self.ERR_set_mark()
        try:
            made = self.EVP_PKEY_new_raw_public_key(ED25519, None, key, len(key))
            context = self.EVP_MD_CTX_new() if made else None
            return bool(made and context
                        and _is_one(self.EVP_DigestVerifyInit(context, None, None, None, made))
                        and _is_one(self.EVP_DigestVerify(context, signature, len(signature), message, len(message))))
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
#: The same of `cryptography`, once it was asked about the known signature.
_tried: tuple[Any, str] | None = None
_last: dict[str, str] = {}

#: Said of a process that had `cryptography` before the first question.
ALREADY = "it was loaded already"
#: What somebody can do about the 7 MiB. Not said with `ALREADY`, where another Python would change nothing.
INSTEAD = "a Python that links OpenSSL as a shared library (most do) does without it"


def _in_a_child() -> None:
    """A forked child is another process, and asks for itself. Another thread may have held the lock as it was made."""
    global _choosing, _chosen, _tried
    _choosing, _chosen, _tried = threading.Lock(), None, None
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


def _library() -> tuple[Any, str]:
    """What asks `cryptography`, or (None, why it cannot be asked). TRIED ON THE KNOWN SIGNATURE TOO, once a process: under a rule of the system's that
    allows no Ed25519 it loads and then refuses every signature, a good one like the rest, and «no» to all is no answer about any.

    THAT IT COULD NOT BE LOADED IS NOT KEPT: its files are away for a moment while collab is updated, and the next question tries again."""
    global _tried
    if _tried is None:
        try:
            asked = _Cryptography()
        except BaseException as exc:                         # noqa: BLE001 – a broken one may end in a panic of its own, no `Exception`
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            return None, f"`cryptography` cannot be loaded ({type(exc).__name__})"
        _tried = (asked, "") if _sound(asked) else (None, "`cryptography` gives a wrong answer about a known signature")
    return _tried


class _Cryptography:
    def __init__(self) -> None:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        self.key, self.refused = Ed25519PublicKey, InvalidSignature

    def verify(self, key: bytes, signature: bytes, message: bytes) -> bool:
        try:
            self.key.from_public_bytes(key).verify(signature, message)
            return True
        except (self.refused, ValueError, TypeError):
            return False
        except Exception:                                    # noqa: BLE001 – «not here» (`UnsupportedAlgorithm`) is no yes
            return False


def how() -> dict[str, str]:
    """Which path answered here last: {} before the first question. `by`: `openssl`, `cryptography` or `nobody`; `why` where it is not the first; `failed`
    what a check ended with that gave no answer at all, once there was one.

    THIS MODULE SAYS NOTHING BY ITSELF. It is reached by every command and by the dashboard, which set up no log: a warning from here came out on
    the terminal of each command after a handoff, and across the dashboard's painted screen. The listener says it once, in its log (`for_the_log`), and
    a command that could not have its host checked says so where it refuses (`cannot`)."""
    return dict(_last)


def _parts(said: Any) -> tuple[str, str, str]:
    return tuple(str(said.get(k) or "") for k in ("by", "why", "failed")) if isinstance(said, dict) else ("", "", "")


def in_words(said: Any) -> str:
    """For a person, of the `how` of a LISTENER of theirs, read from a file; "" for the first path and for what says nothing."""
    by, why, _ = _parts(said)
    if by == "cryptography":
        return (f"by the `cryptography` library, about 7 MiB more for this listener: {why[:200] or 'no reason was given'}"
                + ("" if why == ALREADY else f"; {INSTEAD}"))
    return f"by nothing, and no host is believed after a handoff: {why[:300]}" if by == "nobody" else ""


def for_the_log(said: Any) -> list[str]:
    """What a listener writes down of its `how`, each line once."""
    by, why, failed = _parts(said)
    lines = []
    if by == "cryptography" and why != ALREADY:
        lines.append("who hosts this session is checked by the `cryptography` library here, about 7 MiB more for this process as long as it "
                     f"runs: {why}; {INSTEAD}. What is believed is the same")
    if by == "nobody":
        lines.append(f"no signature can be checked here, so no host is believed after a handoff: {why}")
    if failed:
        lines.append(f"a signature could not be checked and is not believed ({failed})")
    return lines


def cannot() -> str:
    """Why this process could not check a host's signature, for the refusal that comes of it; "" where it can."""
    by, why, failed = _parts(_last)
    return why if by == "nobody" else f"the check failed ({failed})" if failed else ""


def verified(key: bytes, signature: bytes, message: bytes) -> bool:
    """Whether the holder of `key` signed `message`. What cannot be checked is not believed, and nothing is raised but what ends the program."""
    if _LIBRARY in sys.modules:
        asked, why = None, _chosen[1] if _chosen and _chosen[1] else ALREADY
    else:
        asked, why = _choose()
    by = "openssl"
    if asked is None:
        by, (asked, not_this_either) = "cryptography", _library()
        if asked is None:
            _last.update(by="nobody", why=not_this_either if why == ALREADY else f"{why}; and {not_this_either}")
            return False
    _last.update(by=by, why=why)
    try:
        return asked.verify(key, signature, message) is True
    except Exception as exc:                                 # noqa: BLE001 – no answer is no «yes»
        _last["failed"] = type(exc).__name__
        return False


__all__ = ["ALREADY", "ED25519", "INSTEAD", "KNOWN", "cannot", "for_the_log", "how", "in_words", "verified"]
