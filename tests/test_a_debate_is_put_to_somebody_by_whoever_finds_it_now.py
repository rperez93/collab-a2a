"""R3.5: a debate of three went round and was put to nobody.

WHOSE IT IS TO NOTICE IS DRAWN outside the two who go back and forth most. With three going round those two change, and the finder with them. The first
finder told the hub and became the issue's handler; the one of the next minute read «not ours», and the first had it no more. SEEN in a traced run
of whole daemons: found, told, and then 21 rounds in 22 minutes with only the two others finding it. A person heard nothing either.

The draw below uses the product's own scan, its own pass and its own ladder, for each machine; the hub's half is two lines of arithmetic. The story of
three through whole daemons is in `test_a_debate_that_goes_round_is_put_to_somebody_once.py`.
"""
from __future__ import annotations

import collections
import random

import pytest

from collab.client import debate, followup, review_loop
from collab.client.followup import SETTLE, Person
from collab.client.review_loop import thread_subject
from collab.client.review_wiring import thread_label
from collab.rendezvous import lowest_by_party
from collab.review_rule import Member
from test_a_debate_that_goes_round_is_put_to_somebody_once import ladder, ops, say, table  # noqa: F401 – fixtures
from test_the_team_is_looked_after_while_no_dashboard_is_open import go
from whole_daemon import until

THREAD = "where refunds live"


@pytest.fixture
def scanned(monkeypatch):
    """Every machine reads the same thread at the same minute: read once for all of them."""
    real, kept = debate.scan, {}

    def scan(label, messages, *, now, **kw):
        key = id(messages), len(messages), now
        if key not in kept:
            kept.clear()
            kept[key] = real(label, messages, now=now, **kw)
        return kept[key]
    monkeypatch.setattr(debate, "scan", scan)


def _runs(rng, speakers, others, *, leaves=False):
    """Forty minutes of it, or until it is put to somebody: (the minute it was first found, the minute it was put or None, the last it was found)."""
    ids = {name: f"p_{rng.getrandbits(48):012x}" for name in (*speakers, *others)}
    here, messages = set(ids.values()), []
    issue, found_at, last = None, None, None
    due = {name: rng.choice([61, 122, 183]) for name in speakers}
    for minute in range(1, 41):
        now = 61.0 * minute
        for name in rng.sample(list(speakers), len(speakers)):
            if now >= due[name] and ids[name] in here:
                n = len(messages) + 1
                messages.append({"fromId": ids[name], "seq": n, "ts": now, "text": f"I still think that they belong in the {name} table, time {n}"})
                due[name] = now + rng.choice([122, 183, 183])
        if not any(stall.condition == debate.EXCHANGES for stall in debate.scan(THREAD, messages, now=now, first_seq=1)):
            continue                                # nobody finds what is not there
        members = tuple(Member(one, one, reviews=True) for one in sorted(here))
        people = {one: Person(one in here, reviews=True) for one in ids.values()}
        for me in rng.sample(sorted(here), len(here)):
            view = review_loop.View(me=me, members=members, threads={THREAD: messages}, first_seqs={THREAD: 1})
            for finding in review_loop.one_pass(view, now=now).findings:
                if finding.condition != debate.EXCHANGES:
                    continue
                last = minute
                if issue is None:
                    issue, found_at = {"issue": "finding", "subject_kind": "thread", "subject": finding.subject, "condition": finding.condition,
                                       "about": None, "reviewer": None, "handler": me, "evidence_revision": finding.evidence_revision, "state": "found",
                                       "at": now}, minute
                    if leaves:
                        here = here - {me}
                    continue
                step = followup.next_step(finding, issue, me=me, people=people, choice=None, policy={}, taken={}, now=now)
                if step.do == SETTLE:
                    return found_at, minute, last
    return found_at, None, last


@pytest.mark.parametrize("speakers, others, leaves", [
    (("ann", "bob", "eve"), ("hal",), False), (("ann", "bob", "eve", "dee"), (), False), (("ann", "bob", "eve", "dee"), ("hal",), False),
    (("ann", "bob", "eve"), ("hal", "cal"), True), (("ann", "bob", "eve"), (), False)],
    ids=["three, and one beside them", "four, and nobody beside them", "four, and one", "three, and the finder goes away", "three, and nobody"])
def test_of_fifteen_hundred_that_go_round_every_one_is_put_to_somebody(scanned, speakers, others, leaves):
    """31 OF 1,500 NEVER WERE, and others half an hour late. Now at the next look after it was found: within two minutes, every one."""
    rng = random.Random(20261227)
    runs = [_runs(rng, speakers, others, leaves=leaves) for _ in range(1_500)]
    found = [run for run in runs if run[0] is not None and (run[1] is not None or run[2] >= run[0] + 2)]
    assert len(found) > 1_400, "it is hardly ever found, and this shows nothing"
    assert [run for run in found if run[1] is None] == []
    late = collections.Counter(opened - first for first, opened, _ in found)
    assert max(late) <= 2, sorted(late.items())


# -- through whole daemons -------------------------------------------------------------------------------------

@pytest.mark.parametrize("then", ["the two it is between change", "the one who told the hub goes away"])
def test_the_one_who_told_the_hub_finds_it_no_more_and_it_is_put_to_somebody_all_the_same(table, then):
    """FORCED AND NOT WAITED FOR: by chance it was one run in fifty. eve is drawn to notice ann and bob; she tells the hub, and before her next look she and
    bob are the two who go back and forth most, or she is gone. She does not find it any more, and nobody else did anything about it."""
    team, kept = table("ann", "bob", "eve", "hal"), {}
    ids = {name: person.id for name, person in team.people.items()}
    thread = next(label for label in (f"where refunds live, {n}" for n in range(200)) if lowest_by_party(
        [ids["eve"], ids["hal"]], lambda one: "", thread_subject(thread_label("general", label))) == ids["eve"])

    def back_and_forth(one, other, times):
        for n in range(times):
            for who in (one, other):
                say(team, who, f"I still think it is the way of {who}, and I say so for time {n} to {other}", thread=thread)

    def life(daemons):
        back_and_forth("ann", "bob", 4)
        for _ in range(12):
            go(team, daemons, 20, 20)
            if found := ops(team, "review.finding"):
                break
        kept["found by"], kept["put by then"] = found, ops(team, "dispute.open")
        if then.startswith("the two"):
            back_and_forth("bob", "eve", 8)
            until(lambda: all(one.inbox.last_seq() >= team.store.max_seq() for one in daemons.values()), "heard by everybody before the next look", 30)
        else:
            team.leave(daemons.pop("eve"))
        go(team, daemons, 240, 20)

    team.run_all(list(team.profiles.values()), life, 300)
    assert [who for who, _ in kept["found by"]] == [ids["eve"]] and kept["put by then"] == [], kept
    (put,) = ops(team, "dispute.open")
    assert put[1] == "opened" and put[0] != ids["eve"]
