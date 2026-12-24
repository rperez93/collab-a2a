"""Who may write a session of several voting machines, by majority (H6.5). NOTHING IN COLLAB REACHES THIS.

NOT SWITCHED ON, AND NO SETTING, FLAG OR VARIABLE DOES IT (`promote` refuses, `quorum_unproven`). The plan asks for
evidence from several real machines and an independent reading first. What has been shown is in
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
  could have two majorities that share nobody.

NO CLOCK IS READ. When to stand is the caller's: standing at a wrong moment costs a term and breaks nothing.

TWO MACHINES HAVE NO MAJORITY WITHOUT EACH OTHER, so with one gone the other never leads. THREE ENROLLED IDS ARE NOT
SHOWN TO BE THREE COMPUTERS: whoever enrols them says so.

A REFUSED ENTRY IS NOT AN ENTRY THAT IS NOT THERE. One that reached a voter and no majority may be settled by the next
leader. Its writer can only be told that it is not known (`NOT_KNOWN`).

WHAT IS MISSING, and why this holds no session: the hub's writes do not pass through a record like this one. That is a
change of its own, after a design that somebody else has read.
"""
from __future__ import annotations

import contextlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Iterable, Iterator

FOLLOWS, STANDS, LEADS = "follows", "stands", "leads"

#: What may be said of an entry that found no majority.
NOT_KNOWN = "not_known"

SCHEMA = """
CREATE TABLE IF NOT EXISTS vote (
    one     INTEGER PRIMARY KEY CHECK (one = 1),
    term    INTEGER NOT NULL,
    voted   TEXT NOT NULL,
    settled INTEGER NOT NULL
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
    raise Refused("quorum_unproven", "a host is not replaced by itself: that has been tried on one machine only, and nothing switches it on")


def majority(members: Iterable[str]) -> int:
    """Of MACHINES: the same one named twice counts once."""
    return len(set(members)) // 2 + 1


class Voter:
    """One machine's vote and record, in a file of its own. `members`: the machines that vote at the beginning; from the
    first change on, the record says who they are."""

    def __init__(self, path: Path | str, me: str, members: Iterable[str]) -> None:
        self.me, self.first = me, tuple(sorted(set(members)))
        self.role = FOLLOWS                     # in memory: whoever starts again leads nobody
        self.votes: set[str] = set()
        self.ran: set[str] = set()              # actions it was told to carry out; after a restart its term is over
        self.held: dict[str, int] = {}          # as a leader: how far each machine is known to have this record
        self.db = sqlite3.connect(str(path), isolation_level=None)
        self.db.executescript("PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL;" + SCHEMA)
        self.db.execute("INSERT OR IGNORE INTO vote VALUES (1, 0, '', 0)")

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
        """By the last change on the record, settled or not: a change counts from when it is written."""
        row = self.db.execute("SELECT body FROM entries WHERE json_extract(body, '$.members') IS NOT NULL ORDER BY n DESC LIMIT 1").fetchone()
        return tuple(json.loads(row[0])["members"]) if row else self.first

    def _enough(self, machines: Iterable[str]) -> bool:
        members = self.members()
        return len(set(machines) & set(members)) >= majority(members)

    # --- a vote ---------------------------------------------------------------------

    def stand(self) -> dict[str, Any]:
        """Ask to lead the next term. The question for the others."""
        if self.me not in self.members():
            raise Refused("not_a_voter", f"{self.me} does not vote in this session")
        with self._disk():
            self.db.execute("UPDATE vote SET term=term+1, voted=?", (self.me,))
        self.role, self.votes, self.held = STANDS, {self.me}, {}
        term, n = self.last()
        asked = {"term": self.term, "candidate": self.me, "last_term": term, "last_n": n}
        self._count()
        return asked

    def asked(self, term: int, candidate: str, last_term: int, last_n: int) -> dict[str, Any]:
        """Another machine stands. The answer, once it is on the disk."""
        with self._disk():
            self._heard(term)
            now, voted = self.db.execute("SELECT term, voted FROM vote").fetchone()
            given = (term == now and voted in ("", candidate) and candidate in self.members()
                     and self._goes_as_far(last_term, last_n))
            if given:
                self.db.execute("UPDATE vote SET voted=?", (candidate,))
        return {"term": self.term, "from": self.me, "given": given}

    def _goes_as_far(self, last_term: int, last_n: int) -> bool:
        return (last_term, last_n) >= self.last()

    def _heard(self, term: int) -> None:
        """Of a later term: this machine leads and stands for nothing any more. Inside a transaction."""
        if term > self.term:
            self.db.execute("UPDATE vote SET term=?, voted=''", (term,))
            self.role, self.votes, self.held = FOLLOWS, set(), {}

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
            self.role, self.held = LEADS, {}
            self._write({})                     # of its own term: what settles all before it

    # --- the record -----------------------------------------------------------------

    def _write(self, body: dict[str, Any]) -> int:
        n = self.last()[1] + 1
        with self._disk():
            self.db.execute("INSERT INTO entries VALUES (?,?,?)", (n, self.term, json.dumps(body, sort_keys=True)))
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
                "entries": self.entries(before), "settled": self.settled}

    def take(self, term: int, leader: str, before_n: int, before_term: int, entries: list[Any], settled: int) -> dict[str, Any]:
        """A leader's entries. The answer, once they are on the disk. `has`: how far this record is the leader's; with
        `took` false, from where to send again."""
        with self._disk():
            self._heard(term)
            if term < self.term:
                return {"term": self.term, "from": self.me, "took": False, "has": 0}
            if self.role != LEADS:              # there is one a term: another that says it leads this one is not heard
                self.role = FOLLOWS
            elif leader != self.me:
                raise Refused("two_leaders", f"{leader} and {self.me} both lead term {term}")
            if self._term_at(before_n) != before_term:
                # SETTLED IS SURELY THE SAME IN BOTH: from there it can always be sent.
                return {"term": self.term, "from": self.me, "took": False, "has": self.settled}
            has = before_n
            for n, of, body in entries:
                if (mine := self._term_at(n)) != of:
                    if mine is not None:
                        self.db.execute("DELETE FROM entries WHERE n>=?", (n,))
                    self.db.execute("INSERT INTO entries VALUES (?,?,?)", (n, of, json.dumps(body, sort_keys=True)))
                has = n
            # NOT FURTHER THAN WHAT WAS SENT: what stands behind it here may differ from the leader's.
            self.db.execute("UPDATE vote SET settled=MAX(settled, ?)", (min(settled, has),))
        return {"term": self.term, "from": self.me, "took": True, "has": has}

    def taken(self, answer: dict[str, Any]) -> int:
        """A voter answered. How far the record is settled now."""
        if answer["term"] > self.term:
            with self._disk():
                self._heard(answer["term"])
        elif self.role == LEADS and answer["term"] == self.term:
            self.held[answer["from"]] = answer["has"] if not answer["took"] else max(answer["has"], self.held.get(answer["from"], 0))
            self._settle()
        return self.settled

    def _settle(self) -> None:
        for n in range(self.last()[1], self.settled, -1):
            if self._term_at(n) != self.term:
                return                          # of an earlier term: settled with one of this, or not at all
            if self._enough(m for m, has in self.held.items() if has >= n):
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


__all__ = ["FOLLOWS", "LEADS", "NOT_KNOWN", "Refused", "STANDS", "Voter", "majority", "promote"]
