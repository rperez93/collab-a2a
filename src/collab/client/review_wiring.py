"""The review pass, fed from what this daemon already holds (R3.1).

`review_loop.one_pass` decides what needs a look and `review_loop.Schedule`
when; both are pure. This module is what stands between them and a running
daemon, and `daemon.py` only calls it:

* `tune` – the interval, applied live from the setting; 0 turns it off;
* `note` – every event off the feed, a dictionary write each;
* `read_list`, `read` – the open goals once an interval, and in between the ones
  something happened to, on a thread of their own and NEVER inside a pass;
* `run` – one pass: the `View` built from memory and one file, and the answer.

A PASS MAKES NO REQUEST. What it lacks it does not fetch: it says the view is
incomplete, raises nothing, and is asked again in a few seconds. A review that
waited on the network would be late exactly when the network is what is wrong.

THERE IS NO MODEL BELOW HERE, and nothing here can start one: the imports are
held to that by `test_the_daemon_reviews_without_a_model`.
"""
from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from .. import review_rule, unheard
from ..protocol import KIND_CHAT, KIND_OP
from . import capabilities, checkpoints, debate, review_loop
from .followup import Person

#: Pages of the hub's list read at a time, and goals kept on record: as many as
#: they hold. A page is 200 goals or 1 MiB. Beyond them the pass still raises what
#: it sees, and does not call itself a review. What a pass and the memory cost at
#: a thousand is in the test.
PAGES = 5
MAX_GOALS = 1000

#: Single goals read a minute, between two lists. The hub allows a participant 60
#: reads, and `collab goal` spends from the same count: a third leaves the
#: person's commands alone. Past it the next list has them.
READS_PER_MINUTE = 20

#: A list older than this many intervals is not what the goals are now.
STALE_AFTER = 2

#: How soon a pass that could not see everything is asked again: long enough
#: for a couple of beats' reads, short enough not to cost an interval.
RETRY_SECONDS = 6.0

#: Thread messages: this many a thread, which is what `debate.scan` reads.
MESSAGES_A_THREAD = debate.WINDOW
#: Threads looked at in one pass, and messages in them, what waited longest first. The
#: others wait for the next, which then comes in seconds. Set against the 20 ms
#: of CPU a pass may take: reading a message for pointers is 9 µs here, twice
#: that with every core busy, and the first pass after a start, with fifty full
#: threads to read, took 88 ms.
THREADS_A_PASS = 50
MESSAGES_A_PASS = 800
#: Threads remembered, and characters of their messages: at four bytes each the
#: text is at most 4 MB, of the 6 the daemon has to spare under its 60.
MAX_THREADS = 500
MAX_CHARS = 1_000_000
#: Chat lines read back from the inbox at start. One pass over them, once.
BACKLOG = 2000
#: Pointers remembered of a thread's messages that have left its 200: enough
#: that a `#12` everybody repeats is not new evidence the 201st time (R10C-2),
#: few enough to count – each is at most 80 characters and is counted in
#: `MAX_CHARS` like the texts.
CITED_A_THREAD = 128

#: The room whose thread labels may be named to the session as they are.
OPEN_ROOM = "general"


@dataclass
class _Thread:
    messages: deque = field(default_factory=lambda: deque(maxlen=MESSAGES_A_THREAD))
    first_seq: int = 0
    #: What the messages that left `messages` had cited, oldest first, and the
    #: seq of the last of them that cited something new (`debate.scan`).
    cited: dict = field(default_factory=dict)
    moved: int = 0
    read_to: int = 0                # the newest message a complete pass has read
    unread: int = 0                 # the oldest one it has not; 0 for none
    looked: bool = False            # and nothing more can come of it as it is


