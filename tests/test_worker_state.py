"""A background conversation must survive interruption without losing decisions."""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from collab import cli, worker

# R3.8: the worker runs on its participant's own CLI; this participant is Claude Code.
pytestmark = pytest.mark.usefixtures("claude_code_participant")



@pytest.fixture(autouse=True)
def workers_allowed(monkeypatch):
    """Routing through an enabled worker is what these test; conftest's
    COLLAB_NO_WORKER (no paid calls in tests) would bypass it."""
    monkeypatch.delenv("COLLAB_NO_WORKER", raising=False)

def configured(tmp_path):
    store = worker.Store(tmp_path)
    store.configure({"agent": "claude", "scope": "Coordinate test ownership"})
    return store


def turn(store, **changes):
    args = dict(expected_cursor=0, cursor=3, summary="Alice owns tests",
                replies=[{"text": "Please cover tests", "to": "alice", "room": "main"}],
                escalations=[{"reason": "decision", "question": "Approve the split?", "seq": 2}])
    args.update(changes)
    return store.commit_turn(**args)


def test_worker_state_survives_restart_and_keeps_the_main_inbox_separate(tmp_path):
    inbox = tmp_path / "inbox.db"
    inbox.write_bytes(b"the main agent has not read this")
    store = configured(tmp_path)
    assert turn(store)
    restored = worker.Store(tmp_path)
    assert restored.snapshot()["cursor"] == 3
    assert restored.pending()[0]["question"] == "Approve the split?"
    assert restored.outbox()[0]["text"] == "Please cover tests"
    assert inbox.read_bytes() == b"the main agent has not read this"
    assert restored.path.stat().st_mode & 0o777 == 0o600


def test_cursor_cas_prevents_duplicate_turns_from_concurrent_workers(tmp_path):
    store = configured(tmp_path)
    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(lambda _: turn(worker.Store(tmp_path)), range(8)))
    assert outcomes.count(True) == 1
    assert len(store.pending()) == len(store.outbox()) == 1


def test_context_only_turns_are_also_committed_once(tmp_path):
    store = configured(tmp_path)
    context_id = store.context("Please coordinate the test split")
    snapshot = store.snapshot()
    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(lambda _: turn(worker.Store(tmp_path), cursor=0,
            escalations=[], context_ids=[context_id], expected_turn=snapshot["turn"]), range(4)))
    assert outcomes.count(True) == 1
    assert len(store.outbox()) == 1


def test_explicit_facts_survive_a_summary_that_forgets_them(tmp_path):
    """The real worker forgot a token it had already delivered to another peer."""
    store = configured(tmp_path)
    context_id = store.context("Validation token: panel-v202-ready")
    assert turn(store, context_ids=[context_id], summary="Tests are complete")
    assert store.snapshot()["context"] == []
    assert turn(store, expected_cursor=3, cursor=4, summary="No token in summary")
    restarted = worker.Store(tmp_path).snapshot()
    assert restarted["retained_context"][0]["text"] == "Validation token: panel-v202-ready"


def test_retained_facts_have_a_fixed_byte_and_record_budget(tmp_path):
    import json
    store = configured(tmp_path)
    for i in range(20):
        ident = store.context(str(i) + "漢" * 2000)
        assert turn(store, expected_cursor=0, cursor=0, context_ids=[ident], replies=[], escalations=[])
    kept = store.snapshot()["retained_context"]
    assert len(kept) <= 8
    assert len(json.dumps(kept, ensure_ascii=False).encode()) <= 16_384
    assert kept[-1]["text"].startswith("19")


def test_off_and_reconfiguration_discard_a_stale_provider_response(tmp_path):
    store = configured(tmp_path)
    generation = store.snapshot()["generation"]
    store.off()
    assert not turn(store)
    store.configure({"agent": "claude", "scope": "Coordinate docs"})
    assert not turn(store, expected_generation=generation)
    assert store.snapshot()["cursor"] == 0
    assert not store.pending()


