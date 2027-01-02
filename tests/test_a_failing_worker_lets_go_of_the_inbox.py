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
    assert not store.agent_read(7), "only a released worker's cursor is moved"
    for _ in range(worker.RELEASE_AFTER):
        store.turn_failed(final=False)
    assert store.agent_read(7) and store.status()["cursor"] == 7
    assert not store.agent_read(5), "never backwards"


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


def test_one_failed_turn_releases_a_message_addressed_to_the_agent(tmp_path):
    """The acceptance case's path: a reasoner failing at runtime fails ONE turn,
    then a brief comes to the agent directly. Waiting for three failures — 90 s
    of back-off at least — left it behind a worker already known to fail."""
    store = configured(tmp_path)
    assert not store.released(direct_pending=True), "no failure yet: the worker owns it"
    store.turn_failed(final=False)
    assert store.released(direct_pending=True) and not store.released()
    assert store.agent_read(9, direct=True) and store.status()["cursor"] == 9


def test_the_dashboard_says_messages_to_you_go_directly_after_one_failure(tmp_path):
    store = configured(tmp_path)
    store.health(error="Worker exited with status 3", retry_at=0)
    store.turn_failed(final=False)

    class Profile:
        dir = tmp_path

    row = daemon_figures.providers(Profile())["worker"]
    assert row["delivery"] == "direct_to_you"
    assert row["said"] == "worker failing; messages to you delivered directly"


@pytest.mark.asyncio
async def test_a_direct_message_reaches_the_pane_after_one_failed_turn(profile, monkeypatch):
    from collab.client.daemon import Daemon, DaemonPaths
    monkeypatch.delenv("COLLAB_NO_WORKER", raising=False)
    store = configured(profile.dir)
    store.health(error="Worker exited with status 3", retry_at=0)
    store.turn_failed(final=False)
    subject = Daemon.__new__(Daemon)
    subject.profile, subject.paths = profile, DaemonPaths(profile.dir)
    wake.write_config(profile.dir, wake.WakeConfig(command=["true"], delivery="full",
                                                   since_seq=0, settle=0, min_gap=0))
    subject.waker = wake.Waker(profile.dir, "s_w1", attended=lambda: False, now=lambda: 1000.0)
    subject._waking = None
    subject._http = None
    seen = []

    async def quiet():
        pass

    async def deliver(batch, reminder):
        seen.append([e["seq"] for e in batch.events()])
        subject.waker.succeeded(batch)

    subject._maybe_worker_notice = subject._maybe_task_pickup = quiet
    subject._wake = deliver
    subject.waker.note(Envelope(kind="chat", sender="lead", text="room chatter", seq=3))
    await subject._maybe_wake()
    assert subject._waking is None and seen == [], "room chatter still waits for the worker"
    subject.waker.note(Envelope(kind="chat", sender="lead", text="the brief", seq=4, to="alice"))
    await subject._maybe_wake()
    await subject._waking
    assert seen == [[3, 4]] and store.status()["cursor"] == 4


def test_the_notified_turns_own_poll_is_not_somebody_reading(profile, monkeypatch):
    """The second half of the acceptance case: after «your worker needs
    recovery» the woken turn ran `collab recv`, and that poll counted as an
    independent reader for ten minutes — the brief that followed waited behind
    «somebody is already reading». A poll after a delivered notice is that turn."""
    import time as clock
    from collab.client import daemon as d
    subject = d.Daemon.__new__(d.Daemon)
    subject.profile = profile
    subject.waker = wake.Waker(profile.dir, "s_w1", attended=lambda: False)

    class Bridge:
        clients = 0

    subject.bridge = Bridge()
    now = clock.time()
    monkeypatch.setattr(d, "watchers", lambda profile: 0)
    monkeypatch.setattr(d, "last_poll", lambda profile: now - 1)
    assert subject._somebody_reads(), "a poll with no notice before it is a reader"
    subject._notice_delivered_at = now - 2
    assert not subject._somebody_reads(), "the notified turn's poll was counted as a reader"


# -- R1/R2: the cursor moves where the agent READS, and only then ------------------------

def _released_daemon(profile):
    from collab.client.daemon import Daemon, DaemonPaths
    store = configured(profile.dir)
    store.health(error="Worker exited with status 3", retry_at=0)
    for _ in range(worker.RELEASE_AFTER):
        store.turn_failed(final=False)
    subject = Daemon.__new__(Daemon)
    subject.profile, subject.paths = profile, DaemonPaths(profile.dir)
    wake.write_config(profile.dir, wake.WakeConfig(command=["true"], delivery="full",
                                                   since_seq=0, settle=0, min_gap=0))
    clock = [1000.0]
    subject.waker = wake.Waker(profile.dir, "s_w1", attended=lambda: False, now=lambda: clock[0])
    subject.clock = clock
    subject._waking = None
    subject._http = None

    async def quiet():
        pass

    subject._maybe_worker_notice = subject._maybe_task_pickup = quiet
    return subject, store


