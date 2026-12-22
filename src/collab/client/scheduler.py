"""Who can take this work, and why each other participant cannot (R3.11).

`choose(need, people, policy, now)` answers for EVERY participant: a verdict and
all its reasons, not the first one found, each with the figure or the age behind
it. A person deciding by hand needs to see that the one free agent was passed
over for a reading 41 minutes old, and a silent choice would not say so.

PURE. No clock, no disk, no network, no settings and no model: the caller reads
the roster, the capability cache, the skill lists and the hub's `GET /goals`,
and hands over what they said. The same inputs give the same answer in the same
order on every machine.

FOUR VERDICTS, and only `can` is ever selected:

* `can` – every check passed on readings recent enough to assign by;
* `cannot` – something known rules it out;
* `unknown` – nothing rules it out, and something needed is missing, withheld or
  too old. NEVER TREATED AS ROOM: an unread quota is not an empty one. With
  nobody left the answer is nobody, and what to do then – ask a human, or send
  with a small budget – is the caller's policy, not a guess made here;
* `wait` – only its quota stands in the way, and when that returns is known.

A SHARED ACCOUNT IS COUNTED ONCE. Two agents on one subscription each report the
whole remainder, and handed work on the strength of it both spend the same one.
So people are grouped by account, the group's freshest reading of each quota
window is taken, and `capacity.estimate_capacity` is asked once, with the
group's open goals as its active children: it keeps a full budget back for each,
and the next assignment must fit beside them (`_account_key` says who is taken
to share).

WHAT IT CANNOT SEE: a goal this reader may not read counts for nothing here, so
`busy` can miss one and a shared account can have less room than it says.
Nothing is reserved either. The receiving daemon checks again before it starts.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from ..capacity import estimate_capacity
from ..rendezvous import lowest

CAN, CANNOT, UNKNOWN, WAIT = "can", "cannot", "unknown", "wait"

#: The oldest quota reading work is assigned by. Between two that exist:
#: `capacity` takes 2 minutes to spawn a child at once on this machine's own
#: figures, the roster shows a reading as old after 30. A peer's figures come
#: through its daemon and the hub, so two would refuse everybody most of the
#: time; in ten, one agent spends a few points of a five-hour window at most.
QUOTA_SECONDS = 10 * 60

#: The oldest reading of a context: the roster's own «old»
#: (`stats.STATS_STALE_AFTER`). Longer than a quota's, because nobody but the
#: agent itself moves it, and one that is idle, the one wanted here, reports
#: nothing new for as long as it is.
CONTEXT_SECONDS = 30 * 60

#: At and above this much context used, a new goal goes elsewhere and a handoff is
#: suggested instead: the plan's own example (4.6). No setting yet.
CONTEXT_LIMIT = 90.0

#: A stamp may be this far ahead of `now` and still mean «now»: the hub stamps on
#: its clock and the reader measures on its own (`stats.CLOCK_SKEW`).
SKEW_SECONDS = 5.0

#: Every reason there is, with the verdict it leads to. CLOSED: a reader maps
#: each to words of its own, and one it does not know would be shown as nothing.
REASONS: dict[str, str] = {
    "absent": CANNOT, "not_in_room": CANNOT, "not_allowed": CANNOT,
    "no_skill": CANNOT, "skill_withdrawn": CANNOT, "no_thread": CANNOT, "other_repo": CANNOT,
    "busy": CANNOT, "context_full": CANNOT, "quota_exhausted": CANNOT, "account_committed": CANNOT,
    "presence_unknown": UNKNOWN, "skills_unknown": UNKNOWN, "skills_private": UNKNOWN, "skills_stale": UNKNOWN,
    "thread_unknown": UNKNOWN, "repo_unknown": UNKNOWN, "context_unknown": UNKNOWN, "context_stale": UNKNOWN,
    "quota_unknown": UNKNOWN, "quota_stale": UNKNOWN, "account_unknown": UNKNOWN,
    "quota_returns": WAIT,
}


@dataclass(frozen=True)
class Need:
    """What the work asks for. `key` is the goal's or task's id: it decides between
    equals, so it is not always the same participant who gets the work."""

    key: str
    cost_pct: float                 # percentage points of each quota window it may use
    skill: str = ""
    repo_key: str = ""              # which repository, once participants publish one
    repo_name: str = ""             # its directory's name: what people call it, never proof
    needs_thread: bool = False
    machine: str = ""               # where the asker is, for «local first»


@dataclass(frozen=True)
class Candidate:
    """One participant as the caller read it. None, or an empty string, is «not said»."""

    id: str
    present: bool | None = None
    machine: str = ""
    cli: str = ""
    in_room: bool = True
    skills_state: str = "unknown"   # the hub's word: shared, stale, private, withdrawn, unknown
    skills: tuple[str, ...] = ()
    repo_key: str = ""
    repo_name: str = ""
    thread: bool | None = None      # has a bound thread; None when the reader may not be told
    open_goals: int = 0
    context_pct: float | None = None
    context_at: float | None = None
    #: window -> {"used_pct", "observed_at", "resets_at"}, times in epoch seconds.
    quotas: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    account: str = ""               # the label its owner sets (`capabilities.account`)
    quota_scope: str = "unknown"    # shared_account, independent or unknown


@dataclass(frozen=True)
class Policy:
    reserve_pct: float = 20.0       # the default of `delegation_reserve_pct`
    context_limit: float = CONTEXT_LIMIT
    quota_seconds: float = QUOTA_SECONDS
    context_seconds: float = CONTEXT_SECONDS
    targets: frozenset[str] | None = None   # who may be given work; None is everybody


@dataclass(frozen=True)
class Reason:
    code: str                       # one of REASONS
    detail: str = ""


@dataclass(frozen=True)
class Row:
    id: str
    verdict: str
    reasons: tuple[Reason, ...] = ()
    until: float | None = None      # with `wait`: when the quota that is short returns
    quota_left: float | None = None  # points left in its tightest window, after the reserve and what is committed
    context_pct: float | None = None
    account: tuple[str, ...] = ()   # its group: rows with the same one share an allowance


@dataclass(frozen=True)
class Choice:
    selected: str                   # "" when nobody can
    rows: tuple[Row, ...]           # everybody: those who can, best first, then the rest


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        found = float(value)
    except OverflowError:
        return None
    return found if math.isfinite(found) else None


def _percent(value: Any) -> float | None:
    found = _number(value)
    return found if found is not None and 0 <= found <= 100 else None


def _age(at: Any, now: float) -> float | None:
    """Seconds since `at`; None if it is no time, or further ahead than two clocks differ."""
    stamp = _number(at)
    if stamp is None or stamp - now > SKEW_SECONDS:
        return None
    return max(now - stamp, 0.0)


def _said(seconds: float) -> str:
    return f"{int(seconds)} s" if seconds < 90 else f"{int(seconds // 60)} min"


def _account_keys(people: Iterable[Candidate]) -> dict[str, tuple[str, ...]]:
    """Who is taken to share an allowance: participant -> its group; () when it cannot be told.

    * A LABEL its owner set, with the CLI: one label may name a person's
      subscriptions to several providers, and those are several allowances.
    * `independent`: an account of its own, by its own report.
    * Neither: ONE account per CLI and machine. Two agents one person runs side by
      side are usually signed in once, and taking them for two hands the same
      remainder out twice. An unlabelled agent beside labelled ones of the same
      CLI joins their label if there is one, and cannot be told if there are more.
    * Neither, with no machine or no CLI known: it could share with anybody.
    """
    people = list(people)
    labels: dict[tuple[str, str], set[str]] = {}
    for person in people:
        if person.account and person.machine and person.cli:
            labels.setdefault((person.machine, person.cli), set()).add(person.account)
    out: dict[str, tuple[str, ...]] = {}
    for person in people:
        place = (person.machine, person.cli)
        beside = labels.get(place, set())
        if person.account:
            out[person.id] = ("label", person.account, person.cli)
        elif person.quota_scope == "independent":
            out[person.id] = ("own", person.id)
        elif not all(place) or len(beside) > 1:
            out[person.id] = ()
        elif beside:
            out[person.id] = ("label", next(iter(beside)), person.cli)
        else:
            out[person.id] = ("machine", *place)
    return out


def _windows(group: list[Candidate], now: float) -> dict[str, dict[str, Any]]:
    """The group's freshest reading of each quota window; at the same moment, the fuller one."""
    best: dict[str, tuple[tuple[float, float], dict[str, Any]]] = {}
    for person in group:
        for name, window in person.quotas.items():
            window = window if isinstance(window, Mapping) else {}
            used, age = _percent(window.get("used_pct")), _age(window.get("observed_at"), now)
            rank = (-age if age is not None and used is not None else -math.inf, used if used is not None else -1.0)
            if str(name) not in best or rank > best[str(name)][0]:
                best[str(name)] = (rank, {"used_pct": used, "observed_at": None if age is None else now - age,
                                          "resets_at": _number(window.get("resets_at"))})
    return {name: row for name, (_, row) in best.items()}


