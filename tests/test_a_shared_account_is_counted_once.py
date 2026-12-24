"""R3.11: who can take the work, with an allowance shared by several agents counted once.

The faults: two agents on one subscription each handed work on the strength of
the whole remainder; a missing or old reading taken for room; somebody passed
over with no word of why; two askers with the same facts choosing differently.
Readings here are made up: the function is pure and wired to nothing yet.
"""
from __future__ import annotations

import ast
import itertools
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from collab import capacity, stats
from collab.client import scheduler as S
from collab.client.scheduler import Candidate, Need, Policy, choose

NOW = 1_800_000_000.0
HERE, THERE = "m_here", "m_there"
NEED = Need(key="g_1", cost_pct=10, machine=HERE)


def _window(used, age=60, resets=NOW + 3600):
    return {"used_pct": used, "observed_at": None if age is None else NOW - age, "resets_at": resets}


def _agent(pid, used=30, **changes):
    """One that can, with nothing to warn about: present, idle, 30% of its own account used a minute ago. ONE OF THIS
    MACHINE'S OWN, like all of them unless a test says otherwise: only then does the word of one count for another."""
    facts = dict(id=pid, present=True, machine=f"m_{pid}", cli="codex", context_pct=20, context_at=NOW - 60,
                 quotas={"five_hour": _window(used)}, account=f"a_{pid}", ours=True)
    return Candidate(**{**facts, **changes})


def _row(choice, pid):
    return next(row for row in (*choice.ranked, *choice.others) if row.id == pid)


def _ids(choice):
    return [row.id for row in choice.ranked]


def _warned(choice, pid):
    return [warning.code for warning in _row(choice, pid).warnings]


def _codes(choice, pid):
    return [reason.code for reason in _row(choice, pid).reasons]


# --- one allowance, counted once --------------------------------------------------------------

def test_two_agents_on_one_account_are_not_both_given_its_last_room():
    """65% used, 20 kept in reserve: 15 points, room for one piece of work of 10. Once ann holds
    one, bob, idle and reading the same 65%, has none; on an account of his own he has."""
    ann, bob = (_agent(n, 65, account="work") for n in ("ann", "bob"))
    first = choose(NEED, [ann, bob], Policy(), NOW)
    assert sorted(_ids(first)) == ["ann", "bob"] and first.others == ()
    after = choose(NEED, [replace(ann, open_goals=1), bob], Policy(), NOW)
    assert after.ranked == () and _codes(after, "bob") == ["account_committed"], after
    assert "1 open goal on this account already holds what is left" in _row(after, "bob").reasons[0].detail
    assert _row(after, "ann").account == _row(after, "bob").account
    apart = choose(NEED, [replace(ann, open_goals=1), replace(bob, account="home")], Policy(), NOW)
    assert _ids(apart) == ["bob"]


def test_the_groups_freshest_reading_speaks_for_all_of_it():
    """bob's own reading says 10% used, twenty minutes ago; ann has since taken it to 95%."""
    bob = _agent("bob", account="work", quotas={"five_hour": _window(10, age=1200)})
    ann = _agent("ann", account="work", quotas={"five_hour": _window(95, age=30)})
    together = choose(NEED, [ann, bob], Policy(), NOW)
    assert _codes(together, "bob") == ["quota_exhausted"] and together.ranked == ()
    # …and it helps as readily as it hurts: alone his reading is too old to go by.
    assert _codes(choose(NEED, [bob], Policy(), NOW), "bob") == ["quota_stale"]
    ann = replace(ann, quotas={"five_hour": _window(15, age=30)})
    assert "bob" in _ids(choose(NEED, [ann, bob], Policy(), NOW))


def test_of_two_readings_at_the_same_moment_the_fuller_one_counts():
    for used in ((30, 95), (95, 30)):
        pair = [_agent(n, u, account="work") for n, u in zip(("ann", "bob"), used)]
        assert choose(NEED, pair, Policy(), NOW).ranked == ()


@pytest.mark.parametrize("bob, shared", [
    (dict(machine="m_ann"), True),                                      # nothing said: one CLI, one machine
    (dict(machine="m_ann", quota_scope="shared_account"), True),
    (dict(machine="m_ann", quota_scope="independent"), False),          # its own, by its own report
    (dict(machine="m_ann", cli="claude"), False),                       # another provider
    (dict(machine=THERE), False),
    (dict(machine=THERE, account="work"), True),                        # the label crosses machines
    (dict(machine=THERE, account="work", cli="claude"), False),         # and not providers
], ids=["same CLI and machine", "said to share", "independent", "another CLI", "another machine",
        "same label elsewhere", "same label, another CLI"])
