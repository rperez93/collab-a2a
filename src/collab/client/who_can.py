"""`collab who-can`: the scheduler's answer over this session, shown and nothing more (R3.11).

The reads `scheduler.choose` was kept free of: the roster, everybody's
capabilities, their skill lists and the goals that are open. READ-ONLY: it
assigns nothing, reserves nothing and tells nobody, and it calls no model.

WHAT EACH FIGURE'S AGE IS. The one the reading itself carries
(`quota_observed_at`, `context_observed_at`), not `reported_at`: a daemon sends
its last figures again every minute whether or not anybody took new ones, and
by that stamp a reading hours old would look a minute old.
"""
from __future__ import annotations

import json
import time
from typing import Any, Iterable, Mapping

from .. import unheard
from ..capacity import _stamp
from . import scheduler
from .scheduler import Candidate, Choice, Need, Policy, Row

#: Points of every quota window the work is taken to need when nobody says. NOT
#: MEASURED: it is the size of a guess, half of the reserve kept by default, and
#: the answer prints it so that it is not mistaken for a figure.
COST_PCT = 10.0

#: Each reason and warning in a person's words. The detail follows it.
WORDS = {
    "absent": "not here", "not_in_room": "not in the room", "not_allowed": "may not be given work",
    "no_skill": "does not have the skill", "skill_withdrawn": "left the session", "no_thread": "has no bound thread",
    "other_repo": "another repository", "busy": "busy", "context_full": "context too full",
    "quota_exhausted": "not enough quota", "account_committed": "its account is spoken for",
    "presence_unknown": "not known whether it is here", "not_heard_from": "may not be reached now", "skills_unknown": "has not said what it can do",
    "thread_unknown": "not known whether it has a thread", "context_unknown": "context not known",
    "quota_unknown": "quota not known", "skills_private": "keeps its skills private",
    "skills_stale": "its skills were said long ago", "context_stale": "context too old to go by",
    "quota_stale": "quota too old to go by", "account_unknown": "account not said",
    "repo_unverified": "repository not verified", "repo_unknown": "repository not known",
}