def _quota(windows: dict[str, dict[str, Any]], committed: int, need: Need, policy: Policy,
           now: float) -> tuple[list[Reason], float | None, float | None]:
    """(reasons, when it returns, points left) of one account, for one more assignment."""
    if not windows:
        return [Reason("quota_unknown", "no quota reading")], None, None
    # EVERY ARGUMENT GIVEN: what is left out, `estimate_capacity` reads from the
    # settings of whoever runs this, and two machines would answer differently.
    found = estimate_capacity({"quotas": windows}, concurrency_limit=committed + 1, active_children=committed,
                              reserve_percent=policy.reserve_pct, task_budget_percent=need.cost_pct,
                              max_age_seconds=policy.quota_seconds, now=now)
    fresh, old, missing = {}, [], []
    for name, row in windows.items():
        age = _age(row["observed_at"], now)
        if row["used_pct"] is None or age is None:
            missing.append(name)
        elif age > policy.quota_seconds:
            old.append(f"{name} read {_said(age)} ago")
        elif row["resets_at"] is not None and row["resets_at"] <= now:
            old.append(f"{name} has reset since it was read")
        else:
            fresh[name] = max(0.0, 100 - row["used_pct"] - policy.reserve_pct)
    # FIRST WHAT A FRESH WINDOW RULES OUT, even where another could not be read:
    # work needs room in every one of them.
    short = [name for name, left in fresh.items() if left + 1e-10 < need.cost_pct]
    if short:
        detail = ", ".join(f"{name}: {fresh[name]:.0f} points left after the reserve" for name in short)
        resets = [windows[name]["resets_at"] for name in short]
        if all(at is not None for at in resets) and not old and not missing:
            return [Reason("quota_returns", detail)], max(resets), min(fresh.values())
        return [Reason("quota_exhausted", detail)], None, min(fresh.values())
    if old or missing or found["status"] == "unknown":
        reasons = [Reason("quota_stale", ", ".join(old))] if old else []
        if missing or not old:
            reasons.append(Reason("quota_unknown", ", ".join(missing) or "; ".join(found["reasons"])))
        return reasons, None, None
    left = min(fresh.values()) - committed * need.cost_pct
    if not found["maximum_additional_children"]:
        return [Reason("account_committed", f"{committed} open goal{'' if committed == 1 else 's'} on this account "
                                            f"already hold{'s' if committed == 1 else ''} what is left")], None, left
    return [], None, left


