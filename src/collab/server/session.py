"""Creating and locating a hosted session on this machine."""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import shlex
import sqlite3
import time
from dataclasses import asdict, dataclass
from typing import Any
from pathlib import Path

from .. import own_python
from .. import peers
from ..atomic import discard, scratch
from ..config import collab_home, ensure_home
from ..client.exclusive import (Stamp, boot_id, decode, parse_stamp,
                                stamp_for)
from .store import Store
from .tokens import new_secret
from ..private_dirs import private_folder


#: How long an invite stays good for, and how many times it may be spent.
#: Named here so creating a session, resuming one and rotating the link all
#: mint the same kind of invite: a rotated link is not a lesser link, and a
#: host who rotates should not silently get a shorter-lived one.
INVITE_TTL = 24 * 3600
INVITE_MAX_USES = 0  # unlimited; the host can always mint another

#: The file in a session directory whose `flock` serialises every change to
#: the invite: rotation, reconciliation, and the hub's one whole-object save.
#: Its own name, never `hub.lock` (held by the hub for its whole life, so a
#: rotation on a running hub could never take it) and never unlinked (a
#: process that unlinks a lock file another is about to lock leaves the two
#: locking different inodes, which is no lock at all — see
#: `exclusive.DaemonLock.release`).
INVITE_LOCK_FILE = "invite.lock"

#: How long a rotation waits for another one before giving up.
#:
#: What the holder does inside is small: open the store, one `BEGIN IMMEDIATE`
#: transaction, one `hub.json` rename — 10.8 ms median and 18 ms worst over 50
#: locked rotations of a session with 2,000 participants, on WSL2/ext4. The
#: long tail is not that; it is SQLite's own busy wait. `sqlite3.connect`
#: defaults to waiting five seconds for a write lock, and a live hub writing
#: its event log is exactly who can hold one. So: two of those. A holder still
#: inside after ten seconds is not slow, it is stuck, and the caller is told so
#: (`InviteBusy`) rather than proceeding unlocked — proceeding is the race this
#: lock exists to close.
INVITE_LOCK_WAIT = 10.0

#: How often a waiting rotation asks again. Polled rather than blocked on:
#: a blocking `flock` cannot carry a deadline (see `exclusive._wait_for_it` for
#: what it takes to fake one), and against a ten-millisecond critical section a
#: ten-millisecond poll costs a waiter one extra holder's worth of time at most.
_INVITE_LOCK_POLL = 0.01


class InviteBusy(RuntimeError):
    """Another process has held the invite lock for longer than any rotation
    takes. Retrying is the remedy; carrying on unlocked is not."""


def published_root(cfg) -> bool:
    """Whether cfg's own tunnel is serving the bare domain root right now."""
    from urllib.parse import urlsplit
    parts = urlsplit(cfg.public_url or "")
    return (cfg.tunnel == "ngrok" and bool(cfg.domain) and parts.hostname == cfg.domain
            and not parts.path.strip("/").startswith("s/"))


