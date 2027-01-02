"""Collabs of two majors on one machine: the released ones from their tags, and this tree as 3.0.0 (not a test).

Nothing is installed and nothing is fetched: `git archive` of this repository's own tags. THIS TREE
CALLS ITSELF 3.0.0 IN A COPY until the version is that: it speaks protocol 3 and asks for a package of at
least 3.0.0, so under its old name it refuses itself.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from collab import __version__

ROOT = Path(__file__).resolve().parents[1]
RELEASED = ("v2.0.0", "v2.1.2", "v2.2.0", "v2.3.0", "v2.3.3", "v2.4.0", "v2.4.1", "v2.4.2", "v2.4.3", "v2.4.4", "v2.5.0", "v2.5.1")
if sys.version_info < (3, 12):
    # Their `cli.py` holds an f-string over two lines: from v1.26.0 to v2.1.2 no command of theirs ran on 3.10 or 3.11.
    RELEASED = RELEASED[2:]
THREE = "3.0.0"


def given_to_others() -> range:
    """The ports of which the system gives one to whoever asks for any, as most tests do, and to each connection that goes out."""
    try:
        low, high = map(int, Path("/proc/sys/net/ipv4/ip_local_port_range").read_text().split())
    except (OSError, ValueError):                            # macOS: 49152 and up; others begin at 32768
        low, high = 32768, 65535
    return range(low, high + 1)


def port() -> int:
    """A free one for a session, AND STILL FREE WHEN IT COMES BACK. A session is ended here and brought back at its port, and for a second or two nobody holds it.

    NOT ONE OF THE RANGE THE SYSTEM HANDS OUT, which the kernel is asked for. Taken by then, 3.x goes on at another port and says so, as it
    should, and a shared file has another address: «files» was not what it had been (Python 3.10, 2027-01-02). Settled by
    others made to take such ports all the while: 6 of 8 runs were red before, and 0 of 8 with ports from outside that range,
    when they still went up to 59999.

    AND NONE FROM 49152 UP, the range set aside for handing out (IANA): other systems do so there, and one of them may share
    the network that the tests run on."""
    others = given_to_others()
    mine = [n for n in range(20_000, 49_152) if n not in others]
    for at in [*random.sample(mine, min(50, len(mine))), 0]:
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", at))
            except OSError:
                continue
            return s.getsockname()[1]
    raise AssertionError("no port is free")


class Trees:
    def __init__(self, where: Path):
        self.where = where

    def of(self, tag: str) -> Path:
        """The whole tree of a release, `src` and `tests`."""
        made = self.where / tag
        if not made.exists():
            packed = subprocess.run(["git", "-C", str(ROOT), "archive", tag, "src", "tests"], capture_output=True)
            if packed.returncode:
                pytest.skip(f"this checkout has no tag {tag}")
            made.mkdir()
            subprocess.run(["tar", "-x", "-C", str(made)], input=packed.stdout, check=True)
        return made

    def three(self) -> Path:
        if int(__version__.split(".")[0]) >= 3:
            return ROOT
        made = self.where / "three"
        if not made.exists():
            for part in ("src", "tests"):
                shutil.copytree(ROOT / part, made / part, ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))
            init = made / "src" / "collab" / "__init__.py"
            init.write_text(init.read_text().replace(f'"{__version__}"', f'"{THREE}"'))
        return made


class Person:
    """Somebody with a home of their own, who runs whichever collab they have at the moment."""

    def __init__(self, home: Path):
        self.home = home
        (home / "work").mkdir(parents=True)
        self.env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "LANG": os.environ.get("LANG", "C.UTF-8"), "NO_COLOR": "1",
                    "COLLAB_NO_WORKER": "1", "COLLAB_NO_TUNNEL": "1", "COLLAB_NO_UPDATE_CHECK": "1", "COLLAB_NGROK_API_PORTS": "",
                    "COLLAB_CONFIG": str(home / "c" / "config.json"), "COLLAB_PEERS_DIR": str(home / "peers"),
                    "COLLAB_HOME": str(home / "state"), "COLLAB_STATE_DIR": str(home / "s"), "COLLAB_FIRST_RUN": "0"}

    def run(self, tree: Path, *argv: str, **env: str) -> subprocess.CompletedProcess[str]:
        # INTO A FILE, not a pipe: a hub or a listener that the command starts keeps the pipe
        # open, and the call would wait for the end of that.
        said = self.home / "said"
        with said.open("w+") as out, (self.home / "said.err").open("w+") as err:
            done = subprocess.run([sys.executable, "-m", "collab.cli", *argv], cwd=self.home / "work", stdin=subprocess.DEVNULL,
                                  env={**self.env, "PYTHONPATH": str(tree / "src"), **env}, stdout=out, stderr=err, text=True, timeout=90)
            out.seek(0), err.seek(0)
            done.stdout, done.stderr = out.read(), err.read()
        return done

    def ok(self, tree: Path, *argv: str) -> str:
        done = self.run(tree, *argv)
        assert done.returncode == 0, f"{argv}: {done.stdout}{done.stderr}"
        return done.stdout

    def hosts(self, tree: Path, at: int, *argv: str) -> str:
        """Start or resume the session; the join link."""
        self.ok(tree, "host", "--no-tunnel", "--port", str(at), "--keep", *argv)
        return self.link(tree)

    def link(self, tree: Path) -> str:
        return next(w for w in self.ok(tree, "url").split() if w.startswith("http") and "#" in w)

    def status(self, tree: Path) -> dict:
        return json.loads(self.ok(tree, "status", "--json"))

    def kills(self, tree: Path) -> None:
        """`collab kill`, AND THE HOME AT REST. The command writes the stop down, signals the hub and the listener and waits for neither, by design: whoever brings the
        session back waits for the hub to end. Whoever reads the stores themselves has to wait too. In 90 kills the hub still lived each time as the command ended, and the
        listener in 14, with a journal of `worker.db` there in 5: it was listed here, and gone when it was opened (GitHub, 2027-01-01)."""
        theirs = {(pid, began) for path in (self.home / "state").rglob("sessions/s_*/*.*") if path.name in ("daemon.pid", "hub.json")
                  for pid in [_pid_in(path)] if pid and (began := _began(pid))}
        assert theirs, "nobody of this home runs: there is nothing to kill"
        self.ok(tree, "kill")
        until(lambda: not any(_began(pid) == began for pid, began in theirs))

    def over(self, *trees: Path) -> None:
        """End what this home still runs, by collab's own commands: they check whose process it is."""
        for tree in trees:
            for argv in (("daemon", "stop"), ("kill",)):
                self.run(tree, *argv)


