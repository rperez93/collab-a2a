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


def behind(launched: Mapping[str, Mapping[str, Any]], who: str) -> str:
    """The member that `who`'s own askings are counted to: whoever asked for it, and for that one, up to one that
    nobody asked for. NOT ITS PARTY, which is whose machine carried it in and may be somebody else's."""
    seen = [who]
    while len(seen) < DEEPEST:
        by = (launched.get(seen[-1]) or {}).get("by")
        if not isinstance(by, str) or not by or by in seen:
            break
        seen.append(by)
    return seen[-1]


def standing(launched: Mapping[str, Mapping[str, Any]], who: str) -> tuple[str, tuple[str, ...]]:
    """(its party, everybody it or one above it was asked for by): what `apart` needs, for a reader that has
    each member's own row and not the whole record – where one of a chain has left, the chain is broken."""
    chain = _up(launched, who)
    return chain[-1], tuple(sorted({by for one in chain if isinstance(by := (launched.get(one) or {}).get("by"), str) and by}))


def apart(checker: str, checkers: tuple[str, tuple[str, ...]], of: str, ofs: tuple[str, tuple[str, ...]]) -> bool:
    """`independent`, from two standings."""
    return checker != of and of not in checkers[1] and checkers[0] != ofs[0]


def independent(launched: Mapping[str, Mapping[str, Any]], checker: str, of: str) -> bool:
    """May `checker` check what `of` did, as somebody else?"""
    return apart(checker, standing(launched, checker), of, standing(launched, of))


#: What a check inside the host's own party is called, wherever its result is shown.
LABEL = "same machine's agent"


def within(launched: Mapping[str, Mapping[str, Any]], checker: str, of: str) -> bool:
    """Is `checker` no somebody else to `of`, though it is another member? `launched`: every mark there is, the
    host's own agents' included. Said of a check that was allowed, never asked to refuse one."""
    return checker != of and not independent(launched, checker, of)


def beneath(launched: Mapping[str, Mapping[str, Any]], one: str, of: str) -> bool:
    """Is `one` that member itself, or an agent launched by it or for it, through however many? FROM `of` DOWNWARDS, and
    not `within`: two agents of one machine are one party, and what is said of the one's work is not the other's."""
    seen, todo = {one}, [one]
    while todo and len(seen) < DEEPEST:
        above = launched.get(todo.pop()) or {}
        todo += (new := {up for k in ("by", "on") if isinstance(up := above.get(k), str) and up} - seen)
        seen |= new
    return bool(one and of) and of in seen


def brought_by(launched: Mapping[str, Mapping[str, Any]], who: str) -> list[str]:
    """All whom `who` carried in, and those they did: what stays behind when `who` is removed."""
    return sorted(one for one in launched if who in _up(launched, one)[1:])


def said(mark: Any, names: Mapping[str, str]) -> str:
    """How a roster row's mark reads to a person who decides about that member; "" for one with none."""
    if not isinstance(mark, Mapping) or not isinstance(on := mark.get("on"), str):
        return ""
    by = mark.get("by")
    whose = f"brought in from {names[on]}'s machine" if on in names else "brought in from the machine of somebody who has left"
    return whose if by == on or not isinstance(by, str) else f"{whose}, asked for by {names.get(by) or 'somebody who has left'}"


def tag(mark: Any, names: Mapping[str, str]) -> str:
    """`said`, in the few words a roster row has room for: «cal's agent, for ann»."""
    if not isinstance(mark, Mapping) or not isinstance(on := mark.get("on"), str):
        return ""
    by, whose = mark.get("by"), f"{names[on]}'s agent" if on in names else "agent of somebody who left"
    return f"{whose}, for {names[by]}" if isinstance(by, str) and by != on and by in names else whose


__all__ = ["LABEL", "apart", "behind", "beneath", "brought_by", "independent", "party", "said", "standing", "tag", "within"]
