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
import time
from pathlib import Path

import uvicorn

from . import own_python
from . import __version__, diagnostics, foreign_log, logcap, owner as ownership, peers
from .client.daemon_files import DaemonPaths, capture_logging_into, end_logging, setup_logging
from .config import follow_agent_enabled, of_a_program
from .server import whole
from .server.app import create_app
from .server.session import (STARTING, HubConfig, InviteBusy, hub_listens, invite_on_disk,
                             reconcile_invite, save_keeping_invite,
                             update_fields)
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


#: The listening socket's backlog until uvicorn serves on it: uvicorn's own
#: default.
BACKLOG = 2048


def claim_port(cfg: HubConfig):
    """Bind the hub's listening socket now: the recorded port, or — if it is
    taken — a fresh one, recorded in hub.json for `collab host` to follow.

    AND BEFORE EITHER, THE ONE ITS GUESTS KNOW, where it had to leave that: once moved it stayed, and whoever had the
    old address stayed «reconnecting» although nobody was on it any more.

    ONE RETRY. The fault was the gap between choosing a port and binding it, in
    two processes. A port the kernel assigns on `bind(port 0)` is this socket's
    from then on, so a second retry could only meet the same answer. HELD FROM
    HERE ON, because it listens at once: where two hubs bind one port in the same
    instant, the second is refused at its `listen`, here, and takes another.
    Anything but «in use» (a bad address, no permission) is not retried.
    """
    import errno
    import socket as sockets
    from .server.unheard import give_up_on_silence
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
            # LISTENING AT ONCE (review H7). Bound but not listening, the port
            # was not held: two sockets that both set SO_REUSEADDR may bind the
            # same address while neither listens, so two hubs given the same
            # port both «claimed» it and the loser died in uvicorn's start-up —
            # as a crash, and was revived. A LISTENING socket excludes a second
            # binder. The early health probe this used to avoid (a connection
            # sitting in the backlog, answered with the record read before the
            # tunnel result) is answered another way: the hub records
            # `ready_pid` once its start-up has run, and `collab host` waits
            # for that before it probes.
            give_up_on_silence(sock)
            sock.listen(BACKLOG)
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
    from .server.session import a_port
    if (known := a_port(getattr(cfg, "port_was", 0))) and known != cfg.port:
        with contextlib.suppress(OSError):
            sock = bound(known)
            cfg.port, cfg.port_was = known, 0
            logger.info("back on port %s, which its guests know", known)
            update_fields(cfg.dir, port=known, port_was=0, port_untold=False)
            return by_number(sock)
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


def save_at_start(cfg: HubConfig) -> None:
    """The hub's one whole-object save, keeping whatever invite hub.json holds NOW.

    `cfg` was loaded before the tunnel came up, which can take seconds, and a
    rotation inside them (`collab url --rotate`, a second resume) was reverted
    by a plain whole-object save — hub.json back on the retired invite, the
    database on the new one. `save_keeping_invite` takes the invite lock for it.

    A holder stuck past the bound is NOT a reason to stop serving: the plain
    save this replaced never waited on anybody, and a hub that dies here takes
    every member's session down over a link. So: re-read the one field rotation
    owns and save without the lock. The narrow race the lock closes reopens for
    this one write, which is exactly the old behaviour.
    """
    try:
        save_keeping_invite(cfg)
    except InviteBusy as exc:
        logger.warning("%s; saving without it", exc)
        cfg.invite = invite_on_disk(cfg.dir) or cfg.invite
        cfg.save()


