"""Slow readers, silent ones and one that sips, side by side on one real hub. IN A NETWORK OF ITS OWN: started by
`test_a_member_that_reads_nothing_holds_little_of_the_hub.py` with `unshare`, prints one line of JSON.

WHY THERE. How often a reader's system tells of new room is the network's doing. On one machine's own loopback it did so
every 8 to 12 s for a reader that was silent for 33 s in a private network, and a hub without the mend passed there.
"""

from __future__ import annotations

import ctypes
import fcntl
import json
import os
import socket
import struct
import sys
import threading
import time
from pathlib import Path

LASTS = 135.0           # seconds the slow ones read slowly: through two of the longest silences that are survived
MIB = 1 << 20


def loopback_up() -> None:
    with socket.socket() as s:
        fcntl.ioctl(s, 0x8914, struct.pack("16sH14x", b"lo", 0x1 | 0x40))       # SIOCSIFFLAGS: up, running


def system_limit(hub, sock) -> int:
    """TCP_USER_TIMEOUT of the hub's end of this connection, in ms, read from outside: the hub is this process's child."""
    port, ours = f":{hub.cfg.port:04X}", f":{sock.getsockname()[1]:04X}"
    inode = next(r[9] for r in (line.split() for line in Path("/proc/net/tcp").read_text().splitlines()[1:])
                 if r[1].endswith(port) and r[2].endswith(ours))
    folder = Path(f"/proc/{hub.process.pid}/fd")
    number = next(int(f.name) for f in folder.iterdir() if os.path.lexists(f) and os.readlink(f) == f"socket:[{inode}]")
    pid = os.pidfd_open(hub.process.pid)
    try:
        got = ctypes.CDLL(None, use_errno=True).syscall(438, pid, number, 0)      # pidfd_getfd
        if got < 0:
            raise OSError(ctypes.get_errno(), "pidfd_getfd")
        with socket.socket(fileno=got) as theirs:
            return theirs.getsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT)
    finally:
        os.close(pid)


def main(folder: Path) -> dict:
    from test_a_member_that_reads_nothing_holds_little_of_the_hub import _asks_for_a_file, _shared
    from test_a_standby_that_reads_nothing_holds_little_of_the_hub import V1, Hub
    os.environ.update(COLLAB_HOME=str(folder / "home"), COLLAB_CONFIG=str(folder / "config.json"), COLLAB_PEERS_DIR=str(folder / "peers"))
    hub = Hub(folder)
    try:
        large, small = (f"{V1}/files/{_shared(hub, size)}/content" for size in (10, 3.5))
        said: dict = {"readers": {}, "ended": {}, "limit": {}}
        began = time.monotonic()

        def reads(name, rate, buffer, path, size, pause=0.0):
            got = 0
            try:
                with _asks_for_a_file(hub, path, buffer) as s:
                    s.settimeout(60)
                    if pause:
                        time.sleep(pause)
                        said["limit"]["while it is silent"] = system_limit(hub, s)
                    while not pause and (now := time.monotonic() - began) < LASTS:
                        if got >= rate * now:
                            time.sleep(0.02)
                        elif piece := s.recv(4096):
                            got += len(piece)
                        else:
                            raise EOFError
                    while got < size:                       # the whole file is there for it, its head besides
                        if not (piece := s.recv(MIB)):
                            raise EOFError
                        got += len(piece)
                    if pause:
                        time.sleep(3)                       # one look later, and before an idle connection is closed
                        said["limit"]["when it has the answer"] = system_limit(hub, s)
                said["readers"][name] = "whole"
            except Exception as exc:                        # noqa: BLE001 – A RESET IS NO EOF: noted as one, three cut readers were «none»
                said["readers"][name] = f"{type(exc).__name__} after {time.monotonic() - began:.0f} s, with {got / 1e6:.2f} MB"
        readers = [threading.Thread(target=reads, args=one) for one in (
            ("12 KB/s, the system's room", 12_000, 0, large, 10 ** 7), ("12 KB/s, 1 MiB", 12_000, MIB, large, 10 ** 7),
            ("8 KB/s, 1 MiB", 8_000, MIB, large, 10 ** 7), ("6 KB/s, 1 MiB", 6_000, MIB, large, 10 ** 7),
            ("6 KB/s, 1 MiB, the tail", 6_000, MIB, small, 35 * 10 ** 5), ("silent for 30 s, then all", 0, MIB, large, 10 ** 7, 30.0))]
        quiet = {"nothing, 4 KiB": [_asks_for_a_file(hub, large, 4096) for _ in range(5)],
                 "nothing, 1 MiB": [_asks_for_a_file(hub, large, MIB) for _ in range(5)],
                 "3,000 bytes every 9 s, 4 KiB": [_asks_for_a_file(hub, large, 4096, segment=1448) for _ in range(5)]}
        [t.start() for t in readers]
        before, most, sip = hub.mib, 0, began + 9
        while any(t.is_alive() for t in readers) or len(said["ended"]) < len(quiet) and time.monotonic() < began + LASTS:
            if time.monotonic() >= sip:
                sip += 9
                for s in quiet["3,000 bytes every 9 s, 4 KiB"]:
                    try:
                        s.recv(3000, socket.MSG_DONTWAIT)
                    except OSError:
                        pass
            most = max(most, hub.mib)
            rows = [line.split() for line in Path("/proc/net/tcp").read_text().splitlines()[1:]]
            # IN WHATEVER STATE: one that the hub had cut stood for 20 s more with all that was unsent, and was not counted.
            there = {r[2] for r in rows if r[1].endswith(f":{hub.cfg.port:04X}")}
            for name, sockets in quiet.items():
                if name not in said["ended"] and not any(f"0100007F:{s.getsockname()[1]:04X}" in there for s in sockets):
                    said["ended"][name] = round(time.monotonic() - began)
            time.sleep(0.5)
        return {**said, "hub_mib": [before, most]}
    finally:
        hub.close()


if __name__ == "__main__":
    loopback_up()
    print(json.dumps(main(Path(sys.argv[1]))))
