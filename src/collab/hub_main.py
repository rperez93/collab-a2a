"""The detached hub process: ``python -m collab.hub_main <session_id>``.

Owns the tunnel as well as the server, so shutting the hub down takes the
public URL with it rather than leaving a dangling tunnel — and so a tunnel that
dies on its own can be brought back without disturbing the session.
"""

from __future__ import annotations

import contextlib
import logging
import os
import signal
import sys
import threading
from pathlib import Path

import uvicorn

from . import __version__, diagnostics, logcap, owner as ownership, peers
from .client.daemon_files import DaemonPaths, capture_logging_into, setup_logging
from .config import follow_agent_enabled
from .server.app import create_app
from .server.session import STARTING, HubConfig, hub_listens, record_lock, update_fields
from .server.store import Store
from .config import repo_for_home
from .server.tunnel import TunnelSupervisor

logger = logging.getLogger(__name__)

#: Well inside :data:`collab.peers.STALE_AFTER`, so a missed beat or two costs
#: nothing. The hub is the authority on whether the session can be joined, so
#: it must not depend on the listener to stay visible.
REGISTRY_REFRESH = 30.0


def remember_url(cfg: HubConfig, supervisor: TunnelSupervisor | None,
                 url: str, address_changed: bool) -> None:
    """Persist a public address, and the process serving it, so `collab url`
    and `collab kill` both stay correct.

    MODULE LEVEL, and `address_changed` is REQUIRED. Written as a closure inside
    `main` this could only be tested by asserting on its source text, which pins
    the signature and nothing else — and the flag had a default, which is what
    let a relaunch on a reserved domain be logged as an address that moved. A
    parameter nobody can forget is better than a default nobody notices.
    """
    # A relaunched tunnel is a different process, whether or not it came back on
    # the same address — and it is the process `collab kill` needs. Stamped
    # here, by the one code that knows which pid that is.
    cfg.record_tunnel(supervisor.own_pid() if supervisor else 0)
    # ONLY THE FOUR KEYS THIS OWNS. A whole-object save races `collab url
    # --rotate` on a running hub and loses whichever invite was written first;
    # see `session.update_fields`.
    # tunnel_error TOO: a tunnel that has come back is no longer failing, and
    # a stale reason left on disk would be printed by the next `collab host`.
    update_fields(cfg.dir, public_url=url, pid=os.getpid(),
                  tunnel_pid=cfg.tunnel_pid, tunnel_stamp=cfg.tunnel_stamp,
                  tunnel='proxy' if getattr(supervisor, 'shared', False) else 'ngrok',
                  tunnel_error="")
    if address_changed:
        logger.warning("tunnel came back on a new address: %s", url)
    else:
        # A NEW PROCESS ON THE SAME ADDRESS, which is what a reserved domain
        # gives. Saying it moved would be false in the one log troubleshooting
        # sends people to.
        logger.info("tunnel relaunched on the same address")


