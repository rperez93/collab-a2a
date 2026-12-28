"""When the hub last heard from each member, and whether that is longer ago than the member itself lets pass.

AN OPEN FEED SAYS NOTHING OF WHO IS AT ITS END. Through a tunnel or the shared proxy it goes to a program on the hub's own
machine, which stays connected whatever became of the member: one that was cut off in silence stood in the roster as online for
471 seconds and more, through a real tunnel (2026-12-27; the measurement ended before the hub noticed), and a launch was sent to
such a machine. What a member SENDS says more: its listener reads the roster every few seconds, and says how often it means to
(`roster_clocks.EVERY`).

«NOT HEARD FROM», AND NOT «OFFLINE». That is what the hub knows. Nothing is closed, dropped or taken from anybody by it: such a
member is passed over for what begins now, and keeps what it has.

NO CLOCK OF ITS OWN: worked out when somebody asks, from times kept in memory. Nothing on disk, so a hub that was restarted has
heard nobody and judges nobody.
"""
from __future__ import annotations

import time
from typing import Callable

from .. import held

#: The least patience, in seconds. A read of the roster that gets no answer is given up after ten, so three lost one after
#: another are about forty; a listener that hears nothing gives its feed up after 45 (`daemon.READ_TIMEOUT`) and comes back,
#: which is heard; and a member that is cut from a host it reaches with no tunnel between is offline within about a minute.
#: MEASURED (2026-12-27; three containers on one computer, which was busy with a load of 30 to 40, the members reaching the hub
#: through a program on its machine, as through a tunnel): the longest that a healthy listener was silent was 3.0 s in four minutes, and
#: 3.9 s in five on a link with 400 ms of delay that lost one packet in twenty. With its link gone for 5, 20 and 45 s it was heard
#: again a second after, at the latest 46 s after the last time: not said. Gone for 240 s: said after 59 s by the clock of the cut, and
#: no more 9 s after the link was back. THE SAME ON A QUIET MACHINE, a load of 2 to 6, for ten minutes: 3.8 s at the longest, for each of
#: three listeners. So a minute is fifteen times what a healthy one takes. NOT MEASURED: two computers.
LEAST = 60.0
#: And so many of the member's own rounds: with the longest there may be, five minutes, twenty minutes.
ROUNDS = 4
#: A rhythm is taken within the bounds of the setting (`participant_refresh_interval`).
SLOWEST = 300

#: THE HUB'S OWN SILENCE IS NOT ITS MEMBERS'. One that was held up, or slept, heard nobody meanwhile, and called everybody gone
#: as it went on. It writes to every open feed each 15 s (`events.KEEPALIVE_SECONDS`): twice that without a sign of its own work,
#: and everybody has their whole patience again from the next.
STALLED = 30.0


def rhythm(said: str | None) -> int | None:
    """What a member says of itself, in whole seconds; None for one that says nothing that can be read."""
    if not said or len(said) > 3 or not (said.isascii() and said.isdecimal()):
        return None
    return int(said) if 1 <= int(said) <= SLOWEST else None


class LastHeard:
    """One for each hub. `clock` goes on through sleep where the system has such a one (`held.clock`): the hub's own sleep is
    then seen at once as time that it stood still. With one that stops in sleep nobody would be called silent wrongly either."""

    def __init__(self, clock: Callable[[], float] = held.clock, wall: Callable[[], float] = time.time) -> None:
        self._clock, self._wall = clock, wall
        self._heard: dict[str, tuple[float, int]] = {}          # who -> when by the clock, and by the time of day
        self._rounds: dict[str, int] = {}                       # who -> how often it reads, by its own word on this feed
        self._served = clock()
        self._from = self._served                               # nobody is judged by what lies before this

    def served(self) -> float:
        """The hub does something: an answer, a line to a feed. The time, by the clock."""
        now = self._clock()
        if now - self._served > STALLED:
            self._from = now
        self._served = now
        return now

    def heard(self, who: str) -> None:
        """A request came with this member's token, whatever is made of it: one that is refused for coming too often came."""
        self._heard[who] = (self.served(), int(self._wall()))

    def reads_every(self, who: str, seconds: int) -> None:
        self._rounds[who] = seconds

    def left(self, who: str) -> None:
        """Its last feed closed, and that says all there is to say. What it said of itself was for that feed."""
        self._heard.pop(who, None)
        self._rounds.pop(who, None)

    def not_since(self, who: str) -> int | None:
        """The time of day at which this member was last heard from, where that is longer ago than its patience; else None.
        A MOMENT AND NOT A LENGTH: it stays the same while it lasts, or no roster would be like the one before it.

        None too for whoever has not said how often it reads: a client that reads no roster, and a collab older than this.
        Those are judged by their feed alone."""
        every, last, now = self._rounds.get(who), self._heard.get(who), self._clock()
        if every is None or last is None or now - self._served > STALLED:
            return None
        return last[1] if now - max(last[0], self._from) > max(LEAST, ROUNDS * every) else None


__all__ = ["LEAST", "LastHeard", "ROUNDS", "SLOWEST", "STALLED", "rhythm"]
