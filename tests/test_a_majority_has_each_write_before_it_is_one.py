"""The ordered record of a store's writes (`server/ordered.py`, H6.5): each commit is settled by a majority of three
machines before it is one, and the three files are then the same.

A `Store` for each machine, on real files. IN ONE PROCESS here, each with its own threads; in three that are killed in
test_three_stores_keep_one_history.py. No hub stands in front of any of it, and what a hub would answer is not tested:
section 13 of the design says what has to be met first. Nothing in collab gives a store such a record."""
from __future__ import annotations

import contextlib
import itertools
import json
import shutil
import sqlite3
import threading
import time

import pytest

from collab.protocol import Envelope
from collab.server import authority, ordered
from collab.server.ordered import NotKnown, Paused, Record, TooLarge
from collab.server.quorum import Refused, Voter
from collab.server.store import Store

WHO = ("a", "b", "c")

#: How long a leader is believed here without a sign of life. The product's own is 4 s (`ordered.PATIENCE`).
PATIENCE = 0.6


def rows(path):
    """Everything in the file, types and rowids too."""
    with contextlib.closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
        out = {}
        for name, (columns, key) in ordered.shape(db).items():
            what = ", ".join([*([] if key else ["rowid"]), *(f"typeof({ordered._q(c)}), hex(CAST({ordered._q(c)} AS BLOB))" for c in columns)])
            out[name] = sorted(db.execute(f"SELECT {what} FROM {ordered._q(name)}").fetchall())
        out["sequence"] = sorted(db.execute("SELECT name, seq FROM sqlite_sequence").fetchall())
        out["applied"] = db.execute("SELECT n FROM record_applied").fetchall()
        out["held"] = db.execute("SELECT state, reason FROM authority").fetchall()
        return out


class Three:
    """Three machines in this process, and the lines between them."""

    def __init__(self, folder, wait=6.0, voter=Voter, patience=PATIENCE):
        # SIX SECONDS FOR A WRITE THAT HAS TO SUCCEED: beside other programs one sync took 2.7, and one second failed.
        self.folder, self.wait, self.voter, self.patience = folder, wait, voter, patience
        self.cut: set[str] = set()                      # machines that nobody reaches
        self.deaf: set[str] = set()                     # that others hear, and that hear no answer
        first = Store(folder / "first.db")
        first.add_participant("alice", "h" * 40, is_host=True, meta={})
        self.ann = first.add_participant("ann", "a" * 40, meta={}).id
        first.add_room("general", "alice")
        first.close()
        ordered.for_voters(folder / "first.db")
        self.records, self.stores = {}, {}
        for me in WHO:
            shutil.copy(folder / "first.db", self.file(me))
            Voter.enrol(folder / f"{me}-votes.db", me, WHO).close()
        for me in WHO:
            self.start(me)
        self.all_heard()

    def all_heard(self):
        """Until each has heard every other. One that is cut off before counts for nothing for as long as it is, and then no
        wait for a majority is long enough: a test here failed so, by chance and not for want of seconds (fourth read)."""
        until = time.monotonic() + 30
        while any(r.voter.unheard for r in self.records.values()):
            assert time.monotonic() < until, {me: r.voter.unheard for me, r in self.records.items()}
            time.sleep(0.02)

    def file(self, me):
        return self.folder / f"{me}.db"

    def start(self, me, vouched=False):
        def send(machine, message):
            if me in self.cut or machine in self.cut or machine not in self.records:
                return None
            answer = self.records[machine].receive(json.loads(json.dumps(message)))
            return None if me in self.cut | self.deaf or machine in self.cut else json.loads(json.dumps(answer))
        self.records[me] = Record(self.folder / f"{me}-votes.db", me, send, wait=self.wait, voter=self.voter, beat=0.1, patience=self.patience,
                                  vouched=vouched)
        self.stores[me] = Store(self.file(me), record=self.records[me])

    def lead(self, me):
        until = time.monotonic() + 15                   # the others may hear the last leader for a moment yet
        while time.monotonic() < until:
            if self.records[me].stand() and self.records[me].ready(5):
                return self.stores[me]
            time.sleep(0.05)
        raise AssertionError(f"{me} does not lead: {self.records[me].why}")

    def level(self, *who):
        """Wait until these machines' files have all that is settled, and each has heard every other if nobody is cut off."""
        if not self.cut | self.deaf and len(self.records) == len(WHO):
            self.all_heard()
        until = time.monotonic() + 10
        while time.monotonic() < until:
            if len({self.records[m].applied for m in who or WHO}) == 1 and not any(self.records[m]._waiting for m in who or WHO):
                break
            time.sleep(0.02)
        said = [rows(self.file(m)) for m in who or WHO]
        return all(one == said[0] for one in said), said[0]

    def close(self):
        for me in WHO:
            self.records[me].close()
            with contextlib.suppress(sqlite3.Error):
                self.stores[me].close()


@pytest.fixture()
def three(tmp_path):
    made = []

    def make(**more):
        made.append(Three(tmp_path, **more))
        return made[-1]
    yield make
    for one in made:
        one.close()


def say(store, text, sender="ann", sender_id="p_ann"):
    return store.append(Envelope(kind="chat", sender=sender, sender_id=sender_id, room="general", text=text)).seq


# --- the same three files ------------------------------------------------------------------------

def test_what_one_store_writes_is_in_all_three_files(three):
    """By the store's own methods, those that replace a row, ignore one, count one up and take one away among them."""
    t = three()
    a = t.lead("a")
    say(a, "one")
    a.upsert_task("T_1", title="with a NUL: ab\0cd, and ñ, \U0001f600, '' and \"", state="TASK_STATE_SUBMITTED", owner=None, room="general", created_by="ann")
    a.upsert_task("T_1", title="again", state="TASK_STATE_WORKING", owner="ann", room="general", created_by="ann", detail="NUL \0 here")
    a.set_policy("shared")
    a.add_room("side", "ann", private=True, creator_id=t.ann)
    a.add_room_member("side", t.ann, added_by="alice")
    a.remove_room_member("side", t.ann)
    a.put_capabilities(t.ann, {"clis": ["x"]})
    a.put_capabilities(t.ann, {"clis": ["y"]})
    a.rename(t.ann, "anna")
    a.replace_invite("i" * 40, ttl_seconds=60, max_uses=3)
    a.consume_invite("i" * 40)
    same, held = t.level()
    assert same and held["applied"][0][0] >= 8 and held["held"] == [("standby", "voters")]
    assert t.stores["b"].private_rooms().keys() == {"side"} and t.stores["b"].participant_by_id(t.ann).name == "anna"