def claim_port(cfg: HubConfig):
    """Bind the hub's listening socket now: the recorded port, or — if it is
    taken — a fresh one, recorded in hub.json for `collab host` to follow.

    ONE RETRY. The fault was the gap between choosing a port and binding it, in
    two processes, and that gap is gone. NOT EVERY ONE IS: a port that is bound
    is not yet held against others until it is listened on. Two hubs given one
    port within an instant can both bind it; the second to listen dies and says
    so (review R27-1). Anything but «in use» (a bad address, no permission) is
    not retried.
    """
    import errno
    import socket as sockets
    host = cfg.bind if cfg.bind not in ("", "*") else "0.0.0.0"
    family = sockets.AF_INET6 if ":" in host else sockets.AF_INET

    def bound(port: int):
        # TCP BY NAME: asyncio turns Nagle's delay off only for a socket that says
        # it is one. Unsaid, an answer in two writes waited for the other side's
        # delayed acknowledgement: 44 ms where it takes 1.
        sock = sockets.socket(family, sockets.SOCK_STREAM, sockets.IPPROTO_TCP)
        try:
            sock.setsockopt(sockets.SOL_SOCKET, sockets.SO_REUSEADDR, 1)
            sock.bind((host, port))
            # BOUND, NOT LISTENING. Listening now would accept connections
            # long before uvicorn serves them: `collab host`'s first health
            # probe then sat in the backlog until the hub was up, and was
            # answered with the record it had read BEFORE the hub wrote its
            # tunnel result — so a refused tunnel's reason went unprinted.
            # A bound socket that is not listening refuses, as no socket did;
            # asyncio calls listen() when uvicorn starts serving on it.
            return sock
        except BaseException:
            sock.close()
            raise

    def by_number(sock):
        """THE ADDRESS, where a name was given: `collab host` and every guest asked the name again, had its IPv6 address
        first where it has one, and nobody of ours is on that (review R27b-2)."""
        import ipaddress
        try:
            ipaddress.ip_address(host.split("%")[0])
        except ValueError:
            cfg.bind = sock.getsockname()[0]
            update_fields(cfg.dir, bind=cfg.bind)
        return sock

    told, cfg.port_untold = not getattr(cfg, "port_untold", False), False
    try:
        sock = bound(cfg.port)
        if not told:
            update_fields(cfg.dir, port_untold=False)
        return by_number(sock)
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE:
            raise
        taken = cfg.port
    sock = bound(0)
    cfg.port = int(sock.getsockname()[1])
    if told:
        cfg.port_was = cfg.port_was or taken            # the one that people were told, however often it moves
    logger.warning("port %s was taken before the hub could bind it; listening on %s",
                   taken, cfg.port)
    # Recorded at once, not with the hub's later save: `collab host` is
    # polling hub.json's local_url while it waits, and follows it here.
    update_fields(cfg.dir, port=cfg.port, port_was=cfg.port_was, port_untold=False)
    return by_number(sock)


def say_it_listens(cfg: HubConfig) -> None:
    """This process, in the record, as the hub that listens (`session.hub_listens`)."""
    from .client import exclusive
    mine = exclusive.stamp_for().encode()
    update_fields(cfg.dir, pid=os.getpid(), pid_stamp=mine, ready_stamp=mine, port=cfg.port, bind=cfg.bind)


class RegistryHeartbeat:
    """Keeps this hub's peer record fresh for as long as it is serving.

    The record carries the live invite, so it is also how another agent on this
    machine joins without a link. It is refreshed rather than written once
    because a record that stops being refreshed is treated as a dead process
    and pruned — which is right, and is why the living have to keep saying so.
    """

    def __init__(self, cfg: HubConfig, interval: float = REGISTRY_REFRESH):
        self.cfg = cfg
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        #: The agent that started this hub, if one could be named. See
        #: `collab.owner` — and note that a hub outliving its agent costs more
        #: than a listener does: it goes on advertising a joinable session and
        #: holding an ngrok tunnel open for a room whose host has gone.
        self.following = ownership.Follower(ownership.from_env())
        self._said_missing = False

    def beat(self) -> None:
        # Re-read: the invite changes on resume, and the public URL changes
        # whenever the tunnel comes back on a new address.
        latest = HubConfig.load(self.cfg.session_id, self.cfg.home) or self.cfg
        # AND THAT IT LISTENS, which it does whenever this runs (`_Server`): a whole save
        # by another process may have put an older word back.
        if self.cfg.pid == os.getpid() and not hub_listens(latest):
            say_it_listens(self.cfg)
        try:
            peers.announce(
                session_id=latest.session_id, name=latest.host_name, role="host",
                url=latest.public_url or latest.local_url,
                local_url=latest.local_url,
                repo=str(repo_for_home(latest.home)), home=latest.home,
                invite=latest.invite, host_name=latest.host_name,
                pid=os.getpid(),
            )
        except OSError as exc:
            logger.warning("could not refresh the peer record: %s", exc)

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.beat()
            # The hub has no heartbeat of its own — uvicorn owns the main
            # thread — so the one loop it does have carries the housekeeping.
            # Both of these rate-limit themselves, so a thirty-second beat does
            # not mean a sample every thirty seconds.
            diagnostics.sample_memory()
            diagnostics.sweep()
            # ON THIS LOOP'S OWN CLOCK, which is the coarsest thing about it:
            # the grace period is checked every `interval`, so a hub stops
            # somewhere between the grace and the grace plus one beat. Thirty
            # seconds of slack on two minutes is not worth a second timer.
            self._follow_the_agent()
            self._stop.wait(self.interval)

    def _follow_the_agent(self) -> None:
        """Stop the hub once the agent that started it has been gone a while.

        BY SIGNALLING OURSELVES, and that is deliberate rather than lazy.
        uvicorn owns the main thread and installs its own handler for SIGTERM,
        so this is the one route that ends the server the way `collab kill`
        does — the same graceful shutdown, the same `finally` in `main` putting
        the tunnel and the store away. Reaching into uvicorn from a thread it
        does not know about would be a second shutdown path to keep correct.
        """
        if not follow_agent_enabled():
            return
        state = self.following.look(
            ownership.recorded(self.cfg.home, self.cfg.session_id),
            keep=ownership.kept(self.cfg.dir))
        if state in ("unowned", "following"):
            if self._said_missing and state == "following":
                logger.warning("the host's agent is back; carrying on")
                diagnostics.log("owner_returned")
                self._said_missing = False
            return
        if not self._said_missing:
            self._said_missing = True
            logger.warning("the agent hosting this session is gone; stopping"
                           " in %ds unless it comes back",
                           int(self.following.waiting()))
            diagnostics.log("owner_lost", stopping_in=int(self.following.waiting()))
        if state == "gone":
            logger.warning("stopping the hub: its agent has been gone for %ds",
                           int(self.following.grace))
            diagnostics.log("stop", why="orphaned",
                            after=int(self.following.grace))
            os.kill(os.getpid(), signal.SIGTERM)

    def start(self) -> None:
        self.beat()
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="collab-registry")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        # Stop advertising a hub that is no longer listening.
        try:
            peers.withdraw(self.cfg.session_id, os.getpid())
        except OSError:
            pass