def test_who_is_taken_to_share(bob, shared):
    ann = _agent("ann", 65, open_goals=1, account="work" if "account" in bob else "")
    found = _row(choose(NEED, [ann, _agent("bob", 65, **{"account": "", **bob})], Policy(), NOW), "bob")
    assert [r.code for r in found.reasons] == (["account_committed"] if shared else []), found


def test_an_agent_whose_account_is_not_said_can_be_chosen_but_after_those_whose_is():
    """As a reason it left out every remote agent, and nobody was ever chosen. Judged on its own
    reading alone, it is ranked below even a remote one with less room, and says why."""
    quiet = _agent("quiet", 5, machine=HERE, account="")
    found = choose(NEED, [quiet, _agent("known", 60, machine=THERE)], Policy(), NOW)
    assert _ids(found) == ["known", "quiet"] and _warned(found, "known") == []
    assert [(w.code, w.detail) for w in _row(found, "quiet").warnings] == [
        ("account_unknown", "account not said: its quota may be shared")]
    # Two of them side by side are counted as one account, and neither has named it: ranked
    # above somebody who did, they would be rewarded for saying nothing.
    pair = choose(NEED, [quiet, replace(quiet, id="other"), _agent("known", 60, machine=THERE)], Policy(), NOW)
    assert _ids(pair)[0] == "known" and _warned(pair, "quiet") == _warned(pair, "other") == ["account_unknown"]
    assert _row(pair, "quiet").account == _row(pair, "other").account
    assert _warned(choose(NEED, [replace(quiet, quota_scope="independent")], Policy(), NOW), "quiet") == []
    for missing in ("machine", "cli"):              # nobody can be shown to share with these
        two = [replace(quiet, **{missing: ""}), replace(quiet, id="other", **{missing: ""})]
        assert _warned(choose(NEED, two, Policy(), NOW), "quiet") == ["account_unknown"], missing


def test_an_unlabelled_agent_takes_the_one_label_beside_it_and_none_of_two():
    ann, cal = (_agent(n, 65, machine=HERE, account=a, open_goals=1) for n, a in (("ann", "work"), ("cal", "home")))
    bob = _agent("bob", 65, machine=HERE, account="")
    joined = choose(NEED, [ann, bob], Policy(), NOW)
    assert _codes(joined, "bob") == ["account_committed"] and _warned(joined, "bob") == ["account_unknown"]
    unsure = choose(NEED, [ann, cal, bob], Policy(), NOW)
    assert _ids(unsure) == ["bob"] and _warned(unsure, "bob") == ["account_unknown"]


# --- a missing or an old reading changes the answer, and says so ------------------------------

@pytest.mark.parametrize("changes, code, words", [
    (dict(quotas={}), "quota_unknown", "no quota reading"),
    (dict(quotas={"five_hour": _window(None)}), "quota_unknown", "five_hour"),
    (dict(quotas={"five_hour": _window(10, age=None)}), "quota_unknown", "five_hour"),
    (dict(quotas={"five_hour": _window(10, age=-3600)}), "quota_unknown", "five_hour"),     # an hour ahead
    (dict(quotas={"five_hour": _window(10, age=41 * 60)}), "quota_stale", "read 41 min ago"),
    (dict(quotas={"five_hour": _window(10, resets=NOW - 1)}), "quota_stale", "has reset since"),
    (dict(quotas={"five_hour": _window(10), "weekly": _window(10, age=3600)}), "quota_stale", "weekly read 60 min"),
    (dict(context_pct=None), "context_unknown", "no context reading"),
    (dict(context_at=None), "context_unknown", "nobody knows when"),
    (dict(context_at=NOW - 3600), "context_stale", "read 60 min ago"),
    (dict(present=None), "presence_unknown", ""),
], ids=lambda value: value if isinstance(value, str) else "")
def test_a_reading_that_is_missing_or_old_is_an_answer_of_its_own_and_never_room(changes, code, words):
    fine = _agent("ann")
    assert _ids(choose(NEED, [fine], Policy(), NOW)) == ["ann"]
    found = choose(NEED, [replace(fine, **changes)], Policy(), NOW)
    assert found.ranked == () and S.REASONS[code] in (S.NOT_KNOWN, S.WITHHELD), found
    assert _codes(found, "ann") == [code] and words in _row(found, "ann").reasons[0].detail, found