def test_every_kind_of_value_comes_back_as_it_was(tmp_path):
    """A text with a NUL was cut there by SQLite's own `quote()`: one machine had the whole of it and two its beginning.
    Not -0.0, which SQLite keeps as 0.0."""
    values = [None, 0, -1, 2**63 - 1, -2**63, 0.1, 1e-320, 1.7976931348623157e308, float("inf"), float("-inf"), 1735083485.8261743, "", "x", "ab\0cd", "\0",
              "it's «so» \U0001f600\n", b"", b"\x00\xff'", "1", "9.0", "NULL"]
    here, there = sqlite3.connect(":memory:"), sqlite3.connect(":memory:")
    for db in (here, there):
        db.execute("CREATE TABLE t (a, b)")
        db.execute("CREATE TABLE k (a, b, c, PRIMARY KEY (a, b)) WITHOUT ROWID")
        db.commit()
    tables = ordered.watch(here)
    here.executemany("INSERT INTO t VALUES (?, ?)", [(v, i) for i, v in enumerate(values)])
    here.executemany("INSERT INTO k VALUES (?, ?, ?)", [("key\0" + str(i), i, v) for i, v in enumerate(values)])
    here.execute("UPDATE k SET a = a || '!', c = NULL WHERE b < 3")
    here.execute("DELETE FROM t WHERE b = 1")
    here.execute("UPDATE t SET rowid = 900 WHERE b = 2")
    taken = json.loads(json.dumps(ordered.take(here)))
    ordered.put(there, tables, taken)
    for tab in ("t", "k"):
        ask = f"SELECT typeof(a), hex(CAST(a AS BLOB)), a, b{', typeof(c), c' if tab == 'k' else ', rowid'} FROM {tab} ORDER BY b"
        assert repr(here.execute(ask).fetchall()) == repr(there.execute(ask).fetchall())
    assert ordered.take(here) == [], "taken once"


def _numbers():
    """Three that SQLite 3.45's `quote()` gave back as their neighbour, and many more of each size."""
    import random
    import struct
    dice = random.Random(7)
    yield from (6.9235657924735905e-16, 7.2563322401847905e-162, -5.6806669472400404e-208)
    for _ in range(3000):
        yield dice.uniform(1.6e9, 1.9e9)
        yield round(dice.uniform(-1e6, 1e6), dice.randint(0, 8))
        if (any_bits := struct.unpack("d", struct.pack("Q", dice.getrandbits(64)))[0]) == any_bits:
            yield any_bits


def test_a_number_is_written_alike_by_every_sqlite_and_comes_back_to_its_last_bit():
    """An entry that a machine with SQLite 3.45 wrote of an infinite number was «not a value» to all, itself included. And 10 of 300,000 finite ones came
    back as their neighbour."""
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE t (a)")
    ordered.watch(db)
    numbers = [*_numbers(), float("inf"), float("-inf")]
    db.executemany("INSERT INTO t VALUES (?)", [(n,) for n in numbers])
    carried = [row[4][0] for row in ordered.take(db)]
    assert carried == [f"r{n!r}" for n in numbers]
    assert [ordered._value(one) for one in carried] == numbers


@pytest.mark.parametrize("spelt, means", [("inf", "inf"), ("Inf", "inf"), ("9.0e+999", "inf"), ("-inf", "-inf"), ("-Inf", "-inf"), ("-9.0e+999", "-inf"),
                                          ("1.73508348582617425e+09", "1735083485.8261743"), ("1735083485.8261743", "1735083485.8261743")])
def test_each_spelling_of_a_number_is_read_whatever_sqlite_is_here(spelt, means):
    """Ours, that of SQLite 3.45, and that of 3.54."""
    assert repr(ordered._value("r" + spelt)) == means


@pytest.mark.parametrize("spelt", ["nan", "NaN", "-nan", "infinity", "INF", "+inf", "inf ", "1e", "0x10", "1_0", ""])
def test_what_is_no_number_is_refused(spelt):
    with pytest.raises(ValueError, match="not a value"):
        ordered._value("r" + spelt)


def test_not_a_number_is_nothing_to_sqlite_and_travels_so():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE t (a)")
    ordered.watch(db)
    db.execute("INSERT INTO t VALUES (?)", (float("nan"),))
    assert [row[4] for row in ordered.take(db)] == [["n"]]


@pytest.mark.parametrize("rows, code", [
    ([["I", "nosuch", None, ["i1"], ["n"]]], "other_schema"), ([["I", "t", None, ["i1"], ["n"]]], "bad_entry"),
    ([["I", "t", None, ["i1"], ["n", "x1); DROP TABLE t; --"]]], "bad_entry"), ([["I", "t", None, ["t31"], ["n", "tZZ"]]], "bad_entry"),
    ([["D", "t", None, None, None]], "bad_entry"), ([["X", "t", ["i1"], None, None]], "bad_entry"), ("DROP TABLE t", "bad_entry"), ([[1]], "bad_entry"),
    ([["I", "t", None, ["i1"], ["n", "t" + "ff"]]], "bad_entry"), ([["I", ["t"], None, ["i1"], ["n", "n"]]], "bad_entry")])
def test_an_entry_that_is_none_is_refused_and_nothing_of_it_is_run(rows, code):
    """It comes from another machine. A name is one of this file's own or none, and a value is bound and never read as SQL."""
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE t (a, b)")
    with pytest.raises(Refused) as no:
        ordered.put(db, ordered.shape(db), rows)
    assert no.value.code == code
    assert db.execute("SELECT count(*) FROM t").fetchone() == (0,)


# --- a majority, and none ------------------------------------------------------------------------------