def _skill(person: Candidate, need: Need) -> Reason | None:
    if not need.skill:
        return None
    if person.skills_state == "shared":
        return None if need.skill in person.skills else Reason("no_skill", need.skill)
    code = {"withdrawn": "skill_withdrawn", "private": "skills_private", "stale": "skills_stale"}
    return Reason(code.get(person.skills_state, "skills_unknown"), need.skill)


def _repo(person: Candidate, need: Need) -> Reason | None:
    if not need.repo_key and not need.repo_name:
        return None
    if need.repo_key and person.repo_key:
        return None if need.repo_key == person.repo_key else Reason("other_repo")
    # A NAME PROVES NOTHING, equal or not: a clone or a worktree is called what its
    # owner called it. It is said, so that a person can judge by it.
    if not person.repo_name:
        return Reason("repo_unknown", "it reports no repository")
    if person.repo_name == need.repo_name:
        return Reason("repo_unknown", f"a directory of the same name, {person.repo_name}, is not proof of the same repository")
    return Reason("repo_unknown", f"it reports a directory named {person.repo_name}")


def _context(person: Candidate, policy: Policy, now: float) -> Reason | None:
    used, age = _percent(person.context_pct), _age(person.context_at, now)
    if used is None:
        return Reason("context_unknown", "no context reading")
    if age is None:
        return Reason("context_unknown", f"{used:.0f}% used, read nobody knows when")
    if used >= policy.context_limit:
        # EVEN AN OLD ONE: context does not empty by itself while nobody works.
        return Reason("context_full", f"{used:.0f}% used; suggest a handoff")
    if age > policy.context_seconds:
        return Reason("context_stale", f"read {_said(age)} ago")
    return None


