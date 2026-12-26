"""6c (r4 C3, C4, C5): goals in a store that cannot be read are said, and to whoever gave them.

A store that stayed unreadable – its permissions, a missing column – was said
once a daemon and then passed over at every beat. A damaged one with a bad page
was set aside with «none was reported». Either way the issuers went on reading
«stored». Which goals they are is no longer on this machine: the inbox has
their ids, and the hub knows which still wait.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time

import pytest

from collab.client import daemon as d
from collab.client import goal_delivery
from test_a_goal_store_is_set_aside_only_when_provably_damaged import (  # noqa: F401  (fixtures)
    _store, daemon, profile, stopped)
from whole_daemon import World, until


def _damage(path):
    """IN ONE STEP. Written in place the file is empty for a moment, and a listener that opens it then makes a new store of
    it, over the damage: nothing was set aside, and a test here failed about once in eight."""
    hurt = path.with_name("hurt")
    hurt.write_bytes(path.read_bytes()[:4096] + b"\xff" * 20000)
    hurt.replace(path)


@pytest.fixture
def world(live_server, tmp_path):
    return World(live_server, tmp_path / "cal")


def _stage(world, goal):
    with world.store._lock:
        return world.store._db.execute("SELECT stage FROM goals WHERE goal_id=?",
                                       (goal,)).fetchone()[0]


def _said(world, goal):
    """What the holder reported on the goal, as the log keeps it."""
    import json
    with world.store._lock:
        rows = world.store._db.execute("SELECT payload FROM events WHERE kind='op'").fetchall()
    ops = [((json.loads(r[0]).get("body") or {}).get("op") or {}) for r in rows]
    return [o["body"]["note"] for o in ops if o.get("kind") == "goal.progress"
            and o["body"]["goal_id"] == goal and o["body"]["stage"] == "stopped"]


def _no_permission(path):
    path.chmod(0)
    return lambda: path.chmod(0o600)


def _missing_column(path):
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE goals RENAME COLUMN state TO status")

    def back():
        with sqlite3.connect(path) as db:
            db.execute("ALTER TABLE goals RENAME COLUMN status TO state")
    return back


@pytest.mark.parametrize("shut", [_no_permission, _missing_column], ids=["permissions", "a column"])
def test_the_goals_of_a_store_that_stays_shut_are_reported_and_kept(world, monkeypatch, shut):
    """Said to the issuers after the bound and once; put right, the goal is
    still there to be typed."""
    if shut is _no_permission and os.geteuid() == 0:
        pytest.skip("root reads a file whatever its permissions")
    monkeypatch.setattr(d.Daemon, "STORE_SHUT_SECONDS", 4.0)
    path = goal_delivery.Deliveries(world.profile.dir).path

    def meanwhile(daemon):
        goal, begun = world.goal("one"), world.goal("already with its agent")
        until(lambda: _stage(world, goal) == _stage(world, begun) == "stored", "both held")
        world.op("cal", "goal.progress", {"goal_id": begun, "revision": 1, "stage": "started"})
        back = shut(path)
        try:
            until(lambda: _stage(world, goal) == "stopped", "the issuer told", 40)
            time.sleep(2 * d.STATUS_HEARTBEAT)
        finally:
            back()
        until(lambda: daemon._goals_shut_since is None, "the spell over", 15)
        assert len(_said(world, goal)) == 1
        assert _said(world, goal)[0].startswith("store_unreadable: ")
        assert _stage(world, begun) == "started" and _said(world, begun) == [], "a goal under way"
        assert world.noted(goal)["state"] == "pending"

    world.run(meanwhile, 60)


def test_the_goals_of_a_damaged_store_are_reported_though_it_will_not_read(world):
    path = goal_delivery.Deliveries(world.profile.dir).path

    def meanwhile(daemon):
        goal = world.goal("one")
        until(lambda: _stage(world, goal) == "stored", "the goal held")
        _damage(path)
        until(lambda: _stage(world, goal) == "stopped", "the issuer told", 30)
        assert _said(world, goal)[0].startswith("store_damaged: ")
        after = world.goal("two")                 # and the fresh store is not reported on
        until(lambda: _stage(world, after) == "stored", "the next goal held")
        time.sleep(d.STATUS_HEARTBEAT * 2)
        assert _said(world, after) == []

    world.run(meanwhile, 60)


def test_a_spell_is_said_again_and_not_at_every_beat(daemon, caplog, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(d.time, "monotonic", lambda: clock[0])
    fault = sqlite3.OperationalError("unable to open database file")
    with caplog.at_level(logging.WARNING, logger="collab"):
        for _ in range(2 * 3600 // 3):
            daemon._set_aside_goal_store(fault)
            clock[0] += 3
    lines = [r.getMessage() for r in caplog.records]
    assert sum("goal delivery skipped" in ln for ln in lines) == 1
    assert sum("goals are not being delivered" in ln for ln in lines) == 2, lines
    assert daemon._goals_to_account[0] == "store_unreadable"
    daemon._goal_store_answered()
    assert daemon._goals_to_account is None and daemon._goals_shut_since is None


def test_two_threads_that_find_the_damage_set_one_store_aside(daemon, profile, stopped, monkeypatch):
    """C5: the note's thread and the beat's both saw the damage; the second moved
    the fresh store the first had made room for, and its goal with it."""
    box = _store(profile, ("g_1", "pending"))
    box.path.write_bytes(b"this is not a database" * 100)
    fault = sqlite3.DatabaseError("file is not a database")
    real, both = goal_delivery.provably_corrupt, threading.Barrier(2)

    def slow(exc, path):
        found = real(exc, path)
        try:
            both.wait(0.5)                  # both have looked, where both may
        except threading.BrokenBarrierError:
            pass
        return found

    calls = []

    def fresh_goal(root):
        calls.append(root)
        aside = aside_of(root)
        goal_delivery.Deliveries(root).note(
            goal_id="g_new", revision=1, handle="th", generation=1, seq=9, issuer="p", intake={},
            objective="", checks=[])
        return aside

    aside_of = goal_delivery.set_aside
    monkeypatch.setattr(goal_delivery, "provably_corrupt", slow)
    monkeypatch.setattr(goal_delivery, "set_aside", fresh_goal)
    threads = [threading.Thread(target=daemon._set_aside_goal_store, args=(fault,)) for _ in range(2)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert len(calls) == 1, "set aside twice: the second time, the fresh store"
    assert box.get("g_new", 1) is not None


def test_a_sidecar_that_will_not_move_leaves_the_store_where_it_was(profile, monkeypatch):
    """Moved without its journal, the fresh store at the old path would have the
    damaged one's pages rolled into it."""
    from pathlib import Path
    box = _store(profile, ("g_1", "pending"))
    for suffix in ("-journal", "-wal"):
        Path(f"{box.path}{suffix}").write_bytes(b"x")
    real = Path.replace

    def replace(self, target):
        if self.name.endswith("-wal"):
            raise PermissionError("no")
        return real(self, target)

    monkeypatch.setattr(Path, "replace", replace)
    monkeypatch.setattr(goal_delivery, "_salvage", lambda path: ([], False))
    before = sorted(p.name for p in box.path.parent.glob("goal-deliveries.db*"))
    with pytest.raises(PermissionError):
        goal_delivery.set_aside(profile.dir)
    assert sorted(p.name for p in box.path.parent.glob("goal-deliveries.db*")) == before