def test_a_write_is_one_only_when_a_second_machine_has_it(three):
    """The answer follows the commit, so what is asked is this: at the moment `append` returns, the entry is on two disks."""
    t = three()
    a = t.lead("a")
    t.cut.add("c")
    n = say(a, "with one of two")
    held = [m for m in ("a", "b") if t.records[m]._ask(lambda m=m: t.records[m].voter.last()[1]) == t.records["a"].applied]
    assert n and held == ["a", "b"]
    t.cut.clear()
    assert t.level()[0]


def test_without_a_majority_nothing_is_stored_and_a_pause_is_said_at_once(three):
    t = three(wait=0.5)
    a = t.lead("a")
    say(a, "before")
    before = a.max_seq()
    t.cut |= {"b", "c"}
    with pytest.raises(NotKnown):
        say(a, "nobody else has this")
    assert a.max_seq() == before, "what is not settled is seen by nobody, this machine's own readers included"
    began = time.monotonic()
    for _ in range(5):
        with pytest.raises(NotKnown):
            say(a, "refused")
    assert time.monotonic() - began < 0.4, "one wait for one loss"
    with pytest.raises(Paused):
        say(t.stores["b"], "b does not lead")
    # AND ENDS BY ITSELF: the entry was on this machine's record all the time.
    t.cut.clear()
    assert t.records["a"].ready(10)
    assert a.max_seq() == before + 1 and [e.text for e in a.history(limit=5)][-1] == "nobody else has this"
    say(a, "after")
    assert t.level()[0]


def test_a_private_room_that_comes_in_late_is_private_at_once(three):
    """Who may read a room is kept between reads. The room was made, not settled, and rolled back; a read in the pause kept
    «no such private room»; it came in by the record, and everybody could read it until the next room was made."""
    t = three(wait=0.3)
    a = t.lead("a")
    t.cut |= {"b", "c"}
    with pytest.raises(NotKnown):
        a.add_room("secret", "ann", private=True, creator_id=t.ann)
    assert a.may_read_room("secret", "p_somebody"), "there is no such room yet"
    t.cut.clear()
    assert t.records["a"].ready(10)
    assert not a.may_read_room("secret", "p_somebody")
    assert t.level()[0] and not t.stores["c"].may_read_room("secret", "p_somebody")


def test_a_leader_that_was_replaced_does_not_take_the_next_ones_entry_for_its_own(three):
    """Both are number n, and only the term tells them apart. By the number alone it answered «stored» for a write that no
    machine has, and its file had a history of its own."""
    t = three(wait=30.0)
    a = t.lead("a")
    say(a, "both have this")
    assert t.level()[0]
    t.cut.add("a")
    said = []

    def write():
        try:
            said.append(say(a, "a's own"))
        except (NotKnown, Paused) as exc:
            said.append(type(exc))
    writer = threading.Thread(target=write)
    writer.start()
    until = time.monotonic() + 5
    while t.records["a"]._waiting is None and time.monotonic() < until:
        time.sleep(0.01)
    b = t.lead("b")
    say(b, "b's first")
    say(b, "b's second")
    t.cut.clear()
    say(b, "b's third")
    writer.join(10)
    assert said == [NotKnown], said
    same, _ = t.level()
    assert same and "a's own" not in [e.text for e in t.stores["a"].history(limit=20)]
    with pytest.raises(Paused):
        say(a, "it leads no more")


def test_a_settled_write_that_this_file_has_no_room_for_is_not_stepped_over(three, monkeypatch):
    """The voter's file took it and the session's could not: a full disk. Its caller rolled back and went on, and the next
    write was made on a file without it, and the number stepped over it."""
    t = three()
    a = t.lead("a")
    real, full = ordered._close, [True]

    def close(db, n):
        if full[0] and threading.current_thread() is threading.main_thread():
            raise sqlite3.OperationalError("database or disk is full")
        return real(db, n)
    monkeypatch.setattr(ordered, "_close", close)
    with pytest.raises(NotKnown):
        say(a, "settled, and not here")
    full[0] = False
    assert t.records["a"].ready(10)
    say(a, "the next")
    assert [e.text for e in a.history(limit=2)] == ["settled, and not here", "the next"]
    assert t.level()[0]


def test_what_is_settled_and_not_in_the_file_comes_in_at_the_next_start(three, tmp_path):
    """A death between the voter's file and the session's."""
    t = three()
    a = t.lead("a")
    old = tmp_path / "a-before.db"
    with contextlib.closing(sqlite3.connect(t.file("a"))) as db, contextlib.closing(sqlite3.connect(old)) as copy:
        db.backup(copy)
    for n in range(4):
        say(a, f"m{n}")
    assert t.level()[0]
    t.records["a"].close()
    a.close()
    for f in tmp_path.glob("a.db*"):
        f.unlink()
    shutil.copy(old, t.file("a"))
    time.sleep(0.2)
    t.start("a")
    until = time.monotonic() + 10
    while t.records["a"].applied < t.records["b"].applied and time.monotonic() < until:
        time.sleep(0.02)
    assert t.level()[0]


@pytest.mark.parametrize("when", ["while it waits", "between settled and noted", "after a failed commit"])
def test_a_record_closed_under_a_write_does_not_say_that_it_is_nowhere(three, monkeypatch, when):
    """A shutdown with a write in flight. It is on this machine's record, or in its file already, and was told in the words
    for one that was never begun: whoever believes that sends it again, and then it is there twice."""
    t = three(wait=5.0)
    a = t.lead("a")
    record, before = t.records["a"], a.max_seq()
    if when == "while it waits":
        t.cut |= {"b", "c"}
        threading.Timer(0.3, record.close).start()
        with pytest.raises(NotKnown):
            say(a, "in flight")
        return
    real = getattr(Record, name := "done" if when == "between settled and noted" else "let_go")

    def closed(self, *n):
        self.close()
        return real(self, *n)
    monkeypatch.setattr(Record, name, closed)
    if name == "done":
        assert say(a, "stored") == before + 1, "it is in the file and on two disks"
        return
    monkeypatch.setattr(ordered, "_close", lambda db, n: (_ for _ in ()).throw(sqlite3.OperationalError("database or disk is full")))
    with pytest.raises(NotKnown):
        say(a, "settled")


