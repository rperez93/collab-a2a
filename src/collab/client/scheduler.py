"""Who can take this work, and why each other participant cannot (R3.11).

`choose(need, people, policy, now)` answers for EVERY participant: `ranked`, those
who can, best first, and `others` with all their reasons, not the first one
found, each with the figure or the age behind it. A person deciding by hand
needs to see that the one free agent was passed over for a reading 41 minutes
old, and a silent choice would not say so.

PURE. No clock, no disk, no network, no settings and no model: the caller reads
the roster, the capability cache, the skill lists and the hub's `GET /goals`,
and hands over what they said. The same inputs give the same answer in the same
order on every machine.

THREE GROUPS OF REASONS, and any one of them keeps a participant out:

* `cannot` – something known rules it out;
* `not_known` – something needed was never said;
* `withheld` – it was said once and is too old now, or is kept private.

The last two are NEVER TAKEN FOR ROOM: a reading that does not exist is not
capacity. With nobody ranked, what to do – ask a human, or send with a small
budget – is the caller's policy, not a guess made here. `Choice.unsure` names
those kept out by NOTHING BUT a missing or old figure of quota or context, best
first, for a caller whose policy says to go on without one: agents that have just
started, and idle ones, whose reading is old because nothing uses their quota.

WARNINGS keep nobody out and rank below everybody with none: whose account is not
said, and which repository, where only a directory's name is known. As reasons
they would have left out every agent whose owner set no label and whose folder
has no remote, and the scheduler chosen nobody.

WHOSE WORD COUNTS FOR WHOM. A member's label, its machine id and its figures are its own word, and speak for somebody
else ONLY WITHIN ONE PARTY, which the hub knows by who brought in whom, or among the agents proved to be this machine's
own. One guest that named another's account and said that it was spent took that other out, and two of them left only a
third to be chosen (review R23-1). So one label at two parties is two allowances: TWO MACHINES OF ONE PERSON, whose
agents joined by themselves, are counted as two, and `who-can` says that they name the same one.

A SHARED ACCOUNT IS COUNTED ONCE. Two agents on one subscription each report the
whole remainder, and handed work on the strength of it both spend the same one.
So people are grouped by account, the group's freshest reading of each quota
window is taken, and `capacity.estimate_capacity` is asked once, with the
group's open goals as its active children: it keeps a full budget back for each,
and the next assignment must fit beside them (`_accounts` says who is taken to
share).

WHAT IT CANNOT SEE. A goal this reader may not read counts for nothing here, so
`busy` can miss one and a shared account can have less room than it says. A
quota its owner withholds looks the same as one never read: both are
`quota_unknown`. Nothing is reserved either: two askers at one moment can choose
the same participant, and the receiving daemon has to check again.

A KNOWN LIMIT. An agent that is idle, with an account to itself, is out after
QUOTA_SECONDS as `quota_stale`, unless something reads its quota again: its own
work is what usually does (measured, eight daemons, 2026-12-21;
docs/skills-and-capacity.md).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from ..capacity import estimate_capacity
from ..rendezvous import lowest_by_party

CANNOT, NOT_KNOWN, WITHHELD = "cannot", "not_known", "withheld"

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

#: Every reason there is, with its group. CLOSED: a reader maps each to words of
#: its own, and one it does not know would be shown as nothing.
REASONS: dict[str, str] = {
    "absent": CANNOT, "not_in_room": CANNOT, "not_allowed": CANNOT,
    "no_skill": CANNOT, "skill_withdrawn": CANNOT, "no_thread": CANNOT, "other_repo": CANNOT,
    "busy": CANNOT, "context_full": CANNOT, "quota_exhausted": CANNOT, "account_committed": CANNOT,
    "presence_unknown": NOT_KNOWN, "not_heard_from": NOT_KNOWN, "skills_unknown": NOT_KNOWN, "thread_unknown": NOT_KNOWN,
    "context_unknown": NOT_KNOWN, "quota_unknown": NOT_KNOWN,
    "skills_private": WITHHELD, "skills_stale": WITHHELD, "context_stale": WITHHELD, "quota_stale": WITHHELD,
}

#: Reasons that say only that a figure is missing or old (`Choice.unsure`).
UNSURE = frozenset({"quota_unknown", "quota_stale", "context_unknown", "context_stale"})

#: What a ranked participant may carry, with what is said of it. Closed too.
WARNINGS: dict[str, str] = {
    "account_unknown": "account not said: its quota may be shared",
    "repo_unverified": "the repository is matched by its directory's name alone",
    "repo_unknown": "no repository known to be this one",
}


@dataclass(frozen=True)
class Need:
    """What the work asks for. `key` is the goal's or task's id: it decides between
    equals, so it is not always the same participant who gets the work."""

    key: str
    cost_pct: float                 # percentage points of each quota window it may use
    skill: str = ""
    repo_keys: tuple[str, ...] = () # which repository, one for each of its remotes (`repo_access`)
    repo_name: str = ""             # its directory's name: what people call it, never proof
    needs_thread: bool = False
    machine: str = ""               # where the asker is, for «local first»


@dataclass(frozen=True)
class Candidate:
    """One participant as the caller read it. None, or an empty string, is «not said»."""

    id: str
    present: bool | None = None
    unheard: str = ""               # «not heard from for 75 s» (`unheard`), "" for one that was: passed over for new work
    machine: str = ""
    cli: str = ""
    in_room: bool = True
    skills_state: str = "unknown"   # the hub's word: shared, stale, private, withdrawn, unknown
    skills: tuple[str, ...] = ()
    repo_keys: tuple[str, ...] = ()
    repo_name: str = ""
    thread: bool | None = None      # has a bound thread; None when the reader may not be told
    open_goals: int = 0
    context_pct: float | None = None
    context_at: float | None = None
    #: window -> {"used_pct", "observed_at", "resets_at"}, times in epoch seconds.
    quotas: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    account: str = ""               # the label its owner sets (`capabilities.account`)
    quota_scope: str = "unknown"    # shared_account, independent or unknown
    automatic: bool = True          # False: its machine's owner wants nothing given to it by a daemon's choice
    party: str = ""                 # whose agents it is one of (`parties`); "" is its own
    #: PROVED to be one of this very machine's user, by its files here (`who_can.on_this_machine`), and never by the
    #: machine id it reports: any member can report ours.
    ours: bool = False


@dataclass(frozen=True)
class Policy:
    reserve_pct: float = 20.0       # the default of `delegation_reserve_pct`
    context_limit: float = CONTEXT_LIMIT
    quota_seconds: float = QUOTA_SECONDS
    context_seconds: float = CONTEXT_SECONDS
    targets: frozenset[str] | None = None   # who may be given work; None is everybody
    #: Open goals one participant may hold: the hub's `concurrent_goals_per_agent`, which holds back what
    #: is past it. With fewer it is not «busy», and comes after everybody who has fewer still.
    goals: int = 3


@dataclass(frozen=True)
class Reason:
    code: str                       # one of REASONS, or of WARNINGS
    detail: str = ""


@dataclass(frozen=True)
class Row:
    id: str
    reasons: tuple[Reason, ...] = ()    # why it cannot; empty in `ranked`
    warnings: tuple[Reason, ...] = ()
    until: float | None = None      # with `quota_exhausted`: when it returns, if every short window says
    quota_left: float | None = None  # points left in its tightest window, after the reserve and what is committed
    context_pct: float | None = None
    account: tuple[str, ...] = ()   # its group: rows with the same one share an allowance
    open_goals: int = 0
    #: As its candidate says. SAID, AND NO REASON HERE: a person may give it work all the same, and whoever
    #: chooses for a daemon keeps it out (`Policy.targets`).
    automatic: bool = True


@dataclass(frozen=True)
class Choice:
    ranked: tuple[Row, ...] = ()    # who can, best first
    others: tuple[Row, ...] = ()    # everybody else
    unsure: tuple[Row, ...] = ()    # those of `others` kept out by a missing or old figure alone, best first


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


def _whose(person: Candidate) -> str:
    """Whose word this one's figures are: this machine's user's, or its party's."""
    return "\0here" if person.ours else person.party or person.id


def named_alike(people: Iterable[Candidate]) -> list[tuple[str, ...]]:
    """Members of different parties that give one name to their account: the ids, for a person to look at. Not a
    warning, which would rank them lower: whoever copied a label would have pushed its owner down."""
    same: dict[tuple[str, str], list[Candidate]] = {}
    for person in {p.id: p for p in people if p.id}.values():
        if person.account and person.cli:
            same.setdefault((person.account, person.cli), []).append(person)
    return sorted(tuple(sorted(p.id for p in some)) for some in same.values() if len({_whose(p) for p in some}) > 1)


def _accounts(people: Iterable[Candidate]) -> dict[str, tuple[tuple[str, ...], bool]]:
    """participant -> (its account, whether it was SAID). Who has the same one shares it, and only
    within one party or among this machine's own (`_whose`): what follows is asked inside each of those.

    * A LABEL its owner set, with the CLI: one label may name a person's
      subscriptions to several providers, and those are several allowances.
    * `independent`: an account of its own, by its own report.
    * No label, and others with the same CLI on the same machine: ONE account. Two
      agents one person runs side by side are usually signed in once, and taking
      them for two hands the same remainder out twice. Beside a labelled one,
      that label is theirs.
    * Anybody else, two different labels beside it included: judged on its own
      reading alone.

    SAID only by the first two. Being counted with a neighbour is this rule's
    guess, and each still carries the warning: ranked above somebody who named
    its account, a pair would be rewarded for saying nothing.
    """
    people = list(people)
    beside: dict[tuple[str, str, str], list[Candidate]] = {}
    for person in people:
        if person.machine and person.cli and (person.account or person.quota_scope != "independent"):
            beside.setdefault((_whose(person), person.machine, person.cli), []).append(person)
    out: dict[str, tuple[tuple[str, ...], bool]] = {}
    for person in people:
        whose = _whose(person)
        near = beside.get((whose, person.machine, person.cli), [])
        labels = {other.account for other in near if other.account}
        if person.account:
            out[person.id] = ("label", whose, person.account, person.cli), True
        elif person.quota_scope == "independent":
            out[person.id] = ("own", person.id), True
        elif len(near) < 2 or len(labels) > 1:
            out[person.id] = ("own", person.id), False
        elif labels:
            out[person.id] = ("label", whose, next(iter(labels)), person.cli), False
        else:
            out[person.id] = ("machine", whose, person.machine, person.cli), False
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
        # WHEN IT RETURNS is said only if that is all it waits for.
        known = all(at is not None for at in resets) and not old and not missing
        return [Reason("quota_exhausted", detail)], max(resets) if known else None, min(fresh.values())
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
    """`other_repo`, by the keys of both alone, or the warning `repo_unverified` or `repo_unknown`."""
    if not need.repo_keys and not need.repo_name:
        return None
    if need.repo_keys and person.repo_keys:
        # ONE REMOTE IN COMMON is enough: a fork's own is another.
        return None if set(need.repo_keys) & set(person.repo_keys) else Reason("other_repo", "no remote of its repository is one of this one's")
    # BY THE DIRECTORY'S NAME where one side has no key, and a name rules nobody
    # out: a clone or a worktree is called what its owner called it.
    if not person.repo_name:
        return Reason("repo_unknown", "it reports no repository")
    if person.repo_name != need.repo_name:
        return Reason("repo_unknown", f"it reports a directory named {person.repo_name}")
    return Reason("repo_unverified", WARNINGS["repo_unverified"])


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
        Reason("not_heard_from", person.unheard) if person.unheard and person.present else None,
        None if person.in_room else Reason("not_in_room"),
        None if policy.targets is None or person.id in policy.targets else Reason("not_allowed"),
        _skill(person, need),
        _repo(person, need),
        None if person.thread or not need.needs_thread else
        Reason("no_thread" if person.thread is False else "thread_unknown"),
        Reason("busy", f"{person.open_goals} open goal{'' if person.open_goals == 1 else 's'}")
        if person.open_goals >= max(policy.goals, 1) else None,
        _context(person, policy, now),
    ]
    return [reason for reason in found if reason is not None]


def _ranked(rows: list[Row], need: Need, machines: Mapping[str, str], parties: Mapping[str, str]) -> list[Row]:
    """Nothing to warn about, then fewest open goals, then local, then most quota left, then lowest context; between equals the one
    rendezvous hash everybody computes alike, so two askers never both prefer
    a different one."""
    def weight(row: Row) -> tuple:
        local = bool(need.machine) and machines[row.id] == need.machine
        return (bool(row.warnings), row.open_goals, not local, -round(row.quota_left or 0.0, 6), row.context_pct or 0.0)
    left, out, had = sorted(rows, key=weight), [], {}
    while left:
        equals = [row.id for row in left if weight(row) == weight(left[0])]
        # A PARTY'S SECOND COMES AFTER EVERYBODY'S FIRST (review R14-1): sixteen agents
        # of one machine were the first sixteen, or most of them, for whoever chooses.
        fewest = min(had.get(parties[one], 0) for one in equals)
        first = lowest_by_party([one for one in equals if had.get(parties[one], 0) == fewest], parties.__getitem__, need.key)
        had[parties[first]] = had.get(parties[first], 0) + 1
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
    accounts = _accounts(roster.values())
    groups: dict[tuple[str, ...], list[Candidate]] = {}
    for pid, (account, _known) in accounts.items():
        groups.setdefault(account, []).append(roster[pid])
    judged = {account: _quota(_windows(group, now), sum(max(p.open_goals, 0) for p in group), need, policy, now)
              for account, group in groups.items()}
    ranked, others = [], []
    for pid, person in roster.items():
        account, known = accounts[pid]
        short, until, left = judged[account]
        said = [*_others(person, need, policy, now), *short]
        if not known:
            said.append(Reason("account_unknown", WARNINGS["account_unknown"]))
        reasons = tuple(reason for reason in said if reason.code in REASONS)
        warnings = tuple(reason for reason in said if reason.code in WARNINGS)
        row = Row(pid, reasons, warnings, until, left, _percent(person.context_pct), account, max(person.open_goals, 0), person.automatic)
        (others if reasons else ranked).append(row)
    # Those nothing known rules out come first: a fresh reading may bring them back.
    others.sort(key=lambda row: (any(REASONS[reason.code] == CANNOT for reason in row.reasons), row.id))
    machines = {p.id: p.machine for p in roster.values()}
    parties = {p.id: p.party or p.id for p in roster.values()}
    unsure = [row for row in others if all(reason.code in UNSURE for reason in row.reasons)]
    return Choice(tuple(_ranked(ranked, need, machines, parties)), tuple(others),
                  tuple(_ranked(unsure, need, machines, parties)))


__all__ = ["CANNOT", "CONTEXT_LIMIT", "CONTEXT_SECONDS", "Candidate", "Choice", "NOT_KNOWN", "Need", "Policy",
           "QUOTA_SECONDS", "REASONS", "Reason", "Row", "UNSURE", "WARNINGS", "named_alike", "WITHHELD", "choose"]