def test_two_stores_set_aside_in_one_second_are_both_kept(profile, monkeypatch):
    monkeypatch.setattr(goal_delivery.time, "time", lambda: 1000.0)
    names = set()
    for goal in ("g_1", "g_2"):
        _store(profile, (goal, "pending"))
        names.add(goal_delivery.set_aside(profile.dir)[0])
    assert len(names) == 2


@pytest.mark.parametrize("cut", ["before the hub answered", "as the store was moved"])
def test_a_damaged_stores_goals_are_reported_by_the_next_daemon(world, monkeypatch, cut):
    """R7C-6: which goals to report was known only to the daemon that found the
    damage. It stopped, as daemons do, while the hub was away; the next one had
    a fresh store and a cursor past them, and nobody was ever told."""
    from collab.client.hub_client import HubClient, HubError
    path = goal_delivery.Deliveries(world.profile.dir).path
    goals = []

    def no_answer(self, goal_id):
        raise HubError("no answer")

    def first(daemon):
        goals.append(world.goal("one"))
        until(lambda: _stage(world, goals[0]) == "stored", "the goal held")
        monkeypatch.setattr(HubClient, "goal", no_answer)
        if cut == "as the store was moved":
            real = goal_delivery.set_aside

            def killed(root):
                real(root)
                daemon._goal_store_shut = lambda why: None
                raise RuntimeError("the process ended here")
            monkeypatch.setattr(goal_delivery, "set_aside", killed)
        _damage(path)
        until(lambda: list(path.parent.glob("*.damaged-*")), "the store set aside", 20)
        if cut == "before the hub answered":
            until(lambda: daemon._goals_account_at, "the hub asked in vain", 20)

    world.run(first)
    assert _said(world, goals[0]) == []
    monkeypatch.undo()

    def second(daemon):
        # One that comes after the damage is not among those that were lost.
        goals.append(world.goal("two"))
        # (Told, and not «its stage is stopped»: a stop within seconds of the
        # goal leaves the hub's operation feed to be read again, which can bring
        # the goal itself back, held and acknowledged once more.)
        until(lambda: _said(world, goals[0]), "the issuer told", 20)
        until(lambda: _stage(world, goals[1]) == "stored", "the next goal held")

    world.run(second)
    world.run(lambda daemon: time.sleep(2 * d.STATUS_HEARTBEAT))       # told once, not at every start
    assert len(_said(world, goals[0])) == 1 and _said(world, goals[0])[0].startswith("store_damaged: ")
    assert _said(world, goals[1]) == []


