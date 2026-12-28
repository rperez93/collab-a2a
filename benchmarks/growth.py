"""Hours of one session of eight, and what each of its processes holds as they pass (the plan's 4.13: «8 agents, 8 hours», «24 h soak»). RUN BY HAND.

    python3 benchmarks/growth.py run FOLDER --hours 8 [--scratch SHORT_FOLDER]     # stays until it is over; ends all it started
    python3 benchmarks/growth.py run FOLDER --hours 24 --handoff-at 40 …          # and the session goes to another host in the 40th minute
    python3 benchmarks/growth.py read FOLDER                                       # what the samples say, at any time
    python3 benchmarks/growth.py end FOLDER                                        # for a run whose own process is gone

To have it outlive the terminal: `setsid nohup python3 benchmarks/growth.py run … >/dev/null 2>&1 &`. It writes `run.log` itself.

REAL: the hub, eight listeners, the station, the dashboard with a scene that moves. STAND-INS: the eight agents, small programs of
an agent's name in windows of a private tmux, each with its wake armed, which read their messages when they are woken. No CLI of
anybody's, no model, no tunnel; folders, settings and tmux of its own (`World`, from the acceptance test, refuses to begin where a
real agent's program could be reached).

THE WORK IS SMALL AND STEADY: one message every thirty seconds, by turns to the room and to one agent; every ten minutes one task from
its proposal to its verification. So this is a session in use, not an idle one.

A SAMPLE A MINUTE, on disk at once (`samples.jsonl`): whatever ends the run, a restart of the machine included, the file up to then
is the result, and `read` says how far it goes. WHAT LIES IN SWAP IS COUNTED: a machine that ran short took half of every process
out of memory twelve minutes into a run, and by the resident figure alone each had shrunk, and would have grown as its pages came back.

A MINUTE IN WHICH THE MACHINE SWAPPED ANYTHING OUT IS SET ASIDE, by a rule made before the run and not after a look at it: it is marked in
what is read, and neither its processor time nor its memory is judged. What disturbed the machine is so seen in the record. How many
minutes were set aside is said beside the result. Time is the machine's own count since it started, since a clock on the wall is set
now and then. What a process's children used is in its processor time once it has waited for them.

ONE HANDOFF, WHERE IT IS ASKED FOR (`--handoff-at`, in minutes). p1 is then on «another machine»: a registry folder of its own gives it
another machine's name, which is what the hub goes by. The gesture is a person's, and here a key in a file answers for the window
(`GESTURE`), as in the tests; the hub lets no key approve anything in its first ten minutes, so the copy is set up in the twelfth. The
former hub ends by itself, and the new one is on record as `hub p1`. When it began and ended is in the samples (`handoff`).

EVERY PROCESS IS ON RECORD BY NUMBER, START AND BOOT (`started.jsonl`) and is ended by that alone, never by a pattern: first by
Collab's own commands, then what is left of the record.
"""
from __future__ import annotations

import argparse
import compileall
import contextlib
import json
import os
import platform
import re
import signal
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
AGENTS = 8
MINUTE, SAY_EVERY = 60.0, 600.0
MESSAGE_EVERY, TASK_EVERY = 30.0, 600.0
MIB = 1024 * 1024
#: Left out of what is judged: every process is still loading what it uses once.
WARM = 1800.0
#: The plan's (4.13), and for nothing else a bound: (kind, what, most, unit).
BOUNDS = (("dashboard", "cpu", 1.0, "% of a core"), ("dashboard", "rss", 45.0, "MiB"), ("dashboard", "growth", 1.0, "MiB an hour"),
          ("daemon", "rss", 60_000_000 / MIB, "MiB"))

LAYOUT = {"default": {"split": "rows", "sizes": [30, 70], "children": [{"panel": "scene"}, {
    "split": "columns", "sizes": [34, 66], "children": [
        {"split": "rows", "sizes": [50, 25, 25], "children": [{"panel": "team"}, {"panel": "since_you_left"}, {"panel": "health"}]},
        {"split": "rows", "sizes": [45, 55], "children": [{"panel": "tasks"}, {"panel": "conversation"}]}]}]},
    "hidden": ["timeline", "goal"], "pinned": ["needs_you"]}

VIEWER = ("import sys\nimport collab.cli\nfrom collab.config import SessionProfile\nfrom collab.launch_cli import open_dashboard\n"
          "sys.exit(open_dashboard(SessionProfile.load(sys.argv[1])))\n")