class ReviewWiring:
    """One participant's review loop. The feed and the beat run on the loop, a
    pass and the reads on threads: what they share is under `_lock`, which is
    held for dictionary work only and never across a read or a pass."""

    def __init__(self, me: str, profile_dir: Path | str) -> None:
        self.me, self.dir = me, Path(profile_dir)
        self.schedule = review_loop.Schedule(0, 0.0)
        self._lock = threading.Lock()
        #: The open goals as last read, and those something happened to since.
        self._goals: dict[str, dict[str, Any]] = {}
        self._moved: "OrderedDict[str, None]" = OrderedDict()
        #: Those whose record is on its way: known to be behind until it is here.
        self._reading: set[str] = set()
        self._listed_at: float | None = None        # monotonic
        self._threads: "OrderedDict[str, _Thread]" = OrderedDict()
        self._chars = 0
        #: Who put a thread's debate to somebody, and who asked for an answer (`review_loop.View`): the last of each, as many as there are threads.
        self._openers: "OrderedDict[str, str]" = OrderedDict()
        self._askers: "OrderedDict[tuple[str, int], str]" = OrderedDict()
        self._raisers: "OrderedDict[tuple[str, str, int], str]" = OrderedDict()
        self._left = 0
        self._cut = False               # more goals are open than were read
        self._reads: deque = deque(maxlen=READS_PER_MINUTE)
        self._members: tuple = ()
        self._quiet: frozenset = frozenset()        # as the last view had them (`review_loop.View`)
        #: Participants the hub said were removed, as the last view had them.
        self._removed: frozenset = frozenset()
        #: The hub's wall clock less ours, from the last answer that named it.
        self.offset = 0.0
        #: For whoever sends the findings (`review_sender`): the participants we
        #: review, goal → holder, and the roster generation both rest on. A
        #: holder who is gone is not in it: nobody can be confirmed for them,
        #: and a finding that waited for it would never be told.
        self.mine: frozenset = frozenset()
        self.holders: dict[str, str] = {}
        self.generation = 0
        #: What the last pass answered, how late it began, its CPU, and how many.
        self.last: review_loop.Findings | None = None
        self.late = 0.0
        #: When the last pass began, by this machine's clock, and the last one that
        #: saw everything, by the hub's: only that one is a review of anybody.
        self.began: float | None = None
        self.reviewed_at: float | None = None
        self.whole = False
        self.coverage: dict[str, str] = {}
        #: For the follow-ups: everybody, with whoever is known to have been
        #: removed, and the threads the last pass read, by subject.
        self.people: dict[str, Person] = {}
        self.looked: frozenset = frozenset()
        self.cpu = 0.0
        self.passes = 0

    # -- the clock -----------------------------------------------------------------

    def tune(self, every: Any, now: float) -> bool:
        """Apply the setting. True when what we publish changed: a daemon that
        stopped reviewing must not go on holding its subjects."""
        before = self.schedule.publishes
        self.schedule.set_interval(every, now)
        return self.schedule.publishes != before

    def look_again(self, now: float) -> None:
        """Something this pass rested on is being read again: soon, not in an
        interval."""
        self.schedule.not_before(now + RETRY_SECONDS)

    def note_clock(self, headers: Any, body: Any, wall: float) -> None:
        """The hub's time, from a roster read. A goal's times are the hub's, and a
        machine ten minutes out would call every goal stalled, or none.
        `server_time`, of an answer that has it, AND NEVER THE `Date` HEADER: through the shared proxy there are two, which
        read as one gave a time that was off by this machine's hours from Greenwich. «Unchanged» leaves what is known."""
        served = body.get("server_time") if isinstance(body, dict) else None
        if isinstance(served, (int, float)) and not isinstance(served, bool) and served > 0:
            self.offset = float(served) - wall

    # -- what comes over the feed ----------------------------------------------------

    def load(self, inbox: Any) -> None:
        """At start: the threads the inbox knows of. Blocking."""
        for env in inbox.before(inbox.last_seq() + 1, BACKLOG, only=KIND_CHAT):
            self.note(env)
        for env in inbox.before(inbox.last_seq() + 1, BACKLOG, only=KIND_OP):
            self._note_step(env)

    def note(self, env: Any) -> None:
        """One event. Cheap: it runs on the loop, for every event there is."""
        if env.kind == KIND_OP:
            self._note_goal(env.body if isinstance(env.body, dict) else {})
            self._note_step(env)
        elif env.kind == KIND_CHAT and env.thread and env.sender_id and env.seq:
            self._note_message(env)

    def _note_goal(self, body: dict[str, Any]) -> None:
        op = body.get("op") if isinstance(body.get("op"), dict) else {}
        kind = str(op.get("kind") or "")
        if not (kind.startswith("goal.") or kind == "checkpoint.promise"):
            return
        outcome = body.get("outcome") if isinstance(body.get("outcome"), dict) else {}
        named = op.get("body") if isinstance(op.get("body"), dict) else {}
        goal_id = outcome.get("goal_id") or named.get("goal_id")
        if not isinstance(goal_id, str) or not goal_id:
            return
        with self._lock:
            if outcome.get("result") in ("cancelled", "verified"):
                self._goals.pop(goal_id, None)
                self._moved.pop(goal_id, None)
                return
            self._moved[goal_id] = None
            self._moved.move_to_end(goal_id)
            while len(self._moved) > MAX_GOALS:
                self._moved.popitem(last=False)

    def _note_step(self, env: Any) -> None:
        """A debate was put to somebody, an answer asked for, or the hub told of a goal or of an answer that is waited for: by whom. OF A DEBATE one thread of the open room is meant, and the operation names no room: the
        message it was read from has to be one of that thread's here, or a thread of the same name in another room had its opener."""
        body = env.body if isinstance(env.body, dict) else {}
        op, outcome = body.get("op"), body.get("outcome")
        said = op.get("body") if isinstance(op, dict) else None
        if not env.sender_id or not isinstance(said, dict) or not isinstance(outcome, dict):
            return
        with self._lock:
            if op.get("kind") == "dispute.open" and isinstance(thread := said.get("thread"), str):
                kept = self._threads.get(thread)
                if outcome.get("result") != "opened" or kept is None or all(m["seq"] != said.get("seq") for m in kept.messages):
                    return
                held, key = self._openers, thread
            elif (op.get("kind") == "followup.sent" and said.get("subject_kind") == "thread" and said.get("condition") == debate.UNANSWERED
                  and isinstance(said.get("subject"), str) and type(said.get("evidence_revision")) is int):
                held, key = self._askers, (said["subject"], said["evidence_revision"])
                kept = next((t for label, t in self._threads.items() if review_loop.thread_subject(label) == key[0]), None)
            elif (op.get("kind") == "review.finding" and (said.get("subject_kind"), said.get("condition")) in (("goal", "goal_unheld"), ("thread", debate.UNANSWERED))
                  and isinstance(said.get("subject"), str) and type(said.get("evidence_revision")) is int):
                # THESE TWO AND NOTHING ELSE that is the matter with it. Any finding counted, and the last: what the holder's reviewer had found before the
                # release came to the hub after it, and the goal was that one's for everybody. The line of the person who had been told was gone.
                held, key, kept = self._raisers, (said["subject_kind"], said["subject"], said["evidence_revision"]), None
            else:
                return
            held[key] = env.sender_id
            held.move_to_end(key)
            while len(held) > (MAX_GOALS if held is self._raisers else MAX_THREADS):
                held.popitem(last=False)
            if kept is not None:
                kept.looked = False                     # whoever else had found it reads it again, and has it no more

    def _note_message(self, env: Any) -> None:
        # NOT A DIRECT MESSAGE. Two people's private thread has no reviewer who
        # could read it, and a finding is told to the whole session.
        if env.to_id or env.to:
            return
        text = debate.said(env)
        evidence = env.body.get("evidence") if isinstance(env.body, dict) else None
        # ONLY THE IDS, CUT, AND COUNTED. This kept `evidence[:16]` whole and
        # counted the text alone, and the hub caps a chat's text but not its
        # body: sixty «hi» with a 2 MB evidence item each left 114 MiB here
        # while `_chars` said 120, and 114 MiB again after every restart
        # (review R10C-1). An id is all `debate.pointers` reads of an item.
        ids = [{"id": item["id"][:80]} for item in evidence[:16]
               if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]
               ] if isinstance(evidence, list) else []
        size = len(text) + sum(len(item["id"]) for item in ids)
        message = {"fromId": env.sender_id, "seq": int(env.seq), "ts": env.ts, "text": text, "n": size,
                   **({"body": {"evidence": ids}} if ids else {})}
        label = thread_label(env.room, env.thread)
        with self._lock:
            kept = self._threads.setdefault(label, _Thread(first_seq=int(env.seq)))
            if kept.messages and kept.messages[-1]["seq"] >= message["seq"]:
                return                                  # read back at start, and again live
            if len(kept.messages) == kept.messages.maxlen:
                self._chars -= self._forget(kept, kept.messages[0])
            kept.messages.append(message)
            kept.looked, kept.unread = False, kept.unread or message["seq"]
            self._chars += size
            self._threads.move_to_end(label)
            while len(self._threads) > MAX_THREADS or (self._chars > MAX_CHARS
                                                       and len(self._threads) > 1):
                _, gone = self._threads.popitem(last=False)
                self._chars -= sum(m["n"] for m in gone.messages) + sum(map(len, gone.cited))

    @staticmethod
    def _forget(kept: _Thread, oldest: dict[str, Any]) -> int:
        """A message is about to leave a thread's 200: remember what it cited,
        so that the same pointer said again later is not new. Returns the
        characters given back (the message's, less what the memory now holds)."""
        freed = oldest["n"]
        new = [p for p in debate.pointers(oldest) if p not in kept.cited]
        if new:
            kept.moved = oldest["seq"]
        for pointer in new:
            kept.cited[pointer] = None
            freed -= len(pointer)
        while len(kept.cited) > CITED_A_THREAD:
            freed += len(next(iter(kept.cited)))
            del kept.cited[next(iter(kept.cited))]
        return freed

    # -- the goals' records, outside the pass ------------------------------------------

    def _concerns_us(self, goal: dict[str, Any], mine: Iterable[str], reviewers: list[str]) -> bool:
        """Is this goal ours to watch, AS `one_pass` WILL ASK IT: its holder is
        one we review; or nobody holds it, or whoever did is gone, and we
        are to look after it? Where the two differed, a goal the pass gives us could move
        without holding the pass up, and be judged by its old record."""
        holder = self._holder(goal)
        return holder in mine if holder else review_loop.finder(
            self._raisers, reviewers, review_loop.party_of(self._members[0] if self._members else ()), goal) == self.me

    def _holder(self, goal: dict[str, Any]) -> str:
        """Who holds this goal and is still in the session; "" for nobody."""
        holder, members = goal.get("holder"), self._members[0] if self._members else ()
        there = (isinstance(holder, str) and holder and checkpoints.held(goal)
                 and holder not in self._removed and any(m.id == holder for m in members))
        return holder if there else ""

    def _ours(self) -> tuple[set[str], list[str]]:
        members, mode, orchestrator = self._members or ((), "shared", "")
        assigned = review_rule.assignments(members, mode=mode, orchestrator=orchestrator)
        self.coverage = {a.subject: a.kind for a in assigned.values() if a.reviewer == self.me}
        return (set(self.coverage),
                sorted(m.id for m in members if m.reviews))

    @property
    def picture(self) -> tuple:
        """What the rule was last computed from: a claim the hub refused on this
        is not made again on it."""
        return (*self._members, self.generation)

    def read_again(self, goal_id: str) -> None:
        """The hub says our record of this goal is behind."""
        with self._lock:
            self._moved[goal_id] = None

    def list_due(self, now: float) -> bool:
        """Once an interval, and at the start."""
        return bool(self.schedule.every) and (self._listed_at is None
                                              or now - self._listed_at >= self.schedule.every)

    def to_read(self, now: float) -> list[str]:
        """The goals something happened to since they were read, the latest first,
        as far as the minute's reads go."""
        if not self.schedule.every:
            return []
        while self._reads and now - self._reads[0] >= 60.0:
            self._reads.popleft()
        with self._lock:
            return list(reversed(self._moved))[:READS_PER_MINUTE - len(self._reads)]

    def read_list(self, fetch: Callable[..., dict[str, Any]], now: Callable[[], float],
                  wall: Callable[[], float]) -> None:
        """Every open goal; one that is in no page has ended or is not ours to
        read. `fetch()` answers the first page and `fetch(at, id)` the one after
        those. What happens to a goal while the list is on its way is news
        still. Blocking: a thread."""
        with self._lock:
            before, self._moved = self._moved, OrderedDict()
            self._reading.update(before)
        try:
            goals: dict[str, dict[str, Any]] = {}
            after: tuple = ()
            for _ in range(PAGES):
                answer = fetch(*after)
                goals.update((g["id"], _kept(g)) for g in answer["goals"]
                             if isinstance(g, dict) and isinstance(g.get("id"), str))
                cut, onward = answer.get("more") is True, answer.get("next")
                # A HUB THAT CUTS AND DOES NOT SAY WHERE is an older one; one whose
                # `next` does not move would be asked for ever. A page with nothing
                # new in it is no end: its goals may be none of ours to read.
                if not cut or not isinstance(onward, dict) or (onward.get("at"), onward.get("id")) == after:
                    break
                after = (onward.get("at"), onward.get("id"))
        except BaseException:
            with self._lock:
                self._moved = OrderedDict([*before.items(), *self._moved.items()])
                self._reading.difference_update(before)
            raise
        self.note_clock({}, {"server_time": answer.get("served_at")}, wall())
        with self._lock:
            self._goals, self._listed_at = dict(list(goals.items())[:MAX_GOALS]), now()
            self._cut = cut or len(goals) > MAX_GOALS
            self._reading.difference_update(before)

    def read(self, goal_ids: list[str], fetch: Callable[[str], dict[str, Any]], now: Callable[[], float],
             unreadable: tuple[type[BaseException], ...]) -> None:
        """Read these goals. `unreadable`: the faults that say a record will not
        be had by asking again; any other ends the round, to be tried later.
        Blocking: a thread."""
        for goal_id in goal_ids:
            with self._lock:
                self._moved.pop(goal_id, None)          # before: what comes meanwhile is news
                self._reading.add(goal_id)
            self._reads.append(now())
            try:
                record = fetch(goal_id)
            except unreadable:
                record = {}
            except BaseException:
                with self._lock:
                    self._moved.setdefault(goal_id, None)
                    self._reading.discard(goal_id)
                raise
            with self._lock:
                self._reading.discard(goal_id)
                if record.get("state") in ("active", "reported"):
                    self._goals[goal_id] = _kept(record)
                else:
                    self._goals.pop(goal_id, None)

    # -- the pass -----------------------------------------------------------------------

    def view(self, snapshot: dict[str, Any], *, live: bool, now: float, wall: float,
             ) -> tuple[review_loop.View, list[str]]:
        """What a pass reads, and the threads in it. One file: the capabilities
        everybody published, as this daemon last cached them."""
        cache = capabilities.cached(self.dir)
        published = {pid: entry.get("capabilities") or {} for pid, entry in cache["participants"].items()
                     if isinstance(entry, dict)}
        people = [p for p in snapshot.get("participants") or []
                  if isinstance(p, dict) and isinstance(p.get("id"), str)]
        members = tuple(review_rule.Member(
            p["id"], str(p.get("machine_id") or ""),
            bool(published.get(p["id"], {}).get("orchestration"))
            and published[p["id"]].get("review") == "periodic" and _present(p) is True, *_standing(p))
            for p in people)
        mode = "single" if snapshot.get("mode") == "single" else "shared"
        orchestrator = str(snapshot.get("orchestrator_id") or "")
        roster_rev = snapshot.get("roster_rev")
        complete = bool(live and members and isinstance(roster_rev, int)
                        and cache["roster_rev"] >= roster_rev)
        quiet = frozenset(p["id"] for p in people if unheard.since(p) is not None)
        moved = (members, mode, orchestrator) != self._members or quiet != self._quiet
        self._quiet = quiet
        self._members = (members, mode, orchestrator)
        self._removed = frozenset(pid for pid, entry in cache["participants"].items()
                                  if isinstance(entry, dict) and entry.get("state") == "withdrawn")
        self.people = {**{pid: Person(False, removed=True) for pid in self._removed},
                       **{p["id"]: Person(_present(p), p["id"] in self._removed, m.reviews, m.party, m.asked, m.counted, unheard.since(p))
                          for p, m in zip(people, members)}}
        mine, reviewers = self._ours()
        self.mine, self.generation = frozenset(mine), cache["roster_rev"]
        if self._listed_at is None or now - self._listed_at > STALE_AFTER * self.schedule.every:
            complete = False
        with self._lock:
            goals = list(self._goals.values())
            self.holders = {str(g.get("id")): holder for g in goals if (holder := self._holder(g))}
            # A GOAL OF OURS THAT MOVED AND HAS NOT BEEN READ SINCE: its report may
            # be what we have not seen. One we know nothing of may be ours. BEING
            # READ IS NOT READ: the marks are taken off as a read begins, and a
            # pass on the same beat judged the old record – a holder that had just
            # promised evidence was asked why it showed none (review R10C-4).
            if any(goal_id not in self._goals or self._concerns_us(self._goals[goal_id], mine, reviewers)
                   for goal_id in (*self._moved, *self._reading)):
                complete = False
            if moved:
                # OTHER PEOPLE TO WATCH OVER, or fewer to do it: a thread that
                # was somebody else's to look at may be ours now.
                for thread in self._threads.values():
                    thread.looked, thread.read_to = False, 0
                    thread.unread = thread.messages[0]["seq"]
            waiting = [(label, t) for label, t in reversed(self._threads.items()) if not t.looked]
            # THE ONE THAT HAS WAITED LONGEST FIRST. The latest first, somebody who
            # kept posting in many threads kept the older ones from ever being
            # read (review R10C-5). Those with nothing unread come after.
            waiting.sort(key=lambda one: one[1].unread or float("inf"))
            due, messages = [], 0
            for label, thread in waiting:
                messages += len(thread.messages)
                if due and (messages > MESSAGES_A_PASS or len(due) == THREADS_A_PASS):
                    break
                due.append(label)
            #: Threads that moved and that this pass will not reach.
            self._left = sum(t.read_to != t.messages[-1]["seq"] for _, t in waiting[len(due):])
            threads = {label: list(self._threads[label].messages) for label in due}
            first = {label: self._threads[label].first_seq for label in due}
            cited = {label: frozenset(self._threads[label].cited) for label in due if self._threads[label].cited}
            moved = {label: self._threads[label].moved for label in due if self._threads[label].moved}
            openers, askers, raisers = dict(self._openers), dict(self._askers), dict(self._raisers)
        return review_loop.View(
            me=self.me, members=members, mode=mode, orchestrator=orchestrator, goals=goals,
            reachable={p["id"]: _present(p) for p in people},
            threads=threads, first_seqs=first, cited=cited, moved=moved, removed=self._removed,
            openers=openers, askers=askers, raisers=raisers, quiet=quiet,
            complete=complete), due

    def run(self, snapshot: dict[str, Any], *, live: bool, now: float | None = None,
            wall: float | None = None) -> review_loop.Findings:
        """One pass. Blocking for a few milliseconds: a thread."""
        spent = time.thread_time()
        now = time.monotonic() if now is None else now
        here = time.time() if wall is None else wall
        at = here + self.offset
        self.late = self.schedule.ran(now)
        view, looked = self.view(snapshot, live=live, now=now, wall=at)
        found = review_loop.one_pass(view, now=at, every=self.schedule.every)
        if found.incomplete:
            self.schedule.not_before(now + RETRY_SECONDS)
        else:
            self.schedule.not_before(now + (RETRY_SECONDS if self._left else
                                            max(1.0, found.next_look - at)))
            with self._lock:
                for label in looked:
                    thread = self._threads.get(label)
                    # NOT DONE WITH while its last message may yet go unanswered:
                    # that is the one stall that needs no new message to appear.
                    if thread is None:
                        continue
                    last = view.threads[label][-1]
                    thread.read_to = last["seq"]
                    # What came while the pass ran is unread, and nothing before it.
                    thread.unread = 0 if thread.messages[-1]["seq"] == last["seq"] else last["seq"] + 1
                    thread.looked = (thread.messages[-1]["seq"] == last["seq"] and
                                     at - (debate._when(last) or 0.0) >= debate.UNANSWERED_AFTER)
        self.looked = frozenset(review_loop.thread_subject(label) for label in looked)
        self.last, self.passes, self.began = found, self.passes + 1, here
        # REVIEWED IS ALL OF IT: a pass that left threads for the next one, or
        # goals the hub did not list, raised what it saw, and is not when anybody
        # was last reviewed.
        self.whole = not found.incomplete and not self._left and not self._cut
        if self.whole:
            self.reviewed_at = at
        self.cpu = time.thread_time() - spent
        return found


    def figures(self, now: float, wall: float, waiting: int) -> dict[str, Any]:
        """For `status.json` (`review_status` says them): ids, kinds and times.
        `now` monotonic, `wall` this machine's time at that moment."""
        due, last = self.schedule.next, self.last
        return {"every": self.schedule.every, "began_at": self.began, "reviewed_at": self.reviewed_at,
                "complete": None if last is None else self.whole,
                "due_at": wall + due - now if self.schedule.every else None,
                "reviewing": dict(sorted(self.coverage.items())[:FIGURES_NAME]),
                "found": 0 if last is None else len(last.findings), "waiting": waiting}


