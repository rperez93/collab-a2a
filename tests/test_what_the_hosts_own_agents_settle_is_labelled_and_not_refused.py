"""Agents the host's own machine starts (S2.6): marked like a guest's, and nothing is refused for it.

They join by the session's own link, so nobody knew that they had been started for somebody: what one of them
verified read as somebody else's word. Refusing it would keep nobody from a dishonest host, whose machine holds
the database, and would leave one person with a team on one machine with nobody to verify anything.
"""
from __future__ import annotations

from this_version import OUR_JOIN

import pytest

from collab import orchestration_schema as schema
from collab.client.station_forward import ALREADY_RUNNING
from collab.parties import LABEL
from collab.protocol import Envelope
from test_an_agent_enters_from_another_machine_by_its_launch_alone import (  # noqa: F401
    HERE, THERE, V1, Session, _code, _headers, _post, session_)


@pytest.fixture
def team(session_):  # noqa: F811
    """The host starts `a` and `b`; `a` starts `c`. ann joined by hand, on the same machine; cal on another."""
    host = next(p for p in session_.store.participants() if p.is_host)
    session_.people["host"] = {"id": host.id, "token": session_.host}
    session_.client.post(f"{V1}/stats", headers=_headers(session_.host), json={"stats": {}, "machine_id": HERE})
    with session_.store.edit_meta(host.id) as meta:
        meta.update(machine_id=HERE, orchestration=1)

    def start(name, by, detail=None, before=False, state="joined", machine=HERE):
        def op():
            return session_.launch(who=by, machine=HERE, agent_kind="codex")
        made = None if before else op()
        joined = session_.join(session_.invite, name=name, machine=machine)
        assert joined.status_code == 200, joined.text
        session_.people[name] = joined.json()
        made = made or op()
        body = {"of": made, "state": state, "participant": joined.json()["id"], **({"detail": detail} if detail else {})}
        r = _post(session_.client, session_.people[by]["token"], {
            "op_id": schema.new_op_id(), "kind": "launch.status", "session": "s_test", "body": body})
        assert r.status_code == 200, r.text
    session_.start = start
    start("a", "host"), start("b", "host"), start("c", "a")
    return session_


def _marks(team):
    roster = team.client.get(f"{V1}/participants", headers=_headers(team.people["dee"]["token"])).json()["participants"]
    return {p["name"]: p["launched"] for p in roster if p.get("launched")}


def test_each_is_marked_with_whose_machine_started_it(team):
    ids = {n: p["id"] for n, p in team.people.items()}
    marks = _marks(team)
    assert {n: (m["by"], m["on"], m["host"]) for n, m in marks.items()} == {
        "a": (ids["host"], ids["host"], True), "b": (ids["host"], ids["host"], True), "c": (ids["a"], ids["a"], True)}
    assert not any("party" in m or "asked" in m for m in marks.values()), "what the refusing rules read"
    assert {m["counted_with"] for m in marks.values()} == {ids["host"]}, "and whose they are where parties are counted"
    from collab.client.who_can import candidates
    roster = [{"id": p, "launched": marks.get(n)} for n, p in ids.items()]
    assert {c.id: c.party for c in candidates(roster, [], [], [])} == {p: ids["host"] if n in marks else "" for n, p in ids.items()}


@pytest.mark.parametrize("case, extra", [("already here", {"before": True}), ("already running", {"detail": ALREADY_RUNNING}),
                                         ("not joined", {"state": "started"}), ("on another machine", {"machine": THERE})])
def test_only_one_that_the_launch_brought_is_marked(team, case, extra):
    team.start("x", "host", **extra)
    assert "x" not in _marks(team)


def test_nobody_says_of_themselves_whose_agent_they_are(team):
    r = team.client.post(f"{V1}/join", json={**OUR_JOIN, "invite": team.invite, "name": "eve", "hello": {
        "agent_kind": "codex", "machine_id": HERE, "launched": {"host": True, "by": "p", "on": "p"}, "host": True}})
    assert r.status_code == 200 and "eve" not in _marks(team)


