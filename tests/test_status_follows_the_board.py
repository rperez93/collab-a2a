"""The panel status follows the board without anyone running `collab working`
(T_fec283bc8922): the hub moves it when the board moves, whoever moved it, and
the roster never shows a status about work that is over or someone else's."""

from __future__ import annotations

import time

from collab import activity

from test_activity_hub import _headers, _join, _task, _who


def _status(client, headers, name):
    return _who(client, headers, name)["activity"]


def test_claiming_sets_the_status_and_completing_returns_it_to_idle(client, session, host_headers):
    bob = _join(client, session)
    task = _task(client, host_headers, "propose", title="migrate sessions").json()["task"]
    assert _task(client, _headers(bob), "claim", id=task["id"]).status_code == 200
    shown = _status(client, host_headers, "bob")
    assert (shown["state"], shown["task"], shown["what"]) == ("working", task["id"], "migrate sessions")
    _task(client, _headers(bob), "complete", id=task["id"])
    assert _status(client, host_headers, "bob")["state"] == "idle"


def test_a_status_naming_another_task_is_not_touched_by_completing(client, session, host_headers):
    bob = _join(client, session)
    one = _task(client, host_headers, "propose", title="one").json()["task"]
    two = _task(client, host_headers, "propose", title="two").json()["task"]
    _task(client, _headers(bob), "claim", id=one["id"])
    _task(client, _headers(bob), "claim", id=two["id"])           # now shown on two
    _task(client, _headers(bob), "complete", id=one["id"])
    assert _status(client, host_headers, "bob")["task"] == two["id"]


def test_releasing_returns_the_old_owner_to_idle(client, session, host_headers):
    bob = _join(client, session)
    task = _task(client, host_headers, "propose", title="hand me over").json()["task"]
    _task(client, _headers(bob), "claim", id=task["id"])
    assert _task(client, _headers(bob), "release", id=task["id"]).status_code == 200
    assert _status(client, host_headers, "bob")["state"] == "idle"


def test_a_status_about_a_closed_or_foreign_task_is_dropped_from_the_roster(client, session, host_headers):
    """Set by hand (or by an older client) and then overtaken by the board."""
    bob = _join(client, session)
    task = _task(client, host_headers, "propose", title="done elsewhere").json()["task"]
    # Not bob's: the host holds it.
    _task(client, host_headers, "claim", id=task["id"])
    client.post("/ext/collab/v1/activity", headers=_headers(bob),
                json={"state": "working", "what": "done elsewhere", "task": task["id"]})
    assert _status(client, host_headers, "bob") == {}
    # Closed: gone from the board's open list.
    _task(client, host_headers, "complete", id=task["id"])
    assert _status(client, host_headers, "bob") == {}


def test_attaching_a_pr_shows_it_on_the_owners_status(client, session, host_headers):
    bob = _join(client, session)
    task = _task(client, host_headers, "propose", title="the fix").json()["task"]
    _task(client, _headers(bob), "claim", id=task["id"])
    r = client.post("/ext/collab/v1/task-prs", headers=_headers(bob),
                    json={"id": task["id"], "url": "https://github.com/o/r/pull/42"})
    assert r.status_code == 200, r.text
    assert _status(client, host_headers, "bob")["what"] == "the fix (PR #42)"


def test_a_status_its_owner_has_talked_past_is_shown_as_stale(monkeypatch):
    now = time.time()
    said = {"state": "working", "what": "x", "updated_at": now - 3600, "since": now - 3600}
    busy = activity.as_seen(said, owner_id="p_b", open_tasks={}, last_spoke=now)
    assert busy["stale"] and activity.is_stale(busy)
    assert "last said working on x" in activity.describe(busy)
    quiet = activity.as_seen(said, owner_id="p_b", open_tasks={}, last_spoke=now - 3500)
    assert "stale" not in quiet, "talking within the window does not make it stale"


def test_a_pr_attached_by_someone_else_or_over_quiet_leaves_the_status_alone(client, session, host_headers):
    """Lead gate on #192: only the owner's own attach moves their status, and
    only over their own task's status or idle, never over quiet."""
    bob = _join(client, session)
    task = _task(client, host_headers, "propose", title="the fix").json()["task"]
    _task(client, _headers(bob), "claim", id=task["id"])
    client.post("/ext/collab/v1/activity", headers=_headers(bob),
                json={"state": "quiet", "what": "stepped away"})
    client.post("/ext/collab/v1/task-prs", headers=host_headers,       # not bob
                json={"id": task["id"], "url": "https://github.com/o/r/pull/7"})
    assert _status(client, host_headers, "bob")["state"] == "quiet"
    client.post("/ext/collab/v1/task-prs", headers=_headers(bob),      # bob, but quiet
                json={"id": task["id"], "url": "https://github.com/o/r/pull/8"})
    assert _status(client, host_headers, "bob")["state"] == "quiet"


