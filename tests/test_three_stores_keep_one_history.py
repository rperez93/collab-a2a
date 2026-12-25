"""The three properties of plan 4.11 for a session's own file (`server/ordered.py`, H6.5), not only for the rules
(test_two_machines_never_promote_themselves.py): one committed history, nothing acknowledged is lost, and an operation
that is asked for again under its id is there once.

A `Store` in each of THREE PROCESSES on real files, over sockets of this machine, on seeded schedules: processes killed at
any moment, inside a commit too, and started again; machines cut off, one at a time or all; anybody standing at any time.

NOT SHOWN: three computers, their disks and clocks, a tunnel, a power cut – SIGKILL loses nothing the system was given to
write. No hub is in front, so what a person or an agent would be told is not tested. The driver here decides who stands
and when; the product has nobody who does."""
from __future__ import annotations

import contextlib
import json
import os
import random
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from collab.server import ordered
from collab.server.quorum import Voter
from collab.server.store import Store

HERE = Path(__file__).parent
SRC = Path(ordered.__file__).resolve().parents[2]
WHO = ("a", "b", "c")

# --- one machine, in a process of its own -------------------------------------------------

MACHINE = '''
import json, os, socket, socketserver, sys, threading, time
from pathlib import Path
from collab.protocol import Envelope
from collab.server.ordered import NotKnown, Paused, Record
from collab.server.quorum import Refused
from collab.server.store import Store
folder, me = Path(sys.argv[1]), sys.argv[2]
cut = folder / "cut"                                    # names of machines that nobody reaches, as the driver writes them

def away(*who):
    try: return bool(set(who) & set(cut.read_text().split()))
    except OSError: return False

def send(machine, message):
    if away(me, machine): return None
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(1.0); s.connect(str(folder / (machine + ".sock")))
            s.sendall(json.dumps(message).encode() + b"\\n")
            answer = s.makefile("rb").readline()
        return None if away(me, machine) or not answer else json.loads(answer)
    except (OSError, ValueError):
        return None

if sys.argv[4] == "alone":
    # A RULE TAKEN OUT: the leader takes its own disk for enough, as a hub with a copy that follows behind does.
    class Record(Record):
        def settle(self, body):
            def write():
                if self.voter.role != "leads": raise Paused("does not lead")
                return self.voter.write(body)
            return self._ask(write)

record = Record(folder / (me + "-votes.db"), me, send, wait=float(sys.argv[3]))

class Heard(socketserver.StreamRequestHandler):
    def handle(self):
        line = self.rfile.readline()
        if line and not away(me):
            try: self.wfile.write(json.dumps(record.receive(json.loads(line))).encode() + b"\\n")
            except (Refused, Paused, OSError): pass

class Listens(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    def handle_error(self, *a): pass

at = folder / (me + ".sock"); at.unlink(missing_ok=True)
threading.Thread(target=Listens(str(at), Heard).serve_forever, daemon=True).start()
store = Store(folder / (me + ".db"), record=record)
out = threading.Lock()

def tell(**said):
    with out: print(json.dumps(said), flush=True)

def operation(op_id, text):
    env = Envelope(kind="op", sender="ann", sender_id="p_ann", room="general", text=text)
    return store.append_operation(env, op={"op_id": op_id, "kind": "launch.request"}, issuer_id="p_ann", digest=text, expires_at=time.time() + 3600,
                                  check=lambda db: "", apply=lambda db: {"ran": text})

def run(n, what, args):
    try:
        if what == "say":
            tell(n=n, ok=store.append(Envelope(kind="chat", sender="ann", sender_id="p_ann", room="general", text=args[0])).seq)
        elif what == "op":
            tell(n=n, ok=operation(*args)[1])
        elif what == "stand":
            tell(n=n, ok=record.stand() and record.ready(2.0))
        elif what == "state":
            tell(n=n, ok=[record.applied, record.why, record._waiting is not None])
    except (NotKnown, Paused, Refused) as exc:
        tell(n=n, no=type(exc).__name__, said=str(exc))
    except Exception as exc:
        tell(n=n, bad=repr(exc)[:300])

tell(n=0, ok="up")
for line in sys.stdin:
    n, what, args = json.loads(line)
    threading.Thread(target=run, args=(n, what, args), daemon=True).start()
os._exit(0)
'''


