"""Who may write a session of several voting machines (H6.5): the rules of `server/quorum.py`, on real files.

«Two machines never promote themselves», with a partition, a stale standby and simultaneous candidates, as the plan
names them. And X0.7's three properties, which a model held before (benchmarks/recovery_model.py), held here of the
code: one history, nothing acknowledged is lost, no action twice. On seeded schedules of splits, crashes inside a
write and between a write and its answer, restarts, candidates at any moment, and messages that arrive again later.

IN THREE PROCESSES that are killed, for some schedules; in this one, with files that wait for no disk, for many more.
AMONG THE STEPS a machine that died comes back with an older copy of its file, as from a backup, one machine at a time.
Four controls take one rule out each and must fail, or the checks see nothing.

NOT SHOWN: three computers, their disks and clocks, a tunnel, a power cut. Automatic promotion is not built.
"""
from __future__ import annotations

import json
import os
import random
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from collab.server import quorum
from collab.server.quorum import LEADS, Refused, Voter

SRC = Path(quorum.__file__).parents[1]

# --- one voter, here or in a process of its own ------------------------------------------


class Crashed(Exception):
    pass


def voter(path, me, members, rule="", dies=lambda: None):
    """A `Voter` that can die inside a write; with `rule`, one of its rules taken out."""
    class One(Voter):
        crash = ""

        def _disk(self):
            import contextlib

            @contextlib.contextmanager
            def disk():
                self.db.execute("BEGIN IMMEDIATE")
                try:
                    yield
                except BaseException:
                    self.db.execute("ROLLBACK")
                    raise
                if self.crash == "inside":
                    dies()                      # written, and not committed
                self.db.execute("COMMIT")
            return disk()

        def _goes_as_far(self, last_term, last_n):
            return rule == "blind" or super()._goes_as_far(last_term, last_n)

        def told(self, who, opening):
            said = super().told(who, opening)
            return {**said, "goes": [self._term_at(self.settled) or 0, self.settled]} if rule == "settled" else said
    # A FILE THAT IS THERE IS OPENED; one that is not is made once, by whoever set the machines up.
    if not Path(path).exists():
        One.enrol(path, me, members).close()
    one = One(path, me, vouched=rule in ("vouches", "forgets"))
    if rule == "forgets":
        # IF IT IS THERE: the file is made once, and one opened again after a crash has no such trigger any more.
        one.db.executescript("DROP TRIGGER IF EXISTS vote_is_given_once; UPDATE vote SET voted=''")
    if rule in ("blind", "vouches", "forgets"):
        # THE FILE'S OWN GUARD AS WELL: it stopped such a voter with an error before the checks had anything to see.
        one.db.executescript("DROP TRIGGER IF EXISTS settled_is_kept")
    return one


CHILD = """
import json, os, sys
sys.path.insert(0, sys.argv[1])
from test_two_machines_never_promote_themselves import call, voter
one = voter(sys.argv[2], sys.argv[3], json.loads(sys.argv[4]), sys.argv[5], dies=lambda: os._exit(9))
print("ready", flush=True)
for line in sys.stdin:
    asked = json.loads(line)
    one.crash = asked["crash"]
    said = call(one, asked["do"], asked["args"])
    if one.crash:
        os._exit(9)                             # on the disk, and nobody was told
    print(json.dumps(said), flush=True)
"""


def call(one, do, args):
    if do == "look":
        return {"role": one.role, "unheard": sorted(one.unheard), "floor": one.floor, "last": one.last(), "term": one.term, "settled": one.settled, "entries": one.entries(0, one.settled)}
    try:
        return {"said": getattr(one, do)(**args)}
    except Refused as no:
        return {"refused": no.code}


class Here:
    def __init__(self, path, me, members, rule=""):
        self.make = lambda: voter(path, me, members, rule, dies=self._die)
        self.one = None
        self.start()

    def _die(self):
        raise Crashed

    def start(self):
        self.one = self.make()
        self.one.db.execute("PRAGMA synchronous=OFF")

    def kill(self):
        if self.one is not None:
            self.one.close()
        self.one = None

    def ask(self, do, crash="", **args):
        self.one.crash = crash
        try:
            said = json.loads(json.dumps(call(self.one, do, args)))
        except Crashed:
            said = None
        if crash:
            self.kill()
            return None
        return said


class Apart:
    """The same in a process of its own, which is really killed."""

    def __init__(self, path, me, members, rule=""):
        self.argv = [sys.executable, "-c", CHILD, str(Path(__file__).parent), str(path), me, json.dumps(members), rule]
        self.one = None
        self.start()

    def start(self):
        self.one = subprocess.Popen(self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                    env={**os.environ, "PYTHONPATH": str(SRC.parent)})
        assert self.one.stdout.readline() == "ready\n"

    def kill(self):
        if self.one is not None:
            self.one.kill()
            self.one.wait(10)
            self.one.stdin.close()
            self.one.stdout.close()
        self.one = None

    def ask(self, do, crash="", **args):
        self.one.stdin.write(json.dumps({"do": do, "args": args, "crash": crash}) + "\n")
        self.one.stdin.flush()
        line = self.one.stdout.readline()
        if not line:
            assert crash, f"it died of {do}, unasked"
            self.kill()
            return None
        return json.loads(line)


