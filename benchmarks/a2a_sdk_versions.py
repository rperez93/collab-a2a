"""What one version of the A2A SDK costs the hub, and what it leaves behind (plan P9.2, docs/a2a-decision.md).

Run it with the interpreter of an environment that holds the version to be tried, all other packages the same:

    python3 -m venv /tmp/new && /tmp/new/bin/pip install "a2a-sdk[fastapi]==1.4.1" -r pins.txt
    /tmp/new/bin/python benchmarks/a2a_sdk_versions.py

Start-up is taken in processes of their own (medians of ten). Growth and kept calls are taken by messages through the
hub's app in one process, with what the hub does about answered calls (`OneShotRequestHandler._close`) and without it:
without, 1.1.2 kept every one, 36 KiB each, and 1.4.1 keeps none. A REFUSED message is counted apart, since the SDK
keeps it by another way, as a failed task with its whole text, and 1.4.1 still does.

The load of the machine stands beside each figure. Nothing here is a bound; the bound is held in
tests/test_the_hub_and_daemon_stay_cheap_under_load.py.
"""
from __future__ import annotations

import asyncio
import gc
import json
import logging
import os
import statistics
import subprocess
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
WARM, SENDS, REFUSED = 300, 1000, 20
RSS = "next(int(l.split()[1]) for l in open('/proc/self/status') if l.startswith('VmRSS')) / 1024"
START = ("import time\n{first}\nhad, began = " + RSS + ", time.perf_counter()\n{then}\n"
         "print(time.perf_counter() - began, " + RSS + " - had)")
PARTS = ("import a2a.server.request_handlers, a2a.server.routes, a2a.server.tasks, a2a.types, "
         "a2a.server.agent_execution")


def stored(handler) -> int:
    """How many different tasks the handler's store keeps, wherever this version of it has them."""
    seen: set[str] = set()

    def look(thing, depth: int = 0) -> None:
        if isinstance(thing, dict):
            for value in thing.values():
                look(value, depth + 1)
        elif type(thing).__name__ == "Task":
            seen.add(thing.id)
        elif depth < 5 and hasattr(thing, "__dict__"):
            for value in vars(thing).values():
                if isinstance(value, dict) or type(value).__module__.startswith("a2a."):
                    look(value, depth + 1)
    look(handler.task_store)
    return len(seen)


async def sends(close: bool) -> dict[str, float]:
    import httpx

    from collab.compatibility import request_headers
    from collab.server import executor
    from collab.server.app import create_app
    from collab.server.auth import new_secret
    from collab.server.store import Store

    if not close:
        async def leave(self, opened):
            return None
        executor.OneShotRequestHandler._close = leave
    store, host, bob = Store(Path(os.environ["HOME"]) / "hub.db"), new_secret(), new_secret()
    store.add_participant("alice", host, is_host=True, meta={})
    store.add_participant("bob", bob, meta={})
    store.add_room("general", "alice")
    app = create_app(store=store, session_id="s_bench", host_name="alice", public_url="http://hub")
    handler = app.state.a2a_handler
    headers = {**request_headers(bob), "A2A-Version": "1.0"}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://hub", timeout=60) as client:
        async def send(n: int, text: str) -> dict:
            answer = await client.post("/a2a", headers=headers, json={
                "jsonrpc": "2.0", "id": n, "method": "SendMessage",
                "params": {"message": {"messageId": f"m{n}", "role": "ROLE_USER", "parts": [{"text": text}]}}})
            return answer.json()

        for n in range(WARM):
            assert "error" not in await send(n, "x" * 200)
        gc.collect()
        before = eval(RSS)                                      # noqa: S307 – our own line, above
        for n in range(WARM, WARM + SENDS):
            assert "error" not in await send(n, "x" * 200)
        await asyncio.sleep(0.5)                                # what the SDK lets go of a moment later
        gc.collect()
        said = {"kib": (eval(RSS) - before) * 1024 / SENDS, "open": len(handler._active_task_registry._active_tasks)}
        had = stored(handler)
        for n in range(REFUSED):
            assert "error" in await send(9000 + n, "x" * 8001)  # over the longest message
        await asyncio.sleep(0.5)
        return {**said, "refused": stored(handler) - had}


def main() -> None:
    if len(sys.argv) > 1:
        logging.disable(logging.CRITICAL)                       # the refusals are meant
        print(json.dumps(asyncio.run(sends(sys.argv[1] == "close"))))
        return
    env = {**os.environ, "PYTHONPATH": str(SRC)}

    def load() -> str:
        return f"(load {os.getloadavg()[0]:.1f})"

    print("a2a-sdk", version("a2a-sdk"), "Python", sys.version.split()[0])
    for what, first, then in (("the SDK's parts", "import fastapi, httpx", PARTS), ("the hub's app", "", "import collab.server.app")):
        code = START.format(first=first, then=then)
        took = [tuple(map(float, subprocess.run([sys.executable, "-W", "ignore", "-c", code], env=env, check=True,
                                                capture_output=True, text=True).stdout.split())) for _ in range(11)][1:]
        seconds, mib = (statistics.median(column) for column in zip(*took))
        print(f"  loading {what}: {seconds:.2f} s, {mib:.1f} MiB {load()}")
    for how in ("close", "leave"):
        with tempfile.TemporaryDirectory() as home:
            own = {**env, "HOME": home, "COLLAB_HOME": f"{home}/.collab", "COLLAB_CONFIG": f"{home}/config.json"}
            out = subprocess.run([sys.executable, "-W", "ignore", __file__, how], env=own, check=True, capture_output=True, text=True)
        got = json.loads(out.stdout.splitlines()[-1])
        print(f"  {SENDS} messages, answered calls {'closed by the hub' if how == 'close' else 'left to the SDK'}: "
              f"{got['kib']:.1f} KiB each, {got['open']} kept open; of {REFUSED} refused, {got['refused']} kept {load()}")


if __name__ == "__main__":
    main()
