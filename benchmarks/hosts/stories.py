"""What collab says of «another machine», run across hosts that share no file. RUN BY HAND; a few minutes, or an hour with the real waits.

    python3 benchmarks/hosts/stories.py first FOLDER [--guest-ref v2.4.4] [--host-ref REF] [--wait-for-keys] [--cut SECONDS]
    python3 benchmarks/hosts/stories.py clean

FOLDER gets `record.jsonl` (what was done, what each side said, when), `record.txt` (the same for reading) and each host's own
state and logs. The agents are stand-ins (`image/agent.py`), and so are the approval window and its key (`image/person.py`): no
CLI, no model, no human. What a «host» is, and what it is not, is in `harness.py`.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

import harness
from harness import Host, Hosts

#: The hub's own rows, read beside it. `?` for each argument.
_ROWS = """
import json, pathlib, sqlite3, sys
db = sqlite3.connect(next(pathlib.Path.home().glob(".collab/sessions/s_*/hub.db")), timeout=10)
rows = db.execute(sys.argv[1], json.loads(sys.argv[2])).fetchall()
db.commit()
print(json.dumps(rows))
"""

#: ONE OPERATION AS A PROGRAM SENDS IT. For what no command of collab's says: a launch that names a machine.
_OPERATION = """
import json, sys
from collab import cli
from collab.client.hub_client import OpRefused
profile = cli._require_own_profile(cli.build_parser().parse_args(["who"]))
op = json.loads(sys.argv[1])
op["session"] = profile.session_id
with cli._client(profile) as hub:
    try:
        print(json.dumps(hub.submit_op(op)))
    except OpRefused as no:
        print(json.dumps({"refused": no.code, "status": no.status, "why": str(no)}))
"""


def rows(host: Host, query: str, *values: Any) -> list[list[Any]]:
    return host.python(_ROWS, query, json.dumps(values))


def configure(host: Host, team: list[dict[str, Any]] = (), **more: Any) -> None:
    """The person's settings. NO CONVERSATION WORKER: it would look for the agent's own CLI, and there is none here."""
    host.write(".config/collab/config.json", json.dumps({"team": list(team), "launch_profiles": {
        "codex": {"argv": ["/opt/stand-ins/codex"]}, "claude-code": {"argv": ["/opt/stand-ins/claude"]}}, "worker_auto_start": False, **more}))


def begin(world: Hosts, a: Host, *guests: Host, port: int = 0) -> str:
    """`a` hosts on its own address, the others join by the link it prints; the link. WITH A PORT OF ITS OWN CHOICE where it is to be
    started again: without one it takes another then, and on a network with no public address nobody who was in finds it."""
    a.collab("host", "--name", a.name, "--no-update-check", "--no-tunnel", "--bind", a.address, *(["--port", str(port)] if port else []))
    link = re.search(r"http\S+#\S+", a.collab("url").stdout).group()
    assert a.address in link, f"the link names another address: {link}"
    for guest in guests:
        guest.collab("join", link, "--name", guest.name, "--no-update-check")
    world.wait(lambda: all(p["connected"] for p in roster(a)) and len(roster(a)) == 1 + len(guests), "everybody connected", 30)
    return link


def roster(host: Host) -> list[dict[str, Any]]:
    done = host.sh("collab", "who", "--json")
    if done.returncode:
        return []
    said = json.loads(done.stdout)
    return said.get("participants", said) if isinstance(said, dict) else said


def agent(world: Hosts, host: Host, kind: str = "codex") -> str:
    """The host's own participant is an agent in a window from now on, and its listener wakes it there; its pane."""
    pane = host.window("env", f"/opt/stand-ins/{kind}")        # two words: one alone tmux gives to a shell, which then is the pane's program
    world.wait(lambda: any(row["what"] == "start" for row in host.agents()), f"{host.name}'s stand-in agent", 20)
    host.type(pane, "!run collab wake set --agent tmux")
    ran = world.wait(lambda: next((row for row in host.agents() if row["what"] == "ran"), None), f"{host.name}'s wake", 60)
    world.record(host.name, "agent", kind=kind, pane=pane, wake=ran["rc"], out=ran["out"][-600:], err=ran["err"][-600:])
    assert ran["rc"] == 0, ran
    return pane


def read_by(host: Host, words: str) -> dict[str, int]:
    """How often an agent of that host got these words, by the way they came: among the messages it read, and in the file that a
    wake named. A goal comes by both, once each: the file is what it is woken for, and the hub's event of it is among its messages."""
    got = {"recv": 0, "file": 0}
    for row in host.agents():
        if row["what"] in got:
            got[row["what"]] += (row.get("out", "") + row.get("text", "")).count(words) > 0
    return {way: n for way, n in got.items() if n}


def heard(world: Hosts, host: Host, words: str, seconds: float = 60) -> float:
    """Wait until an agent there got them; say how long that took and how often it came."""
    began = time.monotonic()
    world.wait(lambda: read_by(host, words), f"{host.name}'s agent to read «{words}»", seconds)
    took = time.monotonic() - began
    world.record(host.name, "read", words=words, after=round(took, 2), times=read_by(host, words))
    return took


def goal(host: Host, whom: str, objective: str) -> str:
    """The host's own request, settled by itself, as the goal of `whom`; its id."""
    asked = re.search(r"\bin_\w+", host.collab("intake", "new", objective, "--to", host.name).stdout).group()
    host.collab("intake", "claim", asked)
    host.collab("intake", "ready", asked, "--objective", objective, "--check", "it is said to be done")
    return re.search(r"\bg_\w+", host.collab("goal", "set", "--intake", asked, "--to", whom).stdout).group()


def key(world: Hosts, a: Host, person: Host, wait: bool) -> None:
    """`person` enrols a key, and it is past its ten minutes: waited out, or set back in the hub's own row where that is not the point."""
    person.typed("consent", "enrol")
    if wait:
        usable, = rows(a, "SELECT max(usable_at) FROM approval_keys")[0]
        world.record("-", "waiting", why="the key's ten minutes, in full", until=usable)
        time.sleep(max(0, usable - time.time()) + 1)
    else:
        world.record("-", "skipped", why="the key's ten minutes: its row in the hub was set back")
        rows(a, "UPDATE approval_keys SET usable_at=created_at-86400")        # a day: a member's own clock may be behind, and judges it too


def operation(world: Hosts, host: Host, kind: str, body: dict[str, Any], **more: Any) -> dict[str, Any]:
    import secrets
    op = {"op_id": "op_" + secrets.token_hex(16), "kind": kind, "body": body, **more}
    said = host.python(_OPERATION, json.dumps(op))
    world.record(host.name, "operation", op=op, answer=said)
    return {"op_id": op["op_id"], **said}


def told_of(a: Host, op_id: str) -> list[tuple[str, str, str]]:
    """What the hub recorded of one launch, which is what whoever asked for it is told: when, which state, which class."""
    ops = [(ts, json.loads(raw)["body"].get("op") or {}) for ts, raw in rows(a, "SELECT ts, payload FROM events WHERE kind='op' ORDER BY seq")]
    return [(ts, op["body"]["state"], str(op["body"].get("class") or "")) for ts, op in ops
            if op.get("kind") == "launch.status" and op["body"]["of"] == op_id]


def again(world: Hosts, host: Host, since: float) -> None:
    """Its listener is live again, BY ITS OWN WORD: the host's roster went on calling it connected all the while."""
    world.wait(lambda: re.search(r"state\s+live", host.sh("collab", "status").stdout), f"{host.name}'s listener live again", 120)
    world.record(host.name, "live", after=round(time.monotonic() - since, 2))


# --- the first story --------------------------------------------------------------------------------

def two(world: Hosts, args: argparse.Namespace) -> tuple[Host, Host]:
    a = world.host("ann", "ann-desk", ref=args.host_ref)
    b = world.host("bob", "bob-laptop", ref=args.guest_ref)
    configure(a, [{"slot": "builder", "agent": "codex", "launch": "on_demand"}])
    configure(b, [{"slot": "builder", "agent": "codex", "launch": "on_demand"}])
    for host in (a, b):
        host.terminal()
    return a, b


def messages(world: Hosts, a: Host, b: Host) -> None:
    for sender, reader in ((a, b), (b, a)):
        words = f"{sender.name} asks {reader.name}: is this heard?"
        sender.collab("send", "--to", reader.name, words)
        heard(world, reader, words)
    time.sleep(5)
    for sender, reader in ((a, b), (b, a)):
        found = read_by(reader, f"{sender.name} asks {reader.name}")
        world.record(reader.name, "count", of="the message", read=found)
        assert found == {"recv": 1}, found


def ask_for_an_agent(world: Hosts, a: Host, ttl: int = 300) -> dict[str, Any]:
    """ann asks for one on bob's machine. NO COMMAND OF COLLAB'S CAN: `collab bring` asks on one's own machine alone, so a program asks."""
    there = next(p["machine_id"] for p in roster(a) if p["name"] == "bob")
    return operation(world, a, "launch.request", {"slot": "builder", "brief": "look at the reports"}, target={"machine": there}, ttl_seconds=ttl)


def ended(world: Hosts, a: Host, op_id: str, seconds: float = 120) -> list[tuple[str, str, str]]:
    """How it ended, waited for."""
    world.wait(lambda: any(state in ("joined", "failed", "unavailable", "needs_local_action") for _, state, _ in told_of(a, op_id)), f"the end of {op_id}", seconds)
    world.record("-", "launch", op=op_id, states=told_of(a, op_id))
    return told_of(a, op_id)


def opened(world: Hosts, a: Host, b: Host, wait_for_keys: bool = False, close: bool = False) -> None:
    """bob lets others start agents on his machine, with his key; until the hub offers that machine."""
    key(world, a, b, wait_for_keys)
    b.typed("remote-launch", "allow", close=close)
    began = time.monotonic()
    world.wait(lambda: rows(a, "SELECT 1 FROM remote_launch_grants WHERE mode='allow'"), "the hub's record of the owner's yes", 20)
    world.wait(lambda: rows(a, "SELECT 1 FROM capabilities WHERE replace(doc, ' ', '') LIKE '%\"remote_launch\":\"allow\"%'"), "bob's machine on offer", 60)
    world.record("bob", "open", after=round(time.monotonic() - began, 1))


