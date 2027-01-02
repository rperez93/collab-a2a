"""R3.1 in the daemon: the clock, what is published, and the view a pass is given.

The pass and the clock are pure and have their own cases (`test_ten_idle_
reviews_call_no_model`, `test_who_reviews_whom_is_one_rule`). Here they run in
whole daemons against a real hub on loopback, the interval shortened by the
test: that a pass asks nothing of anybody, sees a goal that stalled, stays
quiet about one that is promised, and says when it could not see.
"""
from __future__ import annotations

import ast
import sqlite3
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from collab import runtime_settings
from collab.client import capabilities, daemon as d, debate, review_loop, review_wiring
from collab.client.hub_client import HubClient
from collab.protocol import KIND_CHAT, KIND_OP, Envelope
from whole_daemon import World, until

SETTING = "orchestration_review_interval_seconds"


@pytest.fixture
def every(monkeypatch):
    """The interval, as a person would set it but shorter: `every(0.5)`."""
    real, now = runtime_settings.get, {SETTING: 0.5}
    monkeypatch.setattr(runtime_settings, "get", lambda name: now[name] if name in now else real(name))
    monkeypatch.setattr(review_loop, "MIN_INTERVAL", 0.1)
    monkeypatch.setattr(review_wiring, "RETRY_SECONDS", 0.3)
    monkeypatch.setattr(review_wiring, "READS_PER_MINUTE", 600)
    monkeypatch.setattr(review_wiring, "STALE_AFTER", 20)       # a beat is 0.2 s here, not 3
    monkeypatch.setattr(d, "STATUS_HEARTBEAT", 0.2)
    monkeypatch.setattr(d.Daemon, "REVIEW_READS_EVERY", 0.0)
    return lambda value: now.update({SETTING: value})


@pytest.fixture
def world(live_server, tmp_path, every):
    return World(live_server, tmp_path / "cal")


def _quiet_for(world, goal, seconds):
    """The hub's record as it would be had nothing been brought for so long."""
    with world.store._lock:
        for table, column in (("goal_revisions", "created_at"), ("goal_evidence_arrivals", "at"), ("goal_begun", "at")):
            world.store._db.execute(f"UPDATE {table} SET {column}={column}-? WHERE goal_id=?",
                                    (seconds, goal))
        world.store._db.commit()


def _found(daemon):
    last = daemon._review.last
    return [] if last is None else [(f.kind, f.subject, f.condition) for f in last.findings]


def _passes(daemon, more):
    until(lambda: daemon._review is not None, "the review loop")
    target = daemon._review.passes + more
    until(lambda: daemon._review.passes >= target and not daemon._review.last.incomplete,
          f"{more} passes that saw everything")