def say_it_listens(cfg: HubConfig) -> None:
    """This process, in the record, as the hub that serves (`session.hub_listens`)."""
    from .client import exclusive
    from .server.session import invite_lock
    mine = exclusive.stamp_for().encode()
    # UNDER THE LOCK A ROTATION WRITES IN: each reads the file, changes its own and writes the whole, and between the two
    # the other's was lost, once in 24 starts with a link rotated without a pause.
    held = contextlib.ExitStack()
    with contextlib.suppress(InviteBusy):
        held.enter_context(invite_lock(cfg.dir))
    with held:
        update_fields(cfg.dir, pid=os.getpid(), pid_stamp=mine, ready_pid=os.getpid(), ready_stamp=mine, port=cfg.port, bind=cfg.bind)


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
        #: Set when the hub has said that it serves (`main`): the beat begins before.
        self.serves = False

    def beat(self) -> None:
        # Re-read: the invite changes on resume, and the public URL changes
        # whenever the tunnel comes back on a new address.
        latest = HubConfig.load(self.cfg.session_id, self.cfg.home) or self.cfg
        # AND THAT IT SERVES, once it does: a whole save by another process may have put
        # an older word back. `say_it_listens` has set `serves` by then, and not before.
        if self.serves and not hub_listens(latest):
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
            if self.serves:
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
            global _STOP_WHY
            _STOP_WHY = "owner_gone"
            os.kill(os.getpid(), signal.SIGTERM)

    def start(self) -> None:
        # NO ENTRY YET: the registry names a hub that serves (`it_serves`). One that was still starting, or whose
        # start then failed, was offered to everybody on this machine as one to join.
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="collab-registry")
        self._thread.start()

    def it_serves(self) -> None:
        self.serves = True
        self.beat()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        # Stop advertising a hub that is no longer listening.
        try:
            peers.withdraw(self.cfg.session_id, os.getpid())
        except OSError:
            pass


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
    foreign_log.bind()
    if len(sys.argv) < 2:
        print("usage: python -m collab.hub_main <session_id>", file=sys.stderr)
        return 2

    cfg = of_a_program(lambda: HubConfig.load(sys.argv[1], os.environ.get("COLLAB_HOME")))
    if cfg is None:
        print(f"no such session: {sys.argv[1]}", file=sys.stderr)
        return 1
    from .server.session import says_whether_local
    silent = not says_whether_local(cfg)            # asked before anything below can write the default there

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
        _STARTING["lock_held"] = True

    # MAY THIS MACHINE STILL HOST THE SESSION? (H6.6) Asked here, under the lock
    # and before a port, a tunnel or a registry record: every way a hub is
    # started comes through this line – a resume, a daemon reviving it, a
    # person – and a second hub for a session that moved is stopped at it.
    from .server import host_role
    try:
        role = host_role.settle(cfg)
    except host_role.Unreadable as exc:
        logger.error("%s", exc)
        return 1
    if role.over:
        logger.warning("%s", role.said)
        host_role.retire(cfg, role)
        return 0

    from .private_dirs import close_session_files
    if closed := close_session_files(cfg.dir):
        logger.info("%d files of this session were open to others of this machine by their own mode, and are closed", closed)

    # THE FIRST THING THIS HUB WRITES, as soon as the session is its own. Brought back by the listener of an older collab,
    # which writes nothing of it, it was taken for an older hub until it had claimed a port, and `collab resume` went to
    # the one on record, whoever had that by then (review R27c-1).
    cfg.ready_stamp = STARTING
    update_fields(cfg.dir, ready_stamp=STARTING)

    # THE INVITE hub.json NAMES MUST BE ONE THE DATABASE KNOWS. A rotation that
    # died between its database commit and its hub.json write left a link that
    # opens nothing, and a hub the daemon revives never rotates — so without
    # this the session stayed unjoinable, and advertised the dead link to the
    # machine every heartbeat, until somebody thought to `collab url --rotate`.
    # Only the hub that won hub.lock asks: a loser is on its way out.
    try:
        if reconcile_invite(cfg):
            logger.warning("hub.json named an invite the database did not "
                           "know (a rotation interrupted half way); minted a "
                           "fresh one — `collab url` prints it")
    except Exception as exc:                # noqa: BLE001
        # Never a reason not to serve: members hold their own tokens, and
        # the next rotation repairs the invite as well as this would.
        logger.warning("could not check the invite against the database: %s", exc)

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

    # FROM HERE THIS PROCESS IS THE SESSION'S HUB (the lock and the port are
    # its), and a stop is a stop. Until uvicorn installs its own handler —
    # through the app's construction, the tunnel, the registry — a SIGTERM
    # used to end the process by the default action with nothing recorded, and
    # the host's daemon then revived a hub somebody had stopped. Recorded here
    # and exited cleanly; the serving handler below replaces this one.
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(ValueError, OSError):
            signal.signal(sig, lambda signum, frame: _stopped_while_starting(cfg))
    # THIS HUB RUNS NOW, so no «stopped on purpose» record stands (review
    # H16, C17). Only `spawn_hub` cleared it, from the parent, and a
    # predecessor still exiting wrote its record AFTER that clear; a hub
    # started any other way carried an old record on its whole-object save. A
    # hub left marked «stopped» while running was never revived after a crash.
    cfg.stopped = None
    from .server.session import update_fields as _update_fields
    _update_fields(cfg.dir, stopped=None)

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
    # ONE FROM BEFORE 2.2.0 DOES NOT SAY, and the default reads as «published». `collab host` and `collab resume` ask, and
    # write the answer; a listener that brings its hub back can ask nobody, and put a session on the internet that was
    # hosted `--no-tunnel`. So it goes by whether there was a tunnel, or an attempt at one, and that is then on record:
    # local, where there was none, with the way to publish it in what those two commands say.
    if silent:
        cfg.no_tunnel = not (cfg.public_url or cfg.tunnel_error or cfg.tunnel not in ("", "none"))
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
        # NAMED BEFORE IT STARTS ANYTHING (F11): a stop in the start window
        # ends what this supervisor started, and a stop DURING `start()` finds
        # the child by walking this process's own children.
        _STARTING["supervisor"] = supervisor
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
        cfg.public_url = cfg.fixed_url if supervisor is None else ""
        cfg.tunnel = "proxy" if getattr(supervisor, 'shared', False) else "none"
        cfg.record_tunnel(0)
        # ngrok's reason, for `collab host` to print — it reads this file.
        cfg.tunnel_error = supervisor.last_error if supervisor is not None else ""
        if cfg.tunnel_error:
            logger.warning("tunnel did not start: %s", cfg.tunnel_error)
    # Written before serving so `collab host` can print the real URL.
    save_at_start(cfg)
    # hub.json names this process from here: that alone decides `_record_stop`
    # again, so an exiting hub never leans on a lock flag from its own start.
    _STARTING["lock_held"] = False

    def on_url(url: str, address_changed: bool) -> None:
        remember_url(cfg, supervisor, url, address_changed)

    store = Store(cfg.db_path)
    from . import rooms_in_use
    if names := rooms_in_use.waiting(cfg.dir):
        logger.warning("%s", rooms_in_use.words(names))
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
    whole.load()                        # before anybody is answered: nothing of ours is loaded from here on

    @app.on_event("startup")
    async def _record_ready() -> None:
        """LAST of the start-up handlers (registered after `create_app`'s, so
        after the tunnel's result is on record): this hub serves now. `collab
        host` waits for this, not for a connection — the socket listens from
        `claim_port`, long before anything answers on it (review H7)."""
        say_it_listens(cfg)
        registry.it_serves()

    def handed_over() -> None:
        global _STOP_WHY
        _STOP_WHY = "handed_over"
        os.kill(os.getpid(), signal.SIGTERM)    # as `_follow_the_agent` does, and why

    moved = host_role.Watch(cfg, store, handed_over)
    moved.answered, moved.tell_authors = app.state.answered, app.state.tell_authors
    moved.start()
    registry = RegistryHeartbeat(cfg)
    registry.start()
    crashed = True                      # until the server returns normally
    # OURS, so the re-raised signal comes back here. uvicorn shuts down
    # gracefully on SIGTERM/SIGINT and then RE-RAISES the signal with the
    # handler that was there before it (uvicorn.Server.capture_signals). That
    # was the default one, so the process died by the signal on the way out of
    # `server.run` and nothing below ran: not the store's close, not the
    # supervisor's stop, not this record — measured, the hub exited -15. With
    # this handler the re-raised signal ends `server.run` as `_GracefulStop`.
    try:
        # INSIDE THE `try` (F11). Installed just above it, a signal between
        # the two raised `_GracefulStop` where nothing caught it: the process
        # died with a traceback, nothing recorded, the tunnel left running.
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(ValueError, OSError):
                signal.signal(sig, lambda signum, frame: _graceful_stop(signum, cfg))
        # `log_config=None`: uvicorn's default config gives its loggers their
        # own stderr handlers, which write the log file directly and around
        # the write-time cap. Without one they propagate to the root logger,
        # which is behind the queue and the capped handler.
        from .server.connections import Crowd, behind_a_proxy, limit
        from .server.stood_still import Server
        crowd = Crowd(limit())
        server = Server(uvicorn.Config(behind_a_proxy(app, crowd), host=cfg.bind, port=cfg.port,
                                               interface="asgi3", proxy_headers=False,
                                               # NO WEBSOCKETS: nothing here speaks them, and one
                                               # that was refused left its place taken (R32-5).
                                               http=crowd.protocol, ws="none",
                                               log_level="warning", access_log=False,
                                               log_config=None))
        app.state.connections = crowd
        _STARTING["server"] = server
        server.run(sockets=[listener])
        if not server.started:
            # A START THAT FAILED IS NO STOP: uvicorn only returns. Recorded as one, nobody brought the hub back.
            raise SystemExit(3)
    except _GracefulStop:
        crashed = False
    except BaseException as exc:            # noqa: BLE001
        # Re-raised immediately: this changes nothing about how the hub dies,
        # it only leaves a line saying that it died rather than was stopped.
        # From outside, a hub that crashed and a hub somebody killed look
        # identical — a gone process and a session nobody can join.
        diagnostics.exception("hub", exc, event="crash")
        diagnostics.flush()             # the process is going; see URGENT
        raise
    else:
        crashed = False
    finally:
        # STOPPED ON PURPOSE IS RECORDED; A CRASH IS NOT. The host's daemon
        # revives a hub that has gone, on every feed drop — and a graceful stop
        # left hub.json exactly as a crash does, so a hub somebody stopped (a
        # `kill` of its pid, `collab kill`, or this hub stopping itself because
        # its agent had gone) was started again by the daemon. Only the
        # graceful path reaches here without an exception; SIGKILL never does.
        # NO SECOND SIGNAL MID-CLEAN-UP (review H8): `_graceful_stop` stayed
        # installed here, and a second SIGTERM or Ctrl-C raised out of the
        # clean-up, leaving the tunnel child running.
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(ValueError, OSError):
                signal.signal(sig, signal.SIG_IGN)
        if not crashed:
            _record_stop(cfg, _STOP_WHY)
        moved.quit.set()
        registry.stop()
        if supervisor is not None:
            supervisor.stop()
        store.close()
        diagnostics.log("stop")
    return 0


