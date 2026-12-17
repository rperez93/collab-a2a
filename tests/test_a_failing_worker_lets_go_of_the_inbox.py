"""W1: a conversation worker that fails turn after turn stops holding peer messages.

Found by the surface lane's real-path acceptance test: with the worker
auto-started and failing every turn (no reasoner CLI on PATH), a brief sent by
`collab bring --to` reached the inbox and the waker's spool, the worker owned
the inbox and failed every 33 s for ever, and after one «needs recovery»
notice the agent heard nothing more. The command had said «delivered».
"""
from __future__ import annotations

import pytest

from collab import wake, worker, worker_notices
from collab.client import daemon_figures
from collab.client.worker_service import FAILURE_BACKOFF_CAP, failure_backoff
from collab.protocol import Envelope


def configured(root):
    store = worker.Store(root)
    store.configure({"agent": "claude", "scope": "Coordinate test ownership"})
    return store


def test_three_failed_turns_in_a_row_release_the_inbox_and_one_success_takes_it_back(tmp_path):
    store = configured(tmp_path)
    for n in range(1, worker.RELEASE_AFTER):
        assert store.turn_failed(final=False) == n and not store.released()
    assert store.turn_failed(final=False) == worker.RELEASE_AFTER and store.released()
    assert worker_notices.released(tmp_path)
    assert store.commit_turn(expected_cursor=0, cursor=0, summary="", replies=[], escalations=[])
    assert not store.released() and store.status()["failures"] == 0


def test_a_failure_retrying_cannot_mend_releases_at_once(tmp_path):
    """No provider CLI to start, an auth or a model error: waiting 90 s for
    the third failure would only hold the messages for nothing."""
    store = configured(tmp_path)
    store.turn_failed(final=True)
    assert store.released()


def test_reconfiguring_starts_the_count_again(tmp_path):
    store = configured(tmp_path)
    store.turn_failed(final=True)
    store.configure({"agent": "claude", "scope": "Coordinate test ownership"})
    assert not store.released()


def test_a_disabled_worker_is_never_released_it_owns_nothing(tmp_path):
    store = worker.Store(tmp_path)
    assert not store.released()


def test_what_the_agent_read_directly_is_never_handed_to_a_recovered_worker(tmp_path):
    store = configured(tmp_path)
    assert not store.skip_delivered(7), "only a released worker's cursor is moved"
    for _ in range(worker.RELEASE_AFTER):
        store.turn_failed(final=False)
    assert store.skip_delivered(7) and store.status()["cursor"] == 7
    assert not store.skip_delivered(5), "never backwards"


def test_the_back_off_doubles_to_a_cap_instead_of_every_thirty_seconds_for_ever():
    """Before: one provider launch per `worker_retry_delay` (33 s measured),
    109 an hour. Now 30, 60, 120, 240, 480, then 900 s: eight in the first hour."""
    waits = [failure_backoff(30, n) for n in range(1, 9)]
    assert waits == [30, 60, 120, 240, 480, 900, 900, 900]
    assert failure_backoff(30, 10_000) == FAILURE_BACKOFF_CAP
    elapsed, launches = 0.0, 0
    while elapsed < 3600:
        launches += 1
        elapsed += failure_backoff(30, launches)
    assert launches == 8


def test_the_dashboard_says_messages_are_delivered_directly(tmp_path):
    store = configured(tmp_path)
    store.health(error="Worker executable could not start", retry_at=0)
    for _ in range(worker.RELEASE_AFTER):
        store.turn_failed(final=False)

    class Profile:
        dir = tmp_path

    row = daemon_figures.providers(Profile())["worker"]
    assert row["state"] == "failing" and row["delivery"] == "direct"
    assert row["said"] == "worker failing; messages delivered directly"
    assert row["failures"] == worker.RELEASE_AFTER


@pytest.mark.asyncio
async def test_a_released_worker_lets_the_waker_deliver_peer_messages_to_the_pane(profile, monkeypatch):
    """The real path's fault: with the worker enabled the waker took only the
    main agent's alarms, so an ordinary peer message waited behind a worker
    that would never run. Released, it is delivered, the recovery notice is
    asked for first, and the worker's cursor moves past what was delivered."""
    from collab.client.daemon import Daemon, DaemonPaths
    monkeypatch.delenv("COLLAB_NO_WORKER", raising=False)
    store = configured(profile.dir)
    store.health(error="Worker executable could not start", retry_at=0)
    subject = Daemon.__new__(Daemon)
    subject.profile, subject.paths = profile, DaemonPaths(profile.dir)
    wake.write_config(profile.dir, wake.WakeConfig(command=["true"], delivery="full",
                                                   since_seq=0, settle=0, min_gap=0))
    subject.waker = wake.Waker(profile.dir, "s_w1", attended=lambda: False, now=lambda: 1000.0)
    subject._waking = None
    subject._http = None
    notices, seen = [], []

    async def notice():
        notices.append(True)

    async def quiet():
        pass

    async def deliver(batch, reminder):
        seen.append([e["seq"] for e in batch.events()])
        subject.waker.succeeded(batch)

    subject._maybe_worker_notice = notice
    subject._maybe_task_pickup = quiet
    subject._wake = deliver
    subject.waker.note(Envelope(kind="chat", sender="lead", text="the brief", seq=4))

    await subject._maybe_wake()                       # owned: nothing for the pane
    assert subject._waking is None and seen == []

    for _ in range(worker.RELEASE_AFTER):
        store.turn_failed(final=False)
    await subject._maybe_wake()
    assert notices, "the recovery notice is still asked for"
    await subject._waking
    assert seen == [[4]]
    assert store.status()["cursor"] == 4