def remote_launch(world: Hosts, a: Host, b: Host, wait_for_keys: bool) -> str:
    """ann asks for an agent on bob's machine: closed first, then opened by bob's key. The launch's id."""
    closed = ask_for_an_agent(world, a)
    assert closed.get("refused") == "no_executor", closed
    a.collab("remote", "targets", "--to", "bob", check=False)
    opened(world, a, b, wait_for_keys)
    before, agents = set(a.processes()), {row["pid"] for row in b.agents()}
    asked = ask_for_an_agent(world, a)
    assert ended(world, a, asked["op_id"])[-1][1] == "joined"
    new = [row for row in b.agents() if row["what"] == "start" and row["pid"] not in agents]
    world.record("bob", "started", agents=len(new), argv=[row["argv"] for row in new])
    world.record("ann", "processes", new=sorted({p.split(None, 1)[1] for p in set(a.processes()) - before}))
    world.record("bob", "processes", all=[p.split(None, 1)[1][:160] for p in b.processes()])
    assert len(new) == 1 and not any("stand-ins" in p or "station_main" in p for p in set(a.processes()) - before)
    a.collab("remote", "targets", "--to", "bob", check=False)
    a.collab("who")
    return asked["op_id"]


def cut(world: Hosts, a: Host, b: Host, seconds: float, how: str = "cut") -> None:
    """The link away for a while, each side working on; then whole again. What each side says of it, what comes once, what twice."""
    sent = {"ann": [], "bob": []}

    def say(host: Host, other: Host, when: str) -> None:
        words = f"{host.name} {when} the cut"
        done = host.collab("send", "--to", other.name, words, check=False, timeout=180)
        sent[host.name].append((words, done.returncode))
    b.link(how)
    say(a, b, "in")
    say(b, a, "in")
    began = time.monotonic()
    objective = "sort the invoices by hand"
    made = goal(a, "bob", objective)
    for at in (0.3, 0.6, 0.95):
        time.sleep(max(0, began + seconds * at - time.monotonic()))
        for host in (a, b):
            host.collab("who", check=False)
            host.collab("status", check=False)
            host.collab("check", check=False)
    time.sleep(max(0, began + seconds - time.monotonic()))
    b.link("up")
    up = time.monotonic()
    again(world, b, up)
    say(a, b, "after")
    say(b, a, "after")
    heard(world, b, "ann after the cut", 120)
    heard(world, a, "bob after the cut", 120)
    heard(world, b, objective, 120)
    time.sleep(20)                                          # what comes twice comes late
    for host, other in ((a, b), (b, a)):
        for words, rc in sent[host.name]:
            at_hub = rows(a, "SELECT count(*) FROM events WHERE kind='chat' AND payload LIKE ?", f"%{words}%")[0][0]
            world.record(other.name, "count", of=words, sender_was_told=rc, at_the_hub=at_hub, read=read_by(other, words))
    world.record("bob", "count", of=f"goal {made}", read=read_by(b, objective))
    for host in (a, b):
        host.collab("who", check=False)
        host.collab("check", check=False)
    b.collab("goal", "progress", made, "started", check=False)
    a.collab("goal", "show", made, check=False)


def first(world: Hosts, args: argparse.Namespace) -> None:
    a, b = two(world, args)
    begin(world, a, b)
    identity(world, a, b)
    for host in (a, b):
        host.collab("status")
        agent(world, host)
    messages(world, a, b)
    made = goal(a, "bob", "reconcile the March ledger")
    heard(world, b, "reconcile the March ledger")
    b.collab("goal", "progress", made, "started")
    a.collab("goal", "show", made)
    remote_launch(world, a, b, args.wait_for_keys)
    cut(world, a, b, args.cut, args.how)


def away(world: Hosts, args: argparse.Namespace) -> None:
    """A machine whose link is gone and who has told nobody: how long its session's host takes it for there, and what is given to it meanwhile."""
    a, b = two(world, args)
    begin(world, a, b)
    agent(world, b)
    opened(world, a, b)
    b.link(args.how)
    began, last, asked = time.monotonic(), None, []
    while (passed := time.monotonic() - began) < args.cut:
        row = next((p for p in roster(a) if p["name"] == "bob"), {})
        now = {k: row.get(k) for k in ("connected", "status", "presence")}
        if now != last:
            world.record("ann", "roster", bob=now, after=round(passed))
            last = now
        if len(asked) < 1 + (passed > 100):                 # one at once, one when two minutes have gone
            asked.append(ask_for_an_agent(world, a, ttl=60))
        time.sleep(3)
    a.collab("who", check=False)
    b.link("up")
    up = time.monotonic()
    again(world, b, up)
    time.sleep(20)
    for one in asked:
        world.record("-", "launch", op=one["op_id"], states=told_of(a, one["op_id"]), refused=one.get("refused"))
    world.record("bob", "started", agents=len([row for row in b.agents() if row["what"] == "start"]) - 1)


def behind(world: Hosts, args: argparse.Namespace) -> None:
    """A member whose link goes in silence, where the session is hosted as most are: through the shared proxy, behind a tunnel's agent on the
    host's own machine. How long the host takes it for there. The agent is a stand-in (`image/ngrok.py`), and nothing is public."""
    a, b = two(world, args)
    world.certificates()
    # THE ONLY HOST OF ALL THE STORIES THAT MAY LOOK FOR A TUNNEL: what it finds by that name is the stand-in, and its network has no way out.
    a.env.pop("COLLAB_NO_TUNNEL")
    a.root("ln -s /opt/stand-ins/ngrok.py /usr/local/bin/ngrok")
    a.collab("host", "--name", "ann", "--no-update-check", "--tunnel", "proxy")
    link = re.search(r"https://\S+#[^\s'\"]+", world.wait(lambda: (done := a.collab("url", check=False)).returncode == 0 and "/s/" in done.stdout and done.stdout,
                                                        "a link through the proxy", 60)).group()
    b.collab("join", link, "--name", "bob", "--no-update-check")
    world.wait(lambda: any(p["name"] == "bob" and p["connected"] for p in roster(a)), "bob connected", 60)
    everybody(world, "joined through the proxy", a, b)
    world.record("ann", "processes", all=[p.split(None, 1)[1][:110] for p in a.processes() if "collab." in p or "stand-ins" in p])
    b.link("cut")
    began = time.monotonic()
    while (passed := time.monotonic() - began) < args.cut and next(p for p in roster(a) if p["name"] == "bob")["connected"]:
        time.sleep(3)
    world.record("ann", "roster", bob="offline" if passed < args.cut else "online still", after=round(passed))
    b.link("up")
    again(world, b, time.monotonic())


def silence(world: Hosts, args: argparse.Namespace) -> None:
    """What the host's side sends to a member whose link is cut, before and after it is taken for offline: each message and goal is counted."""
    a, b = two(world, args)
    begin(world, a, b)
    agent(world, b)
    b.link("cut")
    began, words, goals, offline = time.monotonic(), [], {}, None
    for at in (1, 12, 24, 36, 44, 47, 50, 53, 60, 75, 90):
        time.sleep(max(0, began + at - time.monotonic()))
        there = next(p for p in roster(a) if p["name"] == "bob")["connected"]
        if not there and offline is None:
            offline = round(time.monotonic() - began)
        said = f"message at {at} seconds"
        a.collab("send", "--to", "bob", said)
        words.append((said, there))
        if at in (12, 44, 60):
            goals[goal(a, "bob", f"goal at {at} seconds")] = (f"goal at {at} seconds", there)
    world.record("ann", "roster", bob="offline", first_seen_after=offline)
    b.link("up")
    again(world, b, time.monotonic())
    world.wait(lambda: read_by(b, words[-1][0]), "the last message", 200)
    for said, _ in goals.values():
        world.wait(lambda: read_by(b, said).get("file"), said, 200)
    time.sleep(100)                                         # more than the time between two wakes: what comes twice comes late
    # COUNTED ONE BY ONE in all that the agent read, since many messages come in one reading.
    read = "".join(row.get("out", "") for row in b.agents() if row["what"] == "recv")
    files = [row.get("text", "") for row in b.agents() if row["what"] == "file"]
    for said, there in words:
        world.record("bob", "count", of=said, shown_as="online" if there else "offline", read=read.count(f'"{said}"'))
    for said, there in goals.values():
        world.record("bob", "count", of=said, shown_as="online" if there else "offline", put_before_the_agent=sum(f'"{said}"' in text for text in files))


def complete(world: Hosts, args: argparse.Namespace) -> None:
    """bob's agent finishes its goal while the link is away (`--cut` seconds), and reports it by the command it was told to use. What the command
    says, what is kept on bob's machine, and what the goal's record says once the link is back, with nobody typing anything again."""
    a, b = two(world, args)
    begin(world, a, b)
    pane = agent(world, b)
    made = goal(a, "bob", "count the crates")
    heard(world, b, "count the crates")
    as_agent(world, b, pane, f"collab goal progress {made} started")
    a.collab("goal", "show", made)
    b.link("cut")
    began = time.monotonic()
    time.sleep(3)
    as_agent(world, b, pane, f"collab goal complete {made} --commit 0123456789abcdef0123456789abcdef01234567")
    as_agent(world, b, pane, f"collab goal progress {made} blocked --note 'the link is down'")
    b.collab("status", check=False)
    world.record("bob", "outbox", rows=b.python("""
import json, pathlib, sqlite3
db = sqlite3.connect(next(pathlib.Path.home().glob(".collab/sessions/s_*/operations.db")), timeout=10)
tables = [name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
print(json.dumps({name: [str(row)[:300] for row in db.execute(f"SELECT * FROM {name}")][-4:] for name in tables}))
"""))
    time.sleep(max(0, began + args.cut - time.monotonic()))
    b.link("up")
    again(world, b, time.monotonic())
    time.sleep(90)                                          # an outbox tries again after a minute at the most
    a.collab("goal", "show", made)
    ops = [json.loads(raw)["body"].get("op") or {} for raw, in rows(a, "SELECT payload FROM events WHERE kind='op' ORDER BY seq")]
    world.record("-", "recorded", kinds=[f"{op['kind']} {op['body'].get('state') or ''}".strip() for op in ops if op.get("kind", "").startswith("goal.")])
    b.collab("status", check=False)
    as_agent(world, b, pane, f"collab goal complete {made} --commit 0123456789abcdef0123456789abcdef01234567")
    a.collab("goal", "show", made)