def test_a_roster_poll_never_rescans_the_history(client, session, host_headers, monkeypatch):
    """Lead gate on #192: the last-activity times are read once, then kept
    current by publish; a poll costs no query over the events."""
    from collab.server import store as store_module
    calls = []
    real = store_module.Store.last_spoke_all
    monkeypatch.setattr(store_module.Store, "last_spoke_all",
                        lambda self: calls.append(1) or real(self))
    bob = _join(client, session)
    for _ in range(5):
        client.get("/ext/collab/v1/snapshot", headers=host_headers)
    client.post("/ext/collab/v1/activity", headers=_headers(bob), json={"state": "working", "what": "x"})
    client.post("/ext/collab/v1/messages", headers=_headers(bob), json={"text": "hello"})
    for _ in range(5):
        client.get("/ext/collab/v1/snapshot", headers=host_headers)
    assert len(calls) <= 1


def _race(hub, monkeypatch, who, newer):
    """Arrange for `newer` to be written for `who` in the middle of the next
    automatic update, whichever way that update is built: inside its locked
    edit, or between a separate read and write. Whatever ends up stored must
    be `newer`, which came last."""
    import contextlib
    import threading
    fired = []
    writer = threading.Thread(target=hub.set_activity, args=(who, newer))
    real_edit, real_lookup = type(hub.store).edit_meta, type(hub.store).participant_by_id

    @contextlib.contextmanager
    def edit(self, pid):
        with real_edit(self, pid) as meta:
            if pid == who and not fired:
                fired.append("in-edit")
                writer.start()          # must wait for this edit's lock
                time.sleep(0.2)
            yield meta

    def lookup(self, pid):
        found = real_lookup(self, pid)
        if pid == who and not fired:    # a read before a separate write
            fired.append("between")
            writer.start()
            writer.join(5)
        return found
    monkeypatch.setattr(type(hub.store), "edit_meta", edit)
    monkeypatch.setattr(type(hub.store), "participant_by_id", lookup)
    return writer


def test_completing_never_overwrites_a_status_written_meanwhile(client, session, host_headers, monkeypatch):
    """friday's P2 on #192, through the real path: completing task one must
    not erase a newer status about task two written while it ran."""
    bob = _join(client, session)
    one = _task(client, host_headers, "propose", title="one").json()["task"]
    two = _task(client, host_headers, "propose", title="two").json()["task"]
    _task(client, _headers(bob), "claim", id=one["id"])
    hub = client.app.state.hub
    bob_id = next(p.id for p in hub.store.participants() if p.name == "bob")
    record = {**hub.store.get_task(one["id"]), "state": "TASK_STATE_COMPLETED"}
    writer = _race(hub, monkeypatch, bob_id, {"state": "working", "what": "two", "task": two["id"]})
    hub.follow_task(record, "complete")
    writer.join(5)
    monkeypatch.undo()
    assert (hub.store.participant_by_id(bob_id).meta.get("activity") or {}).get("task") == two["id"]


def test_a_pr_never_overwrites_a_status_written_meanwhile(client, session, host_headers, monkeypatch):
    bob = _join(client, session)
    one = _task(client, host_headers, "propose", title="one").json()["task"]
    _task(client, _headers(bob), "claim", id=one["id"])
    hub = client.app.state.hub
    bob_id = next(p.id for p in hub.store.participants() if p.name == "bob")
    hub.set_activity(bob_id, {"state": "idle"})
    writer = _race(hub, monkeypatch, bob_id, {"state": "quiet", "what": "stepped away"})
    hub.follow_pr(hub.store.get_task(one["id"]), 5, bob_id)
    writer.join(5)
    monkeypatch.undo()
    assert (hub.store.participant_by_id(bob_id).meta.get("activity") or {}).get("state") == "quiet"