def test_votes_that_cannot_be_read_do_not_become_the_answer_and_stop_the_next_write(three, monkeypatch):
    """The entry was written and then something failed: neither «nowhere» nor a raw error, and not «wait» for ever."""
    t = three()
    a = t.lead("a")
    real, broken = Record._look, []

    def look(self):
        if self is t.records["a"] and broken and self._waiting is not None:
            raise sqlite3.OperationalError("disk I/O error")
        return real(self)
    monkeypatch.setattr(Record, "_look", look)
    broken.append(True)
    with pytest.raises(NotKnown):
        say(a, "x")
    with pytest.raises((NotKnown, Paused), match="votes cannot be read|not known"):
        say(a, "y")


def test_an_interrupted_writer_does_not_stop_the_next(three, monkeypatch):
    t = three()
    a = t.lead("a")
    real, once = threading.Event.wait, []

    def wait(self, timeout=None):
        if not once and threading.current_thread() is threading.main_thread() and t.records["a"]._waiting is not None \
                and self is t.records["a"]._waiting.known:
            once.append(True)
            raise KeyboardInterrupt
        return real(self, timeout)
    monkeypatch.setattr(threading.Event, "wait", wait)
    with pytest.raises(KeyboardInterrupt):
        say(a, "interrupted")
    assert t.records["a"].ready(10)
    say(a, "the next")
    assert t.level()[0]


@pytest.mark.parametrize("where", ["as it is being written", "as it is noted", "after its commit"])
def test_an_interrupt_anywhere_in_a_write_leaves_the_next_one_free(three, monkeypatch, where):
    """Only the wait for the others was guarded. Interrupted while the entry was being synced, the record went on as if
    somebody still waited: every later write was «not known» until a restart, and `ready` said yes (second read, S1)."""
    t = three()
    a = t.lead("a")
    record, once = t.records["a"], []

    def interrupts(real):
        def does(*args):
            if not once and threading.current_thread() is threading.main_thread():
                once.append(True)
                found = real(*args) if where != "as it is being written" else None
                if where == "as it is being written":       # asked for, and its asker gone before the answer
                    record._asked.put((args[0], ordered.Future()))
                raise KeyboardInterrupt
            return real(*args)
        return does
    if where == "as it is being written":
        monkeypatch.setattr(record, "_ask", interrupts(record._ask))
    elif where == "as it is noted":
        monkeypatch.setattr(ordered, "_close", interrupts(ordered._close))
    else:
        monkeypatch.setattr(record, "done", interrupts(lambda n: None))
    with pytest.raises(KeyboardInterrupt):
        say(a, "interrupted")
    assert once and record.ready(10), record.why
    say(a, "the next")
    assert t.level()[0]
    assert [e.text for e in a.history(limit=5)] == ["interrupted", "the next"], "it was on the record, and is there once"


def test_a_sync_that_fails_is_not_known_and_never_nowhere(three, monkeypatch):
    """What was written before the sync that failed is in the file's log, and the next process that opens it may find it
    there. Told «nowhere», its writer sends it again, and it is there twice (second read, M1)."""
    t = three()
    a = t.lead("a")
    voter, real = t.records["a"].voter, Voter._disk
    failed = []

    @contextlib.contextmanager
    def disk(self):
        with real(self):
            yield
            if self is voter and not failed and self.last()[1] > t.records["a"].applied:
                failed.append(True)
                raise sqlite3.OperationalError("disk I/O error")        # where COMMIT would raise it
    monkeypatch.setattr(Voter, "_disk", disk)
    with pytest.raises(NotKnown, match="for sure"):
        say(a, "x")
    assert failed and t.records["a"].ready(5)
    say(a, "y")
    assert t.level()[0]


def test_a_record_that_cannot_even_be_read_after_the_failure_is_not_known(three, monkeypatch):
    """The look that decides what to say reads the same broken file, and its raw error went to the writer (third read)."""
    t = three()
    a = t.lead("a")
    voter, real_write, real_last, broken = t.records["a"].voter, Voter.write, Voter.last, []

    def fails(self, *args):
        if self is voter and (broken or args):
            broken.append(True)
            raise sqlite3.OperationalError("disk I/O error")
        return (real_write if args else real_last)(self, *args)
    monkeypatch.setattr(Voter, "write", fails)
    monkeypatch.setattr(Voter, "last", fails)
    with pytest.raises(NotKnown, match="cannot be read"):
        say(a, "x")


@pytest.mark.parametrize("body", [{"form": 2, "changes": []}, {"form": 2, "rows": [], "schema": ""}, {"rows": [], "schema": ""}, {"what": 1}, {"form": 2},
                                  {"form": 2, "members": ["a", "b"]}, {"form": 1, "rows": None}])
def test_an_entry_of_a_form_that_is_not_known_is_not_taken_for_an_empty_one(three, body):
    """It changed nothing, and the number moved on: the files were not the same, and nobody was told (second read, S5)."""
    t = three()
    a = t.lead("a")
    say(a, "before")
    assert t.level()[0]
    t.records["a"]._ask(lambda: t.records["a"].voter.write(body))
    until = time.monotonic() + 10
    while not all(t.records[m].shut for m in WHO) and time.monotonic() < until:
        time.sleep(0.02)
    assert all("form" in t.records[m].shut for m in WHO), "and each says why it takes nothing more"


def test_a_newer_version_leaves_a_voters_file_as_it_is(three, monkeypatch):
    """It changed the tables as it opened the file, and refused it then; and from then on so did the version before it
    (second read, S6)."""
    t = three()
    a = t.lead("a")
    say(a, "before")
    assert t.level()[0]
    t.records["c"].close()
    t.stores["c"].close()
    held, real = rows(t.file("c")), Store._migrate

    def migrate(self):
        real(self)
        self._db.execute("ALTER TABLE rooms ADD COLUMN of_a_later_version TEXT")
    with monkeypatch.context() as newer:
        newer.setattr(Store, "_migrate", migrate)
        with pytest.raises(Refused) as no:
            t.start("c")
        assert no.value.code == "other_schema"
        with pytest.raises(Refused) as no:
            t.records["c"].stand()
        assert no.value.code == "shut", "elected, it would take no write (S8)"
        t.records["c"].close()
    assert rows(t.file("c")) == held
    t.start("c")
    say(a, "and the version before goes on")
    assert t.level()[0]


