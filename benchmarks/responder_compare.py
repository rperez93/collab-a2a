"""What answering routine questions in the daemon saves, and what that cannot show (plan X0.4, R3.9).

The same scripted messages are sent to one participant twice, over a real hub on
loopback:

    worker    as today: the conversation worker answers everything
    daemon    `client/responder.py` answers what it recognises; the rest is the worker's

in two shapes, because the worker already puts what arrives together into one call:

    burst     all of them at once
    spread    one at a time, each after the worker's gap between turns has passed

NO PROVIDER IS CALLED. A stand-in takes the place of the model: it answers every
question at once, hands the one that needs a decision to the main agent, and leaves
an acknowledgement alone. The participant is a process of its own, with an empty
PATH, and reports every program it started. Everything else is the real thing: the
hub, the feed, `worker.db`, the turn, the outbox and its delivery, and the daemon's
own pace – a look when a message arrives and every three seconds.

THE DAEMON'S SIDE IS A PROTOTYPE, in this file (`Answering`). In collab it is not
switched on, and will not be before a count of real messages says how often such
questions come (`orchestration_daemon_answers`, `count`). WHAT IS MEASURED HERE IS A
COST FOR EACH MESSAGE OF A SCRIPT SOMEBODY WROTE, not a share of anybody's traffic:
the mix below is a choice, and the saving follows it.

    env PYTHONPATH=$PWD/src python3 benchmarks/responder_compare.py
    env PYTHONPATH=$PWD/src python3 benchmarks/responder_compare.py --json

About three minutes and a half. `--quick` shortens the worker's gap to a second, for the
test; its waiting times are not collab's.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import threading
import time

#: (who asks, what, what should become of it). Five questions the daemon knows, two
#: that mean the same in other words, three that need judgment, one decision, and one
#: acknowledgement that needs nothing.
SCRIPT = (
    ("ann", "What are you working on?", "answer"),
    ("bob", "are you there?", "answer"),
    ("ann", "Does the refund job retry on a 500?", "answer"),
    ("bob", "what are you working on?", "answer"),
    ("ann", "which file are you in at the moment?", "answer"),
    ("bob", "Would you split the migration in two?", "answer"),
    ("ann", "how much quota do you have left?", "answer"),
    ("bob", "how is it going with the refresh?", "answer"),
    ("ann", "Is the retry limit worth making a setting?", "answer"),
    ("bob", "May we DROP the legacy fixture?", "decision"),
    ("ann", "what is your status?", "answer"),
    ("bob", "thanks", "nothing"),
)

NOT_MEASURED = {
    "tokens": "the stand-in reads none; bytes are not tokens, and how much of a prompt is cached is the provider's",
    "the model's own time": "the stand-in answers at once; every latency here is without it",
    "whether a model would answer, and how well": "the stand-in answers every question, right or wrong",
    "the provider's CPU and memory": "none was started",
    "work completed": "nobody did any",
    "how often such questions come": "the script is written, not recorded; collab's own count is for that",
}

#: One call each, measured once (plan 4.8). Not a distribution, and never added to a
#: figure above.
SAMPLES = {"claude": 5.2, "codex": 5.9}


# --- the participant, a process of its own ----------------------------------------------------

def _stand_in(seen):
    from collab import worker_runtime

    async def turn(agent, model, payload, directory, **_):
        seen["calls"] += 1
        seen["bytes"] += len(worker_runtime._encode_payload(payload))
        # ONE REPLY A PERSON, naming each message it answers, as the worker is told
        # to write: a turn with more than `MAX_ACTIONS` replies is refused whole.
        answered, decisions = {}, []
        for event in payload["events"]:
            seen["asked"].append(event["seq"])
            if "DROP" in event["text"]:
                decisions.append({"reason": "decision", "question": event["text"], "seq": event["seq"], "subject": ""})
            elif event["text"].endswith("?"):
                answered.setdefault(event["sender"], []).append(str(event["seq"]))
        replies = [{"text": f"re:{','.join(seqs)} yes", "to": who, "room": ""} for who, seqs in answered.items()]
        return worker_runtime.validate_result({"summary": "", "replies": replies, "escalations": decisions})
    worker_runtime.run_turn = turn


class _Inbox:
    """The inbox as a turn sees it: without what the daemon has answered."""

    def __init__(self, inner, answered):
        self._inner, self._answered = inner, answered

    def after(self, seq, *args, **kw):
        return [e for e in self._inner.after(seq, *args, **kw) if e.seq not in self._answered]

    def __getattr__(self, name):
        return getattr(self._inner, name)


def _answering(daemon):
    from collab import worker
    from collab.client import responder
    from collab.client.worker_service import Conversation

    class Answering(Conversation):
        """A PROTOTYPE: the reply in the outbox and the message marked as answered in one
        transaction, the reply under a key made from the message, so that neither this
        machine nor the hub keeps two."""

        async def tick(self):
            store, whole = worker.Store(self.root), self.daemon.inbox._inner
            state = store.snapshot()
            for event in whole.after(state.get("looked_to", 0), limit=200):
                now = time.time()
                found = responder.answer(event, self.daemon.profile.participant_id, self._held(store, event, now), now)
                with store._db() as db:
                    state = store._state(db)
                    if isinstance(found, responder.Reply):
                        db.execute("INSERT OR IGNORE INTO records VALUES (?,?,?,?)", (f"answer:{event.seq}:1", "outbox", json.dumps(
                            {"text": found.text, "to": "", "to_id": found.to_id, "room": found.room, "routing_version": 1,
                             "body": {"daemon_answer": found.kind}}), now))
                        state["answered_here"] = [*state.get("answered_here", []), event.seq]
                        self._answered.setdefault(event.sender_id, []).append(now)
                    state["looked_to"] = event.seq
                    store._save(db, state)
            self.daemon.inbox._answered.update(store.snapshot().get("answered_here", []))
            # SENT BEFORE THE LOOK, not left for it. A reply that waits in the outbox makes
            # the look «urgent»: it skips the 150 ms that gather a burst, the first call
            # then takes the one message that is there, and every other waits for the gap.
            # Left for it, the worker's own answers in a burst took 6.4 s and not 0.2 s.
            await self._flush(store, store.snapshot()["generation"])
            await super().tick()

    daemon.inbox = _Inbox(daemon.inbox, set())
    return Answering(daemon)


class _Http:
    """The client, which can die the moment before or after its first answer is taken."""

    def __init__(self, inner, die):
        self._inner, self._die = inner, die

    @contextlib.asynccontextmanager
    async def stream(self, *args, **kw):
        if self._die == "before":
            os._exit(9)
        async with self._inner.stream(*args, **kw) as response:
            if self._die == "after" and response.status_code == 200:
                os._exit(9)
            yield response


async def _participate(spec):
    from types import SimpleNamespace

    import httpx

    from collab import worker
    from collab.client.daemon import STATUS_HEARTBEAT
    from collab.client.inbox import Inbox
    from collab.client.worker_service import Conversation
    from collab.compatibility import request_headers
    from collab.protocol import EXT_PREFIX, Envelope
    root, seen, now = Path(spec["dir"]), {"calls": 0, "bytes": 0, "asked": []}, time.time()
    _stand_in(seen)
    store = worker.Store(root)
    if not store.path.exists():
        store.bind_participant("claude-code")
        store.configure({"agent": "claude", "scope": "A scripted comparison"})
    profile = SimpleNamespace(dir=root, name="me", participant_id=spec["id"], url=spec["url"], token=spec["token"], session_id="s_test")
    people = [{"name": n, "id": i} for n, i in spec["people"].items()] + [{
        "name": "me", "id": spec["id"], "stats": {"quotas": {"five_hour": {"used_pct": 41}}, "reported_at": now},
        "activity": {"state": "working", "what": "the token refresh", "since": now, "stated_at": now, "updated_at": now}}]
    began = time.process_time()
    async with httpx.AsyncClient(timeout=None) as client:
        daemon = SimpleNamespace(profile=profile, inbox=Inbox(root), snapshot={"participants": people, "tasks": []},
                                 _http=_Http(client, spec.get("die", "")))
        whole = daemon.inbox
        service = _answering(daemon) if spec["arm"] == "daemon" else Conversation(daemon)
        arrived = asyncio.Event()

        async def feed():
            async with client.stream("GET", f"{spec['url']}{EXT_PREFIX}/events", params={"since": whole.last_seq()},
                                     headers=request_headers(spec["token"])) as stream:
                kind = ""
                async for line in stream.aiter_lines():
                    if line.startswith("event:"):
                        kind = line[6:].strip()
                    elif line.startswith("data:"):
                        if kind == "ready":
                            print("ready", flush=True)
                        elif kind not in ("keepalive", "retry", "closed"):
                            whole.record(Envelope.from_dict(json.loads(line[5:])))
                            arrived.set()
                    elif not line:
                        kind = ""

        async def beat():
            while True:
                await service.tick()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(arrived.wait(), timeout=STATUS_HEARTBEAT)
                arrived.clear()
        tasks = [asyncio.create_task(feed()), asyncio.create_task(beat())]
        stop = asyncio.create_task(asyncio.to_thread(sys.stdin.readline))
        await asyncio.wait([*tasks, stop], return_when=asyncio.FIRST_COMPLETED)
        broken = next((t.exception() for t in tasks if t.done() and not t.cancelled()), None)
        for task in tasks:
            task.cancel()
        await service.stop()
        seen["cpu"] = time.process_time() - began
        seen["to_main"] = len(store.pending())
        whole.close()
    if broken:
        raise broken
    with contextlib.suppress(OSError):
        seen["peak_kib"] = next(int(x.split()[1]) for x in Path("/proc/self/status").read_text().splitlines() if x.startswith("VmHWM"))
    return seen


def _participant_main(spec):
    started = []
    sys.addaudithook(lambda name, args: started.append(str(args[0])) if name in (
        "subprocess.Popen", "os.exec", "os.posix_spawn", "os.system") else None)
    print(json.dumps({**asyncio.run(_participate(spec)), "programs_started": started}), flush=True)


# --- the hub, the askers and the clock --------------------------------------------------------

class Bench:
    def __init__(self, root: Path, quick: bool):
        import uvicorn

        from collab.server.app import create_app
        from collab.server.store import Store
        from collab.server.tunnel import free_port
        self.root, self.gap = root, 1 if quick else 5
        self.store = Store(root / "hub.db")
        self.store.add_participant("host", "host-token", is_host=True)
        self.store.add_room("general", "host")
        self.people = {n: self.store.add_participant(n, f"{n}-token").id for n in ("ann", "bob")}
        app = create_app(store=self.store, session_id="s_test", host_name="host", public_url="http://127.0.0.1")
        port = free_port()
        self.url = f"http://127.0.0.1:{port}"
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", access_log=False))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        while not self.server.started:
            if not self.thread.is_alive():
                raise RuntimeError("the hub did not start")
            time.sleep(0.02)

    def close(self):
        self.server.should_exit = True
        self.thread.join(timeout=10)

    def spawn(self, name, arm, die=""):
        """One participant: the same directory and identity when it is started again."""
        home = self.root / name
        if not home.exists():
            (home / "no programs").mkdir(parents=True)
            (home / "config.json").write_text(json.dumps({"worker_turn_gap": self.gap, "share_stats": True}))
            (home / "id").write_text(self.store.add_participant(name, f"{name}-token").id)
        spec = {"dir": str(home / "state"), "url": self.url, "token": f"{name}-token", "id": (home / "id").read_text(),
                "people": self.people, "arm": arm, "die": die}
        env = {"PYTHONPATH": str(Path(__file__).resolve().parent.parent / "src"), "PATH": str(home / "no programs"),
               "HOME": str(home), "COLLAB_CONFIG": str(home / "config.json"), "COLLAB_HOME": str(home / "home"),
               "COLLAB_STATE_DIR": str(home / "states"), "COLLAB_PEERS_DIR": str(home / "peers"), "COLLAB_NO_UPDATE_CHECK": "1"}
        child = subprocess.Popen([sys.executable, "-P", str(Path(__file__).resolve()), "--participant", json.dumps(spec)],
                                 env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        if child.stdout.readline().strip() != "ready":
            child.kill()
            child.wait()
            raise RuntimeError("the participant did not reach the hub")
        return child, spec["id"]

    def ask(self, who, to_id, text) -> int:
        import httpx

        from collab.compatibility import request_headers
        r = httpx.post(f"{self.url}/ext/collab/v1/messages/by-id", headers=request_headers(f"{who}-token"),
                       json={"kind": "chat", "text": text, "to_id": to_id})
        r.raise_for_status()
        return int(r.json()["seq"])

    def answers(self, from_id, after) -> list[tuple[int, str]]:
        """(the message answered, by whom) for each answer the hub holds since `after`."""
        with self.store._lock:
            rows = self.store._db.execute("SELECT payload FROM events WHERE seq>? AND sender_id=? AND kind='chat' ORDER BY seq",
                                          (after, from_id)).fetchall()
        found = []
        for (payload,) in rows:
            event = json.loads(payload)
            key = str((event.get("body") or {}).get("collab_worker_delivery", ""))
            if key.startswith("answer:"):
                found.append((int(key.split(":")[1]), "daemon"))
            elif event.get("text", "").startswith("re:"):
                found += [(int(seq), "worker") for seq in event["text"][3:].split()[0].split(",")]
        return found

    def run(self, arm, shape):
        child, me = self.spawn(f"{arm}-{shape}", arm)
        try:
            start, asked, seen, step = self.store.max_seq(), {}, {}, 0.0 if shape == "burst" else self.gap + 0.5
            began = time.monotonic()
            wanted = sum(what == "answer" for *_, what in SCRIPT)
            quiet_from = None
            while True:
                now = time.monotonic()
                if len(asked) < len(SCRIPT) and now - began >= step * len(asked):
                    who, text, what = SCRIPT[len(asked)]
                    asked[self.ask(who, me, text)] = (now, text, what)
                for seq, by in self.answers(me, start):
                    seen.setdefault(seq, (time.monotonic(), by))
                if len(asked) == len(SCRIPT) and (len(seen) >= wanted or now - began > step * len(SCRIPT) + 60):
                    # A second answer, or the last message's turn, may still come.
                    quiet_from = quiet_from or now
                    if now - quiet_from > self.gap + 4:
                        break
                time.sleep(0.005)
            child.stdin.write("stop\n")
            child.stdin.flush()
            told = json.loads(child.communicate(timeout=30)[0].splitlines()[-1])
        finally:
            if child.poll() is None:
                child.kill()
            child.wait()
        times = {by: [seen[s][0] - at for s, (at, _, _) in asked.items() if s in seen and seen[s][1] == by]
                 for by in ("daemon", "worker")}
        every = [seq for seq, _ in self.answers(me, start)]
        return {"arm": arm, "shape": shape, "messages": len(asked), "model_calls": told["calls"],
                "bytes_to_the_model": told["bytes"], "messages_put_to_the_model": len(told["asked"]),
                "answered_by_daemon": len(times["daemon"]), "answered_by_worker": len(times["worker"]),
                "unanswered": sum(what == "answer" and s not in seen for s, (_, _, what) in asked.items()),
                "answered_twice": sum(every.count(s) > 1 for s in set(every)), "put_to_the_main_agent": told["to_main"],
                "median_wait_daemon_s": round(statistics.median(times["daemon"]), 3) if times["daemon"] else None,
                "median_wait_worker_s": round(statistics.median(times["worker"]), 3) if times["worker"] else None,
                "longest_wait_s": round(max(times["daemon"] + times["worker"]), 3) if every else None,
                "participant_cpu_s": round(told["cpu"], 3), "participant_peak_mib": round(told.get("peak_kib", 0) / 1024, 1),
                "programs_started": told["programs_started"]}

    def killed(self, arm, when):
        """The participant dies just before, or just after, the hub takes its answer, and is started again."""
        name = f"{arm}-killed-{when}"
        child, me = self.spawn(name, arm, die=when)
        start = self.store.max_seq()
        seq = self.ask("ann", me, "are you there?")
        try:
            died = child.wait(timeout=30)
        finally:
            if child.poll() is None:
                child.kill()
            child.communicate()
        before = len(self.answers(me, start))
        child, _ = self.spawn(name, arm)
        try:
            deadline = time.monotonic() + 30
            while not self.answers(me, start) and time.monotonic() < deadline:
                time.sleep(0.02)
            time.sleep(self.gap + 4)                        # long enough for a second one
            child.communicate("stop\n", timeout=30)
        finally:
            if child.poll() is None:
                child.kill()
            child.wait()
        return {"arm": arm, "died": f"{when} the hub took it", "exit": died, "answers_before_the_restart": before,
                "answers_in_the_end": sum(s == seq for s, _ in self.answers(me, start))}


def measure(quick: bool) -> dict:
    with tempfile.TemporaryDirectory(prefix="collab-responder-") as root:
        bench = Bench(Path(root), quick)
        try:
            runs = [bench.run(arm, shape) for shape in ("burst", "spread") for arm in ("worker", "daemon")]
            deaths = [bench.killed(arm, when) for arm in ("worker", "daemon") for when in ("before", "after")]
        finally:
            bench.close()
    return {"measured": {"worker_turn_gap_s": bench.gap, "runs": runs, "killed": deaths},
            "not_measured": NOT_MEASURED,
            "assumed": {"what": "seconds a call takes, ONE sample of each provider (plan 4.8); no figure above contains it",
                        "one_call_s": SAMPLES,
                        "calls_times_that_s": {f"{r['arm']}, {r['shape']}": {
                            who: round(s * r["model_calls"], 1) for who, s in SAMPLES.items()} for r in runs}}}


def show(found: dict) -> None:
    runs = found["measured"]["runs"]
    print(f"MEASURED (a scripted mix; no provider; {found['measured']['worker_turn_gap_s']} s between worker turns)\n")
    print(f"  {'':28}" + "".join(f"{r['shape'] + ', ' + r['arm']:>17}" for r in runs))
    for key in runs[0]:
        if key not in ("arm", "shape"):
            shown = [len(r[key]) if isinstance(r[key], list) else "–" if r[key] is None else r[key] for r in runs]
            print(f"  {key.replace('_', ' '):28}" + "".join(f"{value:>17}" for value in shown))
    print("\n  A participant that dies while it answers, and is started again:")
    for r in found["measured"]["killed"]:
        print(f"  {r['arm']:8} died {r['died']:26} answers in the end: {r['answers_in_the_end']}")
    print("\nNOT MEASURED, and not to be read into the table:")
    for what, why in found["not_measured"].items():
        print(f"  {what}: {why}")
    print(f"\nASSUMED, apart: {found['assumed']['what']}")
    for run, spent in found["assumed"]["calls_times_that_s"].items():
        print(f"  {run:18} " + "   ".join(f"{who} {s} s" for who, s in spent.items()))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--quick", action="store_true", help="a second between worker turns, for the test")
    parser.add_argument("--participant", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.participant:
        return _participant_main(json.loads(args.participant))
    found = measure(args.quick)
    print(json.dumps(found, indent=2)) if args.json else show(found)


if __name__ == "__main__":
    main()
