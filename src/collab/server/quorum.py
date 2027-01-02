"""Who may write a session of several voting machines, by majority (H6.5). NOTHING IN COLLAB REACHES THIS.

AUTOMATIC PROMOTION IS NOT BUILT, and `promote` refuses (`quorum_unproven`): what it still takes is in
docs/proxy-hosting.md. The plan asks for evidence from several real machines and an independent reading besides. What has been shown is in
tests/test_two_machines_never_promote_themselves.py: the rules, on real files, in processes of one machine that are
killed at every step. Not: computers of their own, their disks and clocks, a tunnel, a power cut.

THE RULES ARE RAFT'S, written down and not invented here («do not invent a timeout-based election», 4.11):

* A TERM has one leader at most. A voter gives one vote a term, on its disk before it answers.
* It gives it only to one whose record goes at least as far as its own, so whoever wins has every settled entry.
* AN ENTRY IS SETTLED when a majority has it on disk AND it is of the leader's own term; the earlier ones are settled
  with it. By their number alone, one that a majority holds can still be replaced by a later leader. So a new leader
  begins with an empty entry of its own.
* A voter takes an entry only after the one before it, by number and term, and gives up what differs from the leader's
  there. Never one that is settled.
* THE VOTERS CHANGE by one machine at a time, and only once an entry of this term is settled: two changes under way
  could have two majorities that share nobody. A vote is NOT refused to one that is missing from the voter's own list:
  the voter may not have heard of the change yet, and with the leader lost then, two of three were there and nobody
  could be elected, for good. A machine that was taken out is kept out by its record, which lacks that very entry.
* ONE PROCESS HAS A VOTER'S FILE, for as long as it runs (`held_elsewhere`). Two of them led one term together, the
  term being in the file and who leads in memory, and an action was carried out by both.
* A FILE THAT IS GONE IS NOT BEGUN ANEW (`no_record`): it held the votes given, and an empty one gives them again. Only
  `Voter.enrol` makes one, for a machine that never voted.

NO CLOCK IS READ. When to stand is the caller's: standing at a wrong moment costs a term and breaks nothing.

TWO MACHINES HAVE NO MAJORITY WITHOUT EACH OTHER, so with one gone the other never leads. THREE ENROLLED IDS ARE NOT
SHOWN TO BE THREE COMPUTERS: whoever enrols them says so.

A REFUSED ENTRY IS NOT AN ENTRY THAT IS NOT THERE. One that reached a voter and no majority may be settled by the next
leader. Its writer can only be told that it is not known (`NOT_KNOWN`).

STANDING ENDS NO HEALTHY LEADER'S TERM. One that cannot win – a standby that is behind, a machine that was taken out –
used to raise the term all the same, and the leader gave way: whoever kept standing paused the session for good. So it
is asked first, without raising anything (`would_ask`, `would`), and whoever hears a leader says no, there and to a vote
itself. WHO HEARS ONE is the caller's to say, since it takes a clock; said wrongly it costs time and breaks nothing.

A FILE THAT WAS OPENED AGAIN MAY BE AN OLDER COPY, put back from a backup, and it cannot tell by itself. It has then
forgotten votes it gave and entries it said it had, as an empty one has. SO IT IS NOT ASKED WHICH IT IS: whoever opens
its file gives no vote and counts for no majority until ALL the others have been heard (`back`, `told`, `heard_of`).
Every vote it can have forgotten was for a machine that had that term on its disk first, so it takes the highest term
there is and has voted in it, for nobody. Every entry that it helped to settle was on the disk of another machine before
this file was opened. SO IT VOTES FOR NO RECORD THAT GOES LESS FAR THAN ANY OF THEIRS (`floor`), settled or not: whoever has
an entry does not know yet that it is settled. Asked only for what they called settled, a follower that had taken the last
one and had not heard more said nothing of it, and a stored write was gone from all three files (third read).
THE FLOOR IS KEPT ON THE DISK AND PASSED ON (`told`): of machines put back one after the other, each still has the word of
the one before. And an answer that a machine gave before it was opened again counts no more once it has asked.

THE PRICE, all of it pauses: with one machine lost, another that is only started again stops the session until the lost one
is back. Or a person says that nothing was put back (`vouched`): the file is then believed, as it was before. Said falsely it
loses what was stored. So whatever calls this one day asks for the strong approval of the host's person, and takes no
agent's word. And where the one that is lost had the last entry alone, those that heard of it, before it came to them, wait
for that machine, whoever vouches: nobody here can know that it was not stored.

ONE MACHINE AT A TIME, and the next only once the first has the whole record again. Two that were put back, neither having
heard the other before, can lose a stored write, and NOTHING NOTICES.

AND ONE MACHINE PUT BACK IS ENOUGH FOR A PAUSE THAT NOTHING ENDS, with no stored write lost: a leads and writes with nobody
in reach; c is only started again, and hears how far a's record goes, and not the entry; then a is put back from a copy, and
hears it of c. The entry is in no file, two of three wait for it, and vouching for all three does not help, since the floor
stays on the disk. In 28 of 6,150 drawn schedules (fourth read). A CONDITION FOR A HUB: a second word of the host's person,
«that entry is gone, go on without it», as strong as the first and never an agent's. Until then the machines say what it is.

WHAT IS MISSING, and why this holds no session: the hub's writes do not pass through a record like this one. A `Store`
can be given one (`server/ordered.py`), and nothing gives it: what a hub in front of it has to meet first is written
down and not built. Nor can a lost machine be replaced there yet.
"""
from __future__ import annotations