@dataclass
class HubConfig:
    """What the detached hub process needs in order to come up."""

    session_id: str
    host_name: str
    port: int
    bind: str
    invite: str
    host_token: str
    title: str = ""
    public_url: str = ""
    tunnel: str = "none"
    tunnel_mode: str = ""
    #: The tunnel agent we started, if we started one. It runs in its own
    #: process group so it outlives the hub, and nothing else records it — a
    #: leaked agent leaves a public URL pointing at a dead port and, on a free
    #: plan, occupies the one slot the next session needs.
    tunnel_pid: int = 0
    #: A reserved ngrok domain, if one was given. Without it a restarted
    #: tunnel comes back on a new address and invalidates shared links.
    domain: str = ""
    #: Who chose `domain`: "flag" (`--domain`), "default" (the `ngrok_domain`
    #: setting) or "" (a session from before this field — read as chosen).
    #: Decides whether a later default may move it; see `config.host_domain`.
    domain_from: str = ""
    #: ngrok's own reason the tunnel did not start, empty while one is up.
    #: Recorded so `collab host` can print the cause and its remedy: without
    #: it the host saw «ngrok was not found» on a machine where ngrok was
    #: installed and had refused with ERR_NGROK_334. An older collab ignores
    #: the key, as `HubConfig.load` filters unknown ones.
    tunnel_error: str = ""
    #: The host's `--no-tunnel` choice, kept with the session. It used to live
    #: only in the environment of the hub `collab host` spawned, so when the
    #: host's daemon revived a dead hub (its environment never had the flag)
    #: the revived hub started ngrok: a session the host chose to keep local
    #: tried to publish itself, and was stopped only because the account's
    #: endpoint was already online (ERR_NGROK_334, seen in an R17 load run).
    #: An older collab ignores the key, as `HubConfig.load` filters unknown ones
    #: (and a whole-object save by an older collab drops it: version skew only).
    no_tunnel: bool = False
    #: `collab host --primary`: this session asked to be the one a bare-domain
    #: link reaches through the shared proxy. Kept here so a hub the daemon
    #: revives asks again (idempotent: see `proxy.claim_primary`), and so the
    #: choice is the host's, never a side effect of starting the proxy.
    proxy_primary: bool = False
    #: Whether this session has attached to the shared proxy before. Its FIRST
    #: attach claims the bare domain when nobody holds it, so links handed out
    #: before the proxy keep reaching it (see hub_main).
    proxy_seen: bool = False
    #: This session once published the bare domain root with its own tunnel
    #: (a pre-proxy link). Only such a session claims the root automatically.
    #: Survives resume, which clears public_url and tunnel.
    root_published: bool = False
    #: The holder that refused this session's automatic claim, for the host to
    #: hear; empty when there was no refusal.
    proxy_claim_refused: str = ""
    pid: int = 0
    #: The port this session was on before its hub came back on another, that one being taken; 0 where it never moved.
    #: For its guests, who know no other, and whoever has a tunnel of their own or a firewall's rule to it (`port_moved`). TRIED
    #: FIRST AT EACH START (`hub_main.claim_port`), and 0 again once the hub is there. A port that is typed begins anew.
    port_was: int = 0
    #: `collab host` has just chosen `port` and told nobody: one that is taken now is no move, and nothing to tell.
    port_untold: bool = False
    #: `{"at", "why": "signal"|"owner_gone"}` when the hub last exited
    #: gracefully; None while one runs, after a crash, or never stopped. The
    #: host's daemon revives a gone hub only when this is None.
    stopped: dict | None = None
    #: The pid of the hub that has finished its start-up and serves (H7); 0
    #: until then. `collab host` waits for it to equal `pid`.
    ready_pid: int = 0
    #: The same by the hub's STAMP, which is `pid_stamp` then and only then (`hub_listens`). A number is used again, in a
    #: container that is started again as a rule, and a record that a hub of an earlier collab left does not name the
    #: next. "" from a collab that does not write it: 2.4.3 does, under this name.
    ready_stamp: str = ""
    home: str = ""
    #: The hub and the tunnel again, STAMPED — the pid with the start time and
    #: the boot that say whether it is still the same process. See
    #: `collab.client.exclusive.Stamp`.
    #:
    #: `stop_session` sends SIGTERM to the numbers above and used to send it to
    #: nothing else: a `wsl --shutdown` restarts the pid counter while this
    #: file survives untouched in the repository, so `collab kill` on a session
    #: from before the restart signalled whichever process had inherited the
    #: number. The plain fields stay because an older collab reads them.
    pid_stamp: str = ""
    tunnel_stamp: str = ""
    working_path: str = ""
    #: An address its owner leads to this hub by means of their own – a reverse
    #: proxy, say – and that members were told (`collab standby serve`). The
    #: hub publishes it when it runs no tunnel. An older collab ignores the key.
    fixed_url: str = ""
    #: This machine took the session over in a handoff (H6.3): its link names the
    #: session (`join_line`). An older collab ignores the key.
    taken_over: bool = False
    #: Optional pinned-certificate entrance; HTTP/tunnel routes remain usable
    #: when local TLS setup is unavailable. Written only by the serving hub.
    secure_port: int = 0
    #: The last one it listened on, written as it is bound and kept while no hub runs: the next hub asks for the same, since members hold that address.
    secure_port_was: int = 0
    #: The pin of the certificate that entrance had last (`routes.pin_of`), and when another took its place, 0 for never: who holds the first is out, and nobody had told the host.
    entrance_pin: str = ""
    entrance_renewed: float = 0.0

    def __post_init__(self) -> None:
        if not self.home:
            self.home = str(collab_home())

    @property
    def dir(self) -> Path:
        # Resolved from the recorded home, never from the process cwd — the hub
        # runs detached and may not be started from the repo.
        return Path(self.home) / "sessions" / self.session_id

    @property
    def db_path(self) -> Path:
        return self.dir / "hub.db"

    @property
    def local_url(self) -> str:
        """Where this hub answers ON THIS MACHINE.

        A hub bound to every interface answers on loopback too, and saying so
        is what lets a neighbouring agent follow it there — the alternative is
        handing out a LAN address that only works from somewhere else, or
        `0.0.0.0`, which is not somewhere at all.

        AND AN IPv6 LITERAL IS BRACKETED, because a URL without the brackets is
        not the address somebody typed. `--bind ::1` composed to
        `http://::1:9000`, which no client can parse — the loopback case this
        whole policy exists to serve. Worse, `fe80::1` composed to
        `http://fe80::1:9000`, which parses cleanly as the host `fe80`: not an
        error, just somewhere else.
        """
        local = ("127.0.0.1", "localhost", "0.0.0.0", "::", "*")
        host = "127.0.0.1" if self.bind in local else self.bind
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return f"http://{host}:{self.port}"

    @property
    def secure_local_url(self) -> str:
        if not self.secure_port:
            return ""
        from urllib.parse import urlsplit
        host = urlsplit(self.local_url).hostname
        if ":" in host:
            host = f"[{host}]"
        return f"https://{host}:{self.secure_port}"

    def save(self) -> None:
        """Write it whole, or not at all.

        A bare `write_text` is empty for an instant, and this file is rewritten
        while a tunnel comes back on a new address — exactly when everything
        else is reading it. A reader that caught that instant got `None` and
        acted as though the session had no hub, which is a large conclusion to
        draw from a scheduling accident.
        """
        self._restamp()
        private_folder(self.dir)
        p = self.dir / "hub.json"
        tmp = scratch(p)
        try:
            tmp.write_text(json.dumps(asdict(self), indent=2) + "\n")
            os.chmod(tmp, 0o600)  # holds the invite and the host token
            tmp.replace(p)
        except OSError:
            discard(tmp)
            raise

    def _restamp(self) -> None:
        """Identify the two processes this file names, while they are still there.

        A stamp already naming that pid AND carrying a start time is left
        alone: it was minted when the process was alive, which is the only
        moment its start time can be read, and re-reading it after the process
        has gone would replace a good identification with an empty one.

        A pid we cannot read a start time for is left UNSTAMPED rather than
        stamped with nothing. The empty string is what a collab from before
        this wrote, and it is treated as «trust the number» everywhere — which
        is the old behaviour, and the right floor to fall back to. Writing an
        emptied stamp instead would look like an identification and be none.
        """
        for pid_field, stamp_field in (("pid", "pid_stamp"),
                                       ("tunnel_pid", "tunnel_stamp")):
            pid = getattr(self, pid_field)
            if not pid:
                setattr(self, stamp_field, "")
                continue
            held = decode(getattr(self, stamp_field))
            if held.pid == pid and held.started:
                continue
            # WHAT IS KNOWN ABOUT IT, AND NO MORE. A `hub.json` from before
            # stamps existed carries a bare pid this process did not start, so
            # its start time is not ours to vouch for: reading one off the
            # number would identify whatever holds it now, which after a reuse
            # is a stranger.
            #
            # Writing NOTHING was the first answer and it is worse, which is
            # the part that is not obvious. `hub_stamp` falls back to
            # `Stamp(pid=self.pid)` and a bare number is trusted, so the
            # stranger is signalled either way — while `reboot.swept` gates on
            # `from_another_boot(stamp.boot)`, and an empty boot is never
            # another boot. Refusing to stamp therefore removed the one field
            # that would have let the sweep forget the pid after a restart,
            # which is the case pid reuse actually happens in.
            #
            # So: the boot, which we know because we are writing this now, and
            # not the start time, which we do not. `same_process` trusts an
            # empty start time, so nothing changes within a boot; across one the
            # record is recognisably from before it.
            #
            # A CHILD IS STAMPED IN FULL BY WHOEVER STARTED IT — see
            # `record_tunnel`, which holds that knowledge where it exists.
            if pid != os.getpid():
                # WRITTEN ONCE, NEVER RE-MINTED. The boot recorded here is the
                # one the number was written down in, and a later save — in a
                # LATER boot — must not replace it with today's. That is
                # `lockfile.refresh` laundering a previous-boot claim, in
                # another file: it erases the evidence the sweep needs, and
                # `collab url --rotate` saves without sweeping first, so a
                # single rotate after a restart would bury it for good.
                if not (held.pid == pid and held.boot):
                    setattr(self, stamp_field,
                            Stamp(pid=pid, boot=boot_id()).encode())
                continue
            fresh = stamp_for(pid)
            setattr(self, stamp_field, fresh.encode() if fresh.started else "")

    def record_tunnel(self, pid: int) -> None:
        """Note the tunnel we have just started, and identify it while it runs.

        CALLED BY WHOEVER STARTED IT. A start time can only be read off a live
        process, and the one moment anybody knows for certain that this pid is
        the tunnel is the moment it was launched — a fact that lives in the hub
        and cannot be recovered from the file afterwards. `_restamp` therefore
        does not try: it stamps this process and nothing else.
        """
        self.tunnel_pid = int(pid or 0)
        self.tunnel_stamp = (stamp_for(self.tunnel_pid).encode()
                             if self.tunnel_pid else "")

    def hub_stamp(self) -> Stamp:
        """The hub process, identified as far as this file allows."""
        return decode(self.pid_stamp) or Stamp(pid=self.pid)

    def tunnel_process(self) -> Stamp:
        """The tunnel agent we started, identified as far as this file allows."""
        return decode(self.tunnel_stamp) or Stamp(pid=self.tunnel_pid)

    @classmethod
    def load(cls, session_id: str, home: Path | str | None = None) -> HubConfig | None:
        base = Path(home) if home else collab_home()
        p = base / "sessions" / session_id / "hub.json"
        if not p.exists():
            return None
        try:
            data = json.loads(p.read_text())
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        # UNKNOWN KEYS ARE DROPPED, not fatal. `cls(**data)` raised TypeError on
        # any field a newer collab had added and this one had never heard of,
        # and the caller reads that as «no such session» — so a hub.json written
        # by a newer version made the session invisible to an older one rather
        # than merely less detailed. It surfaced as a hub that would not come
        # up, logging `no such session` about a file sitting next to it.
        # `lockfile.read` has always filtered this way; this is the same rule.
        known = set(cls.__dataclass_fields__)
        # The selected location owns this record, including old relative homes
        # and state moved to another folder. Never resolve it again after chdir.
        data["home"] = str(base.resolve())
        # A build of 3.0 from before its release wrote the port of the TLS entrance by another name.
        if not data.get("secure_port_was") and data.get("entrance_port"):
            data["secure_port_was"] = data["entrance_port"]
        try:
            cfg = cls(**{k: v for k, v in data.items() if k in known})
        except TypeError:
            return None            # a required field is missing: not a session
        # A hub.json from before 2.2.0 has no root_published: derive it from the
        # address it recorded, on load, so a daemon revive (which never runs
        # resume_session) still lets a pre-proxy session keep its root links.
        if "root_published" not in data and published_root(cfg):
            cfg.root_published = True
        return cfg