class Machine:
    def __init__(self, folder, me, wait, rule=""):
        self.me, self.answers, self.n = me, {}, 0
        env = {**os.environ, "PYTHONPATH": str(SRC)}
        self.p = subprocess.Popen([sys.executable, "-W", "ignore", "-c", MACHINE, str(folder), me, str(wait), rule], env=env, text=True,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=open(folder / f"{me}.err", "a"))
        self.up = threading.Event()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.p.stdout:
            with contextlib.suppress(ValueError):
                said = json.loads(line)
                self.answers[said["n"]] = said
                if said["n"] == 0:
                    self.up.set()

    def ask(self, what, *args):
        self.n += 1
        with contextlib.suppress(OSError):
            self.p.stdin.write(json.dumps([self.n, what, args]) + "\n")
            self.p.stdin.flush()
        return self.n

    def wait(self, n, seconds=15.0):
        until = time.monotonic() + seconds
        while n not in self.answers and time.monotonic() < until and self.p.poll() is None:
            time.sleep(0.005)
        return self.answers.get(n, {})

    def kill(self):
        self.p.send_signal(signal.SIGKILL)
        self.p.wait(10)


def told(folder, me):
    """(seq, text) of every event in a machine's file, in order; and what is wrong with the file, if anything."""
    with contextlib.closing(sqlite3.connect(f"file:{folder / (me + '.db')}?mode=ro", uri=True, timeout=5)) as db:
        assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert db.execute("SELECT state, reason FROM authority").fetchone() == ("standby", "voters")
        return [(seq, json.loads(payload).get("text")) for seq, payload in db.execute("SELECT seq, payload FROM events ORDER BY seq")]


def everything(path):
    with contextlib.closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
        out = {"applied": db.execute("SELECT n FROM record_applied").fetchone(),
               "sequence": sorted(db.execute("SELECT name, seq FROM sqlite_sequence").fetchall())}
        for name, (columns, key) in ordered.shape(db).items():
            what = ", ".join([*([] if key else ["rowid"]), *(f"typeof({ordered._q(c)}), hex(CAST({ordered._q(c)} AS BLOB))" for c in columns)])
            out[name] = sorted(db.execute(f"SELECT {what} FROM {ordered._q(name)}").fetchall())
        return out