@pytest.mark.parametrize("asks", [True, False], ids=["it asks again", "it never does"])
def test_a_machine_known_by_an_earlier_opening_is_counted_again_and_burns_no_core(three, monkeypatch, asks):
    """The leader sent the same entry again the moment its answer was not counted: 7,798 messages in five seconds, and half a
    core on each of the two (fourth read). It asks again and is counted; and were it never to ask, there are pauses:
    3 messages in three seconds and 0.03 s of processor time for both together, where it was 4,439 messages."""
    t = three(wait=1.0)
    a = t.lead("a")
    say(a, "before")
    assert t.level()[0]
    if not asks:
        monkeypatch.setattr(ordered.Voter, "asks_again", property(lambda self: set(), lambda self, value: None), raising=False)
    came, real = [], t.records["c"].receive
    monkeypatch.setattr(t.records["c"], "receive", lambda m: (came.append(m["do"]), real(m))[1])
    t.cut.add("b")
    t.records["a"]._ask(lambda: t.records["a"].voter.told("c", "an earlier opening"))
    if asks:
        say(a, "stored by the two")
        return
    with pytest.raises((NotKnown, Paused)):
        say(a, "not counted")
    came.clear()
    began, used = time.monotonic(), time.process_time()
    time.sleep(3)
    print(f"\n{len(came)} messages in {time.monotonic() - began:.1f} s, {time.process_time() - used:.2f} s of processor time")
    assert len(came) < 40 and time.process_time() - used < 1.0


def test_where_no_machine_has_what_two_have_heard_of_each_says_what_it_waits_for(three, tmp_path, monkeypatch):
    """Fourth read, shown by it with these stores. a leads and writes with nobody in reach; c is started again and hears how
    far a goes, and not the entry; a is put back from a copy. Nobody can lead, nothing that was stored is gone, and b said
    only that it does not lead."""
    t = three(wait=0.5)
    a = t.lead("a")
    say(a, "stored")
    assert t.level()[0]
    names = {me: [f"{me}{which}.db{end}" for which in ("", "-votes") for end in ("", "-wal", "-shm")] for me in "ac"}

    def stop(me):
        t.records[me].close()
        t.stores[me].close()
    stop("a")
    (copy := tmp_path / "copy").mkdir()
    for name in names["a"]:
        if (tmp_path / name).exists():
            shutil.copy(tmp_path / name, copy)
    t.start("a")
    a = t.lead("a")
    assert t.level()[0]
    t.cut |= {"b", "c"}
    with pytest.raises((NotKnown, Paused)):
        say(a, "nobody has it")
    stop("c")
    monkeypatch.setattr(ordered.Record, "_some", lambda self, *_: [])       # its line breaks before the entry comes
    t.cut.clear()
    t.start("c")
    t.all_heard()
    assert t.records["c"]._ask(lambda: t.records["c"].voter.floor > t.records["c"].voter.last())
    stop("a")
    monkeypatch.undo()
    for name in names["a"]:
        (tmp_path / name).unlink(missing_ok=True)
        if (copy / name).exists():
            shutil.copy(copy / name, tmp_path)
    t.start("a")
    t.all_heard()
    time.sleep(2 * PATIENCE)
    for me in WHO:
        assert not t.records[me].stand()
    time.sleep(0.3)
    for me in WHO:
        assert "nothing ends this yet" in t.records[me].why, (me, t.records[me].why)
    assert "a and c had or heard of" in t.records["b"].why
    assert all([e.text for e in t.stores[me].history(limit=9)] == ["stored"] for me in WHO)


def test_a_leader_that_hears_no_majority_says_so_before_anybody_writes(three):
    """It found out at its next write, and called itself ready until then. Heard again, it goes on by itself, in its own term."""
    t = three()
    a = t.lead("a")
    say(a, "before")
    term = t.records["a"]._ask(lambda: t.records["a"].voter.term)
    t.cut |= {"b", "c"}
    until = time.monotonic() + 10
    while not t.records["a"].why and time.monotonic() < until:
        time.sleep(0.02)
    with pytest.raises(Paused, match="has not heard a majority"):
        say(a, "nowhere, and at once")
    t.cut.clear()
    assert t.records["a"].ready(10) and say(a, "after")
    assert t.records["a"]._ask(lambda: t.records["a"].voter.term) == term and t.level()[0]


def test_a_leader_whose_words_arrive_and_whose_answers_do_not_keeps_nobody_waiting(three):
    """A line that is cut one way. The two others hear the leader, so neither would let the other lead; and it hears nobody,
    so it settles nothing. It tells them so, and they go on without it. THREE SECONDS of belief: with less, the pause between
    the leader's tries was longer than that, and this passed without the rule."""
    t = three(patience=3.0)
    a = t.lead("a")
    say(a, "before")
    assert t.level()[0]
    t.deaf.add("a")
    say(t.lead("b"), "without a")
    t.deaf.clear()
    assert t.level()[0] and t.records["a"].why == "this machine does not lead"


def test_whoever_stands_all_the_time_ends_no_healthy_leaders_term(three):
    """Twenty times in two seconds, one of them a machine that lacks what the others have."""
    t = three()
    a = t.lead("a")
    t.cut.add("c")
    say(a, "c does not have this")
    t.cut.clear()
    term = t.records["a"]._ask(lambda: t.records["a"].voter.term)
    for n in range(20):
        assert not t.records["b"].stand() and not t.records["c"].stand()
        say(a, f"m{n}")
    assert t.records["a"].stand() and t.records["a"]._ask(lambda: t.records["a"].voter.term) == term
    assert t.level()[0]


