"""The standby's address, kept open before it is needed: ``python -m collab.standby_main <session>`` (H6.4).

A planned handoff ends with the session's members finding its new host. They
can only be told where BEFORE the old one goes, and an address nobody has tried
is a guess: so the standby serves its own ahead of time, the host asks it from
outside (`server/replica_routes.py`), and members are told of it with an end
date (`routes.py`).

A REACHABLE ROUTE GRANTS NOTHING. This process has no session: it does not open
the copy, it answers two questions, and to everything else it says 503.

* `/compatibility`, as any collab does.
* `/standby?nonce=`: this machine's signing key, signing the nonce and the
  session. That is how the host knows the address leads to the machine its
  human approved.

WHY 503 AND NOT 404, and why `/identity` is refused too. A member takes a 404 on
`/identity` for an OLDER HUB and sends it its token (`compatibility.HostProof`).
An address that is not the session's hub yet must never look like one.

It holds the port and, with a reserved domain, the tunnel that the hub will be
started on when this machine takes the session over. It renews what it published
while it runs, and ends by itself once the hub says this machine is no longer
the standby.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import signal
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any

from . import succession
from .protocol import EXT_PREFIX

logger = logging.getLogger("collab.standby")

#: What the owner chose (`collab standby serve`), and what the process says of itself.
CHOSEN, RUNNING, LOCK = "serve.json", "serving.json", "serve.lock"

#: How long a published route holds, and how often a running one is renewed. A
#: day, so that a member away overnight still has it; four chances a day to
#: renew, so that one bad hour does not lose it.
HOLDS = 24 * 3600.0
RENEW = 6 * 3600.0
RETRY_FIRST, RETRY_MAX = 5.0, 300.0
TUNNEL_CHECK = 15.0

#: Connections at once, and seconds an idle one is kept. Anybody may knock.
MAX_CONNECTIONS = 32
IDLE = 5

#: The hub's words for «this machine is not the standby»: nothing to serve for.
OVER = ("not_the_standby",)


def path(name: str) -> str:
    return f"{EXT_PREFIX}/standby{name}"


async def _answer(send: Any, status: int, doc: dict[str, Any]) -> None:
    body = json.dumps(doc).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
               (b"cache-control", b"no-store")]
    if status == 503:
        headers.append((b"retry-after", b"30"))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


def waiting(session: str, key: tuple[str, str]) -> Any:
    """The ASGI app: no framework, no body read, no state."""
    from .compatibility import advertisement

    async def app(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            while (await receive())["type"] != "lifespan.shutdown":
                await send({"type": "lifespan.startup.complete"})
            await send({"type": "lifespan.shutdown.complete"})
            return
        if scope["type"] != "http":
            return
        if scope["method"] == "GET" and scope["path"].endswith(f"{EXT_PREFIX}/compatibility"):
            await _answer(send, 200, advertisement())
            return
        if scope["method"] == "GET" and scope["path"].endswith(path("")):
            nonce = succession.nonce_in(scope.get("query_string", b""))
            if nonce:
                await _answer(send, 200, {"session_id": session, "standby": True, "key": key[1],
                                          "signature": succession.sign(key[0], "standby", {
                                              "session": session, "nonce": nonce})})
                return
        await _answer(send, 503, {"error": "standby", "detail": "this machine keeps a copy of a session "
                                                               "and does not hold it"})
    return app


def ask(url: str, session: str, key: str, *, deadline: float = 5.0) -> str:
    """"" when `url` leads to the machine that has `key`; otherwise why not.

    Blocking and bounded (`light_http`): 4 KiB, no redirect, no credential."""
    from types import SimpleNamespace

    from .client.light_http import LightError, _get
    nonce = os.urandom(16).hex()
    try:
        said = _get(SimpleNamespace(url=url, dir=None), path(""), params={"nonce": nonce}, maximum=4096,
                    token=None, timeout=deadline, deadline=deadline)
    except LightError as exc:
        return "it does not answer as a standby" if exc.status else "it cannot be reached"
    if not isinstance(said, dict) or not succession.signed_by(
            key, "standby", {"session": session, "nonce": nonce}, said.get("signature")):
        return "another machine or another session answers there"
    return ""


def signed_route(private: str, session: str, url: str, until: float) -> dict[str, Any]:
    doc = {"session": session, "url": url, "until": int(until)}
    return {"url": url, "until": int(until), "signature": succession.sign(private, "route", doc)}


# --- the process --------------------------------------------------------------------------

def _read(where: Path) -> dict[str, Any]:
    try:
        doc = json.loads(where.read_text())
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def last_said(directory: Path) -> dict[str, Any]:
    return _read(Path(directory) / RUNNING)


def running(directory: Path) -> dict[str, Any]:
    """What the waiting process last said, if it still runs; {} otherwise."""
    from .client.exclusive import decode
    said = last_said(directory)
    stamp = decode(str(said.get("stamp") or ""))
    return said if stamp.pid and stamp.alive() else {}


def stop(directory: Path, wait: float = 10.0) -> bool:
    """End the waiting process of this directory, and only that one: by its
    stamp, never by a bare number. True when none runs any more."""
    from .client.exclusive import decode
    said = running(directory)
    if not said:
        return True
    stamp = decode(said["stamp"])
    with contextlib.suppress(OSError):
        os.kill(stamp.pid, signal.SIGTERM)
    until = time.monotonic() + wait
    while stamp.alive() and time.monotonic() < until:
        time.sleep(0.05)
    return not stamp.alive()


def spawn(profile: Any) -> int:
    """Start the waiting process, detached; its pid."""
    import subprocess

    from .client.daemon_files import open_log
    directory = Path(profile.dir) / "standby"
    with open_log(directory / "serve.log") as log:
        child = subprocess.Popen([sys.executable, "-m", "collab.standby_main", profile.session_id],
                                 stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True,
                                 env={**os.environ, "COLLAB_HOME": str(profile.home)})
    return child.pid


class Publisher(threading.Thread):
    """Keeps the tunnel up and the published route fresh, until told to stop."""

    def __init__(self, session: str, directory: Path, url: str, supervisor: Any, ended: Any) -> None:
        super().__init__(daemon=True, name="standby-route")
        self.session, self.directory, self.url = session, directory, url
        self.supervisor, self.ended, self.quit = supervisor, ended, threading.Event()

    def note(self, **said: Any) -> None:
        from .client.exclusive import stamp_for
        succession.write_private(self.directory / RUNNING, {
            "stamp": stamp_for().encode(), "url": self.url, "at": time.time(), **said})

    def publish(self) -> str:
        """"" once the host has checked and published it, else the reason."""
        from .client.hub_client import HubClient, HubError, OpRefused
        from .client.standby import Keys
        from .config import SessionProfile
        profile = SessionProfile.load(self.session)     # its address may have changed since
        if profile is None:
            # `collab kill --purge` took it: there is no session to stand by for.
            self.ended("this machine no longer has the session's profile")
            return "this machine no longer has the session's profile"
        until = time.time() + HOLDS
        try:
            with HubClient(profile.url, profile.token, session=profile.session_id,
                           state_dir=profile.dir) as hub:
                hub.standby("route", signed_route(Keys(self.directory).signing()[0], self.session,
                                                  self.url, until))
        except OpRefused as exc:
            if exc.code in OVER:
                self.ended("this machine is no longer the session's standby")
            return exc.detail or exc.code
        except HubError as exc:
            return str(exc)[:200]
        self.note(state="published", until=until)
        return ""

    def run(self) -> None:
        due, retry = 0.0, RETRY_FIRST
        while not self.quit.is_set():
            if self.supervisor is not None:
                try:
                    url, changed = self.supervisor.ensure()
                except Exception as exc:                       # noqa: BLE001
                    logger.warning("the standby's tunnel could not be checked: %s", type(exc).__name__)
                    url, changed = self.url, False
                if changed and url:
                    self.url, due = url, 0.0
            if time.monotonic() >= due:
                why = self.publish()
                if why:
                    logger.warning("the standby's route is not published: %s", why)
                    self.note(state="not published", why=why)
                    due, retry = time.monotonic() + retry, min(retry * 2, RETRY_MAX)
                else:
                    due, retry = time.monotonic() + RENEW, RETRY_FIRST
            self.quit.wait(max(0.05, min(TUNNEL_CHECK, due - time.monotonic())))


def _listen(bind: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET6 if ":" in bind else socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((bind, port))
        sock.listen(64)
        return sock
    except BaseException:
        sock.close()
        raise


def main() -> int:
    import uvicorn

    from . import logcap
    from .client import exclusive
    from .client.daemon_files import capture_logging_into, setup_logging
    from .client.standby import Keys
    from .config import SessionProfile
    setup_logging()
    if len(sys.argv) < 2:
        print("usage: python -m collab.standby_main <session_id>", file=sys.stderr)
        return 2
    profile = SessionProfile.load(sys.argv[1])
    if profile is None:
        print(f"no such session: {sys.argv[1]}", file=sys.stderr)
        return 1
    directory = profile.dir / "standby"
    lock = exclusive.DaemonLock(directory, name=LOCK)
    try:
        if not lock.acquire():
            logger.warning("another process already serves this standby's address; this one exits")
            return 0
    except exclusive.UnsupportedPlatform:
        pass
    logcap.watch(directory / "serve.log")
    capture_logging_into(directory / "serve.log")
    chosen = _read(directory / CHOSEN)
    try:
        listener = _listen(str(chosen["bind"]), int(chosen["port"]))
    except (KeyError, TypeError, ValueError, OSError) as exc:
        succession.write_private(directory / RUNNING, {"state": "failed", "why": f"could not listen: {exc}"})
        return 1
    supervisor, url = None, str(chosen.get("url") or "")
    if chosen.get("domain"):
        from .server.tunnel import TunnelSupervisor
        supervisor = TunnelSupervisor(int(chosen["port"]), log_path=str(directory / "tunnel.log"),
                                      domain=str(chosen["domain"]))
    server = uvicorn.Server(uvicorn.Config(
        waiting(profile.session_id, Keys(directory).signing()), log_level="warning", access_log=False,
        log_config=None, limit_concurrency=MAX_CONNECTIONS, timeout_keep_alive=IDLE,
        # A head of 8 KiB, so that a stranger's costs no more than that.
        h11_max_incomplete_event_size=8 * 1024, http="h11", ws="none"))

    def ended(why: str) -> None:
        logger.warning("%s; its address is no longer served", why)
        server.should_exit = True

    def asked_to_stop(signum: int, frame: Any) -> None:
        server.should_exit = True
    # From here a SIGTERM is a stop, the tunnel's start included.
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, asked_to_stop)
    publisher = Publisher(profile.session_id, directory, url, supervisor, ended)
    try:
        if supervisor is not None:
            publisher.url = url = supervisor.start()
            if not url:
                publisher.note(state="no tunnel", why=supervisor.last_error or "ngrok did not start")
        publisher.note(state="starting")
        publisher.start()
        if not server.should_exit:
            with contextlib.suppress(KeyboardInterrupt):
                server.run(sockets=[listener])
    finally:
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, signal.SIG_IGN)
        publisher.quit.set()
        publisher.join(timeout=2.0)
        if supervisor is not None:
            supervisor.stop()
        listener.close()
        (directory / RUNNING).unlink(missing_ok=True)
        logcap.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
