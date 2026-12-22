"""Which way of surviving a lost host keeps its promises (plan X0.7).

The plan offers four ways for a session to outlive its host and forbids
choosing one by argument: «do not invent a timeout-based election», and
automatic promotion stays off unless a design is shown to keep one history,
lose no acknowledged write and repeat no external action. This is that
showing, as a model: small, deterministic, and run over thousands of seeded
schedules of the events the plan names – partitions (asymmetric splits
included, since any grouping is drawn), clock jumps (a timeout may fire at any
moment, whatever the host is doing), a restart with stale state, a crash at
each point of a write and of a handoff, a competing candidate, restoration.

    timeout          a standby that stops hearing the host promotes itself
                     with the next term; the larger term wins on reunion.
                     Here because it is what a first attempt looks like.
    handoff          planned handoff only (plan 4.11, flow 1): freeze, catch
                     up, durably relinquish, one target-bound grant – each a
                     step of its own, so a write, a crash or a split can fall
                     between any two. Nothing is promoted on a timeout; a lost
                     host means a pause.
    backup           one asynchronous copy; an operator promotes it when the
                     host is gone. The returning host is fenced only if it
                     can be reached.
    majority         three voting copies, persistent votes, a write
                     acknowledged only when a majority holds it, a leader
                     chosen only by a majority that has seen its log.

Two controls show the checks can see a fault: «blind» is the majority design
with one voting rule removed, «nofreeze» the handoff without its freeze. Both
must fail.

And, for the two designs that survive, with and without the dispatch claim:
an external action is executed only after a record «this term is about to
run it» is itself durable under the design's own rule, and an action claimed
but not recorded done is never run again – it is «uncertain» and a person or
the receiver settles it.

Three properties are checked on every schedule:

    one history      no two machines ever acknowledged different rows at the
                     same position
    nothing lost     every write a client was told is stored is in the record
                     the session ends up with
    nothing twice    no external action took effect more than once

and one cost is counted: schedules that END with nobody able to write, after
every machine is back and every link restored (a pause no restoration lifts
would be a design fault; a pause during the trouble is the design working).

WHAT THIS IS NOT. It is a model of the rules, not a test of an implementation:
collab has no replication (H6.2) and no authority record (H6.1) yet. Messages
are exchanged whole between machines that can reach each other; a crash falls
between steps, not inside one. A design that fails here fails; a design that
passes here has passed a model, and an implementation of it must be held to
the same three properties against the real store before automatic promotion
is switched on (plan 4.11, «automatic mode acceptance gate»).

    python3 benchmarks/recovery_model.py                # the table
    python3 benchmarks/recovery_model.py --schedules 20000
    python3 benchmarks/recovery_model.py --show timeout:7   # one schedule, step by step
    python3 benchmarks/recovery_model.py --fence-cost       # the price of fencing every write
"""
from __future__ import annotations

import argparse
import json
import random
import time

NODES = (0, 1, 2)
MAJORITY = 2
#: Events per schedule. Long enough for a handoff to be interrupted, resumed
#: and followed by a second fault; the violation counts stop moving well
#: before this (see --steps to try others).
STEPS = 60


class Node:
    def __init__(self, ident: int) -> None:
        self.id = ident
        self.alive = True
        # --- durable: survives a crash -----------------------------------
        self.term = 1
        self.log: list[tuple[int, str]] = []    # (term, row id)
        self.role = "host" if ident == 0 else "standby"
        self.voted: dict[int, int] = {}         # term -> candidate (majority)
        self.frozen = False                     # handoff: no new writes
        self.grant: tuple[int, int] | None = None   # handoff: (term, target)
        # --- volatile: lost in a crash ---------------------------------------
        self.checked = False                    # handoff: the checkpoint was verified

    def has(self, row: str) -> bool:
        return any(stored == row for _, stored in self.log)