def test_the_ages_accepted_are_ten_minutes_for_a_quota_and_the_rosters_old_for_a_context():
    assert 120 < S.QUOTA_SECONDS == 600 < stats.STATS_STALE_AFTER == S.CONTEXT_SECONDS
    assert S.SKEW_SECONDS == stats.CLOCK_SKEW and S.CONTEXT_LIMIT == 90
    for age, can in ((600, True), (601, False), (-5, True), (-6, False)):       # two clocks
        person = _agent("ann", quotas={"five_hour": _window(10, age=age)})
        assert bool(choose(NEED, [person], Policy(), NOW).ranked) is can, age


@pytest.mark.parametrize("changes, code", [
    (dict(skills_state="shared", skills=("lint",)), "no_skill"), (dict(skills_state="withdrawn"), "skill_withdrawn"),
    (dict(skills_state="private"), "skills_private"), (dict(skills_state="stale", skills=("review",)), "skills_stale"),
    (dict(), "skills_unknown"), (dict(skills_state="a word from a newer hub"), "skills_unknown")])
def test_a_skill_withheld_old_or_absent_are_four_different_answers(changes, code):
    found = choose(replace(NEED, skill="review"), [_agent("ann", **changes)], Policy(), NOW)
    assert _codes(found, "ann") == [code] and found.ranked == ()
    has = _agent("ann", skills_state="shared", skills=("review",))
    assert _ids(choose(replace(NEED, skill="review"), [has], Policy(), NOW)) == ["ann"]


def test_a_directory_name_matches_a_repository_with_a_warning_and_a_key_without():
    need = replace(NEED, repo_name="billing")
    # Another name rules nobody out: a worktree of the same repository has one.
    other = choose(need, [_agent("ann", repo_name="billing-wt2")], Policy(), NOW)
    assert _ids(other) == ["ann"] and _warned(other, "ann") == ["repo_unknown"]
    assert "billing-wt2" in _row(other, "ann").warnings[0].detail
    assert _warned(choose(need, [_agent("ann")], Policy(), NOW), "ann") == ["repo_unknown"]
    keyed = replace(need, repo_keys=("k1",))
    pair = [_agent("ann", 5, machine=HERE, repo_name="billing"), _agent("bob", 60, repo_keys=("k1",), repo_name="elsewhere")]
    found = choose(keyed, pair, Policy(), NOW)
    assert _ids(found) == ["bob", "ann"] and _warned(found, "ann") == ["repo_unverified"] and _warned(found, "bob") == []
    assert _codes(choose(keyed, [_agent("ann", repo_keys=("k2",), repo_name="billing")], Policy(), NOW), "ann") == ["other_repo"]


# --- what rules somebody out, and when it ends ------------------------------------------------

def test_everybody_has_one_row_with_every_reason_that_applies():
    worst = _agent("cal", 100, present=False, in_room=False, thread=False, open_goals=3, context_pct=94,
                   skills_state="private", repo_name="x", account="")
    need = replace(NEED, skill="review", repo_name="billing", needs_thread=True)
    found = choose(need, [_agent("ann"), worst], Policy(targets=frozenset({"ann"})), NOW)
    assert found.ranked == () and [row.id for row in found.others] == ["ann", "cal"], "ann: nothing KNOWN rules it out"
    assert _codes(found, "ann") == ["skills_unknown", "thread_unknown"]
    assert _codes(found, "cal") == ["absent", "not_in_room", "not_allowed", "skills_private", "no_thread",
                                    "busy", "context_full", "quota_exhausted"]
    assert _warned(found, "cal") == ["repo_unknown", "account_unknown"]
    details = " ".join(r.detail for r in _row(found, "cal").reasons)
    assert "3 open goals" in details and "94% used; suggest a handoff" in details


def test_a_spent_quota_says_when_it_returns_only_if_that_is_known():
    spent = {"five_hour": _window(100, resets=NOW + 360), "weekly": _window(85, resets=NOW + 9000)}
    row = _row(choose(NEED, [_agent("ann", quotas=spent)], Policy(), NOW), "ann")
    assert ([r.code for r in row.reasons], row.until) == (["quota_exhausted"], NOW + 9000), "the later of the two"
    spent["weekly"]["resets_at"] = None
    row = _row(choose(NEED, [_agent("ann", quotas=spent)], Policy(), NOW), "ann")
    assert ([r.code for r in row.reasons], row.until) == (["quota_exhausted"], None)
    # A fresh window that is full settles it, whatever could not be read beside it.
    spent = {"five_hour": _window(100), "weekly": _window(5, age=7200)}
    row = _row(choose(NEED, [_agent("ann", quotas=spent)], Policy(), NOW), "ann")
    assert ([r.code for r in row.reasons], row.until) == (["quota_exhausted"], None)