# --- machines, what is between them, and what must hold ------------------------------------


class World:
    def __init__(self, tmp_path, names="abc", kind=Here, rule="", seed=0, vote=""):
        self.rng, self.names = random.Random(seed), list(names)
        self.nodes = {n: kind(tmp_path / f"{n}.db", n, list(vote or names), rule) for n in self.names}
        self.group = dict.fromkeys(self.names, 0)
        self.late = []                          # messages that will arrive once more: (to, do, args)
        self.folder, self.copies = tmp_path, {}
        self.at, self.acked, self.effects, self.broken, self.count = {}, {}, {}, set(), 0
        self.hear()

    def close(self):
        for node in self.nodes.values():
            node.kill()

    def reach(self, a, b):
        return self.nodes[a].one is not None and self.nodes[b].one is not None and self.group[a] == self.group[b]

    def ask(self, name, do, crash="", **args):
        """One call on one machine, and a look at what it calls settled."""
        if self.nodes[name].one is None:
            return None
        said = self.nodes[name].ask(do, crash, **args)
        if said is not None:
            self.look(name)
        return said.get("said") if said else None

    def look(self, name):
        for n, term, body in self.nodes[name].ask("look")["entries"]:
            if self.at.setdefault(n, (term, body)) != (term, body):
                self.broken.add("one history")

    def state(self, name):
        return self.nodes[name].ask("look") if self.nodes[name].one is not None else {"role": "", "term": -1, "settled": 0, "entries": []}

    def leaders(self):
        return [n for n in self.names if self.state(n)["role"] == LEADS]

    def hear(self):
        """Whoever opened its file asks those in reach what they know (`Voter.back`). Everybody here asks each time, which is
        also what one does that a leader knows by an earlier opening."""
        for name in self.names:
            if self.nodes[name].one is None or (question := self.ask(name, "back")) is None:
                continue
            for other in self.names:
                if other != name and self.reach(name, other) and (answer := self.ask(other, "told", **question)):
                    self.late.append((name, "heard_of", {"answer": answer}))
                    self.ask(name, "heard_of", answer=answer)

    def could(self, name):
        """Whether it would win: what is asked before a term is raised."""
        if (question := self.ask(name, "would_ask")) is None:
            return False
        said = [self.ask(m, "would", **question, hears=self.hears(m)) for m in self.names if m != name and self.reach(name, m)]
        return bool(self.ask(name, "enough", answers=[a for a in said if a]))

    def hears(self, name):
        """A machine that leads, and that it can reach, with the newest term there is among those."""
        return any(self.reach(name, m) and self.state(m)["term"] >= self.state(name)["term"] for m in self.leaders())

    def stand(self, name, crash=""):
        self.hear()
        asked = self.ask(name, "stand", crash)
        for other in self.names if asked else ():
            if other != name and self.reach(name, other):
                self.late.append((other, "asked", asked))
                if answer := self.ask(other, "asked", **asked):
                    self.late.append((name, "answered", {"answer": answer}))
                    self.ask(name, "answered", answer=answer)
        return self.state(name)["role"] == LEADS

    def send(self, name, crash_at=None, crash="", rounds=2):
        """A leader's record to everybody in reach, twice: what the first round finds out, the second sends. ONCE, at times:
        a follower then has an entry and does not know that it is settled, and that was in no schedule here (third read)."""
        for _ in range(rounds):
            for other in self.names:
                if other == name or not self.reach(name, other):
                    continue
                if (sent := self.ask(name, "for_machine", machine=other)) is None:
                    return
                self.late.append((other, "take", sent))
                answer = self.ask(other, "take", crash if other == crash_at else "", **sent)
                if answer:
                    self.late.append((name, "taken", {"answer": answer}))
                    self.ask(name, "taken", answer=answer)

    def write(self, name, action=False, crash_at=None, crash="", rounds=2):
        self.count += 1
        body = {"claim": f"act{self.count}", "by": name} if action else {"row": self.count}
        before = self.state(name)
        n = self.ask(name, "write", crash if crash_at == name else "", body=body)
        if n is None:
            return False
        self.send(name, crash_at, crash, rounds)
        after = self.state(name)
        if after["role"] != LEADS or after["term"] != before["term"] or after["settled"] < n:
            return False                        # its writer is told that it is not known
        self.acked[n] = body
        if action and self.ask(name, "may_run", action=body["claim"]):
            self.effects[body["claim"]] = self.effects.get(body["claim"], 0) + 1
        return True

    def again(self):
        """Every machine that leads looks at every claim there is, as one that took over does."""
        for name in self.leaders():
            for body in [b for _, _, b in self.state(name)["entries"] if "claim" in b]:
                if self.ask(name, "may_run", action=body["claim"]):
                    self.effects[body["claim"]] = self.effects.get(body["claim"], 0) + 1

    def restart(self, name, older=False):
        if self.nodes[name].one is None:
            if older and name in self.copies:
                self.put_back(name)
            self.nodes[name].start()
            self.hear()

    def files(self, name, folder):
        return [folder / f"{name}.db{end}" for end in ("", "-wal", "-shm")]

    def keep_copy(self, name):
        """Of a machine that is dead: its votes file as it is, for `put_back`."""
        (folder := self.folder / f"copy-{name}").mkdir(exist_ok=True)
        for file, copy in zip(self.files(name, self.folder), self.files(name, folder)):
            copy.unlink(missing_ok=True)
            if file.exists():
                shutil.copy(file, copy)
        self.copies[name] = folder

    def put_back(self, name):
        for file, copy in zip(self.files(name, self.folder), self.files(name, self.copies[name])):
            file.unlink(missing_ok=True)
            if copy.exists():
                shutil.copy(copy, file)

    def step(self):
        rng, some = self.rng, self.rng.choice(self.names)
        crash = rng.choice(["inside", "after"])
        what = rng.random()
        if what < .15:
            self.group = {n: rng.randrange(2) for n in self.names}
        elif what < .25:
            self.group = dict.fromkeys(self.names, 0)
        elif what < .45:
            self.stand(some, crash if rng.random() < .1 else "")
        elif what < .75:
            if leads := self.leaders():
                self.write(rng.choice(leads), rng.random() < .4, some if rng.random() < .2 else None, crash, rng.choice((1, 2)))
        elif what < .82:
            self.nodes[some].kill()
            if some not in self.copies or rng.random() < .3:
                self.keep_copy(some)
        elif what < .88:
            self.restart(some)
        elif what < .94:
            # A MACHINE COMES BACK FORGETFUL, AND SOMEBODY ELSE IS OUT OF REACH just then: drawn apart, the two came together
            # in none of 800 schedules. ONE AT A TIME: of two forgetful ones at once nobody promises anything.
            if some in self.copies and all(self.nodes[m].one is not None and not self.state(m)["unheard"] for m in self.names if m != some):
                away = rng.choice([m for m in self.names if m != some])
                if (leads := self.leaders()) and rng.random() < .7:
                    # RIGHT BEFORE, a write that only one other has and that nobody has heard is settled. Left to chance this
                    # was in none of 400 schedules, and is how a stored row went (third read).
                    self.group = {n: int(n == away) for n in self.names}
                    self.write(rng.choice(leads), rounds=1)
                self.nodes[some].kill()
                self.group = {n: int(n == away) for n in self.names}
                self.restart(some, older=True)
                if rng.random() < .5:           # the line is mended first, and it has heard everybody
                    self.group = dict.fromkeys(self.names, 0)
                    self.hear()
                stands = rng.choice([m for m in self.names if m != away])
                if self.stand(stands) and rng.random() < .5:
                    self.write(stands, rounds=1)
        elif what < .96:
            self.hear()
        elif self.late:
            to, do, args = rng.choice(self.late[-60:])
            self.ask(to, do, **args)
        self.again()

    def settle(self):
        """Everybody back, everything joined: somebody leads, and all have one record."""
        for name in self.names:
            self.restart(name)
        self.group = dict.fromkeys(self.names, 0)
        self.hear()
        for _ in range(4 * len(self.names)):
            leads = self.leaders()
            top = max(leads, key=lambda n: self.state(n)["term"], default=None)
            if top is None or any(self.state(n)["term"] > self.state(top)["term"] for n in self.names):
                for name in self.names:
                    if self.stand(name):
                        top = name
                        break
                else:
                    continue
            if self.write(top):
                self.send(top)
                break
        else:
            # A PAUSE IS NO BROKEN PROMISE where somebody has heard of an entry that no file has any more: two machines
            # forgot it, one after the other. It is not «gone and nobody says so».
            heard = [self.state(n) for n in self.names]
            self.broken.add("paused for what is gone" if max(tuple(h["floor"]) for h in heard) > max(tuple(h["last"]) for h in heard)
                            else "nobody can write")
            return
        self.again()
        kept = {n: body for n, _, body in self.state(top)["entries"]}
        if any(kept.get(n) != body for n, body in self.acked.items()):
            self.broken.add("nothing lost")
        if any(times > 1 for times in self.effects.values()):
            self.broken.add("nothing twice")
        if len({json.dumps(self.state(n)["entries"]) for n in self.names}) != 1:
            self.broken.add("one history")