def _record_stop(cfg, why: str) -> None:
    """Record a deliberate stop — ONLY while hub.json still names THIS process
    (review H16). An exiting predecessor used to write its record over the
    successor's start, so the successor ran marked «stopped» and a later crash
    of it was never revived."""
    from .server.session import HubConfig as _Hub, update_fields
    import time as _time
    current = _Hub.load(cfg.session_id, cfg.home)
    # OR, IN THE START WINDOW, WHILE THIS PROCESS HOLDS hub.lock (F11). Until `save_at_start`
    # hub.json still names the predecessor, so a stop in the early start
    # window was recorded nowhere and the stopped hub was revived. The lock is
    # the stronger fact – the exiting predecessor of H16 never holds it.
    if current is None or (current.pid != os.getpid() and not _STARTING.get("lock_held")):
        return
    update_fields(cfg.dir, stopped={"at": _time.time(), "why": why})


def _stopped_while_starting(cfg) -> None:
    """A stop that arrived before the server was serving: record it, end what
    was started, then go.

    IT ENDS THE PROCESS AND RAISES NOTHING. `SystemExit` was thrown into whatever
    the main thread was doing, and that is mostly imports, some 150 between
    `save_at_start` and the serving. Python calls the small callback at the end
    of each from C and drops what it raises: the hub came up and served, on
    record as stopped, both signals ignored. Or the exception left a lock of the
    import machinery held, and the hub hung in its start past any second
    SIGTERM. Of 9,000 stops in the first third of a second after its number was
    in hub.json 9 were not obeyed, 3 of those by neither (3.10.14, 2026-12-30;
    2.5.1 as well).

    THE KERNEL ENDS IT WHERE THIS CANNOT. The code that was interrupted may hold
    a lock that is waited for below (the diagnostics' queue has one that is not
    let in twice). So the first act is an alarm at its default action, which
    needs no Python: `STOP_WITHIN` seconds, then the process is gone (-14, and
    not 0). A second SIGTERM changes nothing meanwhile.

    THE RECORD COMES FIRST, for without it the listener brings the hub back; it
    is written whole or not at all (`session._update`), and with its reason: the
    hub may have told itself to stop, its threads run before it serves. Then the tunnel, then the
    last lines of the log and of the diagnostics, for `FLUSH_WITHIN` at the most.
    WHAT IS LOST: no `finally` and no `atexit` runs. The kernel lets go of
    hub.lock and of the ports. The store is left as by a SIGKILL, and SQLite
    takes back what was not committed: a store that came from 2.5.1, ended at
    fifty statements of the application's opening of it, was the same each time
    after the next start as one that was never stopped. THE MIGRATION is over
    before this handler stands (`host_role.settle` opens the store first): a
    stop there has the default action, and fifty of those left it whole too."""
    with contextlib.suppress(Exception):
        if hasattr(signal, "alarm"):                    # native Windows has none
            signal.signal(signal.SIGALRM, signal.SIG_DFL)
            signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGALRM})
            signal.alarm(STOP_WITHIN)
    try:
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(ValueError, OSError):
                signal.signal(sig, signal.SIG_IGN)
        for act in (lambda: _record_stop(cfg, _STOP_WHY), lambda: _end_what_was_started(cfg),
                    lambda: peers.withdraw(cfg.session_id, os.getpid())):
            with contextlib.suppress(Exception):
                act()
        if hasattr(signal, "alarm"):
            signal.alarm(FLUSH_WITHIN)
        for flush in (lambda: diagnostics.flush(0.5), end_logging):         # the second waits 2 s for its writer
            with contextlib.suppress(Exception):
                flush()
    finally:
        os._exit(0)