def test_a_goal_not_yet_noted_is_not_counted_among_the_lost(daemon, monkeypatch):
    """It is in the inbox, past what had been noted when the damage was found."""
    from types import SimpleNamespace
    seqs = []
    pages = [[SimpleNamespace(seq=n, body={"op": {"kind": "goal.set"}}) for n in (3, 5, 8)], []]
    daemon._inbox = SimpleNamespace(after=lambda *a, **k: pages.pop(0))
    monkeypatch.setattr(goal_delivery, "unaccounted",
                        lambda profile, events, *a: seqs.extend(e.seq for e in events) or ([], True))
    daemon._goals_to_account = ("store_damaged", "x", 5)

    async def beat():
        daemon._account_for_goals()
        await daemon._goals_accounting

    import asyncio
    asyncio.run(beat())
    assert seqs == [3, 5] and daemon._goals_to_account is None


def test_a_stop_does_not_wait_for_a_slow_hub_to_be_asked(world, monkeypatch):
    """R7C-12: six goals and a hub that takes five seconds over each: the stop
    returned after thirty, its pid file gone. Measured now: 0.0 s. What was
    not asked by then is asked by the next daemon, and nobody is told twice."""
    from collab.client.hub_client import HubClient
    path = goal_delivery.Deliveries(world.profile.dir).path
    goals, asked, real, stopped_at, answers = [], [], HubClient.goal, [], threading.Event()

    def slow(self, goal_id):
        asked.append(goal_id)
        answers.wait(5)
        return real(self, goal_id)

    def meanwhile(daemon):
        goals.extend(world.goal(f"goal {n}") for n in range(6))
        until(lambda: all(_stage(world, g) == "stored" for g in goals), "the goals held")
        time.sleep(d.OP_FORWARD_EVERY)          # past the feed's own second look at them
        monkeypatch.setattr(HubClient, "goal", slow)
        _damage(path)
        until(lambda: asked, "the hub asked", 30)
        stopped_at.append(time.monotonic())

    def ended():
        stopped_at.append(time.monotonic())
        answers.set()                           # the thread a real process would have cut off

    world.run(meanwhile, 90, ended=ended)
    took = stopped_at[1] - stopped_at[0]
    print(f"stopped in {took:.3f} s, {len(asked)} asked")
    assert took < 4 and len(asked) == 1
    monkeypatch.setattr(HubClient, "goal", real)
    world.run(lambda daemon: until(lambda: all(_said(world, g) for g in goals), "all told", 40))
    assert [len(_said(world, g)) for g in goals] == [1] * 6