def run(tmp_path, seed, steps=60, **how):
    (folder := tmp_path / f"s{seed}").mkdir()
    world = World(folder, seed=seed, **how)
    try:
        for _ in range(steps):
            world.step()
        world.settle()
        return world.broken, len(world.acked), len(world.effects)
    finally:
        world.close()


# --- the row, by its words ---------------------------------------------------------------


def test_two_machines_never_promote_themselves(tmp_path):
    """Neither side of a split, nor the one that is left, however often it tries: one of two is no majority."""
    world = World(tmp_path, "ab")
    try:
        assert world.stand("a") and world.write("a")
        world.group = {"a": 0, "b": 1}
        assert not any(world.stand("b") for _ in range(20)) and world.leaders() == ["a"]
        assert not world.write("a"), "and the host alone settles nothing either"
        world.nodes["a"].kill()
        assert not any(world.stand("b") for _ in range(20)) and world.leaders() == []
        # TOGETHER AGAIN they go on, with all that was acknowledged.
        world.settle()
        assert world.broken == set()
    finally:
        world.close()


def test_the_same_machine_named_twice_is_one():
    assert [quorum.majority(m) for m in (["a"], ["a", "b"], ["a", "a", "b"], ["a", "b", "c"], "abcd", "abcde")] == [1, 2, 2, 2, 3, 3]