def test_a_context_that_was_full_is_full_however_old_the_reading():
    found = choose(NEED, [_agent("ann", context_pct=90, context_at=NOW - 7200)], Policy(), NOW)
    assert _codes(found, "ann") == ["context_full"]


# --- the order, and that everybody finds the same -----------------------------------------------

def test_local_then_most_quota_then_lowest_context():
    people = [_agent("far_free", 5, machine=THERE), _agent("near_used", 50, machine=HERE),
              _agent("near_free_full", 20, machine=HERE, cli="claude", context_pct=60),
              _agent("near_free", 20, machine=HERE, cli="agy", context_pct=10)]
    found = choose(NEED, people, Policy(), NOW)
    assert _ids(found) == ["near_free", "near_free_full", "near_used", "far_free"]


def test_between_equals_the_work_decides_and_the_order_people_are_given_in_does_not():
    people = [_agent(n) for n in ("ann", "bob", "cal", "dan")]
    for goal in ("g_1", "g_2"):
        need = replace(NEED, key=goal)
        assert len({choose(need, order, Policy(), NOW) for order in itertools.permutations(people)}) == 1
    given = {choose(replace(NEED, key=f"g_{n}"), people, Policy(), NOW).ranked[0].id for n in range(60)}
    assert given == {"ann", "bob", "cal", "dan"}, "one of them always wins, whatever the work"


@pytest.mark.parametrize("junk", [float("nan"), float("inf"), 10 ** 400, -5, 250, "40", True, [], None])
def test_what_a_peer_reports_is_never_room_by_being_nonsense(junk):
    for changes in (dict(quotas={"five_hour": {**_window(10), "used_pct": junk}}), dict(context_pct=junk),
                    dict(quotas={"five_hour": {**_window(10), "observed_at": junk}}), dict(context_at=junk)):
        found = choose(NEED, [_agent("ann", **changes)], Policy(), NOW)
        assert found.ranked == (), (junk, changes)
    assert choose(NEED, [_agent("ann", quotas={"five_hour": junk})], Policy(), NOW).ranked == ()


def test_a_cost_nothing_can_be_measured_by_is_refused_and_nobody_is_an_answer():
    for cost in (0, -1, 101, float("nan"), None):
        with pytest.raises(ValueError):
            choose(replace(NEED, cost_pct=cost), [_agent("ann")], Policy(), NOW)
    assert choose(NEED, [], Policy(), NOW) == S.Choice((), ())


# --- pure -------------------------------------------------------------------------------------

def test_it_has_no_path_to_a_model_a_process_or_the_network():
    forbidden = {"reasoner", "subprocess", "socket", "httpx", "urllib", "asyncio", "worker_runtime", "hub_client",
                 "light_http", "requests", "os", "time", "sqlite3", "pathlib", "threading"}
    package = Path(S.__file__).parent.parent
    for path, also in ((package / "client" / "scheduler.py", set()), (package / "rendezvous.py", set()),
                       (package / "capacity.py", {"time"})):        # its own default for `now`, given here
        imported = set()
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                imported |= {(node.module or "").split(".")[-1]} | {alias.name for alias in node.names}
        assert not imported & (forbidden - also), (path.name, sorted(imported & forbidden))