def test_a_machine_put_back_from_a_copy_says_so_and_comes_back(three, tmp_path, caplog):
    """Its votes and its session both, from before the last writes."""
    t = three()
    a = t.lead("a")
    say(a, "in the copy")
    assert t.level()[0]
    for again in (False, True):
        t.records["c"].close()
        t.stores["c"].close()
        for file in ("c.db", "c-votes.db"):
            for left in tmp_path.glob(file + "-*"):
                left.unlink()
            shutil.copy(*((tmp_path / f"copy-{file}", tmp_path / file) if again else (tmp_path / file, tmp_path / f"copy-{file}")))
        t.start("c")
        for n in range(3):
            say(a, f"{again} {n}")
        assert t.level()[0]
    assert "OLDER than what it has told a" in caplog.text
    until = time.monotonic() + 10
    while t.records["c"].voter.unheard and time.monotonic() < until:
        time.sleep(0.02)
    t.cut.add("a")
    say(t.lead("b"), "by b and c")


def test_a_stored_write_outlives_a_leader_put_back_from_a_copy_though_nobody_heard_it_was_settled(three, tmp_path, monkeypatch):
    """Third read, run by it with these three stores: c had the entry on its disk and its line broke before it heard that this
    settled it. a, put back, heard b and c, voted for b, and the write that a had answered was in none of three equal files."""
    t = three(wait=3.0)
    a = t.lead("a")
    say(a, "in the copy")
    assert t.level()[0]

    def stop():
        t.records["a"].close()
        t.stores["a"].close()
    names = [f"a{which}.db{end}" for which in ("", "-votes") for end in ("", "-wal", "-shm")]
    stop()
    (copy := tmp_path / "copy").mkdir()
    for name in names:
        if (tmp_path / name).exists():
            shutil.copy(tmp_path / name, copy)
    t.start("a")
    a = t.lead("a")
    say(a, "after the copy")
    assert t.level()[0]
    t.cut.add("b")
    real, broken = t.records["c"].receive, []

    def receive(message):
        if broken:
            raise OSError("the line is gone")
        answer = real(message)
        if message["do"] == "take" and message["entries"] and answer["took"]:
            broken.append(True)
        return answer
    monkeypatch.setattr(t.records["c"], "receive", receive)
    say(a, "the stored one")
    stop()
    for name in names:
        (tmp_path / name).unlink(missing_ok=True)
        if (copy / name).exists():
            shutil.copy(copy / name, tmp_path)
    broken.clear()
    monkeypatch.setattr(t.records["c"], "receive", real)
    t.cut.clear()
    t.start("a")
    until = time.monotonic() + 10
    while t.records["a"].voter.unheard and time.monotonic() < until:
        time.sleep(0.02)
    time.sleep(PATIENCE)
    assert not any(t.records["b"].stand() for _ in range(5)) and "another had entries that it lacks" in t.records["a"].why
    say(t.lead("c"), "c goes on")
    assert t.level()[0] and "the stored one" in [e.text for e in t.stores["b"].history(limit=9)]


def test_the_pause_after_a_restart_beside_a_lost_machine_says_what_ends_it(three):
    """b is lost, and a is only started again. Neither can lead, and it says for whom it waits. A person's word ends it."""
    t = three()
    a = t.lead("a")
    say(a, "before")
    assert t.level()[0]
    for me in ("b", "a"):
        t.records[me].close()
        t.stores[me].close()
    del t.records["b"]
    t.start("a")
    time.sleep(1.0)
    assert not t.records["a"].stand() and not t.records["c"].stand()
    with pytest.raises(Paused, match="has not heard b since.*until a person says that nothing was put back"):
        say(t.stores["a"], "x")
    t.records["a"].close()
    t.stores["a"].close()
    t.start("a", vouched=True)
    say(t.lead("a"), "after")
    t.start("b")
    assert t.level()[0]


@pytest.mark.parametrize("days", [8, -8, 0.1])
def test_a_clock_that_jumps_as_the_leader_changes_makes_no_operation_twice(three, monkeypatch, days):
    """Who leads and what is settled reads no clock. How long an operation's id is kept does, the LEADER'S: a new one whose
    clock is days ahead retires it at once. Asked again it is then the first one's answer, or a refusal, and never a second."""
    from types import SimpleNamespace

    from collab.server import store as module
    shift = [0.0]
    monkeypatch.setattr(module, "time", SimpleNamespace(**{**{k: getattr(time, k) for k in ("monotonic", "sleep", "strftime", "gmtime")},
                                                           "time": lambda: time.time() + shift[0]}))

    def asks(store):
        env = Envelope(kind="op", sender="ann", sender_id="p_ann", room="general", text="run it")
        return store.append_operation(env, op={"op_id": "op_1", "kind": "launch.request"}, issuer_id="p_ann", digest="d",
                                      expires_at=time.time() + 600, check=lambda db: "", apply=lambda db: {"ran": 1})
    t = three()
    _, made = asks(t.lead("a"))
    assert made and t.level()[0]
    t.cut.add("a")
    shift[0] = days * 86400
    b = t.lead("b")
    for _ in range(2):
        try:
            assert asks(b)[1] is False, "the first one's answer"
        except module.OperationExpired:
            pass
        say(b, "and something else")
    t.cut.clear()
    assert t.level()[0]
    assert [e.text for e in b.history(limit=9)].count("run it") == 1


def test_a_machine_that_was_away_is_brought_up_a_little_at_a_time(three, monkeypatch):
    """All it had missed was read in one piece by the thread that every write needs, again after each silence: with ten
    thousand entries that thread was busy three quarters of the time."""
    monkeypatch.setattr(ordered, "SO_MANY", 5)
    monkeypatch.setattr(ordered, "AT_A_TIME", 4096)
    t, largest = three(), []
    a = t.lead("a")
    assert t.level()[0]
    real = Record.receive
    monkeypatch.setattr(Record, "receive", lambda self, m: (largest.append(len(m.get("entries") or ())), real(self, m))[1])
    t.cut.add("c")
    for n in range(23):
        say(a, f"m{n}")
    say(a, "x" * 6000)                                  # larger than goes at a time, so it goes alone
    t.cut.clear()
    assert t.level()[0] and 1 < max(largest) <= 5


# --- the file, and whoever else comes to it -----------------------------------------------------------------

