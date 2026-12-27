"""How often `/identity` is answered, and whose questions are counted together.

Sixty a minute for one address, whoever asked, was the whole of it up to 2.5.0. ONCE A SESSION HAS MOVED that is too few: a member then sends no token
before its host has proved itself, and this is the question it asks for that. A listener asks 5 times a minute, and 18 to 20 times in the
first one after a handoff (counted, two listeners). Eight on one computer came to some 150, and a message that its sender's
hub was there to take was refused half a minute after the handoff (2026-12-27, one of 82 commands). Twelve would have used up the sixty for good.

SO A QUESTION THAT NAMES A MEMBER (`succession.who`) is counted for that member AT THAT ADDRESS.

NOT FOR THE MEMBER ALONE. What names it is one digest, sent in the open, the same as long as its token lives: whoever saw it once can send it
again. Counted by member alone, sixty of those a minute from anywhere would keep the member from ever proving its host. Counted with
the address, they take nothing from it unless they come from its own, where up to now they needed no digest.

AND ALL OF AN ADDRESS'S TOGETHER have a ceiling, for one that holds many digests: a former host does.

A question that names nobody is counted by address, as it was; so is one that names somebody unknown here."""
from __future__ import annotations

import asyncio
import time
from typing import Callable, Iterable

from .. import diagnostics, succession
from .auth import RateLimiter

#: A minute: of one member at one address, and of all at one address that name nobody.
EACH = 60
#: A minute: of all members at one address. SET AGAINST TWELVE LISTENERS IN THE MINUTE AFTER A HANDOFF, each with a message every five seconds: 12 × 32 = 384.
#: WHERE IT STOPS in that one minute: at the thirtieth listener of one address by its own twenty questions, at the eighteenth that sends messages so as well.
#: In any other minute a listener asks five times, and a hundred and twenty fit.
ALL_OF_ONE_ADDRESS = 600
#: Members are read again for a name not known here, at most so often in seconds. A stranger's made-up names cost one read a second, not one each.
READ_AGAIN = 1.0


class Questions:
    def __init__(self, members: Callable[[], Iterable[tuple[str, str]]]) -> None:
        """`members()`: (id, token hash) of everybody who may use the session. It reads the database, so it is run on a thread."""
        self._members, self._names = members, {}
        self._read_at, self._reading = float("-inf"), None
        self._each = RateLimiter(limit=EACH, window=60.0)
        self._all = RateLimiter(limit=ALL_OF_ONE_ADDRESS, window=60.0)
        self._nobody = RateLimiter(limit=EACH, window=60.0)
        self._noted: dict[str, float] = {}

    async def _read(self) -> None:
        try:
            self._names = await asyncio.to_thread(lambda: {succession.who(hashed): member for member, hashed in self._members()})
        finally:
            self._reading = None

    async def _member(self, name: str) -> str:
        """The id of the member called so by `succession.who`, or "". WHOEVER ASKS WHILE THEY ARE BEING READ WAITS FOR THAT READ: twelve that came at once to a hub
        just started were eleven strangers to it, where strangers had used up what their address had."""
        if len(name) != 64:
            return ""
        if name not in self._names:
            if self._reading is None and time.monotonic() - self._read_at >= READ_AGAIN:
                self._read_at = time.monotonic()
                self._reading = asyncio.ensure_future(self._read())
            if self._reading is not None:
                await asyncio.shield(self._reading)          # one that goes away does not end it for the others
        return self._names.get(name, "")

    async def wait(self, address: str, name: str) -> int:
        """0 where the question is answered, else in how many seconds it would be. An answered one is counted, a refused one is not: ALL ITS COUNTS ARE LOOKED AT
        BEFORE ANY IS ADDED TO. Counted one after the other, a member that the address's ceiling refused lost its own sixty with it."""
        member = await self._member(name)
        counts = [("member", self._each, f"{address} {member}"), ("address", self._all, address)] if member else [("nobody", self._nobody, address)]
        for whose, limit, key in counts:
            if not limit.free(key):
                self._note(whose, member)
                return max(1, limit.retry_after(key))
        for _, limit, key in counts:
            limit.allow(key)
        return 0

    def _note(self, whose: str, member: str) -> None:
        """For the host's person, in the hub's diagnostics: that one of the three counts is used up. AT MOST ONE LINE A MINUTE OF EACH KIND, so three a minute whatever
        comes. With the member's id, as every record there has it; not the address, and not the name that was sent."""
        now = time.monotonic()
        if now - self._noted.get(whose, float("-inf")) >= 60.0:
            self._noted[whose] = now
            diagnostics.log("identity_limit", count=whose, **({"who": member} if member else {}))


__all__ = ["ALL_OF_ONE_ADDRESS", "EACH", "Questions"]