def test_choosing_opens_no_file_and_reads_no_setting(monkeypatch):
    """By execution: the interpreter's own audit events while it chooses. `estimate_capacity`
    takes from this machine's settings whatever it is not given."""
    from collab import runtime_settings
    monkeypatch.setattr(runtime_settings, "get", lambda name: pytest.fail(f"read the setting {name}"))
    choose(NEED, [_agent("ann"), _agent("bob", 95)], Policy(), NOW)
    code = ("import sys; sys.path.insert(0, sys.argv[1])\n"
            "import test_a_shared_account_is_counted_once as t\n"
            "people = [t._agent('ann', account='a'), t._agent('bob', 95), t._agent('cal', quotas={})]\n"
            "t.choose(t.NEED, people, t.Policy(), t.NOW)\n"             # the lazy imports, once
            "seen = []\nsys.addaudithook(lambda name, args: seen.append(name))\n"
            "t.choose(t.NEED, people, t.Policy(), t.NOW)\n"
            "print(sorted({n for n in seen if n.split('.')[0] in ('open', 'socket', 'subprocess', 'os', 'sqlite3')}))\n")
    done = subprocess.run([sys.executable, "-c", code, str(Path(__file__).parent)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and done.stdout.strip() == "[]", done.stdout + done.stderr


def test_the_reasons_and_the_warnings_are_closed_and_every_one_is_given_somewhere():
    source = Path(S.__file__).read_text()
    for code in (*S.REASONS, *S.WARNINGS):
        assert source.count(f'"{code}"') >= 2, f"{code} is listed and never given"
    assert set(S.REASONS.values()) == {S.CANNOT, S.NOT_KNOWN, S.WITHHELD} and not set(S.REASONS) & set(S.WARNINGS)
    assert capacity.estimate_capacity is S.estimate_capacity


def test_who_is_out_only_for_a_missing_or_old_figure_is_named_apart_and_never_called_free():
    """An agent just started, or idle for ten minutes, had «cannot» beside it like one with nothing left."""
    old = {"five_hour": _window(20, age=3600)}
    people = [_agent("fresh", quotas={}), _agent("idle", quotas=old, context_at=NOW - 7200), _agent("spent", 100),
              _agent("gone", quotas={}, present=False), _agent("full", quotas={}, open_goals=3),
              _agent("one", quotas=old, open_goals=1)]
    found = choose(NEED, people, Policy(), NOW)
    assert found.ranked == () and [row.id for row in found.unsure][-1] == "one"
    assert {row.id for row in found.unsure} == {"fresh", "idle", "one"} <= {row.id for row in found.others}
    known = choose(NEED, [*people, _agent("read", 30)], Policy(), NOW)
    assert _ids(known) == ["read"], "a figure that is not there was ranked beside one that is"


def test_with_fewer_goals_first_and_at_the_policys_number_not_at_all():
    two, none = _agent("two", 5, machine=HERE, open_goals=2), _agent("none", 60)
    need = replace(NEED, machine=HERE)
    assert _ids(choose(need, [two, none], Policy(), NOW)) == ["none", "two"], "the nearer one, though it has two already"
    assert _codes(choose(need, [two, none], Policy(goals=2), NOW), "two") == ["busy"]


# --- whose word a reading is ------------------------------------------------------------------

def _member(pid, used=30, **changes):
    """Somebody else's agent, by whatever it says of itself."""
    return _agent(pid, used, **{"ours": False, **changes})


def test_a_guest_that_names_somebody_elses_account_says_nothing_about_it():
    """Said to be spent by a guest under hal's label, hal's own account counted as spent; with two such guests and a third
    that had room, only the guest's agent was left to choose (review R23-1). By the label, by the machine, and when gone."""
    hal, cal = _member("hal", 30, account="work", machine=HERE), _member("cal", 40, account="home", machine=THERE)
    honest = _ids(choose(NEED, [hal, cal], Policy(), NOW))
    assert set(honest) == {"hal", "cal"}
    spoil = [_member("g1", 100, account="work"), _member("g2", 100, account="home"), _member("eve", 5)]
    found = choose(NEED, [hal, cal, *spoil], Policy(), NOW)
    assert [pid for pid in _ids(found) if pid != "eve"] == honest and _warned(found, "hal") == [], "pushed down by a copied label"
    bare = [replace(p, account="") for p in (hal, cal)]
    for present in (True, False):
        claims = [_member("g1", 100, account="", machine=HERE, present=present), _member("g2", 100, account="", machine=THERE, present=present)]
        assert {"hal", "cal"} <= set(_ids(choose(NEED, [*bare, *claims], Policy(), NOW)))
        # NOR DOES A GOAL that a guest holds use up what is hal's.
        busy = [replace(p, quotas={"five_hour": _window(65)}) for p in bare] + [replace(c, open_goals=2) for c in claims]
        assert {"hal", "cal"} <= set(_ids(choose(NEED, busy, Policy(), NOW)))


@pytest.mark.parametrize("ann, bob, shared", [
    (dict(party="p_x"), dict(party="p_x"), True), (dict(party="ann"), dict(party="p_x"), False),
    (dict(), dict(party="ann"), True),                                  # bob was brought in by ann herself
    (dict(), dict(), False), (dict(ours=True), dict(ours=True), True), (dict(ours=True), dict(), False),
], ids=["one party", "two parties", "the one who brought it in", "two members", "both of this machine", "one of this machine"])
def test_one_label_is_one_allowance_within_a_party_or_this_machine_and_not_across(ann, bob, shared):
    pair = [_member("ann", 65, account="work", open_goals=1, **ann), _member("bob", 65, account="work", **bob)]
    assert (_codes(choose(NEED, pair, Policy(), NOW), "bob") == ["account_committed"]) == shared
    assert S.named_alike(pair) == ([] if shared else [("ann", "bob")]), "said to be counted twice"