#: A person's «yes» at the approval window, given by a key in a file. The test suite's own stand-in for Windows Hello, whose keys live as
#: long as one process: here the key is enrolled by one and used by others. argv: the key's file, then `enrol` or a command of collab's.
GESTURE = """import os, sys
from pathlib import Path
from cryptography.hazmat.primitives import serialization as s
from collab import cli
from collab.client import approval
from collab.config import SessionProfile
from test_strong_approval_client import FakeHello
where, hello = Path(sys.argv[1]), FakeHello()
if where.exists():
    name, _, pem = where.read_bytes().partition(b"\\n")
    hello.keys[name.decode()] = s.load_pem_private_key(pem, None)
approval._hello = lambda: hello
if sys.argv[2] != "enrol":
    sys.exit(cli.main(sys.argv[2:]))
profile = SessionProfile.load(sys.argv[3])
with cli._client(profile) as hub:
    api = approval.ApprovalClient(hub)
    begun = api.enrol_begin("hello")
    name = approval.hello_key_name(profile.session_id, profile.participant_id)
    api.enrol_finish(begun["challenge_id"], hello.enrol(name, begun["challenge"]))
with open(os.open(where, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as out:
    out.write(name.encode() + b"\\n" + hello.keys[name].private_bytes(s.Encoding.PEM, s.PrivateFormat.PKCS8, s.NoEncryption()))
"""
#: The hub takes no approval from a key younger than ten minutes (`approval_store.KEY_COOLDOWN`).
COPY_AT = 12 * 60.0


# --- what a process holds ---------------------------------------------------------------------

