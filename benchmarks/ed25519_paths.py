"""Do the two ways of checking an Ed25519 signature ever differ, and does the one keep anything? RUN BY HAND; a part of each is in the suite.

    python3 benchmarks/ed25519_paths.py differ [ROUNDS]     # 1500 rounds are 9,590 inputs, about 4 s
    python3 benchmarks/ed25519_paths.py keep [CHECKS]       # a million, about 80 s

`collab.ed25519_check` asks the OpenSSL that Python holds; `cryptography` asks its own. That the first is no weaker is not to be believed of a
comment: every input here goes through both, and they are what somebody would send who wants to be believed.
"""
from __future__ import annotations

import random
import sys
import time
from pathlib import Path

#: RFC 8032, 7.1, tests 1 to 3: (public key, message, signature).
RFC = [tuple(bytes.fromhex(x) for x in row) for row in (
    ("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", "",
     "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
    ("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", "72",
     "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"),
    ("fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025", "af82",
     "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a"))]
#: The order of the curve's group. A signature is of S and not of S plus this.
ORDER = 2**252 + 27742317777372353535851937790883648493
#: Points of small order, and encodings that are not the canonical ones: with such a key a signature can hold for many messages.
SMALL = [bytes.fromhex(x) for x in (
    "00" * 32, "01" + "00" * 31, "ec" + "ff" * 30 + "7f", "00" * 31 + "80", "01" + "00" * 30 + "80",
    "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05", "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc85",
    "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a", "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac03fa",
    "ed" + "ff" * 30 + "7f", "ee" + "ff" * 30 + "7f", "ff" * 32)]


def inputs(rounds: int, seed: int = 8032):
    """(what it is, key, signature, message), the same ones for the same seed."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    chance = random.Random(seed)
    some = chance.randbytes
    for key, message, signature in RFC:
        yield "RFC 8032", key, signature, message
    for key in SMALL:
        for start in SMALL:
            for message in (b"", b"a", b"abc", some(200)):
                yield "small order", key, start + bytes(32), message
    for _ in range(rounds):
        private = Ed25519PrivateKey.from_private_bytes(some(32))
        key, message = private.public_key().public_bytes_raw(), some(chance.choice((0, 1, 63, 64, 65, 300, 5000)))
        signature = private.sign(message)

        def turned(raw: bytes) -> bytes:
            at = chance.randrange(len(raw))
            return raw[:at] + bytes([raw[at] ^ (1 << chance.randrange(8))]) + raw[at + 1:]
        yield "good", key, signature, message
        yield "a bit of the signature", key, turned(signature), message
        yield "a bit of the key", turned(key), signature, message
        yield "another message", key, signature, message + b"x"
        yield "S and the order", key, signature[:32] + (int.from_bytes(signature[32:], "little") + ORDER).to_bytes(32, "little"), message
        yield "noise", some(32), some(64), message
    key, message, signature = RFC[0]
    for length in (0, 1, 31, 33, 64):
        yield "a key's length", some(length), signature, message
    for length in (0, 1, 32, 63, 65, 128):
        yield "a signature's length", key, some(length), message


def by_cryptography(key: bytes, signature: bytes, message: bytes) -> bool:
    """As `succession.signed_by` had it up to 2.5.0."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    try:
        Ed25519PublicKey.from_public_bytes(key).verify(signature, message)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def differ(rounds: int, asked) -> tuple[dict[str, list[int]], list[tuple]]:
    """({what: [how many, believed by `cryptography`, believed by `asked`]}, the inputs with two answers)."""
    count: dict[str, list[int]] = {}
    apart = []
    for what, key, signature, message in inputs(rounds):
        old, new = by_cryptography(key, signature, message), asked.verify(key, signature, message)
        row = count.setdefault(what, [0, 0, 0])
        for n, one in enumerate((1, old, new)):
            row[n] += one
        if old is not new:
            apart.append((what, key.hex(), signature.hex(), message.hex()))
    return count, apart


def keep(checks: int, asked) -> tuple[int, int, float]:
    """(own memory before, after, seconds): good ones and refused ones by turns, after a thousand to warm up."""
    def own() -> int:
        return next(int(line.split()[1]) for line in open("/proc/self/status") if line.startswith("RssAnon:")) * 1024
    key, message, signature = RFC[2]
    turned = signature[:40] + bytes([signature[40] ^ 1]) + signature[41:]
    before = began = 0
    for n in range(-500, checks // 2):
        if n == 0:
            before, began = own(), time.perf_counter()
        # A bad one ends in the last call; one of a wrong length before the first.
        if not asked.verify(key, signature, message) or asked.verify(key, turned, message) or asked.verify(key, turned[:63], message):
            raise SystemExit("a wrong answer")
    return before, own(), time.perf_counter() - began


def main() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from collab import ed25519_check
    asked, what = ed25519_check._find(), sys.argv[1] if len(sys.argv) > 1 else ""
    if what == "differ":
        count, apart = differ(int(sys.argv[2]) if len(sys.argv) > 2 else 1500, asked)
        for name, (n, old, new) in count.items():
            print(f"{name:24} {n:6} inputs, believed by cryptography {old:5}, by Python's OpenSSL {new:5}")
        print(f"{sum(n for n, _, _ in count.values())} inputs, {len(apart)} with two answers", *apart[:10], sep="\n")
        return bool(apart)
    if what == "keep":
        checks = int(sys.argv[2]) if len(sys.argv) > 2 else 1_000_000
        before, after, seconds = keep(checks, asked)
        print(f"{checks} checks in {seconds:.1f} s: own memory {before / 1048576:.2f} -> {after / 1048576:.2f} MiB")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