#: Participants named in the figures; more than a session has had so far, and a
#: bound on a file written every three seconds.
FIGURES_NAME = 50

#: What a pass reads of a goal (`checkpoints.classify`, `one_pass`). Not its
#: words: a record is up to 256 KiB, and two hundred of them would be most of
#: the daemon's memory for text nothing here looks at.
_READ_OF_A_GOAL = ("id", "state", "stage", "holder", "assignment", "revision", "updated_at",
                   "evidence_at", "sent_back", "revision_at", "evidence_seq", "waits_for", "begun_at",
                   "unheld", "held_before")


def _standing(person: dict[str, Any]) -> tuple[str, tuple[str, ...], str]:
    """Whose party the hub's mark on this row says it is of (`parties.standing`), and whom it is drawn with where that
    is said apart (`review_rule.Member.counted`): the hub draws by both, and refuses an assignment drawn otherwise."""
    mark = person.get("launched")
    mark = mark if isinstance(mark, dict) else {}
    party, asked, counted = mark.get("party"), mark.get("asked"), mark.get("counted_with")
    return (party if isinstance(party, str) else "",
            tuple(a for a in asked if isinstance(a, str)) if isinstance(asked, list) else (),
            counted if isinstance(counted, str) else "")


def _present(person: dict[str, Any]) -> bool | None:
    """Is this participant here? THE HUB'S WORD (`present`, its own rule): it
    refuses an assignment made by any other. A hub that does not say it says
    only whether a feed is open, and a closed one is then «cannot tell»."""
    said = person.get("present")
    if isinstance(said, bool):
        return said
    return True if person.get("connected") is True else None


def _kept(record: dict[str, Any]) -> dict[str, Any]:
    kept = {k: record[k] for k in _READ_OF_A_GOAL if k in record}
    if isinstance(record.get("report"), dict):
        kept["report"] = {"at": record["report"].get("at")}
    if isinstance(record.get("promises"), list):
        kept["promises"] = [{k: p.get(k) for k in ("evidence_kind", "due_at", "kept", "overdue")}
                            for p in record["promises"][:16] if isinstance(p, dict)]
    return kept


def thread_label(room: str | None, thread: str) -> str:
    """What a thread is called in a finding, which the whole session reads.

    Its own label in the open room. Anywhere else a digest of the room and the
    label: the feed does not say whether a room is private, a private room's
    thread labels are its members' to know, and two rooms may each have a
    thread called «release»."""
    if (room or OPEN_ROOM) == OPEN_ROOM:
        return thread
    return "t_" + hashlib.sha256(f"{room}\0{thread}".encode("utf-8", "replace")).hexdigest()[:24]


__all__ = ["ReviewWiring", "thread_label"]
