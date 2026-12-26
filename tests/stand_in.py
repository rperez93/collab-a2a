"""For the stand-in servers of these tests. Not a test file."""
from __future__ import annotations

import contextlib
import socket


def hang_up(server: socket.socket) -> None:
    """Close a listening socket AND wake whoever waits in its `accept()`.

    On Linux `close()` alone does not: the thread keeps the kernel's socket open
    and waits for ever, or answers a later test's connection. A hundred such
    threads, from four files, failed a test that counts the threads of the whole
    process (2026-12-21); alone, each of those files passed."""
    with contextlib.suppress(OSError):
        server.shutdown(socket.SHUT_RDWR)
    server.close()
