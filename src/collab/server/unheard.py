"""How long the hub believes in a connection whose other end has stopped answering.

A MACHINE THAT IS SUSPENDED, OR WHOSE LINK IS CUT, SAYS NOTHING. No end arrives, and the hub's writes go into the system's buffer
as before: the keepalive of every open feed is sent every fifteen seconds and nobody looked whether it was ever acknowledged. The
system gives such a connection up in its own time, on Linux after fifteen retransmissions, about fifteen minutes. Until then the
member stood in the roster as online, and launches and goals were given to a machine that was not there. Between two machines that
share no kernel this is the ordinary way to go; on one, a process that ends closes its sockets and is known to be gone at once.
"""
from __future__ import annotations

import contextlib
import socket

#: Seconds that something sent may stay unacknowledged. Three keepalives, as long as a listener waits for the hub before it calls the
#: feed dead (`client/daemon.py`): each side then notices within a minute. Shorter ends feeds over a link that only stumbles, and a
#: feed that ends costs its listener one reconnection from where it was; it loses no event.
UNHEARD_SECONDS = 45


def give_up_on_silence(listener: socket.socket) -> None:
    """For every connection that `listener` accepts from now on: what it accepts takes this over from it.

    Where the system has no such option (macOS, Windows) nothing changes, and its own time holds."""
    option = getattr(socket, "TCP_USER_TIMEOUT", None)
    if option is not None:
        with contextlib.suppress(OSError):
            listener.setsockopt(socket.IPPROTO_TCP, option, UNHEARD_SECONDS * 1000)


__all__ = ["UNHEARD_SECONDS", "give_up_on_silence"]