def test_of_three_the_side_with_two_goes_on_and_the_one_alone_settles_nothing(tmp_path):
    world = World(tmp_path)
    try:
        assert world.stand("a") and world.write("a")
        world.group = {"a": 0, "b": 1, "c": 1}
        assert not world.write("a") and world.stand("b") and world.write("b")
        assert sorted(world.leaders()) == ["a", "b"], "the one alone does not know yet; and it cannot do anything"
        assert not world.write("a")
        world.group = dict.fromkeys("abc", 0)
        world.send("b")
        assert world.leaders() == ["b"] and world.broken == set()
        rows = [e[2]["row"] for e in world.state("a")["entries"] if "row" in e[2]]
        assert rows == [1, 3], "what it wrote alone gave way"
    finally:
        world.close()


def test_a_stale_standby_is_not_elected(tmp_path):
    """It was away while rows were acknowledged. Its record would be the session's, without them."""
    world = World(tmp_path)
    try:
        assert world.stand("a") and world.write("a")
        world.group["c"] = 1
        assert world.write("a") and world.write("a")
        world.nodes["a"].kill()
        world.group["c"] = 0
        assert not any(world.stand("c") for _ in range(5)), "b has what it lacks"
        assert world.stand("b") and world.write("b")
        world.settle()
        assert world.broken == set()
    finally:
        world.close()


def test_of_candidates_at_one_moment_one_term_has_one_leader_at_most(tmp_path):
    """Each votes for itself, and then hears the others. Then one stands again."""
    world = World(tmp_path)
    try:
        asked = {n: world.ask(n, "stand") for n in "abc"}
        for to in "abc":
            for n in "abc":
                if n != to:
                    world.ask(n, "answered", answer=world.ask(to, "asked", **asked[n]))
        assert world.leaders() == [], "three candidates, one vote each"
        assert world.stand("b") and world.leaders() == ["b"]
    finally:
        world.close()


def test_a_vote_is_on_the_disk_before_it_is_told(tmp_path):
    """Killed once it has voted, before anybody was told, and started again: it gives that term's vote to nobody else."""
    one = Apart(tmp_path / "c.db", "c", list("abc"))

    def hears_the_others():
        for m in "ab":
            one.ask("heard_of", answer={"from": m, "opening": one.ask("back")["said"]["opening"], "term": 0, "goes": [0, 0],
                                        "members": list("abc"), "had": 0})
    try:
        hears_the_others()
        assert one.ask("asked", "after", term=1, candidate="a", last_term=0, last_n=0) is None
        one.start()
        hears_the_others()
        assert one.ask("asked", term=1, candidate="b", last_term=0, last_n=0)["said"]["given"] is False
        assert one.ask("asked", term=1, candidate="a", last_term=0, last_n=0)["said"]["given"] is True
        # INSIDE ITS WRITE, it has not voted.
        assert one.ask("asked", "inside", term=2, candidate="a", last_term=0, last_n=0) is None
        one.start()
        hears_the_others()
        assert one.ask("asked", term=2, candidate="b", last_term=0, last_n=0)["said"]["given"] is True
    finally:
        one.kill()


def test_an_entry_of_an_earlier_term_is_not_settled_by_its_number(tmp_path):
    """Raft's own example (its figure 8): a majority has it, and a later leader without it can still win."""
    a, b = (voter(tmp_path / f"{n}.db", n, "abc", "vouches") for n in "ab")
    try:
        a.stand()
        a.answered({"term": 1, "from": "b", "given": True})
        lone = a.write({"row": 1})
        a.role = "follows"
        a.stand()                               # leads again at term 2, by c's vote
        a.answered({"term": 2, "from": "c", "given": True})
        sent = a.for_machine("b")
        old = {**sent, "entries": [e for e in sent["entries"] if e[0] <= lone]}
        assert a.taken(b.take(**old)) == 0, "of term 1, on two of three, and not settled"
        assert a.taken(b.take(**a.for_machine("b"))) == a.last()[1], "with the first of its own term, all of it is"
    finally:
        a.close()
        b.close()


