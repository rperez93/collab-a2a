"""`python -m collab.proxy_main` — the machine's collab proxy process.

One per user per machine, held by an exclusive lock beside the peer registry:
a second start sees the lock taken and exits 0 at once, naming the holder,
because «already running» is the success the caller wanted.

The proxy owns the machine's one tunnel (see `collab.proxy` for why) and the
`TunnelSupervisor` that keeps it up, and leaves when no live session has been
behind it for `IDLE_EXIT_SECONDS`, taking only the ngrok pid it started.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import logging
import os
import re
import sys
import time
from collections import OrderedDict

from . import own_python
from . import logcap, proxy
from .client import exclusive
from .client.daemon_files import capture_logging_into, setup_logging
from .private_dirs import private_folder

logger = logging.getLogger("collab.proxy")

#: Same cadence as a hub's own tunnel watcher (`server.app.TUNNEL_CHECK_SECONDS`):
#: a free tunnel that ends on its own is noticed within this.
CHECK_SECONDS = 15.0


def _record_ngrok(state: proxy.ProxyState, supervisor) -> None:
    """The ngrok pid we started, with its stamp; 0 when we reuse another's."""
    pid = supervisor.own_pid() if supervisor is not None else 0
    state.ngrok_pid = pid
    state.ngrok_stamp = exclusive.stamp_for(pid).encode() if pid else ""


def _stop_orphaned_ngrok(previous: proxy.ProxyState) -> bool:
    """End the ngrok a previous proxy recorded, if that exact process is alive.

    Only when its stamp — pid, start time and boot — still matches: a pid
    alone may by now belong to anything. It was started in its own session,
    so its group is its own and ending the group cannot reach this process.
    """
    import signal

    if not previous.ngrok_pid or not previous.ngrok_stamp:
        return False
    stamp = exclusive.decode(previous.ngrok_stamp)
    if not stamp or stamp.pid != previous.ngrok_pid or not stamp.ours_to_signal():
        return False
    try:
        if os.getpgid(stamp.pid) != stamp.pid:
            return False        # not the session leader we started; leave it
    except ProcessLookupError:
        return True             # it exited between the stamp check and here
    for sig in (signal.SIGTERM, signal.SIGKILL):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(stamp.pid, sig)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if not stamp.alive():
                logger.warning("stopped an orphaned ngrok (pid %d)", stamp.pid)
                return True
            time.sleep(0.05)
    return not stamp.alive()


#: The most connections the door admits however many descriptors there are.
#: With a hard limit of 1,048,576 the derived budget was 524,224 and memory
#: became the ceiling (~40 KB a held request: about 4 GB before any 503).
MAX_DOOR = 20000

#: Below this many descriptors the door is too small for half-open
#: connections, which limit_concurrency never sees: at soft = hard = 1024 they
#: pinned a core in asyncio's accept loop (review of #119). Said at start.
DESCRIPTOR_FLOOR = 4096

#: Connections kept at most, of those the door admits. To make room for one more every one is looked at: with 20,000
#: that was 9 ms each, and four thousand too many were 36 s of a core. An open feed is one, for every participant of
#: every session on this machine.
KEPT = 4000


def at_the_door(app, crowd):
    """`app` behind the hub's own bound (`server.connections`). Nothing here let go of a connection that says nothing:
    as many as the door admits, from anybody and with no token, answered every session on this machine 503 for as long
    as they stayed (2.5.1).

    WHO IS ASKING ONLY THE HUB KNOWS. A request without a token is a stranger's and makes room first. ONE THAT SHOWS A TOKEN
    IS NOBODY'S EITHER, until the hub has taken it: believed as it was, any word in that header made a member of a stranger.
    The hub refuses it at once, but that answer is read here only when the request has been sent on whole, and a body that
    never comes held its place for `proxy.BODY_IDLE`, 30 s: 120 of them had all of 40 places, and a member 503 for as long
    (shown by a reader of this, 2026-12-27). So it makes room after those without a token and before any that the hub has
    answered. A TOKEN THAT IT TOOK is known here from then on, as a digest: a member's slow upload is a member's from its
    first byte. No number of strangers ends a member's open feed."""
    from .server.connections import CONNECTION, behind_a_proxy
    taken: OrderedDict[bytes, None] = OrderedDict()

    async def door(scope, receive, send) -> None:
        if scope["type"] != "http":
            await app(scope, receive, send)
            return
        shown = next((value for name, value in scope["headers"] if name == b"authorization"), b"")
        which = hashlib.sha256(_session(scope["path"]) + b"\0" + shown).digest() if shown else b""
        if not crowd.admit(scope.get(CONNECTION), "shows a token" if which in taken else "", shows=bool(shown)):
            said = b"this proxy has all the connections it keeps; try again shortly\n"
            await send({"type": "http.response.start", "status": 503, "headers": [
                (b"content-type", b"text/plain"), (b"content-length", str(len(said)).encode()), (b"connection", b"close")]})
            await send({"type": "http.response.body", "body": said})
            return

        async def answered(message) -> None:
            if shown and message["type"] == "http.response.start":
                if message["status"] == 401:
                    taken.pop(which, None)              # removed from its session since
                elif 200 <= message["status"] < 300 and _PROVES.search(scope["path"]):
                    taken[which] = None
                    taken.move_to_end(which)
                    while len(taken) > KNOWN:
                        taken.popitem(last=False)
                    crowd.owned(scope.get(CONNECTION), "shows a token")
            await send(message)
        await app(scope, receive, answered)
    return behind_a_proxy(door, crowd)