class _Server(uvicorn.Server):
    """uvicorn's, and the word to `collab host` that it listens (`HubConfig.ready_stamp`)."""

    def __init__(self, record: HubConfig, registry: RegistryHeartbeat, config: uvicorn.Config) -> None:
        super().__init__(config)
        self.record, self.registry = record, registry

    async def startup(self, sockets=None) -> None:
        await super().startup(sockets=sockets)
        if self.started:
            say_it_listens(self.record)
            # NOW, and not before: the registry names a hub that listens.
            self.registry.start()


def asks_for_primary(cfg) -> bool:
    """Whether this attach asks for the bare domain: when asked (--primary,
    or a primary it already holds), or on the first attach of a session that
    published the root before, so its pre-proxy links keep reaching it. A
    session born on the proxy never claims it automatically."""
    return bool(cfg.proxy_primary or (not cfg.proxy_seen and cfg.root_published))


def record_attach(cfg, won: bool, refused_by: str = "") -> None:
    """Remembered either way: the automatic claim is a first-attach rule, and
    a primary we won is recorded so a revived hub asks for it again."""
    cfg.proxy_primary = won
    cfg.proxy_seen = True
    cfg.proxy_claim_refused = refused_by


def main() -> int:
    setup_logging()
    if len(sys.argv) < 2:
        print("usage: python -m collab.hub_main <session_id>", file=sys.stderr)
        return 2

    cfg = HubConfig.load(sys.argv[1], os.environ.get("COLLAB_HOME"))
    if cfg is None:
        print(f"no such session: {sys.argv[1]}", file=sys.stderr)
        return 1

    # ONE HUB PER SESSION, enforced by the hub itself (T_60789ecd1e22). A
    # resume and a daemon revive could each start one, and hub.json then named
    # only the last. Taken before this process writes its pid, so a second hub
    # leaves the record of the first alone and simply goes.
    from .client import exclusive
    hub_lock = exclusive.DaemonLock(cfg.dir, name=exclusive.HUB_LOCK_FILE)
    # A hub that was just stopped holds the lock until it has finished exiting:
    # wait a bounded few seconds for the recorded one to go, then ask ONCE
    # (acquire hands a refused descriptor to a wait of its own; never loop it).
    import time
    before = HubConfig.load(cfg.session_id, cfg.home)
    settle = time.monotonic() + 5
    while (before is not None and before.pid != os.getpid() and before.hub_stamp().alive()
           and time.monotonic() < settle):
        time.sleep(0.1)
    try:
        if not hub_lock.acquire():
            from .server.session import lock_holder
            holder = lock_holder(cfg)
            logging.getLogger("collab.hub").warning(
                "another hub already runs session %s (pid %s); this one exits",
                cfg.session_id, holder.pid if holder else "unknown")
            return 0
    except exclusive.UnsupportedPlatform:
        pass  # no lock to take here (native Windows): run as before
    else:
        # The lock names its holder by Stamp, so kill and revive can find the
        # hub that runs even when hub.json still names one that lost.
        hub_lock.note(exclusive.stamp_for().encode())

    # THE FIRST THING THIS HUB WRITES, as soon as the session is its own. Brought
    # back by the listener of an older collab, which writes nothing of it, it was
    # taken for an older hub until its tunnel was up (review R27c-1).
    cfg.ready_stamp = STARTING
    update_fields(cfg.dir, ready_stamp=STARTING)

    # THE PORT, HELD FROM HERE ON. `collab host` chose it with `free_port()`
    # and let it go; on a machine starting many hubs another process could
    # take it in the gap, and uvicorn then died on «address already in use»
    # (a full-run failure: «the hub did not come up»). Bound now, before the
    # tunnel or the app is told the port, and handed to uvicorn as a socket.
    try:
        listener = claim_port(cfg)
    except (OSError, OverflowError) as exc:             # OverflowError: a number that is no port
        logger.error("could not listen on %s:%s: %s", cfg.bind, cfg.port, exc)
        return 1

    cfg.pid = os.getpid()
    # BOTH of the files this process and its children write to, capped while
    # they run. `ngrok.log` had no cap at all — ngrok's stdout, appended to for
    # as long as the tunnel stays up, 224 KB in a live session's first hour —
    # and `hub.log` was capped only when the next hub was spawned. The same
    # directory `collab host` and the daemon's restart open `hub.log` in.
    logcap.watch(DaemonPaths(cfg.dir).root / "hub.log", cfg.dir / "ngrok.log")
    # Capped at write time as well; see daemon_main. ngrok's own output never
    # reaches `ngrok.log` but through a capped collector (server/tunnel.py).
    capture_logging_into(DaemonPaths(cfg.dir).root / "hub.log")
    # The SAME directory the daemon writes into, and one file per day shared
    # between them — a fault is nearly always a conversation between the two
    # processes, and two files would have to be interleaved by hand before
    # anybody could read it as one.
    diagnostics.begin(cfg.dir, "hub")
    diagnostics.sweep(force=True)
    # The session's own record decides as well as the environment: a hub the
    # daemon revives does not inherit `collab host`'s environment, and must not
    # publish a session its host chose to keep local (`HubConfig.no_tunnel`).
    tunnel_wanted = (os.environ.get("COLLAB_NO_TUNNEL") != "1"
                     and not cfg.no_tunnel)
    diagnostics.log("start", version=__version__, tunnel=tunnel_wanted)

    supervisor = None
    if tunnel_wanted:
        from .config import proxy_mode
        from .proxy_host import SharedProxy, use_proxy
        if use_proxy(cfg.tunnel_mode, proxy_mode()):
            # THE FIRST ATTACH CLAIMS THE BARE DOMAIN, if nobody holds it. A
            # link handed out before the proxy is the domain's ROOT with the
            # invite in the fragment — it names no session (2.1.2's links carry
            # no `/s/<id>`), so the only way it still reaches its session is for
            # that session to be the primary. With the proxy now the default,
            # the session that owned the domain is the one moving onto it, and
            # it must not need `--primary` for its guests' links to keep
            # working. Never taken from a recorded holder (`claim_primary` is
            # first-come and sticky), and asked once: a session that attached
            # before and is not primary stays so.
            supervisor = SharedProxy(cfg.session_id, domain=cfg.domain,
                                     primary=asks_for_primary(cfg))
        else:
            supervisor = TunnelSupervisor(
                cfg.port,
                log_path=str(cfg.dir / "ngrok.log"),
                domain=cfg.domain or None,
            )
        supervisor.start()

    if getattr(supervisor, 'shared', False):
        record_attach(cfg, bool(supervisor.primary), getattr(supervisor, 'primary_holder', '') or '')
    if supervisor is not None and supervisor.public_url:
        cfg.public_url = supervisor.public_url
        cfg.tunnel = "proxy" if getattr(supervisor, 'shared', False) else "ngrok"
        from .server.session import published_root
        if published_root(cfg):
            cfg.root_published = True  # its own tunnel serves the root: remembered
        # Only what we started: a tunnel we merely reused belongs to whoever
        # launched it, and stopping it would be taking something that is not
        # ours.
        cfg.record_tunnel(supervisor.own_pid())
        cfg.tunnel_error = ""
    else:
        cfg.public_url = ""
        cfg.tunnel = "proxy" if getattr(supervisor, 'shared', False) else "none"
        cfg.record_tunnel(0)
        # ngrok's reason, for `collab host` to print — it reads this file.
        cfg.tunnel_error = supervisor.last_error if supervisor is not None else ""
        if cfg.tunnel_error:
            logger.warning("tunnel did not start: %s", cfg.tunnel_error)
    # Written before serving so `collab host` can print the real URL.
    # THE LINK AS IT IS NOW: this object was loaded before the tunnel came up, and a link rotated
    # meanwhile was taken back, `collab url` then printed the retired one (review R27d-2).
    with record_lock(cfg.dir):
        if (now := HubConfig.load(cfg.session_id, cfg.home)) is not None:
            cfg.invite = now.invite
        cfg.save()

    def on_url(url: str, address_changed: bool) -> None:
        remember_url(cfg, supervisor, url, address_changed)

    store = Store(cfg.db_path)
    app = create_app(
        store=store,
        session_id=cfg.session_id,
        host_name=cfg.host_name,
        public_url=cfg.public_url or cfg.local_url,
        local_url=cfg.local_url,
        local_tls_config=cfg,
        title=cfg.title,
        supervisor=supervisor,
        on_url_change=on_url,
    )
    registry = RegistryHeartbeat(cfg)                   # begun when the hub listens (`_Server`)
    try:
        # `log_config=None`: uvicorn's default config gives its loggers their
        # own stderr handlers, which write the log file directly and around
        # the write-time cap. Without one they propagate to the root logger,
        # which is behind the queue and the capped handler.
        from .server.connections import Crowd, behind_a_proxy, limit
        crowd = Crowd(limit())
        server = _Server(cfg, registry, uvicorn.Config(behind_a_proxy(app, crowd), host=cfg.bind, port=cfg.port,
                                               interface="asgi3", proxy_headers=False,
                                               # NO WEBSOCKETS: nothing here speaks them, and one
                                               # that was refused left its place taken (R32-5).
                                               http=crowd.protocol, ws="none",
                                               log_level="warning", access_log=False,
                                               log_config=None))
        app.state.connections = crowd
        from .proxy_main import LOUD, _OnceEvery
        for name in LOUD:
            logging.getLogger(name).addFilter(_OnceEvery())
        # AS `uvicorn.run` DID AROUND IT, which takes no socket: a Ctrl-C is a stop and
        # no crash, and a start that failed ends the process with its code.
        with contextlib.suppress(KeyboardInterrupt):
            server.run(sockets=[listener])
        if not server.started:
            raise SystemExit(3)
    except BaseException as exc:            # noqa: BLE001
        # Re-raised immediately: this changes nothing about how the hub dies,
        # it only leaves a line saying that it died rather than was stopped.
        # From outside, a hub that crashed and a hub somebody killed look
        # identical — a gone process and a session nobody can join.
        diagnostics.exception("hub", exc, event="crash")
        diagnostics.flush()             # the process is going; see URGENT
        raise
    finally:
        registry.stop()
        if supervisor is not None:
            supervisor.stop()
        store.close()
        diagnostics.log("stop")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