def test_the_machines_that_vote_change_by_one_and_one_change_at_a_time(tmp_path):
    world = World(tmp_path, "abc")
    try:
        assert world.stand("a") and world.write("a")
        a = world.nodes["a"]
        assert a.ask("write", body={"members": ["a"]}) == {"refused": "one_at_a_time"}
        assert "said" in a.ask("write", body={"members": ["a", "b"]})
        assert a.ask("write", body={"members": ["a", "b", "d"]}) == {"refused": "change_under_way"}
        world.group["c"] = 1
        world.send("a")
        assert "said" in a.ask("write", body={"members": ["a"]}), "once the first is settled"
        assert world.nodes["c"].ask("stand") == {"said": {"term": 2, "candidate": "c", "last_term": 1, "last_n": 2}}
        assert not world.stand("c"), "it does not know that it is out, and nobody votes for it"
    finally:
        world.close()


def test_a_machine_just_let_in_can_lead_though_a_voter_has_not_heard_of_it(tmp_path):
    """a and b vote; a lets c in, settled by a and c; a is lost. b does not know c and refused it, c refused b, whose
    record is behind: two of three were there, and nobody could ever be elected."""
    world = World(tmp_path, "abc", vote="ab")
    try:
        assert world.stand("a") and world.write("a")
        assert world.nodes["c"].ask("stand") == {"refused": "not_a_voter"}
        world.group["b"] = 1
        assert "said" in world.nodes["a"].ask("write", body={"members": ["a", "b", "c"]})
        world.send("a")
        assert world.state("a")["settled"] == 3, "by the two that have it, of three"
        world.nodes["a"].kill()
        world.group["b"] = 0
        assert not world.stand("b"), "its record is behind"
        assert world.stand("c") and world.write("c")
        world.settle()
        assert world.broken == set()
    finally:
        world.close()


def test_one_process_has_a_voters_file(tmp_path):
    """Two led one term, and each was told to carry out the same action."""
    one = Apart(tmp_path / "a.db", "a", ["a"])
    try:
        assert one.ask("stand")["said"]["term"] == 1 and one.ask("look")["role"] == LEADS
        with pytest.raises(Refused) as no:
            Voter(tmp_path / "a.db", "a")
        assert no.value.code == "held_elsewhere"
        one.kill()                              # and a killed one leaves nothing behind that would keep it shut
        Voter(tmp_path / "a.db", "a").close()
    finally:
        one.kill()


def test_a_voter_whose_file_is_gone_does_not_vote_again(tmp_path):
    path = tmp_path / "c.db"
    Voter.enrol(path, "c", "abc").close()
    one = Voter(path, "c", vouched=True)
    assert one.asked(5, "a", 0, 0)["given"]
    one.close()
    with pytest.raises(Refused) as no:
        Voter.enrol(path, "c", "abc")
    assert no.value.code == "enrolled_already"
    with pytest.raises(Refused) as no:
        Voter(path, "b")
    assert no.value.code == "not_this_machine"
    for left in tmp_path.glob("c.db*"):
        left.unlink()
    for empty in (False, True):
        if empty:
            path.touch()
        with pytest.raises(Refused) as no:
            Voter(path, "c")
        assert no.value.code == "no_record" and (path.exists() is empty), "and asking made none"


# --- a healthy leader, and a file from a backup -----------------------------------------------


def test_whoever_keeps_standing_ends_no_healthy_leaders_term(tmp_path):
    """A standby that is behind, or one that was taken out, raised the term each time, and the leader gave way: the session
    was paused for as long as it went on standing."""
    world = World(tmp_path)
    try:
        assert world.stand("a") and world.write("a")
        world.group["c"] = 1
        assert world.write("a")
        world.group["c"] = 0
        term = world.state("a")["term"]
        assert not any(world.could(m) for m in "bc" for _ in range(5)), "b could win, and hears a leader"
        # AND ONE THAT DOES NOT ASK FIRST gets no vote and takes nobody along.
        rude = world.ask("c", "stand")
        for m in "ab":
            assert world.ask(m, "asked", **rude, hears=True) == {"term": term, "from": m, "given": False}
        world.group["c"] = 1                    # for its term is higher now, and its answer to an entry would say so
        assert world.state("a")["term"] == term and world.write("a") and world.leaders() == ["a"]
        # WITHOUT THAT RULE the same request ends it: what it is against.
        world.ask("a", "asked", **rude)
        assert world.leaders() == []
        world.group["c"] = 0
        world.nodes["a"].kill()
        assert world.could("b") and any(world.stand("b") for _ in range(2)), "and with the leader gone the one that has everything can"
    finally:
        world.close()


def _acknowledged_by_a_and_c_and_then_a_is_put_back(tmp_path, rule=""):
    world = World(tmp_path, rule=rule)
    assert world.stand("c") and world.write("c")
    world.nodes["a"].kill()
    world.keep_copy("a")
    world.restart("a")
    world.group["b"] = 1
    assert world.write("c"), "by a and c"
    world.nodes["a"].kill()
    return world