def test_ten_idle_passes_ask_nobody_and_find_nothing(world, monkeypatch):
    """A goal that is moving, a thread that is, and nothing to say. The module a
    model would be called through is not even loaded. Measured, CPU a pass with
    its file read: 0.5 ms (the plan's bound is 20)."""
    monkeypatch.delitem(sys.modules, "collab.client.reasoner", raising=False)
    asked, inside, cpu = [], [], []
    real_run, real_request = review_wiring.ReviewWiring.run, HubClient._coded

    def run(self, *a, **k):
        inside.append(True)
        before = len(asked)
        try:
            return real_run(self, *a, **k)
        finally:
            inside.pop()
            cpu.append(self.cpu)
            assert len(asked) == before, "a pass made a request"

    def request(self, *a, **k):
        import threading
        if inside:
            asked.append(threading.current_thread().name)
        return real_request(self, *a, **k)

    monkeypatch.setattr(review_wiring.ReviewWiring, "run", run)

    def meanwhile(daemon):
        world.goal("one")
        with HubClient(world.live["base"], "hal-token") as hub:
            hub.send(Envelope(kind=KIND_CHAT, text="pushed 3fa9c1d, tests pass", thread="standup"))
        until(lambda: daemon._review._threads, "the thread")
        _passes(daemon, 10)
        # Itself, and the three whose machines have no reviewer of their own.
        assert daemon._review.last.watched == 4 and _found(daemon) == []

    world.run(meanwhile)
    print(f"\nCPU a pass: median {sorted(cpu)[len(cpu) // 2] * 1e3:.2f} ms, most {max(cpu) * 1e3:.2f} ms")
    assert sorted(cpu)[len(cpu) // 2] < 0.020
    assert "collab.client.reasoner" not in sys.modules


def test_a_goal_that_stopped_moving_is_found_and_a_promised_one_is_left_alone(world):
    def meanwhile(daemon):
        goal = world.goal("one")
        _passes(daemon, 2)
        assert _found(daemon) == []
        _quiet_for(world, goal, 3600)
        until(lambda: _found(daemon) == [("review.finding", goal, "no_evidence")], "the stall found", 20)
        found = daemon._review.last.findings[0]
        with HubClient(world.live["base"], "hal-token") as hub:
            assert found.evidence_revision == hub.goal(goal)["evidence_seq"]
        world.op("cal", "checkpoint.promise", {"goal_id": goal, "revision": 1, "evidence_kind": "test",
                                               "due_in_seconds": 3000})
        until(lambda: _found(daemon) == [], "the promise respected", 20)
        with world.store._lock:
            world.store._db.execute("UPDATE goal_promises SET due_at=due_at-9000, at=at-9000")
            world.store._db.commit()
        until(lambda: _found(daemon) == [("review.finding", goal, "promise_overdue.test")],
              "the promise overdue", 20)

    world.run(meanwhile)


def test_the_stalled_goal_a_hub_lists_last_is_found_behind_the_busy_ones(world, monkeypatch):
    """The hub's page two goals long: nothing has happened to it for an hour, and
    it was the one left out, behind a fresh «reviewed»."""
    from collab.server import goals as listing
    monkeypatch.setattr(listing, "MAX_LISTED", 2)

    def meanwhile(daemon):
        stalled, *busy = (world.goal(f"goal {n}") for n in range(5))
        _quiet_for(world, stalled, 3600)
        with world.store._lock:
            world.store._db.execute("UPDATE goals SET updated_at=updated_at-3600 WHERE goal_id=?", (stalled,))
            world.store._db.commit()
        until(lambda: _found(daemon) == [("review.finding", stalled, "no_evidence")], "the stall found", 20)
        until(lambda: daemon._review.whole, "a whole review", 20)
        assert {stalled, *busy} <= set(daemon._review._goals)

    world.run(meanwhile)


def test_a_goal_its_holder_released_is_nobodys_and_a_finished_one_is_forgotten(world):
    def meanwhile(daemon):
        goal, done = world.goal("one"), world.goal("two")
        _passes(daemon, 1)
        world.op("cal", "goal.release", {"goal_id": goal, "revision": 1})
        until(lambda: _found(daemon) == [("review.finding", goal, "goal_unheld")], "it has no owner", 20)
        assert daemon._review.last.findings[0].coverage == "unheld"
        world.op("hal", "goal.cancel", {"goal_id": done}, expected_revision=1)
        world.op("hal", "goal.cancel", {"goal_id": goal}, expected_revision=1)
        until(lambda: _found(daemon) == [] and not daemon._review._goals, "both forgotten", 20)
        with world.store._lock:                 # one whose events this feed never carried
            world.store._db.execute("UPDATE goals SET state='active' WHERE goal_id=?", (goal,))
            world.store._db.commit()
        until(lambda: goal in daemon._review._goals, "learned of from the list", 20)

    world.run(meanwhile)


def _no_more_passes(daemon):
    """A second and a half with none, three of the intervals it had. One that had
    begun may still end first, and on a busy machine that is not at once."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        before = daemon._review.passes
        time.sleep(1.5)
        if daemon._review.passes == before:
            return
    raise AssertionError("it went on reviewing")


def test_the_interval_is_applied_live_and_off_is_published_at_once(world, every):
    def published():
        row = world.store.capability_rows().get(world.people["cal"].id) or {}
        return (row.get("doc") or {}).get("review")

    def meanwhile(daemon):
        until(lambda: published() == "periodic", "«I review» published")
        _passes(daemon, 1)
        every(0)
        # Well inside the 15 s of the ordinary round.
        until(lambda: published() == "off", "«off» published", 5)
        _no_more_passes(daemon)
        every(0.5)
        until(lambda: published() == "periodic", "«I review» again", 5)
        _passes(daemon, 1)
        every(900)
        _no_more_passes(daemon)

    world.run(meanwhile)


@pytest.mark.parametrize("read", ["the goals", "who reviews whom"])
def test_a_stop_does_not_wait_for_what_the_review_asks_the_hub(world, monkeypatch, read):
    """It was 16.1 s with a hub that dripped, and `collab kill` waits for five."""
    from collab.client import light_http
    asked, answers, at = [], threading.Event(), []

    def slow(real):
        def ask(*args, **kwargs):
            if any(isinstance(a, str) and a.endswith("/goals" if read == "the goals" else "/review") for a in args):
                asked.append(1)
                answers.wait(20)
            return real(*args, **kwargs)
        return ask

    monkeypatch.setattr(HubClient, "_bounded_get", slow(HubClient._bounded_get))
    monkeypatch.setattr(light_http, "get_json", slow(light_http.get_json))

    def meanwhile(daemon):
        until(lambda: asked, "the hub asked", 20)
        at.append(time.monotonic())

    def ended():
        at.append(time.monotonic())
        answers.set()

    world.run(meanwhile, ended=ended)
    assert at[1] - at[0] < 4, f"the stop took {at[1] - at[0]:.1f} s"


def test_a_hub_that_stops_answering_leaves_the_view_incomplete_and_nothing_raised(
        world, monkeypatch):
    """Half a view must not call a goal stalled: its report may be in the half
    that is missing."""
    from collab.client.hub_client import HubError
    monkeypatch.setattr(review_wiring, "STALE_AFTER", 4)

    def meanwhile(daemon):
        goal = world.goal("one")
        _passes(daemon, 1)
        _quiet_for(world, goal, 3600)
        until(lambda: _found(daemon), "the stall found", 20)
        with monkeypatch.context() as away:
            def no_answer(self, goal_id):
                raise HubError("no answer")
            away.setattr(HubClient, "goal", no_answer)
            away.setattr(HubClient, "_bounded_get", lambda self, *a, **k: no_answer(self, ""))
            until(lambda: daemon._review.last.incomplete, "the view called incomplete", 20)
            assert _found(daemon) == []
        until(lambda: _found(daemon), "seen again", 20)

    world.run(meanwhile)


# -- piece by piece: what a whole daemon cannot be made to show quickly ---------------

HERE = "m_00000000000000aa"


def _wiring(tmp_path, *people, every=60.0, **snapshot):
    """A wiring for the first of `people`: (id, connected, review)."""
    capabilities._write(tmp_path / capabilities.CACHE, {"roster_rev": 3, "participants": {
        pid: {"id": pid, "capabilities": {"orchestration": 1, "review": review}}
        for pid, _, review in people}})
    wiring = review_wiring.ReviewWiring(people[0][0], tmp_path)
    wiring.tune(every, 0.0)
    _list(wiring, at=59.0)
    return wiring, {"mode": "shared", "roster_rev": 3, "participants": [
        {"id": pid, "machine_id": HERE, "present": here} for pid, here, _ in people], **snapshot}


def _list(wiring, *goals, at):
    wiring.read_list(lambda: {"goals": list(goals)}, lambda: at, lambda: 0.0)


TWO = (("p_ann", True, "periodic"), ("p_bob", True, "off"))


def _op(kind, goal, result="committed"):
    return Envelope(kind=KIND_OP, sender="x", seq=1, body={
        "op": {"kind": kind, "body": {"goal_id": goal}}, "outcome": {"result": result, "goal_id": goal}})


def _record(goal, holder="p_bob", **extra):
    return {"id": goal, "state": "active", "stage": "", "holder": holder, "evidence_seq": 7,
            "revision_at": 1000.0, "evidence_at": None, "updated_at": 1000.0, "promises": [],
            "objective": "x" * 100_000, **extra}


def test_who_counts_as_a_reviewer_is_what_it_publishes_and_whether_it_is_here(tmp_path):
    wiring, snapshot = _wiring(tmp_path, ("p_ann", True, "periodic"), ("p_bob", True, "off"),
                               ("p_cal", False, "periodic"), ("p_dee", True, "periodic"))
    view, _ = wiring.view(snapshot, live=True, now=1.0, wall=1.0)
    assert {m.id: m.reviews for m in view.members} == {
        "p_ann": True, "p_bob": False, "p_cal": False, "p_dee": True}
    assert view.reachable == {"p_ann": True, "p_bob": True, "p_cal": False, "p_dee": True}
    # A hub that does not say who is present says who has a feed open, and a
    # closed one is then «cannot tell»: it is no rule of ours to make.
    older = [{"id": p["id"], "machine_id": HERE, "connected": p["present"]} for p in snapshot["participants"]]
    view, _ = wiring.view({**snapshot, "participants": older}, live=True, now=1.0, wall=1.0)
    assert view.reachable["p_cal"] is None and view.reachable["p_dee"] is True
    assert [m.id for m in view.members if m.reviews] == ["p_ann", "p_dee"]
    single, _ = wiring.view({**snapshot, "mode": "single", "orchestrator_id": "p_dee"},
                            live=True, now=1.0, wall=1.0)
    assert (single.mode, single.orchestrator) == ("single", "p_dee")


@pytest.mark.parametrize("why", ["the feed is down", "the roster moved on", "no roster", "an old list"])
def test_a_view_that_is_not_whole_says_so(tmp_path, why):
    wiring, snapshot = _wiring(tmp_path, *TWO)
    if why == "the roster moved on":
        snapshot["roster_rev"] = 4
    elif why == "no roster":
        snapshot = {}
    now = 180.0 if why == "an old list" else 60.0
    found = wiring.run(snapshot, live=why != "the feed is down", now=now, wall=5000.0)
    assert found.incomplete and found.findings == ()
    assert wiring.schedule.due(now + review_wiring.RETRY_SECONDS), "a whole interval lost"


def test_the_list_is_read_once_an_interval_and_between_two_only_what_moved(tmp_path):
    """And the person's own `collab goal` keeps its room in the hub's count."""
    wiring, _ = _wiring(tmp_path, *TWO)
    assert not wiring.list_due(118.0) and wiring.list_due(119.0)
    wiring.note(_op("goal.set", "g_1"))
    wiring.note(_op("goal.progress", "g_2", "noted"))
    assert wiring.to_read(60.0) == ["g_2", "g_1"]
    wiring.read(["g_2", "g_1"], _record, lambda: 60.0, ())
    assert wiring.to_read(60.0) == [] and sorted(wiring._goals) == ["g_1", "g_2"]
    assert "objective" not in wiring._goals["g_1"], "a goal's words are kept for nothing"
    for n in range(40):
        wiring.note(_op("goal.set", f"g_{n}"))
    assert len(wiring.to_read(61.0)) == review_wiring.READS_PER_MINUTE - 2
    assert len(wiring.to_read(120.0)) == review_wiring.READS_PER_MINUTE, "a minute on, all of them again"
    _list(wiring, _record("g_5"), at=121.0)
    assert list(wiring._goals) == ["g_5"] and wiring.to_read(121.0) == [], "the list has them all"
    wiring.tune(0, 122.0)
    assert not wiring.list_due(9999.0) and wiring.to_read(9999.0) == []


@pytest.mark.parametrize("how", ["one goal", "the list"])
def test_what_happens_while_a_goal_is_read_is_news_still(tmp_path, how):
    wiring, snapshot = _wiring(tmp_path, *TWO)

    def fetch(goal="g_1"):
        wiring.note(_op("goal.progress", "g_1", "noted"))
        return _record(goal) if how == "one goal" else {"goals": [_record(goal)]}

    if how == "one goal":
        wiring.read(["g_1"], fetch, lambda: 59.0, ())
    else:
        wiring.read_list(fetch, lambda: 59.0, lambda: 0.0)
    assert wiring.to_read(59.0) == ["g_1"]
    found = wiring.run(snapshot, live=True, now=60.0, wall=5000.0)
    assert found.incomplete, "raised from a record known to be behind"


def _pages(goals, size):
    """A hub's `fetch` over these goals, `size` a page; and what it was asked."""
    asked = []

    def fetch(*after):
        asked.append(after)
        start = next((n + 1 for n, g in enumerate(goals) if g["id"] == after[1]), 0) if after else 0
        page = goals[start:start + size]
        more = start + size < len(goals)
        return {"goals": page, "more": more, "next": {"at": 1.0, "id": page[-1]["id"]} if more else None}
    return fetch, asked


def test_a_list_cut_short_is_read_on_and_the_stalled_goal_is_found(tmp_path):
    """The newest first, the one cut is the one nothing happens to (R10C-3)."""
    wiring, snapshot = _wiring(tmp_path, *TWO)
    goals = [_record(f"g_{n}", revision_at=4990.0, updated_at=4990.0) for n in range(9)] + [_record("g_stalled")]
    fetch, asked = _pages(goals, 3)
    wiring.read_list(fetch, lambda: 60.0, lambda: 0.0)
    assert len(asked) == 4
    found = wiring.run(snapshot, live=True, now=60.0, wall=5000.0)
    assert [f.subject for f in found.findings] == ["g_stalled"] and wiring.whole


def test_a_page_of_goals_this_reader_may_not_read_does_not_end_the_reading(tmp_path):
    """It looked like a hub that had stopped moving: the goal after it was never seen, and the pass was cut."""
    wiring, snapshot = _wiring(tmp_path, *TWO)
    ours = _record("g_stalled")
    pages = {(): ([_record("g_0", revision_at=4990.0, updated_at=4990.0)], (3.0, "g_0")), (3.0, "g_0"): ([], (2.0, "g_1")),
             (2.0, "g_1"): ([], (1.0, "g_2")), (1.0, "g_2"): ([ours], None)}

    def fetch(*after):
        goals, onward = pages[after]
        return {"goals": goals, "more": onward is not None, "next": onward and dict(zip(("at", "id"), onward))}
    wiring.read_list(fetch, lambda: 60.0, lambda: 0.0)
    found = wiring.run(snapshot, live=True, now=60.0, wall=5000.0)
    assert [f.subject for f in found.findings] == ["g_stalled"] and wiring.whole


@pytest.mark.parametrize("hub", ["an older one", "more than the pages", "the same page for ever"])
def test_a_list_not_read_to_its_end_raises_what_it_has_and_reviews_nobody(tmp_path, hub):
    wiring, snapshot = _wiring(tmp_path, *TWO)
    goals = [_record(f"g_{n}") for n in range(30)]
    fetch, asked = _pages(goals, 2)
    if hub == "an older one":
        answer = lambda *after: asked.append(after) or {"goals": goals[:2], "more": True}
    elif hub == "the same page for ever":
        answer = lambda *after: fetch()
    else:
        answer = fetch
    wiring.read_list(answer, lambda: 60.0, lambda: 0.0)
    assert len(asked) == {"an older one": 1, "more than the pages": review_wiring.PAGES}.get(hub, 2)
    found = wiring.run(snapshot, live=True, now=60.0, wall=5000.0)
    assert found.findings and not found.incomplete, "what it does see is still raised"
    assert wiring.reviewed_at is None and wiring.figures(60.0, 5000.0, 0)["complete"] is False


def test_a_thousand_open_goals_cost_a_pass_a_few_milliseconds(tmp_path):
    """And two megabytes. Every one of them quiet, and all of them ours."""
    import tracemalloc
    wiring, snapshot = _wiring(tmp_path, *TWO)
    fetch, _ = _pages([{**_record(f"g_{n}"), "revision_at": 4990.0} for n in range(review_wiring.MAX_GOALS)], 200)
    tracemalloc.start()
    wiring.read_list(fetch, lambda: 60.0, lambda: 0.0)
    held = tracemalloc.get_traced_memory()[0] / 1024 / 1024
    tracemalloc.stop()
    spent = []
    for n in range(5):
        wiring.run(snapshot, live=True, now=60.0 + n, wall=5000.0)
        spent.append(wiring.cpu * 1000)
    print(f"\n{held:.1f} MiB held, {min(spent):.1f} ms a pass")
    assert len(wiring._goals) == 1000 and wiring.whole
    assert held < 4 and min(spent) < 40


@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.parametrize("how", ["one goal", "the list"])
def test_a_pass_during_the_read_does_not_judge_the_record_it_replaces(tmp_path, how, fails):
    """The read and the pass begin on the same beat, so at each interval they
    overlap. The holder had promised evidence, and was asked why it shows none."""
    wiring, snapshot = _wiring(tmp_path, *TWO)
    _list(wiring, _record("g_1"), at=59.0)
    wiring.note(_op("checkpoint.promise", "g_1", "noted"))
    during, promised = [], _record("g_1", promises=[
        {"evidence_kind": "test", "due_at": 9000.0, "kept": False, "overdue": False}])

    def fetch(goal="g_1"):
        during.append(wiring.run(snapshot, live=True, now=60.0, wall=5000.0))
        if fails:
            raise OSError("no answer")
        return promised if how == "one goal" else {"goals": [promised]}

    try:
        if how == "one goal":
            wiring.read(["g_1"], fetch, lambda: 60.0, ())
        else:
            wiring.read_list(fetch, lambda: 60.0, lambda: 0.0)
    except OSError:
        assert fails
    assert during[0].incomplete and not during[0].findings
    assert wiring.reviewed_at is None and not wiring._reading
    after = wiring.run(snapshot, live=True, now=61.0, wall=5000.0)
    assert after.incomplete is fails and not after.findings


def test_a_list_that_did_not_come_forgets_nothing_that_moved(tmp_path):
    wiring, _ = _wiring(tmp_path, *TWO)
    wiring.note(_op("goal.set", "g_1"))

    def no_answer():
        wiring.note(_op("goal.set", "g_2"))
        raise OSError("no answer")

    with pytest.raises(OSError):
        wiring.read_list(no_answer, lambda: 1.0, lambda: 1.0)
    assert wiring.to_read(60.0) == ["g_2", "g_1"]


def test_a_goal_of_somebody_elses_that_moved_does_not_hold_up_the_pass(tmp_path):
    wiring, snapshot = _wiring(tmp_path, ("p_ann", True, "periodic"), ("p_bob", True, "off"),
                               ("p_far", True, "periodic"))
    snapshot["participants"][2]["machine_id"] = "m_00000000000000bb"
    _list(wiring, _record("g_ours"), _record("g_far", holder="p_far"), at=59.0)
    wiring.note(_op("goal.progress", "g_far", "noted"))
    assert not wiring.run(snapshot, live=True, now=60.0, wall=5000.0).incomplete
    wiring.note(_op("goal.progress", "g_ours", "noted"))
    assert wiring.run(snapshot, live=True, now=60.0, wall=5000.0).incomplete


@pytest.mark.parametrize("holder", ["there", "released", "removed", "removed, still on the roster",
                                    "not on the roster"])
def test_the_goals_that_hold_a_pass_up_are_the_ones_it_would_raise(tmp_path, holder):
    """Asked in two places, and one of them did not know of a holder who is gone."""
    people = (*((f"p_{n}", True, "periodic") for n in ("ann", "cal", "dee")), ("p_bob", True, "off"))
    goals = [_record(f"g_{n}", state="active", **({"holder": None} if holder == "released" else {}))
             for n in range(12)]
    raised = []
    for me in people[:3]:
        home = tmp_path / me[0]
        home.mkdir()
        wiring, snapshot = _wiring(home, me, *(p for p in people if p != me))
        if holder.startswith("removed"):
            cache = capabilities.cached(home)
            cache["participants"]["p_bob"] = {"id": "p_bob", "state": "withdrawn", "capabilities": None}
            capabilities._write(home / capabilities.CACHE, cache)
        if holder in ("removed", "not on the roster"):
            snapshot["participants"] = [p for p in snapshot["participants"] if p["id"] != "p_bob"]
        _list(wiring, *goals, at=59.0)
        found = {f.subject for f in wiring.run(snapshot, live=True, now=60.0, wall=5000.0).findings}
        mine, reviewers = wiring._ours()
        assert found == {g["id"] for g in goals if wiring._concerns_us(g, mine, reviewers)}
        assert bool(wiring.holders) is (holder == "there"), "a finding waits for a holder's reviewer"
        raised += sorted(found)
    assert sorted(raised) == sorted(g["id"] for g in goals), "each of them by exactly one"


def test_the_hubs_clock_decides_how_old_a_goal_is(tmp_path):
    """Ten minutes out, a machine would call every goal stalled, or none."""
    wiring, snapshot = _wiring(tmp_path, *TWO)
    _list(wiring, _record("g_1"), at=59.0)
    wall = 1000.0 + 3600                                     # ours is an hour ahead
    wiring.read_list(lambda: {"goals": [_record("g_1")], "served_at": 1060.0}, lambda: 59.0, lambda: wall)
    assert wiring.run(snapshot, live=True, now=60.0, wall=wall).findings == ()
    wiring.note_clock({}, {"server_time": 3600.0}, wall)
    assert wiring.offset == 3600.0 - wall
    assert [f.condition for f in wiring.run(snapshot, live=True, now=61.0, wall=wall).findings] == ["no_evidence"]
    # A 304 HAS NO BODY, and its `Date` is anybody's on the way: through the shared proxy there are two. HELD UNTIL NOW: that the header is taken, to two seconds.
    for date in ("Thu, 01 Jan 1970 06:00:00 GMT", "Thu, 01 Jan 1970 01:00:00 GMT, Thu, 01 Jan 1970 01:00:01 GMT", "nonsense"):
        wiring.note_clock({"date": date}, None, wall)
        assert wiring.offset == 3600.0 - wall


def _say(seq, who, text, thread="t", room="general", at=1000.0, **extra):
    from datetime import datetime, timezone
    return Envelope(kind=KIND_CHAT, sender=who, sender_id=who, seq=seq, text=text, thread=thread,
                    room=room, ts=datetime.fromtimestamp(at, timezone.utc).isoformat(), **extra)


THREE = (("p_ann", True, "periodic"), ("p_bob", True, "off"), ("p_cal", True, "off"))


def test_a_thread_waiting_for_an_answer_is_found_when_its_time_comes_and_then_let_be(tmp_path):
    """Nothing new arrives to say that a message has waited ten minutes."""
    wiring, snapshot = _wiring(tmp_path, *THREE)
    wiring.note(_say(1, "p_bob", "shall we ship?"))
    wiring.note(_say(2, "p_cal", "is the migration tested?"))
    assert wiring.run(snapshot, live=True, now=60.0, wall=1100.0).findings == ()
    found = wiring.run(snapshot, live=True, now=120.0, wall=1000.0 + debate.UNANSWERED_AFTER)
    # Keyed by the message that waits, not by where the thread began (R10C-2).
    assert [(f.subject, f.condition, f.evidence_revision) for f in found.findings] == [
        ("t", "debate_unanswered", 2)]
    assert wiring.view(snapshot, live=True, now=180.0, wall=9000.0)[1] == [], "read again for nothing"
    wiring.note(_say(3, "p_bob", "yes, in #12"))
    assert wiring.view(snapshot, live=True, now=180.0, wall=9000.0)[1] == ["t"]


def test_a_thread_is_keyed_by_its_first_message_when_only_its_tail_is_held(tmp_path):
    wiring, snapshot = _wiring(tmp_path, *THREE)
    for n in range(1, review_wiring.MESSAGES_A_THREAD + 60):
        wiring.note(_say(n, "p_bob" if n % 2 else "p_cal", f"no, it is not so, for reason {n}"))
    found = wiring.run(snapshot, live=True, now=60.0, wall=1001.0).findings
    assert [(f.condition, f.evidence_revision) for f in found] == [("debate_exchanges", 1)]


def test_a_pass_that_left_threads_unread_is_not_when_anybody_was_reviewed(tmp_path):
    wiring, snapshot = _wiring(tmp_path, *TWO)
    for n in range(300):
        wiring.note(_say(n + 1, "p_bob", "done", thread=f"t{n}"))
    passes = 0
    while wiring.reviewed_at is None:
        assert not wiring.run(snapshot, live=True, now=60.0 + passes, wall=1000.0).incomplete
        passes += 1
        assert wiring.figures(60.0, 1000.0, 0)["complete"] is (wiring._left == 0), wiring._left
    assert passes == 300 // review_wiring.THREADS_A_PASS and wiring._left == 0


def test_a_thread_waits_its_turn_however_many_others_move(tmp_path):
    """Newest first, somebody who kept posting kept it from ever being read."""
    wiring, snapshot = _wiring(tmp_path, *TWO)
    seq = 1
    wiring.note(_say(seq, "p_bob", "is anybody there?", thread="old", at=1000.0))
    for n in range(4):
        for k in range(review_wiring.THREADS_A_PASS * 2):
            seq += 1
            wiring.note(_say(seq, "p_bob", "done", thread=f"loud{k}", at=1000.0))
        wiring.run(snapshot, live=True, now=60.0 + n, wall=1000.0)
        assert wiring._threads["old"].read_to == 1
    assert wiring._left, "there were always more than a pass reads"


def test_a_private_thread_is_never_named_to_the_session(tmp_path):
    wiring, _ = _wiring(tmp_path, *THREE)
    wiring.note(_say(1, "p_bob", "between us?", to_id="p_ann", to="ann"))
    assert not wiring._threads
    wiring.note(_say(2, "p_bob", "who is leaving?", thread="layoffs", room="leads"))
    wiring.note(_say(3, "p_bob", "who is leaving?", thread="layoffs", room="other"))
    assert len(wiring._threads) == 2 and not any("layoffs" in label for label in wiring._threads)


def test_what_is_kept_of_threads_and_goals_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(review_wiring, "MAX_CHARS", 50_000)
    wiring, _ = _wiring(tmp_path, *THREE)
    for n in range(1, 2000):
        wiring.note(_say(n, "p_bob", "y" * 5000, thread=f"t{n % 700}"))
        wiring.note(_op("goal.set", f"g_{n}"))
    assert len(wiring._moved) == review_wiring.MAX_GOALS
    _list(wiring, *(_record(f"g_{n}") for n in range(1300)), at=1.0)
    assert len(wiring._goals) == review_wiring.MAX_GOALS and wiring._cut
    kept = sum(len(m["text"]) for t in wiring._threads.values() for m in t.messages)
    assert kept == wiring._chars <= 50_000


def test_a_busy_session_of_eight_is_looked_over_in_a_few_milliseconds(tmp_path):
    """Eight participants, a goal each, fifty threads of two hundred messages, all
    of them new since the last pass – what only the first after a start meets.
    Taken in shares, seconds apart, until all are read. Measured, CPU, the
    capabilities file read each time: at most 8-10 ms a pass (88 in one go),
    and 0.2 ms once nothing is new."""
    people = [(f"p_{n}", True, "periodic" if n % 2 == 0 else "off") for n in range(8)]
    wiring, snapshot = _wiring(tmp_path, *people)
    seq = 0
    goals = [_record(f"g_{n}", holder=f"p_{n}", evidence_at=4990.0) for n in range(8)]
    for turn in range(200):
        for thread in range(50):
            seq += 1
            wiring.note(_say(seq, f"p_{turn % 8}", f"point {turn}: see src/collab/a.py:{seq} and what follows",
                             thread=f"t{thread}", at=4000.0))
    now, busy = 60.0, []
    while True:
        _list(wiring, *goals, at=now)
        assert wiring.schedule.due(now) and not wiring.run(snapshot, live=True, now=now, wall=5000.0).incomplete
        busy.append(wiring.cpu)
        if not wiring._left:
            break
        now += review_wiring.RETRY_SECONDS
        assert len(busy) < 20
    assert all(t.looked for t in wiring._threads.values())
    assert not wiring.run(snapshot, live=True, now=now + 60, wall=5000.0).incomplete
    print(f"\n{len(busy)} passes, most {max(busy) * 1e3:.1f} ms; nothing new {wiring.cpu * 1e3:.2f} ms")
    assert sorted(busy)[len(busy) // 2] < 0.020 and wiring.cpu < 0.020


def test_the_wiring_has_no_path_to_a_model():
    """As `test_the_pass_has_no_path_to_a_model_at_all` holds for what it is built on."""
    forbidden = {"reasoner", "subprocess", "socket", "httpx", "urllib", "asyncio", "worker_runtime",
                 "hub_client", "light_http", "requests", "os", "worker"}
    imported = set()
    for node in ast.walk(ast.parse(Path(review_wiring.__file__).read_text())):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported |= {(node.module or "").split(".")[-1]} | {alias.name for alias in node.names}
    assert not imported & forbidden, sorted(imported & forbidden)


def test_a_waiting_question_has_one_key_wherever_the_readers_record_of_the_thread_begins(tmp_path):
    """Review R10C-2, reproduced with whole daemons: a thread of 8 whose last
    message asks; the reviewer asks; 1,996 other lines; a restart, after which
    the reviewer's record of the thread began at message 5 and not 1. The key
    had been the thread's first message AS THIS READER HOLDS IT, so the same
    sentence about the same message went to the same participant again at
    revision 5, and the hub took it as new evidence. The waiting message names
    itself: one key, whatever the reader still holds."""
    def asked(first):
        wiring, snapshot = _wiring(tmp_path / str(first), *THREE)
        for n in range(first, 8):
            wiring.note(_say(n, "p_bob" if n % 2 else "p_cal", f"noted, point {n}"))
        wiring.note(_say(8, "p_bob", "which branch did it land on?"))
        found = wiring.run(snapshot, live=True, now=60.0, wall=1000.0 + debate.UNANSWERED_AFTER).findings
        return {(f.subject, f.condition, f.evidence_revision) for f in found if f.condition == "debate_unanswered"}
    for first in (1, 5):
        (tmp_path / str(first)).mkdir()
    assert asked(1) == asked(5) == {("t", "debate_unanswered", 8)}


def test_a_pointer_said_again_after_its_first_saying_left_the_window_is_not_new(tmp_path):
    """The same finding while running, with no restart: message 1 cites #12,
    message 250 repeats it. The wiring hands the detector 200 messages, so the
    first saying was gone and the repeat counted as new evidence – the key
    went from 1 to the repeat's seq. What leaves the window is remembered."""
    wiring, snapshot = _wiring(tmp_path, *THREE)
    wiring.note(_say(1, "p_bob", "the answer is in #12"))
    looks = []
    for n in range(2, review_wiring.MESSAGES_A_THREAD + 120):
        text = "as I said, it is in #12" if n == 250 else f"no, it is not so, for reason {n}"
        wiring.note(_say(n, "p_bob" if n % 2 else "p_cal", text))
        if n in (150, 240, 251, 300):
            at = 60.0 * (1 + len(looks))
            _list(wiring, at=at - 1.0)                  # a list read just before, so the pass is whole
            found = wiring.run(snapshot, live=True, now=at, wall=1001.0).findings
            looks.append({f.evidence_revision for f in found if f.condition == "debate_exchanges"})
    assert looks == [{1}, {1}, {1}, {1}], looks
    thread = wiring._threads["t"]
    assert thread.moved == 1 and "#12" in thread.cited
    assert not any(f.about.floor_keyed for f in found), "a pointer was cited: the key is not a floor"


def test_a_peers_evidence_of_any_size_costs_its_ids_and_no_more(tmp_path):
    """Review R10C-1: the wiring kept `body.evidence[:16]` WHOLE and counted the
    text alone. The hub caps a chat's text, not its body: sixty «hi» with a
    2 MB evidence item each were all accepted, and the daemon held 114 MiB
    while its own count said 120 characters – and again after every restart.
    Only an item's id is read; only that is kept, cut, and counted."""
    import resource
    import sys
    wiring, _ = _wiring(tmp_path, *THREE)
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    for n in range(1, 61):
        wiring.note(_say(n, "p_bob", "hi", thread=f"t{n}", body={"evidence": [
            {"id": "e" * 500, "pad": "x" * 2_000_000}, "not a record", {"id": 7}, *({"id": f"i{k}"} for k in range(40))]}))
    kept = [m for t in wiring._threads.values() for m in t.messages]
    assert len(kept) == 60
    for message in kept:
        items = message["body"]["evidence"]
        assert len(items) <= 16 and all(set(i) == {"id"} and len(i["id"]) <= 80 for i in items)
    held = sum(len(m["text"]) + sum(len(i["id"]) for i in m.get("body", {}).get("evidence", [])) for m in kept)
    assert wiring._chars == held, "what is kept is what is counted"
    assert sum(sys.getsizeof(i["id"]) for m in kept for i in m["body"]["evidence"]) < 200_000
    # 120 MB went through; almost none of it stayed (114 MiB did, before).
    grown = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before) / 1024
    assert grown < 40, f"{grown:.0f} MiB"
