"""The drill of `benchmarks/three_voters.py` on three hosts that share no file: the faults that a record can show without a hub in
front of it. RUN BY HAND, some six minutes.

    python3 benchmarks/hosts/voters.py FOLDER

A store on each of three hosts, written by whichever leads, while its line is cut one way, cut whole and mended, slow and lossy;
while a machine is killed, frozen, started with a clock that is days wrong, and put back from an older copy of its files. Then all
three folders are brought together, and `three_voters.py check` says whether they are one history with all in it that was called
stored. NOTHING IN COLLAB USES ANY OF THIS: automatic promotion is not built (docs/proxy-hosting.md).

WHAT IT DOES NOT SHOW. The hosts are containers on one computer (`harness.NOT_TWO_COMPUTERS`), and THEIR HOMES ARE IN MEMORY: no
disk is waited for here, so nothing is said of a power cut. Nor of a loss during a transfer, a route that expires, a voter that is
revoked: those need a hub.

FIVE RUNS TO THE END, 2026-12-27: one history each time, with all 802 to 826 different writes in it that had been called stored. A
new leader was there in 4 to 5 s where the last one's process was dead, and in 11 to 55 s where its machine was SILENT, cut off or
frozen: a round of questions then lasts as long as `Record.wait`, and two candidates stand in each other's way. Once in five runs,
before the drill drew its pauses longer, nobody led for a minute.

THREE MORE DID NOT REACH THE END, and none of them for the record or for a lost write: it was what the drill expected.
- It waited to read «has not heard a majority» of a leader that was cut off. One that is just writing says «it is not known yet
  whether an earlier write is stored», which is as right: the drill now asks only that it takes no writes.
- One machine's part of the drill ended on `OperationExpired`: a leader with its clock eight days ahead had retired an operation's id,
  and the next one refused to do it again. That is the store's word and the right one; the drill counts it as refused now.
- Nobody led within the minute it gave, for the reason above. It gives two now.
"""
from __future__ import annotations

import re
import subprocess
import sys
import time
from pathlib import Path

import harness
from harness import Host, Hosts

DRILL = Path(__file__).resolve().parents[1] / "three_voters.py"
PORT, WHO = 7801, ("a", "b", "c")
#: The session's file and the votes, and not what the machine was told is stored: that is the measure.
FILES = "votes.db votes.db-wal votes.db-shm session.db session.db-wal session.db-shm"


class Voter:
    def __init__(self, host: Host) -> None:
        self.host, self.runs = host, 0

    def start(self, clock: int = 0) -> None:
        self.runs += 1
        env = {"LD_PRELOAD": "/opt/clock.so", "WRONG_BY": str(clock)} if clock else {}
        self.host.env = {**{k: v for k, v in self.host.env.items() if k not in ("LD_PRELOAD", "WRONG_BY")}, **env}
        self.host.background("sh", "-c", f"cd ~; echo '== run {self.runs}' >> out; python3 three_voters.py run drill/{self.host.name} --seconds 3000 >> out 2>&1 & echo $! > pid; wait")
        self.host.world.wait(lambda: self.pid() != self._old, f"{self.host.name}'s process", 20)
        self.host.world.record(self.host.name, "voter", state="started", clock=clock)

    _old = ""

    def pid(self) -> str:
        return self.host.sh("sh", "-c", "cat ~/pid 2>/dev/null").stdout.strip()

    def signal(self, name: str) -> None:
        pid = self.pid()
        assert "three_voters" in self.host.sh("sh", "-c", f"tr '\\0' ' ' < /proc/{pid}/cmdline").stdout, "the one that was written down"
        self.host.sh("kill", f"-{name}", pid)
        if name == "KILL":
            self._old = pid
        self.host.world.record(self.host.name, "voter", state=name)

    def says(self) -> str:
        """The last thing it said of itself, in this run of it."""
        lines = self.host.sh("sh", "-c", "tail -n 40 ~/out").stdout.rsplit("== run", 1)[-1].splitlines()
        return next((line for line in reversed(lines) if re.match(r"\d\d:\d\d:\d\d ", line)), "")

    def leads(self) -> bool:
        return self.says().endswith("leads, and takes writes") and self.host.sh("sh", "-c", "kill -0 $(cat ~/pid)").returncode == 0

    def stored(self) -> int:
        return int(self.host.sh("sh", "-c", f"cat ~/drill/{self.host.name}/told.txt 2>/dev/null | wc -l").stdout)

    def sh(self, script: str) -> str:
        done = self.host.sh("sh", "-c", script)
        assert done.returncode == 0, done.stderr
        return done.stdout


def _carry(one: Host, what: str, to: Host) -> None:
    """A folder of one person's to another's, as they would send it."""
    packed = one.sh("sh", "-c", f"tar -C ~ -cf - {what} | base64 -w0").stdout
    assert to.sh("sh", "-c", "base64 -d | tar -C ~ -xf -", stdin=packed).returncode == 0