def says_whether_local(cfg: HubConfig) -> bool:
    """Is it on record whether the host kept this session local? One from before 2.2.0 has no such field, and `load` fills in
    the default, which reads as «published»: a session that was hosted `--no-tunnel` would be put on the internet (review
    R35-1). What cannot be read says nothing either."""
    try:
        # YES OR NO, and nothing else in its place: a damaged record's `null` counted as «said», and read as «publish it».
        return type(json.loads((cfg.dir / "hub.json").read_text()).get("no_tunnel")) is bool
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def new_session_id() -> str:
    return "s_" + secrets.token_hex(4)


def create_session(host_name: str, port: int, bind: str = "127.0.0.1",
                   domain: str = "", title: str = "", mode: str = "shared") -> HubConfig:
    """Mint a session with fresh credentials and seed its store.

    `mode` is the creating machine's `orchestration_mode` setting, `shared`
    (default) or `single`; in `single` the host — the participant creating the
    session — is the orchestrator. The initial mode is not an approval: it is
    the creator's choice for a session nobody else has joined yet. Every later
    change is a human act through `POST /policy`.
    """
    if mode not in ("shared", "single"):
        raise ValueError(f"a new session is shared or single, not {mode!r}")
    ensure_home()
    cfg = HubConfig(
        session_id=new_session_id(),
        host_name=host_name,
        port=port,
        bind=bind,
        invite=new_secret(),
        host_token=new_secret(),
        domain=domain,
        title=title,
        working_path=str(Path.cwd().resolve()),
    )
    cfg.save()

    store = Store(cfg.db_path)
    # An unlimited-use invite, valid for a day; the host can always mint another
    # with `collab url --rotate`, without ending the session.
    store.add_invite(cfg.invite, ttl_seconds=INVITE_TTL, max_uses=INVITE_MAX_USES)
    _seed(store, cfg, mode)
    store.close()
    return cfg


def _seed(store: Store, cfg: HubConfig, mode: str) -> None:
    """What a session has from its first moment: its host, the open room and a policy."""
    # THE HOST IS THIS BUILD, and its row says so from the start (review G-c).
    # The host never passes through /join: its marker used to come only from
    # the one best-effort hello `collab host` sends afterwards, and if that
    # send failed every operation from the host was refused and its daemon was
    # never sent one, for the life of the session. The machine id too, so its
    # first launch is placed before any /stats.
    from ..protocol import ORCHESTRATION_VERSION
    host_meta: dict[str, Any] = {"orchestration": ORCHESTRATION_VERSION}
    try:
        from ..peers import machine_id
        host_meta["machine_id"] = machine_id()
    except OSError:
        pass                        # an unwritable registry: /stats says later
    host = store.add_participant(cfg.host_name, cfg.host_token, is_host=True, meta=host_meta)
    store.add_room("general", cfg.host_name)
    # A NEW session records its mode (4.3), shared unless the creator chose
    # single. Only here — a session created before this build has no record,
    # and stays on the behaviour it was created with until somebody upgrades it.
    from .policy import DEFAULT_SESSION_POLICY
    store.set_policy(mode, orchestrator_id=host.id if mode == "single" else "",
                     set_by=host.id,
                     body={"policy": {**DEFAULT_SESSION_POLICY,
                                      "permissions_profile": f"{mode}-v1"}})