#: Tokens that are known here at most: far more than the participants of a machine's sessions, and 64 bytes each.
KNOWN = 4096

#: An answer that only a participant gets: any of the extension's but the four that anybody may ask, and A2A's. NOT THE AGENT
#: CARD: the hub gives it to whoever asks and never looks at the token that comes with it.
_PROVES = re.compile(r"/ext/collab/v1/(?!(?:join|health|compatibility|identity)$)|/a2a$")


def _session(path: str) -> bytes:
    """Whose token it is: the same words mean nothing to another session."""
    return b"/".join(path.encode("utf-8", "surrogatepass").split(b"/")[1:3]) if path.startswith("/s/") else b""


def descriptor_budget(resource_module=None) -> tuple[int, int]:
    """Raise the soft descriptor limit as far as the system allows, and return
    `(connections the door admits, descriptors now available)`.

    Each proxied request costs two descriptors, so at the common soft default
    of 1,024 about 500 held requests exhausted the process long before a fixed
    limit_concurrency could engage (review of #119). Admit half, less a margin.

    DESCENDING ATTEMPTS, because macOS reports an infinite hard limit yet
    refuses anything above kern.maxfilesperproc: one attempt at 65,536 failed
    there and left the budget at 64 connections for every session on the Mac.
    """
    import resource as default_resource

    resource = resource_module or default_resource
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    ceiling = hard if hard != resource.RLIM_INFINITY else 1 << 20
    for want in (ceiling, 65536, 24576, 10240, 4096):
        if want <= soft or want > ceiling:
            continue
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))
        except (ValueError, OSError):
            continue
        soft = want
        break
    return max(64, min(MAX_DOOR, soft // 2 - 64)), soft


class _OnceEvery(logging.Filter):
    """Let one record per message through every `seconds`; count the rest.

    For uvicorn's accept-loop errors: under descriptor exhaustion it logged the
    same line 129,086 times in ten seconds."""

    def __init__(self, seconds: float = 10.0) -> None:
        super().__init__()
        self.seconds = seconds
        self._last: dict[str, float] = {}
        self._held: dict[str, int] = {}

    def filter(self, record: logging.LogRecord) -> bool:
        key = record.getMessage()[:120]
        now = time.monotonic()
        if now - self._last.get(key, float("-inf")) < self.seconds:
            self._held[key] = self._held.get(key, 0) + 1
            return False
        held = self._held.pop(key, 0)
        if held:
            record.msg = f"{record.msg} (and {held} more like it)"
        self._last[key] = now
        return True


def lock_root() -> "os.PathLike[str]":
    root = proxy.state_dir() / "proxy"
    private_folder(root)
    return root


async def _supervise(server, supervisor, routes: proxy.Routes,
                     state: proxy.ProxyState, idle_exit: float) -> None:
    """Idle is looked at every second, the tunnel every CHECK_SECONDS.

    ONE CADENCE FOR BOTH made the idle exit late by up to two tunnel checks —
    30 s with a tunnel, whatever `--idle-exit` said."""
    idle_since: float | None = None
    tunnel_due = time.monotonic() + CHECK_SECONDS
    while not server.should_exit:
        await asyncio.sleep(1.0)
        if supervisor is not None and time.monotonic() >= tunnel_due:
            tunnel_due = time.monotonic() + CHECK_SECONDS
            url, _changed = await asyncio.to_thread(supervisor.ensure)
            pid_before = state.ngrok_pid
            _record_ngrok(state, supervisor)
            if (url != state.public_url or state.ngrok_pid != pid_before
                    or state.error != supervisor.last_error):
                state.public_url = url
                state.error = supervisor.last_error
                state.save()
                logger.warning("public address is now %s", url or "(none)")
        if proxy.live_sessions(routes):
            idle_since = None
        elif idle_since is None:
            idle_since = time.monotonic()
        elif time.monotonic() - idle_since >= idle_exit:
            logger.info("no live session for %.0f s; leaving", idle_exit)
            server.should_exit = True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="collab.proxy_main")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-tunnel", action="store_true")
    parser.add_argument("--domain", default="")
    parser.add_argument("--primary", default="")
    parser.add_argument("--idle-exit", type=float, default=proxy.IDLE_EXIT_SECONDS)
    args = parser.parse_args(argv)

    # THE SAME CAP AS THE HUB AND THE DAEMON (#139). `proxy.log` is the
    # proxy's stderr, opened by whoever spawned it and trimmed only then; with
    # a bare `basicConfig` every line went straight to it, so a proxy left up
    # for days — it serves every session on the machine — grew it without
    # bound. `setup_logging` puts the handlers behind the queue (and sets the
    # level outright, since `basicConfig` alone drops it when a handler
    # exists); `capture_logging_into` swaps the stderr handler for a capped
    # one; the watcher trims what still reaches raw stderr, and the tunnel's
    # own log, which its collector already writes under the cap.
    setup_logging()
    watcher = logcap.watch(proxy.log_path(), proxy.state_dir() / "proxy-ngrok.log")
    capture_logging_into(proxy.log_path())

    lock = exclusive.DaemonLock(lock_root())
    if not lock.acquire():
        if watcher is not None:
            watcher.stop()
        held = proxy.ProxyState.load()
        print(f"collab proxy already running (pid {held.pid}, port {held.port})")
        return 0

    import uvicorn

    from .config import ngrok_domain
    from .server.tunnel import TunnelSupervisor, free_port

    port = args.port or free_port()
    routes = proxy.Routes()
    # EXPLICIT ONLY, AND NEVER OVER ANOTHER SESSION: see `proxy.claim_primary`.
    if args.primary:
        holder = proxy.claim_primary(args.primary)
        if holder != args.primary:
            logger.warning("the primary session stays %s; %s asked for it and "
                           "was refused", holder, args.primary)
    state = proxy.ProxyState.load()
    state.pid, state.port, state.started_at = os.getpid(), port, time.time()
    state.stamp = exclusive.stamp_for(os.getpid()).encode()
    from . import __version__
    state.version = __version__

    # AN ORPHANED NGROK FROM A PROXY THAT DIED HARD. It runs in its own session
    # so it outlives a SIGKILLed proxy, keeps the account's one endpoint (the
    # new tunnel then fails with ERR_NGROK_334), and forwards the public domain
    # to the OLD loopback port — whatever binds that port next is published.
    # Stopped here by its recorded stamp, never by name.
    _stop_orphaned_ngrok(proxy.ProxyState.load())

    supervisor = None
    if not args.no_tunnel:
        supervisor = TunnelSupervisor(
            port, log_path=str(proxy.state_dir() / "proxy-ngrok.log"),
            domain=args.domain or ngrok_domain() or None)
        supervisor.start()
        if supervisor.last_error:
            logger.warning("tunnel did not start: %s", supervisor.last_error)
    state.public_url = supervisor.public_url if supervisor else ""
    state.error = supervisor.last_error if supervisor else ""
    _record_ngrok(state, supervisor)
    state.save()

    door, descriptors = descriptor_budget()
    state.descriptors = descriptors
    state.save()
    if descriptors < DESCRIPTOR_FLOOR:
        logger.warning(
            "only %d file descriptors are available (hard limit); half-open "
            "connections can exhaust them — raise `ulimit -Hn` to at least %d",
            descriptors, DESCRIPTOR_FLOOR)
    from .server.connections import Crowd
    crowd = Crowd(min(door, KEPT))
    config = uvicorn.Config(at_the_door(proxy.build_app(routes), crowd), host="127.0.0.1", port=port,
                            interface="asgi3", proxy_headers=False, http=crowd.protocol, ws="none",
                            log_level="warning", lifespan="on",
                            # Or uvicorn gives its loggers their own stderr
                            # handlers, which write `proxy.log` around the cap
                            # — the path that logged one line 129,086 times in
                            # ten seconds (`_OnceEvery`). Without a config they
                            # propagate to the root logger, behind the cap.
                            log_config=None,
                            # A ceiling at the door derived from the real
                            # descriptor limit, so a flood is refused with 503
                            # before the process runs out of descriptors.
                            # A QUARTER OVER what is kept: `Crowd` lets an eighth stand
                            # until the next one comes, and that next one was itself the
                            # one too many here: a member's first request after a burst
                            # had 503. A silent one costs one descriptor, and door is
                            # reckoned at two.
                            limit_concurrency=door + door // 4)
    for name in ("uvicorn.error", "uvicorn", "asyncio"):
        logging.getLogger(name).addFilter(_OnceEvery())
    server = uvicorn.Server(config)

    async def run() -> None:
        watcher = asyncio.create_task(
            _supervise(server, supervisor, routes, state, args.idle_exit))
        try:
            await server.serve()
        finally:
            watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watcher

    try:
        asyncio.run(run())
    finally:
        if supervisor is not None:
            supervisor.stop()     # only the ngrok we started; see own_pid()
        # Leave a state that says nobody is serving, rather than a pid that the
        # next boot may hand to an unrelated process.
        state.pid, state.public_url, state.stamp = 0, "", ""
        state.ngrok_pid, state.ngrok_stamp = 0, ""
        with contextlib.suppress(OSError):
            state.save()
        lock.release()
        # The last lines — why it left — may still be queued for the capped
        # writer. Bounded (`logcap.FLUSH_WAIT`), as the daemon does; FIRST,
        # since they matter more than the watcher, which shares what is left.
        stop_at = time.monotonic() + logcap.FLUSH_WAIT
        logcap.flush()
        if watcher is not None:
            watcher.stop(max(0.0, stop_at - time.monotonic()))
    return 0


if __name__ == "__main__":
    own_python.restore()
    sys.exit(main())