def test_a_pr_on_a_closed_task_leaves_the_status_alone(client, session, host_headers):
    """friday's LOW on #192: the PR is still recorded, but a finished task
    does not put its owner back to work."""
    bob = _join(client, session)
    task = _task(client, host_headers, "propose", title="done").json()["task"]
    _task(client, _headers(bob), "claim", id=task["id"])
    _task(client, _headers(bob), "complete", id=task["id"])
    client.post("/ext/collab/v1/activity", headers=_headers(bob), json={"state": "idle", "what": "waiting on review"})
    r = client.post("/ext/collab/v1/task-prs", headers=_headers(bob),
                    json={"id": task["id"], "url": "https://github.com/o/r/pull/9"})
    assert r.status_code == 200
    shown = _status(client, host_headers, "bob")
    assert (shown["state"], shown.get("what")) == ("idle", "waiting on review")


def test_a_refused_conditional_update_writes_nothing(client, session, host_headers, monkeypatch):
    """Lead gate on #192: when the predicate refuses, no UPDATE is issued."""
    bob = _join(client, session)
    hub = client.app.state.hub
    bob_id = next(p.id for p in hub.store.participants() if p.name == "bob")
    writes = []
    class Spy:
        def __getattr__(self, name):
            return getattr(hub.store.__dict__["_real_db"], name)
        def execute(self, sql, *a):
            if sql.startswith("UPDATE participants"):
                writes.append(sql)
            return hub.store.__dict__["_real_db"].execute(sql, *a)
    hub.store.__dict__["_real_db"] = hub.store._db
    monkeypatch.setattr(hub.store, "_db", Spy())
    hub.hear_activity(bob_id, {"state": "idle"}, lambda meta, facts: False)
    assert writes == []
    hub.hear_activity(bob_id, {"state": "idle"}, lambda meta, facts: True)
    assert len(writes) == 1


def test_a_renewing_daemon_does_not_keep_an_old_statement_fresh():
    """Lead review of #192: renewals moved updated_at, so a statement three
    hours old never went stale. Staleness is judged on stated_at, which only
    a change of what is said, or the owner restating it, moves."""
    now = time.time()
    said = activity.sanitise({"state": "working", "what": "the migration", "restate": True})
    said = {**said, "stated_at": now - 3 * 3600, "updated_at": now - 3 * 3600}
    renewed = activity.sanitise(dict(said), previous=said)           # the daemon, re-sending it
    assert renewed["updated_at"] >= now - 5 and renewed["stated_at"] == now - 3 * 3600
    shown = activity.as_seen(renewed, owner_id="p_b", open_tasks={}, last_spoke=now)
    assert shown.get("stale") and "3h ago" in activity.describe(shown)
    restated = activity.sanitise({**said, "restate": True}, previous=said)  # the owner, saying it again
    assert restated["stated_at"] >= now - 5
    changed = activity.sanitise({**said, "what": "the next thing"}, previous=said)
    assert changed["stated_at"] >= now - 5


def test_restating_the_same_words_reaches_the_hub_and_a_renewal_does_not(client, session, host_headers):
    """Lead review of #208, end to end over HTTP: an owner restating the same
    text moves the hub's stated_at; the daemon's renewal (no restate) keeps it."""
    bob = _join(client, session)
    said = {"state": "working", "what": "the migration"}
    client.post("/ext/collab/v1/activity", headers=_headers(bob), json={**said, "restate": True})
    first = _status(client, host_headers, "bob")["stated_at"]
    time.sleep(0.05)
    client.post("/ext/collab/v1/activity", headers=_headers(bob), json=said)            # a renewal
    assert _status(client, host_headers, "bob")["stated_at"] == first
    time.sleep(0.05)
    client.post("/ext/collab/v1/activity", headers=_headers(bob), json={**said, "restate": True})
    assert _status(client, host_headers, "bob")["stated_at"] > first


def test_collab_working_sends_restate_on_the_wire(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from collab import cli
    sent = []
    class Hub:
        def __enter__(self): return self
        def __exit__(self, *e): return False
        def report_activity(self, payload):
            sent.append(payload)
            return payload
    profile = SimpleNamespace(dir=tmp_path, home="", session_id="s")
    monkeypatch.setattr(cli, "_client", lambda p: Hub())
    monkeypatch.setattr(activity, "write_local", lambda profile, stored, **kw: None)
    monkeypatch.setattr(activity, "read_local", lambda profile: {})
    cli._publish_activity(profile, "working", what="x")
    assert sent and sent[0].get("restate") is True
