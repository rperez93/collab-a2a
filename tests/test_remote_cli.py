import json
import shutil
from types import SimpleNamespace

import pytest

from collab import cli, wake
from collab.remote_requests import Inbox, digest, make_offer

# R3.8: the worker runs on its participant's own CLI; this participant is Claude Code.
pytestmark = pytest.mark.usefixtures("claude_code_participant")


@pytest.fixture
def local(tmp_path, monkeypatch):
    profile = SimpleNamespace(dir=tmp_path, session_id='s_room', participant_id='p_local')
    monkeypatch.setattr(cli, '_require_profile', lambda args: profile)
    monkeypatch.setattr(cli, '_require_own_profile', lambda args: profile)
    monkeypatch.setattr('sys.stdin.isatty', lambda: False)
    wake.write_config(tmp_path, wake.WakeConfig(command=[shutil.which('collab'), 'wake', 'deliver', '--to', 'codex', '--target', 'coding']))
    offer = make_offer(session_id='s_room', sender_id='p_peer', recipient_id='p_local',
                       target='coding', kind='prompt', text='Review this \x1b[31m text.')
    inbox = Inbox(tmp_path)
    inbox.receive(offer, session_id='s_room', sender_id='p_peer', recipient_id='p_local')
    return inbox, offer


def test_cli_review_and_binding_do_not_authorize(local, capsys):
    inbox, offer = local
    assert cli.main(['remote', 'bind', '--target', 'coding']) == 0
    assert cli.main(['remote', 'show', offer['id']]) == 0
    output = capsys.readouterr().out
    assert '\x1b' not in output
    assert '\\u001b' in output
    assert digest(offer) in output
    assert inbox.list()[0]['state'] == 'pending'


def test_agent_accept_cannot_use_old_flag_or_hash(local, monkeypatch):
    from collab import consent
    inbox, offer = local
    cli.main(['remote', 'bind', '--target', 'coding'])
    def refuse(*args, **kwargs):
        raise consent.ConsentRefused('agent terminal refused')
    monkeypatch.setattr(consent, 'request', refuse)
    assert cli.main(['remote', 'accept', offer['id']]) == 1
    for flags in (['--human-approved'], ['--sha256', digest(offer)],
                  ['--human-approved', '--sha256', digest(offer)]):
        with pytest.raises(SystemExit) as error:
            cli.main(['remote', 'accept', offer['id'], *flags])
        assert error.value.code == 2
    assert inbox.list()[0]['state'] == 'pending'


def test_legacy_offer_cannot_use_a_terminal_receipt(local, monkeypatch):
    from collab import consent
    inbox, offer = local
    cli.main(['remote', 'bind', '--target', 'coding'])
    monkeypatch.setattr(consent, 'request', lambda *a, **k: pytest.fail('terminal fallback'))
    monkeypatch.setattr(cli, '_client', lambda *a, **k: pytest.fail('missing source must refuse locally'))
    assert cli.main(['remote', 'accept', offer['id']]) == 1
    assert inbox.list()[0]['state'] == 'pending'
    assert cli.main(['remote', 'decline', offer['id']]) == 0
    assert inbox.list()[0]['state'] == 'declined'


def test_changed_local_command_refuses_acceptance(local):
    inbox, offer = local
    cli.main(['remote', 'bind', '--target', 'coding'])
    wake.write_config(inbox.root.parent, wake.WakeConfig(command=['other-adapter']))
    assert cli.main(['remote', 'accept', offer['id']]) == 1
    assert inbox.list()[0]['state'] == 'pending'


def test_offer_queues_exact_stable_identity_without_acceptance(local, monkeypatch, capsys):
    from collab.worker import Store
    inbox, received = local
    store = Store(inbox.root.parent)
    store.configure({'agent': 'claude', 'scope': 'test'})
    class Client:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def snapshot(self):
            return {'participants': [{'id': 'p_peer', 'name': 'peer', 'remote_consent_version': 2}]}
    monkeypatch.setattr(cli, '_client', lambda profile: Client())
    assert cli.main(['remote', 'offer', '--to', 'peer', '--target', 'remote-coding',
                     '--text', 'Please review this.', '--kind', 'goal']) == 0
    queued = store.outbox()[0]
    assert queued['recipient_id'] == 'p_peer'
    assert queued['to'] == 'peer'
    assert 'Please review this.' in queued['text']
    assert inbox.list()[0]['state'] == 'pending'


@pytest.mark.parametrize('capability', [None, 0, True, '1', 1, 3])
def test_sender_refuses_unsupported_receiver_before_queueing(local, monkeypatch, capability):
    from collab.worker import Store
    inbox, _ = local
    store = Store(inbox.root.parent)
    store.configure({'agent': 'claude', 'scope': 'test'})
    class Client:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def snapshot(self):
            return {'participants': [{'id': 'p_peer', 'name': 'peer', 'remote_consent_version': capability}]}
    monkeypatch.setattr(cli, '_client', lambda profile: Client())
    assert cli.main(['remote', 'offer', '--to', 'peer', '--target', 'coding', '--text', 'private offer']) == 1
    assert store.outbox() == []


def test_bind_must_match_actual_native_session(local):
    inbox, _ = local
    assert cli.main(['remote', 'bind', '--target', 'different-session']) == 1
    with pytest.raises(ValueError, match='no local'):
        inbox.bound_target(list(wake.read_config(inbox.root.parent).command))


def test_custom_adapter_cannot_claim_an_existing_session(local):
    inbox, _ = local
    wake.write_config(inbox.root.parent, wake.WakeConfig(command=['custom-adapter', '--session', 'coding']))
    assert cli.main(['remote', 'bind', '--target', 'coding']) == 1
