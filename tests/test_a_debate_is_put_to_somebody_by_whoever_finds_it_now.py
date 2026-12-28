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


def _finders(threads, reviewers, now, **known):
    members = tuple(Member(one, one, reviews=True) for one in sorted(reviewers))
    return {me: [f for f in review_loop.one_pass(review_loop.View(me=me, members=members, threads=threads, first_seqs=dict.fromkeys(threads, 1), **known), now=now).findings]
            for me in sorted(reviewers)}


def _turns(*who, start=1):
    return [{"fromId": one, "seq": n, "ts": 10.0 * n, "text": f"I still think it is the way of {one}, time {n}"} for n, one in enumerate(who, start)]


@pytest.mark.parametrize("who", ["is beside it", "is one of them", "does not review any more"])
def test_whoever_opened_it_goes_on_with_it_whoever_is_drawn(who):
    """EACH FINDER HAD A LADDER OF ITS OWN: nobody decided, and a person was told at two machines, after 1,220 s and after 1,500."""
    messages, all_five = _turns(*["p_a", "p_b"] * 8), {"p_a", "p_b", "p_c", "p_d", "p_e"}
    drawn = next(me for me, found in _finders({THREAD: messages}, all_five, 200.0).items() if found)
    opener = "p_a" if who == "is one of them" else next(p for p in ("p_c", "p_d", "p_e") if p != drawn)
    here = all_five - {opener} if who.startswith("does not") else all_five
    found = _finders({THREAD: messages}, here, 200.0, openers={THREAD: opener})
    assert [me for me, some in found.items() if some] == [drawn if who.startswith("does not") else opener]
    assert {f.about.whose for some in found.values() for f in some} == {opener}


def test_a_question_that_was_asked_stays_with_whoever_asked_it_and_the_next_one_is_drawn():
    """THE ONE WHO HAD FOUND IT CAME BACK after two minutes and was drawn again, the one who had asked had it no more, and no person heard of it for an hour."""
    messages = [{"fromId": "p_a", "seq": 1, "ts": 10.0, "text": "the old one"}, {"fromId": "p_b", "seq": 2, "ts": 20.0, "text": "which table is it to be?"}]
    here, now = {"p_a", "p_b", "p_c", "p_d"}, 2_000.0
    drawn, (finding,) = next((me, some) for me, some in _finders({THREAD: messages}, here, now).items() if some)
    asker = ({"p_c", "p_d"} - {drawn}).pop()
    assert finding.condition == debate.UNANSWERED
    found = _finders({THREAD: messages}, here, now, askers={(finding.subject, finding.evidence_revision): asker})
    assert [me for me, some in found.items() if some] == [asker]
    found = _finders({THREAD: messages}, here, now, askers={(finding.subject, finding.evidence_revision + 1): asker})
    assert [me for me, some in found.items() if some] == [drawn], "of another evidence: whoever is drawn"
    # RAISED, AND NOT ASKED YET: it is asked a pass later, and by nobody else, since the hub refuses that.
    key = finding.subject, finding.evidence_revision
    found = _finders({THREAD: messages}, here, now, raisers={("thread", *key): asker})
    assert [(me, some[0].about.whose) for me, some in found.items() if some] == [(asker, "")], "and it holds nobody's line back: it has taken no step"
    found = _finders({THREAD: messages}, here, now, raisers={("thread", *key): drawn}, askers={key: asker})
    assert [me for me, some in found.items() if some] == [asker], "whoever asked has it before whoever raised it"


@pytest.mark.parametrize("quiet", ["the one drawn", "the one who opened it", "all of them"])
def test_whoever_was_not_heard_from_is_not_drawn_to_notice(quiet):
    """ITS FEED STOOD OPEN, NOTHING CAME FROM IT, and it was drawn for each of the pairs: put to nobody and told to nobody in forty minutes. With nobody heard
    from, whoever is drawn: those are the hub's words, and each of us knows that it is here itself."""
    messages, here = _turns(*["p_a", "p_b"] * 8), {"p_a", "p_b", "p_c", "p_d"}
    drawn = next(me for me, found in _finders({THREAD: messages}, here, 200.0).items() if found)
    other = ({"p_c", "p_d"} - {drawn}).pop()
    known = {"openers": {THREAD: drawn}} if quiet == "the one who opened it" else {}
    found = _finders({THREAD: messages}, here, 200.0, quiet=frozenset(here if quiet == "all of them" else {drawn}), **known)
    assert [me for me, some in found.items() if some] == [drawn if quiet == "all of them" else other]