class World:
    def __init__(self, design: str, claim: bool, seed: int, trace: bool = False) -> None:
        # «blind» is the control: the majority design with ONE rule removed
        # (a voter no longer asks whether the candidate has seen its record).
        # It must fail, or the checks below see nothing.
        self.blind = design == "blind"
        # «nofreeze» is the handoff's control: the same flow without its
        # first step. It must lose acknowledged rows, or the freeze does
        # nothing the model can see.
        self.nofreeze = design == "nofreeze"
        design = "majority" if self.blind else "handoff" if self.nofreeze else design
        self.design, self.claim = design, claim
        self.elections = self.handoffs = 0
        self.rng = random.Random(seed)
        self.nodes = [Node(i) for i in NODES]
        self.group = {i: 0 for i in NODES}      # machines in one group reach each other
        self.acked: dict[int, set[str]] = {}    # position -> rows acknowledged there
        self.acked_rows: set[str] = set()
        self.effects: dict[str, int] = {}
        self.actions: list[str] = []            # rows that ask for an external action
        self.counter = 0
        self.broken: set[str] = set()
        self.uncertain = 0
        self.trace: list[str] | None = [] if trace else None

    # --- helpers -----------------------------------------------------------
    def say(self, text: str) -> None:
        if self.trace is not None:
            self.trace.append(text)

    def reach(self, a: Node, b: Node) -> bool:
        return a.alive and b.alive and self.group[a.id] == self.group[b.id]

    def peers(self, node: Node) -> list[Node]:
        members = self.nodes if self.design == "majority" else self.nodes[:2]
        return [other for other in members if other is not node and self.reach(node, other)]

    def members(self) -> list[Node]:
        return self.nodes if self.design == "majority" else self.nodes[:2]

    def acknowledge(self, node: Node, upto: int | None = None) -> None:
        """Record what ``node`` told a client is stored, and check one history."""
        for position, (_, row) in enumerate(node.log[:upto]):
            seen = self.acked.setdefault(position, set())
            seen.add(row)
            if len(seen) > 1:
                self.broken.add("one history")
        self.acked_rows.update(row for _, row in node.log[:upto])

    def crashes_here(self, node: Node, where: str) -> bool:
        """One chance in twelve that the machine dies at this point of a step."""
        if self.rng.random() < 1 / 12:
            node.alive = False
            self.say(f"  crash of {node.id} {where}")
            return True
        return False

    # --- a write -----------------------------------------------------------
    def store(self, node: Node, row: str) -> bool:
        """Store one row under the design's rule. True when it was acknowledged."""
        node.log.append((node.term, row))
        self.say(f"store {row} at {node.id} (term {node.term})")
        if self.crashes_here(node, "after storing, before copying"):
            return False
        if self.design == "majority":
            holders = 1
            for peer in self.peers(node):
                if peer.term > node.term:        # a newer leader exists: stand down
                    node.role = "standby"
                    self.say(f"  {node.id} learns term {peer.term} and stands down")
                    return False
                peer.term, peer.log = node.term, list(node.log)
                if peer.role == "host":
                    peer.role = "standby"
                holders += 1
            if holders < MAJORITY:
                self.say("  no majority: not acknowledged")
                return False
        else:
            # timeout / backup: the copy is sent when it can be and never
            # waited for. handoff: the standby is kept current while reachable
            # but the acknowledgement does not wait for it either – only a
            # handoff requires equality.
            for peer in self.peers(node):
                if peer.term <= node.term and peer.role != "host":
                    if self.design == "backup" and self.rng.random() < 0.5:
                        continue                 # the asynchronous copy lags
                    peer.term, peer.log = node.term, list(node.log)
        if self.crashes_here(node, "after copying, before answering"):
            return False
        self.acknowledge(node)
        return True

    def write(self, node: Node, action: bool = False) -> None:
        if not node.alive or node.role != "host" or node.frozen:
            return
        self.counter += 1
        row = f"{'a' if action else 'w'}{self.counter}"
        if self.store(node, row) and action:
            self.actions.append(row)

    # --- an external action -------------------------------------------------
    def dispatch(self, node: Node) -> None:
        """Run one outstanding action.

        With the claim: «term T is about to run it» is stored FIRST, as a row
        of the same record under the same rule as any write – so whoever holds
        authority next holds the claim too – and an action that is claimed and
        not recorded done is never run again by anybody. Without it: an action
        is outstanding until it is recorded done, which is what a first
        attempt does.
        """
        if not node.alive or node.role != "host" or node.frozen:
            return
        pending = [row for row in self.actions
                   if node.has(row) and not node.has("done:" + row)
                   and (not self.claim or not node.has("claim:" + row))]
        if not pending:
            return
        row = pending[0]
        if self.claim and not self.store(node, "claim:" + row):
            return                               # not durable under the rule: do not run
        if not node.alive:
            return
        self.effects[row] = self.effects.get(row, 0) + 1
        self.say(f"action {row} RUN by {node.id} (term {node.term})")
        if self.effects[row] > 1:
            self.broken.add("nothing twice")
        if self.crashes_here(node, f"after running {row}, before recording it"):
            return
        self.store(node, "done:" + row)

    # --- the designs' own moves ----------------------------------------------
    def timeout(self, node: Node) -> None:
        """The clock says the host is gone. It may be wrong."""
        if not node.alive or node.role == "host":
            return
        if self.design == "timeout":
            node.term += 1
            node.role = "host"
            self.say(f"timeout: {node.id} promotes itself to term {node.term}")
        elif self.design == "majority":
            term = max(n.term for n in [node] + self.peers(node)) + 1
            last = lambda n: (n.log[-1][0] if n.log else 0, len(n.log))
            votes = 1
            node.term, node.voted[term] = term, node.id
            for peer in self.peers(node):
                if term not in peer.voted and (self.blind or last(node) >= last(peer)):
                    peer.voted[term], peer.term = node.id, term
                    if peer.role == "host":
                        peer.role = "standby"
                    votes += 1
            if votes >= MAJORITY:
                node.role = "host"
                self.elections += 1
                self.say(f"election: {node.id} leads term {term} with {votes} votes")
                # Its first act: bring its voters to its log. Rows it holds
                # from earlier terms count as stored only once a row of ITS
                # term is on a majority – so write one before answering for them.
                self.write(node)

    def operator_promotes(self, node: Node) -> None:
        """backup: a person decides the host is gone and promotes the copy."""
        host = self.nodes[0]
        if self.design != "backup" or not node.alive or node.role == "host" or self.reach(node, host):
            return
        node.term += 1
        node.role = "host"
        self.say(f"operator promotes {node.id} to term {node.term}")

    def handoff(self) -> None:
        """Flow 1, ONE STEP PER EVENT: freeze, checkpoint, relinquish, grant.

        A step per event, so that a write, a crash or a split really can fall
        between any two. They used to run inside one event, and then no write
        ever met a frozen host: removing the freeze changed nothing in 5,000
        schedules, so the row's zeros said nothing about it (review R7H-8).
        The `nofreeze` control below is the same flow without the first step.
        """
        if self.design != "handoff":
            return
        old = next((n for n in self.nodes[:2] if n.role in ("host", "relinquished")), None)
        if old is None or not old.alive:
            return
        new = self.nodes[1 - old.id]
        if old.role == "host":
            if not old.frozen and not self.nofreeze:
                if not self.reach(old, new):
                    return                       # preflight fails: nothing changes
                old.frozen, old.checked = True, False
                self.say(f"handoff: {old.id} freezes")
            elif not old.checked:
                if not self.reach(old, new):
                    return
                new.log, old.checked = list(old.log), True     # the final checkpoint, verified
                self.say(f"handoff: checkpoint of {len(old.log)} rows verified on {new.id}")
            else:
                # ONE durable write: the state and the grant together. It
                # trusts the check made at the step before – which is only
                # sound if nothing could be written since, and that is what
                # the freeze is for.
                old.role, old.grant, old.checked = "relinquished", (old.term + 1, new.id), False
                self.say(f"handoff: {old.id} relinquishes; grant for term {old.term + 1}")
            return
        if old.role == "relinquished" and self.reach(old, new) and new.role != "host":
            new.term, new.role, new.frozen = old.grant[0], "host", False
            old.role = "standby"                 # it has seen the grant consumed
            self.handoffs += 1
            self.say(f"handoff: {new.id} consumes the grant and hosts term {new.term}")

    def restart(self, node: Node) -> None:
        if node.alive:
            return
        node.alive = True
        self.say(f"restart of {node.id} as {node.role} (term {node.term})")
        node.checked = False                    # what was verified before the crash is not
        if self.design == "handoff" and node.role == "host" and node.frozen:
            # Frozen without a relinquish record: no grant was ever written,
            # so none exists anywhere. The old authority resumes.
            node.frozen = False
        if self.design == "majority" and node.role == "host":
            node.role = "standby"               # leadership is not durable; it is re-won
        if self.design == "backup" and node.role == "host":
            self.learn(node)

    def learn(self, node: Node) -> None:
        """timeout / backup: a host that can see a newer term gives way."""
        for peer in self.peers(node):
            if peer.term > node.term and peer.role == "host":
                self.say(f"  {node.id} sees term {peer.term}: its own rows after the copy are dropped")
                node.term, node.log, node.role = peer.term, list(peer.log), "standby"

    # --- one schedule ----------------------------------------------------------
    def step(self) -> None:
        node = self.rng.choice(self.members())
        event = self.rng.choices(
            ("write", "action", "dispatch", "split", "heal", "crash", "restart",
             "timeout", "promote", "handoff", "learn"),
            (20, 6, 10, 6, 6, 4, 8, 6, 3, 4, 6))[0]
        if event == "write":
            self.write(node)
        elif event == "action":
            self.write(node, action=True)
        elif event == "dispatch":
            self.dispatch(node)
        elif event == "split":
            self.group = {i: self.rng.randrange(2) for i in NODES}
            self.say(f"split {self.group}")
        elif event == "heal":
            self.group = {i: 0 for i in NODES}
            self.say("heal")
        elif event == "crash" and node.alive:
            node.alive = False
            self.say(f"crash of {node.id}")
        elif event == "restart":
            self.restart(node)
        elif event == "timeout":
            self.timeout(node)
        elif event == "promote":
            self.operator_promotes(node)
        elif event == "handoff":
            self.handoff()
        elif event == "learn" and node.alive and node.role == "host" \
                and self.design in ("timeout", "backup"):
            self.learn(node)

    def settle(self) -> bool:
        """Everything comes back; the design's own recovery runs. Can anyone write?"""
        self.group = {i: 0 for i in NODES}
        for node in self.members():
            self.restart(node)
        self.say("— everything is back and connected —")
        if self.design in ("timeout", "backup"):
            for node in self.members():
                if node.role == "host":
                    self.learn(node)
            hosts = [n for n in self.members() if n.role == "host"]
            if len(hosts) > 1:                   # equal terms, two hosts
                self.broken.add("one history")
        elif self.design == "handoff":
            for node in self.nodes[:2]:
                if node.role == "relinquished":
                    self.handoff()
                elif node.role == "host" and node.frozen:
                    # A handoff left frozen and never relinquished is aborted:
                    # no grant exists, the old authority resumes.
                    node.frozen = node.checked = False
        else:
            # A leader left over from before the trouble finds out by trying
            # to write; then the machine with the latest record stands. A few
            # rounds, because the first candidate may learn of a term it had
            # not seen.
            for _ in range(4):
                for node in self.nodes:
                    if node.role == "host":
                        self.write(node)
                if not any(n.role == "host" for n in self.nodes):
                    self.timeout(max(self.nodes, key=lambda n: (n.log[-1][0] if n.log else 0, len(n.log))))
        hosts = [n for n in self.members() if n.role == "host" and not n.frozen]
        if not hosts:
            return False
        final = max(hosts, key=lambda n: n.term)
        if not self.acked_rows <= {row for _, row in final.log}:
            self.broken.add("nothing lost")
        # A new authority must be able to finish the session's actions without
        # repeating one: run its dispatcher over what is outstanding.
        for _ in self.actions:
            self.dispatch(final)
        self.uncertain = sum(1 for row in self.actions
                             if final.has("claim:" + row) and not final.has("done:" + row))
        return True