def test_an_older_copy_of_a_voters_file_elects_nobody_who_lacks_what_it_forgot(tmp_path):
    """a had the row on its disk, and that was half of what made it stored. Put back from a copy it no longer knew, and gave
    its vote to b, which never had the row."""
    world = _acknowledged_by_a_and_c_and_then_a_is_put_back(tmp_path)
    try:
        world.group = {"a": 0, "b": 0, "c": 1}
        world.restart("a", older=True)
        assert world.state("a")["unheard"] == ["c"]
        assert not world.stand("b") and not world.stand("a"), "c has not been heard"
        world.group = dict.fromkeys("abc", 0)
        world.hear()
        assert world.state("a")["unheard"] == [] and not world.stand("b"), "a knows what is settled, though it does not have it"
        world.settle()
        assert world.broken == set()
    finally:
        world.close()


def test_with_the_older_copy_believed_the_row_is_lost(tmp_path):
    """The control of the test above."""
    world = _acknowledged_by_a_and_c_and_then_a_is_put_back(tmp_path, "vouches")
    try:
        world.group = {"a": 0, "b": 0, "c": 1}
        world.restart("a", older=True)
        assert world.stand("b") and world.write("b")
        world.settle()
        assert "nothing lost" in world.broken or "one history" in world.broken
    finally:
        world.close()


def test_a_vote_that_a_file_has_forgotten_is_not_given_again(tmp_path):
    """c voted for a in a term, and its file was put back from before that. In the same term it has voted, whoever asks."""
    paths = {n: tmp_path / f"{n}.db" for n in "abc"}
    for n, path in paths.items():
        Voter.enrol(path, n, "abc").close()
    shutil.copy(paths["c"], tmp_path / "copy.db")
    a, b, c = (Voter(paths[n], n, vouched=True) for n in "abc")
    try:
        a.answered(c.asked(**a.stand()))
        assert a.role == LEADS and a.term == 1
        c.close()
        for left in tmp_path.glob("c.db*"):
            left.unlink()
        shutil.copy(tmp_path / "copy.db", paths["c"])
        c = Voter(paths["c"], "c")
        early = a.told(**c.back())
        assert not c.heard_of(b.told(**c.back())), "a has not been heard"
        asked = b.stand()
        assert asked["term"] == 1 and not c.asked(**asked)["given"]
        assert c.heard_of(early) and not c.asked(**asked)["given"], "two leaders of one term"
        c.close()
        c = Voter(paths["c"], "c")
        assert not c.heard_of(early) and c.unheard == {"a", "b"}, "an answer to an earlier opening says nothing of this one"
    finally:
        for one in (a, b, c):
            one.close()


def test_the_price_with_one_machine_lost_another_that_starts_again_stops_the_session(tmp_path):
    """Said in the page and meant: until the lost one is back, or a person says that nothing was put back."""
    world = World(tmp_path)
    try:
        assert world.stand("a") and world.write("a")
        world.nodes["b"].kill()
        assert world.write("a"), "one lost, and the two others go on"
        world.nodes["c"].kill()
        world.restart("c")
        assert not world.write("a") and world.state("c")["unheard"] == ["b"]
        world.nodes["c"].kill()
        c = Voter(tmp_path / "c.db", "c", vouched=True)
        assert not c.unheard
        c.close()
        world.restart("b")
        world.restart("c")
        assert world.write("a")
        world.settle()
        assert world.broken == set()
    finally:
        world.close()