def test_who_is_quiet_is_the_hubs_word_and_a_thread_is_read_again_as_it_changes(tmp_path):
    wiring, note, _ = _wired(tmp_path)
    note("chat", 1, thread="T")
    row = {"id": "p_x", "name": "x", "connected": True, "present": True}

    def quiet(**said):
        wiring._threads["T"].looked = True
        view, due = wiring.view({"participants": [{**row, **said}], "roster_rev": 1}, live=True, now=1.0, wall=1.0)
        return view.quiet, due
    quiet()
    assert quiet() == (frozenset(), []), "one that says nothing of itself is not judged, and has no such word"
    assert quiet(not_heard_since=1_700_000_000) == ({"p_x"}, ["T"])
    assert quiet(not_heard_since=1_700_000_000) == ({"p_x"}, []) and quiet() == (frozenset(), ["T"])


def _wired(tmp_path):
    from types import SimpleNamespace

    from collab.client.review_wiring import ReviewWiring
    wiring = ReviewWiring("p_me", tmp_path)

    def note(kind, seq, sender="p_a", room="general", thread="", body=None):
        wiring.note(SimpleNamespace(kind=kind, seq=seq, sender_id=sender, room=room, thread=thread, body=body or {}, to="", to_id="", text=f"w{seq}", ts=10.0 * seq))

    def step(kind, at, by, result="opened", **said):
        note("op", at, by, body={"op": {"kind": kind, "body": said}, "outcome": {"result": result}})
    return wiring, note, step


def test_who_took_the_step_is_read_off_the_feed(tmp_path):
    """And only of the thread that is meant: one of the same name in another room has its own, and the operation names no room."""
    wiring, note, step = _wired(tmp_path)
    note("chat", 1, thread="T")
    note("chat", 2, thread="T", room="backend")
    wiring._threads["T"].looked = True
    step("dispute.open", 3, "p_x", thread="T", seq=2)
    step("dispute.open", 4, "p_x", result="already_open", thread="T", seq=1)
    assert not wiring._openers and wiring._threads["T"].looked
    step("dispute.open", 5, "p_x", thread="T", seq=1)
    assert wiring._openers == {"T": "p_x"} and not wiring._threads["T"].looked, "and whoever else had found it reads it again"
    wiring._threads["T"].looked = True
    step("followup.sent", 6, "p_y", result="sent", subject="T", subject_kind="thread", condition=debate.UNANSWERED, evidence_revision=1)
    step("followup.sent", 7, "p_y", result="sent", subject="g_1", subject_kind="goal", condition="no_evidence", evidence_revision=1)
    assert wiring._askers == {("T", 1): "p_y"} and not wiring._threads["T"].looked
    for n in range(8, 1_300):
        step("followup.sent", n, "p_y", result="sent", subject="T", subject_kind="thread", condition=debate.UNANSWERED, evidence_revision=n)
    assert len(wiring._askers) == 500, "as many as there are threads, and no more"


def test_who_took_the_step_is_known_after_a_start_too(tmp_path):
    """Read back from the inbox, the messages first: a machine started again was drawn as if nobody had put it to anybody."""
    from collab.client.inbox import Inbox
    from collab.protocol import Envelope
    inbox = Inbox(tmp_path)
    inbox.record(Envelope(seq=1, kind="chat", sender="ann", sender_id="p_a", room="general", thread="T", text="x"))
    inbox.record(Envelope(seq=2, kind="op", sender="xam", sender_id="p_x", room="general",
                          body={"op": {"kind": "dispute.open", "body": {"thread": "T", "seq": 1}}, "outcome": {"result": "opened", "dispute": "d_1"}}))
    wiring = _wired(tmp_path)[0]
    wiring.load(inbox)
    inbox.close()
    assert wiring._openers == {"T": "p_x"}