#: Seconds that a stop in the start window may take in all. The record waits 2 for
#: its lock, the tunnel gets `_CHILD_GRACE`, 3, and then its supervisor's own stop; a
#: move to the shared proxy gives up on a hub after 20 (`cli.CUTOVER_WAIT`).
STOP_WITHIN = 8
#: And of them for the last lines, once the rest is done.
FLUSH_WITHIN = 3

#: What the start window has begun, for a stop in that window to end (F11).
#: `server`: whose handler takes a stop from the moment it serves.
_STARTING: dict = {"supervisor": None, "lock_held": False, "server": None}

#: How long a started child is given to go after SIGTERM before SIGKILL.
#: ngrok exits in well under a second on SIGTERM; the stop as a whole must
#: still finish inside `collab kill`'s own wait.
_CHILD_GRACE = 3.0


def _own_session_children() -> list[tuple[int, str]]:
    """(pid, argv[0..2]) of this process's DIRECT children that lead a session
    of their own – what `start_new_session=True` makes: the tunnel agent and
    its log collector. Nothing else on the machine qualifies: the parent must
    be this process, which a stranger's process never has.

    NEVER THE SHARED PROXY. `SharedProxy.start()` spawns `collab.proxy_main`
    the same way, so the hub that happens to start it is its parent and it
    leads its own session – and it serves every session on the machine. It is
    left out here by what it is, whatever the supervisor says (review round 6,
    R6-1: a stop in the start window ended it, and with it the public route of
    every other session attached; measured with a real hub and a real proxy).

    WITHOUT /proc (macOS) nothing can be listed, and that is said as an empty
    answer and not an error: the caller still ends the child its supervisor
    names and still calls the supervisor's own stop. It raised, the caller
    suppressed it, and both of those were skipped with it (R6-14).
    """
    from . import process_reads
    me, found = os.getpid(), []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return []
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            fields = Path(f"/proc/{entry}/stat").read_text().rsplit(")", 1)[1].split()
            if int(fields[1]) != me or int(fields[3]) != int(entry):
                continue
            argv = process_reads.words(int(entry))
        except (OSError, ValueError, IndexError):
            continue
        except process_reads.Unread as exc:
            logger.warning("a process that this hub started is left as it is, for it may be the shared proxy: %s", exc)
            continue
        if "collab.proxy_main" in argv:
            continue
        found.append((int(entry), " ".join(argv[:3])))
    return found