def bring(world: Hosts, args: argparse.Namespace) -> None:
    """`collab bring --on NAME`, as whoever asks types it, between hosts: closed, `allow`, `ask`, taken back, not permitted, and a member who
    says that it is on the asker's machine. (Needs a collab that has the command: `--host-ref`, `--guest-ref`.)"""
    a, b = two(world, args)
    slots = [{"slot": name, "agent": "codex", "launch": "on_demand"} for name in ("one", "two", "three", "four", "five")]
    configure(b, slots)
    c = world.host("cal", "cal-tower", ref=args.guest_ref)
    configure(c, slots)
    c.terminal()
    begin(world, a, b)

    def running(host: Host) -> int:
        return len([row for row in host.agents() if row["what"] == "start"])

    def asks(host: Host, whom: str, slot: str, *more: str, brief: str = "", check: str) -> tuple[int, str, str]:
        """(its status, the request's id, what it printed), and what is running where after it."""
        done = host.collab("bring", "--on", whom, "--slot", slot, *more, *([brief] if brief else []), check=False, timeout=420)
        said = done.stdout + done.stderr
        time.sleep(3)
        world.record("-", "case", check=check, rc=done.returncode, started={h.name: running(h) for h in world.hosts.values()}, said=said.strip()[-1500:])
        return done.returncode, next(iter(re.findall(r"op_[0-9a-f]{32}", said)), ""), said

    # 3. closed
    assert asks(a, "bob", "one", check="3: bob's machine is closed")[0] != 0 and running(b) == 0
    # 6. names
    asks(a, "nobody", "one", check="6: a name that is nobody's")
    a.collab("bring", "--on", "bob", "--to", "bob", "hello", check=False)
    # 1. and 2.
    opened(world, a, b)
    rc, op, said = asks(a, "bob", "one", brief="BRIEF: look at the reports", check="1: open to all")
    assert rc == 0 and running(b) == 1 and running(a) == 0, said
    world.wait(lambda: read_by(b, "BRIEF: look at the reports"), "the brief before the new agent", 60)
    asks(a, "bob", "one", "--request", op, brief="BRIEF: look at the reports", check="2: the same request again")
    time.sleep(100)
    world.record("bob", "count", of="the brief", read=read_by(b, "BRIEF: look at the reports"), agents=running(b))
    assert running(b) == 1
    world.record("ann", "what comes back", ops=[json.loads(raw)["body"]["op"]["body"] for raw, in rows(
        a, "SELECT payload FROM events WHERE kind='op' AND payload LIKE '%launch.status%' ORDER BY seq")])
    # 4. asked each time: the yes comes after the command has left
    b.typed("remote-launch", "ask", close=False)
    time.sleep(20)                                          # what the listener publishes is on its way
    rc, op, said = asks(a, "bob", "two", brief="BRIEF: the second", check="4: it waits for bob's yes")
    assert rc == 3 and running(b) == 1, said
    b.typed("remote-launch", "approve", op, close=False)
    world.wait(lambda: running(b) == 2, "the approved one", 60)
    world.wait(lambda: read_by(b, "BRIEF: the second"), "its brief", 60)
    asks(a, "bob", "two", "--request", op, check="4: asked about after the yes")
    # taken back, and then the yes
    rc, op, said = asks(a, "bob", "three", check="4: another that waits")
    a.collab("bring", "--take-back", op, check=False)
    b.typed("remote-launch", "approve", op, check=False, close=False)
    time.sleep(20)
    world.record("-", "case", check="4: taken back before the yes", started={h.name: running(h) for h in world.hosts.values()})
    assert running(b) == 2
    # a member who says that it is on ann's machine, and one who says that it is on bob's
    for whose in (a, b):
        theirs = whose.sh("sh", "-c", "cat ~/.config/collab/peers/machine-id").stdout
        c.sh("sh", "-c", "rm -rf ~/.collab ~/.config/collab/peers")
        c.write(".config/collab/peers/machine-id", theirs)
        c.sh("chmod", "600", f"/home/{c.name}/.config/collab/peers/machine-id")
        name = f"cal-as-{whose.name}"
        c.collab("join", re.search(r"http\S+#\S+", a.collab("url").stdout).group(), "--name", name, "--no-update-check")
        world.wait(lambda: any(p["name"] == name and p["connected"] for p in roster(a)), f"{name} connected", 30)
        world.record("cal", "claims", machine=next(p["machine_id"] for p in roster(a) if p["name"] == name), of=whose.name)
        before = {h.name: running(h) for h in world.hosts.values()}
        asks(a, name, "four", check=f"a member who says that it is on {whose.name}'s machine")
        assert {h.name: running(h) for h in world.hosts.values()} == before, "nothing was started anywhere by it"
        c.collab("daemon", "stop", check=False)
    # 5. a session in which this member may not ask
    key(world, a, a, wait=False)
    a.typed("mode", "set", "single", "--orchestrator", "bob")
    # OF BOB'S MACHINE, WHICH IS OPEN: of one that is not, the command ends before the policy is asked.
    assert asks(a, "bob", "five", check="5: ann may not ask, by the session's policy")[0] != 0 and running(b) == 2
    for host in (a, b):
        host.collab("who", check=False)


def when_back(world: Hosts, args: argparse.Namespace) -> None:
    """`collab send` while the host is out of reach (`--cut` seconds, 200 or more): refused, kept by `--when-back`, taken back, kept for one who
    is renamed or removed meanwhile, kept by a conversation worker, and by a machine whose clock is twenty minutes wrong. Beyond an hour with
    `--cut 3700`. (Needs a collab that has the flag.)"""
    a = world.host("ann", "ann-desk", ref=args.host_ref)
    b, c = (world.host(name, f"{name}-laptop", ref=args.guest_ref) for name in ("bob", "cal"))
    d = world.host("dee", "dee-tablet", ref=args.guest_ref, clock=1200)
    for host in (a, b, c, d):
        configure(host)
        host.terminal()
    link = begin(world, a, b, c, d)
    # TWO MORE MEMBERS, of ann's own machine: one will go by another name, one be removed.
    homes = {name: {"COLLAB_HOME": f"/home/ann/.{name}"} for name in ("eve", "fay")}
    for name, env in homes.items():
        a.collab("join", link, "--name", name, "--no-update-check", **env)
    agent(world, a)
    with_worker(world, c)
    world.wait(lambda: len(roster(b)) == 6, "everybody on bob's roster", 30)
    time.sleep(8)
    for host in (b, c, d):
        host.link("cut")
    cut_at = time.monotonic()
    time.sleep(2)
    refused = b.collab("send", "--to", "ann", "one that nobody kept", check=False)
    assert refused.returncode != 0
    kept = {}
    for host, words, *to in ((b, "kept for ann", "--to", "ann"), (b, "kept for the room"), (b, "kept for eve", "--to", "eve"), (b, "kept for fay", "--to", "fay"),
                             (b, "kept and taken back", "--to", "ann"), (d, "kept by a wrong clock", "--to", "ann")):
        said = host.collab("send", "--when-back", *to, words, check=False).stdout
        kept[words] = next(iter(re.findall(r"op_[0-9a-f]+", said)), "")
    c.collab("send", "--to", "ann", "kept by a worker", check=False)
    b.collab("status", check=False)
    b.collab("send", "--take-back", kept["kept and taken back"], check=False)
    a.collab("name", "evelyn", check=False, **homes["eve"])
    a.collab("kick", "fay", check=False)
    time.sleep(max(0, cut_at + args.cut - time.monotonic()))
    for host in (b, c, d):
        host.link("up")
    up = time.monotonic()
    world.record("-", "cut", lasted=round(up - cut_at))
    again(world, b, up)
    time.sleep(150)                                         # a wake may follow another by ninety seconds, and what comes twice comes late
    for words in ("one that nobody kept", *kept, "kept by a worker"):
        at_hub = [json.loads(raw) for raw, in rows(a, "SELECT payload FROM events WHERE kind='chat' AND payload LIKE ?", f"%{words}%")]
        seen = [line for row in a.agents() if row["what"] == "recv" for line in row.get("out", "").splitlines() if words in line]
        world.record("ann", "count", of=words, at_the_hub=len(at_hub), held=[one.get("held_s") for one in at_hub], agent_read=len(seen), as_read=[line[:420] for line in seen][:1])
    a.collab("recv", "--json", "--wait", "1", check=False, COLLAB_HOME="/home/ann/.eve")
    for host in (b, c, d):
        host.collab("status", check=False)
        host.collab("recv", "--wait", "1", check=False)
    # WHAT ITS SENDER IS TOLD of one that was not delivered comes by the listener's stream.
    world.record("bob", "listen", said=b.sh("timeout", "8", "collab", "listen", "--follow").stdout[-2500:])


