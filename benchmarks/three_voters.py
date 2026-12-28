"""A drill for three real machines: a session's store that a majority writes (H6.5, `server/ordered.py`). AN EXPERIMENT'S
TOOL AND NO SETTING: it makes throwaway sessions of its own, in a folder you name, and touches no session of yours.

    python3 benchmarks/three_voters.py begin FOLDER a=HOST:PORT b=HOST:PORT c=HOST:PORT
    ... copy FOLDER/a to the first machine, FOLDER/b to the second, FOLDER/c to the third; then on each
    python3 benchmarks/three_voters.py run FOLDER/a [--seconds 600]
    ... and while they run: pull a cable, kill one, freeze one, set a clock, put back an older copy of one's folder
    ... then bring the three folders together again
    python3 benchmarks/three_voters.py check FOLDER

(PYTHONPATH has to lead to `src` of this checkout on each.) `run`: a machine that hears no leader stands after a pause drawn
anew each time; one that leads writes, some of it as operations that are asked for again under their id; what it was told is
stored goes into `told.txt`, on the disk, before the next. Stopped and started again it goes on, once it has heard both others;
with one of them lost it says so. A file named `stop` in its folder ends it. `--nothing-was-put-back` is your word that its folder is no older copy. `check` says whether the three
files are one history, whether all that was called stored is in it, and whether anything is there twice.

WHAT GOES OVER THE LINE is signed with a secret that `begin` made and is NOT ENCRYPTED: drawn text and nothing else. Stop all
three before `check`; and let all three run together for a while first, or it says that one is behind.

It has been run on ONE computer: in three processes, and on three isolated hosts of containers (`benchmarks/hosts/voters.py`).
On three computers it has never been run by us.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import hmac
import json
import os
import random
import shutil
import socket
import socketserver
import sqlite3
import sys
import threading
import time
from pathlib import Path

#: One message at most, and how long one may take: a voter sends 1 MiB at a time, or one entry of 8 as hexadecimal.
LINE, SECONDS = 32 * 1024 * 1024, 5.0


def begin(folder: Path, where: list[str]) -> int:
    from collab.server import ordered
    from collab.server.quorum import Voter
    from collab.server.store import Store
    at = dict(one.split("=", 1) for one in where)
    if len(at) != 3 or any(":" not in place for place in at.values()):
        sys.exit("three machines, each NAME=HOST:PORT")
    folder.mkdir(parents=True)
    store = Store(folder / "first.db")
    store.add_participant("alice", "h" * 40, is_host=True, meta={})
    store.add_room("general", "alice")
    store.close()
    ordered.for_voters(folder / "first.db")
    secret = os.urandom(32).hex()
    for me in at:
        (own := folder / me).mkdir(mode=0o700)
        shutil.copy(folder / "first.db", own / "session.db")
        Voter.enrol(own / "votes.db", me, at).close()
        (own / "drill.json").touch(mode=0o600)
        (own / "drill.json").write_text(json.dumps({"me": me, "at": at, "secret": secret}))
    (folder / "first.db").unlink()
    print(f"{', '.join(str(folder / me) for me in at)}: one to each machine")
    return 0


class Line:
    """Messages between the machines: a line of JSON and its signature, one to a connection."""

    def __init__(self, secret: str) -> None:
        self.key = bytes.fromhex(secret)

    def signed(self, said: dict, way: bytes) -> bytes:
        body = json.dumps(said).encode()
        return hmac.new(self.key, way + body, hashlib.sha256).hexdigest().encode() + b" " + body + b"\n"

    def read(self, file, way: bytes) -> dict | None:
        mark, _, body = file.readline(LINE).rstrip(b"\n").partition(b" ")
        return json.loads(body) if hmac.compare_digest(mark, hmac.new(self.key, way + body, hashlib.sha256).hexdigest().encode()) else None

    def ask(self, place: str, message: dict) -> dict | None:
        host, port = place.rsplit(":", 1)
        nonce = os.urandom(16)                          # an answer is one to this question
        try:
            with socket.create_connection((host, int(port)), timeout=SECONDS) as s:
                s.settimeout(SECONDS)
                s.sendall(nonce.hex().encode() + b"\n" + self.signed(message, b"asked" + nonce))
                with s.makefile("rb") as file:
                    return self.read(file, b"told" + nonce)
        except (OSError, ValueError):
            return None


def run(folder: Path, seconds: float, vouched: bool) -> int:
    from collab.protocol import Envelope
    from collab.server.ordered import NotKnown, Paused, Record
    from collab.server.quorum import Refused
    from collab.server.store import OperationExpired, Store
    drill = json.loads((folder / "drill.json").read_text())
    me, at, line = drill["me"], drill["at"], Line(drill["secret"])
    record = Record(folder / "votes.db", me, lambda machine, message: line.ask(at[machine], message),
                    vouched=vouched)

    class Heard(socketserver.StreamRequestHandler):
        timeout = SECONDS

        def handle(self) -> None:
            with contextlib.suppress(OSError, ValueError, TypeError, KeyError, Refused, Paused):
                nonce = bytes.fromhex(self.rfile.readline(64).decode().strip())
                if (message := line.read(self.rfile, b"asked" + nonce)) is not None:
                    self.wfile.write(line.signed(record.receive(message), b"told" + nonce))

    class Listens(socketserver.ThreadingTCPServer):
        allow_reuse_address = daemon_threads = True

        def handle_error(self, *_: object) -> None:
            pass
    host, port = at[me].rsplit(":", 1)
    server = Listens((host if host.startswith("127.") else "", int(port)), Heard)       # its address may be a router's
    threading.Thread(target=server.serve_forever, daemon=True).start()
    store = Store(folder / "session.db", record=record)
    started, stored, unknown, led, n, last = time.monotonic(), 0, 0, 0, 0, ""
    chance, run_id = random.Random(), os.urandom(4).hex()
    until = started + seconds
    ops: list[tuple[str, str]] = []
    beaten = False
    try:
        with open(folder / "told.txt", "a", encoding="utf-8") as told:
            while time.monotonic() < until and not (folder / "stop").exists():
                if record.why != last:
                    last = record.why
                    print(f"{time.strftime('%H:%M:%S')} {me}: {last or 'leads, and takes writes'}", flush=True)
                if record.why:
                    # DRAWN FROM MORE THAN A ROUND TAKES. With one machine silent a round of questions lasts `record.wait`, and
                    # standing is two of them: two that drew from a second and a half stood over each other again and again,
                    # each with its own vote, and once in five runs nobody led for a minute.
                    time.sleep(0.2 + chance.random() * (3 * record.wait if beaten else 1.5))
                    if not record.why:
                        continue
                    began, won = time.monotonic(), False
                    with contextlib.suppress(Refused):
                        won = record.stand() and record.ready(5.0)
                    led += won
                    beaten = not won and time.monotonic() - began >= record.wait        # somebody did not answer
                    continue
                n += 1
                try:
                    if chance.random() < 0.3:
                        op = chance.choice(ops) if ops and chance.random() < 0.5 else (f"op_{me}{run_id}{n:06d}", f"op {me} {run_id} {n}")
                        ops.append(op)
                        env = Envelope(kind="op", sender="ann", sender_id="p_ann", room="general", text=op[1])
                        store.append_operation(env, op={"op_id": op[0], "kind": "launch.request"}, issuer_id="p_ann", digest=op[1],
                                               expires_at=time.time() + 3600, check=lambda db: "", apply=lambda db: {"ran": 1})
                        said = op[1]
                    else:
                        said = f"m {me} {run_id} {n}"
                        store.append(Envelope(kind="chat", sender="ann", sender_id="p_ann", room="general", text=said))
                except (NotKnown, Paused):
                    unknown += 1
                    continue
                except OperationExpired:
                    # A LEADER WHOSE CLOCK WAS DAYS AHEAD has retired that id: refused, and never carried out again.
                    ops, unknown = [], unknown + 1
                    continue
                stored += 1
                told.write(said + "\n")
                told.flush()
                os.fsync(told.fileno())
                time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        print(f"{me}: {stored} stored, {unknown} not known or refused, led {led} times, in {time.monotonic() - started:.0f} s", flush=True)
        store.close()
        server.shutdown()
    return 0


def check(folder: Path) -> int:
    from collab.server import ordered
    seen, wrong, called = {}, [], []
    for own in sorted(p.parent for p in folder.glob("*/drill.json")):
        with contextlib.closing(sqlite3.connect(f"{(own / 'session.db').absolute().as_uri()}?mode=ro", uri=True)) as db:
            applied = db.execute("SELECT n FROM record_applied").fetchone()[0]
            rows = {name: sorted(map(repr, db.execute(f'SELECT * FROM "{name}"').fetchall())) for name in ordered.shape(db)}
            texts = [json.loads(p).get("text") for (p,) in db.execute("SELECT payload FROM events ORDER BY seq")]
        with contextlib.suppress(OSError):
            called += (own / "told.txt").read_text(encoding="utf-8").split("\n")[:-1]
        seen[own.name] = (applied, rows, texts)
        print(f"{own.name}: {applied} entries, {len(texts)} events")
        if len(texts) != len(set(texts)):
            wrong.append(f"{own.name}: something is there twice")
    if len(seen) != 3:
        sys.exit("the three folders have to be here together")
    furthest = max(seen.values(), key=lambda one: one[0])
    for me, (applied, rows, texts) in seen.items():
        if applied < furthest[0]:
            print(f"{me} is {furthest[0] - applied} entries behind: let the three run together for a moment")
        if texts != furthest[2][:len(texts)] or applied == furthest[0] and rows != furthest[1]:
            wrong.append(f"{me}: TWO HISTORIES")
    if lost := sorted(set(called) - set(furthest[2])):
        wrong.append(f"CALLED STORED, AND LOST: {len(lost)}, the first {lost[0]!r}")
    print("\n".join(wrong) or f"one history; all {len(set(called))} that were called stored are in it, each once")
    return bool(wrong)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("what", choices=("begin", "run", "check"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("machines", nargs="*")
    parser.add_argument("--seconds", type=float, default=600.0)
    parser.add_argument("--nothing-was-put-back", action="store_true",
                        help="your word that this machine's folder is no older copy: it then counts without having heard both others")
    args = parser.parse_args()
    sys.exit(begin(args.folder, args.machines) if args.what == "begin" else run(args.folder, args.seconds, args.nothing_was_put_back) if args.what == "run" else check(args.folder))
