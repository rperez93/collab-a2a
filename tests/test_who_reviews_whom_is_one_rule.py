"""R3.2: who reviews whom is ONE pure rule (`collab.review_rule`), the same for the hub and every daemon.

The hub confirmed whatever reviewer it was sent, so a member could appoint
itself reviewer of anybody (review round 3, 6h) or of itself (round 6, R6-13).
The cure is a rule both sides compute; these cases hold the rule itself, with
no hub and no daemon in them – what each of those does with it has tests of
its own.
"""
from __future__ import annotations

import random

import pytest

from collab import review_rule as rule
from collab.review_rule import Member


def _team(spec: dict[str, tuple[str, bool]]) -> list[Member]:
    return [Member(pid, machine, reviews) for pid, (machine, reviews) in spec.items()]


def test_everybody_has_exactly_one_reviewer_and_never_itself_where_another_is_local():
    team = _team({"a": ("m1", True), "b": ("m1", True), "c": ("m1", True), "d": ("m1", False)})
    found = rule.assignments(team)
    assert set(found) == {"a", "b", "c", "d"}
    for subject, got in found.items():
        assert got.kind == rule.LOCAL
        assert got.reviewer in {"a", "b", "c"} and got.reviewer != subject


def test_a_machines_only_reviewer_watches_itself_and_says_so():
    """«A sole local orchestrator covers itself for progress monitoring,
    flagged self-review.» The flag is the point: nothing downstream may count
    it as an independent acceptance."""
    found = rule.assignments(_team({"solo": ("m1", True), "worker": ("m1", False)}))
    assert found["solo"] == rule.Assignment("solo", "solo", rule.SELF_REVIEW)
    assert found["worker"] == rule.Assignment("worker", "solo", rule.LOCAL)


def test_a_machine_without_a_reviewer_is_adopted_by_the_next_in_a_fixed_order():
    """Fixed, so two machines never both conclude the orphans are theirs – and
    a timer that is off is not coverage, whoever the participant is."""
    team = _team({"a1": ("m1", False), "a2": ("m1", False),      # m1: nobody reviews
                  "b1": ("m2", True),                              # m2: next after m1
                  "c1": ("m3", True), "c2": ("m3", True)})
    found = rule.assignments(team)
    assert found["a1"] == rule.Assignment("a1", "b1", rule.CROSS_MACHINE)
    assert found["a2"] == rule.Assignment("a2", "b1", rule.CROSS_MACHINE)
    # The order goes round: with m2's reviewer off, m1 AND m2 fall to m3.
    team = _team({"a1": ("m1", False), "b1": ("m2", False), "c1": ("m3", True), "c2": ("m3", True)})
    found = rule.assignments(team)
    assert found["a1"].kind == found["b1"].kind == rule.CROSS_MACHINE
    assert {found["a1"].reviewer, found["b1"].reviewer} <= {"c1", "c2"}


def test_nobody_reviews_its_own_party_nor_whom_it_was_brought_in_for():
    """S2.6: cal's machine carried b1 and b2 in, for ann. They review, they are local, and they are not
    somebody else to cal, to each other or to ann."""
    def said(*members):
        return {s: (a.reviewer, a.kind) for s, a in rule.assignments(members).items()}
    b1, b2 = (Member(n, "m1", True, "cal", ("ann",)) for n in ("b1", "b2"))
    cal, ann, dee = Member("cal", "m1"), Member("ann", "m1"), Member("dee", "m2", True)
    # The subject's own review where it runs one, another machine where it runs none.
    assert said(cal, ann, b1, b2, dee) == {
        "cal": ("dee", rule.CROSS_MACHINE), "ann": ("dee", rule.CROSS_MACHINE), "dee": ("dee", rule.SELF_REVIEW),
        "b1": ("b1", rule.SELF_REVIEW), "b2": ("b2", rule.SELF_REVIEW)}
    assert said(cal, b1)["cal"] == ("", rule.UNCOVERED), "shown as nobody's, not as looked after"
    eve = Member("eve", "m1", True)
    assert {said(cal, ann, b1, b2, eve)[s] for s in ("cal", "ann", "b1", "b2")} == {("eve", rule.LOCAL)}
    assert said(cal, ann, b1, b2, eve)["eve"][1] == rule.LOCAL, "and they may look after somebody who is"


def test_a_roster_with_nobody_brought_in_is_divided_as_it_was():
    """The rule before S2.6, written out again, over rosters of every shape."""
    from collab.rendezvous import lowest

    def before(roster):
        of = lambda m: m.machine or f"\0{m.id}"
        order = sorted({of(m) for m in roster})
        staff = {k: sorted(m.id for m in roster if of(m) == k and m.reviews) for k in order}
        for m in roster:
            here, at = staff[of(m)], order.index(of(m))
            others = [r for r in here if r != m.id]
            round_ = next((staff[k] for k in order[at + 1:] + order[:at] if staff[k]), [])
            yield m.id, (lowest(others, m.id) if others else m.id if here else lowest(round_, m.id) if round_ else "")
    rng = random.Random(7)
    for _ in range(400):
        roster = [Member(f"p{n}", rng.choice(["", "a", "b", "c"]), rng.random() < 0.4) for n in range(rng.randint(1, 9))]
        assert {s: a.reviewer for s, a in rule.assignments(roster).items()} == dict(before(roster))


