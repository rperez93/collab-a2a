"""The same messages by each way they can reach a hub: `/a2a`, Collab's own route, `/rest` (plan P9.2, docs/a2a-decision.md).

    env PYTHONPATH=$PWD/src python3 benchmarks/a2a_ways.py [MESSAGES] [ROUNDS]

A real hub process for each way in each round, with a home of its own, over loopback; one sender, one message after the
other, 200 before the first that counts. The order of the ways is turned from round to round. Latency is the client's;
processor time and memory are the hub's, from /proc; and the hub's database says whether each message is in it once.

NOT SAID BY IT: several senders at once, long messages, a tunnel, anybody listening. The load stands beside each figure.
To compare two versions of the SDK, run it with the interpreter of an environment that holds each.
"""
from __future__ import annotations

import json
import os
import signal
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from importlib.metadata import version
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

import httpx                                                    # noqa: E402

from collab import __version__                                  # noqa: E402
from collab.compatibility import PROTOCOL_MAJOR, request_headers  # noqa: E402
from collab.protocol import Envelope                            # noqa: E402

WARM = 200
WAYS = ["a2a", "messages", "rest"]
NEW = ("from collab.server.session import create_session; from collab.server.tunnel import free_port; "
       "print(create_session('alice', free_port()).session_id)")


def cpu(pid: int) -> float:
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")


def rss(pid: int) -> float:
    return next(int(line.split()[1]) for line in Path(f"/proc/{pid}/status").read_text().splitlines()
                if line.startswith("VmRSS")) / 1024


def request(way: str, n: int) -> tuple[str, dict, dict]:
    text = f"message {n} " + "x" * 200
    if way == "messages":
        return "/ext/collab/v1/messages", {"kind": "chat", "text": text, "room": "general"}, {}
    message = {"message": {"messageId": f"m{n}", "role": "ROLE_USER", "parts": [{
        "data": Envelope(kind="chat", sender="bob", text=text, room="general").to_dict(), "mediaType": "application/json"}]}}
    if way == "rest":
        return "/rest/message:send", message, {"A2A-Version": "1.0"}
    return "/a2a", {"jsonrpc": "2.0", "id": str(n), "method": "SendMessage", "params": message}, {"A2A-Version": "1.0"}


def one(way: str, messages: int, home: Path) -> tuple[float, float, float, float, int, int]:
    """(median ms, 95th percentile ms, the hub's ms of processor a message, MiB it grew, lost, doubled)."""
    repo = home / "repo"
    (repo / ".git").mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("COLLAB_")} | {
        "PYTHONPATH": str(SRC), "HOME": str(home), "COLLAB_HOME": str(home / ".collab"),
        "COLLAB_CONFIG": str(home / "config.json"), "COLLAB_PEERS_DIR": str(home / "peers"), "COLLAB_NO_TUNNEL": "1"}
    session = subprocess.run([sys.executable, "-c", NEW], env=env, cwd=repo, capture_output=True, text=True,
                             check=True).stdout.split()[-1]
    record = next(home.rglob("sessions/*/hub.json"))
    hub = subprocess.Popen([sys.executable, "-m", "collab.hub_main", session], env=env, cwd=repo,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        until = time.monotonic() + 30
        while not (said := json.loads(record.read_text()))["ready_stamp"] or said["ready_stamp"] != said["pid_stamp"]:
            assert time.monotonic() < until and hub.poll() is None, "the hub did not come up"
            time.sleep(0.05)
        with httpx.Client(base_url=f"http://127.0.0.1:{said['port']}", timeout=20) as client:
            joined = client.post("/ext/collab/v1/join", headers=request_headers(), json={
                "protocol_major": PROTOCOL_MAJOR, "version": __version__, "invite": said["invite"], "name": "bob", "hello": {}})
            joined.raise_for_status()
            headers, took = request_headers(joined.json()["token"]), []

            def send(n: int) -> None:
                path, body, more = request(way, n)
                began = time.perf_counter()
                answer = client.post(path, json=body, headers={**headers, **more})
                took.append(time.perf_counter() - began)
                assert answer.status_code == 200 and "error" not in answer.json(), answer.text

            for n in range(WARM):
                send(n)
            took.clear()
            used, had = cpu(hub.pid), rss(hub.pid)
            for n in range(WARM, WARM + messages):
                send(n)
            used, grew = cpu(hub.pid) - used, rss(hub.pid) - had
        db = sqlite3.connect(f"file:{record.parent / 'hub.db'}?mode=ro", uri=True)
        try:
            texts = [json.loads(row[0])["text"].split(" ")[1] for row in db.execute(
                "SELECT payload FROM events WHERE kind='chat' AND sender='bob'")]
        finally:
            db.close()
        return (statistics.median(took) * 1e3, sorted(took)[int(0.95 * messages)] * 1e3, used / messages * 1e3, grew,
                WARM + messages - len(set(texts)), len(texts) - len(set(texts)))
    finally:
        hub.send_signal(signal.SIGTERM)
        hub.wait(20)


def main() -> None:
    messages = int(sys.argv[1]) if len(sys.argv) > 1 else 2000
    rounds = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    got: dict[str, list] = {way: [] for way in WAYS}
    print(f"collab {__version__}, a2a-sdk {version('a2a-sdk')}, {messages} messages")
    for n in range(rounds):
        for way in WAYS[n % 3:] + WAYS[:n % 3]:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
                got[way].append(one(way, messages, Path(home)))
            print("  %d %-8s p50 %.2f ms, p95 %.2f ms, hub %.2f ms of CPU a message, grew %.1f MiB, lost %d, doubled %d"
                  % (n, way, *got[way][-1]), f"(load {os.getloadavg()[0]:.1f})", flush=True)
    for way in WAYS:
        print("  %-8s medians: p50 %.2f ms, p95 %.2f ms, %.2f ms of CPU, %.1f MiB"
              % (way, *(statistics.median(one[k] for one in got[way]) for k in range(4))))


if __name__ == "__main__":
    main()
