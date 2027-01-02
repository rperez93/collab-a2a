"""One line in the hub's log where its loop stood still for more than a second.

NOBODY IS ANSWERED MEANWHILE, by any way in, and nothing said so: a listener reads «the host is away», a command waits, and the log is empty. In a soak on 2026-12-27
two half minutes of refused connections went back to it (`local_tls.py`), and that the hub had stood still for three seconds before them had to be worked out.

IT TELLS WAITING FROM WORK, as far as the system says it: how long the process computed in that time, and how many pages of its memory had to come from disk. A hub that
computed all the while was held by our own code; one that did not was kept waiting, by a machine short of memory if there are pages.

NO CLOCK OF ITS OWN: uvicorn wakes the loop ten times a second in any case, and this looks at the time as it does.
"""
from __future__ import annotations

import logging
import time
from typing import Any, NamedTuple

import uvicorn

try:
    import resource
except ImportError:                     # Windows: the line is without what the process did
    resource = None                     # type: ignore[assignment]

logger = logging.getLogger(__name__)

#: How long uvicorn sleeps between two ticks (`Server.main_loop`).
TICK = 0.1
#: From when on it is said. A member that looks for a local way to the hub gives it 0.75 s (`routes.LOCAL_DEADLINE`): from about here on others notice it too.
LATE = 1.0
#: At most one line in so many seconds, with the worst and the number of all since the last.
SAID_AGAIN = 60.0


class _Pause(NamedTuple):
    seconds: float
    ended: float
    computed: float | None
    from_disk: int | None


NONE = _Pause(0.0, 0.0, None, None)


def _done() -> tuple[float, int] | None:
    """(processor seconds, pages read from disk) of this process so far."""
    if resource is None:
        return None
    used = resource.getrusage(resource.RUSAGE_SELF)
    return used.ru_utime + used.ru_stime, used.ru_majflt


class Watch:
    """Told each time the loop goes round; `tick` is all it costs."""

    def __init__(self) -> None:
        self._before: float | None = None
        self._did = _done()
        self._count, self._worst = 0, NONE
        self._said: float | None = None

    def tick(self) -> None:
        # Not the time of day, which somebody may set, and which goes on while a laptop is asleep.
        now, did = time.monotonic(), _done()
        if self._before is not None and (late := now - self._before - TICK) > LATE:
            self._count += 1
            if late > self._worst.seconds:
                self._worst = _Pause(late, now, *((did[0] - self._did[0], did[1] - self._did[1]) if did and self._did else (None, None)))
        self._before, self._did = now, did
        if self._count and (self._said is None or now - self._said >= SAID_AGAIN):
            logger.warning("%s", self._words(now))
            self._said, self._count, self._worst = now, 0, NONE

    def _words(self, now: float) -> str:
        worst = self._worst
        times = f"for {worst.seconds:.1f} s" if self._count == 1 else f"{self._count} times, for {worst.seconds:.1f} s at the longest,"
        if now - worst.ended >= 1:                      # it waited for its line
            times += f" until {now - worst.ended:.0f} s ago" + ("" if self._count == 1 else ",")
        did = "" if worst.computed is None else (
            f". {'In that time' if self._count == 1 else 'In the longest'} it computed for {worst.computed:.1f} s, and {worst.from_disk} pages of its memory had to come from disk")
        last = "the first time since it started" if self._said is None else f"the last line on this is {now - self._said:.0f} s old"
        return f"this hub stood still {times} and answered nobody meanwhile{did} ({last})"


class Server(uvicorn.Server):
    """uvicorn's own, with that look at the time. `on_tick` is there in 0.30.0, the oldest that `pyproject.toml` allows, in 0.52.4, 0.54.0 and 0.58.0: with each the line was said by a
    real hub that was held for 2 s. On one that no longer calls it the hub runs all the same, and the line is never said (`tests/test_a_hub_that_stood_still_says_so.py` finds that)."""

    def __init__(self, config: Any) -> None:
        super().__init__(config)
        self.stood_still = Watch()
        #: uvicorn has taken a stop, and gives it on to the hub's own handler when it is done (`hub_main._graceful_stop`).
        self.asked_to_stop = False

    def handle_exit(self, sig: int, frame: Any) -> None:
        self.asked_to_stop = True
        super().handle_exit(sig, frame)

    async def on_tick(self, counter: int) -> bool:
        self.stood_still.tick()
        return await super().on_tick(counter)


__all__ = ["Server", "Watch"]