def _dict(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _by_id(rows: Any) -> dict[str, Mapping[str, Any]]:
    return {row["id"]: row for row in rows if isinstance(row, dict) and _text(row.get("id"))} \
        if isinstance(rows, list) else {}


def on_this_machine(profile: Any, roster: Any) -> frozenset[str]:
    """The members of this session whose own profile is in this user's private state here: files, not the machine id that
    each of them reports. Blocking; what cannot be read is «no»."""
    from . import who_speaks
    session_id, found = str(getattr(profile, "session_id", "") or ""), set()
    for pid in _by_id(roster):
        for home in who_speaks._homes(session_id, pid) if session_id else ():
            record = home / "sessions" / session_id / "profile.json"
            try:
                if who_speaks._own(record) and json.loads(record.read_text(encoding="utf-8")).get("participant_id") == pid:
                    found.add(pid)
                    break
            except (OSError, ValueError, AttributeError):
                continue
    return frozenset(found)


def candidates(roster: Any, capabilities: Any, skills: Any, goals: Iterable[Mapping[str, Any]],
               ours: frozenset[str] = frozenset()) -> list[Candidate]:
    """What the hub's four answers say of each participant, in the scheduler's terms.

    Pure. All of it is what peers reported, so a field of the wrong type is a
    field not said: `scheduler` then answers «not known», never «has room»."""
    said, lists = _by_id(capabilities), _by_id(skills)
    held: dict[str, int] = {}
    for goal in goals:
        holder = _text(goal.get("holder"))
        # AS THE HUB COUNTS THEM (`place`), so that nobody it would let wait is taken for free: a goal
        # reported, or said to be stopped, takes no place. A hub that does not say has every one counted.
        if holder and (goal["place"] and goal.get("stage") not in ("stopped", "finished_anyway") if "place" in goal else True):
            held[holder] = held.get(holder, 0) + 1
    out = []
    for pid, person in _by_id(roster).items():
        doc, stats = _dict(_dict(said.get(pid)).get("capabilities")), _dict(person.get("stats"))
        listed = _dict(lists.get(pid))
        cli = _text(doc.get("cli"))
        quota_at = _stamp(stats.get("quota_observed_at"))
        windows = {}
        for name, window in _dict(stats.get("quotas")).items():
            window = _dict(window)
            own = _stamp(window.get("observed_at"))
            windows[str(name)] = {"used_pct": window.get("used_pct"), "observed_at": quota_at if own is None else own,
                                  "resets_at": _stamp(window.get("resets_at"))}
        present = person.get("present")
        out.append(Candidate(
            id=pid, present=present if isinstance(present, bool) else None,
            unheard=unheard.said(person, time.time()),
            machine=_text(person.get("machine_id")), cli="" if cli in ("unknown", "nested") else cli,
            skills_state=_text(listed.get("state")) or _text(person.get("skills_state")) or "unknown",
            skills=tuple(s["name"] for s in listed.get("skills") or [] if isinstance(s, dict) and _text(s.get("name")))
            if isinstance(listed.get("skills"), list) else (),
            repo_keys=tuple(k for k in doc["repo"] if _text(k)) if isinstance(doc.get("repo"), list) else (),
            repo_name=_text(person.get("repo")),
            # A binding is shown only to who may address it: not shown is not «none».
            thread=True if _dict(doc.get("binding")).get("handle") else None,
            open_goals=held.get(pid, 0),
            context_pct=stats.get("context_pct"), context_at=_stamp(stats.get("context_observed_at")),
            quotas=windows, account=_text(doc.get("account")),
            quota_scope=_text(stats.get("quota_scope")) or "unknown", automatic=doc.get("assign") != "off",
            # COUNTED ONLY, so the host's own agents too, whose party the hub names apart since nothing is refused them.
            party=_text((mark := _dict(person.get("launched"))).get("party")) or _text(mark.get("counted_with")), ours=pid in ours))
    return out


def read(hub: Any, *, page: int = 200, pages: int = 100) -> tuple[Any, list[Any], Any, list[Any], list[str]]:
    """(roster, capabilities, skill lists, open goals, notes) from the hub, as they are now.

    The capabilities are paged from the beginning and not taken from the cache a
    daemon keeps, nor written to it: this asks once, for one answer. A hub that
    has no list of goals answers without one, and a note says what is missing."""
    from .hub_client import OpRefused
    roster = unheard.by_our_clock(hub.participants())
    capabilities, since = [], 0
    for _ in range(pages):
        answer = hub.capabilities(since=since, limit=page)
        capabilities += answer.get("participants") or []
        after = answer.get("next")
        if type(after) is not int or after <= since:
            break
        since = after
    skills = hub.participant_skills().get("participants")
    notes = []
    try:
        found = hub.open_goals()
        goals = found["goals"]
        if found["more"]:
            notes.append("more goals are open than the hub lists: some who are busy may not be shown as busy")
    except OpRefused as exc:
        if exc.status not in (403, 404):
            raise
        goals = []
        notes.append("this hub lists no goals: nobody could be shown as busy")
    return roster, capabilities, skills, goals, notes


def this_repository(profile: Any, repo: str) -> tuple[str, tuple[str, ...]]:
    """(the name, the keys) of what `--repo` names. THE KEYS ONLY WHERE IT IS THE ASKER'S OWN, by `.` or by its folder's name:
    of another nobody here knows more than what it is called. Blocking."""
    from ..config import repo_for_home
    from . import repo_access
    if not repo or not getattr(profile, "home", ""):
        return repo, ()
    own = repo_for_home(profile.home).name
    return (own, tuple(repo_access.of(profile))) if repo in (".", own) else (repo, ())


def ask(hub: Any, *, skill: str, repo: str = "", repo_keys: tuple[str, ...] = (), machine: str = "", cost_pct: float = COST_PCT,
        reserve_pct: float = 20.0, now: float | None = None, profile: Any = None) -> tuple[Choice, dict[str, str], list[str]]:
    """The choice, everybody's name by id, and what could not be read."""
    from .hub_client import OpRefused
    roster, capabilities, skills, goals, notes = read(hub)
    try:
        each = goals_each(_dict(hub.policy()).get("policy"))
    except OpRefused as exc:
        if exc.status not in (403, 404):
            raise
        each = Policy.goals                 # an older hub, which holds nobody to a number either
    need = Need(key=f"{skill}\0{repo}", cost_pct=cost_pct, skill=skill, repo_name=repo, repo_keys=repo_keys, machine=machine)
    found = candidates(roster, capabilities, skills, goals, on_this_machine(profile, roster) if profile is not None else frozenset())
    choice = scheduler.choose(need, found,
                              Policy(reserve_pct=reserve_pct, goals=each),
                              time.time() if now is None else now)
    people = _by_id(roster)
    names = {pid: _text(row.get("name")) or pid for pid, row in people.items()}
    # SAID TO WHOEVER CHOOSES (S2.6): an agent that came in from a member's machine
    # is no somebody else to that member, nor to whoever asked for it.
    from ..parties import said
    from ..terminal_text import display_line
    notes += [display_line(f"{names[pid]} was {mark}")[:200] for pid, row in people.items()
              if (mark := said(row.get("launched"), names))]
    notes += [display_line(f"{', '.join(names.get(pid, pid) for pid in some)} give their account the same name, by the word of "
                           "different parties: counted as an account each")[:200] for some in scheduler.named_alike(found)]
    return choice, names, notes


def goals_each(policy: Any) -> int:
    """How many open goals one agent may hold, by the session's policy as it was read; the default for one
    that does not say."""
    found = _dict(_dict(policy).get("limits")).get("concurrent_goals_per_agent")
    return found if type(found) is int and found > 0 else Policy.goals


def _facts(row: Row, now: float) -> str:
    bits = []
    if row.quota_left is not None and not row.reasons:
        bits.append(f"{row.quota_left:.0f} points of quota left after the reserve")
    if row.context_pct is not None and not row.reasons:
        bits.append(f"context {row.context_pct:.0f}%")
    if row.open_goals and not any(r.code == "busy" for r in row.reasons):
        bits.append(f"{row.open_goals} open goal{'' if row.open_goals == 1 else 's'} already")
    if not row.automatic:
        bits.append("no automatic choices")
    if row.until is not None:
        bits.append(f"returns {time.strftime('%H:%M', time.localtime(row.until))}")
    return " · ".join(bits)


def lines(choice: Choice, names: Mapping[str, str], notes: Iterable[str], *, skill: str, repo: str = "",
          cost_pct: float = COST_PCT, reserve_pct: float = 20.0, now: float = 0.0) -> list[str]:
    """Every row, for a person. What a peer chose – a name, a directory – is printed clean."""
    from ..terminal_text import display_line

    def told(reason: Any) -> str:
        if reason.detail == scheduler.WARNINGS.get(reason.code):
            return reason.detail            # a sentence already
        detail = f": {reason.detail}" if reason.detail else ""
        return display_line(WORDS.get(reason.code, reason.code) + detail)[:200]
    out = [display_line(f"who can take work needing «{skill}»" + (f" in {repo}" if repo else ""))[:200]
           + f" – taken to cost {cost_pct:g} points of quota, with {reserve_pct:g} kept in reserve"]
    if not choice.ranked:
        out.append("  nobody" + ("" if choice.others else ": the roster is empty"))
    for place, row in enumerate(choice.ranked, 1):
        out.append(f"  {place}. {display_line(names.get(row.id, row.id))[:64]}  {_facts(row, now)}".rstrip())
        out += [f"       but {told(warning)}" for warning in row.warnings]
    if choice.unsure:
        out.append("perhaps: nothing known rules them out, and a figure is missing or old")
    for row in choice.unsure:
        out.append(f"  {display_line(names.get(row.id, row.id))[:64]}  " + "; ".join(map(told, row.reasons))
                   + ("" if row.automatic else " · no automatic choices"))
        out += [f"       and {told(warning)}" for warning in row.warnings]
    unsure = {row.id for row in choice.unsure}
    if len(choice.others) > len(unsure):
        out.append("not now:")
    for row in (r for r in choice.others if r.id not in unsure):
        facts = _facts(row, now)
        out.append(f"  {display_line(names.get(row.id, row.id))[:64]}  " + "; ".join(map(told, row.reasons))
                   + (f" · {facts}" if facts else ""))
    out += [f"note: {note}" for note in notes]
    out.append("nothing was assigned or reserved; whoever receives the work checks again")
    return out


def document(choice: Choice, names: Mapping[str, str], notes: Iterable[str], **asked: Any) -> dict[str, Any]:
    """The same for a program. Who shares an account is said by id; the label is its owner's."""
    rows = (*choice.ranked, *choice.others)

    def one(row: Row) -> dict[str, Any]:
        return {"id": row.id, "name": names.get(row.id, row.id),
                "reasons": [{"code": r.code, "group": scheduler.REASONS[r.code], "detail": r.detail} for r in row.reasons],
                "warnings": [{"code": w.code, "detail": w.detail} for w in row.warnings],
                "until": row.until, "quota_left": row.quota_left, "context_pct": row.context_pct, "open_goals": row.open_goals, "automatic": row.automatic,
                "shares_account_with": sorted(other.id for other in rows if other.account == row.account and other.id != row.id)}
    return {**asked, "ranked": [one(row) for row in choice.ranked], "others": [one(row) for row in choice.others],
            "unsure": [row.id for row in choice.unsure], "notes": list(notes)}


def add_parser(sub: Any, add_session_flag: Any, func: Any) -> None:
    """The `collab who-can` parser; cli.py calls this with its own helpers."""
    w = sub.add_parser("who-can", help="who could take work that needs a skill, best first, and why each"
                                       " other participant cannot; assigns nothing")
    w.add_argument("skill", metavar="SKILL", help="the skill's name, as `collab skills peers` lists it")
    w.add_argument("--repo", metavar="NAME", help="the repository: `.` for this one, or a directory's name. This one is compared by its"
                   " remotes, and rules out who works in another; a mere name rules nobody out")
    w.add_argument("--json", action="store_true", help="everybody, with each reason's code and detail")
    add_session_flag(w)
    w.set_defaults(func=func)


def run(args: Any, profile: Any) -> int:
    from ..cli import _client, fail
    from ..protocol import scrub
    from ..runtime_settings import get
    from .hub_client import HubError
    skill, repo = args.skill.strip(), (getattr(args, "repo", None) or "").strip()
    if not skill:
        fail("name the skill the work needs, as `collab skills peers` lists it")
        return 2
    try:
        from ..peers import machine_id
        machine = machine_id()
    except (OSError, ValueError):
        machine = ""                        # then nobody is taken for local, and the order says so
    repo, repo_keys = this_repository(profile, repo)
    reserve, now = float(get("delegation_reserve_pct")), time.time()
    try:
        with _client(profile) as hub:
            choice, names, notes = ask(hub, skill=skill, repo=repo, repo_keys=repo_keys, machine=machine, reserve_pct=reserve, now=now, profile=profile)
    except HubError as exc:
        fail(f"no answer from the hub, so nobody can be judged: {scrub(str(exc))[:200]}")
        return 1
    if getattr(args, "json", False):
        print(json.dumps(document(choice, names, notes, skill=skill, repo=repo, cost_pct=COST_PCT, reserve_pct=reserve)))
    else:
        print("\n".join(lines(choice, names, notes, skill=skill, repo=repo, reserve_pct=reserve, now=now)))
    return 0
