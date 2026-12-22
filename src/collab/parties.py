"""Who may count as somebody else, where a check has to be somebody else's (S2.6).

A member may bring agents in from its own machine (`server/launch_invites`), and they are members like any
other: with an id, a token and a voice of their own. Every rule that asks for «another participant» – who
verifies a goal, who reviews whom – would then be met by one machine talking to itself.

ONE PARTY: whoever carried an agent in, all it carried in, and all those carried in. Nobody of a party is
independent of another of it. And an agent is not independent of WHOEVER ASKED for it, though that member is of
another party: it was brought in to do that one's work. The other way round is allowed: the asker may check what
an agent it asked for has done, unless they are one party.

PURE. `launched` is the hub's own record, participant id → `{"by", "on"}`, as the roster carries it.
"""
from __future__ import annotations

from typing import Any, Mapping

#: How far a chain is followed. A launch needs a member to carry it out, so a chain cannot close; a record that
#: says otherwise must still end.
DEEPEST = 64


def _up(launched: Mapping[str, Mapping[str, Any]], who: str) -> list[str]:
    """`who`, then whoever carried it in, and so on to one that nobody did."""
    chain = [who]
    while len(chain) < DEEPEST:
        above = (launched.get(chain[-1]) or {}).get("on")
        if not isinstance(above, str) or not above or above in chain:
            break
        chain.append(above)
    return chain


def party(launched: Mapping[str, Mapping[str, Any]], who: str) -> str:
    """The member its party is named by: the one that nobody carried in."""
    return _up(launched, who)[-1]


def independent(launched: Mapping[str, Mapping[str, Any]], checker: str, of: str) -> bool:
    """May `checker` check what `of` did, as somebody else?"""
    if checker == of:
        return False
    chain = _up(launched, checker)
    if of in ((launched.get(one) or {}).get("by") for one in chain):
        return False
    return chain[-1] != party(launched, of)


def brought_by(launched: Mapping[str, Mapping[str, Any]], who: str) -> list[str]:
    """All whom `who` carried in, and those they did: what stays behind when `who` is removed."""
    return sorted(one for one in launched if who in _up(launched, one)[1:])


__all__ = ["brought_by", "independent", "party"]
