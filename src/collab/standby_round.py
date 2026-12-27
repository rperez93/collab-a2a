"""One round of a standby's copy, in a process that ends with it: `python -m collab.standby_round SESSION SECONDS PARENT`.

A LISTENER ASKS ONCE A MINUTE WHETHER A ROUND IS DUE and made it itself up to 2.5.0. That loaded what a copy is sealed with, for good: 7.5 MiB of
`cryptography`, and the rounds left another 3.6 behind in the heaps of its threads. The listener of a machine that keeps a session's copy went from
49.4 MiB to 61.2 within five minutes, and is held to 57.2 (60,000,000 bytes). Here the round has it, 40 MiB while it lasts and nothing after; starting
costs 0.13 s of processor time, at most once a minute: while the host has something new or there is no whole copy yet, and every six hours.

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
from typing import Any

#: The one line it answers with. A refusal's sentence is under a kilobyte.
MOST = 8 * 1024
#: What it may write on its error channel, and what is kept of that: its end, where a traceback has its reason. One that writes more is ended: read and thrown
#: away it would cost the listener a core for as long as it goes on.
MOST_ERRORS, KEPT_ERRORS = 256 * 1024, 2 * 1024
#: Beyond the round's own seconds, for its start and for a file that is being put on the disk.
GRACE = 30.0
#: What it is given of the environment: where Python and collab find their files, and how this machine reaches the network. A listener has whatever its
#: agent had, keys of other services among it, and none of that is a round's business. WITH WHAT SOME INSTALLATIONS CANNOT START WITHOUT: a Python whose
#: libraries or packages lie where only a variable says, starts as the listener does or not at all.
KEPT = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TZ", "TMPDIR", "TMP", "TEMP", "SYSTEMROOT", "PYTHONPATH", "PYTHONHOME", "PYTHONUSERBASE",
        "PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "OPENSSL_CONF", "OPENSSL_MODULES",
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


def command(profile: Any, seconds: float) -> tuple[list[str], dict[str, str]]:
    """What a round is started with. THE LISTENER STANDS IN SOMEBODY'S REPOSITORY, and a `json.py` there would run in here, beside the keys: so by
    `own_python`, as every process of ours. What it hands on for the person's own programs is left out: a round starts none."""
    from . import own_python
    env = own_python.environment({**{k: os.environ[k] for k in KEPT if k in os.environ}, "COLLAB_HOME": str(profile.home)})
    env.pop(own_python.HANDED, None)
    return own_python.argv("-m", "collab.standby_round", profile.session_id, f"{seconds:g}", str(os.getpid())), env


def apart(profile: Any, *, seconds: float = 600.0) -> dict[str, Any]:
    """`standby.one_round`, elsewhere: what it brought ({"seq", "ready"}), or its refusal under the same code. Waits; called from a thread of its own, which the
    system ties the round to."""
    from .server.replica import ReplicaError
    until = time.monotonic() + seconds + GRACE
    argv, env = command(profile, seconds)
    # IN THE LISTENER'S OWN FOLDER, though the round needs none: a home or a settings file may be written from there, and was looked for from the
    # copy's folder instead. The copy then stood still for good, and only the log said so.
    one = subprocess.Popen(argv, env=env,
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    _running.add(one)
    said, errors, complained, why = b"", b"", 0, ""
    try:
        with one.stdout as out, one.stderr as err:
            open_ = [out, err]
            while not why and out in open_:
                if (left := until - time.monotonic()) <= 0:
                    why = "too_slow"
                    break
                for pipe in select.select(open_, [], [], min(left, 1.0))[0]:
                    if not (more := os.read(pipe.fileno(), 4096)):
                        open_.remove(pipe)
                    elif pipe is out:
                        said += more
                    else:
                        errors, complained = (errors + more)[-KEPT_ERRORS:], complained + len(more)
                if len(said) > MOST or complained > MOST_ERRORS:
                    why = "round_failed"
            # ITS ANSWER HAS ENDED, AND SO HAS IT, or it should have. The group is ended here and not after it was waited for: its number is its own until then.
            _end(one)
            while err in open_ and complained <= MOST_ERRORS and select.select([err], [], [], 0)[0] and (more := os.read(err.fileno(), 4096)):
                errors, complained = (errors + more)[-KEPT_ERRORS:], complained + len(more)
    finally:
        _end(one)
        with contextlib.suppress(subprocess.TimeoutExpired):
            one.wait(5.0)
        _running.discard(one)
    try:
        answer = json.loads(said) if not why else None
    except (ValueError, RecursionError):
        answer = None
    if not isinstance(answer, dict):
        raise ReplicaError(why or "round_failed", f"the round ended without an answer (exit {one.returncode}){_last_words(errors)}")
    if answer.get("code"):
        raise ReplicaError(str(answer["code"])[:60], str(answer.get("detail") or "")[:600])
    return answer


def _last_words(errors: bytes) -> str:
    """The last two lines of what it complained of, for the listener's log: scrubbed as everything that is kept there."""
    from .diagnostics import _safe
    lines = [line.strip() for line in errors.decode("utf-8", "replace").splitlines() if line.strip()][-2:]
    return ": " + " / ".join(str(_safe(line))[:200] for line in lines) if lines else ""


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