def test_decisions_and_new_context_are_consumed_only_by_a_successful_turn(tmp_path):
    store = configured(tmp_path)
    assert turn(store)
    decision = store.pending()[0]["id"]
    store.answer(decision, "Yes, own those tests")
    old = store.context("The implementation is ready")
    snapshot = store.snapshot()
    new = store.context("But the build now fails")
    assert not store.pending()
    assert snapshot["answers"][0]["prompt"]["seq"] == 2
    assert not turn(store, context_ids=[old], answer_ids=[decision])
    assert len(store.snapshot()["answers"]) == 1
    assert turn(store, expected_cursor=3, cursor=3, replies=[], escalations=[],
                context_ids=[old], answer_ids=[decision])
    assert store.snapshot()["answers"] == []
    assert [r["id"] for r in store.snapshot()["context"]] == [new]


def test_outbox_is_retained_until_delivery_acknowledgement(tmp_path):
    store = configured(tmp_path)
    turn(store)
    record = store.outbox()[0]
    store.off()
    assert store.outbox()[0] == record
    store.acknowledge(record["id"])
    store.acknowledge(record["id"])
    assert store.outbox() == []


def test_capacity_failure_rolls_back_the_entire_turn(tmp_path, monkeypatch):
    store = configured(tmp_path)
    context_id = store.context("authoritative context")
    monkeypatch.setattr(worker, "MAX_PENDING", 1)
    with pytest.raises(ValueError, match="too many pending"):
        turn(store, context_ids=[context_id])
    assert store.snapshot()["cursor"] == 0
    assert store.snapshot()["context"][0]["id"] == context_id
    assert store.outbox() == []
    assert store.pending() == []


def test_health_updates_neither_consume_messages_nor_claim_success(tmp_path):
    store = configured(tmp_path)
    generation = store.snapshot()["generation"]
    store.health(error="model unavailable", retry_at=100, expected_generation=generation)
    assert store.status()["last_progress"] == 0
    assert store.status()["error"] == "model unavailable"
    store.off()
    store.health(running=True, expected_generation=generation)
    assert not store.status()["running"]


CLI_OF = {"codex": "codex", "claude": "claude-code", "cursor": "cursor", "opencode": "opencode"}


@pytest.mark.parametrize("agent,model", [("codex", "gpt-5.6-luna"), ("claude", "claude-haiku-5-5")])
def test_native_providers_have_explicit_cheap_defaults(tmp_path, agent, model, claude_code_participant):
    claude_code_participant(CLI_OF[agent])      # each for a participant on that CLI (R3.8)
    store = worker.Store(tmp_path)
    store.configure({"agent": agent, "scope": "Only coordinate ownership"})
    assert store.configuration()["model"] == model


@pytest.mark.parametrize("agent", ["cursor", "opencode"])
def test_providers_without_a_stable_cheap_alias_require_a_model(tmp_path, agent, claude_code_participant):
    claude_code_participant(CLI_OF[agent])
    store = worker.Store(tmp_path)
    with pytest.raises(ValueError, match="model"):
        store.configure({"agent": agent, "scope": "Only coordinate ownership"})
    store.configure({"agent": agent, "model": "chosen-model", "scope": "Coordinate"})
    assert store.configuration()["model"] == "chosen-model"


@pytest.mark.parametrize("config", [
    {"agent": "claude", "scope": ""},
    {"agent": "command", "scope": "Coordinate", "command": "sh -c bad"},
    {"agent": "command", "scope": "Coordinate", "command": ["bad\0command"]},
    {"agent": "claude", "scope": "Coordinate", "command": ["custom"]},
    {"agent": "codex", "scope": "Coordinate"},          # another participant's CLI (R3.8)
])
def test_invalid_configuration_never_replaces_a_working_worker(tmp_path, config):
    store = configured(tmp_path)
    old = store.configuration()
    with pytest.raises(ValueError):
        store.configure(config)
    assert store.configuration() == old


