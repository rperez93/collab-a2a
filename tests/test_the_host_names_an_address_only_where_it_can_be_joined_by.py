"""What stands under the link of a session with no public address.

It was this computer's own address, whatever the hub listened on. A hub that hears this machine alone, which is the
default, was given out at an address nobody could join by; and one bound to an address, on a network with no way out,
at `http://127.0.0.1:PORT` (seen between two hosts, on 2.5.0).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from collab import cli


@pytest.mark.parametrize("bind, mine, said, never", [
    ("127.0.0.1", "192.168.1.5", "this machine alone", "192.168.1.5"),
    ("172.30.0.2", "127.0.0.1", "http://172.30.0.2:9000", "127.0.0.1"),
    ("0.0.0.0", "192.168.1.5", "http://192.168.1.5:9000", "0.0.0.0"),
    ("0.0.0.0", "127.0.0.1", "could not be found out", "127.0.0.1"),
])
def test_the_host_names_an_address_only_where_it_can_be_joined_by(bind, mine, said, never):
    """Each row is one kind of listening and one answer of the machine about its own address."""
    host = bind if bind != "0.0.0.0" else "127.0.0.1"
    line = cli._who_reaches(SimpleNamespace(bind=bind, port=9000, local_url=f"http://{host}:9000"), lambda: mine)
    assert said in line and never not in line