def drill(world: Hosts) -> dict[str, float | int]:
    hosts = [world.host(name, f"{name}-desk") for name in WHO]
    for host in hosts:
        host.write("three_voters.py", DRILL.read_text())
    first = hosts[0]
    done = first.sh("sh", "-c", "cd ~ && python3 three_voters.py begin drill " + " ".join(f"{h.name}={h.hostname}:{PORT}" for h in hosts))
    assert done.returncode == 0, done.stderr
    for host in hosts[1:]:
        _carry(first, f"drill/{host.name}", host)
    voters = {host.name: Voter(host) for host in hosts}
    took: dict[str, float | int] = {}

    def leader(*but: str, seconds: float = 120) -> Voter:
        return world.wait(lambda: next((v for name, v in voters.items() if name not in but and v.leads()), None), f"a leader that is not {but}", seconds)

    def goes_on(what: str, *without: str) -> Voter:
        """Somebody of those left leads, and what it writes is stored."""
        began = time.monotonic()
        voter = leader(*without)
        took[what] = round(time.monotonic() - began, 1)
        before = voter.stored()
        world.wait(lambda: voter.leads() and voter.stored() > before + 5, f"stored writes after «{what}»", 60)
        world.record(voter.host.name, "goes on", after=what, seconds=took[what])
        return voter

    # 1. THREE CANDIDATES AT ONE MOMENT: each stands as soon as it has heard the others.
    for voter in voters.values():
        voter.start()
    lead = goes_on("three candidates at once")

    # 2. A LINE CUT ONE WAY: what leaves the leader arrives, and nothing comes back. OVER TCP that is a line on which no
    # connection comes about, so the others hear nothing of it either; that one whose words do arrive and whose answers do
    # not keeps nobody waiting is held by a test, on lines of the test's own.
    lead.host.link("deaf")
    other = goes_on("a leader that hears nobody", lead.host.name)
    lead.host.link("up")
    world.wait(lambda: not lead.leads(), "the one that was deaf to give way", 30)
    lead = other

    # 3. CUT OFF WHOLE, and nobody is told. It says itself that it takes no writes.
    lead.host.link("cut")
    other = goes_on("a leader that is cut off", lead.host.name)
    world.wait(lambda: not lead.leads(), "it to say that it takes no writes", 30)
    lead.host.link("up")
    lead = other

    # 4. AN OLDER COPY. Kept of a machine that follows, while it is dead; put back after more was stored.
    old = next(v for v in voters.values() if v is not lead)
    old.signal("KILL")
    old.sh(f"mkdir -p ~/copy && cd ~/drill/{old.host.name} && for f in {FILES}; do [ -e $f ] && cp $f ~/copy/; done; true")
    old.start()
    lead = goes_on("a machine that was killed")
    time.sleep(5)
    if lead is old:
        lead.host.link("cut")                           # it is to follow when it is put back, and to lead once as well (below)
        lead = goes_on("the lead is given away", old.host.name)
        old.host.link("up")
    old.signal("KILL")
    old.sh(f"cd ~/drill/{old.host.name} && rm -f {FILES} && cp ~/copy/* .")
    old.start()
    world.wait(lambda: "OLDER than what it has told" in old.sh("tail -n 40 ~/out"), "it to say that it was put back", 30)
    # WHOLE AGAIN before anything else is asked of it: the page's own condition for the next one.
    third = next(v for v in voters.values() if v not in (lead, old))
    world.wait(lambda: "count" not in old.says() and "all of the record" not in old.says(), "it to have the whole record", 30)
    time.sleep(5)
    lead = leader()
    lead.signal("KILL")
    lead_was = lead
    lead = goes_on("the leader killed beside one that was put back", lead.host.name)

    # 5. A CLOCK THAT IS DAYS WRONG when it comes back, one way and then the other.
    lead_was.start(clock=8 * 86400)
    time.sleep(8)
    lead.host.link("cut")
    other = goes_on("a new leader beside a clock eight days ahead", lead.host.name)
    lead.host.link("up")
    time.sleep(5)
    lead_was.signal("KILL")
    lead_was.start(clock=-8 * 86400)
    goes_on("a clock eight days behind")

    # 6. FROZEN, and let go on: it does not know that time has passed.
    lead = leader()
    lead.signal("STOP")
    other = goes_on("a leader that is frozen", lead.host.name)
    lead.signal("CONT")
    world.wait(lambda: not lead.leads(), "the thawed one to give way", 30)

    # 7. A LINE THAT IS SLOW AND LOSES SOME, on all three, for half a minute.
    for host in hosts:
        host.link("delay 80ms 20ms loss 3%")
    before = sum(v.stored() for v in voters.values())
    time.sleep(30)
    took["stored in 30 s at 80 ms and 3 % loss"] = sum(v.stored() for v in voters.values()) - before
    for host in hosts:
        host.link("up")
    goes_on("the line is whole again")

    # TOGETHER, until none lacks anything; then all three end, and their folders come to one place.
    time.sleep(10)
    for voter in voters.values():
        voter.sh(f"touch ~/drill/{voter.host.name}/stop")
    for voter in voters.values():
        world.wait(lambda v=voter: v.host.sh("sh", "-c", f"kill -0 {v.pid()} 2>/dev/null").returncode != 0, f"{voter.host.name} to end", 30)
    for host in hosts[1:]:
        _carry(host, f"drill/{host.name}", first)
    done = first.sh("sh", "-c", "cd ~ && python3 three_voters.py check drill")
    world.record("-", "check", rc=done.returncode, out=done.stdout.strip(), err=done.stderr.strip()[-1500:])
    assert done.returncode == 0 and "one history; all" in done.stdout, done.stdout + done.stderr
    took["called stored"] = sum(v.stored() for v in voters.values())
    assert third is not None
    return took


def main() -> int:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    with Hosts(Path(sys.argv[1])) as world:
        took = drill(world)
        world.record("-", "figures", **{k: v for k, v in took.items()})
    print(world.record.words())
    return 0


if __name__ == "__main__":
    if harness.docker_program() is None or subprocess.run([harness.docker_program(), "info"], capture_output=True).returncode:
        sys.exit("no container engine answers here")
    sys.exit(main())