def test_parallel_context_writes_do_not_overwrite_each_other(tmp_path):
    configured(tmp_path)
    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = list(pool.map(lambda n: worker.Store(tmp_path).context(f"Context {n}"), range(40)))
    assert len(set(ids)) == 40
    assert len(worker.Store(tmp_path).snapshot()["context"]) == 40


def test_worker_cli_starts_the_daemon_and_reports_persisted_configuration(tmp_path, monkeypatch, capsys):
    profile = SimpleNamespace(dir=tmp_path)
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: profile)
    monkeypatch.setattr(cli, "_require_profile", lambda args: profile)
    started = []
    monkeypatch.setattr(cli.onboard, "ensure_daemon", lambda p: started.append(p))
    monkeypatch.setattr(cli, "is_running", lambda p: 123)
    assert cli.main(["worker", "start", "--agent", "claude", "--scope", "Coordinate tests"]) == 0
    assert started == [profile]
    assert cli.main(["worker", "context", "Tests pass"]) == 0
    assert cli.main(["worker", "status", "--json"]) == 0
    assert '"daemon_running": true' in capsys.readouterr().out
    assert cli.main(["worker", "off"]) == 0
    assert not worker.Store(tmp_path).status()["enabled"]


def test_worker_cli_rejects_shell_text_before_starting_a_daemon(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: SimpleNamespace(dir=tmp_path))
    assert cli.main(["worker", "start", "--scope", "Coordinate",
                     "--command", "echo hello"]) == 1
    assert "JSON argv array" in capsys.readouterr().err
    # Valid argv is refused too: a custom command is never the participant's CLI (R3.8).
    assert cli.main(["worker", "start", "--scope", "Coordinate",
                     "--command", '["/usr/local/bin/adapter"]']) == 1
    assert "custom command workers are retired" in capsys.readouterr().err
    # F14: `--agent command`, as older docs and scripts spell it, gets the same
    # explanation — not argparse's «invalid choice».
    assert cli.main(["worker", "start", "--agent", "command", "--scope", "Coordinate",
                     "--command", '["/usr/local/bin/adapter"]']) == 1
    assert "custom command workers are retired" in capsys.readouterr().err
    assert worker.Store(tmp_path).configuration() is None


def test_worker_cli_replies_only_to_an_existing_decision(tmp_path, monkeypatch, capsys):
    store = configured(tmp_path)
    turn(store)
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: SimpleNamespace(dir=tmp_path))
    assert cli.main(["worker", "reply", store.pending()[0]["id"], "Approved"]) == 0
    assert cli.main(["worker", "reply", "missing", "Approved"]) == 1
    assert "no pending worker decision" in capsys.readouterr().err