def test_who_raised_a_goal_is_read_off_the_feed_and_looks_after_it(tmp_path):
    """And is asked for in one way by the pass, and by the reading of goals that goes before it: of another evidence, or once it reviews no more, whoever is
    drawn."""
    from collab.client.inbox import Inbox
    from collab.client.review_wiring import MAX_GOALS
    from collab.protocol import Envelope
    wiring, _, step = _wired(tmp_path)

    def raised(seq, by, **said):
        step("review.finding", seq, by, result="recorded", **{"subject": "g_1", "subject_kind": "goal", "condition": "goal_unheld", "evidence_revision": 4, **said})
    raised(1, "p_x")
    raised(2, "p_y", subject="T", subject_kind="thread", condition=debate.EXCHANGES)
    assert wiring._raisers == {("goal", "g_1", 4): "p_x"} and not wiring._askers, "a debate is put to somebody by whoever finds it now"
    raised(2, "p_y", condition="no_evidence")
    raised(2, "p_y", subject="g_1", subject_kind="thread", condition="goal_unheld")
    assert wiring._raisers == {("goal", "g_1", 4): "p_x"}, "what else is the matter with it, and a thread of that name, are nobody's word on it"
    raised(2, "p_y", subject="T", subject_kind="thread", condition=debate.UNANSWERED)
    assert wiring._raisers.pop(("thread", "T", 4)) == "p_y"
    free, here = {"id": "g_1", "evidence_seq": 4, "state": "active"}, ["p_a", "p_b", "p_x"]
    whose = review_loop.party_of(())
    drawn = lowest_by_party(here, whose, "g_1")
    other = next(p for p in here if p != drawn)
    asks = lambda reviewers, goal=free, by=other: review_loop.finder({("goal", "g_1", 4): by}, reviewers, whose, goal)  # noqa: E731
    assert (asks(here), asks([p for p in here if p != other]), asks(here, {**free, "evidence_seq": 5})) == (other, drawn, drawn)
    for me in here:
        wiring.me, wiring._raisers[("goal", "g_1", 4)] = me, other
        assert wiring._concerns_us(free, (), here) is (me == other)
    for n in range(MAX_GOALS + 5):
        raised(3 + n, "p_x", subject=f"g_{n + 2}")
    assert len(wiring._raisers) == MAX_GOALS
    inbox = Inbox(tmp_path)
    inbox.record(Envelope(seq=1, kind="op", sender="xam", sender_id="p_x", room="general", body={"op": {"kind": "review.finding", "body": {
        "subject": "g_1", "subject_kind": "goal", "condition": "goal_unheld", "evidence_revision": 7}}, "outcome": {"result": "recorded"}}))
    again = _wired(tmp_path)[0]
    again.load(inbox)
    inbox.close()
    assert again._raisers == {("goal", "g_1", 7): "p_x"}, "after a start too"


def test_whoever_takes_over_waits_before_its_person_is_told(tmp_path):
    """THE FIRST MAY BE AWAY FOR A MINUTE, and has told its person long ago: told at once here, it was two persons again."""
    from types import SimpleNamespace

    from collab.client.review_followup import FollowUps, _key
    from collab.client.review_loop import About, Finding
    follow = FollowUps(SimpleNamespace(dir=tmp_path), SimpleNamespace(me="p_me"))

    def of(whose):
        return Finding("review.finding", "T", "thread", debate.EXCHANGES, 1, "thread", About(parties=("p_a", "p_b"), whose=whose))
    assert not follow._not_yet(of(""), 1_000.0) and not follow._not_yet(of("p_me"), 1_000.0)
    assert follow._not_yet(of("p_x"), 1_000.0)
    follow._since = {_key(of("p_x")): 1_000.0}
    assert follow._not_yet(of("p_x"), 1_000.0 + followup.WAIT - 1) and not follow._not_yet(of("p_x"), 1_000.0 + followup.WAIT)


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


def _persons(daemons, told, clock):
    for name, daemon in daemons.items():
        if daemon._review_followups.lines():
            told.setdefault(name, round(clock.ahead))