def run(design: str, claim: bool, seed: int, steps: int, trace: bool = False) -> World:
    world = World(design, claim, seed, trace)
    for _ in range(steps):
        world.step()
    # The crash chances inside settle() are part of the schedule too, but a
    # machine that dies there would make «can anyone write» a coin toss; the
    # question is asked with every machine up.
    world.crashes_here = lambda node, where: False     # type: ignore[method-assign]
    world.writable = world.settle()
    return world


DESIGNS = (("timeout", False), ("timeout", True), ("backup", False), ("backup", True),
           ("handoff", False), ("handoff", True), ("majority", False), ("majority", True),
           ("blind", True), ("nofreeze", True))
PROPERTIES = ("one history", "nothing lost", "nothing twice")


def table(schedules: int, steps: int) -> list[dict]:
    rows = []
    for design, claim in DESIGNS:
        row = {"design": design, "dispatch_claim": claim, "schedules": schedules,
               **{prop: 0 for prop in PROPERTIES}, "ends_unwritable": 0, "first": {},
               "acknowledged": 0, "actions_run": 0, "left_uncertain": 0,
               "changes_of_host": 0}
        began = time.process_time()
        for seed in range(schedules):
            world = run(design, claim, seed, steps)
            for prop in world.broken:
                row[prop] += 1
                row["first"].setdefault(prop, seed)
            row["ends_unwritable"] += not world.writable
            row["acknowledged"] += sum(1 for r in world.acked_rows if r[0] in "aw")
            row["actions_run"] += len(world.effects)
            row["left_uncertain"] += world.uncertain
            row["changes_of_host"] += world.elections + world.handoffs
        for key in ("acknowledged", "actions_run", "left_uncertain", "changes_of_host"):
            row[key] = round(row[key] / schedules, 2)
        row["cpu_s"] = round(time.process_time() - began, 2)
        rows.append(row)
    return rows


