"""A replica holds every acknowledged write (H6.2) – the copy itself.

What is held here: a round makes a whole, sound, fenced copy or leaves the one
that was there; after the host is frozen one round holds everything it ever
acknowledged; and nothing on the way between the two machines can read a block
or put one in. Enrolment, the routes and what a person sees are not in this
file. Both ends run in this process, on one disk, with no network.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import sqlite3
import threading
import time
import tracemalloc

import pytest

from collab.client import standby
from collab.client.standby import Replica
from collab.protocol import KIND_CHAT, Envelope
from collab.server import authority, replica
from collab.server.replica import BLOCK, ReplicaError
from collab.server.store import Store


class Wire:
    """The three calls a standby makes, and what may go wrong with them."""

    def __init__(self, snapshot):
        self.snapshot, self.asked, self.files_asked = snapshot, [], []
        self.fail_after = None
        self.twist = lambda label, sealed: sealed

    def manifest(self):
        return self.snapshot.sealed_manifest()

    def blocks(self, snapshot, wanted):
        assert snapshot == self.snapshot.id
        if self.fail_after is not None and len(self.asked) >= self.fail_after:
            raise ConnectionError("the line went dead")
        self.asked.append(list(wanted))
        return [self.twist(n, b) for n, b in zip(wanted, self.snapshot.blocks(wanted))]

    def file_part(self, snapshot, file_id, part):
        self.files_asked.append((file_id, part))
        return self.twist(file_id, self.snapshot.file_part(file_id, part))

    @property
    def fetched(self):
        return [n for some in self.asked for n in some]


class Pair:
    """A live session on one side and a standby's directory on the other."""

    def __init__(self, tmp_path):
        self.home = tmp_path / "host"
        self.home.mkdir()
        self.db, self.files = self.home / "hub.db", self.home / "files"
        self.files.mkdir()
        self.store = Store(self.db)
        self.host_key, self.standby_key = replica.new_key(), replica.new_key()
        self.host = replica.Host(self.home / "replica", self.db, self.files, "s_1")
        self.replica = Replica(tmp_path / "standby", "s_1")
        self.none = tmp_path / "this machine serves no session"

    def say(self, text="x"):
        return self.store.append(Envelope(kind=KIND_CHAT, sender="ann", sender_id="p_a", text=text)).seq

    def fill(self, messages, size=900):
        payload = json.dumps({"kind": "chat", "text": "y" * size})
        with self.store._lock:
            self.store._db.executemany(
                "INSERT INTO events (kind, room, sender, sender_id, ts, payload) VALUES"
                " ('chat','general','ann','p_a','',?)", ((payload,) for _ in range(messages)))
            self.store._db.commit()

    def share(self, file_id, content):
        import hashlib
        (self.files / file_id).write_bytes(content)
        with self.store._lock:
            self.store._db.execute(
                "INSERT INTO files (id, name, size, sha256, sender, created_at) VALUES (?,?,?,?,'ann',0)",
                (file_id, file_id, len(content), hashlib.sha256(content).hexdigest()))
            self.store._db.commit()

    def wire(self, **keys):
        return Wire(self.host.take(keys.get("host", self.host_key)[0],
                                   keys.get("standby", self.standby_key)[1]))

    def round(self, wire=None, *, seconds=60.0, **kw):
        return self.replica.round(wire or self.wire(), private=self.standby_key[0],
                                  host_public=self.host_key[1], live=kw.pop("live", self.none),
                                  deadline=time.monotonic() + seconds, **kw)

    def freeze(self):
        with self.store._lock:
            self.store._db.execute("BEGIN IMMEDIATE")
            authority.freeze(self.store._db, "handoff")
            self.store._db.commit()

    def copy(self):
        db = sqlite3.connect(f"file:{self.replica.path}?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        return db


@pytest.fixture()
def pair(tmp_path):
    made = Pair(tmp_path)
    yield made
    made.store.close()


def _everything(db):
    """Every row of every table but the authority's own, in one comparable value."""
    return {t: sorted(map(repr, map(tuple, db.execute(f'SELECT * FROM "{t}"')))) for t in authority.tables(db)}


def _refused(code):
    return pytest.raises(ReplicaError, check=lambda e: e.code == code)


# --- what the copy is for ------------------------------------------------------------------

def test_a_round_after_the_freeze_holds_everything_ever_acknowledged(pair):
    """Writers never stop; rounds run beside them; the host is frozen in the
    middle of a write. Whatever was acknowledged is in the copy, and nothing
    that was refused is."""
    acknowledged, refused, stop = [], [], threading.Event()

    def write(name):
        n = 0
        while not stop.is_set():
            n += 1
            text = f"{name}-{n}"
            try:
                acknowledged.append((pair.say(text), text))
            except sqlite3.IntegrityError as exc:
                assert authority.refused(exc)
                refused.append(text)
                time.sleep(0.002)
    writers = [threading.Thread(target=write, args=(w,)) for w in "abc"]
    for w in writers:
        w.start()
    def until(enough):
        # BY WHAT WAS WRITTEN, and not by the clock: with commits of 0.1 to 0.4 s, as a
        # busy disk has them, 51 of 120 runs froze before thirty writes were in, and
        # failed on that alone. The copy was whole in all 120.
        end = time.monotonic() + 120
        while not enough() and time.monotonic() < end:
            time.sleep(0.01)
    for n in range(3):
        until(lambda: len(acknowledged) > 10 * (n + 1))
        pair.round()
    until(lambda: len(acknowledged) > 40)
    pair.freeze()
    until(lambda: refused)
    done = pair.round()
    stop.set()
    for w in writers:
        w.join()
    assert len(acknowledged) > 30, "too little was written to test anything"
    assert refused, "the freeze came in the middle of writing"
    copy = pair.copy()
    said = {r["seq"]: json.loads(r["payload"])["text"] for r in copy.execute("SELECT seq, payload FROM events")}
    assert said == dict(acknowledged)
    assert done.state.authority == "frozen" and done.state.seq == max(said)
    with pair.store._lock:
        assert _everything(copy) == _everything(pair.store._db)
    copy.close()


def test_the_copy_is_a_standby_and_takes_no_write(pair):
    pair.say("kept")
    pair.round()
    db = sqlite3.connect(pair.replica.path)
    assert authority.read(db)["state"] == "standby" and authority.unfenced(db) == []
    with pytest.raises(sqlite3.IntegrityError, match="not_authority"):
        db.execute("INSERT INTO events (kind, sender, ts, payload) VALUES ('chat','x','','{}')")
    db.close()
    assert authority.read(pair.store._db)["state"] == "active", "the host's own file is untouched"
    assert not pair.replica.receiving.exists()


def test_a_host_frozen_before_anything_was_read_can_still_be_copied(pair, tmp_path):
    """The last round runs on exactly such a file, so nothing of the host's
    side may be kept in it."""
    pair.say("last word")
    pair.freeze()
    pair.store.close()
    host = replica.Host(tmp_path / "elsewhere", pair.db, pair.files, "s_1")
    done = pair.round(Wire(host.take(pair.host_key[0], pair.standby_key[1])))
    assert done.state.ready and done.state.authority == "frozen"
    pair.store = Store(pair.db)


def test_the_next_round_moves_only_what_changed(pair):
    pair.fill(20_000)
    first = pair.round()
    assert first.fetched > 250 and first.reused == 0
    pair.say("one more")
    wire = pair.wire()
    second = pair.round(wire)
    assert 0 < second.fetched == len(wire.fetched) < 25
    assert second.fetched + second.reused == wire.snapshot.manifest["blocks"]
    again = pair.wire()
    assert pair.round(again).fetched == 0 and again.asked == [], "nothing new, nothing asked for"


# --- what goes wrong on the way --------------------------------------------------------------

def test_a_round_cut_short_leaves_the_old_copy_and_the_next_one_goes_on(pair, monkeypatch):
    monkeypatch.setattr(standby, "MAX_REQUEST", 8)
    pair.say("before")
    old = pair.round().state
    pair.fill(6000)
    wire = pair.wire()
    wire.fail_after = 5
    with pytest.raises(ConnectionError):
        pair.round(wire)
    assert pair.replica.state() == old and pair.copy().execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
    wire.fail_after, had = None, set(wire.fetched)
    wire.asked = []
    pair.round(wire)
    assert had and not had & set(wire.fetched), "what had arrived is not asked for again"
    assert pair.copy().execute("SELECT COUNT(*) FROM events").fetchone()[0] == 6001


def test_a_round_ends_at_its_deadline_and_keeps_what_arrived(pair, monkeypatch):
    monkeypatch.setattr(standby, "MAX_REQUEST", 4)
    pair.fill(6000)
    ticks = iter(range(1000))
    wire = pair.wire()
    with _refused("too_slow"):
        pair.replica.round(wire, private=pair.standby_key[0], host_public=pair.host_key[1], live=pair.none,
                           deadline=8.0, clock=lambda: float(next(ticks)))
    assert not pair.replica.path.exists() and pair.replica.receiving.exists()
    arrived = set(wire.fetched)
    assert arrived
    wire.asked = []
    pair.round(wire)
    assert not arrived & set(wire.fetched)


@pytest.mark.parametrize("how", ["flipped", "swapped", "short", "earlier round"])
def test_a_block_that_is_not_the_hosts_is_refused(pair, how):
    pair.fill(2000)
    earlier = pair.wire().snapshot
    wire = pair.wire()
    real = {n: b for n, b in enumerate(wire.snapshot.blocks([0, 1, 2]))}
    wire.twist = {"flipped": lambda n, b: b[:-1] + bytes([b[-1] ^ 1]) if n == 1 else b,
                  "swapped": lambda n, b: real[2] if n == 1 else b,
                  "short": lambda n, b: b[:-40] if n == 1 else b,
                  "earlier round": lambda n, b: earlier.blocks([1])[0] if n == 1 else b}[how]
    with _refused("not_from_the_host"):
        pair.round(wire)
    assert not pair.replica.path.exists()
    wire.twist = lambda n, b: b
    assert pair.round(wire).state.ready, "and an honest round afterwards mends it"


def test_only_the_enrolled_host_can_make_a_round_and_only_this_machine_can_read_it(pair):
    """Encrypting to the standby's public key takes no secret at all, so that
    alone would let a tunnel's provider hand over a session of its own."""
    pair.say("private")
    stranger = replica.new_key()
    with _refused("not_from_the_host"):
        pair.round(pair.wire(host=stranger))
    with _refused("not_from_the_host"):
        pair.round(pair.wire(standby=stranger))
    seen = json.dumps(pair.wire().manifest()) + "".join(
        base64.b64encode(b).decode() for b in pair.wire().snapshot.blocks([0]))
    assert "s_1" not in seen and "SQLite" not in seen


def test_an_older_snapshot_still_being_served_keeps_its_own_bytes(pair):
    """Two rounds overlap; the second replaces the file on disk. Served by its
    name, the first would have sealed two contents under one key."""
    pair.say("first")
    first = pair.wire()
    before = first.snapshot.blocks([0])
    pair.fill(3000)
    second = pair.wire()
    assert first.snapshot.blocks([0]) == before
    assert first.snapshot.id != second.snapshot.id
    assert pair.round(first).state.seq < pair.round(second).state.seq


@pytest.mark.parametrize("change", [{"session": "s_other"}, {"blocks": 0}, {"size": 1}, {"v": 99},
                                    {"authority": "relinquished"}, {"hashes": "AAAA"},
                                    {"files": [{"id": "../../hub.db", "size": 1, "sha256": "x",
                                                "state": "present"}]}])
def test_a_list_that_does_not_describe_this_session_is_refused(pair, change):
    pair.say()
    wire = pair.wire()
    wire.snapshot.manifest.update(change)
    with _refused("bad_manifest"):
        pair.round(wire)
    assert not pair.replica.path.exists()


def test_a_host_that_is_behind_the_copy_cannot_take_writes_away_from_it(pair, tmp_path):
    """A host restored from an old backup, offering what it has."""
    pair.say("one")
    old = pair.wire()
    pair.say("two")
    pair.round()
    with _refused("behind"):
        pair.round(old)
    assert pair.copy().execute("SELECT COUNT(*) FROM events").fetchone()[0] == 2


def test_a_damaged_snapshot_never_becomes_the_replica(pair):
    pair.fill(3000)
    snapshot = pair.host.take(pair.host_key[0], pair.standby_key[1])
    path = pair.home / "replica" / "snapshot.db"
    raw = bytearray(path.read_bytes())
    raw[BLOCK * 3:BLOCK * 3 + 9000] = os.urandom(9000)
    path.write_bytes(raw)
    hashes = replica.block_hashes(path)
    snapshot.manifest.update(id=replica.identity(hashes),
                             hashes=base64.b64encode(b"".join(hashes)).decode())
    snapshot.id = snapshot.manifest["id"]
    with _refused("damaged"):
        pair.round(Wire(snapshot))
    assert not pair.replica.path.exists() and not pair.replica.receiving.exists()


@pytest.mark.parametrize("link", [os.link, os.symlink])
@pytest.mark.parametrize("known", [True, False])
def test_no_byte_is_written_through_another_files_name(pair, tmp_path, link, known):
    """The mark's own check comes after the blocks: through a link they had
    gone into the live session's file by then, and this one is of ANOTHER
    session. Refused also when nobody said that file was the live one."""
    (tmp_path / "other").mkdir()
    other = Pair(tmp_path / "other")
    other.say("mine")
    other.store.close()                     # nothing left in the log beside it
    before = other.db.read_bytes()
    pair.say("somebody else's session")
    pair.replica.directory.mkdir(parents=True)
    link(other.db, pair.replica.receiving)
    with _refused("live_file"):
        pair.round(live=other.db if known else pair.none)
    assert other.db.read_bytes() == before


# --- shared files -----------------------------------------------------------------------------

def test_a_copy_is_ready_only_with_every_file_the_session_still_keeps(pair):
    pair.share("f_one", os.urandom(BLOCK * 2 + 17))
    pair.share("f_empty", b"")
    pair.share("f_lost", b"gone from the disk")
    (pair.files / "f_lost").unlink()
    done = pair.round()
    assert done.state.missing == ["f_lost"] and not done.state.ready
    assert (pair.replica.files / "f_one").read_bytes() == (pair.files / "f_one").read_bytes()
    (pair.files / "f_lost").write_bytes(b"gone from the disk")
    wire = pair.wire()
    assert pair.round(wire).state.ready and {f for f, _ in wire.files_asked} == {"f_lost"}
    with pair.store._lock:
        pair.store._db.execute("UPDATE files SET state='collected' WHERE id='f_one'")
        pair.store._db.commit()
    pair.round()
    assert not (pair.replica.files / "f_one").exists(), "collected on the host, kept nowhere"


def test_a_file_collected_while_it_is_copied_is_missing_and_not_an_error(pair):
    pair.share("f_one", b"a" * 100)
    wire = pair.wire()
    (pair.files / "f_one").unlink()
    done = pair.round(wire)
    assert done.state.missing == ["f_one"] and pair.replica.path.exists()


def test_the_host_knows_which_of_the_files_it_sent_are_damaged_there(pair):
    """By the bytes as they went out, in one part and in many. One of another size, one that went out whole and one that nobody asked for are not among them."""
    for name, raw in (("f_small", b"a" * 100), ("f_large", os.urandom(BLOCK * 3 + 17)), ("f_full", os.urandom(BLOCK * 2)), ("f_whole", os.urandom(BLOCK * 2 + 1)), ("f_short", b"b" * 200)):
        pair.share(name, raw)
    wire = pair.wire()
    for name in ("f_small", "f_large", "f_full"):
        raw = bytearray((pair.files / name).read_bytes())
        raw[-1] ^= 1
        (pair.files / name).write_bytes(raw)
    (pair.files / "f_short").write_bytes(b"b" * 199)           # since the list was made; the next has it as lost
    assert wire.snapshot.damaged == {}, "nothing was sent yet"
    done = pair.round(wire)
    assert wire.snapshot.damaged == dict.fromkeys(("f_small", "f_large", "f_full"), ("wrong_bytes", "")) == done.damaged and set(done.state.owed) == {*done.damaged, "f_short"}
    assert pair.round().state.lost == ["f_short"]
    # ASKED FOR OUT OF ORDER, nothing is known: a digest over parts that are missing would call any file damaged.
    other = pair.wire().snapshot
    for part in (1, 2, 3, 0, 2, 3, 0, 0, 1, 1):
        other.file_part("f_large", part)
    for file_id, part in (("f_whole", 0), ("f_large", 1), ("f_whole", 1), ("f_large", 2), ("f_whole", 2), ("f_large", 3)):
        other.file_part(file_id, part)
    assert other.damaged == {}
    for part in range(4):
        other.file_part("f_large", part)
    assert set(other.damaged) == {"f_large"}


@pytest.mark.parametrize("why, code", [("EIO", "unreadable"), ("EISDIR", "unreadable"), ("ESTALE", "unreadable"), ("EPROTO", "unreadable"),
                                       ("EACCES", "not_allowed"), ("EPERM", "not_allowed"), ("ENOENT", "gone"),
                                       ("EMFILE", "busy"), ("ENFILE", "busy"), ("ENOMEM", "busy"), ("EAGAIN", "busy")])
def test_only_what_is_the_files_own_fault_makes_it_damaged(pair, monkeypatch, why, code):
    """A HUB THAT IS OUT OF DESCRIPTORS reads the same file a moment later: called damaged, it would have been taken out by its owner. In the second of three parts. And what the copy has it keeps.
    EVERY OTHER ERROR IS THE FILE'S, named here or not (ESTALE, a network disk): one that was on no list ended each round for good, and the good file behind it never came."""
    import builtins
    import errno
    pair.share("f_had", b"had" * 50)
    assert pair.round().state.ready
    pair.share("f_a", os.urandom(BLOCK * 3))
    pair.share("f_behind", b"behind" * 20)
    wire, asked, real = pair.wire(), [], open

    def fails(path, *args, **kw):
        if str(path) == str(pair.files / "f_a"):
            asked.append(path)
            if len(asked) == 2:
                raise OSError(getattr(errno, why), os.strerror(getattr(errno, why)))
        return real(path, *args, **kw)
    monkeypatch.setattr(builtins, "open", fails)
    if code == "busy":                                          # the round ends, and the same line works later
        with _refused("busy"):
            pair.round(wire)
        assert wire.snapshot.damaged == {}
    else:
        done = pair.round(wire)
        hurt = {} if code == "gone" else {"f_a": (code, os.strerror(getattr(errno, why)))}
        assert done.state.owed == ["f_a"] and done.damaged == hurt == wire.snapshot.damaged
        assert (pair.replica.files / "f_behind").exists(), "and the round goes on to the rest"
    assert (pair.replica.files / "f_had").read_bytes() == b"had" * 50
    assert pair.round().state.ready


def test_a_folder_that_cannot_be_entered_is_one_trouble_and_loses_no_file(pair):
    """EACH FILE IN IT COUNTED AS «no longer there», so the copy was called as whole as it could be, and a handoff left them all behind. Only a file that is not
    there is lost. With nothing shared the folder is nobody's trouble."""
    if os.geteuid() == 0:
        pytest.skip("whoever runs this enters any folder")
    pair.files.chmod(0o600)
    try:
        assert pair.round().state.ready, "nothing is shared"
        pair.files.chmod(0o700)
        pair.share("f_a", b"a" * 100)
        pair.files.chmod(0o600)
        with pytest.raises(ReplicaError, match="Permission denied", check=lambda e: e.code == "files_unreachable"):
            pair.wire()
        pair.files.chmod(0o700)
        wire = pair.wire()
        pair.files.chmod(0o600)                                 # between the list and the read
        with _refused("files_unreachable"):
            pair.round(wire)
        assert wire.snapshot.damaged == {}, "the file is not to blame"
    finally:
        pair.files.chmod(0o700)
    # AN OUTER DISK THAT IS AWAY: the folder is not there at all.
    wire = pair.wire()
    away = pair.files.rename(pair.home / "away")
    for asks in (pair.wire, lambda: pair.round(wire)):
        with pytest.raises(ReplicaError, match="is not there – is its disk", check=lambda e: e.code == "files_unreachable"):
            asks()
    away.rename(pair.files)
    assert pair.round().state.ready


def test_a_file_whose_size_cannot_be_asked_is_not_lost(pair, monkeypatch):
    """The `stat` for the list failed, for whatever reason, and it was «no longer there». Its own read says what is wrong."""
    import errno
    from pathlib import Path
    pair.share("f_a", b"a" * 100)
    real = Path.stat
    with monkeypatch.context() as now:
        def fails(self, **kw):
            if self == pair.files / "f_a":
                raise OSError(errno.EIO, "Input/output error")
            return real(self, **kw)
        now.setattr(Path, "stat", fails)
        wire = pair.wire()
    assert [f["state"] for f in wire.snapshot.manifest["files"]] == ["present"]
    (pair.files / "f_a").unlink()
    assert [f["state"] for f in pair.wire().snapshot.manifest["files"]] == ["missing"]


# --- what it costs ---------------------------------------------------------------------------------

def test_the_digest_of_what_is_sent_costs_little_and_holds_nothing(pair, monkeypatch):
    """0.6 s of processor for a GIGABYTE that is sent, beside 0.8 for reading and sealing it, and no memory (2026-12-29, 500 MB). Once for each file: what
    the standby has is not sent again."""
    import resource
    raw = os.urandom(10_000_000)
    for n in range(8):
        pair.share(f"f_{n}", raw)

    def sent():
        snapshot = pair.wire().snapshot
        before = resource.getrusage(resource.RUSAGE_SELF)
        began = time.monotonic()
        for n in range(8):
            for part in range(-(-len(raw) // BLOCK)):
                snapshot.file_part(f"f_{n}", part)
        after = resource.getrusage(resource.RUSAGE_SELF)
        return after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime, time.monotonic() - began, (after.ru_maxrss - before.ru_maxrss) / 1024
    processor, wall, resident = sent()
    with monkeypatch.context() as as_it_was:
        as_it_was.setattr(replica.Snapshot, "_weigh", lambda *a: None)
        plain, _, _ = sent()
    print(f"\n80 MB sent: {processor:.3f} s of processor, {plain:.3f} without; {wall:.3f} s; {resident:.1f} MiB more at the most")
    assert processor - plain < 1.0 and resident < 16                # twenty times 0.05 s; eight files of 10 MB would be 76 MiB

def test_a_full_disk_is_said_before_anything_is_written(pair, monkeypatch):
    pair.say()
    wire = pair.wire()
    monkeypatch.setattr(replica.shutil, "disk_usage", lambda path: type("U", (), {"free": 1000})())
    with _refused("disk_full"):
        pair.wire()
    with _refused("disk_full"):
        pair.round(wire)
    assert not pair.replica.receiving.exists()


def test_one_snapshot_at_a_time(pair):
    pair.say()
    with pair.host._busy:
        with _refused("busy"):
            pair.wire()
    pair.wire()


def test_a_round_holds_a_few_megabytes_whatever_the_size_of_the_session(pair):
    pair.fill(60_000)
    tracemalloc.start()
    try:
        done = pair.round()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    size = pair.replica.path.stat().st_size
    print(f"\n{size / 1e6:.0f} MB copied in {done.seconds:.2f} s; at most {peak / 1e6:.1f} MB held")
    assert size > 60e6 and peak < 16e6


def test_a_copy_that_was_away_catches_up_with_what_it_missed_and_no_more(pair):
    """THE BACKLOG: 20,000 messages written while the standby was off, on a session of 60,000. The plan asks for a figure and
    names no bound. Measured 2026-12-24 beside other work, three times: 356 of its 1,360 pieces fetched, 0.4 s, 0.37 s CPU and
    9.0 MB held."""
    pair.fill(60_000)
    whole = pair.round()
    pair.fill(20_000)
    top = pair.say("the last before it came back")
    wire = pair.wire()
    tracemalloc.start()
    try:
        began = time.process_time()
        done = pair.round(wire)
        cpu, peak = time.process_time() - began, tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    with contextlib.closing(pair.copy()) as copy:
        assert copy.execute("SELECT MAX(seq) FROM events").fetchone()[0] == top, "every message it missed"
    print(f"\n20,000 messages behind: {done.fetched} pieces fetched, {done.reused} kept, {done.seconds:.2f} s, {cpu:.2f} s CPU, {peak / 1e6:.1f} MB held")
    assert done.fetched < whole.fetched / 2 and done.reused > done.fetched, "it copied again what it had"
    assert peak < 16e6 and done.seconds < 30


@pytest.mark.parametrize("folder", ["C#proj", "what?x", "a%20b", "plain", "ñ and spaces"])
def test_a_session_is_copied_wherever_it_is_kept(tmp_path, folder):
    """R10H-4: the path went into a `file:` address as it was, and «#» ended it."""
    (tmp_path / folder).mkdir()
    pair = Pair(tmp_path / folder)
    pair.say("here")
    assert pair.round(pair.wire()).state.ready


def test_what_the_session_deleted_is_not_in_the_copy(tmp_path):
    """R10H-5. A long value's pages go back to the file with their bytes, and the backup copies them; the host's
    human was told that a command line is there until it is used."""
    pair = Pair(tmp_path)
    secret = "ZQX-the-command-line-ZQX "
    with pair.store._lock:
        db = pair.store._db
        for n in range(40):
            db.execute("INSERT INTO events (kind, room, sender, ts, payload) VALUES ('chat','general','a','',?)",
                       (secret * 2000,))
        db.commit()
        db.execute("DELETE FROM events WHERE payload LIKE 'ZQX%'")
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        free = db.execute("PRAGMA freelist_count").fetchone()[0]
    assert free > 400 and secret.encode() in pair.db.read_bytes(), "nothing was left to clear: this tests nothing"
    last = pair.say("kept")
    assert pair.round(pair.wire()).state.ready
    raw = pair.replica.path.read_bytes()
    assert secret.encode() not in raw and b"ZQX" not in raw
    copy = sqlite3.connect(pair.replica.path)
    assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert copy.execute("PRAGMA freelist_count").fetchone()[0] == free, "the free pages are free still"
    assert "kept" in copy.execute("SELECT payload FROM events WHERE seq=?", (last,)).fetchone()[0]
    copy.close()
    assert secret.encode() in pair.db.read_bytes(), "the session's own file is not touched"


def test_a_list_of_free_pages_that_makes_no_sense_ends_the_round(tmp_path):
    path = tmp_path / "x.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE t (a)")
    db.executemany("INSERT INTO t VALUES (?)", (("y" * 9000,) for _ in range(20)))
    db.commit()
    db.execute("DELETE FROM t")
    db.commit()
    db.close()
    whole = path.read_bytes()
    assert replica.clear_free_pages(path) > 10
    for at, value in ((32, 10 ** 6), ):
        path.write_bytes(whole[:at] + value.to_bytes(4, "big") + whole[at + 4:])
        with pytest.raises(ReplicaError):
            replica.clear_free_pages(path)


def test_a_copy_is_as_new_as_it_says_itself_and_not_as_an_older_record_says(tmp_path):
    """R10H-8. Killed between the copy's rename and its record, a standby went by the older record, and took from a
    host put back from a backup a snapshot older than the copy it held."""
    pair = Pair(tmp_path)
    for _ in range(5):
        pair.say()
    assert pair.round(pair.wire()).state.ready
    record = pair.replica.directory / "replica.json"
    older, backup = record.read_bytes(), sqlite3.connect(tmp_path / "backup.db")
    for _ in range(3):
        last = pair.say()
    pair.store._db.backup(backup)
    backup.close()
    for _ in range(3):
        last = pair.say()
    assert pair.round(pair.wire()).state.seq == last
    whole = pair.replica.path.read_bytes()
    record.write_bytes(older)                               # the kill came here
    assert pair.replica.state().seq == last
    restored = replica.Host(tmp_path / "restored", tmp_path / "backup.db", pair.files, "s_1")
    with pytest.raises(ReplicaError) as refusal:
        pair.round(Wire(restored.take(pair.host_key[0], pair.standby_key[1])))
    assert refusal.value.code == "behind" and pair.replica.path.read_bytes() == whole
