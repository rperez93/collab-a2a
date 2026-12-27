"""`python -m collab.station_main <session_id>`: run this user's station.

Started detached by `station_ipc.spawn` (via `StationClient.ensure`), never by
a peer: the session id is the only argument, and it is checked before any
directory is touched.
"""
from __future__ import annotations

import sys

from . import own_python


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python -m collab.station_main SESSION_ID", file=sys.stderr)
        return 2
    from .client.station import main as run
    try:
        return run(args[0])
    except ValueError as exc:
        print(f"station: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    own_python.restore()
    sys.exit(main())
