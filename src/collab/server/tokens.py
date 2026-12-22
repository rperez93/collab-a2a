"""Making a secret, and nothing else: loaded by every listener, by way of `session`.

IT STOOD IN `auth`, which is the hub's middleware. So each listener loaded starlette for it; and when `auth` came to
name one constant of the A2A library, all of protobuf too: 55.3 MB resident became 60.7, against a limit of 60 (one
listener a minute old, 2026-12-22).
"""
from __future__ import annotations

import secrets

TOKEN_BYTES = 32


def new_secret() -> str:
    """A session invite or participant token.

    32 bytes from ``secrets`` is ~256 bits of entropy — the session URL is
    public once tunnelled, so this is the only thing standing between a
    stranger and the room.
    """
    return secrets.token_urlsafe(TOKEN_BYTES)
