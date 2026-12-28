"""A hub's attachment to the machine proxy; hubs never own its process."""
from __future__ import annotations

import contextlib
import logging
import os
import re
import signal
import subprocess
import threading
import time
from urllib.parse import urlsplit

from . import own_python
from . import proxy
from .client import exclusive
from .client.daemon_files import open_log

logger = logging.getLogger("collab.proxy_host")


def proxy_env(base) -> dict:
    """The environment the MACHINE-WIDE proxy starts with: this hub's, minus
    everything that names one session or one agent. It was `os.environ`
    whole, so the proxy carried the starting hub's COLLAB_HOME, agent kind and
    owner — and an owner is what makes a collab process follow an agent and
    stop when it leaves, which the proxy serving every session must never do.
    """
    from . import owner

    env = owner.without_owner(dict(base))
    for name in ("COLLAB_HOME", "COLLAB_AGENT_KIND"):
        env.pop(name, None)
    return env


def _number(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version)[:3])


def proved(state) -> bool:
    """Does the record say enough of the proxy's process to end it: its start time and the boot, beside its number?

    `Stamp.alive` takes a field that is not there for one that agrees, which is right for a question and wrong before a
    signal: a record with a bare number was believed, and whoever had that number by then was ended (review R35-2)."""
    stamp = exclusive.decode(state.stamp)
    return bool(stamp and stamp.started and stamp.boot)


def older_than_this(version: str) -> bool:
    """Is this the version of an older collab than the one asking, by its number? One that names none is from before 2.5.1."""
    from . import __version__
    return _number(version) < _number(__version__)


def newer_than_this(version: str) -> bool:
    """That of a newer one is left alone, and `collab host` says that it is there."""
    from . import __version__
    return _number(version) > _number(__version__)


def why_an_older_one_stayed(state) -> str:
    """What `collab host` says of a proxy of an older collab that `SharedProxy._make_way` left in front of the session."""
    if not older_than_this(state.version):
        return ""
    still = f"the shared proxy in front of this session is still that of collab {state.version or 'before 2.5.1'}"
    if not proved(state):
        return (f"{still}: its record does not say enough of process {state.pid} to prove that it is the proxy, so it was left alone. "
                "See what that process is, and end it yourself if it is `collab.proxy_main`")
    return (f"{still}, because other sessions are behind it. `collab kill` every session you host on this machine and "
            "`collab resume` each: it is started anew with the first")


def use_proxy(mode: str, setting: str) -> bool:
    if mode == 'own':
        return False
    if mode == 'proxy':
        return True
    return setting != 'off'