import contextlib
import json
import secrets
import sqlite3
from pathlib import Path
from typing import Any, Iterable, Iterator
from ..private_dirs import private_db

FOLLOWS, STANDS, LEADS = "follows", "stands", "leads"

#: What a machine has voted that may have forgotten whom it voted for. No machine's name.
NOBODY = "\0"

#: What may be said of an entry that found no majority.
NOT_KNOWN = "not_known"

SCHEMA = """
CREATE TABLE IF NOT EXISTS vote (
    one     INTEGER PRIMARY KEY CHECK (one = 1),
    me      TEXT NOT NULL,
    first   TEXT NOT NULL,
    term    INTEGER NOT NULL,
    voted   TEXT NOT NULL,
    settled INTEGER NOT NULL,
    floor_term INTEGER NOT NULL,
    floor_n    INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS entries (
    n    INTEGER PRIMARY KEY,
    term INTEGER NOT NULL,
    body TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS vote_term_never_falls BEFORE UPDATE ON vote WHEN NEW.term < OLD.term
    BEGIN SELECT RAISE(ABORT, 'vote_term_never_falls'); END;
CREATE TRIGGER IF NOT EXISTS vote_is_given_once BEFORE UPDATE ON vote
    WHEN NEW.term = OLD.term AND OLD.voted != '' AND NEW.voted != OLD.voted
    BEGIN SELECT RAISE(ABORT, 'vote_is_given_once'); END;
CREATE TRIGGER IF NOT EXISTS settled_never_falls BEFORE UPDATE ON vote WHEN NEW.settled < OLD.settled
    BEGIN SELECT RAISE(ABORT, 'settled_never_falls'); END;
CREATE TRIGGER IF NOT EXISTS settled_is_kept BEFORE DELETE ON entries WHEN OLD.n <= (SELECT settled FROM vote)
    BEGIN SELECT RAISE(ABORT, 'settled_is_kept'); END;
CREATE TRIGGER IF NOT EXISTS entries_are_not_rewritten BEFORE UPDATE ON entries
    BEGIN SELECT RAISE(ABORT, 'entries_are_not_rewritten'); END;
"""


class Refused(Exception):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code, self.detail = code, detail


def promote(*_: Any, **__: Any) -> None:
    """The one door from here to a session, and it is shut."""
    raise Refused("quorum_unproven", "a host is not replaced by itself: automatic promotion is not built")


def majority(members: Iterable[str]) -> int:
    """Of MACHINES: the same one named twice counts once."""
    return len(set(members)) // 2 + 1


