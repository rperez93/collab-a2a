"""One round of a standby's copy, in a process that ends with it: `python -m collab.standby_round SESSION SECONDS PARENT`.

A LISTENER ASKS ONCE A MINUTE WHETHER A ROUND IS DUE and made it itself up to 2.5.0. That loaded what a copy is sealed with, for good: 7.5 MiB of
`cryptography`, and the rounds left another 3.6 behind in the heaps of its threads. The listener of a machine that keeps a session's copy went from
49.4 MiB to 61.2 within five minutes, and is held to 57.2 (60,000,000 bytes). Here the round has it, 38 MiB while it lasts and nothing after; starting
costs 0.15 s of processor time, at most once a minute, and only while the host has something new.

NOT BY PYTHON'S OWN OPENSSL, as a host's signature is checked (`ed25519_check`): that is one question about public bytes, and this a protocol with
secrets.

IT ENDS WITH THE LISTENER, however that ends. A stop ends it (`atexit`); so does the time it is given; and a listener that was killed can end nothing, so the
system does it on Linux (`prctl`), and elsewhere it looks each second whether its parent is still there. CUT OFF ANYWHERE a round leaves the copy as it was,
and what had arrived is used by the next one (`client/standby.py`).

WHAT IT IS TOLD: the session's id, a number of seconds and its parent's number. It reads the profile and the keys from their files, as the listener does.
"""
from __future__ import annotations

import atexit
import contextlib
import json
import os
import select
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

#: The one line it answers with. A refusal's sentence is under a kilobyte.
MOST = 8 * 1024
#: Beyond the round's own seconds, for its start and for a file that is being put on the disk.
GRACE = 30.0
#: What it is given of the environment: where Python and collab find their files, and how this machine reaches the network. A listener has whatever its
#: agent had, keys of other services among it, and none of that is a round's business.
KEPT = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TZ", "TMPDIR", "SYSTEMROOT", "PYTHONPATH", "PYTHONHOME", "PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX",
        "VIRTUAL_ENV", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR", "COLLAB_CONFIG", "COLLAB_STATE_DIR", "COLLAB_PEERS_DIR",
        "SSL_CERT_FILE", "SSL_CERT_DIR", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy")

_running: set[subprocess.Popen] = set()


def _end(one: subprocess.Popen) -> None:
    """Its whole group: it is the first of one of its own."""
    with contextlib.suppress(OSError):
        os.killpg(one.pid, signal.SIGKILL) if hasattr(os, "killpg") else one.kill()


@atexit.register
def end_all() -> None:
    for one in list(_running):
        _end(one)


def apart(profile: Any, *, seconds: float = 600.0) -> dict[str, Any]:
    """`standby.one_round`, elsewhere: what it brought ({"seq", "ready"}), or its refusal under the same code. Waits; called from a thread of its own, which the
    system ties the round to."""
    from .server.replica import ReplicaError
    until = time.monotonic() + seconds + GRACE
    env = {k: os.environ[k] for k in KEPT if k in os.environ}
    where = Path(profile.dir) / "standby"
    one = subprocess.Popen([sys.executable, "-m", "collab.standby_round", profile.session_id, f"{seconds:g}", str(os.getpid())], cwd=where,
                           env={**env, "COLLAB_HOME": str(profile.home)}, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           start_new_session=True)
    _running.add(one)
    said, why = b"", ""
    try:
        with one.stdout:
            while not why:
                left = until - time.monotonic()
                if left <= 0:
                    why = "too_slow"
                elif select.select([one.stdout], [], [], min(left, 1.0))[0]:
                    more = os.read(one.stdout.fileno(), 4096)
                    if not more:
                        break
                    said += more
                    if len(said) > MOST:
                        why = "round_failed"
        if not why:
            one.wait(max(0.1, min(5.0, until - time.monotonic())))
    except subprocess.TimeoutExpired:
        why = "round_failed"                                 # it has nothing left to say, and does not go
    finally:
        _end(one)                                            # and whatever it left in its group
        with contextlib.suppress(subprocess.TimeoutExpired):
            one.wait(5.0)
        _running.discard(one)
    try:
        answer = json.loads(said) if not why else None
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        raise ReplicaError(why or "round_failed", f"the round ended without an answer (exit {one.returncode})")
    if answer.get("code"):
        raise ReplicaError(str(answer["code"])[:60], str(answer.get("detail") or "")[:600])
    return answer


# --- inside it ------------------------------------------------------------------------------

def _tie_to(parent: int) -> None:
    """End when the listener has gone, though it could end nothing itself."""
    if sys.platform.startswith("linux"):
        with contextlib.suppress(Exception):
            import ctypes
            ctypes.CDLL(None).prctl(1, int(signal.SIGKILL), 0, 0, 0)     # PR_SET_PDEATHSIG

    def look() -> None:
        while os.getppid() == parent:
            time.sleep(1.0)
        os._exit(3)
    # BESIDE IT AND NOT INSTEAD: it is all there is elsewhere, and on Linux it sees a parent that went before the line above.
    threading.Thread(target=look, daemon=True, name="collab-parent").start()


def main() -> int:
    session, seconds, parent = sys.argv[1], float(sys.argv[2]), int(sys.argv[3])
    _tie_to(parent)
    # THE ANSWER ALONE goes there: whatever prints meanwhile would be a second line.
    out, sys.stdout = sys.stdout, sys.stderr
    try:
        from .client import standby
        from .config import SessionProfile
        profile = SessionProfile.load(session)
        if profile is None:
            raise LookupError("no such session")
        done = standby.one_round(profile, seconds=seconds)
        answer: dict[str, Any] = {"seq": done.state.seq, "ready": done.state.ready}
    except Exception as exc:                                 # noqa: BLE001 – every one is an answer
        answer = {"code": str(getattr(exc, "code", "") or type(exc).__name__), "detail": str(getattr(exc, "detail", "") or exc)[:600]}
    print(json.dumps(answer), file=out, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
