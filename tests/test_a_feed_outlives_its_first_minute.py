"""A real listener on a real hub, by a real clock, for longer than any time that the hub gives a request. Every test of the feed was over within the minute after which
a hub under Python 3.10 and 3.11 ended it (2026-12-28), and the one that was not moved its clock and was red by chance."""
from __future__ import annotations

import time

from collab.server import paced
from whole_daemon import World, until


def test_a_listener_has_the_same_feed_after_more_than_a_minute(live_server, tmp_path):
    world = World(live_server, tmp_path / "cal")

    def look(daemon):
        # NOT THE FIRST ONE: a listener may leave that by itself, for the way to the hub that it finds then.
        until(lambda: daemon.connected_since and time.time() - daemon.connected_since > 3, "a feed that stays", 40)
        opened = daemon.connected_since
        while (age := time.time() - opened) < paced.ARRIVING + 4:
            assert (daemon.connected_since, daemon.failures) == (opened, 0), f"it was dropped {age:.0f} s after it had opened"
            time.sleep(0.05)
    world.run(look)