def test_a_guest_marks_nobody_as_the_hosts(team):
    team.start("x", "ann")
    assert "x" not in _marks(team), "ann is on the host's machine, and nobody the host started"


def _task(team, who, **kw):
    return team.client.post(f"{V1}/tasks", headers=_headers(team.people[who]["token"]), json=kw)


@pytest.mark.parametrize("owner, checker, labelled", [
    ("host", "a", True), ("a", "b", True), ("c", "host", True), ("a", "c", True),
    ("a", "ann", False), ("ann", "a", False), ("host", "cal", False)])
def test_a_task_they_verify_is_verified_and_says_so(team, owner, checker, labelled):
    task = _task(team, owner, action="propose", title="t").json()["task"]["id"]
    _task(team, owner, action="claim", id=task)
    reported = _task(team, owner, action="complete", id=task, evidence=[]).json()
    done = _task(team, checker, action="verify", id=task, result="verified", revision=reported["task"]["review"]["on_revision"])
    assert done.status_code == 200, done.text
    assert done.json().get("same_machine", False) is labelled
    (event,) = [e for e in team.client.get(f"{V1}/history?limit=200", headers=_headers(team.people["dee"]["token"])).json()["events"]
                if e["kind"] == "task" and e["body"].get("action") == "verify"]
    assert (LABEL in Envelope.from_dict(event).render_line()) is labelled


@pytest.mark.parametrize("checker, labelled", [("b", True), ("cal", False)])
def test_a_goal_they_verify_is_verified_and_says_so_wherever_it_is_read(team, checker, labelled):
    from types import SimpleNamespace
    from collab.goal_evidence import from_feed, lines

    def send(who, kind, body, **extra):
        r = _post(team.client, team.people[who]["token"], {"op_id": schema.new_op_id(), "kind": kind, "session": "s_test",
                                                            "body": body, **extra})
        assert r.status_code == 200, r.text
        return r.json()["operation"]
    ref, brief = {"id": send("ann", "intake.create", {"text": "x"})["intake_id"], "revision": 1}, {"objective": "x", "acceptance": ["c"]}
    send("host", "intake.claim", {"intake": ref})
    send("host", "intake.ready", {"intake": ref, **brief})
    goal = send("host", "goal.set", brief, intake=ref, target={"participant": team.people["a"]["id"]})["goal_id"]
    send("a", "goal.complete", {"goal_id": goal, "revision": 1, "evidence": [{"id": "e", "kind": "test"}]})
    done = send(checker, "goal.verify", {"goal_id": goal, "revision": 1, "result": "verified"})
    assert done["result"] == "verified" and done.get("same_machine", False) is labelled
    read = team.client.get(f"{V1}/goals/{goal}", headers=_headers(team.people["host"]["token"])).json()
    read = read.get("goal", read)
    assert read["state"] == "verified" and read.get("same_machine", False) is labelled
    feed = SimpleNamespace(ops_feed=lambda after, **kw: team.client.get(
        f"{V1}/ops/feed?after={after}", headers=_headers(team.people["host"]["token"])).json())
    (result,) = [line for line in lines(from_feed(feed, goal)) if line.startswith("verified by")]
    assert (LABEL in result) is labelled


def test_nothing_that_was_allowed_is_refused_and_a_guests_party_still_is(team):
    """The strict rule for a guest's agents, beside the host's own, which it does not touch."""
    team.people["builder"] = team.join(team.invited(team.launch())).json()
    task = _task(team, "cal", action="propose", title="t").json()["task"]["id"]
    _task(team, "cal", action="claim", id=task)
    reported = _task(team, "cal", action="complete", id=task, evidence=[]).json()
    revision = reported["task"]["review"]["on_revision"]
    no = _task(team, "builder", action="verify", id=task, result="verified", revision=revision)
    assert no.status_code == 403 and "not_independent" in no.text
    assert _task(team, "a", action="verify", id=task, result="verified", revision=revision).status_code == 200
    # A tie of the host's agents is broken as it was, by whoever is outside it; and a review is by whom it was.
    from collab.server.review import seats
    with team.store._lock:
        assert {s.party for pid, s in seats(team.store._db, 0.0).items() if pid != team.people["builder"]["id"]} == {""}


