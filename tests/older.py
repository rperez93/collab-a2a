"""One released collab, run beside this one: its own process, home and settings (not a test)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

#: Evaluates what it is sent, one JSON line each way.
DRIVER = r'''
import asyncio, json, queue, sys, threading, time
from pathlib import Path
import collab
from collab.client.daemon import Daemon
from collab.client.hub_client import HubClient
from collab.config import SessionProfile
from collab.protocol import Envelope

RUN = queue.Queue()

class Listener:
    """The released daemon, whole. ON THE MAIN THREAD, as in its own process: it
    asks for signals there, and ends anywhere else."""
    def __init__(self, profile):
        self.states, self.error, self.over, self.profile = [], "", threading.Event(), profile
        RUN.put(self)
    def run(self):
        async def life():
            self.loop, self.daemon = asyncio.get_running_loop(), Daemon(self.profile)
            async def watch():
                while True:
                    if self.states[-1:] != [self.daemon.state]:
                        self.states.append(self.daemon.state)
                    await asyncio.sleep(0.005)
            watching = asyncio.create_task(watch())
            try:
                await self.daemon.run()
            finally:
                watching.cancel()
        try:
            asyncio.run(life())
        except BaseException as exc:
            self.error = repr(exc)
        self.over.set()
    def heard(self):
        return [e.text for e in self.daemon.inbox.all_events(500)]
    def stop(self):
        if not self.over.is_set():
            self.loop.call_soon_threadsafe(self.daemon._stop.set)
        return self.over.wait(20)

def until(what, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if what(): return True
        except AttributeError: pass
        time.sleep(0.02)
    return False

out, sys.stdout = sys.stdout, sys.stderr
names = dict(globals())
def answer():
    for line in sys.stdin:
        code = json.loads(line)
        try:
            try:
                made = eval(compile(code, "asked", "eval"), names)
            except SyntaxError:
                made = exec(compile(code, "asked", "exec"), names)
            said = {"ok": made}
        except Exception as exc:
            said = {"error": f"{type(exc).__name__}: {exc}"}
        out.write(json.dumps(said, default=repr) + "\n"); out.flush()
    RUN.put(None)

threading.Thread(target=answer, daemon=True).start()
while (listener := RUN.get()) is not None:
    listener.run()
'''


class Refused(Exception):
    """What the released client raised, by its own name and in its own words."""


class Older:
    def __init__(self, src: Path, home: Path) -> None:
        home.mkdir(parents=True)
        self.home = home
        # NOTHING OF THIS MACHINE'S: no agent on the path, no settings, no other session.
        self.env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "PYTHONPATH": str(src), "COLLAB_NO_WORKER": "1",
                    "COLLAB_CONFIG": str(home / "config.json"), "COLLAB_PEERS_DIR": str(home / "peers"),
                    "COLLAB_HOME": str(home / "state"), "COLLAB_NO_TUNNEL": "1", "LANG": os.environ.get("LANG", "C.UTF-8")}
        self.log = open(home / "stderr.log", "w+")
        self.process = subprocess.Popen([sys.executable, "-c", DRIVER], cwd=home, env=self.env, text=True,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log)

    def __call__(self, code: str, seconds: float = 60):
        stuck = threading.Timer(seconds, self.process.kill)
        stuck.start()
        try:
            self.process.stdin.write(json.dumps(code) + "\n")
            self.process.stdin.flush()
            line = self.process.stdout.readline()
        finally:
            stuck.cancel()
        assert line, f"it ended at {code!r}: {(self.home / 'stderr.log').read_text()[-2000:]}"
        said = json.loads(line)
        if "error" in said:
            raise Refused(said["error"])
        return said["ok"]

    def command(self, *argv: str):
        """`collab …` of that release, as its user would run it."""
        return subprocess.run([sys.executable, "-m", "collab.cli", *argv], cwd=self.home, env=self.env, text=True,
                              capture_output=True, timeout=60, stdin=subprocess.DEVNULL)

    def close(self) -> None:
        self.process.stdin.close()
        try:
            self.process.wait(10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(10)
        self.log.close()


@pytest.fixture(scope="session")
def released(tmp_path_factory):
    """`released("v2.4.4")`: the `src` of that release, from this repository's own tag."""
    where = tmp_path_factory.mktemp("released")

    def source(tag):
        made = where / tag
        if not made.exists():
            packed = subprocess.run(["git", "-C", str(Path(__file__).resolve().parents[1]), "archive", tag, "src"], capture_output=True)
            if packed.returncode:
                pytest.skip(f"this checkout has no tag {tag}")
            made.mkdir()
            subprocess.run(["tar", "-x", "-C", str(made)], input=packed.stdout, check=True)
        return made / "src"
    return source