def test_a_pass_goes_on_where_the_last_one_ended(profile, monkeypatch):
    """Bounded in time, so it must not begin at the same goals again each time –
    with a slow hub the last ones would never be asked about."""
    from types import SimpleNamespace
    from collab.client.hub_client import HubClient, HubError
    from test_a_goal_arrives_once_without_approval import HELD_HERE
    seen, down = [], set()

    def goal(self, goal_id):
        if goal_id in down:
            raise HubError("no answer")
        seen.append(goal_id)
        return {"revision": 1, "state": "active", "stage": "stored", "intake": {"id": "in_1"}, **HELD_HERE}

    monkeypatch.setattr(HubClient, "goal", goal)
    events = [SimpleNamespace(seq=n, body={
        "op": {"kind": "goal.set", "target": {"participant": "p_ann"}},
        "outcome": {"result": "committed", "goal_id": f"g_{n}"}}) for n in range(5, 0, -1)]
    asked, told = set(), []

    def a_pass(reads):
        left = iter([True] * reads)
        rows, whole = goal_delivery.unaccounted(profile, events, set(), asked,
                                                lambda: next(left, False))
        told.extend(row["goal_id"] for row in rows)
        return whole

    assert a_pass(2) is False
    down.add("g_4")
    assert a_pass(9) is False and told == ["g_1", "g_2", "g_3"], "learned before the hub went"
    with pytest.raises(HubError):
        a_pass(9)
    down.clear()
    assert a_pass(9) is True and told == ["g_1", "g_2", "g_3", "g_4", "g_5"] == seen


@pytest.mark.parametrize("where", ["in the same life", "in the next"])
def test_a_full_outbox_keeps_the_debt_until_it_has_room(world, monkeypatch, where):
    """R8C-4: a hub away long enough to leave goals unreported is also what fills
    an outbox. The report was refused there without a word, the debt on disk
    cleared as paid, and the issuers read «stored» for good."""
    from collab.client import operations
    path = goal_delivery.Deliveries(world.profile.dir).path
    monkeypatch.setattr(d.Daemon, "ACCOUNT_AGAIN", 1.0)
    room, goals = operations.MAX_QUEUED, []

    def owed():
        return operations.Outbox(world.profile.dir).meta(d.Daemon.ACCOUNT_KEY)

    def first(daemon):
        goals.append(world.goal("one"))
        until(lambda: _stage(world, goals[0]) == "stored", "the goal held")
        monkeypatch.setattr(operations, "MAX_QUEUED", 0)
        _damage(path)
        until(lambda: daemon._goals_account_at, "a report the outbox did not take", 30)
        time.sleep(2 * d.STATUS_HEARTBEAT)
        assert owed() and daemon._goals_to_account, "taken for paid"
        if where == "in the same life":
            monkeypatch.setattr(operations, "MAX_QUEUED", room)
            until(lambda: _said(world, goals[0]), "the issuer told", 30)
            until(lambda: not owed(), "the debt paid", 10)

    world.run(first, 90)
    monkeypatch.setattr(operations, "MAX_QUEUED", room)
    world.run(lambda daemon: until(lambda: _said(world, goals[0]) and not owed(), "the issuer told", 30))
    assert len(_said(world, goals[0])) == 1