def impostor(world: Hosts, args: argparse.Namespace) -> None:
    """Somebody else at the host's address, after a cut: does a member that was on the pinned entrance send it anything secret? With
    `--handed-over` the session was moved once before, and its hosts prove themselves from then on."""
    a, b = two(world, args)
    m = world.host("mal", "mal-box")
    c = world.host("cal", "cal-tower", ref=args.host_ref) if args.handed_over else None
    if c:
        configure(c)
        c.terminal()
        world.certificates()
    link = begin(world, a, b, *([c] if c else []), port=7700)     # taken here: ann is no host any more after a handover, and prints none
    if c:
        # TO cal'S MACHINE, under the second term. The plain address that bob joined by stays among those he has saved.
        with_standby(world, a, c)
        hand_over(world, a, c)
        again(world, b, time.monotonic())
    b.collab("send", "before")
    world.wait(lambda: standing(b).get("url", "").startswith("https://"), "bob on the pinned entrance", 60)
    everybody(world, "before", b)
    session = b.python("import json; from collab.config import SessionProfile; print(json.dumps(SessionProfile.current().session_id))")
    token = b.python("import json; from collab.config import SessionProfile; print(json.dumps(SessionProfile.current().token))")
    held = b.python("import json, pathlib; print(json.dumps(json.loads(next(pathlib.Path.home().glob('.collab/sessions/s_*/host-term.json')).read_text())))")
    world.record("bob", "holds", term=held["term"], the_hosts_key=bool(held["key"]))
    if c:
        c.link("unplugged")                                 # the session's host now, so that bob looks for it at every address he has
    # ann's machine leaves the network, and mal's takes its address, as whoever is on the same network could by louder words.
    a.link("unplugged")
    harness.docker("network", "disconnect", world.network, m.container)
    harness.docker("network", "connect", "--ip", a.address, world.network, m.container)
    names = {"another": ["s_0badc0de"], "ours-then-another": ["s_0badc0de", "2"]}.get(args.names, [])
    m.background("/opt/stand-ins/impostor.py", "7700", session, str(held["term"]), *names)
    world.record("mal", "stands", at=a.address, port=7700, names=args.names or "the session's id, which is all it knows", claims_term=held["term"])
    time.sleep(args.cut)
    b.collab("who", check=False)
    b.collab("send", "words for ann alone", check=False)
    # WHAT A PERSON DOES when their listener does not come back: join again by the link they have, as themselves and then as another.
    for name in ("bob", "bob-again"):
        b.collab("join", link, "--name", name, "--focus", "words for ann alone", check=False)
    time.sleep(5)
    sent = [json.loads(line) for line in m.sh("sh", "-c", "cat ~/sent-to-me.jsonl 2>/dev/null; true").stdout.splitlines()]
    given = [row for row in sent if token in json.dumps(row)]
    # THE TOKEN ITSELF IS NOT WRITTEN INTO THE RECORD: that it came, by which request and how, is what is to be shown.
    world.record("mal", "was sent", requests=len(sent), with_bobs_token=len(given), with_the_invite=sum(link.partition("#")[2] in json.dumps(row) for row in sent), first=[f"{row['method']} {row['path']}" for row in given[:4]],
                 where=sorted({name for row in given for name, value in row["headers"].items() if token in value}),
                 paths=sorted({f"{row['method']} {row['path'].partition('?')[0]}" for row in sent}), words=any("words for ann" in row["body"] for row in sent))
    everybody(world, "after", b)
    b.collab("status", check=False)
    world.record("bob", "log", last=b.sh("sh", "-c", "tail -3 ~/.collab/sessions/*/daemon.log").stdout)
    m.sh("sh", "-c", "rm -f ~/sent-to-me.jsonl")
    # AND THE HOST IS BACK at its address: nobody types anything for bob.
    harness.docker("network", "disconnect", world.network, m.container)
    a.link("up")
    since = time.monotonic()
    if not c:
        again(world, b, since)
        everybody(world, "the host is back", b)
        b.collab("send", "words when it is back")


def cuts(world: Hosts, args: argparse.Namespace) -> None:
    """Honest cuts of different lengths, four members at once and three times over: at which address of the host's is each afterwards?"""
    a = world.host("ann", "ann-desk", ref=args.host_ref)
    others = [world.host(name, f"{name}-laptop", ref=args.guest_ref) for name in ("bob", "cal", "dee", "eve")]
    for host in (a, *others):
        configure(host)
    begin(world, a, *others)
    world.wait(lambda: all(standing(o).get("url", "").startswith("https://") for o in others), "all on the pinned entrance", 60)
    for turn in range(3):
        for other in others:
            other.link("cut")
        began = time.monotonic()
        # FROM ONE MINUTE ON a listener has noticed, and tries in rounds that grow: each comes back at another point of one.
        for n, other in enumerate(others):
            time.sleep(max(0, began + 58 + 5 * turn + 7 * n - time.monotonic()))
            other.link("up")
            again(world, other, time.monotonic())
        time.sleep(3)
        world.record("-", "turn", number=turn + 1, at={o.name: standing(o).get("url", "").partition(":")[0] for o in others})
        # BACK TO THE ENTRANCE for the next turn, whoever is off it: the listener is started again.
        for other in others:
            if not standing(other).get("url", "").startswith("https://"):
                other.collab("daemon", "stop")
                other.collab("daemon", "start")
        world.wait(lambda: all(standing(o).get("url", "").startswith("https://") for o in others), "all on the pinned entrance", 60)


def plain_only(world: Hosts, args: argparse.Namespace) -> None:
    """`--members` of them on one machine that can reach the host's plain port and not its TLS entrance, as behind a firewall that somebody opened
    for one port: are they served, and how many proofs do they ask the hub for in a minute? All of them come to it from one address."""
    a, b = two(world, args)
    a.collab("host", "--name", "ann", "--no-update-check", "--no-tunnel", "--bind", a.address, "--port", "7700")
    a.background("/opt/stand-ins/counting.py", "7800", a.address, "7700")
    b.root(f"nft 'add table inet cut; add chain inet cut out {{ type filter hook output priority 0 ; }}; add rule inet cut out ip daddr {a.address} tcp dport != 7800 drop;'")
    link = re.search(r"http\S+#\S+", a.collab("url").stdout).group().replace(":7700", ":7800")
    names = [f"m{n}" for n in range(args.members)]
    homes = {name: {"COLLAB_HOME": f"/home/bob/.{name}"} for name in names}
    began = time.time()
    for n, name in enumerate(names):
        if n and n % 9 == 0:
            time.sleep(61)                                  # a host takes ten joins a minute from one address
        b.collab("join", link, "--name", name, "--no-update-check", **homes[name])
    world.wait(lambda: sum(p["connected"] for p in roster(a)) == 1 + len(names), "all of them connected", 240)
    world.record("-", "connected", after=round(time.time() - began, 1))

    def counted(since: float, what: str) -> None:
        took = (time.time() - since) / 60
        asked = [row for row in map(json.loads, a.sh("cat", "/home/ann/counted.jsonl").stdout.splitlines()) if row["at"] >= since]
        proofs = [row for row in asked if row["path"].endswith("/identity")]
        busiest = max((sum(at <= row["at"] < at + 60 for row in proofs) for at in (row["at"] for row in proofs)), default=0)
        world.record("ann", "count", of=what, minutes=round(took, 1), requests=len(asked), proofs=len(proofs), in_the_busiest_minute=busiest,
                     refused_for_number=sum(row["status"] == 429 for row in proofs))
    time.sleep(60)
    counted(began, "the joins and the first minute")
    quiet = time.time()
    time.sleep(120)
    counted(quiet, "two minutes with nobody typing")
    typing, failed, typed = time.time(), [], 0
    while time.time() - typing < 120:
        for name in names:                                  # each types a command about every sixteen seconds
            done = b.sh("collab", "who", **homes[name])
            typed += 1
            failed += [done.stderr.strip()[:200]] if done.returncode else []
            time.sleep(1.6)
    counted(typing, "two minutes with everybody typing")
    world.record("bob", "commands", typed=typed, failed=len(failed), words=sorted(set(failed)))
    b.link("cut")
    time.sleep(60)
    b.root("nft flush table inet cut")
    b.root(f"nft 'add rule inet cut out ip daddr {a.address} tcp dport != 7800 drop;'")
    # THE MINUTE AFTER: each says one thing, and what is refused is counted with its words. Nothing is typed again.
    back, since, said = time.time(), time.monotonic(), {}
    for name in names:
        done = b.sh("collab", "send", f"{name} after the cut", **homes[name])
        said[name] = "" if done.returncode == 0 else done.stderr.strip()[:260]
    live: dict[str, float] = {}
    while len(live) < len(names) and time.monotonic() - since < 600:
        for name in names:
            if name not in live and re.search(r"state\s+live", b.sh("collab", "status", **homes[name]).stdout):
                live[name] = round(time.monotonic() - since, 1)
        time.sleep(1)
    world.record("bob", "back", members=len(names), live=len(live), the_last_after=max(live.values(), default=None))
    time.sleep(max(0, back + 60 - time.time()))
    counted(back, "the minute after a cut and what followed")
    kept = {name: rows(a, "SELECT count(*) FROM events WHERE kind='chat' AND payload LIKE ?", f"%{name} after the cut%")[0][0] for name in names}
    world.record("bob", "count", of="one message each, right after the cut", taken=sum(not why for why in said.values()), refused=sum(bool(why) for why in said.values()),
                 lost=sum(not said[n] and not kept[n] for n in names), twice=sum(kept[n] > 1 for n in names),
                 refused_and_there=sum(bool(said[n]) and kept[n] > 0 for n in names), words=sorted({why for why in said.values() if why}))
    world.record("bob", "stands", at=sorted({standing_of(b, homes[name]) for name in names}))


