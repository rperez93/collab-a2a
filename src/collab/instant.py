"""The one place that reads a time written as text.

Every hub's stamp ends in «Z», and `datetime.fromisoformat` takes that from Python 3.11 on. Thirteen places wrote it
another way first; two did not, and took the refusal for «no time»: on 3.10 an offer to work here was dropped for good
where two clocks lay half a minute apart. The number of digits behind the second is the other difference: 3.10 takes
three or six, and later ones any.

What no time is means something else to each who asks, so this raises, and says nothing about one without a zone.
"""
from __future__ import annotations

import re
from datetime import datetime

_FRACTION = re.compile(r"(?<=:\d\d)\.(\d+)")


def read(text: str) -> datetime:
    """The time that is written there, the same on every Python. ValueError where it is none."""
    if not isinstance(text, str):
        raise ValueError("a time is read from text")
    return datetime.fromisoformat(_FRACTION.sub(lambda m: "." + m[1][:6].ljust(6, "0"), text.replace("Z", "+00:00")))


__all__ = ["read"]