def _thread_of(ids, drawn):
    """A thread for which, of each two who go back and forth, this one is drawn to notice it."""
    def draws(label, pair):
        rest = [one for name, one in ids.items() if name not in pair]
        return lowest_by_party(rest, lambda one: "", thread_subject(thread_label("general", label)))
    return next(label for label in (f"where refunds live, {n}" for n in range(3_000)) if all(draws(label, pair) == ids[who] for pair, who in drawn.items()))


def test_a_debate_whose_finder_changes_all_the_while_is_told_to_one_person(table):
    """Three go round, the two of them who do it most change, and nobody decides. TWO PERSONS WERE TOLD, at two machines; and none at all, where the last to
    find it had not opened it: the hub's list of disputes does not show it to that one."""
    team, told = table("ann", "bob", "eve", "hal"), {}
    ids = {name: person.id for name, person in team.people.items()}
    thread = _thread_of(ids, {("ann", "bob"): "eve", ("bob", "eve"): "ann", ("ann", "eve"): "bob"})

    def round_and_round(daemons, one, other, times, seconds):
        for n in range(times):
            for who in (one, other):
                say(team, who, f"I still think it is the way of {who}, and I say so for time {n} of {times} to {other}", thread=thread)
        until(lambda: all(d.inbox.last_seq() >= team.store.max_seq() for d in daemons.values()), "heard by everybody", 30)
        for _ in range(seconds // 20):
            go(team, daemons, 20, 20)
            _persons(daemons, told, team.clock)

    def life(daemons):
        round_and_round(daemons, "ann", "bob", 4, 240)
        round_and_round(daemons, "bob", "eve", 8, 240)
        round_and_round(daemons, "ann", "eve", 16, 1_000)
        round_and_round(daemons, "ann", "bob", 24, 200)
    team.run_all(list(team.profiles.values()), life, 500)
    (put,) = ops(team, "dispute.open")
    assert put == (ids["eve"], "opened") and list(told) == ["eve"], (put, told)


def test_a_question_whose_finder_slept_for_two_minutes_is_told_to_a_person_all_the_same(table):
    """hal tells the hub and goes; cal asks, once; hal is back, and is the one drawn. FOR AN HOUR nobody did anything: hal read «not ours», and cal had it no more."""
    from test_the_team_is_looked_after_while_no_dashboard_is_open import back
    team, told, lives = table("ann", "bob", "hal", "cal"), {}, []
    ids = {name: person.id for name, person in team.people.items()}
    thread = _thread_of(ids, {("ann", "bob"): "hal"})

    def passes(daemons, seconds):
        for _ in range(seconds // 20):
            go(team, daemons, 20, 20)
            _persons(daemons, told, team.clock)

    def life(daemons):
        go(team, daemons, 120, 20)
        say(team, "bob", "the old one is fine by me", thread=thread)
        say(team, "ann", "which table is it to be then?", thread=thread)
        for _ in range(60):
            passes(daemons, 20)
            if ops(team, "review.finding"):
                break
        assert [who for who, _ in ops(team, "review.finding")] == [ids["hal"]] and not ops(team, "followup.sent")
        team.leave(daemons.pop("hal"))
        passes(daemons, 120)
        for _ in range(30):                             # on a busy machine cal comes to it later: hal is to be back after that, and not before
            if ops(team, "followup.sent"):
                break
            passes(daemons, 20)
        lives.append(back(team, daemons, "hal"))
        passes(daemons, 1_300)
        team.leave(daemons["hal"])
        lives[0].result(30)
    team.run_all(list(team.profiles.values()), life, 500)
    assert [who for who, _ in ops(team, "followup.sent")] == [ids["cal"]] and list(told) == ["cal"], (ops(team, "followup.sent"), told)


def _held_up(monkeypatch, store, viewer, before):
    """The feed of this member tells what was said before that event, and no more until the answer is set."""
    import threading
    real, go_on = store.since_page, threading.Event()

    def since_page(after, *a, viewer=None, through=None, **kw):
        if viewer != whose or go_on.is_set():
            return real(after, *a, viewer=viewer, through=through, **kw)
        if after < before - 1:
            return real(after, *a, viewer=viewer, through=before - 1, **kw)
        go_on.wait(200)
        return real(after, *a, viewer=viewer, through=through, **kw)
    whose = viewer
    monkeypatch.setattr(store, "since_page", since_page)
    return go_on


@pytest.mark.parametrize("feed", ["filled in at once", "long in filling in"])
def test_a_member_that_joins_in_the_middle_of_a_debate_has_no_second_person_told(table, monkeypatch, feed):
    """The newcomer is the one drawn, and it was not here as the debate was put to somebody. It hears of that: the feed of a new member begins with everything
    that was said before. BUT NOT ALL AT ONCE: called live with half of it, it found a debate that nobody had put, and its person was told as well."""
    from test_the_team_is_looked_after_while_no_dashboard_is_open import back
    monkeypatch.setattr("collab.client.daemon.ALL_HEARD_WITHIN", 5_000.0)        # what it does past that is asked below
    team, told, lives, kept = table("ann", "bob", "eve", "hal"), {}, [], {}
    ids = {name: person.id for name, person in team.people.items()}

    def passes(daemons, seconds):
        for _ in range(seconds // 20):
            go(team, daemons, 20, 20)
            _persons(daemons, told, team.clock)

    def life(daemons):
        thread = _thread_of(ids, {("ann", "bob"): "eve"})
        for n in range(4):
            for who in ("ann", "bob"):
                say(team, who, f"I still think it is the way of {who}, and I say so for time {n}", thread=thread)
        for _ in range(12):
            passes(daemons, 20)
            if ops(team, "dispute.open"):
                break
        kept["put"] = ops(team, "dispute.open")
        for n in range(200):                            # until one comes who is drawn before all that are here
            team.join(f"ivy{n}", machine_id=team.machines["eve"])
            ivy = team.profiles[f"ivy{n}"].participant_id
            if lowest_by_party([ivy, ids["eve"], ids["hal"]], lambda one: "", thread_subject(thread_label("general", thread))) == ivy:
                break
        opened = team.rows("SELECT MAX(seq) FROM events WHERE kind='op' AND payload LIKE '%dispute.open%'")[0][0]
        go_on = _held_up(monkeypatch, team.store, ivy, opened)
        if feed == "filled in at once":
            go_on.set()
        try:
            lives.append(back(team, daemons, f"ivy{n}"))
            passes(daemons, 1_100)
            kept["the newcomer"] = [f.about.whose for f in daemons[f"ivy{n}"]._review_followups._standing()], daemons[f"ivy{n}"]._review.passes
        finally:
            go_on.set()
        passes(daemons, 120)
        team.leave(daemons[f"ivy{n}"])
        lives[0].result(30)
    team.run_all(list(team.profiles.values()), life, 500)
    assert kept["put"] == ops(team, "dispute.open") == [(ids["eve"], "opened")]
    assert list(told) == ["eve"] and kept["the newcomer"][0] == [] and kept["the newcomer"][1] > 5, (told, kept)


def test_who_comes_back_asks_nothing_that_was_answered_while_it_was_away(table, monkeypatch):
    """NOT OF A DEBATE ALONE, AND NOT OF NEWCOMERS ALONE. ann asked, bob answered while hal was away; hal, back and called live, had the question and not the
    answer yet: it told the hub of a message that waits, and had bob asked for what he had said."""
    from test_the_team_is_looked_after_while_no_dashboard_is_open import back
    monkeypatch.setattr("collab.client.daemon.ALL_HEARD_WITHIN", 5_000.0)
    team, lives, kept = table("ann", "bob", "hal"), [], {}
    ids = {name: person.id for name, person in team.people.items()}

    def life(daemons):
        go(team, daemons, 120, 20)
        say(team, "bob", "the old one is fine by me", thread=THREAD)
        say(team, "ann", "which table is it to be then?", thread=THREAD)
        go(team, daemons, 60, 20)
        team.leave(daemons.pop("hal"))
        answered = say(team, "bob", "the new one, as you said", thread=THREAD)
        go(team, daemons, 900, 20)
        go_on = _held_up(monkeypatch, team.store, ids["hal"], answered)
        try:
            lives.append(back(team, daemons, "hal"))
            go(team, daemons, 240, 20)
            kept["half"] = ops(team, "review.finding"), ops(team, "followup.sent")
        finally:
            go_on.set()
        until(lambda: daemons["hal"]._all_heard, "all told", 30)
        go(team, daemons, 60, 20)
        kept["whole"], kept["heard"] = daemons["hal"]._review.last.incomplete, daemons["hal"]._all_heard
        team.leave(daemons["hal"])
        lives[0].result(30)
    team.run_all(list(team.profiles.values()), life, 500)
    assert kept == {"half": ([], []), "whole": False, "heard": True}, kept


def _listening(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from collab.client import daemon as listener
    at = [1_000.0]
    monkeypatch.setattr(listener, "time", SimpleNamespace(time=lambda: at[0], monotonic=lambda: at[0]))
    one = listener.Daemon.__new__(listener.Daemon)
    one.profile, one._inbox = SimpleNamespace(url="http://hub", token="t", dir=tmp_path, session_id="s"), SimpleNamespace(last_seq=lambda: 0)
    one.failures, one.connected_since, one.last_event_at = 0, None, None
    return listener, one, at


@pytest.mark.parametrize("feed", ["stands and does not end", "drops again and again"])
def test_a_feed_that_never_says_that_it_told_all_is_not_waited_for_for_ever(monkeypatch, tmp_path, caplog, feed):
    """A LISTENER THAT WAITED FOR EVER would notice nothing, of any kind, and with its feed open nobody is drawn in its place. The wait goes on over connections
    that drop, since each begins behind what the last one told; and the log says it once."""
    import asyncio
    import contextlib
    from types import SimpleNamespace
    listener, one, at = _listening(monkeypatch, tmp_path)
    stands = 30.0 if feed.startswith("drops") else 10_000.0
    judged = []

    @contextlib.asynccontextmanager
    async def connect(client, method, url, headers):
        async def told():
            until_ = at[0] + stands
            while at[0] < until_ and at[0] < 2_000.0:
                at[0] += 5.0
                judged.append((at[0] - 1_000.0, one._heard_enough()))
                yield SimpleNamespace(event="keepalive", data="{}")
        yield SimpleNamespace(response=SimpleNamespace(status_code=200, raise_for_status=lambda: None, events=told))
    monkeypatch.setattr(listener, "aconnect_sse", connect)
    monkeypatch.setattr(listener.bounded_answer, "events", lambda response: response.events())
    monkeypatch.setattr(one, "_remember_term", lambda response: asyncio.sleep(0), raising=False)
    monkeypatch.setattr(one, "write_status", lambda: None, raising=False)

    async def lives():
        one._stop = asyncio.Event()
        while at[0] < 2_000.0:
            await one._stream_once(None)
    with caplog.at_level("WARNING"):
        asyncio.run(lives())
    first = next(when for when, enough in judged if enough)
    assert listener.ALL_HEARD_WITHIN - 5 <= first <= listener.ALL_HEARD_WITHIN + 30 and all(enough for when, enough in judged if when > first + 30)
    assert sum("reviews with what it has" in record.message for record in caplog.records) == 1


@pytest.mark.parametrize("silent", ["before it is found", "after it told the hub"])
def test_a_debate_whose_finder_is_not_heard_from_is_put_by_another(table, silent):
    """hal is the one drawn for each of the pairs; its feed stands open, and nothing comes from it. FOR FORTY MINUTES it was put to nobody. Now by the one drawn
    next, some minutes after the hub first says so, and hal is present for the hub all the while. The hub's rule for hal is the product's own, on the
    clock of the story; the others count as heard, since in a story of seconds they read too seldom for it."""
    import time

    from collab.server.last_heard import LastHeard
    team, cut = table("ann", "bob", "eve", "hal"), set()
    ids, hub = {name: person.id for name, person in team.people.items()}, team.live["app"].state.hub

    class Heard(LastHeard):
        def heard(self, who):
            super().heard(who) if who not in cut else None

        def not_since(self, who):
            return super().not_since(who) if who in cut else None
    hub.last_heard = Heard(clock=lambda: time.monotonic() + team.clock.ahead)
    thread = _thread_of(ids, {("ann", "bob"): "hal", ("bob", "eve"): "hal", ("ann", "eve"): "hal"})
    kept = {}

    def goes_silent(hal):
        async def nothing(*a, **kw):
            return None
        hal._send_review = nothing                      # and what else it asks is not counted: `heard`
        cut.add(ids["hal"])
        hub.last_heard.reads_every(ids["hal"], 3)

    def life(daemons):
        go(team, daemons, 120, 20)
        if silent.startswith("before"):
            goes_silent(daemons["hal"])
        for turn in range(24):
            pair = (("ann", "bob"), ("bob", "eve"), ("ann", "eve"))[turn // 4 % 3]
            for who in pair:
                say(team, who, f"I still think it is the way of {who}, and I say so for time {turn}", thread=thread)
            for _ in range(3):
                go(team, daemons, 20, 20)
                if not cut and ops(team, "review.finding") and not ops(team, "dispute.open"):
                    goes_silent(daemons["hal"])
            if ops(team, "dispute.open"):
                break
        kept.update(minutes=turn + 1, present=hub.presence(ids["hal"]), since=hub.not_heard_since(ids["hal"]))
    team.run_all(list(team.profiles.values()), life, 500)
    puts = ops(team, "dispute.open")
    assert cut and [result for _, result in puts] == ["opened"] and puts[0][0] != ids["hal"], (puts, kept)
    assert kept["present"] is True and kept["since"] is not None and kept["minutes"] <= 15, kept


def test_a_reviewer_that_comes_between_the_finding_and_the_question_leaves_it_asked_and_told(table, monkeypatch):
    """cal has told the hub that a message waits, and asks a pass later. hal begins to review in between, and is the one drawn; and the hub lets nobody ask but
    cal, who is here. NOBODY ASKED AND NOBODY WAS TOLD: hal read «not ours», and cal had it no more."""
    from collab.client import capabilities, review_followup
    team, told, off = table("ann", "bob", "hal", "cal"), {}, {"hal"}
    ids = {name: person.id for name, person in team.people.items()}
    thread = _thread_of(ids, {("ann", "bob"): "hal"})
    build, held, real = capabilities.build, {"back": True}, review_followup.FollowUps.round
    monkeypatch.setattr(capabilities, "build", lambda profile, **facts: {**build(profile, **facts), **({"review": "off"} if profile.name in off else {})})
    monkeypatch.setattr(review_followup.FollowUps, "round", lambda self, now: [] if held else real(self, now))     # no step is taken before hal has come

    def reviews(daemons, by):
        return all(next((m.reviews for m in (one._review._members or ((),))[0] if m.id == ids["hal"]), None) is by for one in daemons.values())

    def passes(daemons, seconds):
        for _ in range(seconds // 20):
            go(team, daemons, 20, 20)
            _persons(daemons, told, team.clock)

    def life(daemons):
        until_reviews = lambda by: [passes(daemons, 20) for _ in range(30) if not reviews(daemons, by)]  # noqa: E731
        go(team, daemons, 120, 20)
        until_reviews(False)
        assert reviews(daemons, False)
        say(team, "bob", "the old one is fine by me", thread=thread)
        say(team, "ann", "which table is it to be then?", thread=thread)
        for _ in range(60):
            passes(daemons, 20)
            if ops(team, "review.finding"):
                break
        assert [who for who, _ in ops(team, "review.finding")] == [ids["cal"]] and not ops(team, "followup.sent")
        off.clear()
        until_reviews(True)
        assert reviews(daemons, True)
        passes(daemons, 60)
        held.clear()
        passes(daemons, 1_300)
    team.run_all(list(team.profiles.values()), life, 500)
    assert [who for who, _ in ops(team, "followup.sent")] == [ids["cal"]] and list(told) == ["cal"], (ops(team, "followup.sent"), told)