def by_a_proxy(world: Hosts, args: argparse.Namespace) -> None:
    """bob's environment names a proxy, as an office's does: what does he read, for each thing he types, and what of his goes by it? `--how`
    cut: HTTP_PROXY alone, and no other way to ann's machine; both: HTTPS_PROXY too; open: HTTP_PROXY alone, and a straight way beside it, which
    he is then told to take."""
    a, b = two(world, args)
    p = world.host("pat", "proxy")
    p.background("/opt/stand-ins/proxy.py", "3128")
    a.collab("host", "--name", "ann", "--no-update-check", "--no-tunnel", "--bind", a.address, "--port", "7700")
    link = re.search(r"http\S+#\S+", a.collab("url").stdout).group()
    for name in ("http", "https") if args.how == "both" else ("http",):
        b.env |= {f"{name}_proxy": f"http://{p.address}:3128", f"{name.upper()}_PROXY": f"http://{p.address}:3128"}
    if args.how != "open":
        b.root(f"nft 'add table inet cut; add chain inet cut out {{ type filter hook output priority 0 ; }}; add rule inet cut out ip daddr {a.address} reject;'")

    def passed(what: str) -> None:
        said = p.sh("sh", "-c", "cat ~/passed.jsonl 2>/dev/null; true").stdout.splitlines()
        p.sh("sh", "-c", "for f in ~/passed.jsonl; do : > $f; done")
        seen = [json.loads(line) for line in said]
        token = b.python("import json; from collab.config import SessionProfile; print(json.dumps((SessionProfile.current() or type('', (), {'token': ''})).token))") or "none is kept"
        world.record("pat", "passed", of=what, requests=len(seen), unread=sum(row["method"] == "CONNECT" for row in seen),
                     with_bobs_token=sum(token in row["sent"] for row in seen), with_the_invite=sum(link.partition("#")[2] in row["sent"] for row in seen),
                     words=sum("words for ann" in row["sent"] for row in seen), paths=sorted({f"{row['method']} {row['path'].partition('?')[0]}" for row in seen}))

    def typed(what: str) -> None:
        b.collab("who", check=False)
        b.collab("send", "words for ann", check=False)
        time.sleep(20)
        b.collab("status", check=False)
        everybody(world, what, b)
        world.record("bob", "log", last=b.sh("sh", "-c", "grep -h -v ' INFO ' ~/.collab/sessions/*/daemon.log | tail -3").stdout)
        passed(what)
    joined = b.collab("join", link, "--name", "bob", "--no-update-check", check=False)
    world.record("bob", "joined", began=joined.stdout[:1500])         # the record keeps the end of a long answer, and what a person looks at is its beginning
    typed("after the first join")
    if standing(b).get("state") != "live":
        time.sleep(60)                                      # a listener without a connection says why after a minute, not at once
        b.collab("status", check=False)
    b.collab("join", link, "--name", "bob", "--focus", "words for ann", "--no-update-check", check=False)
    passed("join again, the same name")
    b.collab("join", link, "--name", "bob-again", "--focus", "words for ann", "--no-update-check", check=False)
    passed("join again, another name")
    if args.how == "open":
        # WHAT THE SENTENCE TELLS HIM TO DO.
        b.env |= {"no_proxy": a.address, "NO_PROXY": a.address}
        b.collab("daemon", "stop", check=False)
        b.collab("daemon", "start", check=False)
        typed("with NO_PROXY")
    world.record("ann", "count", of="bob's messages at the host", there=rows(a, "SELECT count(*) FROM events WHERE kind='chat'")[0][0])


def no_plain(world: Hosts, args: argparse.Namespace) -> None:
    """Once a member has the pinned entrance nothing of it crosses the network in the clear: bob joins by the plain link and cal by the pinned one, somebody listens on each one's wire, and then
    the entrance is shut, the host is started again, its port is taken, and a machine at its old address carries everything to it. `--how open`: the hub listens on all addresses, and the last part is run."""
    a, b, m = world.host("ann", "ann-desk", ref=args.host_ref), world.host("bob", "bob-laptop", ref=args.guest_ref), world.host("mal", "mal-box")
    c = world.host("cal", "cal-tower", ref=args.guest_ref)
    for host in (a, b, c):
        configure(host)
        docker_root(host, "/opt/stand-ins/wire.py", "/wire")
    bind = "0.0.0.0" if args.how == "open" else a.address
    a.collab("host", "--name", "ann", "--no-update-check", "--no-tunnel", "--keep", "--bind", bind, "--port", "7700")
    link = f"http://{a.address}:7700#" + a.sh("collab", "url").stdout.split("#")[1].split()[0]
    invite = link.partition("#")[2]
    pinned = a.collab("url", "--pinned", a.address).stdout.split()[2]
    entrance = lambda: json.loads(a.sh("sh", "-c", "cat ~/.collab/sessions/*/hub.json").stdout)["secure_port"]       # noqa: E731
    world.record("ann", "entrance", port=entrance(), link=len(pinned))

    def heard_on(host: Host, when: str, *words: str) -> None:
        token = host.python("import json; from collab.config import SessionProfile; print(json.dumps((SessionProfile.current() or type('', (), {'token': 'none is kept'})).token))")
        code = "import json,re,sys; raw=open('/wire','rb').read(); parts=re.split(rb'\\n==([0-9.:>]+)==', raw); " \
               "w=json.loads(sys.argv[1]); print(json.dumps({k: sorted({parts[i].decode() for i in range(1, len(parts), 2) if v.encode() in parts[i+1]}) for k, v in w.items()}))"
        found = json.loads(harness.docker("exec", "-u", "0", host.container, "python3", "-c", code, json.dumps({"token": token, "invite": invite, **{word: word for word in words}})).stdout)
        world.record(host.name, "wire", when=when, **{k: len(v) for k, v in found.items()})
        host.root(": > /wire")
    b.collab("join", link, "--name", "bob", "--no-update-check")
    world.wait(lambda: standing(b).get("state") == "live", "bob live", 60)
    everybody(world, "joined by the plain link", b)
    heard_on(b, "the join by the plain link")
    b.collab("send", "words over the entrance")
    time.sleep(20)
    heard_on(b, "twenty seconds and a message later", "words over the entrance")
    # BY THE PLAIN LINK AGAIN, as a person does whose listener does not come back.
    b.collab("daemon", "stop")
    time.sleep(3)
    b.collab("join", link, "--name", "bob", "--no-update-check", "--focus", "what bob does")
    world.wait(lambda: standing(b).get("state") == "live", "bob live", 60)
    everybody(world, "joined by the plain link again", b)
    heard_on(b, "the plain link again", "what bob does")
    # THE PINNED LINK, AND ONE THAT NAMES ANOTHER CERTIFICATE.
    c.collab("join", pinned[:-3] + ("AAA" if not pinned.endswith("AAA") else "BBB"), "--name", "cal", "--no-update-check", "--focus", "what cal does", check=False)
    heard_on(c, "a link with another pin", "what cal does")
    c.collab("join", pinned, "--name", "cal", "--no-update-check", "--focus", "what cal does")
    world.wait(lambda: standing(c).get("state") == "live", "cal live", 60)
    c.collab("send", "cal speaks")
    everybody(world, "joined by the pinned link", c)
    heard_on(c, "the join by the pinned link", "what cal does", "cal speaks")
    # THE ENTRANCE SHUT, THE PLAIN PORT OPEN, as a firewall may have it, or somebody who wants the member back in the clear.
    b.root(f"nft 'add table inet cut; add chain inet cut out {{ type filter hook output priority 0 ; }}; add rule inet cut out ip daddr {a.address} tcp dport {entrance()} drop;'")
    b.collab("send", "typed while it is shut", check=False, timeout=100)
    time.sleep(75)
    b.collab("status", check=False)
    b.collab("who", check=False)
    everybody(world, "the entrance is shut", b)
    heard_on(b, "the entrance is shut", "typed while it is shut")
    since = time.monotonic()
    b.root("nft delete table inet cut")
    again(world, b, since)
    # THE HOST AGAIN: the same port and the same certificate.
    before = entrance()
    a.collab("kill")
    a.collab("resume", json.loads(b.sh("collab", "status", "--json").stdout)["session_id"], check=False)
    world.wait(lambda: entrance(), "the entrance", 40)
    again(world, b, time.monotonic())
    world.record("ann", "again", port=entrance(), same_port=entrance() == before, same_pin=a.collab("url", "--pinned", a.address).stdout.split()[2].rpartition(".")[2] == pinned.rpartition(".")[2])
    heard_on(b, "the host was started again")
    # ITS PORT TAKEN by another program meanwhile.
    a.collab("kill")
    time.sleep(3)
    a.background("python3", "-c", f"import socket,time; s=socket.create_server(('0.0.0.0', {before})); time.sleep(9999)")
    time.sleep(1)
    a.collab("resume", json.loads(b.sh("collab", "status", "--json").stdout)["session_id"], check=False)
    world.wait(lambda: entrance() not in (0, before), "another port", 60)
    again(world, b, time.monotonic())
    everybody(world, "its port was taken", b)
    heard_on(b, "its port was taken")
    if args.how == "open":
        # A MACHINE AT ITS OLD ADDRESS THAT CARRIES ALL OF IT TO THE HOST AT ITS NEW ONE.
        old, port = a.address, entrance()
        harness.docker("network", "disconnect", world.network, a.container)
        harness.docker("network", "disconnect", world.network, m.container)
        harness.docker("network", "connect", "--ip", old, world.network, m.container)
        harness.docker("network", "connect", world.network, a.container)
        new = harness.docker("inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", a.container).stdout.strip()
        m.background("/opt/stand-ins/relay.py", new, "7700", str(port))
        time.sleep(60)
        again(world, b, time.monotonic())
        b.collab("send", "words by the relay")
        time.sleep(5)
        there = rows(a, "SELECT count(*) FROM events WHERE kind='chat' AND payload LIKE '%words by the relay%'")[0][0]
        token = b.python("import json; from collab.config import SessionProfile; print(json.dumps(SessionProfile.current().token))")
        got = m.python("import json,sys; raw=open(__import__('os').path.expanduser('~/carried'),'rb').read(); print(json.dumps([len(raw)]+[w.encode() in raw for w in sys.argv[1:]]))", token, invite, "words by the relay")
        world.record("mal", "carried", bytes=got[0], token=got[1], invite=got[2], words=got[3], the_host_has_the_message=there)
        everybody(world, "by the relay", b)


def docker_root(host: Host, *argv: str) -> None:
    harness.docker("exec", "-d", "-u", "0", host.container, *argv)


def standing_of(host: Host, home: dict[str, str]) -> str:
    said = json.loads(host.sh("collab", "status", "--json", **home).stdout)
    return f"{said.get('state')} {said.get('url')}"