class SharedProxy:
    """TunnelSupervisor interface without ownership of the shared tunnel.

    The proxy's own exclusive lock serializes simultaneous startup attempts.
    A session stopping must leave it alone; it exits after the registry empties.
    """

    shared = True

    def __init__(self, session_id: str, *, domain: str = '', primary: bool = False,
                 timeout: float = 35):
        self.session_id = session_id
        self.domain = domain
        #: Whether this session's host asked, explicitly, to be the session a
        #: bare-domain link reaches (`collab host --primary`, kept in hub.json
        #: so a revived hub asks again). Never implied by starting the proxy:
        #: that made the primary whichever hub noticed a dead proxy first.
        self.primary = primary
        #: The session holding the primary when ours was refused, else ''.
        self.primary_holder = ''
        self.timeout = timeout
        self.public_url = ''
        self.last_error = ''
        self.restarts = 0
        self._child = None

    def own_pid(self) -> int:
        return 0

    def stop(self) -> None:
        # Ownership belongs to proxy_main, never to an individual hub.
        pass

    def _url(self, state) -> str:
        if not state.public_url:
            self.last_error = state.error or 'shared proxy has no public tunnel'
            return ''
        if self.domain and urlsplit(state.public_url).hostname != self.domain:
            self.last_error = ('shared proxy uses another domain; use --tunnel own '
                               'for a separate per-session tunnel')
            return ''
        self.last_error = ''
        return proxy.session_base(state.public_url, self.session_id)

    @staticmethod
    def _alive(state) -> bool:
        stamp = exclusive.decode(state.stamp)
        return bool(stamp and stamp.pid == state.pid and stamp.alive())

    def _claim(self) -> None:
        """Claimed on disk rather than passed to the proxy we may spawn: the
        proxy is usually running already, and an argument to a process that
        is never started reaches nobody. The running proxy reads the primary
        from the state file on each request (briefly cached)."""
        if not self.primary:
            return
        holder = proxy.claim_primary(self.session_id)
        self.primary_holder = '' if holder == self.session_id else holder
        if self.primary_holder:
            logger.warning("the shared proxy's primary is %s; bare-domain links "
                           "reach that session, not this one", holder)
            # Refused once, asked no more: `ensure()` re-runs `start()` and so
            # this claim whenever it finds the proxy dead, and a refused hub
            # kept asking — it took the slot silently after the holder was
            # purged and the proxy restarted (adversarial review of #163). The
            # CLI drops the recorded claim too; asking again is explicit.
            self.primary = False

    def start(self) -> str:
        state = proxy.ProxyState.load()
        # The domain first: a session on another domain must not claim this
        # proxy's root (its public address is refused below anyway).
        if not (self.domain and state.public_url
                and urlsplit(state.public_url).hostname != self.domain):
            self._claim()
        if self._alive(state) and not self._make_way(state):
            self.public_url = self._url(state)
            return self.public_url
        command, env = own_python.detached('-m', 'collab.proxy_main', env=proxy_env(os.environ))
        if self.domain:
            command.extend(['--domain', self.domain])
        child = self._child
        if child is None or child.poll() is not None:
            with open_log(proxy.log_path()) as log:
                child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log,
                                         stderr=log, start_new_session=True,
                                         env=env)
            self._child = child
            threading.Thread(target=child.wait, daemon=True,
                             name='collab-proxy-reaper').start()
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            state = proxy.ProxyState.load()
            if self._alive(state):
                self.public_url = self._url(state)
                return self.public_url
            if child.poll() not in (None, 0):
                break
            # A successful competing startup exits zero; wait for its lock holder.
            time.sleep(.05)
        self.last_error = 'shared proxy did not start; inspect proxy/proxy.log in the peer registry'
        self.public_url = ''
        return ''

    def _make_way(self, state) -> bool:
        """End a running proxy of an OLDER collab that nobody else is behind, so that this session gets its own build's.

        It runs on for a minute after its last session, and a hub started again within that minute, as whoever updates
        does, stood behind the old one for good: a new version's limits did not reach the very people they were for. With another
        live session behind it it stays, since ending it would cut that one off; `collab host` says so.

        WHOSE PROCESS IT IS: the one on record in this account's own registry, and only while it is still that one by
        its number, its start time and the boot, all three on record (`proved`). Never by a name, and never twice: of
        two hubs that start together the second still holds the old one's stamp, which names nobody any more.
        WHO IS BEHIND IT: the sessions it would route to, which are those whose hub's process is alive and has said so
        within `peers.STALE_AFTER`. Nobody is asked anything, so one that is slow to answer counts like any other. In
        doubt it stays: the record of a hub that died, whose number somebody else has by now, may hold it for that long
        and no longer. One that is just
        starting and not entered yet may lose it, and has the new one at its next look (`ensure`)."""
        if not older_than_this(state.version):
            return False
        others = [one for one in proxy.Routes().table() if one != self.session_id]
        stamp = exclusive.decode(state.stamp)
        if not proved(state):
            logger.warning("the shared proxy on record (pid %d) could not be proved ours, and is left alone", state.pid)
            return False
        if others:
            return False
        logger.warning("ending the shared proxy of collab %s (pid %d): no other session is behind it",
                       state.version or 'before 2.5.1', stamp.pid)
        for sig, wait in ((signal.SIGTERM, 8.0), (signal.SIGKILL, 3.0)):
            if not stamp.alive():               # by its start time as well: never a number alone
                break
            with contextlib.suppress(OSError):
                os.kill(stamp.pid, sig)
            until = time.monotonic() + wait
            while stamp.alive() and time.monotonic() < until:
                time.sleep(0.05)
        return not stamp.alive()

    def ensure(self) -> tuple[str, bool]:
        previous = self.public_url
        state = proxy.ProxyState.load()
        if self._alive(state):
            self.public_url = self._url(state)
        else:
            self.restarts += 1
            self.start()
        return self.public_url, self.public_url != previous