def test_nobody_reviewing_anywhere_is_an_answer_not_an_error():
    found = rule.assignments(_team({"a": ("m1", False), "b": ("m2", False)}))
    assert found == {"a": rule.Assignment("a", "", rule.UNCOVERED),
                     "b": rule.Assignment("b", "", rule.UNCOVERED)}
    assert rule.assignments([]) == {}
    assert rule.reviewer_of("stranger", _team({"a": ("m1", True)})).kind == rule.UNCOVERED


def test_a_single_orchestrator_session_has_one_reviewer_or_none():
    team = _team({"boss": ("m1", True), "x": ("m1", True), "y": ("m2", True)})
    found = rule.assignments(team, mode="single", orchestrator="boss")
    assert found["boss"] == rule.Assignment("boss", "boss", rule.SELF_REVIEW)
    assert found["x"].reviewer == found["y"].reviewer == "boss"
    # Its loop is off, or it has gone: the session does not quietly grow
    # another orchestrator out of whoever else reviews.
    off = _team({"boss": ("m1", False), "x": ("m1", True)})
    assert all(a.kind == rule.UNCOVERED for a in
               rule.assignments(off, mode="single", orchestrator="boss").values())
    assert all(a.kind == rule.UNCOVERED for a in
               rule.assignments(off, mode="single", orchestrator="nobody").values())


def test_the_answer_depends_on_who_is_in_the_roster_and_not_on_how_it_was_read():
    """Two daemons and a hub read the roster in different orders, in pages,
    and sometimes twice. They must still agree."""
    rng = random.Random(7)
    team = [Member(f"p{n}", f"m{n % 4}", n % 3 != 0) for n in range(40)]
    want = rule.assignments(team)
    for _ in range(20):
        shuffled = team[:]
        rng.shuffle(shuffled)
        assert rule.assignments(shuffled + shuffled[:5]) == want
    mine = rule.reviewed_by("p1", team)
    assert mine == sorted(mine, key=lambda a: a.subject)
    assert all(want[a.subject] == a for a in mine)


def test_a_participant_that_names_no_machine_shares_one_with_nobody():
    """An empty machine id proves nothing about where a participant runs. Two
    of them are not «the same machine», or each would be handed the other to
    review as a local peer it cannot see."""
    found = rule.assignments(_team({"a": ("", True), "b": ("", True)}))
    assert found["a"] == rule.Assignment("a", "a", rule.SELF_REVIEW)
    assert found["b"] == rule.Assignment("b", "b", rule.SELF_REVIEW)


@pytest.mark.parametrize("seed", range(5))
def test_a_roster_change_moves_only_the_subjects_it_has_to(seed):
    """Rendezvous hashing's promise, counted: on one machine with 6 reviewers
    and 60 subjects, a reviewer that LEAVES gives up exactly its own subjects
    and nobody else's reviewer changes; one that JOINS takes only subjects it
    now wins. (A generation number in the hash would reshuffle all 60 at every
    join – which is why it is not there.)"""
    rng = random.Random(seed)
    reviewers = [f"r{rng.randrange(10**6)}" for _ in range(6)]
    subjects = [f"s{rng.randrange(10**6)}" for _ in range(60)]
    team = [Member(r, "m", True) for r in reviewers] + [Member(s, "m", False) for s in subjects]
    before = rule.assignments(team)

    gone = reviewers[0]
    after = rule.assignments([m for m in team if m.id != gone])
    for subject in subjects + reviewers[1:]:
        if before[subject].reviewer != gone:
            assert after[subject] == before[subject]
    moved = [s for s in subjects if before[s].reviewer == gone]
    assert moved, "the departing reviewer held nobody: the case tests nothing"
    assert all(after[s].reviewer != gone and after[s].reviewer for s in moved)

    joined = rule.assignments(team + [Member("newcomer", "m", True)])
    changed = [s for s in subjects if joined[s] != before[s]]
    assert all(joined[s].reviewer == "newcomer" for s in changed)
    # About a seventh of them, never most: 60 subjects, 7 reviewers.
    assert 0 < len(changed) < 30


def test_the_rule_looks_once_at_each_candidate_on_the_subjects_machine(monkeypatch):
    """A daemon runs this on every review pass and the hub inside a commit, and a rule gone quadratic in the roster is
    noticed by nobody at the plan's 8 participants. COUNTED, NOT TIMED. The limit was 30 ms for 200 participants on 8
    machines, 3.3 to 3.7 ms here on 2026-12-21; one of GitHub's machines took 31.57 (2026-12-27), and against the hashes
    alone, in the same process, the figure went from 4 to 9 times by itself. The work is the same everywhere: one look
    and one hash for each subject and each reviewer on its machine. Over the whole roster it would be 20,000."""
    import hashlib
    from types import SimpleNamespace

    from collab import rendezvous
    team = [Member(f"p{n}", f"m{n % 8}", n % 2 == 0) for n in range(200)]
    looks, hashes, apart = [], [], rule._apart
    monkeypatch.setattr(rule, "_apart", lambda reviewer, subject: looks.append(1) or apart(reviewer, subject))
    monkeypatch.setattr(rendezvous, "hashlib", SimpleNamespace(sha256=lambda data: hashes.append(1) or hashlib.sha256(data)))
    rule.assignments(team)
    # Four machines have 25 reviewers and nobody else, four have none and each subject there is adopted by one machine. One
    # hash more for each subject: first the party is drawn, then who of it. 5,000 and 5,100 are what it is.
    assert 0 < len(looks) <= 200 * 25 and 0 < len(hashes) <= 200 * 25 + 200, (len(looks), len(hashes))
