"""A hub that has all of itself in memory before it serves: whatever becomes of its files then, it goes on as the version it is.

A FILE THAT IS REPLACED UNDER A RUNNING HUB is loaded, where it was not yet, from the next version, and asks the modules in memory
for names that they do not have. `collab task list` answered «500 Internal Server Error» to everybody in a session after an update,
until the hub was started again, and only its log said why (2026-12-27). The hub itself never ended by it.

NOT STARTED AGAIN BY ITSELF, as a listener is (`client/own_files`): that would end every member's feed at a moment that nobody chose.
"""
from __future__ import annotations

import importlib
from typing import Any

from ..client import own_files

#: What the server's functions import and nothing has loaded once the application is made. A TEST FINDS THE NEXT ONE.
PARTS = ("activity", "client.bounded_answer", "client.host_term", "client.station_forward", "consent", "ed25519_check", "hub_time", "process_reads", "proxy_host", "quotas", "resources", "rooms_in_use",
         "routes", "runtime_settings", "server.host_role", "server.local_tls", "server.private_activity", "server.stood_still", "server.task_proposals", "stats", "telemetry")

#: What the files were as this hub began.
files: Any = None

SAID = ("this session's hub still runs the version from before an update, and a part of it that is needed for this was not loaded in "
        "time. Its host starts it again: `collab kill`, then `collab resume ID`. Look whether it was recorded before you send it again")


def load() -> None:
    global files
    for name in PARTS:
        importlib.import_module(f"collab.{name}")
    try:
        files = own_files.Files()
    except OSError:                                         # in the middle of an install
        files = None


def is_of_another_version(exc: ImportError) -> bool:
    """Of ours, and with other files there than at the start. A NAME THAT IS WRITTEN WRONG in a release is no update: every member
    would have the hub started again, for nothing. And another package that is missing is that one's own fault, and says so."""
    return str(exc.name or "").partition(".")[0] == "collab" and files is not None and files.others()
