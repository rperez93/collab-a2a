"""What a person is told where a host could not be reached, or could not be trusted, before a word of it was read.

EVERY SUCH FAILURE WAS SPOKEN OF AS A VERSION. The first thing a client asks is `/compatibility`, and whatever ended that question was
passed on as «Collab 2.0.0 or newer stable 2.x is required on both sides — upgrade/restart the host». Between two installs of 2.5.0 whose
link was cut it said so, and so did a standby whose host had a certificate it was not given. Who believes it updates a machine that
needs nothing, and looks no further. The sentence on versions is left for what answered and is no hub that fits.

BY THE EXCEPTION'S OWN CAUSES, since httpx and urllib wrap the same few: a certificate that is not accepted, a refused connection, a
name nobody knows, no answer in time. By name where the class would have to be imported: the status line reads this too.

NOT COVERED: a host that does answer, but so slowly that our own deadline for the whole answer ends the read. That is no failure of the
connection's, and such a host is still spoken of by its version.
"""
from __future__ import annotations

from typing import Any


def _causes(exc: Any) -> list[BaseException]:
    """`exc` and what it came from, the outermost first: by `raise … from`, by what was being handled, and by urllib's `reason`."""
    found: list[BaseException] = []
    while isinstance(exc, BaseException) and exc not in found and len(found) < 12:
        found.append(exc)
        exc = next((one for one in (exc.__cause__, getattr(exc, "reason", None), exc.__context__) if isinstance(one, BaseException)), None)
    return found


def said(address: str, exc: Any) -> str:
    """Why nothing of the host at `address` was read, and what to do; "" where something answered, or where this cannot tell.

    IT SPEAKS OF THIS REQUEST ALONE, at its end. A command that lasts asks the host again after fifteen seconds, and may have sent much before: «nothing
    of yours was sent» stood behind the second of two queued messages whose first had been delivered."""
    causes = _causes(exc)
    names = {kind.__name__ for one in causes for kind in type(one).__mro__}
    if "SSLCertVerificationError" in names:
        why = ("its certificate is not one that this machine accepts for this session. If the host was started anew, ask its person for a "
               "fresh link and join again; if not, something else may be answering in its place")
    elif "SSLError" in names:
        why = "no secure connection came about there; something else may be answering in its place"
    elif any(isinstance(one, ConnectionRefusedError) for one in causes):
        why = "nothing listens there. The session's host may have ended or be on another port: its person sees it with `collab status`"
    elif "gaierror" in names:
        why = "this machine cannot find that name. Its connection may be down, or the address be out of date"
    elif "TimeoutError" in names or any(name.endswith("Timeout") for name in names):      # by name: asyncio's is another class on 3.10
        why = "it did not answer in time. Its machine may be off or asleep, or the link to it down or very slow"
    elif any(isinstance(one, OSError) for one in causes) or "NetworkError" in names:
        why = "the connection could not be made or was lost. Its machine may be off or asleep, or the link to it down"
    else:
        return ""
    return f"cannot reach this session's host at {address}: {why}. This request was not sent"


__all__ = ["said"]