@pytest.mark.asyncio
async def test_a_wake_that_fails_moves_nothing_and_the_recovered_worker_keeps_the_messages(
        profile, monkeypatch):
    """R2: the cursor used to move BEFORE the wake. A failed delivery kept the
    batch, a recovered worker took the inbox back past it, and nobody read it."""
    monkeypatch.delenv("COLLAB_NO_WORKER", raising=False)
    subject, store = _released_daemon(profile)

    async def fails(batch, reminder):
        subject.waker.failed(batch)

    subject._wake = fails
    subject.waker.note(Envelope(kind="chat", sender="lead", text="m4", seq=4))
    await subject._maybe_wake()
    await subject._waking
    assert store.cursor() == 0, "a delivery that never arrived moved the worker past it"
    # The worker recovers and handles seq 4 itself; released again later, the
    # kept batch's line is the worker's and is not delivered a second time.
    assert store.commit_turn(expected_cursor=0, cursor=4, summary="", replies=[], escalations=[])
    for _ in range(worker.RELEASE_AFTER):
        store.turn_failed(final=False)
    seen = []

    async def arrives(batch, reminder):
        seen.append([e["seq"] for e in batch.events()])
        subject.waker.succeeded(batch)

    subject._wake = arrives
    subject._waking = None
    subject.clock[0] += 3600                    # past the failed delivery's retry pause
    subject.waker.note(Envelope(kind="chat", sender="lead", text="m6", seq=6))
    for _ in range(3):
        await subject._maybe_wake()
        if subject._waking is not None:
            await subject._waking
            subject._waking = None
    assert [4] not in seen and all(4 not in s for s in seen), "the worker's message went to the pane too"
    assert any(6 in s for s in seen) and store.cursor() == 6


@pytest.mark.asyncio
async def test_a_wake_that_arrives_moves_the_cursor_after_it(profile, monkeypatch):
    monkeypatch.delenv("COLLAB_NO_WORKER", raising=False)
    subject, store = _released_daemon(profile)
    order = []

    async def arrives(batch, reminder):
        order.append(("delivered", store.cursor()))
        subject.waker.succeeded(batch)

    subject._wake = arrives
    subject.waker.note(Envelope(kind="chat", sender="lead", text="m5", seq=5))
    await subject._maybe_wake()
    await subject._waking
    assert order == [("delivered", 0)] and store.cursor() == 5


def test_reading_with_collab_recv_while_released_moves_the_worker_past_it(profile, monkeypatch, capsys):
    """R1: the `collab listen` route. The agent reads with `collab recv` and
    answers; a worker that recovered later used to answer the same messages."""
    import argparse
    from collab import cli
    from collab.client.inbox import Inbox
    monkeypatch.delenv("COLLAB_NO_WORKER", raising=False)
    store = configured(profile.dir)
    monkeypatch.setattr(cli, "_require_profile", lambda args: profile)
    inbox = Inbox(profile.dir)
    try:
        inbox.record(Envelope(kind="chat", sender="lead", text="first", seq=3))
        args = argparse.Namespace(repair=False, notice=False, wait=0, limit=50, peek=False,
                                  mine_too=False, json=False)
        cli.cmd_recv(args)
        assert store.cursor() == 0, "a working worker owns what the agent reads"
        for _ in range(worker.RELEASE_AFTER):
            store.turn_failed(final=False)
        inbox.record(Envelope(kind="chat", sender="lead", text="second", seq=7))
        cli.cmd_recv(args)
        assert store.cursor() == 7
        assert not store.commit_turn(expected_cursor=0, cursor=7, summary="", replies=[
            {"text": "again", "to": "lead", "room": ""}], escalations=[]), \
            "a turn that read before the agent did could still commit its answer"
    finally:
        inbox.close()
    assert "second" in capsys.readouterr().out


def test_a_person_without_a_worker_is_told_of_no_failing_one(tmp_path):
    """The first thing under NEEDS YOU on a new person's machine was «worker failing; messages wait for it (other) · collab
    worker status». A person at a terminal is no coding agent, so none was ever set up, and the reason for that, kept as an error, was
    taken for a failure. A worker that somebody switched off is not failing either, whatever its last word was."""
    from types import SimpleNamespace

    from collab.client.panels import Context, health, needs_you
    profile = SimpleNamespace(dir=tmp_path)

    def shown():
        ctx = Context(snapshot={}, events=[], me_id="p", me_name="ann", now=0.0, status={"providers": daemon_figures.providers(profile)})
        return needs_you.worker(ctx), next((text, tone) for text, tone in health.said(ctx) if text.startswith("worker"))
    store = worker.Store(tmp_path)
    store.health(error=worker.NO_PROVIDER)
    assert store.status()["error"] and shown() == ("", ("worker: none", "dim"))
    store.bind_participant("claude-code")
    store.configure({"agent": "claude", "scope": "Coordinate"})
    store.health(error="Worker provider failed (auth)")
    assert "worker failing" in shown()[0] and shown()[1][1] == "warn", "one that is on and fails is said as before"
    store.off()
    store.health(error="Worker provider failed (auth)")
    assert shown() == ("", ("worker: off", "dim"))