def closed_window(world: Hosts, args: argparse.Namespace) -> None:
    """bob opens his machine to others and closes the window he typed that in; his tmux and its other windows go on. Then ann asks.
    With `--how session`, his whole tmux has ended by then; at the end he opens the machine again from a new one."""
    a, b = two(world, args)
    begin(world, a, b)
    agent(world, b)
    opened(world, a, b, close=True)
    if args.how == "session":
        b.sh("tmux", "kill-server")
    else:
        b.collab("remote-launch", check=False)      # not where the session has ended: it looks, and the machine goes off offer
    asked = ask_for_an_agent(world, a)
    ended(world, a, asked["op_id"])
    for after in (5, 60):
        time.sleep(after)
        a.collab("who")
        world.record("bob", "processes", all=[p.split(None, 1)[1][:160] for p in b.processes()])
    again = ask_for_an_agent(world, a)
    if "refused" not in again:
        ended(world, a, again["op_id"])
    a.collab("who")
    b.collab("remote-launch", check=False)
    if args.how == "session":
        b.tmux("new-session", "-d", "-s", "main", "-x", "160", "-y", "45", "sh")
        b.typed("remote-launch", "allow")
        world.wait(lambda: rows(a, "SELECT 1 FROM capabilities WHERE replace(doc, ' ', '') LIKE '%\"remote_launch\":\"allow\"%'"), "bob's machine on offer again", 60)
        ended(world, a, ask_for_an_agent(world, a)["op_id"])
        a.collab("who")


# --- remote approval (the plan's 4.7) ----------------------------------------------------------------

def offered(world: Hosts, sender: Host, to: str, target: str, text: str, kind: str = "prompt") -> str:
    """A request for a person's approval, sent; its id."""
    said = json.loads(sender.collab("remote", "offer", "--to", to, "--target", target, "--kind", kind, "--text", text).stdout.splitlines()[-1])
    return said["request_id"]


def pending(host: Host, request: str) -> dict[str, Any]:
    """That request as the receiver's machine holds it, or {}."""
    done = host.sh("collab", "remote", "pending")
    return next((row for row in json.loads(done.stdout or "[]") if row["id"] == request), {}) if done.returncode == 0 else {}


def arrived(world: Hosts, host: Host, request: str, seconds: float = 60) -> None:
    began = time.monotonic()
    world.wait(lambda: pending(host, request), f"{request} at {host.name}'s", seconds)
    world.record(host.name, "arrived", request=request, after=round(time.monotonic() - began, 1))


def sent(host: Host, request: str) -> dict[str, Any]:
    """And as its sender sees it."""
    done = host.sh("collab", "remote", "sent")
    return next((row for row in json.loads(done.stdout or "[]") if row["request_id"] == request), {}) if done.returncode == 0 else {}


def became(world: Hosts, sender: Host, receiver: Host, request: str, text: str, why: str) -> dict[str, Any]:
    """What is so of a request at one moment: on each side, at the hub, and in front of the agent."""
    a = world.hosts["ann"]
    return world.record("-", "state", when=why, receiver=pending(receiver, request).get("state"), sender=sent(sender, request).get("state"),
                        hub=[r[0] for r in rows(a, "SELECT state FROM approval_requests ORDER BY rowid")],
                        delivered=read_by(receiver, text).get("file", 0),
                        windows=sum('"opened"' in line for line in receiver.sh("sh", "-c", "cat ~/windows.jsonl 2>/dev/null").stdout.splitlines()))


def until(world: Hosts, sender: Host, request: str, state: str, seconds: float = 90) -> None:
    began = time.monotonic()
    world.wait(lambda: sent(sender, request).get("state") == state, f"{sender.name} to be told «{state}» of {request}", seconds)
    world.record(sender.name, "told", request=request, state=state, after=round(time.monotonic() - began, 1))


def receiver_ready(world: Hosts, a: Host, b: Host, wait: bool, with_key: bool = True) -> str:
    """bob's agent is in a window, bound for remote requests, and bob has a key; the target's name."""
    pane = agent(world, b)
    b.collab("remote", "bind", "--target", pane)
    if with_key:
        key(world, a, b, wait)
    return pane


def as_agent(world: Hosts, host: Host, pane: str, command: str) -> dict[str, Any]:
    """The stand-in agent in that window runs it, as an agent does: collab then knows which one it is."""
    before = len([row for row in host.agents() if row["what"] == "ran"])
    host.type(pane, f"!run {command}")
    ran = world.wait(lambda: [row for row in host.agents() if row["what"] == "ran"][before:], f"{host.name}'s agent to run {command}", 120)[0]
    world.record(host.name, "agent ran", command=command, rc=ran["rc"], out=ran["out"][-2000:], err=ran["err"][-1000:])
    return ran


def with_worker(world: Hosts, host: Host) -> str:
    """Remote requests leave by the conversation worker. It finds no CLI to think with here, and to send it needs none. The agent's pane."""
    pane = agent(world, host)
    assert as_agent(world, host, pane, "collab worker start --agent codex --scope 'send what I queue'")["rc"] == 0
    return pane


def stopped_at(world: Hosts, b: Host, request: str, step: str, link: str, seconds: float = 3) -> dict[str, Any]:
    """bob accepts; at `step` the link becomes `link` and the command goes on. The command, not waited for."""
    b.write("gate", step)
    before = b.sh("sh", "-c", "grep -c gate ~/windows.jsonl; true").stdout.strip() or "0"
    begun = b.start("remote", "accept", request)
    world.wait(lambda: (b.sh("sh", "-c", "grep -c gate ~/windows.jsonl; true").stdout.strip() or "0") != before, f"the approval at «{step}»", 60)
    b.link(link)
    world.record("bob", "gate", at=step)
    b.sh("rm", f"/home/{b.name}/gate")
    return begun


def breaks(world: Hosts, args: argparse.Namespace) -> None:
    """The link goes at each step between a person's yes and the act. The words, what each side is told, and how often the prompt is typed.

    Before 4.7 A1's finding «approve» is the step whose answer is lost; «consume» is the one that spends the yes."""
    a, b = two(world, args)
    begin(world, a, b)
    with_worker(world, a)
    target = receiver_ready(world, a, b, args.wait_for_keys)
    for number, (step, link) in enumerate((("before approve", "cut"), ("before approve", "deaf"), ("before consume", "cut"), ("before consume", "deaf"),
                                           ("after consume", "cut")), 1):
        text = f"PROMPT {number}: count the open invoices"
        world.record("-", "case", number=number, step=step, link=link)
        request = offered(world, a, "bob", target, text)
        arrived(world, b, request)
        begun = stopped_at(world, b, request, step, link)
        done = b.finish(begun, timeout=120, check=False)
        time.sleep(8)
        became(world, a, b, request, text, "the link is away")
        b.link("up")
        up = time.monotonic()
        again(world, b, up)
        time.sleep(5)
        became(world, a, b, request, text, "it is back")
        for _ in range(3):
            if done.returncode == 0:
                break
            done = b.typed("remote", "accept", request, check=False)
            became(world, a, b, request, text, "accepted once more")
            time.sleep(12)
        time.sleep(25)
        became(world, a, b, request, text, "in the end")
        b.collab("remote", "show", request, check=False)
        a.collab("remote", "sent", check=False)
        a.collab("remote", "result", request, check=False)
        if pending(b, request).get("state") == "approving":
            b.collab("remote", "decline", request, check=False)
            world.wait(lambda: sent(a, request).get("state") in ("failed", "declined", "uncertain"), "ann to be told that it is over", 60)
            became(world, a, b, request, text, "ended by its receiver")


def accepted(world: Hosts, b: Host, request: str, check: bool = True) -> str:
    """bob's person approves it; what the command said."""
    return b.typed("remote", "accept", request, check=check).stdout.split("}")[-1]


def findings(world: Hosts, args: argparse.Namespace) -> None:
    """The plan's A2, A4 to A7, A9 and A10, one after another, each as somebody on the other machine meets it. (A1 is in `breaks`, A8 in
    `clocks`; A3 is of the documents.) A7 AND THE EXPIRY TAKE THEIR SIXTEEN MINUTES: they are about time and are not skipped."""
    a, b = two(world, args)
    begin(world, a, b)
    with_worker(world, a)
    target = receiver_ready(world, a, b, wait=False)

    world.record("-", "case", finding="A4, A9, A10: it arrives, the window is spoken of, the answer comes back")
    text = "PROMPT one: how many invoices are open?"
    request = offered(world, a, "bob", target, text)
    arrived(world, b, request)
    heard(world, b, request, 60)                            # the agent is told that something waits, and by its id
    # The wake's own words. `collab recv`, which the stand-in runs of itself, does show the request, marked as not to be carried out.
    assert "file" not in read_by(b, text), "and nothing of what the sender wrote"
    world.record("bob", "count", of="the prompt before anybody approved it", read=read_by(b, text))
    b.write("window", "hold")
    begun = b.start("remote", "accept", request)
    world.wait(lambda: "window is open" in b.tmux("capture-pane", "-p", "-t", begun["pane"]), "the words about the window, while it is open", 30)
    b.write("window", "approve")
    b.finish(begun)
    until(world, a, request, "delivered")
    world.wait(lambda: read_by(b, text).get("file"), "the prompt in front of bob's agent", 60)
    pane = next(p.split()[0] for p in b.tmux("list-panes", "-a", "-F", "#{pane_id} #{pane_current_command}").splitlines() if p.startswith(target))
    as_agent(world, b, pane, f"collab remote reply {request} 'three are open'")
    until(world, a, request, "answered")
    # BEFORE ann ASKS FOR IT: reading the result settles the wake that would have told her agent, and then none comes.
    heard(world, a, request, 180)
    a.collab("remote", "result", request)
    became(world, a, b, request, text, "answered")

    world.record("-", "case", finding="A5: declined in the window, and by the command")
    for number, how in enumerate(("window", "command")):
        request = offered(world, a, "bob", target, f"PROMPT two, {number}")
        arrived(world, b, request)
        if how == "window":
            b.write("window", "decline")
            accepted(world, b, request)
            b.write("window", "approve")
        else:
            b.collab("remote", "decline", request)
        until(world, a, request, "declined")

    world.record("-", "case", finding="A6: a target that is not the receiver's; then the question for it")
    text = "PROMPT three: named wrongly"
    request = offered(world, a, "bob", "%99", text)
    arrived(world, b, request)
    accepted(world, b, request, check=False)
    became(world, a, b, request, text, "refused for its target")
    a.collab("remote", "targets", "--to", "bob", check=False)
    if "remote-launch" in b.sh("collab", "--help").stdout:
        b.typed("remote-launch", "allow", close=False)
        done = a.collab("remote", "targets", "--to", "bob", check=False)
        if done.returncode == 0:
            named, = json.loads(done.stdout)["targets"]
            text = "PROMPT four: named by the answer"
            request = offered(world, a, "bob", named, text)
            arrived(world, b, request)
            accepted(world, b, request)
            until(world, a, request, "delivered")
            became(world, a, b, request, text, "named by the answer")

    world.record("-", "case", finding="A2: the host's connection goal, accepted by who joins")
    a.collab("remote", "goal", "--text", "GOAL: keep the ledger balanced")
    c = world.host("cal", "cal-tower", ref=args.guest_ref)
    configure(c)
    c.terminal()
    c.collab("join", re.search(r"http\S+#\S+", a.collab("url").stdout).group(), "--name", "cal", "--no-update-check")
    world.wait(lambda: any(p["name"] == "cal" and p["connected"] for p in roster(a)), "cal connected", 30)
    target = receiver_ready(world, a, c, wait=False, with_key=False)
    goal_request = world.wait(lambda: json.loads(c.sh("collab", "remote", "pending").stdout or "[]"), "the goal at cal's", 30)[0]["id"]

    world.record("-", "case", finding="A7 and A5's expiry: a key made too late for a request that waits")
    late = offered(world, a, "cal", target, "PROMPT five: too early for the key")
    arrived(world, c, late)
    began = time.monotonic()
    accepted(world, c, late, check=False)
    time.sleep(330)
    c.typed("consent", "enrol")
    usable = rows(a, "SELECT max(usable_at) FROM approval_keys")[0][0]
    accepted(world, c, late, check=False)
    world.record("-", "waiting", why="the key's ten minutes, in full")
    time.sleep(max(0, usable - time.time()) + 1)
    accepted(world, c, late, check=False)
    a.collab("remote", "goal", "--clear")
    accepted(world, c, goal_request, check=False)
    a.collab("remote", "result", goal_request, check=False)
    text = "PROMPT six: once the key is ready"
    request = offered(world, a, "cal", target, text)
    arrived(world, c, request)
    accepted(world, c, request)
    until(world, a, request, "delivered")
    time.sleep(max(0, began + 965 - time.monotonic()))
    became(world, a, c, late, "PROMPT five", "after its fifteen minutes and one")
    a.collab("remote", "sent")