def test_at_rest_every_other_writer_is_refused_and_no_reader_sees_it_open(three):
    """`collab url --rotate` opens a store of its own beside a running hub, and so does an older collab."""
    t = three()
    a = t.lead("a")
    with contextlib.closing(Store(t.file("a"))) as other:
        assert ordered.is_voters(other.authority())
        with pytest.raises(sqlite3.IntegrityError, match="not_authority"):
            say(other, "around it")
    with contextlib.closing(sqlite3.connect(t.file("a"))) as db:
        seen, done = set(), threading.Event()

        def look():
            with contextlib.closing(sqlite3.connect(t.file("a"))) as reader:
                while not done.is_set():
                    seen.add(authority.read(reader)["state"])
        watcher = threading.Thread(target=look)
        watcher.start()
        for n in range(20):
            say(a, str(n))
        done.set()
        watcher.join(5)
        assert seen == {"standby"} and db.execute("SELECT count(*) FROM events").fetchone()[0] == a.max_seq()


def test_a_copy_of_a_session_is_not_a_voters_file(tmp_path):
    """Both say `standby`. One function tells them apart, by the reason."""
    store = Store(tmp_path / "s.db")
    store._db.execute("UPDATE authority SET state='standby', reason=''")
    store._db.commit()
    assert not ordered.is_voters(store.authority())
    store.close()
    with pytest.raises(Refused) as no:
        ordered.for_voters(tmp_path / "s.db")
    assert no.value.code == "not_active"


def test_a_commit_around_the_record_closes_it(three):
    """`with db:` commits in C and not through `commit()`. Such a write is lost to nobody and comes one entry late, after it
    was visible here: so the next statement ends the record, loudly."""
    t = three()
    a = t.lead("a")
    a._db.execute("BEGIN IMMEDIATE")
    a._db.execute("INSERT INTO rooms (name, created_at, created_by) VALUES ('x', 0, 'y')")
    sqlite3.Connection.commit(a._db)
    with pytest.raises(Refused) as no:
        a.max_seq()
    assert no.value.code == "around_the_record"


def test_with_db_is_an_entry_like_any_other(three):
    t = three()
    a = t.lead("a")
    with a._lock, a._db:
        a._db.execute("INSERT INTO rooms (name, created_at, created_by) VALUES ('x', 0.5, 'y')")
    with pytest.raises(ZeroDivisionError), a._lock, a._db:
        a._db.execute("INSERT INTO rooms (name, created_at, created_by) VALUES ('z', 0.5, 'y')")
        1 / 0
    same, held = t.level()
    assert same and len(held["rooms"]) == 2


def test_a_transaction_that_changed_nothing_is_no_entry_and_leaves_the_file_shut(three):
    t = three()
    a = t.lead("a")
    n = t.records["a"].applied
    with a._lock:
        a._db.execute("BEGIN IMMEDIATE")
        a._db.execute("DELETE FROM rooms WHERE name = 'nosuch'")
        a._db.commit()
    assert t.records["a"].applied == n and ordered.is_voters(a.authority())
    say(a, "and it goes on")


@pytest.mark.parametrize("sql", ["CREATE TABLE x (a)", "ALTER TABLE rooms ADD COLUMN x", "DROP TABLE rooms", "COMMIT", "UPDATE authority SET state='active'"])
def test_what_an_entry_cannot_carry_is_refused(three, sql):
    t = three()
    a = t.lead("a")
    with pytest.raises(Refused) as no:
        a._db.execute(sql)
    assert no.value.code == "not_in_a_record"
    with pytest.raises(Refused):
        a._db.executescript(sql)


def test_a_write_that_is_too_large_is_refused_before_anything_is_written(three, monkeypatch):
    t = three()
    a = t.lead("a")
    monkeypatch.setattr(ordered, "MOST", 4096)
    n, before = t.records["a"].applied, a.max_seq()
    with pytest.raises(TooLarge):
        say(a, "x" * 7000)
    assert a.max_seq() == before and t.records["a"]._ask(lambda: t.records["a"].voter.last()[1]) == n
    say(a, "a small one")


def test_a_file_of_other_tables_is_not_written_by_the_record(three, tmp_path):
    """A new version changes the tables when it opens the file. Entries made before could then never come in."""
    t = three()
    t.lead("a")
    t.records["c"].close()
    t.stores["c"].close()
    time.sleep(0.2)
    with contextlib.closing(sqlite3.connect(t.file("c"))) as db:
        db.execute("ALTER TABLE rooms ADD COLUMN of_a_later_version TEXT")
        db.commit()
    with pytest.raises(Refused) as no:
        t.start("c")
    assert no.value.code == "other_schema"
    # AND NOTHING SPINS for the store it never got: the thread for late entries began before there was one.
    say(t.stores["a"], "heard by c's voter")
    used = time.process_time()
    time.sleep(1.0)
    assert time.process_time() - used < 0.4


def test_a_file_that_is_not_the_same_takes_nothing_more_and_goes_on_saying_why(three):
    """An entry changes a row that this file does not have. Gone on with, the update put the row in, and hid that the two
    were not the same; and the reason was written over by the next thing heard."""
    t = three()
    a = t.lead("a")
    say(a, "before")
    assert t.level()[0]
    with contextlib.closing(sqlite3.connect(t.file("c"))) as db:        # somebody with `sqlite3` and the fence taken down
        db.execute("DROP TRIGGER fence_delete_rooms")
        db.execute("DELETE FROM rooms")
        db.commit()
    with a._lock, a._db:
        a._db.execute("UPDATE rooms SET created_by = 'ann'")
    say(a, "after")
    until = time.monotonic() + 5
    while not t.records["c"].shut and time.monotonic() < until:
        time.sleep(0.02)
    assert "does not have" in t.records["c"].shut
    say(a, "and more")
    time.sleep(0.2)
    with pytest.raises(Paused, match="does not have"):
        say(t.stores["c"], "x")
    with pytest.raises(Refused) as no:
        t.records["c"].stand()
    assert no.value.code == "shut"
    assert t.level("a", "b")[0], "the other two go on, and its votes still count: the entries are on its disk"


# --- a session without voters ------------------------------------------------------------------------------------

def test_a_store_without_a_record_is_as_it_was(tmp_path):
    """The connection is SQLite's own, with nothing in it; the file has no table of this. The comparison with the version
    before, statement by statement, is in benchmarks/ordered_record.py."""
    store = Store(tmp_path / "s.db")
    say(store, "x")
    assert type(store._db) is sqlite3.Connection
    assert store._db.execute("SELECT count(*) FROM temp.sqlite_master").fetchone()[0] == 0
    names = {r[0] for r in store._db.execute("SELECT name FROM sqlite_master")}
    assert "record_applied" not in names and store.authority()["state"] == "active"
    store.close()


