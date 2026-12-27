#!/usr/local/bin/python3
"""`collab`, typed by a person whose approval key is a file: `person.py ARGS` does what `collab ARGS` does.

A STAND-IN FOR WINDOWS HELLO, and for the person before it. The key is a software one, kept beside the person's files, and
the window answers by itself what `~/window` says: `approve` (the default), `decline`, or `hold`, which waits until the file
says another word. What was put before the person is written to `~/windows.jsonl`. So nothing run through here shows that a real window
opened or that a human approved anything; it shows what collab does before and after.
"""
import json
import sys
import time
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from collab import consent_hello
from collab.client import approval

KEYS, WORD, SEEN, GATE = (Path.home() / name for name in ("software-keys", "window", "windows.jsonl", "gate"))


def seen(what, **more):
    with SEEN.open("a") as out:
        out.write(json.dumps({"at": time.time(), "what": what, **more}, default=str) + "\n")


class SoftwareKey:
    NotEnrolled, Refused, HelloError = consent_hello.NotEnrolled, consent_hello.Refused, consent_hello.HelloError

    def available(self):
        return True

    def _key(self, name):
        try:
            return serialization.load_pem_private_key((KEYS / name).read_bytes(), None)
        except FileNotFoundError:
            raise consent_hello.NotEnrolled("NotFound") from None

    def public_key(self, name):
        return self._key(name).public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)

    def _signed(self, name, raw):
        return {"type": "hello", "signature": consent_hello.b64url(self._key(name).sign(raw, padding.PKCS1v15(), hashes.SHA256()))}

    def prove(self, name, challenge):
        return {"credential_id": name, "algorithm": -257, "public_key_spki": consent_hello.b64url(self.public_key(name)),
                "proof": self._signed(name, consent_hello._challenge32(challenge))}

    def enrol(self, name, challenge):
        KEYS.mkdir(mode=0o700, exist_ok=True)
        with (KEYS / name).open("xb") as out:
            out.write(rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        return self.prove(name, challenge)

    def open_window(self, request, fetch_challenge):
        seen("opened", request=request)
        while (word := WORD.read_text().strip() if WORD.exists() else "approve") == "hold":
            time.sleep(0.1)
        seen("answered", word=word)
        if word != "approve":
            return {"choice": word}
        # THE REAL ADAPTER'S OWN CHECKS of what the hub issued, unchanged.
        raw, challenge, _ = consent_hello._issued(fetch_challenge(), request["credential_id"], request["digest"], request["request_id"])
        return {"choice": "approve", "method": "hello", "challenge_id": challenge, "credential_id": request["credential_id"],
                "proof": self._signed(request["credential_id"], raw)}


def _gated(real):
    """STOPS THE APPROVAL AT A NAMED STEP, so that the link can be cut there: `~/gate` holds «before consume» or «after approve», and
    the command waits at that call to the hub until the file is gone. No word of the exchange is changed."""
    def call(self, method, path, body=None):
        def stop(side):
            if GATE.exists() and GATE.read_text().split() == [side, path.rsplit("/", 1)[-1]]:
                seen("gate", at=f"{side} {path}")
                while GATE.exists():
                    time.sleep(0.05)
        stop("before")
        try:
            return real(self, method, path, body)
        finally:
            stop("after")
    return call


approval._hello = SoftwareKey
approval.ApprovalClient._call = _gated(approval.ApprovalClient._call)

if __name__ == "__main__":
    from collab.cli import main
    sys.exit(main())
