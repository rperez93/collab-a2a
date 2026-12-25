"""Who may write a session of several voting machines (H6.5): the rules of `server/quorum.py`, on real files.

«Two machines never promote themselves», with a partition, a stale standby and simultaneous candidates, as the plan
names them. And X0.7's three properties, which a model held before (benchmarks/recovery_model.py), held here of the
code: one history, nothing acknowledged is lost, no action twice. On seeded schedules of splits, crashes inside a
write and between a write and its answer, restarts, candidates at any moment, and messages that arrive again later.

IN THREE PROCESSES that are killed, for some schedules; in this one, with files that wait for no disk, for many more.
Two controls take one rule out each and must fail, or the checks see nothing.

NOT SHOWN: three computers, their disks and clocks, a tunnel, a power cut. And nothing here is switched on.
"""
from __future__ import annotations

import json
import os
import random
import re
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
    # A FILE THAT IS THERE IS OPENED; one that is not is made once, by whoever set the machines up.
    one = One(path, me) if Path(path).exists() else One.enrol(path, me, members)
    if rule == "forgets":
        # IF IT IS THERE: the file is made once, and one opened again after a crash has no such trigger any more.
        one.db.executescript("DROP TRIGGER IF EXISTS vote_is_given_once; UPDATE vote SET voted=''")
    if rule == "blind":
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
        return {"role": one.role, "term": one.term, "settled": one.settled, "entries": one.entries(0, one.settled)}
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
        self.at, self.acked, self.effects, self.broken, self.count = {}, {}, {}, set(), 0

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

    def stand(self, name, crash=""):
        asked = self.ask(name, "stand", crash)
        for other in self.names if asked else ():
            if other != name and self.reach(name, other):
                self.late.append((other, "asked", asked))
                if answer := self.ask(other, "asked", **asked):
                    self.late.append((name, "answered", {"answer": answer}))
                    self.ask(name, "answered", answer=answer)
        return self.state(name)["role"] == LEADS

    def send(self, name, crash_at=None, crash=""):
        """A leader's record to everybody in reach, twice: what the first round finds out, the second sends."""
        for _ in range(2):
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

    def write(self, name, action=False, crash_at=None, crash=""):
        self.count += 1
        body = {"claim": f"act{self.count}", "by": name} if action else {"row": self.count}
        before = self.state(name)
        n = self.ask(name, "write", crash if crash_at == name else "", body=body)
        if n is None:
            return False
        self.send(name, crash_at, crash)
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

    def restart(self, name):
        if self.nodes[name].one is None:
            self.nodes[name].start()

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
                self.write(rng.choice(leads), rng.random() < .4, some if rng.random() < .2 else None, crash)
        elif what < .82:
            self.nodes[some].kill()
        elif what < .92:
            self.restart(some)
        elif self.late:
            to, do, args = rng.choice(self.late[-60:])
            self.ask(to, do, **args)
        self.again()

    def settle(self):
        """Everybody back, everything joined: somebody leads, and all have one record."""
        for name in self.names:
            self.restart(name)
        self.group = dict.fromkeys(self.names, 0)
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
            self.broken.add("nobody can write")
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
        world.nodes["c"].kill()
        assert world.write("a") and world.write("a")
        world.nodes["a"].kill()
        world.restart("c")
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
    try:
        assert one.ask("asked", "after", term=1, candidate="a", last_term=0, last_n=0) is None
        one.start()
        assert one.ask("asked", term=1, candidate="b", last_term=0, last_n=0)["said"]["given"] is False
        assert one.ask("asked", term=1, candidate="a", last_term=0, last_n=0)["said"]["given"] is True
        # INSIDE ITS WRITE, it has not voted.
        assert one.ask("asked", "inside", term=2, candidate="a", last_term=0, last_n=0) is None
        one.start()
        assert one.ask("asked", term=2, candidate="b", last_term=0, last_n=0)["said"]["given"] is True
    finally:
        one.kill()


def test_an_entry_of_an_earlier_term_is_not_settled_by_its_number(tmp_path):
    """Raft's own example (its figure 8): a majority has it, and a later leader without it can still win."""
    a, b = (voter(tmp_path / f"{n}.db", n, "abc") for n in "ab")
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
    one = Voter.enrol(path, "c", "abc")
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


# --- X0.7's three properties ----------------------------------------------------------------


def test_no_schedule_breaks_a_promise(tmp_path):
    seen = [run(tmp_path, seed) for seed in range(150)]
    assert [(seed, sorted(broken)) for seed, (broken, *_) in enumerate(seen) if broken] == []
    assert sum(acked for _, acked, _ in seen) > 500 and sum(ran for *_, ran in seen) > 50, "too little happened to say anything"


def test_nor_with_three_processes_that_are_killed(tmp_path):
    seen = [run(tmp_path, seed, 40, kind=Apart) for seed in range(1000, 1006)]
    assert [(seed, sorted(broken)) for seed, (broken, *_) in enumerate(seen, 1000) if broken] == []
    assert sum(acked for _, acked, _ in seen) > 10


@pytest.mark.parametrize("rule", ["blind", "forgets"])
def test_with_one_rule_taken_out_the_checks_see_it(tmp_path, rule):
    """`blind`: a voter does not ask how far a candidate's record goes. `forgets`: a vote does not outlive a restart."""
    for seed in range(400):
        broken, *_ = run(tmp_path, seed, rule=rule)
        if broken - {"nobody can write"}:
            return
    pytest.fail("400 schedules, and nothing was seen: the checks see nothing")


# --- and nothing of it is on -------------------------------------------------------------------


def test_nothing_in_collab_reaches_it_and_nothing_switches_it_on():
    """The owner's word for 2.5.0: no switch, and no side door."""
    with pytest.raises(Refused) as no:
        quorum.promote("s_test")
    assert no.value.code == "quorum_unproven"
    names = {str(p.relative_to(SRC)) for p in SRC.rglob("*.py") if re.search(
        r"^\s*(from|import)\s[^\n]*\bquorum\b|import_module\([^\n]*quorum|no_quorum|COLLAB_\w*(QUORUM|PROMOT)", p.read_text(encoding="utf-8"), re.M)}
    assert names == {"server/quorum.py", "server/ordered.py"}, names
    # THE RECORD BESIDE IT is reached by nothing either: a store is given one by its caller, and nobody gives it.
    # Read as Python and not line by line: an import over several lines is in use here, and so is a call.
    import ast

    def reaches(tree):
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)) and "ordered" in {
                    part for name in [getattr(node, "module", None) or "", *(a.name for a in node.names)] for part in name.split(".")}:
                return True
            if isinstance(node, ast.Call):
                called = getattr(node.func, "attr", getattr(node.func, "id", ""))
                if called == "import_module" and any("ordered" in str(getattr(a, "value", "")) for a in node.args):
                    return True
                if called == "Store" and (len(node.args) > 1 or any(k.arg in ("record", None) for k in node.keywords)):
                    return True
        return False
    for walked_past in ("from . import (\n    a,\n    ordered,\n)", "Store(\n    p,\n    record=r)", "module.Store(p, r)", "import collab.server.ordered as o"):
        assert reaches(ast.parse(walked_past)), walked_past
    reach = {str(p.relative_to(SRC)) for p in SRC.rglob("*.py") if reaches(ast.parse(p.read_text(encoding="utf-8")))}
    assert reach == set(), reach
    from collab.server.permissions import MATRIX
    assert not re.search(r"quorum|promot", (SRC / "runtime_settings.py").read_text(encoding="utf-8"), re.I)
    assert MATRIX["standby.promote"] == ("deferred", "deferred")