@pytest.mark.parametrize("taken", [True, False])
def test_the_goals_of_a_store_that_still_reads_are_owed_until_they_are_queued(
        daemon, profile, monkeypatch, taken):
    """The same loss by the shorter way: rows that did read, reported at once."""
    from collab.client import operations
    box = _store(profile, ("g_1", "pending"), ("g_2", "uncertain"))
    if not taken:
        monkeypatch.setattr(operations, "MAX_QUEUED", 0)
    monkeypatch.setattr(operations, "_first_attempt", lambda *a: {"state": "queued"})
    monkeypatch.setattr(goal_delivery, "provably_corrupt", lambda exc, path: True)
    daemon._set_aside_goal_store(sqlite3.DatabaseError("malformed"))
    outbox = operations.Outbox(profile.dir)
    assert not box.path.exists()
    assert bool(outbox.meta(d.Daemon.ACCOUNT_KEY)) is not taken
    assert outbox.figures()["queued"] == (2 if taken else 0)


def test_one_read_the_hub_did_not_answer_does_not_cost_a_minute(world, monkeypatch):
    """What made the case of the damaged store above fail once in fifty runs under
    load: the route's certificate changed as the hub was asked, that one read
    was lost, and the next was a minute later. Here it is lost every time."""
    from collab.client.hub_client import HubClient, HubError
    path, real, lost = goal_delivery.Deliveries(world.profile.dir).path, HubClient.goal, []

    def goal(self, goal_id):
        if not lost:
            lost.append(goal_id)
            raise HubError("cannot reach the hub")
        return real(self, goal_id)

    def meanwhile(daemon):
        first = world.goal("one")
        until(lambda: _stage(world, first) == "stored", "the goal held")
        monkeypatch.setattr(HubClient, "goal", goal)
        _damage(path)
        until(lambda: _said(world, first), "the issuer told", 20)
        assert lost

    world.run(meanwhile, 60)


def test_a_hub_that_is_away_is_asked_less_and_less(daemon, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(d.time, "monotonic", lambda: clock[0])
    waits = []
    for _ in range(8):
        daemon._account_later()
        waits.append(daemon._goals_account_at - clock[0])
    assert waits == [3, 6, 12, 24, 48, 60, 60, 60]


@pytest.mark.parametrize("second", ["reads", "does not read", "will not move"])
def test_a_second_damage_does_not_wipe_out_what_the_first_left_owing(
        daemon, profile, monkeypatch, second):
    """R8C-5: the first store's goals waiting for a hub that is away, the fresh
    one is damaged in a page that leaves its goals readable. They were
    reported, and the debt cleared: the first ones' too."""
    from collab.client import operations
    monkeypatch.setattr(operations, "_first_attempt", lambda *a: {"state": "queued"})
    monkeypatch.setattr(goal_delivery, "provably_corrupt", lambda exc, path: True)
    fault, outbox = sqlite3.DatabaseError("malformed"), operations.Outbox(profile.dir)

    def owed():
        import json
        return json.loads(outbox.meta(d.Daemon.ACCOUNT_KEY) or "null")

    box = _store(profile, ("g_1", "pending"))
    box.path.write_bytes(b"this is not a database" * 100)
    daemon._goal_seen = 5
    daemon._set_aside_goal_store(fault)
    first = daemon._goals_to_account
    assert first[2] == 5 and owed() == list(first)

    box = _store(profile, ("g_2", "pending"))
    daemon._goal_seen = 9
    if second == "does not read":
        box.path.write_bytes(b"this is not a database" * 100)
    elif second == "will not move":
        def stuck(root):
            raise PermissionError("no")
        monkeypatch.setattr(goal_delivery, "set_aside", stuck)
    daemon._set_aside_goal_store(fault)
    # Reaching to where the second was found takes in all that came before it.
    assert daemon._goals_to_account[2] == (9 if second == "does not read" else 5)
    assert owed() == list(daemon._goals_to_account)
    assert outbox.figures()["queued"] == (1 if second == "reads" else 0)