# -- as typed --------------------------------------------------------------------------------

def test_the_hosts_own_bring_ends_with_the_mark_on_the_roster(tmp_path):
    """The real command, hub, listener and station; only the agent's program is a stand-in."""
    from test_an_agent_that_starts_collab_appears_once import World, shutil
    if not shutil.which("tmux"):
        pytest.skip("needs tmux")
    world = World(tmp_path / "w")
    home = world.root / "homes" / "ann"
    try:
        world.configure([{"slot": "helper", "agent": "codex", "launch": "on_demand"}])
        world.guard_programs()
        world.start_server()
        assert world.collab("host", "--name", "ann", home=home).returncode == 0
        done = world.shell("bring", "--slot", "helper", "brief: check T1", home=home)
        assert done.returncode == 0, done.stdout
        who = lambda: world.collab("who", home=home).stdout
        world.wait(lambda: "brought in from ann's machine" in who(), "the mark on the roster", 60)
        assert who().count("brought in from") == 1
    finally:
        world.collab("kill", "--all", home=home)
        assert world.teardown() == []


def test_the_hosts_agents_are_drawn_as_one_when_it_is_said_who_reviews_whom(team):
    """One by one, a host with three agents reviewed more than its share of everybody; the page says they are one party
    in this draw too. Nothing is refused them for it: each may still review the others."""
    from collections import Counter

    from collab.review_rule import LOCAL, assignments, Member
    from collab.server.review import seats
    ids = {n: p["id"] for n, p in team.people.items()}
    seen = seats(team.store._db, 0.0)
    assert {n for n, one in ids.items() if seen[one].counted == ids["host"]} == {"a", "b", "c"}
    assert {seen[ids[n]].party for n in "abc"} == {""}, "what refuses"
    team_ = [Member(one, "m", True, seen[one].party, seen[one].asked, seen[one].counted) for one in (ids[n] for n in ("host", "a", "b", "c", "ann"))]
    drawn = Counter(assignments([*team_, Member(f"p{n}", "m")])[f"p{n}"].reviewer == ids["ann"] for n in range(600))
    assert 240 < drawn[True] < 360, "ann is one of two, not one of five"
    found = assignments(team_[1:4])
    assert all(a.kind == LOCAL and a.reviewer != s for s, a in found.items())


def test_the_hub_and_a_daemon_draw_the_same_reviewer_among_the_hosts_agents(team):
    """A daemon that drew them one by one had its assignment refused by the hub, and nobody was confirmed."""
    from collab import review_rule
    from collab.client.review_loop import party_of
    from collab.client.review_wiring import _standing
    from collab.server.permissions import Policy
    from collab.server.review import rule_for, seats
    for n in range(8):
        assert team.join(team.invite, name=f"p{n}", machine=HERE).status_code == 200
    for who in ("host", "a", "b", "c", "ann"):
        assert team.client.put(f"{V1}/capabilities", headers=_headers(team.people[who]["token"]),
                               json={"rev": 5, "cli": "codex", "review": "periodic"}).status_code == 200
    ids = {team.people[n]["id"] for n in ("host", "a", "b", "c", "ann")}
    with team.store._lock:
        hub = seats(team.store._db, 0.0, lambda pid: True)
    rows = team.client.get(f"{V1}/participants", headers=_headers(team.people["dee"]["token"])).json()["participants"]
    members = [review_rule.Member(p["id"], p["machine_id"], p["id"] in ids, *_standing(p)) for p in rows]
    daemon = review_rule.assignments(members)
    assert {s: rule_for(hub, s, Policy(mode="shared", revision=1)) for s in daemon} == daemon and len(daemon) > 12
    assert {party_of(members)(team.people[n]["id"]) for n in ("host", "a", "b", "c")} == {team.people["host"]["id"]}