def _end_what_was_started(cfg) -> None:
    """F11: the tunnel a stop in the start window would have left running.

    RECORDED FIRST, so that if this process dies part way the next start or
    `collab kill` knows the child (`HubConfig.record_tunnel`); then its
    process group is ended – the tunnel runs in a session of its own, which a
    signal to this process never reaches; then the supervisor's own stop.

    A session ATTACHED TO THE SHARED PROXY started nothing of its own: the
    proxy belongs to `proxy_main` and to every session using it
    (`SharedProxy.stop`), so nothing is recorded as this session's tunnel and
    nothing is signalled. Its route is withdrawn by the stop record, as on
    any other stop.
    """
    from .server.session import update_fields
    supervisor = _STARTING.get("supervisor")
    if getattr(supervisor, "shared", False):
        return
    own = 0
    with contextlib.suppress(Exception):
        own = int(supervisor.own_pid()) if supervisor is not None else 0
    children = _own_session_children()
    # DURING `start()` the supervisor does not name its child yet: the child
    # that is not the log collector is the tunnel.
    tunnel = own or next((pid for pid, argv in children if "collab.logpipe" not in argv), 0)
    if tunnel:
        cfg.record_tunnel(tunnel)
        with contextlib.suppress(Exception):
            update_fields(cfg.dir, tunnel_pid=cfg.tunnel_pid, tunnel_stamp=cfg.tunnel_stamp)
    pids = sorted({pid for pid, _argv in children} | ({own} if own else set()))
    for pid in pids:
        with contextlib.suppress(OSError):
            if os.getpgid(pid) == pid:
                os.killpg(pid, signal.SIGTERM)
    deadline = time.monotonic() + _CHILD_GRACE
    left = set(pids)
    while left and time.monotonic() < deadline:
        for pid in list(left):
            try:
                done, _status = os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                done = pid
            if done:
                left.discard(pid)
        if left:
            time.sleep(0.05)
    for pid in left:
        with contextlib.suppress(OSError):
            if os.getpgid(pid) == pid:
                os.killpg(pid, signal.SIGKILL)
    if supervisor is not None:
        with contextlib.suppress(Exception):
            supervisor.stop()


class _GracefulStop(BaseException):
    """The signal uvicorn re-raised after its graceful shutdown."""


def _graceful_stop(signum, cfg) -> None:
    """NOT BEFORE UVICORN HAS HAD IT. Between this handler and uvicorn's lie more
    imports, and what is raised into those may be dropped as before."""
    if not getattr(_STARTING["server"], "asked_to_stop", False):
        _stopped_while_starting(cfg)
    raise _GracefulStop(signum)


#: Why a graceful exit happened: «signal» (SIGTERM, SIGINT — `collab kill` or
#: a person) unless the hub stopped itself because its agent had gone.
_STOP_WHY = "signal"


if __name__ == "__main__":
    own_python.restore()
    raise SystemExit(main())
