"""A machine that is suspended, or whose link is cut, says nothing, and its session's host went on showing it online for 945 s, measured
between two hosts (benchmarks/hosts, `away`); 49 s with this. ONLY FOR A MEMBER THAT REACHES THE HOST ITSELF OVER THE NETWORK: behind the
shared proxy or a tunnel the hub's connection is one of this machine's own, and is never silent."""
from __future__ import annotations

import socket
from types import SimpleNamespace

import pytest

from collab import hub_main
from collab.server import local_tls
from collab.server.unheard import UNHEARD_SECONDS

pytestmark = pytest.mark.skipif(not hasattr(socket, "TCP_USER_TIMEOUT"), reason="this system has no such limit to set")


def _taken_over(listener: socket.socket) -> int:
    with socket.create_connection(listener.getsockname()[:2]):
        accepted, _ = listener.accept()
        with accepted:
            return accepted.getsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT)


def test_the_hub_gives_up_a_connection_that_acknowledges_nothing(tmp_path):
    """Asked of an ACCEPTED connection, since that is where it counts and it is set on the listener."""
    with hub_main.claim_port(SimpleNamespace(bind="127.0.0.1", port=0, dir=tmp_path, port_was=0)) as listener:
        assert _taken_over(listener) == UNHEARD_SECONDS * 1000


async def test_so_does_the_entrance_by_which_other_machines_come_in(monkeypatch):
    """Members on other machines are the hub's own neighbours by then: the entrance alone sees that one has gone silent."""
    entrance = local_tls.LocalTLS("http://127.0.0.1:1", "127.0.0.1", None)

    async def nobody(self):
        pass
    monkeypatch.setattr(local_tls.LocalTLS, "_accept_loop", nobody)
    await entrance.start()
    entrance._socket.setblocking(True)
    with entrance._socket:
        assert _taken_over(entrance._socket) == UNHEARD_SECONDS * 1000