def test_a_votes_file_that_is_damaged_is_refused_in_words(tmp_path):
    for n, spoil in enumerate((lambda data: data[: len(data) // 2 + 100], lambda data: data.replace(b'["a"]', b'["a"['), lambda data: b"no database" * 900)):
        path = tmp_path / f"{n}.db"
        Voter.enrol(path, "a", "a").close()
        whole = path.read_bytes()
        assert spoil(whole) != whole
        path.write_bytes(spoil(whole))
        with pytest.raises(Refused) as no:
            Voter(path, "a")
        assert no.value.code in ("unreadable", "no_record")


def test_what_a_voter_answers_is_on_the_disk_and_not_on_its_way(tmp_path):
    """No kill of a process can show it: with this taken out every other test here still passed (second read, S3)."""
    Voter.enrol(tmp_path / "a.db", "a", "a").close()
    one = Voter(tmp_path / "a.db", "a")
    try:
        assert [one.db.execute(f"PRAGMA {what}").fetchone()[0] for what in ("synchronous", "fullfsync", "journal_mode")] == [2, 1, "wal"]
    finally:
        one.close()


def _only_the_settled(monkeypatch):
    """The rule as it was: a machine tells one that comes back what it calls settled, and no more."""
    real = Voter.told

    def told(self, who, opening):
        return {**real(self, who, opening), "goes": [self._term_at(self.settled) or 0, self.settled]}
    monkeypatch.setattr(Voter, "told", told)


def _the_leader_forgets(tmp_path):
    """a stores a row with c, and c has not heard that it is settled. a is put back, and all three are connected."""
    world = World(tmp_path)
    assert world.stand("a") and world.write("a")
    world.nodes["a"].kill()
    world.keep_copy("a")
    world.restart("a")
    assert world.stand("a") and world.write("a")
    world.group["b"] = 1
    assert world.write("a", rounds=1) and world.state("c")["settled"] < world.state("c")["last"][1]
    world.nodes["a"].kill()
    world.group = dict.fromkeys("abc", 0)
    world.restart("a", older=True)
    return world


def _one_after_the_other(tmp_path):
    """c is put back and hears everybody; before it is brought up, a, which leads, is put back too, and hears everybody."""
    world = World(tmp_path)
    assert world.stand("a") and world.write("a")
    for name in "ac":
        world.nodes[name].kill()
        world.keep_copy(name)
        world.restart(name)
    assert world.stand("a") and world.write("a")
    world.group["b"] = 1
    assert world.write("a")
    world.group = dict.fromkeys("abc", 0)
    for name in "ca":
        world.nodes[name].kill()
        world.restart(name, older=True)
        assert world.state(name)["unheard"] == []
    return world


@pytest.mark.parametrize("case, ends", [(_the_leader_forgets, set()), (_one_after_the_other, {"paused for what is gone"})],
                         ids=["the leader forgets", "one after the other"])
def test_what_was_stored_is_never_gone_with_nobody_saying_so(tmp_path, monkeypatch, case, ends):
    """Third read, both run by it: b, which never had the row, was elected, and the row was in none of three equal files. In
    the second no file has it any more; the session waits then, for good, and that is said."""
    for broken_rule in (False, True):
        (folder := tmp_path / str(broken_rule)).mkdir()
        with monkeypatch.context() as patch:
            if broken_rule:
                _only_the_settled(patch)
            world = case(folder)
            try:
                assert any(world.stand("b") and world.write("b") for _ in range(3)) is broken_rule
                world.settle()
                assert "nothing lost" in world.broken if broken_rule else world.broken == ends, world.broken
            finally:
                world.close()


def test_an_answer_from_before_a_machine_was_put_back_counts_no_more(tmp_path):
    """c took the row and said so, died, was put back and heard everybody; then its old answer arrived, and a called the row
    stored that only a had (third read)."""
    world = World(tmp_path)
    try:
        assert world.stand("a") and world.write("a")
        world.nodes["c"].kill()
        world.keep_copy("c")
        world.restart("c")
        assert world.write("a")
        world.group["b"] = 1
        n = world.ask("a", "write", body={"row": "x"})
        late = world.ask("c", "take", **world.ask("a", "for_machine", machine="c"))
        assert late["took"] and late["has"] == n
        world.nodes["c"].kill()
        world.group = dict.fromkeys("abc", 0)
        world.restart("c", older=True)
        world.ask("a", "taken", answer=late)
        assert world.state("a")["settled"] < n, "it is on one disk"
        world.settle()
        assert world.broken == set() and world.state("c")["settled"] >= n, "and stored once c has it again"
    finally:
        world.close()


def test_an_earlier_question_that_arrives_late_does_not_shut_a_machine_out(tmp_path):
    """c was started twice while a was held up, and a took its two questions in the wrong order. It counted no answer of c's
    from then on: with b lost, two healthy machines stored nothing until one of them was started again (fourth read)."""
    world = World(tmp_path)
    try:
        assert world.stand("a") and world.write("a")
        early = world.ask("c", "back")
        world.nodes["c"].kill()
        world.restart("c")
        world.ask("a", "told", **early)
        world.group["b"] = 1
        assert not world.write("a"), "a knows c by its earlier opening"
        world.ask("a", "told", **world.ask("c", "back"))
        assert world.nodes["c"].one.asks_again == {"a"}, "and c was told so by what a sent"
        world.send("a")
        assert world.state("a")["settled"] == world.state("a")["last"][1]
        world.settle()
        assert world.broken == set()
    finally:
        world.close()


def test_what_a_machine_has_heard_outlives_its_next_restart(tmp_path):
    """The floor was in memory: c, put back, had heard of a row, was only started again beside a that had forgotten it by
    then, and neither knew of it any more."""
    world = _one_after_the_other(tmp_path)
    try:
        for name in "caca":
            world.nodes[name].kill()
            world.restart(name)
        assert not any(world.stand(m) for m in "abc" for _ in range(3))
    finally:
        world.close()


@pytest.mark.parametrize("cut", [1, 300, 4200, 20000], ids=lambda n: f"{n} bytes")
def test_a_record_whose_end_was_torn_off_elects_nobody_who_lacks_it(tmp_path, cut):
    """What a power cut leaves of a write that never got to the disk whole, or of a disk that said it had it and had not.
    a had told c that it has the row; its log ends in the middle now. SQLite drops what does not add up, and a is then as
    one put back from a copy: it knows less than it said, and does not know that."""
    world = World(tmp_path, kind=Apart)
    try:
        assert world.stand("c") and world.write("c")
        world.group["b"] = 1
        assert all(world.write("c") for _ in range(3)), "by a and c"
        had = world.state("a")
        world.nodes["a"].kill()
        log = tmp_path / "a.db-wal"
        with open(log, "r+b") as file:
            file.truncate(max(0, log.stat().st_size - cut))
        world.group = {"a": 0, "b": 0, "c": 1}
        world.restart("a")
        now = world.state("a")
        assert now["settled"] < had["settled"] or len(now["entries"]) < len(had["entries"]), "else nothing was torn"
        assert not any(world.stand("b") for _ in range(3)), "c has not been heard"
        world.group = dict.fromkeys("abc", 0)
        world.hear()
        assert not any(world.stand("b") for _ in range(3)), "and a knows by now what c calls settled"
        world.settle()
        assert world.broken == set()
    finally:
        world.close()


# --- X0.7's three properties ----------------------------------------------------------------


def test_no_schedule_breaks_a_promise(tmp_path):
    seen = [run(tmp_path, seed) for seed in range(150)]
    paused = [seed for seed, (broken, *_) in enumerate(seen) if broken == {"paused for what is gone"}]
    print(f"\n{len(paused)} of {len(seen)} ended in a pause for an entry that no file has")
    assert [(seed, sorted(broken)) for seed, (broken, *_) in enumerate(seen) if broken and seed not in paused] == []
    assert len(paused) < 15
    assert sum(acked for _, acked, _ in seen) > 500 and sum(ran for *_, ran in seen) > 50, "too little happened to say anything"


def test_nor_with_three_processes_that_are_killed(tmp_path):
    seen = [run(tmp_path, seed, 40, kind=Apart) for seed in range(1000, 1010)]
    assert [(seed, sorted(broken)) for seed, (broken, *_) in enumerate(seen, 1000) if broken] == []
    assert sum(acked for _, acked, _ in seen) > 10


@pytest.mark.parametrize("rule", ["blind", "forgets", "vouches", "settled"])
def test_with_one_rule_taken_out_the_checks_see_it(tmp_path, rule):
    """`blind`: a voter does not ask how far a candidate's record goes. `forgets`: a vote does not outlive a restart.
    `vouches`: a file that was put back from a copy is believed as it stands.
    `settled`: one that comes back is told what the others call settled, and not how far their records go."""
    for seed in range(400):
        broken, *_ = run(tmp_path, seed, rule=rule)
        if broken - {"nobody can write", "paused for what is gone"}:
            return
    pytest.fail("400 schedules, and nothing was seen: the checks see nothing")


# --- and nothing in collab uses it -------------------------------------------------------------------


def test_nothing_in_collab_reaches_it():
    """The owner's word for 2.5.0: no switch, and no side door."""
    with pytest.raises(Refused) as no:
        quorum.promote("s_test")
    assert no.value.code == "quorum_unproven"
    # THE RECORD BESIDE IT is reached by nothing either: a store is given one by its caller, and nobody gives it.
    # Read as Python and not line by line: an import over several lines is in use here, and so is a call.
    import ast

    def reaches(tree, module="ordered"):
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)) and module in {
                    part for name in [getattr(node, "module", None) or "", *(a.name for a in node.names)] for part in name.split(".")}:
                return True
            if isinstance(node, ast.Call):
                called = getattr(node.func, "attr", getattr(node.func, "id", ""))
                if called == "import_module" and any(module in str(getattr(a, "value", "")) for a in node.args):
                    return True
                if called == "Store" and (len(node.args) > 1 or any(k.arg in ("record", None) for k in node.keywords)):
                    return True
        return False
    for walked_past in ("from . import (\n    a,\n    ordered,\n)", "Store(\n    p,\n    record=r)", "module.Store(p, r)", "import collab.server.ordered as o"):
        assert reaches(ast.parse(walked_past)), walked_past
    assert reaches(ast.parse("from .quorum import (\n    LEADS,\n)"), "quorum")
    sources = {str(p.relative_to(SRC)): p.read_text(encoding="utf-8") for p in SRC.rglob("*.py")}
    names = {name for name, text in sources.items() if reaches(ast.parse(text), "quorum") or re.search(r"no_quorum|COLLAB_\w*(QUORUM|PROMOT)", text)}
    assert names == {"server/quorum.py", "server/ordered.py"}, names
    reach = {str(p.relative_to(SRC)) for p in SRC.rglob("*.py") if reaches(ast.parse(p.read_text(encoding="utf-8")))}
    assert reach == set(), reach
    from collab.server.permissions import MATRIX
    assert not re.search(r"quorum|promot", (SRC / "runtime_settings.py").read_text(encoding="utf-8"), re.I)
    assert MATRIX["standby.promote"] == ("deferred", "deferred")