class StoreLost(InviteBusy):
    """A session that somebody was in, whose store holds nobody any more. Printed by the same commands, for the same reason: it is not brought back."""


def _was_in_use(folder: Path) -> bool:
    """Was this session's host ever let in? TWO SIGNS, written by two programs at two moments, and either is enough: the id that the hub gave it, in the
    profile that the command keeps, and the first line that its listener heard. The store is what is in question, and is not asked. A sign that cannot
    be read is one."""
    try:
        if (inbox := folder / "inbox.jsonl").exists() and inbox.stat().st_size:
            return True
        profile = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
        return not isinstance(profile, dict) or bool(profile.get("participant_id"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True


def finish_making(cfg: HubConfig, mode: str | None = None) -> bool:
    """Make a session whole that was never made to its end; True where it was one.

    A COMMAND THAT UPDATED COLLAB UP TO 2.5.0 died between the record and the host's own row, and left a session that nobody
    is in, its host neither: `collab host` brought that back as «resumed», every request of its host was «invalid or revoked token»,
    and its listener was never live (2026-12-27, from 2.5.0 to 2.5.1, for whoever had no session there).

    NOBODY HAS EVER BEEN IN IT, by the only thing that says so: there is no participant, not a removed one either. Whoever leaves
    or is removed is marked and never deleted, and the host's row is written with the session: one that anybody was in has at least that, and is not touched.

    BUT A STORE THAT WAS EMPTIED looks the same: a real session with nothing left in it came back as `live`, with no message and nobody,
    and its members were never let in again. So what lies beside the store is asked too (`_was_in_use`), and that loss is said (`StoreLost`).
    """
    store = Store(cfg.db_path)
    try:
        if store.participants(include_revoked=True):
            return False
        if _was_in_use(cfg.dir):
            raise StoreLost(f"session {cfg.session_id} was in use, and {cfg.db_path} holds nobody and nothing any more; nothing was started. If you "
                            "have a copy of that file, put it back and try again. `collab host --fresh` begins a new session")
        if mode is None:
            from ..runtime_settings import get
            mode = get("orchestration_mode")
        _seed(store, cfg, mode)
        return True
    finally:
        store.close()


def hosted_sessions(home: Path | str | None = None) -> list[HubConfig]:
    """Sessions this repo has hosted before, most recent first.

    A session is a conversation and a task board, not just a connection. When
    the same people pick the work up tomorrow they usually want yesterday's
    history, not an empty room.
    """
    base = Path(home) if home else collab_home()
    sessions = base / "sessions"
    if not sessions.is_dir():
        return []
    found: list[tuple[float, HubConfig]] = []
    for child in sessions.iterdir():
        marker = child / "hub.json"
        if not marker.is_file():
            continue  # we joined this one; only a host can resume
        cfg = HubConfig.load(child.name, base)
        if cfg is None or not cfg.db_path.exists():
            continue
        found.append((marker.stat().st_mtime, cfg))
    return [cfg for _, cfg in sorted(found, key=lambda pair: pair[0], reverse=True)]


def session_summary(cfg: HubConfig) -> dict[str, int]:
    """What resuming this session would bring back."""
    from .store import Store

    try:
        store = Store(cfg.db_path)
    except Exception:
        return {}
    try:
        return {
            "messages": store.max_seq(),
            "tasks": len(store.tasks()),
            "open_tasks": len(store.tasks(open_only=True)),
            "participants": len(store.participants()),
        }
    finally:
        store.close()


#: In `ready_stamp` while a hub of this build starts, so that its silence is not taken for an older one's.
STARTING = "starting"


def hub_listens(cfg: HubConfig) -> bool:
    """Has the hub on record written down that it serves, and does it still run?"""
    return bool(cfg.ready_stamp) and cfg.ready_stamp == cfg.pid_stamp and cfg.hub_stamp().alive()


#: How long a command that brings a session back waits for its hub to end. A hub ends in under a second; on a machine
#: that ran three test suites one took longer than the next command took to start.
ENDING_WAIT = 45.0


def is_ending(cfg: HubConfig) -> bool:
    """Was the hub on record told to stop, and is it still there? `collab kill` writes the stop down, signals and does not
    wait, and a hub that begins takes that word off the record."""
    return isinstance(cfg.stopped, dict) and cfg.hub_stamp().alive()


def a_port(value: Any) -> int:
    """`value` where it can be a port; 0 for anything else. A record is read as a guess: 70000 in it ended the hub."""
    return value if type(value) is int and 0 < value < 65536 else 0


def port_moved(cfg: HubConfig) -> str:
    """What `collab status` and `collab url` say of a hub that is not on the port it was on; "" for one that is.

    A hub that is brought back takes another port where its own is taken. What the host had leading to the old one, a tunnel
    of theirs or a firewall's rule, leads nowhere until it is back, and only the hub's log said so."""
    was = a_port(cfg.port_was)
    return f"the hub is on port {cfg.port} now; its guests look for {was}, which each start tries first" if was and was != cfg.port else ""


def resume_session(cfg: HubConfig, port: int, bind: str = "127.0.0.1",
                   domain: str = "") -> HubConfig:
    """Bring a previous session back on a fresh port, with a new way in.

    The **data** carries over — the session id, the event log, the task board —
    because that is what people come back for. The **invite does not**: every
    previously issued one is retired and a new one minted, so a link shared
    days ago cannot quietly let someone back in. Re-sharing is a decision the
    host makes each time.
    """
    # MAY THIS MACHINE STILL HOST IT? A session handed to another host is not
    # resumed (H6.6); a handoff that died half way is ended first.
    from .host_role import HandedOver, settle
    role = settle(cfg)
    if role.over:
        raise HandedOver(role.said)
    cfg.port = port
    cfg.bind = bind
    if domain:
        cfg.domain = domain
    # Kept before the address is cleared: a session that served the bare domain
    # with its own tunnel is the one its pre-proxy links still name.
    if published_root(cfg):
        cfg.root_published = True
    cfg.public_url = ""
    cfg.tunnel = "none"
    if role.state == "relinquished":
        # It gave the session away and the new host has not been heard from:
        # it comes back only to hand over the grant. Nobody joins through it,
        # so its invite – which its file could not record – stays as it is.
        cfg.save()
        return cfg
    finish_making(cfg)
    rotate_invite(cfg)
    save_keeping_invite(cfg)                    # the port and the rest: no hub of this session runs, or it is not resumed
    return cfg


def rotate_invite(cfg: HubConfig) -> HubConfig:
    """Retire every invite issued so far and mint a new one, in place.

    This is the whole of what a resume does to the way in, lifted out of it,
    because the two halves were only ever bundled together by accident. The
    invite is the credential for JOINING and for nothing else: everyone already
    here holds their own bearer token, which this does not touch, and the hub
    checks the invite against the database on every join. So the new link is
    live on a hub that is already running, the old one stops opening the door
    for anybody who has not walked through it yet, and nobody is disconnected.

    Ending the session to change the lock — `kill`, then `host --resume` — was
    the only way to do this before, and it charged every participant for a leak
    that had cost them nothing.

    SINGLE-FLIGHT PER SESSION. Two `collab host --resume` of one stopped host,
    started together, each rotated: the database is atomic, so it ended with
    one row, but each caller came away holding the invite IT minted, and one of
    the two had already been retired by the other — 40 of 40 process pairs,
    measured. That caller's later whole-object saves then wrote its dead invite
    back over `hub.json`, and the join line printed from `hub.json` opened
    nothing. Serialising alone does not cure it: the second rotation, once it
    has waited its turn, still retires the first one's. So the second ADOPTS.

    The test is what this caller saw before it asked. `cfg.invite` is the
    invite it loaded; if, under the lock, `hub.json` holds a different one and
    the database says that one is live, somebody rotated after this caller
    looked — which is everything this caller wanted (every invite it knew of is
    retired) — and minting another would only retire a link the other caller
    is about to print. If `hub.json` still holds what this caller saw, or holds
    something the database has never heard of (a rotation that crashed between
    the two writes; see `reconcile_invite`), it rotates.
    """
    observed = cfg.invite
    with invite_lock(cfg.dir):
        on_disk = invite_on_disk(cfg.dir)
        store = Store(cfg.db_path)
        try:
            if (on_disk and on_disk != observed
                    and store.invite_state(on_disk) == "live"):
                cfg.invite = on_disk
            else:
                # ONE ACT, not a clear and then an add: between the two there
                # is no way into the session at all, and two hosts rotating at
                # once could each add after the other had cleared and leave two
                # live links — the exact opposite of what rotating is for.
                fresh = new_secret()
                try:
                    store.replace_invite(fresh, ttl_seconds=INVITE_TTL,
                                         max_uses=INVITE_MAX_USES)
                except sqlite3.IntegrityError as exc:
                    from . import authority
                    if not authority.refused(exc):
                        raise
                    from .host_role import HandedOver
                    raise HandedOver("this host is not holding the session now – it is being handed to another "
                                     "or already was – so no new link was made; `collab status` says more") from None
                # Only once the database has it: a rotation that fails half
                # way leaves the caller holding the invite that still works.
                cfg.invite = fresh
        finally:
            store.close()

        # Written before anything is announced, and BEFORE THE LOCK IS LET GO:
        # hub.json is what `collab url` reprints and what the hub's heartbeat
        # re-reads, and a second rotation must find this invite there, not the
        # one it replaced, or it would take the database's word for a link
        # `hub.json` has not caught up with.
        # THE INVITE ALONE, over what the file says now. This object was loaded
        # before, and saved whole it put back what a hub had written in between:
        # that it serves, once and for as long as it runs. Its host could then not
        # resume the session any more (review R27c-3). That write takes no lock.
        if not update_fields(cfg.dir, invite=cfg.invite):
            cfg.save()
    return cfg


def invite_state_unwritten(cfg: HubConfig) -> str | None:
    """What the database says of the invite `hub.json` names — asked WITHOUT writing.

    «live», «expired», «spent», «absent», or None when it cannot be told (no
    database, one that is locked, one from a hub whose tables differ).

    WHY NOT `Store(...).invite_state`. Opening a `Store` is an act: it runs the
    schema, sets the journal mode, migrates, back-fills and commits, and it
    creates a database that is not there. `collab url` is run to PRINT A LINK,
    often against a hub that is live and sometimes one started by another
    version of collab; a command that prints must not migrate that hub's
    database from outside, nor answer a moved database by creating an empty
    one and minting an invite into it for nobody to serve. So the question is
    asked through a connection that cannot write, and «cannot tell» is an
    answer.
    """
    import sqlite3
    from urllib.parse import quote

    from .store import token_hash

    current = invite_on_disk(cfg.dir) or cfg.invite
    if not current:
        # NO INVITE TO ASK ABOUT is «cannot tell», never «absent». Looked up as
        # the hash of an empty string it was absent by construction, and the
        # caller's one repair – which WRITES, minting an invite into the
        # database – ran for a session that had never named one.
        return None
    try:
        db = sqlite3.connect(f"file:{quote(str(cfg.db_path))}?mode=ro", uri=True, timeout=1.0)
    except sqlite3.Error:
        return None
    try:
        row = db.execute("SELECT expires_at, max_uses, uses FROM invites WHERE code_hash=?",
                         (token_hash(current),)).fetchone()
    except sqlite3.Error:
        return None
    finally:
        db.close()
    if row is None:
        return "absent"
    expires_at, max_uses, uses = row
    if expires_at is not None and time.time() > expires_at:
        return "expired"
    if max_uses and uses >= max_uses:
        return "spent"
    return "live"


def reconcile_invite(cfg: HubConfig) -> bool:
    """Make `hub.json` and the database agree on the invite again, if they do
    not. True when it had to repair something.

    THE CRASH THIS IS FOR. A rotation commits to the database first and writes
    `hub.json` second, and those are two files: no transaction spans them. A
    process that dies between the two — a SIGKILL, a `wsl --shutdown`, a full
    disk at the rename — leaves the database holding an invite nobody has seen
    (it is stored hashed, so it cannot be read back) and `hub.json` holding one
    the database has deleted. Every `collab url` then prints a link that opens
    nothing, and the hub's heartbeat advertises it to the machine. A resume
    heals it in passing (it rotates anyway), but a daemon revive does not
    rotate, and neither does printing the link.

    So this asks, under the same lock rotation takes: does the database know
    the invite `hub.json` names? «Absent» is the crash's signature — every
    rotation deletes every other row — and the only repair there is a fresh
    invite, since the one the database holds is unrecoverable. Anything else
    («live», but also «expired» or «spent») is left exactly as it is: an old
    link going out of date is what links do, and quietly minting a new one is
    a decision about the door that belongs to the host, not to a hub coming up.

    Only the invite key is written (`update_fields`), because this runs inside
    a hub whose other fields are someone else's to write.
    """
    with invite_lock(cfg.dir):
        current = invite_on_disk(cfg.dir) or cfg.invite
        store = Store(cfg.db_path)
        try:
            if store.invite_state(current) != "absent":
                cfg.invite = current
                return False
            fresh = new_secret()
            store.replace_invite(fresh, ttl_seconds=INVITE_TTL,
                                 max_uses=INVITE_MAX_USES)
        finally:
            store.close()
        cfg.invite = fresh
        if not update_fields(cfg.dir, invite=fresh):
            cfg.save()                  # no readable hub.json: write it whole
    return True


def save_keeping_invite(cfg: HubConfig) -> None:
    """`cfg.save()`, except the invite is whatever `hub.json` holds NOW.

    For a process that loaded the config a while ago and is about to write the
    whole of it back — the hub, which loads at start, spends seconds bringing a
    tunnel up, and then saves. A `collab url --rotate` (or a second resume)
    inside those seconds was undone by that save: `hub.json` went back to the
    invite the rotation had just retired, while the database held the new one.
    Taking the invite lock and re-reading the one field rotation owns closes
    it; every other field is still this process's to write.
    """
    with invite_lock(cfg.dir):
        current = invite_on_disk(cfg.dir)
        if current:
            cfg.invite = current
        with record_lock(cfg.dir):
            cfg.save()


def invite_on_disk(session_dir: Path) -> str:
    """The invite `hub.json` names right now, or "" when it cannot be read."""
    try:
        data = json.loads((Path(session_dir) / "hub.json").read_text())
    except (OSError, ValueError):
        return ""
    value = data.get("invite") if isinstance(data, dict) else None
    return value if isinstance(value, str) else ""


@contextlib.contextmanager
def invite_lock(session_dir: Path | str, wait: float | None = None):
    """Hold the session's invite still for one read-decide-write.

    A FRESH DESCRIPTOR EVERY TIME. `flock` belongs to the open file
    description, so two threads sharing one descriptor would both «hold» it
    and exclude nobody; opening per call makes threads and processes alike
    queue. Not re-entrant for the same reason: a holder that asks again
    waits on itself until `wait` runs out. Nothing here nests.

    Proceeds UNLOCKED where there is nothing to lock with — native Windows (no
    `fcntl`), an unwritable state directory, a filesystem that refuses `flock`
    — for the same reason `DaemonLock.acquire` still serves there: refusing to
    rotate a link is worse than rotating it without a guard, and the database
    transaction still keeps the rows themselves to one.
    """
    try:
        import fcntl
    except ImportError:                     # native Windows
        yield
        return
    from ..client.exclusive import _BUSY
    root = Path(session_dir)
    try:
        private_folder(root)
        fd = os.open(root / INVITE_LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        yield
        return
    try:
        deadline = time.monotonic() + (INVITE_LOCK_WAIT if wait is None else wait)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in _BUSY:
                    break                   # a filesystem that cannot lock
                if time.monotonic() >= deadline:
                    raise InviteBusy(
                        f"another collab process has held {root / INVITE_LOCK_FILE} "
                        "for longer than any rotation takes; try again") from None
                time.sleep(_INVITE_LOCK_POLL)
        yield
    finally:
        os.close(fd)                        # closing releases the lock


#: Serialises «is a hub running → resume → spawn» for one session. Its own
#: file: `hub.lock` is the hub's for its whole life, and `invite.lock` is taken
#: INSIDE a resume by the rotation, so sharing either would deadlock or exclude
#: nothing.
RESUME_LOCK_FILE = "resume.lock"

#: How long one `collab host --resume` waits for another to reach its spawn.
#: The holder's work is a tunnel hand-over (which may stop an old hub, bounded
#: at a few seconds), a five-second settle for a hub that is exiting, one
#: rotation (bounded by `INVITE_LOCK_WAIT`, ten seconds) and a process spawn.
#: Thirty covers all of them back to back; a holder still inside after that is
#: stuck, and the waiter is told so rather than resuming beside it.
RESUME_LOCK_WAIT = 30.0


class ResumeBusy(RuntimeError):
    """Another `collab host` has been resuming this session for longer than a resume takes."""


@contextlib.contextmanager
def resume_lock(session_dir: Path | str, wait: float | None = None):
    """Hold a session still across «check for a hub, resume, spawn». Yields whether it WAITED.

    The yielded flag is the point: a caller that had to wait and then finds a
    hub running knows that hub was started by the command it waited for, and
    can use it; a caller that did not wait and finds one is looking at a
    session somebody was already hosting. Without the flag the two look the
    same, and one of them must be refused.

    Proceeds unlocked, yielding False, where there is nothing to lock with —
    as `invite_lock` does, and for its reason: the hub's own `hub.lock` still
    keeps two hubs from serving, so refusing to resume at all would be the
    worse failure.
    """
    try:
        import fcntl
    except ImportError:                     # native Windows
        yield False
        return
    from ..client.exclusive import _BUSY
    root = Path(session_dir)
    try:
        private_folder(root)
        fd = os.open(root / RESUME_LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        yield False
        return
    try:
        waited = False
        deadline = time.monotonic() + (RESUME_LOCK_WAIT if wait is None else wait)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in _BUSY:
                    break                   # a filesystem that cannot lock
                waited = True
                if time.monotonic() >= deadline:
                    raise ResumeBusy(
                        f"another `collab host` has been resuming this session for more than "
                        f"{RESUME_LOCK_WAIT:.0f} s ({root / RESUME_LOCK_FILE}); try again") from None
                time.sleep(0.05)
        yield waited
    finally:
        os.close(fd)                        # closing releases the lock


def stop_session(cfg: HubConfig, *, purge: bool = False) -> dict[str, Any]:
    """Stop a session's hub, and optionally delete what it held.

    Processes are ended by the pid each one recorded, never by matching command
    lines — a pattern like "collab.hub_main" also matches the shell you typed
    it in, which is a good way to kill your own terminal.
    """
    import os
    import shutil
    import signal

    result = {"session_id": cfg.session_id, "hub_stopped": False,
              "daemon_stopped": False, "tunnel_stopped": False, "purged": False}

    result["tunnel_stopped"] = False
    # Stop advertising it first. A hub takes a moment to shut down, and for
    # that moment `os.kill(pid, 0)` still succeeds — so the machine registry
    # goes on offering a session whose socket is already closed, and whoever
    # takes the offer gets a bare "connection refused" instead of being told
    # the session is down.
    for pid in (cfg.pid, _daemon_pid(cfg).pid):
        if pid:
            peers.withdraw(cfg.session_id, pid)

    # STAMPS, NOT NUMBERS. Every one of these is about to be signalled, and a
    # number on its own does not name a process: it names whatever holds that
    # number now, which after a reboot is a stranger. `Stamp.alive` refuses one
    # written on another boot outright, so a session left behind by a machine
    # that went down is cleaned up without a signal being sent at all.
    # THE RECORD FIRST, THEN THE SIGNALS. A deliberate stop is written before
    # the hub is signalled, so the host's daemon — which revives a gone hub on
    # its next feed drop and is signalled a moment after the hub — finds it
    # whichever of the two goes first. The hub writes the same record on its
    # own graceful exit; this one is for a hub that never gets that far.
    import time as _time
    update_fields(cfg.dir, stopped={"at": _time.time(), "why": "signal"})
    for label, who in (("hub_stopped", cfg.hub_stamp()),
                       ("daemon_stopped", _daemon_pid(cfg)),
                       ("tunnel_stopped", cfg.tunnel_process())):
        if not who.ours_to_signal():
            continue
        try:
            os.kill(who.pid, signal.SIGTERM)
            result[label] = True
        except (OSError, ProcessLookupError):
            pass

    # AND WHOEVER HOLDS hub.lock. Two hubs spawned at once can each record
    # themselves before either has the lock, so hub.json may name the one that
    # lost and is exiting; the lock names the one that runs.
    running = lock_holder(cfg)
    if running is not None and running.pid not in (os.getpid(), cfg.hub_stamp().pid) and running.ours_to_signal():
        try:
            os.kill(running.pid, signal.SIGTERM)
            result["hub_stopped"] = True
        except (OSError, ProcessLookupError):
            pass

    if purge:
        shutil.rmtree(cfg.dir, ignore_errors=True)
        result["purged"] = True
    return result


def lock_holder(cfg: "HubConfig") -> "Stamp | None":
    """The hub that holds this session's hub.lock right now, by the Stamp it
    wrote there, or None. Asked of the kernel first (a shared, non-blocking
    probe): a lock nobody holds names nobody, whatever its file still says;
    and a stamp that is no longer alive is nobody either."""
    from ..client import exclusive
    if exclusive.taken(cfg.dir, name=exclusive.HUB_LOCK_FILE) is not True:
        return None
    try:
        text = (cfg.dir / exclusive.HUB_LOCK_FILE).read_text().strip()
    except OSError:
        return None
    stamp = decode(text)
    return stamp if stamp.pid and stamp.alive() else None


def spawn_hub(cfg: "HubConfig", env: dict[str, str], log_path: Path,
              command: list[str] | None = None, *, trim: bool = True) -> int:
    """Start the hub detached, and record its pid and start stamp at once.

    The hub writes its own pid when it is up, but whoever started it may stop
    waiting first, and until then hub.json named 0 (or a dead hub, when the
    daemon revives one): `collab kill` signalled nothing and the hub ran on
    (T_cf1f2c12b363). Only these two keys are written (update_fields), so the
    hub's own later save is not overwritten, and it writes the same pid. Both
    `collab host` and the daemon's revive start the hub here.

    A pid whose start time cannot be read is recorded as 0, not as a bare
    number: a bare number is trusted as-is and, once reused, names a stranger.
    """
    import subprocess
    from ..client.exclusive import stamp_for
    from ..client.daemon_files import open_log
    # It stands where the person typed: without that folder on its path (`own_python`).
    argv, env = own_python.detached("-m", "collab.hub_main", cfg.session_id, env=env)
    with open_log(log_path, trim=trim) as fh:
        child = subprocess.Popen(
            command or argv,
            stdout=fh, stderr=fh, stdin=subprocess.DEVNULL,
            start_new_session=True, env=env,
        )
    if not getattr(child, "pid", 0):
        return 0  # nothing we can name (a stand-in in tests)
    # Never over a live hub: if one already runs, this child will lose
    # hub.lock and exit, and the record must go on naming the one that runs
    # (lead gate on #205). The winner re-records itself once it has the lock.
    current = HubConfig.load(cfg.session_id, cfg.home)
    if current is not None and current.hub_stamp().alive():
        return child.pid
    fresh = stamp_for(child.pid)
    # A hub started — by `collab host`, a resume, or the daemon's revive —
    # clears the record of the last deliberate stop: from now on its going
    # away is news again.
    if fresh.started:
        update_fields(cfg.dir, pid=child.pid, pid_stamp=fresh.encode(), stopped=None, ready_pid=0, ready_stamp=STARTING)
    else:
        update_fields(cfg.dir, pid=0, pid_stamp="", stopped=None, ready_pid=0, ready_stamp=STARTING)
    return child.pid


@contextlib.contextmanager
def record_lock(session_dir: Path | str, wait: float = 2.0):
    """One at a time over a read of `hub.json`, the change and the write of the whole. Two that did it at once each wrote
    what they had read, and one change was lost: with a link rotated without a pause, 1 hub of 24 lost the word that it
    listens. On the folder itself, so that no file is left; and WITHOUT the lock where there is none to have, or one is
    not let go: a record written late is worse than one written beside another."""
    try:
        import fcntl
        fd = os.open(session_dir, os.O_RDONLY)
    except (ImportError, OSError):
        yield
        return
    try:
        until = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > until:
                    break
                time.sleep(0.005)
            except OSError:
                break
        yield
    finally:
        os.close(fd)


def update_fields(session_dir: Path, **fields: Any) -> bool:
    """Change exactly these keys in a `hub.json`, leaving every other one alone.

    NOT `HubConfig.save()`, WHICH IS A READ-MODIFY-WRITE OF THE WHOLE OBJECT.
    Two writers is not a hypothetical here: the tunnel watcher rewrites the
    address whenever the tunnel is relaunched, and `collab url --rotate`
    rewrites the invite on a hub that is already running. Whole-object saves
    race — the watcher loads, rotate saves a new invite, the watcher saves what
    it loaded, and the invite on disk is the retired one while the store holds
    the new. `collab url` then prints a link that opens nothing.

    `reboot._sweep_hub` is the precedent and states the rule: read the JSON,
    change only the keys you own, write everything else back exactly as it was.
    A file that cannot be read is left alone rather than replaced by whatever
    this process happens to be holding.
    """
    with record_lock(session_dir):
        return _update(session_dir, fields)


def _update(session_dir: Path, fields: dict[str, Any]) -> bool:
    path = Path(session_dir) / "hub.json"
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    data.update(fields)
    tmp = scratch(path)
    try:
        tmp.write_text(json.dumps(data, indent=2) + "\n")
        os.chmod(tmp, 0o600)        # it holds the invite and the host token
        tmp.replace(path)
    except OSError:
        discard(tmp)
        return False
    return True


def daemon_stamp(cfg: HubConfig) -> Stamp:
    """The session's listener, by its recorded stamp: the process that revives
    a dead hub, which a cutover has to stop FIRST (see `cli`'s cutover)."""
    return _daemon_pid(cfg)


def _daemon_pid(cfg: HubConfig) -> Stamp:
    """The listener this session recorded, as much identified as its file allows."""
    try:
        return parse_stamp((cfg.dir / "daemon.pid").read_text())
    except OSError:
        return Stamp()


#: Where the protected entrance has another certificate than the one its members hold. Said in the hub's log, by `collab resume` and in `collab status` on the host's machine.
ENTRANCE_RENEWED = ("the certificate of this session's protected entrance was made anew ({when}), because the one before was gone or could not be used any more. Every member on your "
                    "network that held it is shut out, and refuses this host until it joins again. Bring each of them, by another way than this session, the link that "
                    "`collab url --pinned` prints now, or `collab url --pinned ADDRESS` with the address they knew this machine by: they come back under their own names. If you have a copy of local-tls.crt and local-tls.key, stop the session and put both back instead")


def entrance_renewed(cfg: HubConfig) -> str:
    """That sentence, for two weeks after it happened; "" else."""
    at = cfg.entrance_renewed
    if type(at) not in (int, float) or not 0 < at <= time.time() + 60 or time.time() - at > 14 * 86400:
        return ""
    return ENTRANCE_RENEWED.format(when=time.strftime("%Y-%m-%d %H:%M", time.localtime(at)))


def pinned_line(cfg: HubConfig, where: str = "") -> tuple[str, str]:
    """`where`: the address, with its port if that is another, by which others reach this machine; "" for its own on the network. (the line that joins by this session's protected entrance on the network, ""), or ("", why there is none). It names the entrance's certificate, so whoever joins by
    it speaks to this host alone from the first byte: `join_line`'s, on a network, has the invite and the first token cross it in the clear."""
    from ..routes import _host_port, pin_of
    from .local_tls import read_certificate
    from .tunnel import local_ip
    if cfg.bind in ("127.0.0.1", "localhost", "::1") and not where:
        return "", "this hub listens on this machine alone, so no other can join by its address. Start it with `--bind 0.0.0.0` to open it to your network"
    if not cfg.secure_port or not cfg.hub_stamp().alive():
        return "", "its protected entrance is not up: the hub does not run, or could not make a certificate (`hub.log` in the session's folder says which)"
    address = where or (local_ip() if cfg.bind in ("0.0.0.0", "::", "*") else cfg.bind)
    if not where and address.startswith("127."):
        return "", "this machine's own address on the network could not be found out. Name it: `collab url --pinned ADDRESS`"
    pin = pin_of(read_certificate(cfg.dir))
    if not pin:
        return "", "the certificate of its protected entrance cannot be read"
    from urllib.parse import urlsplit
    from ..routes import url
    # A forwarded port is somebody's own doing, and only they know it: the certificate vouches for the host whatever leads there.
    given = url("https://" + (f"[{address}]" if address.count(":") > 1 and "[" not in address else address))
    if not given or urlsplit(given).path:
        return "", f"{address!r} is no address. It is HOST or HOST:PORT, as others reach this machine"
    return f"collab join {given if urlsplit(given).port or address.endswith(':443') else _host_port(given, cfg.secure_port)}#{cfg.invite}.{pin}", ""


def join_line(cfg: HubConfig) -> str:
    """The single line a host hands to someone else."""
    base = cfg.public_url or cfg.local_url
    if base == cfg.local_url and not cfg.taken_over:
        # Preserve the exact legacy local-only line, including its fragment.
        return f"collab join {base}#{cfg.invite}"
    if base != cfg.local_url or cfg.taken_over:
        from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
        parsed = urlsplit(base)
        query = [(key, value) for key, value in parse_qsl(parsed.query)
                 if key not in {"collab_session", "collab_local", "collab_cert"}]
        # Ordinary links keep their short legacy spelling. Routed public
        # paths carry only the expected session id for pre-credential health
        # checking; local destinations/certificates arrive after the join.
        # AND A SESSION THAT WAS HANDED OVER, whose link goes to members too: by
        # it 2.2.0 to 2.4.0 know their own session at an address they never saw,
        # and come back as themselves. Without it the hub refused them their own
        # name, and with another one their tasks and direct messages were not theirs.
        if cfg.taken_over or parsed.path.rstrip("/").endswith("/s/" + cfg.session_id):
            query.append(("collab_session", cfg.session_id))
        base = urlunsplit((parsed.scheme, parsed.netloc, parsed.path,
                          urlencode(query), ""))
    link = f"{base}#{cfg.invite}"
    return "collab join " + (shlex.quote(link) if "?" in base else link)