def clocks(world: Hosts, args: argparse.Namespace) -> None:
    """A8: a machine whose wall clock is wrong, as the receiver of a request and as its sender. The session's host has the right time."""
    a = world.host("ann", "ann-desk", ref=args.host_ref)
    others = [world.host(name, f"{name}-laptop", ref=args.guest_ref, clock=clock) for name, clock in
              (("bob", 45), ("cal", -45), ("dee", 1200), ("eve", -1200))]
    for host in (a, *others):
        configure(host)
        host.terminal()
    begin(world, a, *others)
    world.record("-", "clocks", **{host.name: host.sh("date", "+%T").stdout.strip() for host in (a, *others)})
    aims = {}
    for host in (a, *others):
        aims[host.name] = with_worker(world, host)
        host.collab("remote", "bind", "--target", aims[host.name])
        key(world, a, host, wait=False)
    for other in others:
        for sender, receiver in ((a, other), (other, a)):
            text = f"PROMPT from {sender.name} to {receiver.name}"
            world.record("-", "case", sender=sender.name, receiver=receiver.name, clock_of=other.name)
            request = offered(world, sender, receiver.name, aims[receiver.name], text)
            try:
                arrived(world, receiver, request, 30)
            except AssertionError as no:
                world.record(receiver.name, "missing", why=str(no))
                continue
            done = receiver.typed("remote", "accept", request, check=False)
            if done.returncode == 0:
                with contextlib.suppress(AssertionError):
                    world.wait(lambda: read_by(receiver, text).get("file"), "the prompt in front of the agent", 60)
            time.sleep(5)
            became(world, sender, receiver, request, text, "in the end")


def mixed(world: Hosts, args: argparse.Namespace) -> None:
    """Two versions (`--host-ref`, `--guest-ref`): what is said, a goal, and a request each way through an approval, answered and declined."""
    a, b = two(world, args)
    begin(world, a, b)
    aims = {}
    for host in (a, b):
        aims[host.name] = with_worker(world, host)
        host.collab("remote", "bind", "--target", aims[host.name])
        key(world, a, host, wait=False)
    for sender, receiver in ((a, b), (b, a)):
        world.record("-", "case", sender=f"{sender.name} ({sender.ref or 'this tree'})", receiver=f"{receiver.name} ({receiver.ref or 'this tree'})")
        sender.collab("send", "--to", receiver.name, f"words from {sender.name}", check=False)
        for how in ("approve", "decline"):
            text = f"PROMPT from {sender.name} to {how}"
            try:
                request = offered(world, sender, receiver.name, aims[receiver.name], text)
                arrived(world, receiver, request)
                receiver.write("window", how)
                accepted(world, receiver, request, check=False)
                if how == "approve":
                    world.wait(lambda: read_by(receiver, text).get("file"), "the prompt in front of the agent", 60)
                    time.sleep(5)
                    as_agent(world, receiver, aims[receiver.name], f"collab remote reply {request} 'done, {receiver.name}'")
                time.sleep(12)
                became(world, sender, receiver, request, text, "in the end")
                sender.collab("remote", "result", request, check=False)
            except AssertionError as no:                # one step that fails says so, and the others are run all the same
                world.record("-", "missing", why=str(no)[-600:])
        world.record(receiver.name, "count", of=f"words from {sender.name}", read=read_by(receiver, f"words from {sender.name}"))
    try:
        made = goal(a, "bob", "a goal across versions")
        heard(world, b, "a goal across versions", 90)
        b.collab("goal", "progress", made, "started", check=False)
    except (AssertionError, AttributeError) as no:
        world.record("-", "missing", why=str(no)[-600:])
    for host in (a, b):
        host.collab("who", check=False)
        host.collab("check", check=False)


# --- the handoff (the plan's 4.11) -------------------------------------------------------------------

def standing(host: Host) -> dict[str, Any]:
    """Whose session this host takes it for: is it the host, at which address, in what state."""
    done = host.sh("collab", "status", "--json")
    said = json.loads(done.stdout) if done.stdout.strip().startswith("{") else {}
    return {k: said.get(k) for k in ("is_host", "url", "state", "held_here", "standby") if said.get(k) not in (None, "", [])}


def everybody(world: Hosts, when: str, *hosts: Host) -> None:
    for host in hosts:
        world.record(host.name, "stands", when=when, **standing(host))


def with_standby(world: Hosts, a: Host, b: Host) -> None:
    """bob's machine keeps the copy, at an https:// address of its own."""
    if not rows(a, "SELECT 1 FROM approval_keys"):
        key(world, a, a, wait=False)
    b.collab("standby", "offer")
    a.typed("standby", "approve", b.name)
    # ITS LISTENER HAS BEGUN A ROUND OF ITS OWN, as a rule, and the command is refused while that runs.
    world.wait(lambda: b.collab("standby", "sync", check=False, timeout=900).returncode == 0, "the first copy", 1800)
    b.background("/opt/stand-ins/entrance.py", "8443", "9443", f"/home/{b.name}/own.pem", f"/home/{b.name}/own.key")
    # Over a poor link the host's question may time out, and the process goes on asking to be published.
    b.collab("standby", "serve", "--url", f"https://{b.hostname}:8443", "--port", "9443", check=False)
    began = time.monotonic()
    world.wait(lambda: "members would look for the session" in b.sh("collab", "standby", "status").stdout, "bob's address to be published", 900)
    world.record(b.name, "published", after=round(time.monotonic() - began, 1))
    b.collab("standby", "status")


#: SAYS SOMETHING EVERY QUARTER OF A SECOND, by the command a person has, and writes down whether it was taken. Until `~/quiet` is there.
_TALK = """
import json, pathlib, subprocess, time
home, n = pathlib.Path.home(), 0
with (home / "talk.jsonl").open("a") as out:
    while not (home / "quiet").exists():
        n, at = n + 1, time.time()
        done = subprocess.run(["collab", "send", f"talk {n} of it"], capture_output=True, text=True)
        out.write(json.dumps({"n": n, "at": at, "took": round(time.time() - at, 2), "rc": done.returncode, "said": (done.stderr or done.stdout).strip()[-300:]}) + "\\n")
        out.flush()
        time.sleep(0.25)
"""


def hand_over(world: Hosts, a: Host, b: Host, talkers: tuple[Host, ...] = ()) -> None:
    """ann's session goes to bob's machine while others talk; what became of every word that was said to have been taken."""
    for one in talkers:
        one.write("talk.py", _TALK)
        one.background("python3", f"/home/{one.name}/talk.py")
    time.sleep(3 if talkers else 0)
    began = time.monotonic()
    done = a.typed("handoff", b.name, check=False, timeout=300)
    world.record(a.name, "handed", rc=done.returncode, took=round(time.monotonic() - began, 1))
    time.sleep(20 if talkers else 5)
    for one in talkers:
        one.write("quiet", "")
        time.sleep(3)
        said = [json.loads(line) for line in one.sh("sh", "-c", "cat ~/talk.jsonl").stdout.splitlines()]
        kept = [json.loads(raw)["text"] for raw, in rows(b, "SELECT payload FROM events WHERE kind='chat' AND payload LIKE '%talk %'")] \
            if done.returncode == 0 else []
        taken = [row["n"] for row in said if row["rc"] == 0]
        times = [kept.count(f"talk {n} of it") for n in taken]
        refused = [row for row in said if row["rc"]]
        world.record(one.name, "count", of="what it said during the handoff", said=len(said), taken=len(taken), lost=times.count(0),
                     twice=sum(n > 1 for n in times), refused=len(refused), there_all_the_same=sum(f"talk {row['n']} of it" in kept for row in refused),
                     longest=max((row["took"] for row in said), default=0), words=sorted({row["said"][:200] for row in refused}))