def _others(person: Candidate, need: Need, policy: Policy, now: float) -> list[Reason]:
    """Everything but the quota, in the order a person would ask."""
    found = [
        None if person.present else Reason("absent" if person.present is False else "presence_unknown"),
        None if person.in_room else Reason("not_in_room"),
        None if policy.targets is None or person.id in policy.targets else Reason("not_allowed"),
        _skill(person, need),
        _repo(person, need),
        None if person.thread or not need.needs_thread else
        Reason("no_thread" if person.thread is False else "thread_unknown"),
        Reason("busy", f"{person.open_goals} open goal{'' if person.open_goals == 1 else 's'}")
        if person.open_goals > 0 else None,
        _context(person, policy, now),
    ]
    return [reason for reason in found if reason is not None]


def _verdict(reasons: Iterable[Reason]) -> str:
    said = {REASONS[reason.code] for reason in reasons}
    return next((verdict for verdict in (CANNOT, UNKNOWN, WAIT) if verdict in said), CAN)


def _ranked(rows: list[Row], need: Need, machines: Mapping[str, str]) -> list[Row]:
    """Local, then most quota left, then lowest context; between equals the one
    rendezvous hash everybody computes alike, so two askers never both prefer
    a different one."""
    def weight(row: Row) -> tuple:
        local = bool(need.machine) and machines[row.id] == need.machine
        return (not local, -round(row.quota_left or 0.0, 6), row.context_pct or 0.0)
    left, out = sorted(rows, key=weight), []
    while left:
        equals = [row.id for row in left if weight(row) == weight(left[0])]
        first = lowest(equals, need.key)
        out.append(next(row for row in left if row.id == first))
        left = [row for row in left if row.id != first]
    return out


def choose(need: Need, people: Iterable[Candidate], policy: Policy, now: float) -> Choice:
    """Who takes `need`, and a row for everybody. See the module.

    A participant given twice counts once, the later record winning, as a re-read
    roster row would. Raises ValueError for a cost no quota can be measured by."""
    if _percent(need.cost_pct) is None or need.cost_pct <= 0:
        raise ValueError("the cost must be more than 0 and at most 100 percentage points")
    roster = {person.id: person for person in people if person.id}
    accounts = _account_keys(roster.values())
    groups: dict[tuple[str, ...], list[Candidate]] = {}
    for pid, key in accounts.items():
        groups.setdefault(key or ("unknown", pid), []).append(roster[pid])
    judged = {key: _quota(_windows(group, now), sum(max(p.open_goals, 0) for p in group), need, policy, now)
              for key, group in groups.items()}
    rows = []
    for pid, person in roster.items():
        key = accounts[pid]
        reasons, until, left = judged[key or ("unknown", pid)]
        reasons = _others(person, need, policy, now) + list(reasons)
        if not key:
            reasons.append(Reason("account_unknown", "it may share its quota with somebody and does not say with whom"))
        verdict = _verdict(reasons)
        rows.append(Row(pid, verdict, tuple(reasons), until if verdict == WAIT else None, left,
                        _percent(person.context_pct), key))
    can = _ranked([row for row in rows if row.verdict == CAN], need, {p.id: p.machine for p in roster.values()})
    order = {WAIT: 0, UNKNOWN: 1, CANNOT: 2}
    rest = sorted((row for row in rows if row.verdict != CAN), key=lambda row: (order[row.verdict], row.id))
    return Choice(can[0].id if can else "", (*can, *rest))


__all__ = ["CAN", "CANNOT", "CONTEXT_LIMIT", "CONTEXT_SECONDS", "Candidate", "Choice", "Need", "Policy",
           "QUOTA_SECONDS", "REASONS", "Reason", "Row", "UNKNOWN", "WAIT", "choose"]