def held(pid: int) -> dict[str, int] | None:
    """Of one process now, or None once it has ended. `cpu` in clock ticks, its waited-for children's with it."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        if stat[0] in "ZX":
            return None
        status = dict(line.split(":", 1) for line in Path(f"/proc/{pid}/status").read_text().splitlines() if ":" in line)
        return {"pid": pid, "cpu": sum(map(int, stat[11:15])), "rss": int(status["VmRSS"].split()[0]) * 1024,
                "own": int(status["RssAnon"].split()[0]) * 1024, "swap": int(status.get("VmSwap", "0").split()[0]) * 1024, "threads": int(status["Threads"]), "fds": len(os.listdir(f"/proc/{pid}/fd"))}
    except (OSError, KeyError, ValueError, IndexError):
        return None


def machine() -> dict[str, int]:
    """What the whole machine has left, in MiB, and its counters of pages swapped, which only go up."""
    found: dict[str, int] = {}
    with contextlib.suppress(OSError, ValueError, KeyError):
        mem = {line.split(":")[0]: int(line.split()[1]) // 1024 for line in Path("/proc/meminfo").read_text().splitlines()}
        found = {"free": mem["MemFree"], "available": mem["MemAvailable"], "swap_used": mem["SwapTotal"] - mem["SwapFree"]}
        found |= {name: int(value) for name, value in map(str.split, Path("/proc/vmstat").read_text().splitlines()) if name in ("pswpin", "pswpout")}
    return found


def disk(folder: Path) -> int:
    total = 0
    for root, _, names in os.walk(folder):
        for name in names:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(root, name)).st_size
    return total


# --- what the samples say: no process is needed for this --------------------------------------------

def load(folder: Path) -> tuple[dict, list[dict], dict | None]:
    """(how it began, the samples, how it ended or None). A last line cut short by whatever ended the machine is left out."""
    head, rows, end, beside = {}, [], None, {}
    # A recorder that was started beside a run whose own samples have no swap: its rows by the sample they belong to.
    if (folder / "swapped.jsonl").exists():
        for line in (folder / "swapped.jsonl").read_text().splitlines():
            with contextlib.suppress(ValueError):
                row = json.loads(line)
                beside[row["t"]] = row["procs"]
    for line in (folder / "samples.jsonl").read_text().splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("kind") == "began":
            head = row
        elif row.get("kind") == "ended":
            end = row
        elif row.get("kind") == "sample":
            rows.append(row)
            for name, of in beside.get(row["t"], {}).items():
                # OF ONE MOMENT, all three: pages move between them.
                if name in row["procs"] and row["procs"][name]["pid"] == of["pid"]:
                    row["procs"][name].update({k: of[k] for k in ("rss", "own", "swap")})
    return head, rows, end


def slope(points: list[tuple[float, float]]) -> float:
    """By least squares, per unit of the first. 0 for fewer than two moments."""
    if len({x for x, _ in points}) < 2:
        return 0.0
    mx, my = statistics.fmean(x for x, _ in points), statistics.fmean(y for _, y in points)
    return sum((x - mx) * (y - my) for x, y in points) / sum((x - mx) ** 2 for x, _ in points)


def p95(values: list[float]) -> float:
    return sorted(values)[max(0, -(-len(values) * 95 // 100) - 1)]


def judge(head: dict, rows: list[dict], end: dict | None, *, warm: float = WARM) -> dict:
    """Each process's figures after the warm-up, the plan's bounds against them, and how much of the run there is.

    MEMORY IS WHAT IS RESIDENT AND WHAT IS IN SWAP: the plan's bounds speak of the first alone, which can only be less. Growth is of
    a process's OWN pages, both ways; the rest is files that every process shares and the system takes back at will. GROWTH IS A SLOPE over all of it and not the last figure less the first: Python takes memory a mebibyte at a time, and one such
    step in eight hours is none. A process that was started again counts from there: what the first one held says nothing of it."""
    aside = {b["t"] for a, b in zip(rows, rows[1:]) if b.get("machine", {}).get("pswpout", 0) > a.get("machine", {}).get("pswpout", float("inf"))}
    tick, wanted = head.get("tick", 100), float(head.get("hours", 0)) * 3600
    lasted = rows[-1]["t"] if rows else 0.0
    found: dict[str, dict] = {}
    for label in sorted({name for row in rows for name in row["procs"]}):
        seen = [(row["t"], row["procs"][label]) for row in rows if label in row["procs"]]
        numbers = list(dict.fromkeys(p["pid"] for _, p in seen))
        kept = [(t, p) for t, p in seen if p["pid"] == numbers[-1]]
        since = max(warm, kept[0][0] + (warm if len(numbers) > 1 else 0.0))
        kept = [(t, p) for t, p in kept if t >= since]
        if len(kept) < 3:
            found[label] = {"samples": len(kept), "started_again": len(numbers) - 1}
            continue
        spent = [(b["cpu"] - a["cpu"], t2 - t1) for (t1, a), (t2, b) in zip(kept, kept[1:]) if t2 > t1 and t2 not in aside]
        each = [ticks / tick / seconds * 100 for ticks, seconds in spent]
        first, last = kept[0][1], kept[-1][1]
        # WHERE ANY SAYS WHAT IS IN SWAP, those that do not say nothing of memory.
        holds = [(t, p) for t, p in kept if t not in aside]
        holds = [(t, p) for t, p in holds if "swap" in p] or holds
        if len(holds) < 3 or not spent:
            found[label] = {"samples": len(holds), "started_again": len(numbers) - 1}
            continue
        found[label] = {
            "samples": len(kept), "started_again": len(numbers) - 1, "gone": label not in rows[-1]["procs"],
            "cpu": sum(ticks for ticks, _ in spent) / tick / sum(seconds for _, seconds in spent) * 100, "cpu_p95": p95(each),
            "rss": max(p["rss"] + p.get("swap", 0) for _, p in holds) / MIB, "swap": max(p.get("swap", 0) for _, p in holds) / MIB,
            "growth": slope([(t / 3600, (p["own"] + p.get("swap", 0)) / MIB) for t, p in holds]),
            "fds": [first["fds"], last["fds"], max(p["fds"] for _, p in kept)],
            "threads": [first["threads"], last["threads"], max(p["threads"] for _, p in kept)]}
    verdicts = []
    for kind, what, most, unit in BOUNDS:
        of = {n: f[what] for n, f in found.items() if n.split()[0] == kind and what in f}
        worst = max(of, key=of.get) if of else ""
        verdicts.append({"kind": kind, "what": what, "most": most, "unit": unit, "who": worst, "measured": of.get(worst),
                         "met": None if not of else of[worst] <= most})
    late = [b["t"] - a["t"] for a, b in zip(rows, rows[1:])]
    return {"hours": lasted / 3600, "asked": wanted / 3600, "whole": bool(end and end.get("why") == "its time was up"),
            "ended": end.get("why") if end else "", "samples": len(rows), "gap": max(late, default=0.0), "aside": sum(t >= warm for t in aside), "aside_early": sum(t < warm for t in aside),
            "least_free": min((row["machine"]["available"] for row in rows if row.get("machine")), default=None), "load": [row["load"] for row in rows],
            "processes": found, "bounds": verdicts, "disk": [rows[0]["disk"], rows[-1]["disk"]] if rows else [0, 0],
            "sent": rows[-1].get("sent", 0) if rows else 0, "woken": rows[-1].get("woken", 0) if rows else 0, "failed": rows[-1].get("failed", 0) if rows else 0}


def words(head: dict, said: dict) -> str:
    out = [f"{head.get('commit', '?')[:12]} · {head.get('machine', '?')} · began {head.get('wall', '?')}"]
    how = "all of it" if said["whole"] else f"ended early: {said['ended']}" if said["ended"] else "NO END IS ON RECORD: it runs still, or something ended it; this is what there is up to then"
    out.append(f"{said['hours']:.2f} of {said['asked']:g} hours, {said['samples']} samples ({how}); longest gap between two {said['gap']:.0f} s")
    if said["load"]:
        out.append(f"load average {min(said['load']):.1f} to {max(said['load']):.1f}, median {statistics.median(said['load']):.1f} · {said['sent']} commands of work, {said['failed']} failed, {said['woken']} times an agent was woken and read"
                   f" · on disk {said['disk'][0] / MIB:.1f} -> {said['disk'][1] / MIB:.1f} MiB")
    if said["least_free"] is not None:
        out.append(f"minutes set aside because the machine swapped: {said['aside']} after the warm-up, {said['aside_early']} in it; it had {said['least_free']} MiB left at the least")
    out.append(f"{'':16}{'CPU %':>7}{'p95':>7}{'MiB most':>10}{'in swap':>9}{'MiB/h':>8}   descriptors   threads")
    for name, f in said["processes"].items():
        if "cpu" not in f:
            out.append(f"{name:16} too few samples after the warm-up ({f['samples']})")
            continue
        out.append(f"{name:16}{f['cpu']:7.2f}{f['cpu_p95']:7.2f}{f['rss']:10.1f}{f['swap']:9.1f}{f['growth']:8.2f}   {'/'.join(map(str, f['fds'])):12}  {'/'.join(map(str, f['threads']))}"
                   + (f"   STARTED AGAIN {f['started_again']} times" if f["started_again"] else "") + ("   GONE at the end" if f["gone"] else ""))
    for b in said["bounds"]:
        out.append(f"{b['kind']} {b['what']}: " + ("not known" if b["met"] is None else
                   f"{b['measured']:.2f} {b['unit']} ({b['who']}), at most {b['most']:.4g}: {'met' if b['met'] else 'NOT MET'}"))
    return "\n".join(out)


# --- the run -------------------------------------------------------------------------------------

class Run:
    def __init__(self, folder: Path, hours: float, scratch: Path, handoff_at: float = 0.0) -> None:
        for path in (CODE / "src", CODE / "tests"):
            sys.path.insert(0, str(path))
        from collab.client.exclusive import stamp_for
        self.stamp_for = stamp_for
        self.folder, self.hours, self.root, self.handoff_at = folder, hours, scratch, handoff_at
        self.known: dict[str, int] = {}
        self.sent = self.failed = self.woken = 0
        self.stop = ""
        self.pending: list[tuple[subprocess.Popen, Path, str]] = []

    def say(self, text: str) -> None:
        with (self.folder / "run.log").open("a") as log:
            log.write(f"{time.strftime('%F %T')}  {text}\n")

    def write(self, name: str, row: dict) -> None:
        with (self.folder / name).open("a") as out:
            out.write(json.dumps(row) + "\n")
            out.flush()
            os.fsync(out.fileno())

    def env(self, n: int) -> dict[str, str]:
        """What makes participant n a machine and a home of its own. ONE REGISTRY IS ONE MACHINE to collab, so p1 has another where it is to host."""
        elsewhere = {"COLLAB_PEERS_DIR": str(self.world.root / "peers-of-p1")} if self.handoff_at and n == 1 else {}
        return {"COLLAB_HOME": str(self.world.root / "homes" / f"p{n}"), **elsewhere}

    def know(self, label: str, pid: int) -> None:
        """On record from now on. A label whose process is another than before is said."""
        if self.known.get(label) == pid:
            return
        stamp = self.stamp_for(pid)
        if stamp is None:
            return
        if label in self.known:
            self.say(f"{label} is process {pid} now, and was {self.known[label]}")
        self.known[label] = pid
        self.write("started.jsonl", {"label": label, "stamp": stamp.encode()})

    # -- its beginning

    def begin(self) -> None:
        from test_an_agent_that_starts_collab_appears_once import World
        # COMPILED FIRST: in a fresh tree the first process to start compiles what it imports and keeps 6 MiB of that for good.
        compileall.compile_dir(CODE / "src", quiet=2)
        self.world = world = World(self.root)
        # A TMUX THAT IS «THE» TMUX TO EVERYTHING HERE. A listener delivers from a process that is in no pane, and asks the default
        # server: that was the person's own, where a pane of the same number may be. Its process number kept anything from being
        # typed there, and nothing here was ever woken.
        world.name, world.env["TMUX_TMPDIR"] = "default", str(world.root / "run")
        # BEFORE ANYTHING STARTS: `end` finds the folders and the tmux by this, whatever becomes of us.
        (self.folder / "world.json").write_text(json.dumps({"root": str(world.root), "tmux": world.name, "code": str(CODE)}))
        self.know("harness", os.getpid())
        world.configure([])
        world.guard_programs()
        said = json.loads((world.root / "config.json").read_text())
        (world.root / "config.json").write_text(json.dumps({**said, "dashboard_layout": LAYOUT}))
        world.start_server()
        self.know("tmux", int(world.tmux("display-message", "-p", "#{pid}").strip()))
        self.homes = [world.root / "homes" / f"p{n}" for n in range(AGENTS)]
        done = world.collab("host", "--name", "p0", home=self.homes[0])
        assert done.returncode == 0, done.stderr
        link = next(w for w in world.collab("url", home=self.homes[0]).stdout.split() if w.startswith("http"))
        for n in range(1, AGENTS):
            done = self.collab(n, "join", link, "--name", f"p{n}")
            assert done.returncode == 0, done.stderr
        self.session = next((self.homes[0] / "sessions").glob("s_*")).name
        self.panes = []
        for n in range(AGENTS):
            pane = world.window(f"p{n}", "env", *(f"{k}={v}" for k, v in self.env(n).items()), str(world.stubs / "codex"))
            self.panes.append(pane)
            self.know(f"agent p{n}", int(world.tmux("display-message", "-p", "-t", pane, "#{pane_pid}")))
        world.wait(lambda: sum("START" in text for text in world.stub_logs().values()) >= AGENTS, "eight stand-in agents", 30)
        for n, pane in enumerate(self.panes):
            world.type(pane, "!run collab wake set --agent tmux")
            pid = self.known[f"agent p{n}"]
            world.wait(lambda: "RAN rc=" in world.stub_logs().get(pid, ""), f"the wake of p{n}", 60)
            assert "RAN rc=0" in world.stub_logs()[pid], world.stub_logs()[pid]
        made = subprocess.run([sys.executable, "-c", "import sys; from collab.client.station_ipc import StationClient as S; print(S.ensure(sys.argv[1]).status()['pid'])",
                               self.session], env=world.env, capture_output=True, text=True, timeout=60)
        assert made.returncode == 0, made.stderr
        self.know("station", int(made.stdout))
        (world.root / "viewer.py").write_text(VIEWER)
        pane = world.window("dashboard", "env", f"COLLAB_HOME={self.homes[0]}", sys.executable, str(world.root / "viewer.py"), self.session)
        self.know("dashboard", int(world.tmux("display-message", "-p", "-t", pane, "#{pane_pid}")))
        world.wait(lambda: "SCENE" in world.screen(pane), "the dashboard with its scene", 40)
        world.wait(lambda: sum(bool(p.get("connected")) for p in world.roster(self.homes[0])) == AGENTS, "eight connected", 40)
        self.look()
        missing = {"hub", *(f"daemon p{n}" for n in range(AGENTS))} - set(self.known)
        assert not missing, f"not found: {missing}"

    def look(self) -> None:
        """The hub and the listeners by the folder each was started for: collab may start one again."""
        for module, label in (("hub_main", "hub"), ("standby_main", "standby"), ("daemon_main", "daemon")):
            for pid in self.world.running(module):
                with contextlib.suppress(OSError):
                    env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
                    home = Path(next((os.fsdecode(v[12:]) for v in env if v.startswith(b"COLLAB_HOME=")), "")).name
                    # THE FIRST HOST'S HUB is «hub», as in every run before; another host's has its name to it. Both run for a moment.
                    if home:
                        self.know(label if (label, home) == ("hub", "p0") else f"{label} {home}", pid)

    # -- the one handoff

    def collab(self, n: int, *args: str, timeout: float = 120) -> subprocess.CompletedProcess:
        return subprocess.run([str(self.world.bin / "collab"), *args], env={**self.world.env, **self.env(n)}, cwd=self.world.repo,
                              capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)

    def gesture(self, *args: str) -> None:
        """Of p0's person, by the key in a file."""
        script = self.world.root / "gesture.py"
        script.write_text(GESTURE)
        env = {**self.world.env, **self.env(0), "PYTHONPATH": f"{CODE / 'src'}:{CODE / 'tests'}"}
        done = subprocess.run([sys.executable, str(script), str(self.world.root / "approval-key"), *args], env=env, cwd=self.world.repo,
                              capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
        self.say(f"{' '.join(args[:2])}: {done.returncode} {' / '.join((done.stdout + done.stderr).split(chr(10)))[-600:]}")
        assert done.returncode == 0, "the gesture failed"

    def copy(self) -> None:
        """p1's machine keeps a copy and an address, as a person would set it up."""
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        for who, *args in ((1, "offer"), (0, "approve", "p1"), (1, "sync"), (1, "serve", "--url", f"http://127.0.0.1:{port}", "--port", str(port))):
            if who == 0:
                self.gesture("standby", *args)
                continue
            if args[0] == "serve":
                # BY THE PLAIN ADDRESS THAT IT JOINED BY. Up to 2.5.0 the process that waits at the standby's address asks the host without the
                # certificate of this computer's own TLS route (`standby_main.Publisher.publish`), and p1 is on this computer: the first
                # rehearsal ended here, «cannot establish host compatibility». A standby on a computer of its own has no such route.
                where = self.homes[1] / "sessions" / self.session
                profile, known = (json.loads((where / name).read_text()) for name in ("profile.json", "routes.json"))
                (where / "profile.json").write_text(json.dumps({**profile, "url": known["original_user_url"]}))
            done = self.collab(who, "standby", *args)
            self.say(f"standby {args[0]}: {done.returncode} {(done.stdout + done.stderr).strip()[-300:]}")
            assert done.returncode == 0, "the copy could not be set up"

    def hand_over(self, began: float) -> None:
        """AND WHAT CAME OF IT, asked and not taken for granted: every listener with the new host's term. A run whose handoff did not
        happen measures another thing than it says, so it ends there."""
        at = time.monotonic() - began
        self.gesture("handoff", "p1")

        def followed() -> bool:
            terms = [json.loads(p.read_text()).get("term") for h in self.homes if (p := h / "sessions" / self.session / "host-term.json").exists()]
            return terms.count(2) >= AGENTS - 1 and self.world.running("hub_main") != []
        self.world.wait(followed, "every member to follow the new host", 120)
        self.write("samples.jsonl", {"kind": "handoff", "t": round(at, 2), "done": round(time.monotonic() - began, 2), "wall": time.strftime("%F %T")})
        self.say(f"handed over to p1 in {time.monotonic() - began - at:.0f} s; the others follow it")

    # -- its work

    def do(self, n: int, *args: str) -> None:
        """One command of an agent's. NOT WAITED FOR: a hub that hangs is a finding, and the samples go on."""
        said = self.root / f"said-{self.sent}"
        with said.open("wb") as out:
            one = subprocess.Popen([str(self.world.bin / "collab"), *args], env={**self.world.env, **self.env(n)},
                                   cwd=self.world.repo, stdin=subprocess.DEVNULL, stdout=out, stderr=out)
        self.pending.append((one, said, f"p{n} {' '.join(args)[:80]} (begun {time.strftime('%T')})"))
        self.sent += 1

    def reap(self) -> None:
        """WHAT A FAILED ONE SAID IS KEPT. In a rehearsal one of 82 failed, and neither which nor why was on record: its words had gone nowhere."""
        for entry in list(self.pending):
            one, said, what = entry
            if one.poll() is None:
                continue
            if one.returncode:
                self.failed += 1
                self.say(f"FAILED ({one.returncode}): {what}: {said.read_bytes()[-400:].decode(errors='replace').strip()}")
            said.unlink(missing_ok=True)
            self.pending.remove(entry)

    def task(self, turn: int) -> None:
        """One from its proposal to its verification, by the commands an agent has. In step, so it is waited for, a minute each at most."""
        maker, holder, judge_of = turn % AGENTS, (turn + 1) % AGENTS, (turn + 2) % AGENTS
        with contextlib.suppress(subprocess.TimeoutExpired):
            made = self.collab(maker, "task", "propose", f"piece {turn}", "--json", timeout=60)
            task = next(iter(re.findall(r"\bT_[0-9A-Za-z]+", made.stdout)), "")
            steps = [(holder, "claim"), (holder, "complete"), (judge_of, "verify", "--result", "verified", "--note", "ran it")]
            for n, verb, *more in steps if task else []:
                done = self.collab(n, "task", verb, "--id", task, *more, timeout=60)
                self.sent += 1
                if done.returncode:
                    self.failed += 1
                    self.say(f"task {verb} failed: {(done.stderr or done.stdout).strip()[-200:]}")
            if not task:
                self.failed += 1
                self.say(f"no task was made: {(made.stderr or made.stdout).strip()[-200:]}")
            self.sent += 1

    # -- its hours

    def sample(self, began: float) -> None:
        self.look()
        self.woken = sum(text.count("\nRECV rc=0") for text in self.world.stub_logs().values())
        procs = {label: now for label, pid in self.known.items() if (now := held(pid)) is not None}
        for label in set(self.known) - set(procs) - self.lost:
            self.lost.add(label)
            self.say(f"{label} (process {self.known[label]}) IS GONE")
        self.lost -= set(procs)
        self.write("samples.jsonl", {"kind": "sample", "t": round(time.monotonic() - began, 2), "wall": time.strftime("%F %T"), "load": round(os.getloadavg()[0], 2),
                                     "procs": procs, "machine": machine(), "disk": disk(self.world.root), "sent": self.sent, "failed": self.failed, "woken": self.woken})

    def go(self) -> None:
        began, turn, tasks = time.monotonic(), 0, 0
        self.lost: set[str] = set()
        commit = (CODE / "COMMIT").read_text().strip() if (CODE / "COMMIT").exists() else subprocess.run(
            ["git", "-C", str(CODE), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        self.write("samples.jsonl", {"kind": "began", "hours": self.hours, "tick": os.sysconf("SC_CLK_TCK"), "commit": commit, "wall": time.strftime("%F %T"),
                                     "machine": f"{platform.system()} {platform.release()}, {os.cpu_count()} cores, Python {platform.python_version()}", "agents": AGENTS})
        self.say(f"it runs: {len(self.known)} processes on record; {self.hours:g} hours")
        due = {"sample": 0.0, "message": 5.0, "task": 60.0, "say": SAY_EVERY}
        if self.handoff_at:
            self.gesture("enrol", self.session)
            due |= {"copy": COPY_AT, "handoff": self.handoff_at}
        while not self.stop:
            now = time.monotonic() - began
            if now >= self.hours * 3600:
                self.stop = "its time was up"
                break
            if now >= due["message"]:
                sender = turn % AGENTS
                self.do(sender, "send", *([] if turn % 2 else ["--to", f"p{(sender + 3) % AGENTS}"]), f"note {turn}: the work goes on")
                turn, due["message"] = turn + 1, now + MESSAGE_EVERY
            if now >= due["task"]:
                self.task(tasks)
                tasks, due["task"] = tasks + 1, now + TASK_EVERY
            if now >= due["sample"]:
                self.reap()
                self.sample(began)
                due["sample"] = now + MINUTE
            if now >= due.get("copy", float("inf")):
                due["copy"] = float("inf")
                self.copy()
            if now >= due.get("handoff", float("inf")):
                due["handoff"] = float("inf")
                self.hand_over(began)
            if now >= due["say"]:
                due["say"] = now + SAY_EVERY
                last = load(self.folder)[1][-1]["procs"]
                self.say(f"{now / 3600:.2f} h: " + ", ".join(f"{n} {last[n]['rss'] / MIB:.1f}" for n in ("hub", "hub p1", "dashboard", "station") if n in last)
                         + f", daemons at most {max((p['rss'] / MIB for n, p in last.items() if n.startswith('daemon')), default=0):.1f} MiB; {self.sent} commands, {self.failed} failed, {self.woken} wakes read")
            time.sleep(0.5)
        self.reap()
        self.sample(began)
        self.write("samples.jsonl", {"kind": "ended", "why": self.stop, "wall": time.strftime("%F %T")})


def end(folder: Path, say) -> list[str]:
    """End what the run of that folder started, and say what is left. By Collab's own commands first; then each process of the
    record that is STILL THE ONE ON RECORD, by number, start and boot."""
    from collab.client.exclusive import decode
    world = json.loads((folder / "world.json").read_text())
    root, env = Path(world["root"]), {}
    bin_, repo = root / "bin" / "collab", root / "repo"
    env = {"PATH": f"{root / 'bin'}:/usr/bin:/bin", "HOME": str(root / "home"), "LANG": "C.UTF-8", "PYTHONPATH": str(Path(world["code"]) / "src"),
           "COLLAB_CONFIG": str(root / "config.json"), "COLLAB_STATE_DIR": str(root / "state"), "COLLAB_PEERS_DIR": str(root / "peers"),
           "XDG_RUNTIME_DIR": str(root / "run"), "TMUX_TMPDIR": str(root / "run"), "COLLAB_NO_TUNNEL": "1"}

    def quietly(argv: list[str], home: Path | None = None) -> None:
        own = {"COLLAB_HOME": str(home)} if home else {}
        if home and home.name == "p1" and (root / "peers-of-p1").exists():
            own["COLLAB_PEERS_DIR"] = str(root / "peers-of-p1")
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(argv, env={**env, **own}, cwd=repo, capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
    if root.exists():                                       # a restart may have emptied it, and ended all that was
        for home in sorted((root / "homes").glob("p*"), reverse=True):
            for session in sorted((home / "sessions").glob("s_*")):
                if (session / "standby").exists():
                    quietly([str(bin_), "standby", "serve", "--stop", "--session", session.name], home)
                quietly([str(bin_), "daemon", "stop", "--session", session.name], home)
                quietly([sys.executable, "-c", "import sys; from collab.client.station_ipc import StationClient as S; S.connect(sys.argv[1]).stop()", session.name])
        for host in ("p0", "p1") if (root / "peers-of-p1").exists() else ("p0",):
            quietly([str(bin_), "kill", "--all"], root / "homes" / host)
        quietly(["tmux", "-L", world["tmux"], "kill-server"])
        time.sleep(2)
    stamps = []
    for line in (folder / "started.jsonl").read_text().splitlines() if (folder / "started.jsonl").exists() else []:
        with contextlib.suppress(ValueError, KeyError):
            row = json.loads(line)
            if row["label"] != "harness":
                stamps.append((row["label"], decode(row["stamp"])))
    for number, wait in ((signal.SIGTERM, 10.0), (signal.SIGKILL, 5.0)):
        left = [(label, one) for label, one in stamps if one is not None and one.alive()]
        for label, one in left:
            say(f"{label} (process {one.pid}) was still there: {signal.Signals(number).name}")
            with contextlib.suppress(ProcessLookupError):
                os.kill(one.pid, number)
        until = time.monotonic() + wait
        while any(one.alive() for _, one in left) and time.monotonic() < until:
            time.sleep(0.2)
    return [f"{label} (process {one.pid})" for label, one in stamps if one is not None and one.alive()]


def run(folder: Path, hours: float, scratch: Path, handoff_at: float = 0.0) -> int:
    folder.mkdir(parents=True, exist_ok=True)
    if (folder / "samples.jsonl").exists():
        print(f"{folder} has a run already", file=sys.stderr)
        return 1
    one = Run(folder, hours, scratch, handoff_at)

    def asked(number: int, _frame) -> None:
        one.stop = f"asked to stop ({signal.Signals(number).name})"
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, asked)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)            # the terminal it was started from may close
    code = 0
    try:
        one.say(f"begins, process {os.getpid()}, scratch {scratch}")
        one.begin()
        one.go()
    except BaseException as exc:                            # whatever it is, what was started is ended below
        one.say(f"IT FAILED: {type(exc).__name__}: {str(exc)[-1500:]}")
        one.write("samples.jsonl", {"kind": "ended", "why": f"it failed ({type(exc).__name__})", "wall": time.strftime("%F %T")})
        code = 1
    finally:
        if (folder / "world.json").exists():
            left = end(folder, one.say)
            # ASKED OF THE WORLD TOO, and only said: a process that names its folder and is on no record of ours.
            strays = [f"{pid}: {cmd[:120]}" for pid, cmd in one.world.processes().items()] if hasattr(one, "world") else []
            one.say(f"ended; left on record: {left or 'nothing'}; naming its folder: {strays or 'nothing'}")
    head, rows, last = load(folder)
    if rows:
        (folder / "result.txt").write_text(words(head, judge(head, rows, last)) + "\n")
    return code


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("what", choices=("run", "read", "end"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--hours", type=float, default=8.0)
    parser.add_argument("--scratch", type=Path, help="a short path: sockets lie in it")
    parser.add_argument("--warm", type=float, default=WARM, help="seconds left out at the beginning, for `read`")
    parser.add_argument("--handoff-at", type=float, default=0.0, metavar="MINUTE", help="hand the session to another host in that minute of the run (15 at the least)")
    args = parser.parse_args()
    if args.handoff_at and not 15 <= args.handoff_at < args.hours * 60:
        parser.error("--handoff-at: from minute 15 on, when the copy is there, and before the run is over")
    sys.path.insert(0, str(CODE / "src"))
    if args.what == "read":
        head, rows, last = load(args.folder)
        print(words(head, judge(head, rows, last, warm=args.warm)))
        return 0
    if args.what == "end":
        left = end(args.folder, print)
        print("left:", left or "nothing")
        return bool(left)
    if args.scratch is None:
        parser.error("--scratch is needed: the session's own folders, in a place of their own")
    return run(args.folder.resolve(), args.hours, args.scratch.resolve(), args.handoff_at * 60)


if __name__ == "__main__":
    sys.exit(main())