def handoff(world: Hosts, args: argparse.Namespace) -> None:
    """A planned handoff from ann's machine to bob's, with cal on a third: nothing taken is lost, and everybody finds the new host."""
    a, b = two(world, args)
    c = world.host("cal", "cal-tower", ref=args.guest_ref)
    configure(c)
    c.terminal()
    world.certificates()
    begin(world, a, b, c)
    agent(world, c)
    a.collab("task", "propose", "count the crates")
    before = goal(a, "cal", "a goal from before the handoff")
    with_standby(world, a, b)
    everybody(world, "before", a, b, c)
    hand_over(world, a, b, (c,))
    everybody(world, "after", a, b, c)
    again(world, c, time.monotonic())
    c.collab("goal", "progress", before, "started", check=False)
    # FROM THE SECOND TERM ON every command asks the hub first whose it is, and it answers sixty such questions a minute to one address:
    # after a lot of talk the commands typed on the new host's own machine are refused, and this says for how long.
    locked = time.monotonic()
    world.wait(lambda: b.collab("task", "list", check=False).returncode == 0, "the new host's own commands to be let in", 120)
    world.record("bob", "let in", after=round(time.monotonic() - locked, 1))
    made = goal(b, "cal", "a goal from after the handoff")
    heard(world, c, "a goal from after the handoff", 120)
    world.record("cal", "count", of=made, read=read_by(c, "a goal from after the handoff"))
    a.collab("send", "--to", "cal", "ann is a member now", check=False)
    # READ, and not waited for as a wake: her agent has read by itself a moment ago, and none is woken that reads.
    world.wait(lambda: "ann is a member now" in c.collab("recv", "--json", "--wait", "5", check=False).stdout, "ann's words at cal's", 60)
    for host in (a, b, c):
        host.collab("who", check=False)
    world.record("ann", "processes", all=[p.split(None, 1)[1][:120] for p in a.processes() if "collab" in p])


def restored(world: Hosts, args: argparse.Namespace) -> None:
    """ann's machine is put back from a backup of before the handoff, and cannot reach bob's, which has the session. cal, who has met the
    new host, and dee, who has not, are on machines of their own. Then ann's hears of its successor."""
    a, b = two(world, args)
    c, d = world.host("cal", "cal-tower", ref=args.guest_ref), world.host("dee", "dee-tablet", ref=args.guest_ref)
    for host in (c, d):
        configure(host)
        host.terminal()
    world.certificates()
    begin(world, a, b, c, d, port=7700)
    agent(world, d)
    with_standby(world, a, b)
    time.sleep(10)                                          # the members' listeners are told of the standby's address
    world.record("dee", "knows", standby=d.sh("sh", "-c", "grep -o 'standby_url[^,]*' ~/.collab/sessions/*/routes.json").stdout.strip())
    a.sh("sh", "-c", "cp -a ~/.collab ~/backup")
    d.link("cut")
    hand_over(world, a, b)
    c.collab("send", "cal has met the new host", check=False)
    everybody(world, "handed over; dee was away", a, b, c)
    # ann's machine, back as it was: none of its processes, and the state of before.
    a.collab("daemon", "stop", check=False)
    a.collab("kill", check=False)
    time.sleep(2)
    a.sh("sh", "-c", "rm -rf ~/.collab && mv ~/backup ~/.collab")
    a.link("cut", b)
    d.link("up")
    d.link("cut", b)
    a.collab("host", "--resume", "--no-update-check", "--no-tunnel", "--bind", a.address, "--port", "7700", check=False)
    a.collab("url", check=False)
    everybody(world, "ann's is back and cannot reach bob's", a, b, c, d)
    with contextlib.suppress(AssertionError):
        again(world, d, time.monotonic())
    d.collab("send", "dee says this to the restored host", check=False)
    d.collab("intake", "new", "dee asks this of the restored host", check=False)
    d.collab("task", "propose", "dee proposes this at the restored host", check=False)
    c.collab("send", "cal says this meanwhile", check=False)
    a.collab("send", "ann says this from her restored machine", check=False)
    time.sleep(10)
    everybody(world, "each has said something", a, b, c, d)
    a.link("up")                                            # ann's machine hears of its successor; dee still cannot
    healed = time.monotonic()
    with contextlib.suppress(AssertionError):
        world.wait(lambda: not standing(a).get("is_host"), "ann's machine to let go", 120)
        world.record("ann", "let go", after=round(time.monotonic() - healed, 1))
    time.sleep(40)
    everybody(world, "ann's machine has heard of bob's", a, b, c, d)
    a.collab("status", check=False)
    a.sh("true")
    world.record("ann", "list", held=a.sh("sh", "-c", "cat ~/.collab/sessions/*/held-here-only.json").stdout[-3000:])
    d.collab("status", check=False)
    world.record("dee", "told", agent=[row for row in d.agents() if row["what"] in ("typed", "file")][-6:])
    d.link("up")
    with contextlib.suppress(AssertionError):
        world.wait(lambda: b.hostname in json.dumps(standing(d)) and standing(d).get("state") == "live", "dee at bob's", 120)
    time.sleep(30)
    everybody(world, "everybody can reach everybody", a, b, c, d)
    world.record("dee", "told", agent=[row for row in d.agents() if row["what"] in ("typed", "file")][-6:])
    lost = json.loads(d.sh("sh", "-c", "cat ~/.collab/sessions/*/status.json").stdout or "{}").get("former_host")
    world.record("dee", "status", former_host=lost)
    for request in re.findall(r"collab again (\S+)", json.dumps(d.agents()))[:1]:
        d.collab("again", request.strip("`'\".,;\\"), check=False)
    d.collab("status", check=False)
    world.record("bob", "count", of="what was said to the restored host", at_bobs={what: rows(b, "SELECT count(*) FROM events WHERE payload LIKE ?", f"%{what}%")[0][0]
                 for what in ("dee says this", "dee asks this", "dee proposes this", "cal says this", "ann says this", "cal has met")})


def slow(world: Hosts, args: argparse.Namespace) -> None:
    """A standby over a slow link (`--how`, or a poor mobile one): its first copy, its rounds while others write, and the handoff over it."""
    a, b = two(world, args)
    how = args.how if args.how != "cut" else "delay 100ms 20ms loss 0.5% rate 4mbit"
    world.certificates()
    begin(world, a, b)
    a.sh("sh", "-c", "head -c 6000000 /dev/urandom > ~/work/big.bin")
    a.collab("file", "send", "big.bin", check=False)
    for n in range(20):
        a.collab("send", f"history {n} " + "x" * 3000)
    a.link(how)
    b.link(how)
    began = time.monotonic()
    with_standby(world, a, b)
    world.record("bob", "ready", took=round(time.monotonic() - began, 1))
    for n in range(12):
        a.collab("send", f"later {n}")
        time.sleep(10)
        world.record("bob", "behind", status=" ".join(b.sh("collab", "standby", "status").stdout.split())[-300:])
    hand_over(world, a, b)
    everybody(world, "after", a, b)
    world.record("bob", "count", of="messages at the new host", there=rows(b, "SELECT count(*) FROM events WHERE kind='chat'")[0][0], wanted=32)


def identity(world: Hosts, *hosts: Host) -> None:
    """All that says which machine this is, to collab or to the system, on each; what is one on all of them is said."""
    code = """
import json, os, socket, sys, time
from collab import peers
from collab.client.exclusive import boot_id
from pathlib import Path
path = peers.machine_id_path()
print(json.dumps({"hostname": socket.gethostname(), "user": peers.current_user(), "uid": os.getuid(), "home": str(Path.home()),
  "machine id": path.read_text().strip()[:12] if path.exists() else None, "/etc/machine-id": Path("/etc/machine-id").read_text()[:12],
  "boot id": boot_id(), "kernel": os.uname().release, "pid namespace": os.readlink("/proc/self/ns/pid"),
  "network namespace": os.readlink("/proc/self/ns/net"), "user namespace": os.readlink("/proc/self/ns/user"), "state": os.environ["COLLAB_HOME"],
  "processors": os.cpu_count(), "files": os.stat("/").st_dev}))
"""
    said = {host.name: host.python(code) for host in hosts}
    same = [what for what in next(iter(said.values())) if len({json.dumps(of[what]) for of in said.values()}) == 1]
    world.record("-", "identity", same=same, **said)


STORIES = {"first": first, "away": away, "closed-window": closed_window, "behind": behind, "silence": silence, "complete": complete, "bring": bring, "when-back": when_back, "impostor": impostor, "cuts": cuts, "plain-only": plain_only, "by-a-proxy": by_a_proxy, "no-plain": no_plain, "breaks": breaks, "findings": findings, "clocks": clocks, "mixed": mixed, "handoff": handoff, "restored": restored, "slow": slow}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("story", choices=(*STORIES, "clean"))
    parser.add_argument("folder", nargs="?", type=Path)
    parser.add_argument("--host-ref", default="", help="collab of this commit or tag on the session's host (default: this tree as it lies)")
    parser.add_argument("--guest-ref", default="", help="and on everybody else's")
    parser.add_argument("--wait-for-keys", action="store_true", help="wait out the ten minutes of a new key instead of setting its row back")
    parser.add_argument("--how", default="cut", help="how it is away: cut (nobody is told), unplugged (that machine sees it), or netem's words")
    parser.add_argument("--members", type=int, default=8, help="for `plain-only`: how many behind one address")
    parser.add_argument("--handed-over", action="store_true", help="for `impostor`: the session was handed over before")
    parser.add_argument("--names", default="", choices=("", "another", "ours-then-another"), help="for `impostor`: which session it names")
    parser.add_argument("--cut", type=float, default=60, help="seconds for which the link is away")
    args = parser.parse_args()
    if args.story == "clean":
        print("\n".join(harness.clean()) or "no image was left")
        return 0
    if args.folder is None:
        parser.error("a folder for the record is needed")
    with Hosts(args.folder) as world:
        STORIES[args.story](world, args)
    print(world.record.words())
    return 0


if __name__ == "__main__":
    sys.exit(main())