class Voter:
    """One machine's vote and record, in a file of its own. The machines that vote at the beginning are in it from its
    enrolment; from the first change on, the record says who they are."""

    @classmethod
    def enrol(cls, path: Path | str, me: str, members: Iterable[str]) -> "Voter":
        """The file of a machine that has never voted. One that has is refused: it is opened, or it is lost."""
        db = sqlite3.connect(private_db(str(path)), isolation_level=None, timeout=0)
        try:
            # ALL OR NOTHING: a machine that died here has no file that could be taken for one.
            db.executescript("BEGIN IMMEDIATE;" + SCHEMA)
            if db.execute("INSERT OR IGNORE INTO vote VALUES (1, ?, ?, 0, '', 0, 0, 0)",
                          (me, json.dumps(sorted(set(members))))).rowcount != 1:
                raise Refused("enrolled_already", f"{path} is a voter's file already")
            db.execute("COMMIT")
        except sqlite3.OperationalError as exc:
            raise Refused("held_elsewhere", f"{path} is in use ({exc})") from None
        finally:
            db.close()                          # and what was not committed is not there
        return cls(path, me)

    def __init__(self, path: Path | str, me: str, vouched: bool = False) -> None:
        """`vouched`: a person says that this file was not put back from a copy. See the top."""
        self.me = me
        self.role = FOLLOWS                     # in memory: whoever starts again leads nobody
        self.votes: set[str] = set()
        self.ran: set[str] = set()              # actions it was told to carry out; after a restart its term is over
        self.held: dict[str, int] = {}          # as a leader: how far each machine is known to have this record
        self.said: dict[str, int] = {}          # and the furthest that each has told it in this term, which is never less
        self.uncounted: set[str] = set()        # and which of them do not count yet, for they were opened again
        self.opening = secrets.token_hex(8)     # an answer to an earlier opening says nothing of this one
        self.openings: dict[str, str] = {}      # machine → which opening of its file it last asked from
        self.asks_again: set[str] = set()       # who leads and knows an opening of this file that is not this one
        self.older = ""                         # who knows that this file had more
        self._votes: tuple[str, ...] | None = None
        lost = Refused("no_record", f"{path} holds no votes: this machine may have voted, and must not vote as if it had not")
        if not Path(path).exists():             # opening it would make it
            raise lost
        self.db = sqlite3.connect(private_db(str(path)), isolation_level=None, timeout=0)
        try:
            # HELD UNTIL THIS PROCESS ENDS, however it ends: the lock is the system's, and in this mode never let go.
            self.db.executescript("PRAGMA locking_mode=EXCLUSIVE; PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL;"
                                  # Without it macOS leaves what was synced in the drive's own memory.
                                  " PRAGMA fullfsync=ON; PRAGMA checkpoint_fullfsync=ON;"
                                  " BEGIN EXCLUSIVE; COMMIT;")
            row = self.db.execute("SELECT me, first FROM vote").fetchone()
        except sqlite3.OperationalError as exc:
            self.db.close()
            if "no such table" in str(exc):
                raise lost from None
            raise Refused("held_elsewhere", f"another process has {path} ({exc})") from None
        except sqlite3.DatabaseError as exc:
            self.db.close()
            raise Refused("unreadable", f"{path} is damaged ({exc}): this machine cannot vote with it") from None
        if row is None or row[0] != me:
            self.db.close()
            raise lost if row is None else Refused("not_this_machine", f"{path} is the file of {row[0]}, and this is {me}")
        try:
            self.first = tuple(json.loads(row[1]))
            self._began = self.last()[1]        # what it had then: a leader sends the rest at once
            named = set(self.members())
        except (sqlite3.DatabaseError, ValueError, KeyError, TypeError) as exc:
            self.db.close()
            raise Refused("unreadable", f"{path} is damaged ({exc}): this machine cannot vote with it") from None
        self.unheard: set[str] = set() if vouched else named - {me}
        self._answered: set[str] = set()

    def close(self) -> None:
        self.db.close()

    @contextlib.contextmanager
    def _disk(self) -> Iterator[None]:
        """What is written here is on the disk, all of it, before anybody is answered."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    # --- what it has ---------------------------------------------------------------

    @property
    def term(self) -> int:
        return int(self.db.execute("SELECT term FROM vote").fetchone()[0])

    @property
    def settled(self) -> int:
        return int(self.db.execute("SELECT settled FROM vote").fetchone()[0])

    @property
    def floor(self) -> tuple[int, int]:
        """(term, number): how far the others' records went when they were heard. This file may have forgotten as much."""
        term, n = self.db.execute("SELECT floor_term, floor_n FROM vote").fetchone()
        return int(term), int(n)

    def last(self) -> tuple[int, int]:
        """(term, number) of the last entry: the order in which one record goes further than another."""
        row = self.db.execute("SELECT term, n FROM entries ORDER BY n DESC LIMIT 1").fetchone()
        return (int(row[0]), int(row[1])) if row else (0, 0)

    def _term_at(self, n: int) -> int | None:
        if n == 0:
            return 0
        row = self.db.execute("SELECT term FROM entries WHERE n=?", (n,)).fetchone()
        return int(row[0]) if row else None

    def entries(self, after: int = 0, upto: int | None = None) -> list[tuple[int, int, dict[str, Any]]]:
        return [(int(n), int(term), json.loads(body)) for n, term, body in self.db.execute(
            "SELECT n, term, body FROM entries WHERE n>? AND n<=? ORDER BY n", (after, 2**62 if upto is None else upto))]

    def members(self) -> tuple[str, ...]:
        """By the last change on the record, settled or not: a change counts from when it is written.

        KEPT until an entry that changes it comes or goes: asked at each count, it read the whole record, 41 ms at 20,000
        entries and twice a commit."""
        if self._votes is None:
            row = self.db.execute("SELECT body FROM entries WHERE json_extract(body, '$.members') IS NOT NULL ORDER BY n DESC LIMIT 1").fetchone()
            self._votes = tuple(json.loads(row[0])["members"]) if row else self.first
        return self._votes

    def _enough(self, machines: Iterable[str]) -> bool:
        members = self.members()
        return len(set(machines) & set(members)) >= majority(members)

    # --- a file that was opened again --------------------------------------------------

    def back(self) -> dict[str, Any]:
        """What one that opened its file asks each of the others."""
        return {"who": self.me, "opening": self.opening}

    def told(self, who: str, opening: str) -> dict[str, Any]:
        """The answer to it: how far this record goes, or how far it once heard that another's went."""
        self.openings[who] = opening
        return {"from": self.me, "opening": opening, "term": self.term, "goes": list(max(self.last(), self.floor)),
                "members": list(self.members()), "had": self.said.get(who, 0)}

    def heard_of(self, answer: dict[str, Any]) -> bool:
        """One of the others answered. Does this machine count from now on?"""
        self.asks_again.discard(answer["from"])
        if not self.unheard or answer["opening"] != self.opening or answer["from"] in self._answered:
            return not self.unheard
        term, voted = self.db.execute("SELECT term, voted FROM vote").fetchone()
        with self._disk():
            if answer["term"] > term or answer["term"] == term and not voted:
                # IT MAY HAVE VOTED IN THIS VERY TERM, for this very machine, and not know it.
                self._heard(answer["term"])
                self.db.execute("UPDATE vote SET voted=?", (NOBODY,))
            self.db.execute("UPDATE vote SET floor_term=?, floor_n=?", max(self.floor, tuple(answer["goes"])))
        if answer["had"] > self._began:
            self.older = answer["from"]
        self._answered.add(answer["from"])
        self.unheard = (self.unheard | set(answer["members"])) - self._answered - {self.me}
        return not self.unheard

    # --- a vote ---------------------------------------------------------------------

    def _may_stand(self) -> None:
        if self.me not in self.members():
            raise Refused("not_a_voter", f"{self.me} does not vote in this session")
        if self.unheard:
            raise Refused("not_heard", f"{self.me} opened its file again and has not heard {', '.join(sorted(self.unheard))} since")
        if self.last() < self.floor:
            raise Refused("behind", f"{self.me} lacks entries that another machine had")

    def would_ask(self) -> dict[str, Any]:
        """The question before the question: could this machine win? Nothing is written for it, and no term raised."""
        self._may_stand()
        term, n = self.last()
        return {"candidate": self.me, "last_term": term, "last_n": n}

    def would(self, candidate: str, last_term: int, last_n: int, hears: bool = False) -> dict[str, Any]:
        """`hears`: this machine hears a leader, itself or another."""
        return {"from": self.me, "would": not hears and not self.unheard and self._goes_as_far(last_term, last_n),
                "goes": list(max(self.last(), self.floor)), "hears": hears}

    def enough(self, answers: Iterable[dict[str, Any]]) -> bool:
        return self._enough({self.me, *(a["from"] for a in answers if a["would"])})

    def stand(self) -> dict[str, Any]:
        """Ask to lead the next term. The question for the others."""
        self._may_stand()
        with self._disk():
            self.db.execute("UPDATE vote SET term=term+1, voted=?", (self.me,))
        self.role, self.votes, self.held, self.uncounted = STANDS, {self.me}, {}, set()
        term, n = self.last()
        asked = {"term": self.term, "candidate": self.me, "last_term": term, "last_n": n}
        self._count()
        return asked

    def asked(self, term: int, candidate: str, last_term: int, last_n: int, hears: bool = False) -> dict[str, Any]:
        """Another machine stands. The answer, once it is on the disk. WHOEVER HEARS A LEADER does not even take the term:
        one that never asked first would end that leader's."""
        if hears:
            return {"term": self.term, "from": self.me, "given": False}
        with self._disk():
            self._heard(term)
            now, voted = self.db.execute("SELECT term, voted FROM vote").fetchone()
            given = term == now and voted in ("", candidate) and not self.unheard and self._goes_as_far(last_term, last_n)
            if given:
                self.db.execute("UPDATE vote SET voted=?", (candidate,))
        return {"term": self.term, "from": self.me, "given": given}

    def _goes_as_far(self, last_term: int, last_n: int) -> bool:
        return (last_term, last_n) >= max(self.last(), self.floor)

    def _heard(self, term: int) -> None:
        """Of a later term: this machine leads and stands for nothing any more. Inside a transaction."""
        if term > self.term:
            self.db.execute("UPDATE vote SET term=?, voted=''", (term,))
            self.role, self.votes, self.held, self.said, self.uncounted = FOLLOWS, set(), {}, {}, set()

    def answered(self, answer: dict[str, Any]) -> bool:
        """A vote came back. Does this machine lead now?"""
        if answer["term"] > self.term:
            with self._disk():
                self._heard(answer["term"])
        elif self.role == STANDS and answer["term"] == self.term and answer["given"]:
            self.votes.add(answer["from"])
            self._count()
        return self.role == LEADS

    def _count(self) -> None:
        if self.role == STANDS and self._enough(self.votes):
            self.role, self.held, self.said, self.uncounted = LEADS, {}, {}, set()
            self._write({})                     # of its own term: what settles all before it

    # --- the record -----------------------------------------------------------------

    def _write(self, body: dict[str, Any]) -> int:
        n = self.last()[1] + 1
        with self._disk():
            self.db.execute("INSERT INTO entries VALUES (?,?,?)", (n, self.term, json.dumps(body, sort_keys=True)))
        if "members" in body:
            self._votes = None
        self.held[self.me] = n
        self._settle()
        return n

    def write(self, body: dict[str, Any]) -> int:
        """Put an entry on the leader's record; its number. WRITTEN IS NOT SETTLED: nobody may be shown it, nor be told
        that it is stored, before `settled` has come to that number in this same term."""
        if self.role != LEADS:
            raise Refused("not_leading", f"{self.me} does not lead this session")
        if "members" in body:
            self._may_change(set(body["members"]))
            body = {**body, "members": sorted(set(body["members"]))}
        return self._write(body)

    def _may_change(self, wanted: set[str]) -> None:
        if not wanted or len(wanted ^ set(self.members())) != 1:
            raise Refused("one_at_a_time", "the machines that vote change by one at a time")
        if self._term_at(self.settled) != self.term or any("members" in body for _, _, body in self.entries(self.settled)):
            raise Refused("change_under_way", "an earlier change, or this term, is not settled yet")

    def for_machine(self, machine: str) -> dict[str, Any]:
        """What this leader sends one voter: all that it is not known to have."""
        if self.role != LEADS:
            raise Refused("not_leading", f"{self.me} does not lead this session")
        before = self.held.get(machine, self.settled)
        return {"term": self.term, "leader": self.me, "before_n": before, "before_term": self._term_at(before) or 0,
                "entries": self.entries(before), "settled": self.settled, "knows": self.openings.get(machine, "")}

    def take(self, term: int, leader: str, before_n: int, before_term: int, entries: list[Any], settled: int,
             knows: str = "") -> dict[str, Any]:
        """A leader's entries. The answer, once they are on the disk. `has`: how far this record is the leader's; with
        `took` false, from where to send again. `counts`: whether this machine may be counted (see the top); what it takes
        until then is on its disk all the same, and counts with its next answer. `knows`: the opening of this file that the
        leader last heard of. AN EARLIER QUESTION CAN ARRIVE AFTER THE LATER ONE: the leader then counted no answer of this
        machine's until one of the two was started again, and so this one asks once more (fourth read)."""
        if knows and knows != self.opening:
            self.asks_again.add(leader)
        said = {"from": self.me, "counts": not self.unheard, "opening": self.opening}
        self._votes = None                      # whatever comes of it
        with self._disk():
            self._heard(term)
            if term < self.term:
                return {**said, "term": self.term, "took": False, "has": 0}
            if self.role != LEADS:              # there is one a term: another that says it leads this one is not heard
                self.role = FOLLOWS
            elif leader != self.me:
                raise Refused("two_leaders", f"{leader} and {self.me} both lead term {term}")
            if self._term_at(before_n) != before_term:
                # SETTLED IS SURELY THE SAME IN BOTH: from there it can always be sent.
                return {**said, "term": self.term, "took": False, "has": self.settled}
            has = before_n
            for n, of, body in entries:
                if (mine := self._term_at(n)) != of:
                    if mine is not None:
                        self.db.execute("DELETE FROM entries WHERE n>=?", (n,))
                    self.db.execute("INSERT INTO entries VALUES (?,?,?)", (n, of, json.dumps(body, sort_keys=True)))
                has = n
            # NOT FURTHER THAN WHAT WAS SENT: what stands behind it here may differ from the leader's.
            self.db.execute("UPDATE vote SET settled=MAX(settled, ?)", (min(settled, has),))
        return {**said, "term": self.term, "took": True, "has": has}

    def known(self, answer: dict[str, Any]) -> bool:
        """Is this answer of the opening that its machine last asked from?"""
        return answer["opening"] == self.openings.get(answer["from"], answer["opening"])

    def taken(self, answer: dict[str, Any]) -> int:
        """A voter answered. How far the record is settled now."""
        if answer["term"] > self.term:
            with self._disk():
                self._heard(answer["term"])
        elif not self.known(answer):
            pass                                # given before it was opened again: it may not have that any more
        elif self.role == LEADS and answer["term"] == self.term:
            (self.uncounted.discard if answer["counts"] else self.uncounted.add)(answer["from"])
            if answer["took"]:
                self.said[answer["from"]] = max(answer["has"], self.said.get(answer["from"], 0))
            self.held[answer["from"]] = answer["has"] if not answer["took"] else max(answer["has"], self.held.get(answer["from"], 0))
            self._settle()
        return self.settled

    def _settle(self) -> None:
        for n in range(self.last()[1], self.settled, -1):
            if self._term_at(n) != self.term:
                return                          # of an earlier term: settled with one of this, or not at all
            if self._enough(m for m, has in self.held.items() if has >= n and m not in self.uncounted):
                with self._disk():
                    self.db.execute("UPDATE vote SET settled=?", (n,))
                return

    # --- what follows from it ---------------------------------------------------------

    def paused(self, reached: Iterable[str]) -> str:
        """Why nothing new may be written with these machines in reach, or "". `reached` without this one."""
        if self._enough({self.me, *reached}):
            return ""
        return "no_quorum"

    def may_run(self, action: str) -> bool:
        """May this machine carry out an action outside the session now? Said ONCE: whoever is told yes does it then, or
        nobody does. Only on its own claim, settled in the term it leads, and the first there is of that action. ONE CLAIMED BY ANOTHER, or by itself in an earlier term, may have
        been carried out: it is run by nobody, and a person or its receiver says what became of it."""
        if self.role != LEADS or action in self.ran:
            return False
        first = next(((term, body) for _, term, body in self.entries(0, self.settled) if body.get("claim") == action), None)
        if first is None or first[0] != self.term or first[1].get("by") != self.me:
            return False
        self.ran.add(action)
        return True


__all__ = ["FOLLOWS", "LEADS", "NOBODY", "NOT_KNOWN", "Refused", "STANDS", "Voter", "majority", "promote"]