def test_unicode_context_is_bounded_in_bytes_instead_of_codepoints(tmp_path):
    store = configured(tmp_path)
    with pytest.raises(ValueError, match="UTF-8 bytes"):
        store.context("😃" * (worker.MAX_TEXT // 4 + 1))
    assert store.snapshot()["context"] == []
    store.context("😃" * ((worker.MAX_TEXT - 2) // 4))


def test_pending_identical_decisions_keep_one_stable_id(tmp_path):
    store = configured(tmp_path)
    assert turn(store)
    old_id = store.pending()[0]["id"]
    assert turn(store, expected_cursor=3, cursor=3)
    assert [r["id"] for r in store.pending()] == [old_id]
    assert turn(store, expected_cursor=3, cursor=3,
                escalations=[{"reason": "conflict", "question": "Approve the split?", "seq": 2}])
    assert len(store.pending()) == 2


def test_model_attempt_budget_survives_failure_and_listener_restart(tmp_path):
    store = configured(tmp_path)
    generation = store.snapshot()["generation"]
    assert store.reserve_turn(expected_generation=generation, now=1000, limit=2) == 0
    store.health(error="provider failed")
    restarted = worker.Store(tmp_path)
    assert restarted.reserve_turn(expected_generation=generation, now=1001, limit=2) == 0
    assert restarted.reserve_turn(expected_generation=generation, now=1002, limit=2) == 4600
    status = restarted.status()
    assert status["error"] == "Worker hourly turn limit reached"
    assert status["retry_at"] == 4600
    assert not status["running"]
    assert status["cursor"] == 0
    assert status["last_progress"] == 0
    assert restarted.reserve_turn(expected_generation=generation, now=4600, limit=2) == 0


def test_concurrent_model_attempts_cannot_overspend_the_limit(tmp_path):
    store = configured(tmp_path)
    generation = store.snapshot()["generation"]
    with ThreadPoolExecutor(max_workers=8) as pool:
        attempts = list(pool.map(lambda _: worker.Store(tmp_path).reserve_turn(
            expected_generation=generation, now=1000, limit=3), range(12)))
    assert attempts.count(0.0) == 3
    assert attempts.count(4600) == 9


def test_disabled_or_reconfigured_workers_do_not_spend_a_stale_reservation(tmp_path):
    store = configured(tmp_path)
    generation = store.snapshot()["generation"]
    store.off()
    assert store.reserve_turn(expected_generation=generation, now=1000) is None
    store.configure({"agent": "claude", "scope": "Docs ownership"})
    assert store.reserve_turn(expected_generation=generation, now=1001) is None
    assert store.snapshot().get("model_attempts", []) == []


def test_reconfiguring_a_worker_does_not_reset_its_spending_budget(tmp_path):
    store = configured(tmp_path)
    generation = store.snapshot()["generation"]
    assert store.reserve_turn(expected_generation=generation, now=1000, limit=1) == 0
    store.configure({"agent": "claude", "scope": "Docs ownership"})
    generation = store.snapshot()["generation"]
    assert store.reserve_turn(expected_generation=generation, now=1001, limit=1) == 4600


def test_json_escaping_cannot_make_one_context_record_exceed_the_page(tmp_path):
    store = configured(tmp_path)
    with pytest.raises(ValueError, match="serialized JSON bytes"):
        store.context("a" + "\n" * 10000)
    with pytest.raises(ValueError, match="serialized JSON bytes"):
        store.context("a" + "\x00" * 3000)
    assert not store.snapshot()["context"]


def test_one_deferred_reply_keeps_its_identity_and_other_peers_remain_ready(tmp_path):
    store = configured(tmp_path)
    turn(store, replies=[{"text": "alice reply", "to": "alice", "room": "main"},
                         {"text": "bob reply", "to": "bob", "room": "main"}])
    records = {r["to"]: r for r in store.outbox()}
    old = records["alice"]
    assert store.defer(old["id"], retry_at=9000, error="alice is offline")
    restarted = worker.Store(tmp_path)
    records = {r["to"]: r for r in restarted.outbox()}
    assert records["alice"]["id"] == old["id"]
    assert records["alice"]["text"] == old["text"]
    assert records["alice"]["created_at"] == old["created_at"]
    assert records["alice"]["retry_at"] == 9000
    assert not records["bob"].get("retry_at")
    status = restarted.status()
    assert status["outbox_count"] == 2
    assert {r["to"]: r["error"] for r in status["outbox"]} == {"alice": "alice is offline", "bob": ""}
    assert all("text" not in r for r in status["outbox"])
    restarted.acknowledge(old["id"])
    assert not store.defer(old["id"], retry_at=9500, error="late failure")
    assert len(store.outbox()) == 1


@pytest.mark.parametrize("retry_at", [float("inf"), float("nan"), -1, "later"])
def test_invalid_retry_times_never_wedge_an_outbox_record(tmp_path, retry_at):
    store = configured(tmp_path)
    turn(store)
    old = store.outbox()[0]
    with pytest.raises(ValueError, match="retry time"):
        store.defer(old["id"], retry_at=retry_at, error="offline")
    assert store.outbox()[0] == old


def test_main_send_while_worker_enabled_is_queued_not_posted(tmp_path, monkeypatch, capsys):
    """R3: the main agent has one voice while its worker is on: the outbox."""
    import argparse
    from collab import cli
    from collab.config import SessionProfile
    from collab.client import onboard
    profile = SessionProfile(session_id='test', url='http://hub.invalid', name='alice',
                             host_name='bob', token='t', home=str(tmp_path), room='general')
    monkeypatch.setattr(cli, '_require_own_profile', lambda args: profile)
    monkeypatch.setattr(onboard, 'ensure_daemon', lambda p, **kw: None)
    class Hub:
        def __enter__(self): return self
        def __exit__(self, *exc): return False
        def participants(self): return {'participants': [{'name': 'alice'}, {'name': 'bob'}]}
        def rooms(self): return ['general', 'ops']
        def resolve_recipient(self, name):
            if name != 'bob':
                raise cli.HubError('unknown synthetic recipient')
            return 'p_bob'
        def send(self, env): raise AssertionError('posted directly')
    monkeypatch.setattr(cli, '_client', lambda p: Hub())
    store = worker.Store(profile.dir)
    store.configure({'agent': 'claude', 'scope': 'Coordinate'})
    args = argparse.Namespace(text=['ship', 'it'], to=None, room=None, thread='t1')
    assert cli.cmd_send(args) == 0
    args = argparse.Namespace(text=['for', 'you'], to='bob', room=None, thread=None)
    assert cli.cmd_send(args) == 0
    args = argparse.Namespace(text=['typo'], to='bobb', room=None, thread=None)
    assert cli.cmd_send(args) == 1, 'an unknown recipient fails now, not in a retry loop'
    args = argparse.Namespace(text=['in', 'ops'], to=None, room='ops', thread=None)
    assert cli.cmd_send(args) == 0
    queued = [(r['text'], r['to'], r['room'], r.get('thread')) for r in store.outbox()]
    assert queued == [('ship it', '', 'general', 't1'), ('for you', 'bob', '', None),
                      ('in ops', '', 'ops', None)]


def test_a_busy_session_paces_the_worker_instead_of_exhausting_it():
    """R3 follow-up: 60 turns in under an hour went silent; spread the rest."""
    from collab.worker import pace
    now = 1000.0
    assert pace({'remaining': 40, 'reset_at': now + 3000}, limit=60, gap=5, now=now) == 5
    assert pace({'remaining': 29, 'reset_at': now + 3000}, limit=60, gap=5, now=now) == 100
    assert pace({'remaining': 0, 'reset_at': now + 600}, limit=60, gap=5, now=now) == 600
    assert pace({'remaining': 10, 'reset_at': now + 10}, limit=60, gap=5, now=now) == 5


def test_remaining_budget_is_published_with_worker_figures(tmp_path):
    store = worker.Store(tmp_path)
    store.configure({'agent': 'claude', 'scope': 'Coordinate'})
    store.reserve_turn(expected_generation=store.snapshot()['generation'], limit=60, window=3600)
    figures = worker.metrics(tmp_path)
    assert figures['budget_remaining'] == 59 and figures['budget_reset_at'] > 0
    from collab.telemetry import worker_report
    assert worker_report(figures)['budget_remaining'] == 59


def test_proposals_and_votes_ride_the_worker_outbox_with_their_body(tmp_path, monkeypatch):
    from collab.config import SessionProfile
    profile = SessionProfile(session_id='test', url='http://hub.invalid', name='alice',
                             host_name='bob', token='t', home=str(tmp_path), room='general')
    monkeypatch.setattr(cli, '_client', lambda p: (_ for _ in ()).throw(AssertionError('posted directly')))
    store = worker.Store(profile.dir)
    store.configure({'agent': 'claude', 'scope': 'Coordinate'})
    assert cli._send_body(profile, 'proposes X', {'proposal': {'id': 'p1'}})
    record = store.outbox()[0]
    assert record['body'] == {'proposal': {'id': 'p1'}} and record['room'] == 'general'


def test_worker_off_delivers_queued_sends_first(tmp_path, monkeypatch):
    import argparse
    from collab.config import SessionProfile
    profile = SessionProfile(session_id='test', url='http://hub.invalid', name='alice',
                             host_name='bob', token='t', home=str(tmp_path), room='general')
    sent = []
    class Hub:
        def __enter__(self): return self
        def __exit__(self, *exc): return False
        def send(self, env): sent.append(env)
    monkeypatch.setattr(cli, '_require_own_profile', lambda a: profile)
    monkeypatch.setattr(cli, '_client', lambda p: Hub())
    store = worker.Store(profile.dir)
    store.configure({'agent': 'claude', 'scope': 'Coordinate'})
    record = store.send('last word', to='bob', to_id='p_bob')
    assert cli.cmd_worker(argparse.Namespace(worker_action='off')) == 0
    assert [e.text for e in sent] == ['last word']
    assert sent[0].body['collab_worker_delivery'] == record
    assert not store.outbox() and not store.status()['enabled']


def test_task_comment_while_worker_enabled_is_queued(tmp_path, monkeypatch, capsys):
    from collab.config import SessionProfile
    from collab.client import onboard
    profile = SessionProfile(session_id='test', url='http://hub.invalid', name='alice',
                             host_name='bob', token='t', home=str(tmp_path), room='general')
    monkeypatch.setattr(onboard, 'ensure_daemon', lambda p, **kw: None)
    store = worker.Store(profile.dir)
    assert cli._queue_comment(profile, 'task', 'T_1', 'x') is None, 'no worker: post directly'
    store.configure({'agent': 'claude', 'scope': 'Coordinate'})
    assert cli._queue_comment(profile, 'task', 'T_1', 'evidence') == 0
    assert store.outbox()[0]['kind'] == 'comment'
    assert 'queued for delivery by your worker' in capsys.readouterr().out


def test_file_send_while_worker_enabled_is_queued_as_a_private_copy(tmp_path, monkeypatch):
    import argparse, contextlib
    from collab.config import SessionProfile
    from collab.client import onboard
    profile = SessionProfile(session_id='test', url='http://hub.invalid', name='alice',
                             host_name='bob', token='t', home=str(tmp_path), room='general')
    monkeypatch.setattr(cli, '_require_own_profile', lambda a: profile)
    monkeypatch.setattr(cli, '_require_profile', lambda a: profile)
    monkeypatch.setattr(onboard, 'ensure_daemon', lambda p, **kw: None)
    client = SimpleNamespace(resolve_recipient=lambda name: 'p_bob', upload_file=lambda *a, **k: (_ for _ in ()).throw(AssertionError('posted directly')))
    monkeypatch.setattr(cli, '_client', lambda p: contextlib.nullcontext(client))
    store = worker.Store(profile.dir)
    store.configure({'agent': 'claude', 'scope': 'Coordinate'})
    path = tmp_path / 'notes.txt'
    path.write_text('v1')
    args = cli.build_parser().parse_args(['file', 'send', str(path), '--to', 'bob'])
    assert cli.cmd_file(args) == 0
    path.write_text('v2, changed after sending')
    record = store.outbox()[0]
    assert record['kind'] == 'file' and record['to'] == 'bob'
    from pathlib import Path
    assert Path(record['stash']).read_text() == 'v1'
    store.acknowledge(record['id'])
    assert not Path(record['stash']).exists()


def test_under_collab_no_worker_the_cli_posts_directly(tmp_path, monkeypatch):
    store = worker.Store(tmp_path)
    store.configure({'agent': 'claude', 'scope': 'Coordinate'})
    assert store.enabled()
    monkeypatch.setenv('COLLAB_NO_WORKER', '1')
    assert not store.enabled(), 'no listener will run it, so nothing may be queued'


def test_reply_awaiting_human_tells_the_asking_peer_and_keeps_the_decision(tmp_path, monkeypatch):
    import argparse
    from collab.config import SessionProfile
    from collab.client import onboard
    from collab.client.inbox import Inbox
    from collab.protocol import Envelope
    profile = SessionProfile(session_id='test', url='http://hub.invalid', name='alice',
                             host_name='bob', token='t', home=str(tmp_path), room='general')
    monkeypatch.setattr(cli, '_require_own_profile', lambda a: profile)
    monkeypatch.setattr(onboard, 'ensure_daemon', lambda p, **kw: None)
    inbox = Inbox(profile.dir)
    inbox.record(Envelope(kind='chat', sender='bob', to='alice', text='May I merge?', seq=7))
    inbox.close()
    store = worker.Store(profile.dir)
    store.configure({'agent': 'claude', 'scope': 'Coordinate'})
    snap = store.snapshot()
    store.commit_turn(expected_cursor=snap['cursor'], cursor=7, summary='', replies=[],
                      escalations=[{'reason': 'decision', 'question': 'Bob asks to merge', 'seq': 7}],
                      decision_sources={7: {'sender': 'bob', 'sender_id': 'p_bob', 'room': '', 'broadcast': False}})
    decision_id = store.pending()[0]['id']
    args = argparse.Namespace(worker_action='reply', decision_id=decision_id,
                              text='My human is deciding.', awaiting_human=True)
    assert cli.cmd_worker(args) == 0
    assert [(r['to'], r['text']) for r in store.outbox()] == [('bob', 'My human is deciding.')]
    assert store.pending()[0]['awaiting_human']


def test_awaiting_human_on_a_room_question_answers_in_that_room(tmp_path, monkeypatch):
    import argparse
    from collab.config import SessionProfile
    from collab.client import onboard
    from collab.client.inbox import Inbox
    from collab.protocol import Envelope
    profile = SessionProfile(session_id='test', url='http://hub.invalid', name='alice',
                             host_name='bob', token='t', home=str(tmp_path), room='general')
    monkeypatch.setattr(cli, '_require_own_profile', lambda a: profile)
    monkeypatch.setattr(onboard, 'ensure_daemon', lambda p, **kw: None)
    inbox = Inbox(profile.dir)
    inbox.record(Envelope(kind='chat', sender='bob', room='ops', text='Ship today?', seq=4))
    inbox.close()
    store = worker.Store(profile.dir)
    store.configure({'agent': 'claude', 'scope': 'Coordinate'})
    snap = store.snapshot()
    store.commit_turn(expected_cursor=snap['cursor'], cursor=4, summary='', replies=[],
                      escalations=[{'reason': 'decision', 'question': 'Ship today?', 'seq': 4}],
                      decision_sources={4: {'sender': 'bob', 'sender_id': 'p_bob', 'room': 'ops', 'broadcast': True}})
    args = argparse.Namespace(worker_action='reply', decision_id=store.pending()[0]['id'],
                              text='Deciding with my human.', awaiting_human=True)
    assert cli.cmd_worker(args) == 0
    assert [(r['to'], r['room']) for r in store.outbox()] == [('', 'ops')]


def test_any_collab_command_mentions_decisions_waiting(tmp_path, monkeypatch, capsys):
    from collab.config import SessionProfile
    profile = SessionProfile(session_id='test', url='http://hub.invalid', name='alice',
                             host_name='bob', token='t', home=str(tmp_path), room='general')
    monkeypatch.setattr(SessionProfile, 'current', classmethod(lambda cls, *a, **k: profile))
    store = worker.Store(profile.dir)
    store.configure({'agent': 'claude', 'scope': 'Coordinate'})
    snap = store.snapshot()
    store.commit_turn(expected_cursor=snap['cursor'], cursor=0, summary='', replies=[],
                      escalations=[{'reason': 'decision', 'question': 'q?', 'seq': 0}])
    cli._decisions_banner(SimpleNamespace(command='who'))
    assert 'await your answer' in capsys.readouterr().err
    cli._decisions_banner(SimpleNamespace(command='worker'))
    assert capsys.readouterr().err == ''


def test_reply_verbatim_and_instruct_choose_who_words_the_answer(tmp_path, monkeypatch):
    import argparse
    from collab.config import SessionProfile
    from collab.client import onboard
    from collab.client.inbox import Inbox
    from collab.protocol import Envelope
    profile = SessionProfile(session_id='test', url='http://hub.invalid', name='alice',
                             host_name='bob', token='t', home=str(tmp_path), room='general')
    monkeypatch.setattr(cli, '_require_own_profile', lambda a: profile)
    monkeypatch.setattr(onboard, 'ensure_daemon', lambda p, **kw: None)
    inbox = Inbox(profile.dir)
    inbox.record(Envelope(kind='chat', sender='bob', to='alice', text='Ship it?', seq=3))
    inbox.close()
    store = worker.Store(profile.dir)
    store.configure({'agent': 'claude', 'scope': 'Coordinate'})
    for _ in range(2):
        snap = store.snapshot()
        store.commit_turn(expected_cursor=snap['cursor'], cursor=3, summary='', replies=[],
                          escalations=[{'reason': 'decision', 'question': f'Ship? {_}', 'seq': 3}],
                          decision_sources={3: {'sender': 'bob', 'sender_id': 'p_bob', 'room': '', 'broadcast': False}})
    first, second = [p['id'] for p in store.pending()]
    def reply(i, text, **flags):
        args = argparse.Namespace(worker_action='reply', decision_id=i, text=text, awaiting_human=False,
                                  verbatim=flags.get('verbatim', False), instruct=flags.get('instruct', False))
        return cli.cmd_worker(args)
    assert reply(first, 'Yes, exactly this.', verbatim=True) == 0
    assert [(r['to'], r['text']) for r in store.outbox()] == [('bob', 'Yes, exactly this.')]
    assert reply(second, 'Tell bob yes, politely.') == 0
    assert len(store.outbox()) == 1 and store.snapshot()['answers'][0]['text'] == 'Tell bob yes, politely.'


def test_the_banner_reads_without_creating_or_locking_and_skips_machinery(tmp_path, monkeypatch, capsys):
    from collab.config import SessionProfile
    profile = SessionProfile(session_id='test', url='http://hub.invalid', name='alice',
                             host_name='bob', token='t', home=str(tmp_path), room='general')
    monkeypatch.setattr(SessionProfile, 'current', classmethod(lambda cls, *a, **k: profile))
    cli._decisions_banner(SimpleNamespace(command='who'))
    assert not (profile.dir / 'worker.db').exists(), 'a read never creates the database'
    store = worker.Store(profile.dir)
    store.configure({'agent': 'claude', 'scope': 'Coordinate'})
    snap = store.snapshot()
    store.commit_turn(expected_cursor=snap['cursor'], cursor=0, summary='', replies=[],
                      escalations=[{'reason': 'decision', 'question': 'q?', 'seq': 0}])
    for command in ('statusline', 'listen', 'daemon', 'check'):
        cli._decisions_banner(SimpleNamespace(command=command))
    assert capsys.readouterr().err == ''
    cli._decisions_banner(SimpleNamespace(command='who'))
    assert 'await your answer' in capsys.readouterr().err


def test_the_panel_says_how_often_the_model_was_called_and_not_how_often_the_inbox_was_looked_through(tmp_path):
    """A worker whose model had been called twice stood in the panel with «4 turns» and, a row below, «attempts 2». Both counts were
    right: a step that finds only its own messages calls nothing. But a turn is a paid one everywhere else."""
    from collab.client.participant_metrics import metric_lines
    store = configured(tmp_path)
    generation = store.snapshot()["generation"]

    def step(cursor, *, asks):
        before = store.snapshot()
        if asks:
            assert store.reserve_turn(expected_generation=generation) == 0
        assert store.commit_turn(expected_cursor=before["cursor"], cursor=cursor, summary="s", replies=[], escalations=[],
                                 expected_generation=generation)

    def shown(detailed):
        return "\n".join(metric_lines({"stats": {"worker": worker.metrics(tmp_path)}}, ["worker"], detailed=detailed))
    step(1, asks=False)
    step(2, asks=True)
    assert "worker idle · 1 model call" in shown(False) and "calls" not in shown(False) and "turn" not in shown(True)
    step(3, asks=False)
    step(4, asks=True)
    assert "worker idle · 2 model calls" in shown(False) and "inbox steps 4 · pending 0 · errors 0" in shown(True)