def test_the_store_lock_and_the_voters_thread_never_wait_for_each_other(three):
    """Four writers and four readers on the leader, a line that is cut and mended: all of them end. The voter's thread takes
    no lock of the store's, which a committer holds while it waits for that thread.

    THEY WRITE UNTIL ONE IS STORED AFTER EACH CUT, and only then comes the next. With fifteen tries each they were through at
    the first: one write without a majority in 0.3 s has every other refused at once until it is settled. The other cuts met
    no writer that waits, and on a slow machine, where that was the very first write, none was told «stored»: the one event
    there was that of a writer who had been told «not known», as it may be (2026-12-28)."""
    t = three(wait=0.3)
    a = t.lead("a")
    done, told, stored = threading.Event(), [], []

    def writes(k):
        for n in itertools.count():
            if done.is_set():
                return
            with contextlib.suppress(NotKnown, Paused):
                told.append(say(a, f"{k}-{n}"))
            time.sleep(0.02)

    def reads():
        while not done.is_set():
            a.max_seq(), a.private_rooms(), a.tasks()
    readers = [threading.Thread(target=reads, daemon=True) for _ in range(4)]
    writers = [threading.Thread(target=writes, args=(k,), daemon=True) for k in range(4)]
    for one in readers + writers:
        one.start()
    for _ in range(3):
        time.sleep(0.2)
        t.cut |= {"b", "c"}
        time.sleep(0.5)
        t.cut.clear()
        t.records["a"].wait, before, until = 6.0, len(told), time.monotonic() + 60      # one that has to succeed, as in `Three`
        while len(told) == before and time.monotonic() < until:
            time.sleep(0.02)
        stored.append(len(told) - before)
        t.records["a"].wait = 0.3
        if not stored[-1]:
            break
    done.set()
    until = time.monotonic() + 60                       # for all of them: eight that wait for each other took 60 s each
    for one in readers + writers:
        one.join(max(0, until - time.monotonic()))
    assert not any(one.is_alive() for one in readers + writers)
    assert t.records["a"].ready(10) and t.level()[0]
    assert all(stored), f"after a cut nothing was stored in 60 s: {stored}; {t.records['a'].why}"
    assert set(told) <= {e.seq for e in a.history(limit=10_000)} and len(told) == len(set(told))


# --- the tests above, with one rule taken out ------------------------------------------------------------------------

def _by_its_number_alone(monkeypatch):
    """The committer waits until so many entries are settled, and asks nothing else."""
    real = Record._look

    def look(self):
        mine = self._waiting
        if mine is None or mine.known.is_set():
            return real(self)
        if self.voter.settled >= mine.n:
            mine.settled = True
            mine.known.set()
        self._waiting = None
        real(self)
        self._waiting = mine
    monkeypatch.setattr(Record, "_look", look)


def _by_quote(monkeypatch):
    real = ordered._carried
    monkeypatch.setattr(ordered, "_carried", lambda v: f"CASE typeof({v}) WHEN 'text' THEN 't' || hex(CAST(substr({v}, 1, length({v})) AS BLOB)) ELSE {real(v)} END")


def _caches_kept(monkeypatch):
    monkeypatch.setattr(Store, "forget_what_was_read", lambda self: None)


@pytest.mark.parametrize("without, scenario, seen", [
    (_by_its_number_alone, test_a_leader_that_was_replaced_does_not_take_the_next_ones_entry_for_its_own, r"assert \[\d+\] == \[<class"),
    (_caches_kept, test_a_private_room_that_comes_in_late_is_private_at_once, r"assert not True")], ids=["the term", "the caches"])
def test_with_a_rule_taken_out_the_test_of_it_fails(three, monkeypatch, without, scenario, seen):
    """Or it shows nothing; and FOR THIS REASON, not because a slow machine had no leader in time: «stored» for a write that
    no machine has, and a private room that a stranger may read. These rules were not in the design as it was first written."""
    without(monkeypatch)
    with pytest.raises(AssertionError, match=seen):
        scenario(three)


def test_without_the_type_and_the_bytes_a_text_is_cut(monkeypatch):
    """What SQLite's own functions on a text make of one with a NUL, and what goes over instead."""
    def carried():
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE t (a)")
        ordered.watch(db)
        db.execute("INSERT INTO t VALUES (?)", ("ab\0cd",))
        [[_, _, _, _, [value]]] = ordered.take(db)
        return ordered._value(value)
    assert carried() == "ab\0cd"
    _by_quote(monkeypatch)
    assert carried() == "ab"


def test_gone_on_after_a_failed_commit_the_other_files_refuse_the_next_write(three, monkeypatch):
    """BOTH rules out, since each guards against it alone: the store that waits for what it owes, and the number that moves
    from n - 1 only. The next event then took the number of the one that was missing here, and REPLACED it on the machines
    that had it: three files the same, and a settled write gone. They refuse a row too many now, and stop."""
    t = three()
    a = t.lead("a")
    full = [True]

    def close(db, n):
        if full[0] and threading.current_thread() is threading.main_thread():
            raise sqlite3.OperationalError("database or disk is full")
        db.execute("UPDATE record_applied SET n=?", (n,))
        db.execute("UPDATE authority SET state='standby' WHERE reason='voters'")
    monkeypatch.setattr(ordered, "_close", close)
    monkeypatch.setattr(Record, "let_go", lambda self: self.done(self._waiting.n))
    with pytest.raises(NotKnown):
        say(a, "settled, and not here")
    full[0] = False
    say(a, "the next")
    until = time.monotonic() + 10
    while not (t.records["b"].shut and t.records["c"].shut) and time.monotonic() < until:
        time.sleep(0.02)
    assert "UNIQUE constraint" in t.records["b"].shut and "UNIQUE constraint" in t.records["c"].shut
    assert all("settled, and not here" in [e.text for e in t.stores[m].history(limit=9)] for m in "bc")