def fence_cost(rows: int = 200_000) -> dict:
    """What it costs to have the DATABASE refuse a write without authority.

    The hub writes from more than forty places in ten modules; a check written
    at each is a check somebody will forget at the forty-first. A trigger on
    every table, reading one row that says whether this file holds authority,
    covers the paths that exist and the ones not written yet – and is paid on
    every row. This measures that price on an in-memory table of the event
    log's shape, so it is the trigger alone and not the disk.
    """
    import sqlite3
    figures = {}
    for fenced in (False, True):
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE events (seq INTEGER PRIMARY KEY, kind TEXT, room TEXT, body TEXT)")
        db.execute("CREATE TABLE authority (one INTEGER PRIMARY KEY CHECK (one = 1), term INTEGER, state TEXT)")
        db.execute("INSERT INTO authority VALUES (1, 1, 'active')")
        if fenced:
            for verb in ("INSERT", "UPDATE", "DELETE"):
                db.execute(f"""CREATE TRIGGER fence_events_{verb} BEFORE {verb} ON events
                               WHEN (SELECT state FROM authority) IS NOT 'active'
                               BEGIN SELECT RAISE(ABORT, 'not_authority'); END""")
        body = json.dumps({"text": "x" * 200})
        began = time.process_time()
        with db:
            for n in range(rows):
                db.execute("INSERT INTO events (kind, room, body) VALUES ('chat', 'main', ?)", (body,))
        figures["fenced" if fenced else "plain"] = (time.process_time() - began) / rows * 1e6
        if fenced:
            db.execute("UPDATE authority SET state = 'relinquished'")
            try:
                db.execute("INSERT INTO events (kind) VALUES ('chat')")
                figures["refuses"] = False
            except sqlite3.IntegrityError:
                figures["refuses"] = True
        db.close()
    return {"rows": rows, "plain_us_per_row": round(figures["plain"], 3),
            "fenced_us_per_row": round(figures["fenced"], 3),
            "added_us_per_row": round(figures["fenced"] - figures["plain"], 3),
            "a_relinquished_file_refuses": figures["refuses"]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fence-cost", action="store_true",
                        help="measure a write-fencing trigger instead of running the model")
    parser.add_argument("--schedules", type=int, default=5000)
    parser.add_argument("--steps", type=int, default=STEPS)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--show", metavar="DESIGN[+claim]:SEED",
                        help="print one schedule step by step, e.g. timeout:7 or majority+claim:12")
    args = parser.parse_args()
    if args.fence_cost:
        print(json.dumps(fence_cost(), indent=2))
        return
    if args.show:
        name, seed = args.show.split(":")
        design, _, claim = name.partition("+")
        world = run(design, claim == "claim", int(seed), args.steps, trace=True)
        print("\n".join(world.trace))
        print("broken:", sorted(world.broken) or "nothing", "| writable at the end:", world.writable)
        return
    rows = table(args.schedules, args.steps)
    if args.json:
        print(json.dumps(rows, indent=2))
        return
    print(f"{args.schedules} schedules of {args.steps} events each; a cell is the number of "
          f"schedules that broke the property (first seed)")
    print(f"{'design':<10}{'claim':<7}" + "".join(f"{prop:>22}" for prop in PROPERTIES)
          + f"{'ends unwritable':>17}{'acked':>7}{'run':>6}{'uncertain':>10}{'hosts':>7}")
    # the last four are per schedule: rows acknowledged, actions run, actions
    # left claimed-and-not-done for somebody to settle, changes of host
    for row in rows:
        cells = "".join(
            f"{(str(row[prop]) + (' (seed %d)' % row['first'][prop] if row[prop] else '')):>22}"
            for prop in PROPERTIES)
        print(f"{row['design']:<10}{'yes' if row['dispatch_claim'] else 'no':<7}{cells}"
              f"{row['ends_unwritable']:>17}{row['acknowledged']:>7}{row['actions_run']:>6}"
              f"{row['left_uncertain']:>10}{row['changes_of_host']:>7}")


if __name__ == "__main__":
    main()