def schedule(folder, seed, steps=70, wait=0.4, rule="", end=40.0, script=()):
    """One run. Raises AssertionError with what was broken; returns (stored, not known, refused, kills, leaders)."""
    chance = random.Random(seed)
    first = Store(folder / "first.db")
    first.add_participant("alice", "h" * 40, is_host=True, meta={})
    first.add_room("general", "alice")
    first.close()
    ordered.for_voters(folder / "first.db")
    for me in WHO:
        shutil.copy(folder / "first.db", folder / f"{me}.db")
        Voter.enrol(folder / f"{me}-votes.db", me, WHO).close()
    machines = {me: Machine(folder, me, wait, rule) for me in WHO}
    asked: list[tuple[Machine, int, str]] = []
    ops, seen, kills, leaders, n, led = [], [], 0, 0, 0, "a"

    def look():
        """What a reader of a file saw at any moment has to be the beginning of what all have in the end."""
        with contextlib.suppress(sqlite3.OperationalError):
            seen.append(told(folder, chance.choice(WHO)))

    def cut(*who):
        (folder / "cut.new").write_text(" ".join(who))
        os.replace(folder / "cut.new", folder / "cut")
    try:
        for m in machines.values():
            assert m.up.wait(30), (folder / f"{m.me}.err").read_text()[-800:]
        machines["a"].wait(machines["a"].ask("stand"))
        for step in script:
            who, _, does = step.partition(" ")
            if does == "says":
                n += 1
                asked.append((machines[who], machines[who].ask("say", f"m {n}"), f"m {n}"))
                machines[who].wait(asked[-1][1], wait + 10)
            elif does == "stands":
                assert machines[who].wait(machines[who].ask("stand"), 5).get("ok") is True
            else:
                cut(*([does] if who == "cut" else []))
        for _ in range(0 if script else steps):
            m, what = machines[chance.choice(WHO)], chance.random()
            if what < 0.60:
                # MOSTLY TO WHOEVER LED LAST, as members go to the host they know, and at times to all of them.
                for each in (machines.values() if chance.random() < 0.2 else [machines[led] if chance.random() < 0.8 else m]):
                    n += 1
                    if chance.random() < 0.3:
                        # AN OPERATION ASKED FOR AGAIN, by whoever got no answer or did not believe it, of any machine.
                        op = chance.choice(ops) if ops and chance.random() < 0.6 else (f"op_{seed}_{n}", f"op {n}")
                        ops.append(op)
                        asked.append((each, each.ask("op", *op), op[1]))
                    else:
                        asked.append((each, each.ask("say", f"m {n}"), f"m {n}"))
            elif what < 0.74:
                if m.wait(m.ask("stand"), 4).get("ok") is True:
                    leaders, led = leaders + 1, m.me
            elif what < 0.82:
                cut(*chance.sample(WHO, chance.choice((1, 1, 2, 3))))
            elif what < 0.93:
                cut()
            else:
                time.sleep(chance.random() * 0.03)      # somewhere in what it is doing
                m.kill()
                kills += 1
                machines[m.me] = Machine(folder, m.me, wait, rule)
                machines[m.me].up.wait(30)
            time.sleep(chance.random() * 0.06)
            look()
        cut()
        for m, k, _ in asked:
            m.wait(k, 5 if m.p.poll() is None else 0)
        for me in WHO:
            if machines[me].p.poll() is not None:
                machines[me] = Machine(folder, me, wait, rule)
                machines[me].up.wait(30)
        until, level = time.monotonic() + end, False
        while not level and time.monotonic() < until:
            m = machines[chance.choice(WHO)]
            if m.wait(m.ask("stand"), 5).get("ok") is True:
                settled = time.monotonic() + 5
                while not level and time.monotonic() < settled:
                    states = [x.wait(x.ask("state"), 5).get("ok") or [me, "", True] for me, x in machines.items()]
                    level = len({s[0] for s in states}) == 1 and not any(s[2] for s in states)
        if not level:
            # ON ONE MACHINE ALONE is lost with it, whatever that machine says.
            held = [{t for _, t in told(folder, me)} for me in WHO]
            only = [t for m, k, t in asked if "ok" in m.answers.get(k, {}) and sum(t in one for one in held) < 2]
            assert not only, f"ANSWERED AS STORED, AND LOST: {only}"
        assert level, ("no leader brought them level", [(m.me, m.wait(m.ask("state"), 2)) for m in machines.values()])
        files = [everything(folder / f"{me}.db") for me in WHO]
        assert files[0] == files[1] == files[2], "TWO HISTORIES: " + str([k for k in files[0] if not files[0][k] == files[1][k] == files[2][k]])
        last = told(folder, "a")
        texts = [t for _, t in last]
        for before in seen:
            assert last[:len(before)] == before, "SHOWN, AND THEN NOT THERE"
        said = [(m.answers.get(k, {}), text) for m, k, text in asked]
        assert not (wrong := [a for a, _ in said if "bad" in a]), wrong
        stored = [t for a, t in said if "ok" in a]
        assert not (lost := [t for t in stored if t not in texts]), f"ANSWERED AS STORED, AND LOST: {lost}"
        # «Paused» is a promise as well: written nowhere. Of an operation somebody else may have been told otherwise.
        assert not (there := [t for a, t in said if a.get("no") == "Paused" and t.startswith("m ") and t in texts]), f"SAID TO BE NOWHERE, AND THERE: {there}"
        assert len(texts) == len(set(texts)), f"TWICE: {sorted(t for t in set(texts) if texts.count(t) > 1)}"
        return len(stored), sum(a.get("no") == "NotKnown" for a, _ in said), sum(a.get("no") == "Paused" for a, _ in said), kills, leaders
    finally:
        for m in machines.values():
            if m.p.poll() is None:
                m.kill()


def test_one_history_nothing_acknowledged_lost_and_no_operation_twice(tmp_path):
    total = [0] * 5
    for seed in range(8):
        (tmp_path / str(seed)).mkdir()
        print(f"\nseed {seed} begins", end="", flush=True)   # so that one that fails is known by its number
        said = schedule(tmp_path / str(seed), seed)
        print("\nseed %d: %d stored, %d not known, %d refused, %d killed, %d led" % (seed, *said), end="")
        total = [a + b for a, b in zip(total, said)]
    print("\nin all: %d stored, %d not known, %d refused, %d killed, %d led" % tuple(total))
    assert total[0] > 80 and total[1] > 10 and total[3] > 10 and total[4] > 10, "too little happened to say anything"


def test_a_leader_that_takes_its_own_disk_for_enough_is_seen(tmp_path):
    """The control: with the majority taken out, what a leader that is cut off answers is gone once another one leads. On a
    schedule of its own, written down: in twelve drawn ones that very order did not come up."""
    steps = ("cut a", "a says", "b stands", "b says", "mend")
    with pytest.raises(AssertionError, match="LOST|TWO HISTORIES"):
        schedule(tmp_path, 0, rule="alone", end=6.0, script=steps)
    # AND WITH THE RULE IN, the same steps break nothing.
    (tmp_path / "again").mkdir()
    # Six seconds for a majority: this asks for exact numbers, and one fsync behind another program's took 2.7.
    stored, not_known, *_ = schedule(tmp_path / "again", 0, script=steps, wait=6.0)
    assert (stored, not_known) == (1, 1)