class Recorder:
    """An address that passes everything on to a hub, and keeps every byte that came in."""

    def __init__(self, to: str):
        self.to, self.port, self.loop, self.heard = int(to.split("#")[0].rstrip("/").rsplit(":", 1)[1]), port(), asyncio.new_event_loop(), b""
        self.url, ready = f"http://127.0.0.1:{self.port}", threading.Event()

        async def serve():
            await asyncio.start_server(self._one, "127.0.0.1", self.port)
            ready.set()
        self.loop.create_task(serve())
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        assert ready.wait(10)

    async def _one(self, reader, writer):
        try:
            up_reader, up_writer = await asyncio.open_connection("127.0.0.1", self.to)
        except OSError:
            return writer.close()

        async def pass_on(r, w, keep):
            try:
                while data := await r.read(65536):
                    if keep:
                        self.heard += data
                    w.write(data)
                    await w.drain()
            except OSError:
                pass
            finally:
                w.close()
        await asyncio.gather(pass_on(reader, up_writer, True), pass_on(up_reader, writer, False))

    def close(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(10)


def _pid_in(path: Path) -> int:
    """Whom `daemon.pid` or `hub.json` names; 0 for nobody."""
    try:
        text = path.read_text()
        return int(json.loads(text)["pid"] if path.suffix == ".json" else text.split()[0])
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return 0


def _began(pid: int) -> str:
    """When this process began; "" once it has ended. WITH ITS LAST THREAD: the first one may be over, and another still at a file."""
    if not Path("/proc/self/stat").exists():                # macOS: that it is there is all that is asked
        try:
            os.kill(pid, 0)
        except OSError:
            return ""
        return "some time"
    try:
        words = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
        return "" if words[0] in "ZX" and len(os.listdir(f"/proc/{pid}/task")) < 2 else words[19]
    except OSError:
        return ""


def until(what, seconds: float = 30.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := what():
            return found
        time.sleep(0.2)
    raise AssertionError("it never came")


# --- what a file is, and whether 2.5.0 can still use it -------------------------------------------

def shape(home: Path) -> dict[str, dict]:
    """Every table of every database under `home`: column → (type, NOT NULL, has a default, place in the key)."""
    found: dict[str, dict] = {}
    for path in sorted(p for p in home.rglob("*") if p.is_file() and not p.is_symlink()):
        with path.open("rb") as raw:                    # by what it is: two of the stores are called `.sqlite`
            if raw.read(16) != b"SQLite format 3\0":
                continue
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            tables = [t for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
            found[str(path.relative_to(home))] = {
                t: {c[1]: (c[2], c[3], c[4] is not None, c[5]) for c in db.execute(f'PRAGMA table_info("{t}")')} for t in tables}
        finally:
            db.close()
    return found


def unreadable_by_250(before: dict[str, dict], after: dict[str, dict]) -> list[str]:
    """Each change that 2.5.0 cannot live with: which file, table and column, and what it would do. NOT EVERY change: a new
    table, and a new column that may be empty or has a default, are left alone by it, and lines about those would hide the rest."""
    def said(column):
        return column[0] + (" NOT NULL" if column[1] else "") + (" DEFAULT" if column[2] else "") + (" in the key" if column[3] else "")
    wrong = []
    for name, had in before.items():
        if name not in after:
            continue                            # a file that is gone is missed by what the programs say of it
        for table, columns in had.items():
            now = after[name].get(table)
            if now is None:
                wrong.append(f"{name}: the table {table} is gone. 2.5.0 makes it again, empty, where it opens the file for writing, "
                             f"and fails where it only reads: «no such table: {table}»")
                continue
            for column, was in columns.items():
                if column not in now:
                    wrong.append(f"{name}: {table} has no {column} any more. 2.5.0 fails at every statement that names it, as when "
                                 f"it had: «no such column: {column}»")
                elif now[column] != was:
                    wrong.append(f"{name}: {table}.{column} was {said(was)} and is {said(now[column])}. 2.5.0 writes and reads the first")
            wrong += [f"{name}: {table}.{column} is new, {said(is_)}. 2.5.0 does not know it, so each row it adds fails: "
                      f"«NOT NULL constraint failed: {table}.{column}». Give it a default, or let it be empty"
                      for column, is_ in now.items() if column not in columns and is_[1] and not is_[2]]
    return wrong


def lost(was, now, where: str = "") -> list[str]:
    """What was said before and is not said any more, by its place. More than before is no loss."""
    if isinstance(was, dict) and isinstance(now, dict):
        return [line for k, v in was.items() for line in (
            lost(v, now[k], f"{where}.{k}" if where else str(k)) if k in now else [f"{where}.{k}: 2.5.0 kept {v!r}, and it is not there now"])]
    if isinstance(was, list) and isinstance(now, list):
        key = next((k for k in ("id", "goal_id", "intake_id", "op_id", "seq", "credential_id") if was and all(isinstance(x, dict) and k in x for x in was)), None)
        if key is None:
            return [f"{where}: 2.5.0 kept {x!r}, and it is not there now" for x in was if x not in now]
        there = {x.get(key): x for x in now if isinstance(x, dict)}
        return [line for x in was for line in (lost(x, there[x[key]], f"{where}[{key}={x[key]}]") if x[key] in there else
                                               [f"{where}[{key}={x[key]}]: 2.5.0 kept it, and it is not there now"])]
    return [] if was == now else [f"{where}: 2.5.0 kept {was!r}, and it is {now!r} now"]


@pytest.fixture(scope="session")
def trees(tmp_path_factory):
    return Trees(tmp_path_factory.mktemp("majors"))


@pytest.fixture(scope="session")
def released(trees):
    """A tag → the `src` of that release: what it reads of a home that this version leaves."""
    return lambda tag: trees.of(tag) / "src"
